# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog asset reconciler (SQS consumer).

The function reads three kinds of message from its queue ``AssetDataCatalogAssetSyncQueue``:

* asset-table stream records (SNS notifications of ``INSERT``, ``MODIFY`` and ``REMOVE``), routed by the table name
  in ``eventSourceARN``;
* ``vams:reconcile`` bodies the sweep and this function send: ``{eventSource, reconcileType: "asset", databaseId,
  assetId[, deregisterPass: 2]}``, built by ``asset_reconcile_body``;
* delayed ``{kind: "deleteSuperseded", databaseId, assetId, notBefore}`` bodies the catalog commit and prune send.
  A body with a top-level ``kind`` never reaches the envelope walker.

For each asset the reconciler derives the desired state from the live asset row, the archived (``#deleted``) row and
the capability (``derive_desired_state``), and moves the ``ASSET`` catalog-state record there. This module holds the
removal half: capability removed, archive and permanent delete (a deregistration, steps 1 to 5, taken
under the commit lease), the delayed second pass, and the delayed ``deleteSuperseded`` cleanup. The enable half
(first enable, re-enable after a removal or an archive, re-registration after a new Glue database) is
``_enable_asset``; it writes ``enabling``, checks the bucket, the asset location and the ``.vams-catalog/`` folder, and then
either enables an empty asset, re-registers the stored Glue tables under the commit lease, or sends a whole-asset run.

Every state write is conditional on the ``generation`` that was read, so two reconcilers (or a reconciler and a commit)
never overwrite each other; a lost race is read again, up to ``MAX_RECONCILE_ATTEMPTS`` times, then reported.
Nothing here deletes an S3 object: a deregistration removes Glue entries and catalog-state rows only, so a user's
file is never touched, and ``.vams-catalog/`` files are kept or purged by the asset delete. The enable half
reads S3 (a prefix listing, the ``.vams-catalog/`` folder's versions and ``schema.json``) and writes nothing to it.

Logs carry message ids, database and asset ids, execution ids and counts, never a record, a body or an image.
"""

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError

from common import assetLocations, bucketRegistrations, catalogPaths, fileAttribution
from common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from common.batchItemFailures import batch_item_identifier, failed_records_log_line
from common.eventLogSummary import event_log_summary, exception_log_summary
from common.indexing.envelopeWalker import walk_with_failures
from common.indexing.fileEnumeration import is_excluded_s3_key, is_folder_marker
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import s3_asset_client
from common.validators import id_pattern, validate_asset_id
from common.workflows.executionRecords import iso_now
from common.workflows.triggerMatching import GLOBAL_DATABASE
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger

from . import dataCatalogFileRouting, dataCatalogLaunches, dataCatalogState
from .dataCatalogCoverageDiff import CoverageContext, CoverageListingTooLargeError, run_coverage_diff
from models.addon.assetDataCatalog import DataCatalogSchemaError, parse_catalog_schema_bytes

from .catalogLaunch import build_abort_event
from .dataCatalogPreflight import describe_conflict, run_preflight
from .dataCatalogKeys import (DATA_CATALOG_INDEXABLE_CAPABILITY_ID, asset_key, db_key, has_empty_segment,
                              schema_hash)

logger = safeLogger(service_name="AssetDataCatalogAssetSync")

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
# The abort invoke is synchronous (the abort route answers inside the API's 29 s) and the prune invoke is
# asynchronous (``InvocationType="Event"``, accepted at once). One attempt per delivery: the queue redelivers the
# record, and both callees are idempotent, so a botocore retry after a read timeout would only start a second call
# beside the first.
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=120, connect_timeout=10)

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    state_table_name = get_table_name(ResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE)
    inputs_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE)
    bucket_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
except Exception as error:
    logger.exception("Failed loading resource names")
    raise error

_dynamodb = boto3.resource("dynamodb", config=retry_config)
asset_table = _dynamodb.Table(asset_table_name)
state_table = _dynamodb.Table(state_table_name)
inputs_table = _dynamodb.Table(inputs_table_name)
bucket_table = _dynamodb.Table(bucket_table_name)
s3_client = s3_asset_client
glue_client = boto3.client("glue", config=retry_config)
sqs_client = boto3.client("sqs", config=retry_config)
lambda_client = boto3.client("lambda", config=invoke_config)

RECONCILE_TYPE_ASSET = "asset"
RECONCILE_TYPE_FILE = "file"
DELETE_SUPERSEDED_KIND = "deleteSuperseded"
CONTINUE_RUN_KIND = "continueRun"

DESIRED_ENABLED = "enabled"
DESIRED_DEREGISTERED = "deregistered"
DESIRED_GONE = "gone"
CAUSE_CAPABILITY_REMOVED = "capabilityRemoved"
CAUSE_ARCHIVED = "archived"
# The cause written while a permanently deleted asset's record is on its way out; nothing reads it afterwards.
CAUSE_DELETED = "deleted"

RESULT_DEREGISTERED = "deregistered"
RESULT_GONE = "gone"
RESULT_CLEANED = "cleaned"
RESULT_UNCHANGED = "unchanged"
# The enable half's results (``_enable_asset``).
RESULT_REREGISTERED = "reregistered"
RESULT_ENABLED_EMPTY = "enabledEmpty"
RESULT_LAUNCHED = "launched"
RESULT_ABSORBED = "absorbed"
RESULT_PREFLIGHT_FAILED = "preflightFailed"
RESULT_LEASE_HELD = "leaseHeld"
RESULT_LEASE_DEFERRED = "leaseDeferred"
RESULT_BUCKET_NOT_CONNECTED = "bucketNotConnected"
RESULT_LOCATION_NOT_SUPPORTED = "locationNotSupported"
ENABLE_RESULTS = (RESULT_REREGISTERED, RESULT_ENABLED_EMPTY, RESULT_LAUNCHED, RESULT_ABSORBED,
                  RESULT_PREFLIGHT_FAILED, RESULT_LEASE_HELD, RESULT_BUCKET_NOT_CONNECTED,
                  RESULT_LOCATION_NOT_SUPPORTED)
OPERATION_ENABLE = "enable"
FAILURE_FOLDER_CONFLICT = "DataCatalogFolderConflict"
FAILURE_LOCATION_NOT_SUPPORTED = "DataCatalogAssetLocationNotSupported"
# The generic code the pipeline's end step records when a run ends on an error no step recorded (the pipeline's
# ``catalogConstants.ERROR_CATALOG_RUN_FAILED``; a test compares the two).
FAILURE_RUN_FAILED = "DataCatalogRunFailed"

# After a whole-asset run failed (the record holds ``DataCatalogRunFailed`` and ``lastRunFailedAt``), an asset-table
# write does not start another whole-asset run for the asset for this long. A permanently failing asset (Glue access
# denied, say) would otherwise start one Step Functions run per write. The reconcile sweep, a sent reconcile body and
# an explicit reprocess are not held back. Same order as the reprocess marker TTL.
RUN_FAILED_COOLDOWN_SECONDS = 15 * 60
RESULT_COOLING_DOWN = "coolingDown"

SECOND_PASS_DELAY_SECONDS = 60
# An enable that finds the commit lease held is sent again after this delay instead of being reported: the queue
# gives a message five receives, and a long commit (its replays keep the lease) outlasts them. After
# ``MAX_LEASE_WAITS`` waits (about 100 minutes) the record is reported.
LEASE_WAIT_SECONDS = 300
MAX_LEASE_WAITS = 20
# A pending whole-asset run whose launch message may have been lost is sent again once it is this old.
PENDING_RESEND_AFTER_SECONDS = 120
ABORT_LOOKBACK_SECONDS = 43200
MAX_SQS_DELAY_SECONDS = 900
MAX_RECONCILE_ATTEMPTS = 3
# Distinct executions one pass aborts. A catalog run that this cap leaves running ends at its commit, whose guard
# (state ``enabling``/``enabled`` and the generation) refuses it once the record is no longer enabled. If the
# asset is enabled again before such a run ends, the generation condition still refuses its commit, because every
# state put moved the generation on.
MAX_ABORTS_PER_PASS = 500
# Input-row pages read for one abort lookup (a page is at most 1 MB).
MAX_INPUT_PAGES = 100
# A delayed deleteSuperseded message names a time at most this far ahead. A larger value is a sender bug (for example
# milliseconds for seconds) and would re-send the message every 900 s for ever, so the record is reported.
MAX_NOT_BEFORE_AHEAD_SECONDS = 86400
# The invocation starts no further record with less than this many seconds left; the rest of the batch is reported
# and redelivered, so one slow deregistration cannot time out records that have not started.
MIN_SECONDS_TO_START_RECORD = 120
# Glue pages and partition values per call.
_PARTITION_BATCH = 25
_GLUE_PAGE_LIMIT_PAGES = 200

AUDIT_ACTION = "assetDataCatalogAssetSync"
DELETED_SUFFIX = "#deleted"
FILE_INDEX_TABLE = "file_index"
FILE_INDEX_PART = "part-all-00000.parquet"
CATALOG_FOLDER = ".vams-catalog/"
SCHEMA_FILE = "schema.json"
# One byte more than the largest valid schema file (262,144 bytes), as the pre-flight reads it.
SCHEMA_READ_LIMIT = 262145
# Listing pages the probe for a first file and the version listing of ``.vams-catalog/schema.json`` walk at most.
_PROBE_PAGE_LIMIT = 1000
_VERSION_PAGE_LIMIT = 100
_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}\Z")
_ID = re.compile(id_pattern)
_ASSET_TABLE_ARN = re.compile(r":table/([^/]+)/stream/")


class InvalidAssetSyncMessage(ValueError):
    """A ``deleteSuperseded`` body that is malformed; the record is reported and reaches the dead-letter queue."""


class ReconcileConflict(RuntimeError):
    """The ``ASSET`` record's generation moved on every attempt; the record is reported and redelivered."""


class CommitLeaseHeld(RuntimeError):
    """A commit, prune or re-registration holds the asset's lease; the record is reported and redelivered after
    the queue's visibility timeout."""


class PruneHandoverFailed(RuntimeError):
    """The asynchronous prune invoke was not accepted; the record is reported and redelivered."""


class AbortFailed(RuntimeError):
    """The abort of a catalog run was throttled or failed; the record is reported and redelivered."""


class _GenerationConflict(Exception):
    pass


class _Work:
    """What one ``reconcile_asset`` call wrote, for its audit record."""

    def __init__(self) -> None:
        self.wrote = False
        # Set by the enable half, so an audit record of a failure names the operation that was running.
        self.operation: Optional[str] = None
        # True for a reconcile an asset-table write caused: only that path honours RUN_FAILED_COOLDOWN_SECONDS.
        self.cool_down = False


class AssetSyncClients(NamedTuple):
    asset_table: Any
    state_table: Any
    inputs_table: Any
    glue: Any
    sqs: Any
    lambda_client: Any
    bucket_table: Any = None
    s3: Any = None


def asset_sync_clients() -> AssetSyncClients:
    """The module's clients and tables, read at call time so tests replace them."""
    return AssetSyncClients(asset_table, state_table, inputs_table, glue_client, sqs_client, lambda_client,
                            bucket_table, s3_client)


# --------------------------------------------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------------------------------------------

def asset_reconcile_body(database_id: str, asset_id: str, deregister_pass: Optional[int] = None,
                         lease_waits: int = 0) -> Dict[str, Any]:
    """The ``vams:reconcile`` asset body (``dataCatalogState.asset_reconcile_body``, shared with the sweep, which
    must not import this module: it holds clients and table names the sweep's function is not given). The sweep
    sends it without a pass, so it reaches an asset whose row is gone; the second pass of a deregistration carries
    ``deregisterPass: 2``; a body re-sent because a commit held the asset's lease carries ``leaseWaits`` (how many
    times it has waited)."""
    return dataCatalogState.asset_reconcile_body(database_id, asset_id, deregister_pass, lease_waits)


def _valid_database_id(value: Any) -> bool:
    return isinstance(value, str) and "#" not in value and _ID.match(value) is not None


def _valid_asset_id(value: Any) -> bool:
    """An asset id follows the API's asset rule (spaces, dots, commas and apostrophes allowed, up to 256
    characters), which is broader than the database id pattern; the catalog keys refuse ``#`` in either."""
    return isinstance(value, str) and "#" not in value and validate_asset_id("assetId", value)[0]


def parse_delete_superseded(body: Any, now: Optional[float] = None) -> Tuple[str, str, int]:
    """``(databaseId, assetId, notBefore)`` of a ``deleteSuperseded`` body. The database id must match the VAMS id
    pattern, the asset id the asset rule, and ``notBefore`` must be an integer (not a boolean) of at least 0. With
    ``now`` given, a ``notBefore`` more than ``MAX_NOT_BEFORE_AHEAD_SECONDS`` ahead of it is refused."""
    if not isinstance(body, dict) or body.get("kind") != DELETE_SUPERSEDED_KIND:
        raise InvalidAssetSyncMessage("not a deleteSuperseded body")
    database_id, asset_id, not_before = body.get("databaseId"), body.get("assetId"), body.get("notBefore")
    if not _valid_database_id(database_id) or not _valid_asset_id(asset_id):
        raise InvalidAssetSyncMessage("databaseId or assetId is not a valid id")
    if isinstance(not_before, bool) or not isinstance(not_before, int) or not_before < 0:
        raise InvalidAssetSyncMessage("notBefore is not a non-negative integer")
    if now is not None and not_before > now + MAX_NOT_BEFORE_AHEAD_SECONDS:
        raise InvalidAssetSyncMessage("notBefore is too far ahead")
    return database_id, asset_id, not_before


def _now_epoch() -> float:
    return time.time()


# --------------------------------------------------------------------------------------------------------------
# Desired state
# --------------------------------------------------------------------------------------------------------------

def derive_desired_state(live_row: Optional[dict], deleted_row: Optional[dict]) -> Tuple[str, Optional[str]]:
    """The routing table of the asset stream. It reads the live row's ``assetCapabilities`` as a level, never as a change: a MODIFY stream
    record carries only the new image, so what was removed cannot be read from it."""
    if live_row is not None:
        if DATA_CATALOG_INDEXABLE_CAPABILITY_ID in (live_row.get("assetCapabilities") or []):
            return DESIRED_ENABLED, None
        return DESIRED_DEREGISTERED, CAUSE_CAPABILITY_REMOVED
    if deleted_row is not None:
        return DESIRED_DEREGISTERED, CAUSE_ARCHIVED
    return DESIRED_GONE, None


# The enable half is below the catalog-state writes it uses (``_enable_asset``).


# --------------------------------------------------------------------------------------------------------------
# Catalog-state writes
# --------------------------------------------------------------------------------------------------------------

def _asset_key_of(database_id: str, asset_id: str) -> Dict[str, str]:
    return dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY)


def _generation_condition(record: dict) -> Tuple[str, Dict[str, Any]]:
    generation = record.get("generation")
    if generation is None:
        return "attribute_exists(recordKey) AND attribute_not_exists(generation)", {}
    return "attribute_exists(recordKey) AND generation = :gen", {":gen": generation}


def _put_state(clients: AssetSyncClients, database_id: str, asset_id: str, record: dict, state: str,
               cause: Optional[str] = None, *, drop_registration: bool = False,
               extra: Optional[Dict[str, Any]] = None, remove: Tuple[str, ...] = ()) -> int:
    """One conditional state write: ``state`` set, ``generation`` + 1. Returns the new generation. ``extra`` sets more
    attributes and ``remove`` removes some, in the same write. A failed condition raises ``_GenerationConflict``
    (the caller reads again)."""
    condition, values = _generation_condition(record)
    names = {"#state": "state"}
    sets = ["#state = :state", "generation = if_not_exists(generation, :zero) + :one", "dateModified = :now"]
    values.update({":state": state, ":zero": 0, ":one": 1, ":now": iso_now()})
    if cause is not None:
        sets.append("deregisterCause = :cause")
        values[":cause"] = cause
    for index, (attribute, value) in enumerate(sorted((extra or {}).items())):
        names[f"#x{index}"] = attribute
        values[f":x{index}"] = value
        sets.append(f"#x{index} = :x{index}")
    if state in (dataCatalogState.STATE_DEREGISTERING, dataCatalogState.STATE_DEREGISTERED):
        # The sparse index of the sweep's deregistered-records phase: set while the record is deregistering or
        # deregistered, removed when it is enabled again.
        sets.append(f"{dataCatalogState.DEREGISTERED_LIST_ATTRIBUTE} = :dlp")
        values[":dlp"] = dataCatalogState.DEREGISTERED_LIST_PARTITION
    update = "SET " + ", ".join(sets)
    removals = list(remove) + (["catalogedDatabaseId", "allListPartition"] if drop_registration else [])
    if state in (dataCatalogState.STATE_ENABLING, dataCatalogState.STATE_ENABLED):
        removals.append(dataCatalogState.DEREGISTERED_LIST_ATTRIBUTE)
    if removals:
        update += " REMOVE " + ", ".join(removals)
    try:
        clients.state_table.update_item(
            Key=_asset_key_of(database_id, asset_id), UpdateExpression=update, ConditionExpression=condition,
            ExpressionAttributeNames=names, ExpressionAttributeValues=values)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise _GenerationConflict() from error
        raise
    generation = record.get("generation")
    return int(generation if generation is not None else 0) + 1


# --------------------------------------------------------------------------------------------------------------
# The enable half: none or ``deregistered`` to ``enabled``, re-registration, re-enable
# --------------------------------------------------------------------------------------------------------------

# What a stored ``glueTableInput`` must say before it is sent back to Glue: its name, and a Location inside the
# asset's own ``.vams-catalog/`` folder. A row that fails either is treated as missing and the catalog is built again.
_PENDING_ATTRIBUTES = ("pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt",
                       dataCatalogState.PENDING_LAUNCH_SENT_AT, *dataCatalogState.NEXT_WHOLE_ASSET_ATTRIBUTES)
_NOT_FOUND_CODES = ("404", "NoSuchKey", "NotFound", "NoSuchVersion")


def _enabling_attributes(database_id: str, asset_id: str, instance_id: str) -> Dict[str, Any]:
    return {"databaseId": database_id, "assetId": asset_id, "dbKey": db_key(database_id),
            "assetKey": asset_key(database_id, asset_id), "catalogedDatabaseId": database_id,
            "allListPartition": dataCatalogState.CATALOG_LIST_PARTITION, "catalogInstanceId": instance_id}


def _write_enabling(clients: AssetSyncClients, database_id: str, asset_id: str, record: Optional[dict],
                    instance_id: str) -> dict:
    """Step 1: the ``enabling`` record with the catalog keys and the Glue database's instance id.
    No record: a conditional put at generation 1. A record that is not ``enabling`` (or is, for another Glue
    database): one write on its generation, which also clears ``failureReason`` and, after a removal, the
    pending-run markers of the runs that were aborted. Returns the record as written."""
    attributes = _enabling_attributes(database_id, asset_id, instance_id)
    if record is None:
        # ``coverageCheckDue``: a first upload that reached bucket sync before the asset was visible there is dropped
        # by file sync (``unboundKey``). The sweep's coverage diff finds it, on its first pass after
        # this record is written (within ``catalog.reconcileSweepIntervalHours``).
        item = {**_asset_key_of(database_id, asset_id), **attributes, "state": dataCatalogState.STATE_ENABLING,
                "generation": 1, "dateModified": iso_now(), "coverageCheckDue": True}
        try:
            clients.state_table.put_item(Item=item, ConditionExpression="attribute_not_exists(recordKey)")
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise _GenerationConflict() from error
            raise
        return item
    removed: Tuple[str, ...] = ("deregisterCause", "failureReason", "failureDetail")
    other_instance = bool(record.get("catalogInstanceId")) and record.get("catalogInstanceId") != instance_id
    if other_instance or record.get("state") in (dataCatalogState.STATE_DEREGISTERING,
                                                dataCatalogState.STATE_DEREGISTERED):
        # A run recorded for another Glue database, or aborted by a removal, must not absorb the new one.
        removed += _PENDING_ATTRIBUTES
    generation = _put_state(clients, database_id, asset_id, record, dataCatalogState.STATE_ENABLING,
                            extra=attributes, remove=removed)
    written = {key: value for key, value in record.items() if key not in removed}
    written.update(attributes)
    written.update({"state": dataCatalogState.STATE_ENABLING, "generation": generation})
    return written


def _set_failure_reason(clients: AssetSyncClients, database_id: str, asset_id: str, record: dict,
                        reason: Optional[str], detail: Optional[str] = None) -> dict:
    """Set (or clear) ``failureReason`` on the record, on its generation. It does not move the generation: the reason
    is a note for the status route, and a commit that is under way is not refused because of it."""
    if (record.get("failureReason") or None) == reason and (record.get("failureDetail") or None) == detail:
        return record
    condition, values = _generation_condition(record)
    values[":now"] = iso_now()
    if reason is None:
        update = "SET dateModified = :now REMOVE failureReason, failureDetail"
    elif detail:
        update = "SET dateModified = :now, failureReason = :reason, failureDetail = :detail"
        values[":reason"] = reason
        values[":detail"] = detail[:dataCatalogState.FAILURE_DETAIL_LIMIT]
    else:
        update = "SET dateModified = :now, failureReason = :reason REMOVE failureDetail"
        values[":reason"] = reason
    try:
        clients.state_table.update_item(Key=_asset_key_of(database_id, asset_id), UpdateExpression=update,
                                        ConditionExpression=condition, ExpressionAttributeValues=values)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise _GenerationConflict() from error
        raise
    updated = {key: value for key, value in record.items() if key not in ("failureReason", "failureDetail")}
    if reason is not None:
        updated["failureReason"] = reason
        if detail:
            updated["failureDetail"] = detail[:dataCatalogState.FAILURE_DETAIL_LIMIT]
    return updated


def _schema_is_valid(raw: bytes) -> bool:
    """The pre-flight's validator: the backend's own ``schema.json`` parser."""
    try:
        parse_catalog_schema_bytes(raw)
    except DataCatalogSchemaError:
        return False
    return True


def _asset_has_files(s3: Any, bucket: str, asset_root: str, nested: Any) -> bool:
    """Whether the asset root holds a file the catalog would read: the first key that is not a folder marker, a
    preview or reserved-folder key, a key under ``.vams-catalog/``, a key another asset's nested location holds, or a key
    whose path has an empty segment. Pages of 1,000 keys; stops at the first such key."""
    catalog_prefix = asset_root + CATALOG_FOLDER
    kwargs: Dict[str, Any] = {"Bucket": bucket, "Prefix": asset_root, "MaxKeys": 1000}
    for _page in range(_PROBE_PAGE_LIMIT):
        page = s3.list_objects_v2(**kwargs)
        for item in page.get("Contents") or []:
            key = item["Key"]
            if is_folder_marker(key) or is_excluded_s3_key(key) or key.startswith(catalog_prefix):
                continue
            if nested.holder(key) is not None:
                continue
            relative = assetLocations.relative_path_in(asset_root, key)
            if relative is None or has_empty_segment(relative):
                continue
            return True
        token = page.get("NextContinuationToken")
        if not page.get("IsTruncated") or not token:
            return False
        kwargs["ContinuationToken"] = token
    raise RuntimeError("the listing of the asset root did not end within its page bound")


def _schema_file_state(s3: Any, bucket: str, key: str) -> str:
    """``"live"``, ``"archived"`` (the newest entry under the key is a delete marker) or ``"missing"``."""
    kwargs: Dict[str, Any] = {"Bucket": bucket, "Prefix": key}
    for _page in range(_VERSION_PAGE_LIMIT):
        page = s3.list_object_versions(**kwargs)
        for version in page.get("Versions") or []:
            if version.get("Key") == key and version.get("IsLatest"):
                return "live"
        for marker in page.get("DeleteMarkers") or []:
            if marker.get("Key") == key and marker.get("IsLatest"):
                return "archived"
        if not page.get("IsTruncated"):
            return "missing"
        kwargs["KeyMarker"] = page.get("NextKeyMarker")
        if page.get("NextVersionIdMarker"):
            kwargs["VersionIdMarker"] = page["NextVersionIdMarker"]
        else:
            kwargs.pop("VersionIdMarker", None)
    raise RuntimeError("the version listing of schema.json did not end within its page bound")


def _live_schema_hash(s3: Any, bucket: str, key: str) -> Optional[str]:
    """The ``schemaHash`` of the live ``schema.json``, or ``None`` when it cannot be read or parsed (the catalog is
    then built again)."""
    try:
        response = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{SCHEMA_READ_LIMIT - 1}")
        return schema_hash(json.loads(response["Body"].read()))
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in _NOT_FOUND_CODES + ("InvalidRange",):
            return None
        raise
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


# The ``TableInput`` fields a commit sends (``glueRegistration.build_table_input``) and nothing else: a stored input
# that carries another field (``TargetTable``, a view definition) is not sent to Glue.
_TABLE_INPUT_FIELDS = frozenset({"Name", "Description", "Retention", "StorageDescriptor", "PartitionKeys",
                                 "TableType", "Parameters"})
_INDEX_FOLDER = re.compile(r"^\.vams-catalog/tables/file_index/[0-9a-f]{12}/\Z")


def _plain_relative(path: Any) -> bool:
    return (isinstance(path, str) and bool(path) and not path.startswith("/")
            and all(part not in ("", ".", "..") for part in path.rstrip("/").split("/")))


def _usable_table_input(row: dict, key: str, table: str, location_uri: str) -> Optional[dict]:
    """The row's ``glueTableInput`` as it may be sent to Glue, or ``None``. It must name the asset's table
    ``a_{assetKey}_{table}``, carry only the fields a commit sends, and place the table where its row says: a folder
    under the asset's ``.vams-catalog/`` folder (an extract table) or exactly the folder the row's ``location`` names (an
    in-place table, which reads the asset's own files). A Location on any other part of the asset is refused."""
    stored = row.get("glueTableInput")
    if not isinstance(stored, dict) or stored.get("Name") != f"a_{key}_{table}":
        return None
    if set(stored) - _TABLE_INPUT_FIELDS:
        return None
    location = (stored.get("StorageDescriptor") or {}).get("Location")
    if not isinstance(location, str) or "/../" in location or not location.endswith("/"):
        return None
    relative = row.get("location")
    under_catalog = location.startswith(location_uri + CATALOG_FOLDER)
    is_row_folder = _plain_relative(relative) and location == location_uri + str(relative).rstrip("/") + "/"
    return stored if under_catalog or is_row_folder else None


def _register_table(clients: AssetSyncClients, table_input: dict) -> None:
    try:
        clients.glue.create_table(DatabaseName=os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"],
                                  TableInput=table_input)
    except ClientError as error:
        if _glue_code(error) != "AlreadyExistsException":
            raise


def _register_file_index_partition(clients: AssetSyncClients, database_id: str, asset_id: str, location: str) -> None:
    database = os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]
    descriptor = clients.glue.get_table(DatabaseName=database, Name=FILE_INDEX_TABLE)["Table"].get(
        "StorageDescriptor") or {}
    partition_descriptor = {name: descriptor[name] for name in ("Columns", "InputFormat", "OutputFormat", "SerdeInfo")
                            if name in descriptor}
    partition_descriptor["Location"] = location
    response = clients.glue.batch_create_partition(
        DatabaseName=database, TableName=FILE_INDEX_TABLE,
        PartitionInputList=[{"Values": [db_key(database_id), asset_key(database_id, asset_id)],
                             "StorageDescriptor": partition_descriptor}])
    bad = [(entry.get("ErrorDetail") or {}).get("ErrorCode") for entry in response.get("Errors") or []
           if (entry.get("ErrorDetail") or {}).get("ErrorCode") != "AlreadyExistsException"]
    if bad:
        raise RuntimeError(f"BatchCreatePartition reported {len(bad)} error(s): {sorted(set(map(str, bad)))}")


