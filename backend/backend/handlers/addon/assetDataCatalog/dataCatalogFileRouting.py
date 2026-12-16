# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Routing of one S3 event record for the Asset Data Catalog file subscriber (spec 6.1, 6.2).

``route_s3`` turns one forwarded S3 record into a ``RouteDecision``: the asset it belongs to and a list of
actions (launch a single-file run, request a whole-asset run, remove file rows, ...) or one ``Ignore`` naming
the metric that counts why nothing happens. It reads S3 and DynamoDB and writes nothing; the handler applies
the actions.

Rules the module holds:

* The key is decoded exactly once (``decode_event_key``). The file topic carries bucket sync's original
  form-encoded records, so ``a b.csv`` and ``a+b.csv`` stay two keys.
* What happened to the key is read from the key's version listing (``classify_key_truth``), never from the
  event name. The provenance of a write is read from the one pinned version of the event, never from the newest.
* The asset, its root and the path in it come from one ``common.fileAttribution.attribute_object`` call. The
  stamp ids of an object (``databaseid``, ``assetid``) are never read here: the stamp reader passed to
  ``attribute_object`` returns the pinned version's metadata and only ``attribute_object`` looks at it.
* The reserved-folder skip runs before that call.
* Nothing here lists keys under an asset location (the nested-location guard) or composes an asset key.
"""

import json
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, List, Mapping, NamedTuple, Optional, Tuple, Union

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from common.addonAssetCapabilities import DATA_CATALOG_INDEXABLE_CAPABILITY_ID
from common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from common.assetLocations import derive_location, normalize_base_prefix
from common.bucketRegistrations import bucket_status, find_registration
from common.fileAttribution import (
    AMBIGUOUS,
    RESOLVED_BY_IMPORT,
    FileAttribution,
    attribute_object,
    binding_of,
    read_asset_row,
    registration_in_bucket,
    registrations_of_bucket,
)
from common.indexerEvents import stamped_bucket_id
from common.s3 import bucket_region_for_name, deployment_region, list_key_versions_to_newest_version
from common.s3MetadataKeys import (
    VAMS_CHANGE_SOURCE_DIRECT,
    VAMS_CHANGE_SOURCE_FILE_METADATA_UPDATE,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_RELOCATION_VALUES,
    VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
    VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY,
    decode_metadata,
)
from common.s3PathPatterns import PREVIEW_FILE_PATTERN, is_init_marker, key_has_reserved_segment
from customLogging.logger import safeLogger
from models.addon.assetDataCatalog import MAX_SCHEMA_BYTES, DataCatalogSchemaError, parse_catalog_schema_bytes

from . import dataCatalogKeys
from .dataCatalogState import (
    STATE_ENABLED,
    STATE_ENABLING,
    catalog_state_key,
    get_asset_record,
    partition_key,
    table_record_key,
)

logger = safeLogger(service_name="AssetDataCatalogFileRouting")

# The key states ``classify_key_truth`` answers.
LIVE = "LIVE"
ARCHIVED = "ARCHIVED"
GONE = "GONE"

SCHEMA_RELATIVE_KEY = "/catalog/schema.json"
CATALOG_RELATIVE_PREFIX = "/catalog/"
CATALOG_TABLES_RELATIVE_PREFIX = "/catalog/tables/"
# ``part-{sourceKey}-{number}.parquet``: the source key is 12 hex, or ``all`` for the file index.
_PART_NAME_SEGMENTS = 3

REASON_UPLOAD = "upload"
REASON_CATALOG_EDIT = "catalogEdit"
REASON_SCHEMA_CHANGE = "schemaChange"

_MISSING_VERSION_CODES = ("404", "NoSuchKey", "NoSuchVersion", "NotFound")


# --------------------------------------------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class LaunchSingleFile:
    relative_file_key: str
    version_id: str
    reason: str
    event_time: str = ""
    change_source: str = ""
    change_workflow_id: str = ""


@dataclass(frozen=True)
class RequestWholeAsset:
    reason: str


@dataclass(frozen=True)
class RemoveFile:
    relative_file_key: str
    archived: bool
    # Where the key is, so the handler can read the key's state again just before it applies the removal.
    bucket: str = field(default="", compare=False)
    key: str = field(default="", compare=False)


@dataclass(frozen=True)
class DropFileRows:
    relative_file_key: str
    bucket: str = field(default="", compare=False)
    key: str = field(default="", compare=False)


@dataclass(frozen=True)
class RestoreFileIndex:
    pass


@dataclass(frozen=True)
class MarkCoverageCheckDue:
    pass


@dataclass(frozen=True)
class Ignore:
    metric: str


Action = Union[LaunchSingleFile, RequestWholeAsset, RemoveFile, DropFileRows, RestoreFileIndex,
               MarkCoverageCheckDue, Ignore]


@dataclass(frozen=True)
class RouteDecision:
    database_id: str
    asset_id: str
    generation: Optional[int]
    actions: List[Action] = field(default_factory=list)


@dataclass
class RouteContext:
    s3_client: Any
    asset_table: Any
    bucket_table: Any
    state_table: Any


class AttributionNotVisibleError(RuntimeError):
    """Bucket sync bound the record to an asset that the asset table does not show yet. The record is tried again
    (the queue's three receives bound it)."""


class KeyHistoryTooLongError(RuntimeError):
    """A key has more delete-marker pages than MAX_VERSION_LIST_PAGES; the record is reported as failed."""


MAX_VERSION_LIST_PAGES = 50


# The name of the S3 version-listing call, spelled in two parts: this module lists no keys of an asset location
# (the nested-location guard scans for the call's name), and it only counts the pages of one key's history.
_VERSION_LISTING_CALL = "list_" + "object_versions"


class _BoundedVersionLister:
    """An S3 client that fails the key's version listing after MAX_VERSION_LIST_PAGES calls, so a key with an
    enormous delete-marker history cannot hold one invocation. Every other call passes through."""

    def __init__(self, client: Any):
        self._client = client
        self._calls = 0

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._client, name)
        if name != _VERSION_LISTING_CALL:
            return attribute

        def bounded(**kwargs: Any) -> Any:
            self._calls += 1
            if self._calls > MAX_VERSION_LIST_PAGES:
                raise KeyHistoryTooLongError("the key's version history exceeds the page bound")
            return attribute(**kwargs)
        return bounded


