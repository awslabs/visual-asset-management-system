#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""ResolveSchemaTask: resolve or infer the schema, list the files, and the run.

The run's files are the asset's own: a key that a nested asset's location holds, a key whose path has an empty
segment, ``.vams-catalog/``, previews, reserved folders and folder markers are not files of the run. Keys come from
``dataCatalogKeys`` and ``catalogPlan``; nothing here builds a key or a ``relativeFileKey`` by hand.

The step writes four objects under the run's auxiliary prefix, ``catalog-plan/``: the plan items, the hint
refreshes, the empty-segment skips and the planning schema document. The returned state is small whatever the asset
holds. When the schema is inferred and its hash changed the step writes the asset's
``.vams-catalog/schema.json`` as a direct stamped write: ``catalogInference.validated_schema_bytes`` of the
planning document with its ``writtenBy`` stamp, and reports the write as ``schema.schemaWrite``. A retry of the step
finds its own write (the current version names this execution) and reports it without writing again.
"""

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from boto3.dynamodb.conditions import Key

from botocore.exceptions import ClientError

import catalogClients
import catalogFailures
import catalogLayout
import catalogPlan
import catalogResolve
import catalogState
import catalogWrites
import dataCatalogKeys
import executionLogKeys
import manifestHelper
from catalogConstants import (ERROR_CATALOG_FOLDER_CONFLICT, LISTING_SKIPS_MAX, RUN_ITEMS_MAX_DEFAULT,
                              SKIP_EMPTY_SEGMENT, SKIP_LEFT_FOR_LATER_RUN,
                              TASK_FAILURE_ERROR)
from catalogInference import infer_schema, match_table, validated_schema_bytes
from catalogOutcome import recorded_failure
from catalogSchema import CatalogSchemaInvalid, parse_catalog_schema
from s3MetadataEncoding import decode_metadata
from customLogging.logger import safeLogger

logger = safeLogger(service="ResolveSchema")

AUXILIARY_BUCKET_NAME = os.environ["ASSET_AUXILIARY_BUCKET_NAME"]
ASSET_TABLE_NAME = os.environ["ASSET_STORAGE_TABLE_NAME"]
STATE_TABLE_NAME = os.environ["ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME"]
# The most Map items one run plans (the state machine's ItemReader caps at the same value). The CDK derives it from the
# Map concurrency so the Map ends well inside the 20,700 s machine timeout; files past it are left for a later run.
RUN_ITEMS_MAX = max(1, int(os.environ.get("DATA_CATALOG_RUN_ITEMS_MAX") or RUN_ITEMS_MAX_DEFAULT))
# With the Fargate extractor: the most Fargate-routed items (files above the Lambda size limit) one run plans; they
# take the Map's first wave. 0 without the extractor.
RUN_FARGATE_ITEMS_MAX = max(0, int(os.environ.get("DATA_CATALOG_RUN_FARGATE_ITEMS_MAX") or 0))
FARGATE_SIZE_LIMIT_BYTES = (
    int(os.environ.get("DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB") or 2048) * 1024 * 1024
    if os.environ.get("DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR") == "true" else None)

s3 = catalogClients.client("s3")
state_table = catalogClients.table(STATE_TABLE_NAME)
asset_table = catalogClients.table(ASSET_TABLE_NAME)

PLAN_FOLDER = "catalog-plan/"
# Every object a catalog run keeps in the auxiliary bucket is under this prefix (its role writes nowhere else).
CATALOG_RUN_PREFIX = "pipelines/system-asset-data-catalog/"
ITEMS_NAME = "items.json"
HINT_REFRESH_NAME = "hint-refresh.json"
LISTING_SKIPS_NAME = "listing-skips.json"
INFERENCE_SKIPS_NAME = "inference-skips.json"
LATER_RUN_NAME = "left-for-later-run.json"
UNMATCHED_MAX = 10000
CAUSE_PLAN_FAILED = "The catalog plan could not be built."
SCHEMA_NAME = "schema.json"
MAP_RESULTS_FOLDER = "map-results/"
WHOLE_ASSET_KEY = "/"
CAUSE_FOLDER_CONFLICT = "The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json."
# The stamp keys of a copy, move, rename or revert that name the source version (backend s3MetadataKeys.py).
STAMP_DATABASE_KEY = "vams-changedatabaseidfrom"
STAMP_ASSET_KEY = "vams-changeassetidfrom"
STAMP_PATH_KEY = "vams-changeassetfilepathfrom"
STAMP_VERSION_KEY = "vams-changeassetfileversionfrom"
CHECKSUM_FIELDS = (("ChecksumSHA256", "SHA256"), ("ChecksumSHA1", "SHA1"), ("ChecksumCRC32C", "CRC32C"),
                   ("ChecksumCRC64NVME", "CRC64NVME"), ("ChecksumCRC32", "CRC32"))


class AuxiliaryPrefixInvalid(Exception):
    """The run's auxiliary prefix does not name the deployment's auxiliary bucket."""


class SchemaFileChanged(Exception):
    """``.vams-catalog/schema.json`` changed (or appeared) between this step's read and its write: the conditional put
    answered 412 and nothing was written. The run fails through the error handler; the change that caused it (an
    upload or a concurrent run) starts the next run, which resolves the new file."""


def _error_code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------------------------------------------
# Reads of the asset
# ---------------------------------------------------------------------------------------------------------------

def content_identity(head: Dict[str, Any]) -> Optional[str]:
    """The full-object checksum of a ``HeadObject`` answer made with ``ChecksumMode="ENABLED"``, as
    ``ALGORITHM:value``, or ``None``. The ETag is never identity, and a composite (checksum of checksums) value of
    a multipart upload is not a full-object checksum, so it is not used."""
    if head.get("ChecksumType") == "COMPOSITE":
        return None
    for field_name, algorithm in CHECKSUM_FIELDS:
        value = head.get(field_name)
        if value and "-" not in value:
            return f"{algorithm}:{value}"
    return None


class AssetReaders:
    """The two readers ``infer_schema`` takes, over one bucket and root. Every read pins the listed version. A
    failed read raises (the caller wraps it as ``InferenceReadError``): it is never a data condition."""

    def __init__(self, client: Any, bucket: str, asset_root: str):
        self.client, self.bucket, self.asset_root = client, bucket, asset_root

    def _get(self, listed: Any, byte_range: str) -> bytes:
        arguments: Dict[str, Any] = {"Bucket": self.bucket,
                                     "Key": dataCatalogKeys.object_key(self.asset_root, listed.relative_key),
                                     "Range": byte_range}
        if listed.version_id:
            arguments["VersionId"] = listed.version_id
        try:
            return self.client.get_object(**arguments)["Body"].read()
        except ClientError as error:
            if _error_code(error) == "InvalidRange":  # the range starts at or past the end of the object
                return b""
            raise

    def read_range(self, listed: Any, start: int, end: int) -> bytes:
        if end <= start:
            return b""
        return self._get(listed, f"bytes={max(0, start)}-{end - 1}")

    def read_object(self, listed: Any, max_bytes: int) -> bytes:
        if max_bytes <= 0:
            return b""
        return self._get(listed, f"bytes=0-{max_bytes - 1}")


class S3ReuseLookup:
    """The reads ``catalogPlan.build_plan`` makes to find a source whose parts a file can reuse."""

    def __init__(self, client: Any, bucket: str, asset_root: str, state: Any, assets: Any):
        self.client, self.bucket, self.asset_root, self.state, self.assets = client, bucket, asset_root, state, assets

    def _head(self, relative_key: str, version_id: str, checksum: bool) -> Optional[Dict[str, Any]]:
        arguments: Dict[str, Any] = {"Bucket": self.bucket,
                                     "Key": dataCatalogKeys.object_key(self.asset_root, relative_key)}
        if version_id:
            arguments["VersionId"] = version_id
        if checksum:
            arguments["ChecksumMode"] = "ENABLED"
        try:
            return self.client.head_object(**arguments)
        except ClientError as error:
            if _error_code(error) in ("404", "NoSuchKey", "NoSuchVersion", "NotFound"):
                return None
            raise

    def content_identity(self, relative_key: str, version_id: str) -> Optional[str]:
        head = self._head(relative_key, version_id, True)
        return content_identity(head) if head else None

    def source_stamp(self, relative_key: str, version_id: str) -> Optional[Dict[str, str]]:
        head = self._head(relative_key, version_id, False)
        metadata = decode_metadata({str(k).lower(): str(v) for k, v in ((head or {}).get("Metadata") or {}).items()})
        values = [metadata.get(name) for name in (STAMP_DATABASE_KEY, STAMP_ASSET_KEY, STAMP_PATH_KEY,
                                                  STAMP_VERSION_KEY)]
        if not all(values):
            return None
        return {"databaseId": values[0], "assetId": values[1], "relativeFileKey": values[2], "versionId": values[3]}

    def source_row(self, database_id: str, asset_id: str, relative_key: str, version_id: str
                   ) -> Optional[Dict[str, Any]]:
        try:
            record_key = dataCatalogKeys.file_record_key(relative_key, version_id)
        except ValueError:
            return None
        key = {catalogState.PARTITION_ATTRIBUTE: catalogState.partition_key(database_id, asset_id),
               catalogState.SORT_ATTRIBUTE: record_key}
        return self.state.get_item(Key=key, ConsistentRead=True).get("Item")

    def _source_root(self, source: Dict[str, str]) -> Optional[str]:
        """The folder root of the source asset when it is in this run's bucket, else ``None``: parts are copied
        inside one bucket."""
        row = self.assets.get_item(Key={"databaseId": source["databaseId"], "assetId": source["assetId"]},
                                   ConsistentRead=True).get("Item")
        if not row:
            return None
        bucket = row.get("locationBucket")
        if bucket and bucket != self.bucket:
            return None
        try:
            return catalogLayout.asset_root(row)
        except ValueError:
            return None

    def part_locations(self, row: Dict[str, Any], source: Dict[str, str]) -> Optional[Dict[str, str]]:
        """``{table: folder key prefix}`` of every pipeline-owned table of ``row`` whose parts for this source file
        are readable (a ``ListObjectsV2`` of ``folder + part-{sourceKey}-``, one key), from the table's current
        Location or the row's ``retainedLocations``. ``None`` when any table's parts cannot be read, or the row names
        no pipeline-owned table."""
        root = self._source_root(source)
        if root is None:
            return None
        part_prefix = "part-" + dataCatalogKeys.source_key(source["relativeFileKey"]) + "-"
        retained = row.get("retainedLocations") or {}
        found: Dict[str, str] = {}
        for table_name in row.get("tableNames") or []:
            record = self.state.get_item(
                Key={catalogState.PARTITION_ATTRIBUTE: catalogState.partition_key(source["databaseId"],
                                                                                  source["assetId"]),
                     catalogState.SORT_ATTRIBUTE: f"TABLE#{table_name}"}, ConsistentRead=True).get("Item")
            if record is not None and record.get("source") != "extract":
                continue  # an inPlace or catalog table holds no parts of this file
            candidates = [location for location in (retained.get(table_name),
                                                    (record or {}).get("location")) if location]
            for location in candidates:
                folder = root + location
                listing = self.client.list_objects_v2(Bucket=self.bucket, Prefix=folder + part_prefix, MaxKeys=1)
                if listing.get("KeyCount", len(listing.get("Contents") or [])) > 0:
                    found[table_name] = folder
                    break
            else:
                return None
        return found or None


# ---------------------------------------------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------------------------------------------

def _aux_location(aux_run_prefix: str) -> Tuple[str, str]:
    bucket, key = manifestHelper.parse_s3_uri(aux_run_prefix)
    if not bucket or bucket != AUXILIARY_BUCKET_NAME or not key.startswith(CATALOG_RUN_PREFIX):
        raise AuxiliaryPrefixInvalid("the run's auxiliary prefix is not under the auxiliary bucket")
    return bucket, key if key.endswith("/") else key + "/"


def _put_json(bucket: str, key: str, value: Any) -> None:
    s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(value, separators=(",", ":")).encode("utf-8"),
                  ContentType="application/json")


def _list_latest_versions(bucket: str, asset_root: str) -> List[Dict[str, Any]]:
    """Every latest, non-delete-marker version under the asset root: ``ListObjectVersions`` only, so each file is
    pinned to the version that was latest when the run listed it."""
    versions: List[Dict[str, Any]] = []
    arguments: Dict[str, Any] = {"Bucket": bucket, "Prefix": asset_root}
    while True:
        page = s3.list_object_versions(**arguments)
        versions.extend(v for v in page.get("Versions") or [] if v.get("IsLatest"))
        if not page.get("IsTruncated"):
            return versions
        arguments["KeyMarker"] = page.get("NextKeyMarker")
        if page.get("NextVersionIdMarker"):
            arguments["VersionIdMarker"] = page["NextVersionIdMarker"]
        else:
            arguments.pop("VersionIdMarker", None)


def _file_rows(database_id: str, asset_id: str) -> Dict[str, List[Dict[str, Any]]]:
    """The asset's ``FILE#`` rows (every page) and at most ``FAILED_MARKERS_MAX`` failed-file markers
    (``FAILED#``), by ``relativeFileKey``. The commit never writes more markers than that per asset."""
    rows: Dict[str, List[Dict[str, Any]]] = {}
    for item in _query_file_rows(database_id, asset_id, catalogPlan.FILE_RECORD_PREFIX):
        rows.setdefault(item.get("relativeFileKey", ""), []).append(item)
    for item in _query_file_rows(database_id, asset_id, catalogPlan.FAILED_RECORD_PREFIX,
                                 limit=catalogFailures.FAILED_MARKERS_MAX):
        rows.setdefault(item.get("relativeFileKey", ""), []).append(item)
    return rows


def _query_file_rows(database_id: str, asset_id: str, prefix: str = catalogPlan.FILE_RECORD_PREFIX,
                     limit: Optional[int] = None):
    arguments: Dict[str, Any] = {"KeyConditionExpression": Key(catalogState.PARTITION_ATTRIBUTE).eq(
        catalogState.partition_key(database_id, asset_id)) & Key(catalogState.SORT_ATTRIBUTE).begins_with(
        prefix), "ConsistentRead": True}
    returned = 0
    while True:
        if limit is not None:
            arguments["Limit"] = limit - returned
        page = state_table.query(**arguments)
        for item in page.get("Items") or []:
            returned += 1
            yield item
        if limit is not None and returned >= limit:
            return
        if not page.get("LastEvaluatedKey"):
            return
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _previous_document(asset_record: Optional[Dict[str, Any]], schema_file: Optional[Any], bucket: str,
                       asset_root: str) -> Optional[Dict[str, Any]]:
    """The document the last commit registered: ``.vams-catalog/schema.json`` at the ``ASSET`` record's
    ``schemaVersionId`` (the current file when that is its version). ``None`` when it cannot be read or is invalid."""
    version_id = (asset_record or {}).get("schemaVersionId")
    if not version_id:
        return None
    try:
        if schema_file is not None and schema_file.version_id == version_id:
            return parse_catalog_schema(schema_file.raw)
        response = s3.get_object(Bucket=bucket, Key=asset_root + catalogResolve.SCHEMA_RELATIVE_KEY,
                                 VersionId=version_id)
        return parse_catalog_schema(response["Body"].read())
    except ClientError as error:
        if _error_code(error) in ("NoSuchKey", "NoSuchVersion", "404"):
            return None
        raise
    except CatalogSchemaInvalid:
        return None


def _single_file(run: Dict[str, Any], state: Dict[str, Any], bucket: str, root: str
                 ) -> Tuple[List[catalogPlan.PlanFile], List[str], List[str]]:
    """The one file of a single-file run: ``(files, empty_segment_paths, all_keys)``. A path with an empty segment is
    recorded and planned for nothing; a file that is not a file of the asset plans nothing."""
    relative_key = state["relativeFileKey"]
    if catalogPlan.is_uncatalogable_path(relative_key):
        return [], [relative_key], []
    if not catalogPlan.candidate_keys([relative_key]):
        return [], [], [relative_key]
    arguments: Dict[str, Any] = {"Bucket": bucket, "Key": dataCatalogKeys.object_key(root, relative_key)}
    if state.get("inputVersionId"):
        arguments["VersionId"] = state["inputVersionId"]
    head = s3.head_object(**arguments)
    version_id = head.get("VersionId") or state.get("inputVersionId") or ""
    file = catalogPlan.PlanFile(relative_key, version_id, int(head.get("ContentLength", 0)),
                                head.get("LastModified"), str(head.get("ETag", "")).strip('"'))
    return [file], [], [relative_key]


def _whole_asset(run: Dict[str, Any], state: Dict[str, Any], bucket: str, root: str
                 ) -> Tuple[List[catalogPlan.PlanFile], List[str], List[str], int]:
    """The files of a whole-asset run: ``(files, empty_segment_paths, all_keys, nested)``. ``plannedAt`` is set
    before the listing, so a change after it launches its own run."""
    catalogState.set_planned_at(state_table, state["databaseId"], state["assetId"], run["runId"], _now_iso())
    versions = _list_latest_versions(bucket, root)
    by_key = {v["Key"]: v for v in versions}
    nested_locations = state.get("excludeLocations") or []  # the stored folder locations of nested assets
    listed = catalogPlan.listed_relative_keys(root, sorted(by_key), nested_locations)
    files = []
    for relative_key in catalogPlan.candidate_keys(listed.relative_keys):
        version = by_key[dataCatalogKeys.object_key(root, relative_key)]
        files.append(catalogPlan.PlanFile(relative_key, version.get("VersionId", ""), int(version.get("Size", 0)),
                                          version.get("LastModified"), str(version.get("ETag", "")).strip('"')))
    return files, listed.empty_segment, catalogPlan.exclusivity_keys(listed.relative_keys), listed.nested


def _written_by_this_run(schema_file: Optional[Any], state: Dict[str, Any]) -> bool:
    """True when the current ``.vams-catalog/schema.json`` is this execution's own catalog write (a retried step)."""
    execution_id = state.get("workflowExecutionId") or (state.get("run") or {}).get("executionId")
    if schema_file is None or not execution_id or not catalogResolve.is_catalog_provenanced(schema_file.metadata):
        return False
    return schema_file.metadata.get("vams-changeworkflowexecutionid") == execution_id


def lambda_handler(state, context=None):
    executionLogKeys.bind_execution_ids(logger, state)
    logger.info("Resolve schema", assetId=state.get("assetId", ""), databaseId=state.get("databaseId", ""),
                stateKeys=sorted(state))
    run = state["run"]
    database_id, asset_id = state["databaseId"], state["assetId"]
    bucket, root, reason = run["bucketName"], run["assetRoot"], run["reason"]
    aux_bucket, aux_key = _aux_location(state["auxRunPrefix"])
    aux_run_prefix = state["auxRunPrefix"] if state["auxRunPrefix"].endswith("/") else state["auxRunPrefix"] + "/"
    plan_prefix = aux_run_prefix + PLAN_FOLDER
    plan_key = aux_key + PLAN_FOLDER
    single_file = state.get("relativeFileKey", WHOLE_ASSET_KEY) != WHOLE_ASSET_KEY

    asset_record = catalogState.get_asset_record(state_table, database_id, asset_id)
    schema_file = catalogResolve.read_schema_file(s3, bucket, root)

    nested = 0
    if single_file:
        files, empty_segment, all_keys = _single_file(run, state, bucket, root)
    else:
        files, empty_segment, all_keys, nested = _whole_asset(run, state, bucket, root)
    logger.info("Listed the asset", considered=len(files), emptySegment=len(empty_segment), nested=nested)

    readers = AssetReaders(s3, bucket, root)

    def infer():
        if single_file:
            base = None
            if schema_file is not None:
                try:
                    base = parse_catalog_schema(schema_file.raw)
                except CatalogSchemaInvalid:
                    base = None
            unmatched = [f for f in files if base is None or match_table(base, f.relative_key) is None]
            return infer_schema([f.as_listed() for f in unmatched], readers.read_range, readers.read_object,
                                base_document=base)
        return infer_schema([f.as_listed() for f in files], readers.read_range, readers.read_object)

    resolution = catalogResolve.resolve_schema(schema_file, asset_record or {}, reason, infer)

    if resolution.status == catalogResolve.STATUS_FOLDER_CONFLICT:
        return dict(state, outcome=recorded_failure(ERROR_CATALOG_FOLDER_CONFLICT, CAUSE_FOLDER_CONFLICT))

    skips = [{"relativeFileKey": path, "reason": SKIP_EMPTY_SEGMENT} for path in empty_segment[:LISTING_SKIPS_MAX]]
    _put_json(aux_bucket, plan_key + LISTING_SKIPS_NAME, skips)
    if len(empty_segment):
        logger.info("Left out paths with an empty folder name", count=len(empty_segment))

    result = dict(state)
    result.update(
        planS3Key=plan_prefix + ITEMS_NAME, mapResultPrefix=plan_prefix + MAP_RESULTS_FOLDER,
        hintRefreshS3Key=plan_prefix + HINT_REFRESH_NAME, listingSkipsS3Key=plan_prefix + LISTING_SKIPS_NAME,
        inferenceSkipsS3Key=plan_prefix + INFERENCE_SKIPS_NAME,
        planBucket=aux_bucket, planKey=plan_key + ITEMS_NAME,
        # Bucket-relative: the state machine's ItemReader takes a key and its ResultWriter a prefix in the
        # auxiliary bucket it names statically, so neither can take the s3:// URIs above.
        mapResultKeyPrefix=plan_key + MAP_RESULTS_FOLDER)

    if resolution.status == catalogResolve.STATUS_SCHEMA_MISSING:
        # A user schema was removed: the last registration stays, and nothing is planned.
        _put_json(aux_bucket, plan_key + ITEMS_NAME, [])
        _put_json(aux_bucket, plan_key + HINT_REFRESH_NAME, {})
        _put_json(aux_bucket, plan_key + INFERENCE_SKIPS_NAME, {"skipped": [], "skippedTotal": 0, "unmatched": [],
                                                               "unmatchedTotal": 0})
        record = asset_record or {}
        result.update(itemCount=0, counts={"considered": len(files), "skippedAlreadyCatalogued": 0,
                                           "emptySegment": len(empty_segment)},
                      schema={"schemaHash": record.get("schemaHash", ""), "schemaSource": record.get("schemaSource", ""),
                              "schemaVersionId": record.get("schemaVersionId", ""), "writeRequired": False,
                              "documentS3Key": "", "tablesToDeregister": [], "columnChanges": {},
                              "status": resolution.status})
        return result

    try:
        exclusivity = catalogPlan.apply_exclusivity(resolution.document, resolution.schema_source, all_keys)
        planning = exclusivity.document
        planning_hash = dataCatalogKeys.schema_hash(planning)
        write_required = (resolution.schema_source == catalogResolve.SOURCE_INFERRED
                          and (resolution.write_inferred or planning_hash != resolution.schema_hash))

        previous = _previous_document(asset_record, schema_file, bucket, root)
        classification = catalogPlan.classify_columns(previous, planning)
        carry_from = dataCatalogKeys.schema_hash(previous) if classification.additive_only and previous else None

        lookup = S3ReuseLookup(s3, bucket, root, state_table, asset_table)
        file_rows = _file_rows(database_id, asset_id)
        plan = catalogPlan.build_plan(
            files, planning, planning_hash, file_rows, reason,
            state["relativeFileKey"] if single_file else None, lookup,
            additive_carry_from=carry_from, context={"databaseId": database_id, "assetId": asset_id},
            tables_to_deregister=exclusivity.tables_to_deregister, column_changes=classification.column_changes)
    except catalogPlan.DATA_ERRORS:
        # A condition of the data (a key, a row, a document) that no per-file guard caught ends the run with a
        # recorded failure the state machine routes; it never leaves the step unhandled. The type is logged.
        logger.exception("The catalog plan could not be built")
        return dict(state, outcome=recorded_failure(TASK_FAILURE_ERROR, CAUSE_PLAN_FAILED))

    unmatched = [item["relativeFileKey"] for item in plan.items if item["mode"] == catalogPlan.MODE_INDEX_ONLY]
    _put_json(aux_bucket, plan_key + INFERENCE_SKIPS_NAME, {
        "skipped": resolution.skipped + plan.skipped,
        "skippedTotal": resolution.skipped_total + sum(entry.get("moreSkipped", 1) for entry in plan.skipped),
        "unmatched": unmatched[:UNMATCHED_MAX], "unmatchedTotal": len(unmatched)})

    # The run plans at most RUN_ITEMS_MAX Lambda-routed and RUN_FARGATE_ITEMS_MAX Fargate-routed items, files that
    # failed before last; the rest are left for a later run, never failed. The list names the first
    # LISTING_SKIPS_MAX of them, with the total.
    items, later = catalogPlan.cap_run_items(plan.items, file_rows, RUN_ITEMS_MAX, RUN_FARGATE_ITEMS_MAX,
                                             FARGATE_SIZE_LIMIT_BYTES)
    _put_json(aux_bucket, plan_key + LATER_RUN_NAME, {
        "skipped": [{"relativeFileKey": item["relativeFileKey"], "reason": SKIP_LEFT_FOR_LATER_RUN}
                    for item in later[:LISTING_SKIPS_MAX]],
        "skippedTotal": len(later)})
    if later:
        logger.info("Left files for a later run", planned=len(items), leftForLaterRun=len(later))

    document_key = plan_key + SCHEMA_NAME
    _put_json(aux_bucket, document_key, planning)
    _put_json(aux_bucket, plan_key + ITEMS_NAME, items)
    _put_json(aux_bucket, plan_key + HINT_REFRESH_NAME, plan.hint_refresh)

    schema_write, schema_version_id = None, resolution.schema_version_id or ""
    if write_required:
        body = validated_schema_bytes(planning, state.get("workflowExecutionId") or run.get("executionId"),
                                      _now_iso())
        stamp = catalogWrites.catalog_stamp(database_id, asset_id, state.get("changeUserId"),
                                            state.get("workflowExecutionId") or run.get("executionId"))
        if schema_file is not None and not schema_file.etag:
            # S3 always returns an ETag; without one the write could not be conditional, so none is made.
            raise SchemaFileChanged(".vams-catalog/schema.json was read without an ETag")
        try:
            # Written only over the version this step read (If-Match on its ETag), or only where no file is
            # (If-None-Match), so a user edit or another run's write in between is never replaced.
            record = catalogWrites.put_stamped_object(
                s3, bucket, root + catalogResolve.SCHEMA_RELATIVE_KEY, body, stamp,
                if_none_match=schema_file is None,
                if_match=schema_file.etag if schema_file is not None else None, root=root)
        except catalogWrites.ObjectExists:
            raise SchemaFileChanged(".vams-catalog/schema.json changed during the run") from None
        schema_write = {"key": record["key"], "versionId": record["versionId"], "bytes": record["bytes"]}
        schema_version_id = record["versionId"]
    elif _written_by_this_run(schema_file, state):
        schema_write = {"key": root + catalogResolve.SCHEMA_RELATIVE_KEY, "versionId": schema_file.version_id,
                        "bytes": len(schema_file.raw)}

    result.update(
        itemCount=len(items), leftForLaterRun=len(later), laterRunS3Key=plan_prefix + LATER_RUN_NAME,
        counts={"considered": plan.counts["considered"], "leftForLaterRun": len(later),
                "skippedAlreadyCatalogued": plan.counts["skippedAlreadyCatalogued"],
                "skippedPreviouslyFailed": plan.counts.get("skippedPreviouslyFailed", 0),
                "emptySegment": len(empty_segment),
                "inferenceSkipped": resolution.skipped_total + len(plan.skipped), "unmatched": len(unmatched)},
        schema={"schemaHash": planning_hash, "schemaSource": resolution.schema_source,
                "schemaVersionId": schema_version_id, "writeRequired": write_required,
                "schemaWrite": schema_write, "documentS3Key": plan_prefix + SCHEMA_NAME,
                "tablesToDeregister": plan.tables_to_deregister,
                "columnChanges": plan.column_changes, "status": resolution.status})
    return result