def _index_part_is_current(s3: Any, bucket: str, key: str) -> bool:
    """Whether the ``file_index`` part exists as a current object (``HeadObject``; a delete marker answers 404)."""
    try:
        s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in _NOT_FOUND_CODES:
            return False
        raise
    return True


def _send_run(clients: AssetSyncClients, database_id: str, asset_id: str, reason: str) -> str:
    answer = dataCatalogState.send_whole_asset_run(
        clients.state_table, clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], database_id,
        asset_id, reason, iso_now())
    if answer == dataCatalogState.ABSORBED:
        _resend_pending(clients, database_id, asset_id)
        return RESULT_ABSORBED
    return RESULT_LAUNCHED


def _resend_pending(clients: AssetSyncClients, database_id: str, asset_id: str) -> bool:
    return dataCatalogState.resend_pending_whole_asset_run(
        clients.state_table, clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], database_id, asset_id,
        min_age_seconds=PENDING_RESEND_AFTER_SECONDS, now_epoch=_now_epoch())


def _reregister(clients: AssetSyncClients, database_id: str, asset_id: str, bucket: str, asset_root: str,
                rows: List[dict], tables: Dict[str, dict], index_location: str) -> bool:
    """Under the commit lease: ``CreateTable`` for each stored table input and the ``file_index`` partition, both
    accepting what Glue already holds. Returns ``False`` when another owner holds the lease."""
    owner = "assetSync:" + uuid.uuid4().hex
    if not dataCatalogState.acquire_commit_lease(clients.state_table, database_id, asset_id, owner,
                                                 int(_now_epoch())):
        return False
    try:
        for table_input in tables.values():
            _register_table(clients, table_input)
        _register_file_index_partition(clients, database_id, asset_id, f"s3://{bucket}/{asset_root}{index_location}")
    finally:
        dataCatalogState.release_commit_lease(clients.state_table, database_id, asset_id, owner)
    return True