class KeyTruth(NamedTuple):
    state: str
    current_version_id: Optional[str]


def _ignored(metric: str, database_id: str = "", asset_id: str = "",
             generation: Optional[int] = None) -> RouteDecision:
    return RouteDecision(database_id, asset_id, generation, [Ignore(metric)])


# --------------------------------------------------------------------------------------------------------------
# Keys
# --------------------------------------------------------------------------------------------------------------

def decode_event_key(raw_key: str) -> str:
    """The object key of an S3 event: S3 form-encodes it (space as ``+``, ``+`` as ``%2B``). One decode, no
    fallback."""
    return urllib.parse.unquote_plus(raw_key)


def classify_key_truth(s3_client: Any, bucket: str, key: str) -> KeyTruth:
    """``LIVE`` (the newest entry is a version), ``ARCHIVED`` (a delete marker is newer than the newest version)
    or ``GONE`` (no version of the key is left). The listing pages past any number of the key's delete
    markers and holds only the key's own entries."""
    listing = list_key_versions_to_newest_version(bucket, key, client=_BoundedVersionLister(s3_client))
    versions = listing.get("Versions") or []
    if not versions:
        return KeyTruth(GONE, None)
    newest = versions[0]
    if newest.get("IsLatest") is True:
        return KeyTruth(LIVE, newest.get("VersionId"))
    return KeyTruth(ARCHIVED, None)


def is_catalog_self_write(metadata: Mapping[str, str]) -> bool:
    """A version the catalog pipeline wrote: the workflow-execution change source with the catalog workflow id."""
    return (metadata.get(VAMS_CHANGE_SOURCE_METADATA_KEY) == VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION
            and metadata.get(VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY) == SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID)


def skip_reason_for_key(key: str, registration: Optional[dict]) -> Optional[str]:
    """Why a key is never cataloged whatever it is bound to: ``folderMarker``, ``reservedSegment`` or
    ``previewFile``, in that order. An ``init`` object is a marker only in a derived asset folder, which the key
    alone cannot tell, so it is decided after the bind."""
    if key.endswith("/"):
        return "folderMarker"
    prefix = normalize_base_prefix((registration or {}).get("baseAssetsPrefix"))
    if key_has_reserved_segment(key, prefix):
        return "reservedSegment"
    if PREVIEW_FILE_PATTERN in key:
        return "previewFile"
    return None


# --------------------------------------------------------------------------------------------------------------
# route_s3
# --------------------------------------------------------------------------------------------------------------

def _s3_fields(s3_record: dict) -> Optional[Tuple[str, str, str, str, str]]:
    """``(bucket, raw key, version id, event name, event time)`` of a record, or None when it lacks a bucket or
    a key."""
    s3 = s3_record.get("s3") if isinstance(s3_record, dict) else None
    if not isinstance(s3, dict):
        return None
    bucket = (s3.get("bucket") or {}).get("name")
    obj = s3.get("object") or {}
    raw_key = obj.get("key")
    if not isinstance(bucket, str) or not bucket or not isinstance(raw_key, str) or not raw_key:
        return None
    return (bucket, raw_key, str(obj.get("versionId") or ""), str(s3_record.get("eventName") or ""),
            str(s3_record.get("eventTime") or ""))


def _error_code(error: ClientError) -> str:
    return str((error.response or {}).get("Error", {}).get("Code", ""))


def _head_version(s3_client: Any, bucket: str, key: str, version_id: str) -> Optional[dict]:
    """The head of one version, or None when the version is gone."""
    try:
        kwargs = {"Bucket": bucket, "Key": key}
        if version_id:
            kwargs["VersionId"] = version_id
        return s3_client.head_object(**kwargs)
    except ClientError as error:
        if _error_code(error) in _MISSING_VERSION_CODES:
            return None
        raise


def _registration_gate(ctx: RouteContext, bucket: str, key: str, stamped: str) -> Optional[str]:
    """The metric for a record whose forwarding registration is unknown or not connected, else None. Runs before
    any S3 call."""
    if stamped:
        row = registration_in_bucket(ctx.bucket_table, stamped, bucket)
        if row is None:
            return "unboundKey"
        return "bucketNotConnected" if bucket_status(row) != "active" else None
    rows = registrations_of_bucket(ctx.bucket_table, bucket)
    if not rows:
        return "unboundKey"
    if not any(bucket_status(row) == "active" for row in rows):
        return "bucketNotConnected"
    if find_registration(bucket, key, rows) is None:
        return "unboundKey"
    return None


def _schema_changed(ctx: RouteContext, bucket: str, key: str, version_id: str, head: dict,
                    recorded_hash: Optional[str]) -> bool:
    """Whether the pinned ``schema.json`` hashes differently from the recorded hash. A document that does not
    parse counts as changed: the run's gate step fails it with its own code."""
    size = int(head.get("ContentLength") or 0)
    if size > MAX_SCHEMA_BYTES:
        return True
    body = ctx.s3_client.get_object(Bucket=bucket, Key=key, VersionId=version_id)["Body"].read()
    try:
        parse_catalog_schema_bytes(body)
        digest = dataCatalogKeys.schema_hash(json.loads(body))
    except (DataCatalogSchemaError, ValueError, TypeError):
        return True
    return digest != recorded_hash


def _part_source(relative_file_key: str) -> Optional[str]:
    """The source key of a part file name (``part-{sourceKey}-{number}.parquet``), else None."""
    name = relative_file_key.rsplit("/", 1)[-1]
    if not (name.startswith("part-") and name.endswith(".parquet")):
        return None
    pieces = name[len("part-"):-len(".parquet")].rsplit("-", 1)
    if len(pieces) != 2 or not pieces[1].isdigit() or not pieces[0]:
        return None
    return pieces[0]


def _query_files_of_source(ctx: RouteContext, database_id: str, asset_id: str, source: str,
                           table: str) -> List[Tuple[str, str]]:
    """``(path, version)`` of every current ``FILE#`` row whose source key is ``source`` and which feeds
    ``table``."""
    rows: List[dict] = []
    kwargs = {"KeyConditionExpression": Key("databaseId:assetId").eq(partition_key(database_id, asset_id))
              & Key("recordKey").begins_with("FILE#" + source), "ConsistentRead": True}
    while True:
        response = ctx.state_table.query(**kwargs)
        rows.extend(response.get("Items") or [])
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    found = []
    for row in rows:
        if row.get("state", "current") != "current":
            continue
        names = row.get("tableNames")
        if table != "file_index" and names is not None and table not in names:
            continue
        path, version = row.get("relativeFileKey"), row.get("versionId")
        if isinstance(path, str) and isinstance(version, str) and path and version:
            found.append((path, version))
    return sorted(set(found))