def _restore_index_part(clients: AssetSyncClients, database_id: str, asset_id: str) -> bool:
    """The ``file_index`` part is a delete marker: the prune function copies the newest catalog-stamped
    version into a new run folder. When there is none it records a whole-asset run, which is then sent here (the
    reconcile sweep also sends one). Returns ``True`` when a whole-asset run is on its way."""
    answer = dataCatalogFileRouting.invoke_prune(
        clients.lambda_client, os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"],
        {"operation": "restoreFileIndex", "databaseId": database_id, "assetId": asset_id,
         "generationSeen": None})
    if answer.get("outcome") != "pendingRecorded":
        return False
    return dataCatalogState.resend_pending_whole_asset_run(
        clients.state_table, clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], database_id, asset_id)


def _failed_recently(record: dict) -> bool:
    """Whether the record's ``lastRunFailedAt`` (written by the pipeline's end step) is inside the cool-down. A record
    with no readable time is not cooled down: it was written by a build that did not stamp it."""
    failed_at = record.get("lastRunFailedAt")
    if not isinstance(failed_at, str) or not failed_at:
        return False
    return failed_at >= dataCatalogState.iso_at(_now_epoch() - RUN_FAILED_COOLDOWN_SECONDS)


def _enable_asset(clients: AssetSyncClients, database_id: str, asset_id: str, record: Optional[dict],
                  live_row: dict, work: _Work) -> str:
    """None, ``deregistered`` (or ``deregistering``), ``enabling`` or ``enabled`` on another Glue database
    to ``enabled``. Returns one of ``RESULT_UNCHANGED`` (an ``enabled`` record on the current Glue database), or
    ``ENABLE_RESULTS``:

    * ``bucketNotConnected``: the asset's bucket registration is missing or disconnected. The record stays
      ``enabling`` with no ``failureReason``, and the sweep reconciles it once the bucket is back.
    * ``locationNotSupported``: the stored location is not a folder; ``failureReason``
      ``DataCatalogAssetLocationNotSupported``.
    * ``preflightFailed``: the ``.vams-catalog/`` folder holds something foreign; ``failureReason``
      ``DataCatalogFolderConflict``.
    * ``leaseHeld``: a commit or prune holds the lease; the record is reported and redelivered.
    * ``enabledEmpty``: no file to read (no table rows, or an asset unarchived without its files); the record is
      ``enabled``, no run, and the stored table rows are kept for the run a restored file starts.
    * ``launched`` or ``absorbed``: a whole-asset run was sent (reason ``capabilityEnabled`` for a new asset,
      ``schemaChange`` when ``schema.json`` changed, ``reconcile`` when the stored tables cannot be reused or the
      ``.vams-catalog/`` files were archived), or a pending run already covers it. The run's commit sets ``enabled``.
    * ``reregistered``: the stored Glue tables and the ``file_index`` partition were registered again from the
      kept rows, and the coverage diff ran to find what changed while the asset was off: it launches
      single-file runs (or one coalesced run) for changed files and removes what is gone, so an asset that did not
      change ends ``enabled`` with no run. When the ``file_index`` part had to be restored and the prune function
      recorded a whole-asset run instead, that run is sent and its commit sets ``enabled``."""
    instance_id = dataCatalogState.current_catalog_instance_id(
        clients.glue, os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"])
    state = (record or {}).get("state")
    if state == dataCatalogState.STATE_ENABLED and record.get("catalogInstanceId") == instance_id:
        return RESULT_UNCHANGED
    if (state == dataCatalogState.STATE_ENABLING and record.get("catalogInstanceId") == instance_id
            and record.get("pendingWholeAssetRunId") and not record.get("failureReason")):
        # A run is already on its way and its commit sets ``enabled``. Every asset-table write while the asset is
        # ``enabling`` reaches this function, and none of them has anything to add, except that a launch message
        # lost after the marker was recorded is sent again once the marker is old (it is the only thing that would).
        _resend_pending(clients, database_id, asset_id)
        return RESULT_ABSORBED
    if (state == dataCatalogState.STATE_ENABLING and record.get("catalogInstanceId") == instance_id
            and record.get("failureReason") == FAILURE_RUN_FAILED and record.get("pendingWholeAssetRunId")):
        # The generic code of a failed run whose pending marker is still on the record: no new run could start (the
        # marker would absorb it), so the code stays instead of being cleared with nothing started. The marker
        # goes with the next commit, or the reconcile sweep removes it; a write after that starts a run.
        return RESULT_ABSORBED
    if (work.cool_down and state == dataCatalogState.STATE_ENABLING and record.get("catalogInstanceId") == instance_id
            and record.get("failureReason") == FAILURE_RUN_FAILED and _failed_recently(record)):
        # A write to the asset table does not start another run right after a failed one; the sweep (or a reprocess)
        # tries again, and so does a write after the cool-down.
        return RESULT_COOLING_DOWN
    if state != dataCatalogState.STATE_ENABLING or record.get("catalogInstanceId") != instance_id:
        record = _write_enabling(clients, database_id, asset_id, record, instance_id)
        work.wrote, work.operation = True, OPERATION_ENABLE

    registrations = fileAttribution.registrations_of_bucket_id(clients.bucket_table, live_row.get("bucketId"))
    if not registrations or bucketRegistrations.bucket_status(registrations[0]) != bucketRegistrations.STATE_ACTIVE:
        logger.info(f"Asset {asset_id} in database {database_id} is on a bucket that is not connected")
        return RESULT_BUCKET_NOT_CONNECTED
    registration = registrations[0]
    bucket = registration.get("bucketName")

    if not assetLocations.is_folder_location((live_row.get("assetLocation") or {}).get("Key")):
        _set_failure_reason(clients, database_id, asset_id, record, FAILURE_LOCATION_NOT_SUPPORTED)
        work.wrote, work.operation = True, OPERATION_ENABLE
        return RESULT_LOCATION_NOT_SUPPORTED
    asset_root = catalogPaths.asset_root_key(live_row, registration)

    preflight = run_preflight(clients.s3, bucket, asset_root, _schema_is_valid)
    if not preflight.ok:
        _set_failure_reason(clients, database_id, asset_id, record, FAILURE_FOLDER_CONFLICT,
                            describe_conflict(preflight))
        work.wrote, work.operation = True, OPERATION_ENABLE
        return RESULT_PREFLIGHT_FAILED
    if record.get("failureReason"):
        record = _set_failure_reason(clients, database_id, asset_id, record, None)

    table_rows = dataCatalogState.query_table_records(clients.state_table, database_id, asset_id)
    nested = fileAttribution.nested_locations_of_asset(clients.asset_table, clients.bucket_table, live_row, bucket)

    def launch(reason: str) -> str:
        """A whole-asset run, or, when the asset has no live file to read, ``enabled`` with no run .
        An asset unarchived without its files has its folder marker and files delete-marked: ``executeWorkflow`` would
        answer 404 for the missing input, which the launcher retries until the dead-letter queue. The files
        come back through the file subscriber (a restore is an upload to it), which launches the run."""
        if not _asset_has_files(clients.s3, bucket, asset_root, nested):
            # Stored table rows with nothing registered in Glue: say so on the record, so the status route lists no table and a
            # query naming one gets its own error code until a commit or a re-registration lands.
            extra = {"tablesNotRegisteredAt": iso_now()} if table_rows else None
            _put_state(clients, database_id, asset_id, record, dataCatalogState.STATE_ENABLED, extra=extra)
            return RESULT_ENABLED_EMPTY
        return _send_run(clients, database_id, asset_id, reason)

    if not table_rows:
        return launch("capabilityEnabled")

    schema_key = asset_root + CATALOG_FOLDER + SCHEMA_FILE
    schema_state = _schema_file_state(clients.s3, bucket, schema_key)
    if schema_state != "live":
        return launch("reconcile")
    key = asset_key(database_id, asset_id)
    location_uri = f"s3://{bucket}/{asset_root}"
    tables: Dict[str, dict] = {}
    index_location: Optional[str] = None
    for row in table_rows:
        table = str(row.get("recordKey", ""))[len("TABLE#"):]
        if table == FILE_INDEX_TABLE:
            location = row.get("location")
            index_location = location if isinstance(location, str) and _INDEX_FOLDER.match(location) else None
        elif _TABLE_NAME.match(table):
            usable = _usable_table_input(row, key, table, location_uri)
            if usable is not None:
                tables[table] = usable
    if index_location is None or len(tables) != len([r for r in table_rows if r.get("recordKey") != "TABLE#file_index"]):
        return launch("reconcile")
    current_hash = _live_schema_hash(clients.s3, bucket, schema_key)
    if current_hash is None:
        return launch("reconcile")
    if current_hash != record.get("schemaHash"):
        return launch("schemaChange")

    if not _reregister(clients, database_id, asset_id, bucket, asset_root, table_rows, tables, index_location):
        return RESULT_LEASE_HELD
    if not _index_part_is_current(clients.s3, bucket, f"{asset_root}{index_location}{FILE_INDEX_PART}"):
        if _restore_index_part(clients, database_id, asset_id):
            return RESULT_REREGISTERED
    # The lease is released: the diff's prune calls take it themselves. Files that changed while the add-on was off
    # get single-file runs (or one coalesced run); an asset that did not change ends ``enabled`` with no run.
    try:
        run_coverage_diff(_coverage_context(clients), database_id, asset_id, asset_root)
    except CoverageListingTooLargeError:
        # More keys than one diff reads: the whole-asset run finds the changes, as it did before the diff existed.
        logger.warning(f"Asset {asset_id} in database {database_id} is too large for a coverage diff; "
                       f"sending a whole-asset run")
        _send_run(clients, database_id, asset_id, "reconcile")
        return RESULT_REREGISTERED
    except dataCatalogFileRouting.PruneInvokeError as error:
        # The tables are registered and the diff left its retry signal (``coverageCheckDue`` and ``pruneDue``), so
        # the asset is usable: it is enabled now and the sweep repeats the diff. Failing the message would only
        # redeliver it into the same prune call (and, after five receives, the dead-letter queue).
        logger.error(f"The coverage diff of asset {asset_id} in database {database_id} could not finish its prune "
                     f"call: {exception_log_summary(error)}")
    # The stored tables and the ``file_index`` partition are registered in the current Glue database. The status route compares the
    # time of the last commit with the database's creation; a re-registration that starts no run writes no commit, so
    # it leaves its own time for the status route to read.
    _put_state(clients, database_id, asset_id, record, dataCatalogState.STATE_ENABLED,
               extra={"tablesRegisteredAt": iso_now()})
    return RESULT_REREGISTERED


def _coverage_context(clients: AssetSyncClients) -> CoverageContext:
    return CoverageContext(
        clients.s3, clients.state_table, clients.asset_table, clients.bucket_table, clients.lambda_client,
        os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"],
        dataCatalogLaunches.LaunchContext(clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"],
                                          clients.state_table, _now_epoch(), set()))



# --------------------------------------------------------------------------------------------------------------
# Step 2: abort the catalog runs
# --------------------------------------------------------------------------------------------------------------

def _iso_before(seconds: int) -> str:
    return datetime.fromtimestamp(_now_epoch() - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _catalog_execution_ids(clients: AssetSyncClients, database_id: str, asset_id: str,
                           record: Optional[dict], window: int = 0) -> List[str]:
    """The distinct ids of the catalog runs that may still be working on the asset: the ``openRuns`` entries of the
    ``ASSET`` record that have not ended, then the input rows of the catalog workflow started inside the look-back
    window (``WorkflowExecInputsByAssetGSI``), newest first. The collection stops at one id past
    ``(window + 1) * MAX_ABORTS_PER_PASS`` and after ``MAX_INPUT_PAGES`` pages, so an asset that launches constantly
    cannot grow it without bound. ``window`` 0 is the first pass; the second deregister pass reads window 1 and aborts
    the ids past the first pass's."""
    stop_after = (window + 1) * MAX_ABORTS_PER_PASS
    ids: Dict[str, None] = {}
    for run in (record or {}).get("openRuns") or []:
        if isinstance(run, dict) and run.get("executionId") and run.get("endedAt") is None:
            ids.setdefault(str(run["executionId"]), None)
    kwargs: Dict[str, Any] = {
        "IndexName": "WorkflowExecInputsByAssetGSI",
        "KeyConditionExpression": (Key("databaseId:assetId").eq(f"{database_id}:{asset_id}")
                                   & Key("executionStartDate").gte(_iso_before(ABORT_LOOKBACK_SECONDS))),
        "ScanIndexForward": False,
    }
    for _page in range(MAX_INPUT_PAGES):
        response = clients.inputs_table.query(**kwargs)
        for row in response.get("Items", []):
            if (row.get("workflowId") == SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
                    and row.get("workflowDatabaseId") == GLOBAL_DATABASE and row.get("workflowExecutionId")):
                ids.setdefault(str(row["workflowExecutionId"]), None)
        if "LastEvaluatedKey" not in response or len(ids) > stop_after:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    return list(ids)


def _read_payload(response: Dict[str, Any]) -> Dict[str, Any]:
    payload = response.get("Payload")
    raw = payload.read() if hasattr(payload, "read") else payload
    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _abort_execution(clients: AssetSyncClients, execution_id: str) -> None:
    """Abort one run. 200 (aborted or already ended) and 404 (unknown) are done. 400 (a record that ended in the
    meantime, or a SKIPPED one with nothing to stop) is logged and done. A throttle, a 5xx or a function error
    raises ``AbortFailed``; any other status is logged and not retried (the commit guard refuses a stale commit)."""
    response = clients.lambda_client.invoke(
        FunctionName=os.environ["EXECUTION_ABORT_FUNCTION_NAME"], InvocationType="RequestResponse",
        Payload=json.dumps(build_abort_event(execution_id)).encode("utf-8"))
    if response.get("FunctionError"):
        raise AbortFailed(f"the abort of execution {execution_id} failed in the function")
    answer = _read_payload(response)
    status = answer.get("statusCode")
    if isinstance(status, bool) or not isinstance(status, int):
        raise AbortFailed(f"the abort of execution {execution_id} gave no status")
    if status in (200, 404):
        return
    if status == 429 or status >= 500:
        raise AbortFailed(f"the abort of execution {execution_id} answered {status}")
    logger.info(f"Abort of execution {execution_id} answered {status}; nothing more to stop")


def _abort_catalog_runs(clients: AssetSyncClients, database_id: str, asset_id: str, record: Optional[dict],
                        window: int = 0) -> int:
    """Abort the runs of one window of ``MAX_ABORTS_PER_PASS`` ids, newest first. The first deregister pass aborts window
    0 and the second pass window 1, so an asset with more runs than one pass takes loses the rest within a minute."""
    ids = _catalog_execution_ids(clients, database_id, asset_id, record, window)
    start = window * MAX_ABORTS_PER_PASS
    if len(ids) > start + MAX_ABORTS_PER_PASS:
        logger.warning(f"{len(ids)} catalog runs for asset {asset_id} in database {database_id}; aborting "
                       f"{MAX_ABORTS_PER_PASS} in this pass")
    ids = ids[start:start + MAX_ABORTS_PER_PASS]
    for execution_id in ids:
        _abort_execution(clients, execution_id)
    return len(ids)


# --------------------------------------------------------------------------------------------------------------
# Step 3: Glue
# --------------------------------------------------------------------------------------------------------------

def _glue_code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _delete_file_index_partition(clients: AssetSyncClients, database_id: str, asset_id: str) -> None:
    """``BatchDeletePartition`` of the asset's ``file_index`` partition (values ``[dbKey, assetKey]``), at most 25
    per call, checking ``Errors``. A partition, table or database that is already gone is done."""
    values = [[db_key(database_id), asset_key(database_id, asset_id)]]
    for start in range(0, len(values), _PARTITION_BATCH):
        try:
            response = clients.glue.batch_delete_partition(
                DatabaseName=os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"], TableName=FILE_INDEX_TABLE,
                PartitionsToDelete=[{"Values": v} for v in values[start:start + _PARTITION_BATCH]])
        except ClientError as error:
            if _glue_code(error) == "EntityNotFoundException":
                continue
            raise
        codes = [(entry.get("ErrorDetail") or {}).get("ErrorCode") for entry in response.get("Errors") or []]
        bad = [code for code in codes if code != "EntityNotFoundException"]
        if bad:
            raise RuntimeError(f"BatchDeletePartition reported {len(bad)} error(s): {sorted(set(map(str, bad)))}")


def _delete_glue_table(clients: AssetSyncClients, name: str) -> None:
    try:
        clients.glue.delete_table(DatabaseName=os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"], Name=name)
    except ClientError as error:
        if _glue_code(error) != "EntityNotFoundException":
            raise


def _row_table_names(clients: AssetSyncClients, database_id: str, asset_id: str, key: str) -> List[str]:
    """The Glue names ``a_{assetKey}_{table}`` of the ``TABLE#`` rows, ``file_index`` left out. A row whose name is
    not a valid table name is skipped (logged): Glue is never asked to delete a name built from other text."""
    names: List[str] = []
    for row in dataCatalogState.query_table_records(clients.state_table, database_id, asset_id):
        table = str(row.get("recordKey", ""))[len("TABLE#"):]
        if table == FILE_INDEX_TABLE:
            continue
        if not _TABLE_NAME.match(table):
            logger.warning(f"Skipping a TABLE# record with an invalid name for asset {asset_id}")
            continue
        names.append(f"a_{key}_{table}")
    return names


def _listed_table_names(clients: AssetSyncClients, key: str) -> List[str]:
    """Every Glue table of the add-on database named ``a_{assetKey}_*`` (the second pass), found by prefix so a
    table no ``TABLE#`` row names is found too."""
    prefix = f"a_{key}_"
    names: List[str] = []
    kwargs: Dict[str, Any] = {"DatabaseName": os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"],
                              "Expression": f"{prefix}.*"}
    for _page in range(_GLUE_PAGE_LIMIT_PAGES):
        try:
            response = clients.glue.get_tables(**kwargs)
        except ClientError as error:
            if _glue_code(error) == "EntityNotFoundException":
                return names
            raise
        names.extend(item["Name"] for item in response.get("TableList", []) if str(item.get("Name", "")).startswith(prefix))
        token = response.get("NextToken")
        if not token:
            return names
        kwargs["NextToken"] = token
    raise RuntimeError("the table listing did not end within its page bound")


def _clean_glue(clients: AssetSyncClients, database_id: str, asset_id: str, second_pass: bool) -> None:
    key = asset_key(database_id, asset_id)
    _delete_file_index_partition(clients, database_id, asset_id)
    names: Dict[str, None] = {name: None for name in _row_table_names(clients, database_id, asset_id, key)}
    if second_pass:
        names.update({name: None for name in _listed_table_names(clients, key)})
    for name in names:
        _delete_glue_table(clients, name)


# --------------------------------------------------------------------------------------------------------------
# Steps 4 and 5, the lease and the audit record
# --------------------------------------------------------------------------------------------------------------

def _send_second_pass(clients: AssetSyncClients, database_id: str, asset_id: str) -> None:
    clients.sqs.send_message(
        QueueUrl=os.environ["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"],
        MessageBody=json.dumps(asset_reconcile_body(database_id, asset_id, 2)),
        DelaySeconds=SECOND_PASS_DELAY_SECONDS)


def _audit(operation: str, database_id: str, asset_id: str, failed: bool = False) -> None:
    """One audit record per call that wrote. Best effort: an audit problem never fails the record."""
    ctx = current_audit_context()
    if ctx is None:
        return
    log_action(ctx.event, AUDIT_ACTION, outcome="failed" if failed else "success",
               reason="internal" if failed else None, database_id=database_id, asset_id=asset_id,
               details={"operation": operation})


class _Lease:
    """The commit lease held while Glue and the rows are cleaned, so a commit or prune cannot interleave
    with the cleanup. A lease another owner holds raises ``CommitLeaseHeld``; the record is redelivered."""

    def __init__(self, clients: AssetSyncClients, database_id: str, asset_id: str):
        self.clients, self.database_id, self.asset_id = clients, database_id, asset_id
        self.owner = f"assetSync-{uuid.uuid4().hex}"

    def __enter__(self) -> "_Lease":
        if not dataCatalogState.acquire_commit_lease(self.clients.state_table, self.database_id, self.asset_id,
                                                     self.owner, int(_now_epoch())):
            raise CommitLeaseHeld(f"{self.database_id}:{self.asset_id}")
        return self

    def __exit__(self, *_exc: Any) -> bool:
        try:
            dataCatalogState.release_commit_lease(self.clients.state_table, self.database_id, self.asset_id,
                                                  self.owner)
        except Exception as error:  # noqa: BLE001 - the lease expires on its own
            logger.warning(f"The commit lease was not released: {exception_log_summary(error)}")
        return False


# --------------------------------------------------------------------------------------------------------------
# reconcile_asset
# --------------------------------------------------------------------------------------------------------------

def _read_asset_rows(clients: AssetSyncClients, database_id: str, asset_id: str) -> Tuple[Optional[dict], Optional[dict]]:
    live = clients.asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                        ConsistentRead=True).get("Item")
    deleted = clients.asset_table.get_item(Key={"databaseId": f"{database_id}{DELETED_SUFFIX}", "assetId": asset_id},
                                           ConsistentRead=True).get("Item")
    return live, deleted


def _partition_has_rows(clients: AssetSyncClients, database_id: str, asset_id: str) -> bool:
    response = clients.state_table.query(
        KeyConditionExpression="#p = :p", ExpressionAttributeNames={"#p": "databaseId:assetId"},
        ExpressionAttributeValues={":p": dataCatalogState.partition_key(database_id, asset_id)},
        ConsistentRead=True, Limit=1)
    return bool(response.get("Items"))


def _cleanup_pass(clients: AssetSyncClients, database_id: str, asset_id: str, record: Optional[dict], gone: bool,
                  work: _Work) -> str:
    """The second pass: the Glue cleanup again, plus the table listing by prefix, and for a permanently
    deleted asset the rows again. It leaves the record's state alone."""
    work.wrote = True
    # The runs past the first pass's cap (an asset that launched more than ``MAX_ABORTS_PER_PASS`` catalog runs in the
    # look-back window): the second pass aborts the next window, newest first.
    _abort_catalog_runs(clients, database_id, asset_id, record, window=1)
    if record is not None:
        with _Lease(clients, database_id, asset_id):
            _clean_glue(clients, database_id, asset_id, second_pass=True)
    else:
        _clean_glue(clients, database_id, asset_id, second_pass=True)
    if gone:
        dataCatalogState.delete_partition(clients.state_table, database_id, asset_id)
    return RESULT_CLEANED


def _deregister(clients: AssetSyncClients, database_id: str, asset_id: str, record: dict, cause: str,
                gone: bool, work: _Work) -> str:
    """A permanently deleted asset runs the same steps and then deletes the partition; its
    record is put in ``deregistering`` first as well, so a commit that is still on its way is refused by its guard."""
    state = record.get("state")
    generation_record = record
    if state != dataCatalogState.STATE_DEREGISTERING or record.get("deregisterCause") != cause:
        new_generation = _put_state(clients, database_id, asset_id, record, dataCatalogState.STATE_DEREGISTERING,
                                    cause, drop_registration=True)
        generation_record = {**record, "generation": new_generation}
        work.wrote = True
    _abort_catalog_runs(clients, database_id, asset_id, record)
    with _Lease(clients, database_id, asset_id):
        _clean_glue(clients, database_id, asset_id, second_pass=False)
        _send_second_pass(clients, database_id, asset_id)
        if gone:
            dataCatalogState.delete_partition(clients.state_table, database_id, asset_id)
            return RESULT_GONE
        _put_state(clients, database_id, asset_id, generation_record, dataCatalogState.STATE_DEREGISTERED)
    return RESULT_DEREGISTERED


def _reconcile_once(clients: AssetSyncClients, database_id: str, asset_id: str, deregister_pass: int,
                    work: _Work) -> str:
    live, deleted = _read_asset_rows(clients, database_id, asset_id)
    record = dataCatalogState.get_asset_record(clients.state_table, database_id, asset_id)
    desired, cause = derive_desired_state(live, deleted)
    state = (record or {}).get("state")

    if desired == DESIRED_ENABLED:
        if deregister_pass == 2:
            return RESULT_UNCHANGED
        return _enable_asset(clients, database_id, asset_id, record, live, work)

    if deregister_pass == 2:
        if state in (dataCatalogState.STATE_ENABLING, dataCatalogState.STATE_ENABLED):
            return RESULT_UNCHANGED
        return _cleanup_pass(clients, database_id, asset_id, record, desired == DESIRED_GONE, work)

    if desired == DESIRED_DEREGISTERED:
        if record is None or state == dataCatalogState.STATE_DEREGISTERED:
            return RESULT_UNCHANGED
        return _deregister(clients, database_id, asset_id, record, cause or CAUSE_CAPABILITY_REMOVED, False, work)

    # gone: an asset that was never catalogued has nothing to remove, however many such assets are deleted.
    if record is None:
        if not _partition_has_rows(clients, database_id, asset_id):
            return RESULT_UNCHANGED
        work.wrote = True
        _abort_catalog_runs(clients, database_id, asset_id, None)
        _clean_glue(clients, database_id, asset_id, second_pass=False)
        _send_second_pass(clients, database_id, asset_id)
        dataCatalogState.delete_partition(clients.state_table, database_id, asset_id)
        return RESULT_GONE
    return _deregister(clients, database_id, asset_id, record, CAUSE_DELETED, True, work)


def reconcile_asset(database_id: str, asset_id: str, deregister_pass: int = 1, cool_down: bool = False) -> str:
    """Move one asset's catalog state to the state its rows ask for. Returns ``"deregistered"`` (steps 1 to 5 ran),
    ``"gone"`` (steps 2 to 4 and ``delete_partition`` ran), ``"cleaned"`` (a second-pass cleanup ran),
    ``"unchanged"`` (nothing to do; nothing is written and Glue is not called), or, for a desired ``enabled`` state,
    the value of ``_enable_asset``; ``cool_down`` (set for a reconcile an asset-table write caused) makes an
    asset whose last whole-asset run failed minutes ago answer ``coolingDown`` instead of starting another run. A write that loses its generation race is read again, up to
    ``MAX_RECONCILE_ATTEMPTS`` times, then ``ReconcileConflict`` is raised."""
    if not _valid_database_id(database_id) or not _valid_asset_id(asset_id):
        raise ValueError("databaseId or assetId is not a valid id")
    clients = asset_sync_clients()
    work = _Work()
    work.cool_down = cool_down
    result = None
    try:
        for _attempt in range(MAX_RECONCILE_ATTEMPTS):
            try:
                result = _reconcile_once(clients, database_id, asset_id, deregister_pass, work)
                break
            except _GenerationConflict:
                continue
        else:
            raise ReconcileConflict(f"{database_id}:{asset_id}")
    except Exception:
        if work.wrote:
            _audit(work.operation or (RESULT_CLEANED if deregister_pass == 2 else RESULT_DEREGISTERED), database_id,
                   asset_id, failed=True)
        raise
    if work.wrote and result in (RESULT_DEREGISTERED, RESULT_GONE, RESULT_CLEANED) + ENABLE_RESULTS:
        _audit(result, database_id, asset_id)
    return result


# --------------------------------------------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------------------------------------------

def _attribute_text(attribute: Any) -> Optional[str]:
    return attribute.get("S") if isinstance(attribute, dict) and isinstance(attribute.get("S"), str) else None


def _image_has_capability(image: Any) -> bool:
    attribute = (image or {}).get("assetCapabilities") if isinstance(image, dict) else None
    values = attribute.get("L") if isinstance(attribute, dict) else None
    return any(_attribute_text(item) == DATA_CATALOG_INDEXABLE_CAPABILITY_ID for item in values or [])


def _stream_ids(message: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    keys = (message.get("dynamodb") or {}).get("Keys") or {}
    database_id, asset_id = _attribute_text(keys.get("databaseId")), _attribute_text(keys.get("assetId"))
    if database_id is None or asset_id is None:
        return None
    if database_id.endswith(DELETED_SUFFIX):
        database_id = database_id[:-len(DELETED_SUFFIX)]
    return database_id, asset_id


def _from_asset_table(message: Dict[str, Any]) -> bool:
    match = _ASSET_TABLE_ARN.search(str(message.get("eventSourceARN") or ""))
    return bool(match) and match.group(1) == asset_table_name


def _modify_agrees_with_record(message: Dict[str, Any], database_id: str, asset_id: str) -> bool:
    """A MODIFY whose new image agrees with the ``ASSET`` record (the capability present on an ``enabled``
    record, or absent on a missing or ``deregistered`` one) changes nothing the reconciler reads; most asset writes
    are provenance stamps. It costs one catalog-state read and no Glue call."""
    if message.get("eventName") != "MODIFY":
        return False
    clients = asset_sync_clients()
    record = dataCatalogState.get_asset_record(clients.state_table, database_id, asset_id)
    state = (record or {}).get("state")
    if _image_has_capability((message.get("dynamodb") or {}).get("NewImage")):
        return state == dataCatalogState.STATE_ENABLED
    return record is None or state == dataCatalogState.STATE_DEREGISTERED


def process_stream_record(message: Dict[str, Any]) -> Optional[str]:
    """Handle one asset-table stream record. ``None`` for a record of another table; ``"unchanged"`` when the early
    exit of ``_modify_agrees_with_record`` applies; otherwise the result of ``reconcile_asset``. A record that
    carries no valid ids raises ``ValueError``."""
    if not _from_asset_table(message):
        return None
    ids = _stream_ids(message)
    if ids is None or not _valid_database_id(ids[0]) or not _valid_asset_id(ids[1]):
        raise ValueError("an asset stream record carries no valid ids")
    database_id, asset_id = ids
    if _modify_agrees_with_record(message, database_id, asset_id):
        return RESULT_UNCHANGED
    result = reconcile_asset(database_id, asset_id, cool_down=True)
    if result == RESULT_LEASE_HELD and _defer_for_lease(database_id, asset_id, 0):
        return RESULT_LEASE_DEFERRED
    return result


def _defer_for_lease(database_id: str, asset_id: str, waits: int) -> bool:
    """Send the asset's reconcile body again after ``LEASE_WAIT_SECONDS`` (a fresh message, so the queue's receive
    count starts over) while ``waits`` is under ``MAX_LEASE_WAITS``. ``False`` means the record is reported instead."""
    if waits >= MAX_LEASE_WAITS:
        return False
    asset_sync_clients().sqs.send_message(
        QueueUrl=os.environ["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"],
        MessageBody=json.dumps(asset_reconcile_body(database_id, asset_id, lease_waits=waits + 1)),
        DelaySeconds=LEASE_WAIT_SECONDS)
    return True


def _on_stream(message: Dict[str, Any]) -> bool:
    # A lease held by a commit or prune is waited out (``_defer_for_lease``); only the wait bound reports the record.
    return process_stream_record(message) != RESULT_LEASE_HELD


def _on_reconcile(body: Dict[str, Any]) -> bool:
    kind = body.get("reconcileType")
    if kind == RECONCILE_TYPE_FILE:
        return True
    if kind != RECONCILE_TYPE_ASSET:
        logger.error("A reconcile record has an unknown reconcileType")
        return False
    database_id, asset_id = body.get("databaseId"), body.get("assetId")
    if not _valid_database_id(database_id) or not _valid_asset_id(asset_id):
        logger.error("A reconcile record carries no valid ids")
        return False
    second = body.get("deregisterPass")
    result = reconcile_asset(database_id, asset_id, 2 if second == 2 and not isinstance(second, bool) else 1)
    if result != RESULT_LEASE_HELD:
        return True
    waits = body.get("leaseWaits")
    return _defer_for_lease(database_id, asset_id, waits if isinstance(waits, int) and not isinstance(waits, bool)
                            and waits >= 0 else 0)


def _handle_delete_superseded(raw_body: Any, body: Dict[str, Any]) -> None:
    """Re-send the message while ``notBefore`` is in the future (a grace above SQS's 900 s maximum delay);
    otherwise invoke prune ``deleteSuperseded``, which deletes only entries past the grace."""
    database_id, asset_id, not_before = parse_delete_superseded(body, _now_epoch())
    clients = asset_sync_clients()
    now = int(_now_epoch())
    if now < not_before:
        clients.sqs.send_message(
            QueueUrl=os.environ["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"],
            MessageBody=raw_body if isinstance(raw_body, str) else json.dumps(body),
            DelaySeconds=min(MAX_SQS_DELAY_SECONDS, not_before - now))
        return
    # Asynchronous: a prune of a large asset can run for 900 s, and a synchronous call would hold this invocation (and
    # the other records of its batch) for that long. The operation is level-triggered and idempotent, a failure to
    # hand it over is reported (the record is redelivered), and a run that fails after it was accepted is repaired
    # by the next prune or the reconcile sweep, which backs the message up.
    response = clients.lambda_client.invoke(
        FunctionName=os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"], InvocationType="Event",
        Payload=json.dumps({"operation": DELETE_SUPERSEDED_KIND, "databaseId": database_id,
                            "assetId": asset_id}).encode("utf-8"))
    if response.get("FunctionError") or response.get("StatusCode") != 202:
        raise PruneHandoverFailed(f"prune {DELETE_SUPERSEDED_KIND} was not accepted")


def _handle_continue_run(body: Dict[str, Any]) -> None:
    """A capped catalog run left files for a later run (``{kind: "continueRun", databaseId, assetId}``): request the
    asset's next whole-asset run now instead of waiting for the reconcile sweep. A missing, deregistering or
    deregistered record launches nothing. The request is deduplicated by the asset's waiting-run marker."""
    database_id, asset_id = body.get("databaseId"), body.get("assetId")
    if not _valid_database_id(database_id) or not _valid_asset_id(asset_id):
        raise InvalidAssetSyncMessage("continueRun carries no valid ids")
    clients = asset_sync_clients()
    record = dataCatalogState.get_asset_record(clients.state_table, database_id, asset_id)
    if not record or record.get("state") in (dataCatalogState.STATE_DEREGISTERING, dataCatalogState.STATE_DEREGISTERED):
        return
    try:
        _send_run(clients, database_id, asset_id, "coalesced")
    except dataCatalogState.CatalogRecordMissingError:
        return


def _top_level_kind(record: Any) -> Tuple[bool, Any, Optional[Dict[str, Any]]]:
    """``(has_kind, body_text, body)`` of an SQS record whose body is a JSON object with a top-level ``kind``."""
    raw = record.get("body") if isinstance(record, dict) else None
    try:
        body = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else None
    except (ValueError, TypeError, RecursionError):
        return False, raw, None
    if isinstance(body, dict) and "kind" in body:
        return True, raw, body
    return False, raw, None


def _seconds_left(context: Any) -> Optional[float]:
    try:
        return int(context.get_remaining_time_in_millis()) / 1000.0
    except Exception:  # noqa: BLE001 - a direct or test invocation has no clock
        return None


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Dict[str, Any]:
    logger.info(event_log_summary(event))
    records = [r for r in ((event.get("Records") or []) if isinstance(event, dict) else []) if isinstance(r, dict)]
    failed: Set[str] = set()
    skipped = 0
    for record in records:
        identifier = batch_item_identifier(record)
        left = _seconds_left(context)
        if left is not None and left < MIN_SECONDS_TO_START_RECORD:
            failed.add(identifier)  # not started: redelivered, so a slow record cannot time out the rest
            skipped += 1
            continue
        has_kind, raw, body = _top_level_kind(record)
        if not has_kind:
            _successes, walked = walk_with_failures(
                {"Records": [record]}, {"dynamodb": _on_stream, "reconcile": _on_reconcile})
            failed.update(item["itemIdentifier"] for item in walked)
            continue
        try:
            if body.get("kind") == CONTINUE_RUN_KIND:
                _handle_continue_run(body)
            elif body.get("kind") != DELETE_SUPERSEDED_KIND:
                raise InvalidAssetSyncMessage("unknown kind")
            else:
                _handle_delete_superseded(raw, body)
        except Exception as error:  # noqa: BLE001 - the queue redelivers the record
            logger.error(f"Record {identifier or '(no id)'} failed: {exception_log_summary(error)}")
            failed.add(identifier)
    if skipped:
        logger.warning(f"{skipped} record(s) not started: under {MIN_SECONDS_TO_START_RECORD} s left")
    failures = [{"itemIdentifier": batch_item_identifier(r)} for r in records
                if batch_item_identifier(r) and batch_item_identifier(r) in failed]
    if failures:
        logger.warning(failed_records_log_line(failures))
    if any(not identifier for identifier in failed):
        logger.error("A failed record has no identifier and cannot be reported")
    return {"batchItemFailures": failures}