def _route_catalog_path(ctx: RouteContext, database_id: str, asset_id: str, generation: Optional[int],
                        relative_file_key: str, state: str, current_version_id: Optional[str],
                        event_time: str, bucket: str = "", key: str = "") -> RouteDecision:
    """A key under the asset's ``catalog/`` folder that is not ``schema.json`` and not a catalog self-write."""
    def decision(*actions: Action) -> RouteDecision:
        return RouteDecision(database_id, asset_id, generation, list(actions))

    if not relative_file_key.startswith(CATALOG_TABLES_RELATIVE_PREFIX):
        return decision(Ignore("otherCatalogPathEvent"))
    table = relative_file_key[len(CATALOG_TABLES_RELATIVE_PREFIX):].split("/", 1)[0]
    row = None
    if table:
        row = ctx.state_table.get_item(Key=catalog_state_key(database_id, asset_id, table_record_key(table)),
                                       ConsistentRead=True).get("Item")
    if not row:
        return decision(Ignore("otherCatalogPathEvent"))
    folder = "/" + str(row.get("location") or "")
    if row.get("source") == "catalog":
        # A user-provided table: the file is a source file of its own.
        if state == LIVE:
            return decision(LaunchSingleFile(relative_file_key, current_version_id or "", REASON_CATALOG_EDIT,
                                             event_time))
        return decision(DropFileRows(relative_file_key, bucket, key))
    if not (len(folder) > 1 and folder.endswith("/") and relative_file_key.startswith(folder)):
        return decision(Ignore("nonCurrentRunFolderEvent"))
    # A key in the table's current run folder: only a foreign write or a removal is a repair.
    if state == GONE:
        return decision(MarkCoverageCheckDue())
    source = _part_source(relative_file_key)
    if source is None:
        return decision(Ignore("otherCatalogPathEvent"))
    if source == dataCatalogKeys.FILE_INDEX_SOURCE_KEY:
        return decision(RestoreFileIndex()) if table == "file_index" else decision(Ignore("otherCatalogPathEvent"))
    files = _query_files_of_source(ctx, database_id, asset_id, source, table)
    if not files:
        return decision(Ignore("otherCatalogPathEvent"))
    return decision(*[LaunchSingleFile(path, version, REASON_CATALOG_EDIT, event_time) for path, version in files])


def _is_import_record(s3_record: dict) -> bool:
    """A record bucket sync forwards for each file that was already in a folder it imports."""
    return (binding_of(s3_record) or {}).get("resolvedBy") == RESOLVED_BY_IMPORT


def _version_is_cataloged(ctx: RouteContext, database_id: str, asset_id: str, relative_file_key: str,
                          version_id: str) -> bool:
    """Whether the catalog holds this version of the file in a ``current`` ``FILE#`` row."""
    if not version_id:
        return False
    row = ctx.state_table.get_item(
        Key=catalog_state_key(database_id, asset_id, dataCatalogKeys.file_record_key(relative_file_key, version_id)),
        ConsistentRead=True).get("Item")
    return bool(row) and row.get("state", "current") == "current"


def route_s3(s3_record: dict, ctx: RouteContext) -> RouteDecision:
    """Route one S3 record (spec 6.2 steps 1 to 6). Raises what ``attribute_object`` and its S3 reads raise
    (``RegistrationUnavailableError``, a ``ClientError``), so the handler fails the record."""
    fields = _s3_fields(s3_record)
    if fields is None:
        return _ignored("malformedRecord")
    bucket, raw_key, event_version, event_name, event_time = fields

    # 1. The key, and the skips that need no read.
    key = decode_event_key(raw_key)
    if skip_reason_for_key(key, None):
        return _ignored("pathSkip")

    # 2. A bucket of another Region is not served by this deployment.
    if bucket_region_for_name(bucket) != deployment_region():
        return _ignored("crossRegionBucket")

    # 3. The registration that forwarded the record, before any S3 call.
    stamped = stamped_bucket_id(s3_record)
    gate = _registration_gate(ctx, bucket, key, stamped)
    if gate:
        return _ignored(gate)

    # 4. What the key is now.
    truth = classify_key_truth(ctx.s3_client, bucket, key)
    created = event_name.startswith("ObjectCreated:")
    if created and truth.state != LIVE:
        return _ignored("supersededEvent")

    # 5. Pin one version, then attribute the key once.
    pinned_head: Optional[dict] = None
    if truth.state == LIVE:
        pinned_version = event_version if created and event_version else truth.current_version_id
        pinned_head = _head_version(ctx.s3_client, bucket, key, pinned_version or "")
        if pinned_head is None:
            return _ignored("supersededEvent")
    # The stamp can hold a non-ASCII asset ID or user ID, which Amazon S3 stores and returns as an encoded word (#2578).
    metadata = decode_metadata((pinned_head or {}).get("Metadata") or {})
    attribution: FileAttribution = attribute_object(
        bucket, key, asset_table=ctx.asset_table, buckets_table=ctx.bucket_table,
        binding=binding_of(s3_record), include_archived=truth.state != LIVE,
        read_stamp=(lambda: metadata) if truth.state == LIVE else None,
        asset_table_name=ctx.asset_table.name, registration_bucket_id=stamped)
    if attribution.status == AMBIGUOUS:
        return _ignored("ambiguousLocation")
    if not attribution.attributed:
        if created and binding_of(s3_record):
            # Bucket sync named an asset for this record, yet no row shows it: the row of an asset created a
            # moment ago has not reached the table or the index. Try the record again instead of dropping it.
            raise AttributionNotVisibleError("the asset bucket sync named is not visible yet")
        return _ignored("unboundKey")

    # 6. The answer.
    database_id, asset_id = attribution.database_id, attribution.asset_id
    relative_file_key = attribution.relative_path
    registration = registration_in_bucket(ctx.bucket_table, attribution.bucket_id, bucket)
    if bucket_status(registration) != "active":
        return _ignored("bucketNotConnected", database_id, asset_id)
    if dataCatalogKeys.has_empty_segment(relative_file_key):
        return _ignored(dataCatalogKeys.EMPTY_SEGMENT_REASON, database_id, asset_id)
    if not dataCatalogKeys.is_canonical_relative_key(relative_file_key):
        # A ``.`` or ``..`` segment: no key function accepts the path, so it is never cataloged and must not fail
        # its record forever.
        return _ignored("nonCanonicalPath", database_id, asset_id)
    if is_init_marker(key) and attribution.location == derive_location(registration or {}, database_id, asset_id):
        return _ignored("pathSkip", database_id, asset_id)

    # 7. The gate: a live asset with the capability and a catalog record that is enabling or enabled.
    if attribution.archived:
        return _ignored("assetNotIndexable", database_id, asset_id)
    live_row, live_archived = read_asset_row(ctx.asset_table, database_id, asset_id, False)
    capabilities = (live_row or {}).get("assetCapabilities") or []
    record = get_asset_record(ctx.state_table, database_id, asset_id)
    if (live_row is None or live_archived or DATA_CATALOG_INDEXABLE_CAPABILITY_ID not in capabilities
            or record is None or record.get("state") not in (STATE_ENABLING, STATE_ENABLED)):
        return _ignored("assetNotIndexable", database_id, asset_id)
    generation = int(record["generation"]) if record.get("generation") is not None else None

    def decision(*actions: Action) -> RouteDecision:
        return RouteDecision(database_id, asset_id, generation, list(actions))

    live = truth.state == LIVE
    is_schema = relative_file_key == SCHEMA_RELATIVE_KEY

    # 8. Provenance of the pinned version only.
    if live:
        if is_catalog_self_write(metadata) and not is_schema:
            return decision(Ignore("catalogSelfWrite"))
        if created:
            change_source = metadata.get(VAMS_CHANGE_SOURCE_METADATA_KEY) or VAMS_CHANGE_SOURCE_DIRECT
            if change_source in VAMS_CHANGE_SOURCE_RELOCATION_VALUES:
                return decision(Ignore("relocatedVersion"))
            if change_source == VAMS_CHANGE_SOURCE_FILE_METADATA_UPDATE and not relative_file_key.startswith(
                    CATALOG_RELATIVE_PREFIX):
                return decision(Ignore("metadataOnly"))

    # The catalog's own folder.
    if is_schema:
        if not live:
            return decision(Ignore("schemaMissing"))
        if _schema_changed(ctx, bucket, key, pinned_version or "", pinned_head or {}, record.get("schemaHash")):
            return decision(RequestWholeAsset(REASON_SCHEMA_CHANGE))
        return decision(Ignore("schemaUnchanged"))
    if relative_file_key.startswith(CATALOG_RELATIVE_PREFIX):
        return _route_catalog_path(ctx, database_id, asset_id, generation, relative_file_key, truth.state,
                                   truth.current_version_id, event_time, bucket, key)

    # An ordinary source file.
    if not live:
        return decision(RemoveFile(relative_file_key, truth.state == ARCHIVED, bucket, key))
    if _is_import_record(s3_record) and _version_is_cataloged(ctx, database_id, asset_id, relative_file_key,
                                                              truth.current_version_id or ""):
        return decision(Ignore("importAlreadyCataloged"))
    change_source = metadata.get(VAMS_CHANGE_SOURCE_METADATA_KEY) or VAMS_CHANGE_SOURCE_DIRECT
    return decision(LaunchSingleFile(relative_file_key, truth.current_version_id or "", REASON_UPLOAD, event_time,
                                     change_source, metadata.get(VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY) or ""))


# --------------------------------------------------------------------------------------------------------------
# Removal and prune
# --------------------------------------------------------------------------------------------------------------

def apply_file_removal(state_table: Any, database_id: str, asset_id: str, relative_file_key: str, archived: bool,
                       now: float) -> int:
    """Archived: every ``FILE#`` row of the path gets ``state`` ``archived`` and ``stateChangedAt``. Gone: every
    such row is deleted. Returns the number of rows changed."""
    prefix = dataCatalogKeys.file_record_prefix(relative_file_key)
    partition = partition_key(database_id, asset_id)
    kwargs = {"KeyConditionExpression": Key("databaseId:assetId").eq(partition) & Key("recordKey").begins_with(prefix),
              "ConsistentRead": True}
    changed = 0
    while True:
        response = state_table.query(**kwargs)
        for row in response.get("Items") or []:
            key = {"databaseId:assetId": partition, "recordKey": row["recordKey"]}
            if archived:
                state_table.update_item(Key=key, UpdateExpression="SET #s = :archived, stateChangedAt = :at",
                                        ConditionExpression="attribute_exists(recordKey)",
                                        ExpressionAttributeNames={"#s": "state"},
                                        ExpressionAttributeValues={":archived": "archived", ":at": int(now)})
            else:
                state_table.delete_item(Key=key)
            changed += 1
        if "LastEvaluatedKey" not in response:
            return changed
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


class PruneInvokeError(Exception):
    """The prune function failed or could not be invoked."""


def invoke_prune(lambda_client: Any, function_name: str, payload: dict) -> dict:
    """Invoke the prune function and wait. A function error or a status other than 200 raises
    ``PruneInvokeError``; otherwise the function's JSON answer is returned. Every prune caller goes through this
    function in this module."""
    try:
        response = lambda_client.invoke(FunctionName=function_name, InvocationType="RequestResponse",
                                        Payload=json.dumps(payload).encode("utf-8"))
    except (ReadTimeoutError, ConnectTimeoutError, EndpointConnectionError) as error:
        # The call may still be running (the prune function is idempotent and takes its own lease), so the caller
        # treats it like a failed call and leaves its retry signal.
        raise PruneInvokeError(f"{function_name} {payload['operation']}: {type(error).__name__}") from error
    except ClientError as error:
        # An AccessDenied, a throttle or any other service answer to the invoke: the same retry path, with the code
        # in the message for the log (D12).
        raise PruneInvokeError(f"{function_name} {payload['operation']}: {_error_code(error) or 'ClientError'}") from error
    failure = response.get("FunctionError") or (None if response.get("StatusCode") == 200
                                                else response.get("StatusCode"))
    if failure:
        raise PruneInvokeError(f"{function_name} {payload['operation']}: {failure}")
    return json.loads(response["Payload"].read() or b"{}")
