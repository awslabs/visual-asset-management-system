# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog asset and database routes: status, schema, reprocess and database schema.

Every request runs Tier 1 (the route check of the core enforcer) first and answers the generic 403 to a role
without the route, then Tier 2 on the asset (status, schema, reprocess) or the database (database schema), decided by the real Casbin enforcer
on the stored row. Nothing is derived from the request: a missing asset and a denied one answer alike until Tier 2
has passed, and a bucket that is not connected answers the core 409 after Tier 2 and before any S3 call or write.
The status route and the database schema route read no bucket row. Raw Glue, S3 and DynamoDB error text is never returned.
"""

import hashlib
import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from common import assetLocations
from common.addonApiRoutes import (
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS,
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
    API_ADDON_DATA_CATALOG_ASSET_STATUS,
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA,
)
from common.auth.apiEvent import normalize_event
from common.catalogPaths import CatalogPathError, asset_root_key, catalog_key, location_state, LOCATION_FOLDER
from common.dynamodb import get_asset_record
from common.eventLogSummary import event_log_summary, exception_log_summary
from common.fileAttribution import nested_locations_of_asset
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import s3_client_for_bucket
from common.validators import validate
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.addon.assetDataCatalog import (
    DATA_CATALOG_ERROR_MESSAGES,
    ERROR_CODE_DATA_CATALOG_CATALOG_FOLDER_CONFLICT,
    ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET,
    RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE,
    RELATIVE_FILE_KEY_NOT_IN_ASSET_MESSAGE,
    DataCatalogAssetSchemaResponseModel,
    DataCatalogAssetStatusResponseModel,
    DataCatalogDatabaseSchemaResponseModel,
    DataCatalogReprocessRequestModel,
    DataCatalogReprocessResponseModel,
    DataCatalogSchemaError,
    parse_catalog_schema_bytes,
)
from models.common import (
    APIGatewayProxyResponseV2,
    BucketNotConnectedError,
    VAMSGeneralErrorResponse,
    authorization_error,
    bucket_not_connected_error,
    general_error,
    internal_error,
    service_unavailable,
    success,
    validation_error,
    validation_error_message,
)

from . import dataCatalogKeys
from .catalogLaunch import SYSTEM_LAUNCH_SCHEMA_VERSION, CatalogLaunchMessageModel, compose_execution_group_id
from .dataCatalogAuthzScope import (
    DataCatalogScopeForbidden,
    DataCatalogScopeUnavailable,
    authorize_asset,
    count_readable_cataloged_assets,
    has_data_catalog_capability,
)
from .dataCatalogPreflight import SCHEMA_READ_LIMIT, run_preflight
from .dataCatalogLogicalTables import logical_tables
from .dataCatalogQueryCompiler import allow_list_from_glue_table
from .dataCatalogState import (
    ASSET_RECORD_KEY,
    REPROCESS_FILE_RECORD_PREFIX,
    STATE_ENABLED,
    STATUS_READY,
    asset_bucket_details,
    catalog_state_key,
    catalog_state_table_name,
    current_catalog_instance_id,
    catalog_failure_detail,
    derive_catalog_status,
    tables_are_registered,
    iso_at,
    marker_is_live,
    stale_marker_cutoff,
    REPROCESS_MARKER_TTL_SECONDS,
    get_asset_record as get_catalog_asset_record,
    partition_key,
    query_table_records,
)

logger = safeLogger(service_name="AssetDataCatalogService")

FILE_INDEX_TABLE = "file_index"
TABLE_RECORD_PREFIX = "TABLE#"
FILE_NOT_FOUND_MESSAGE = "File not found"
ASSET_NOT_FOUND_MESSAGE = "Asset not found"
_RECORD_ATTEMPTS = 3

# The Content column, keyed in the order of `FILE_INDEX_COLUMNS` (infra/lib/nestedStacks/addon/
# assetDataCatalog/fileIndexColumns.ts; a test holds the two lists equal).
FILE_INDEX_COLUMN_DESCRIPTIONS: Dict[str, str] = {
    "database_id": "Identity: the database id.",
    "asset_id": "Identity: the asset id.",
    "relative_key": "Identity: the asset-relative key, with a leading slash.",
    "version_id": "Identity: the S3 version id, which is null for an object stored before versioning was enabled.",
    "file_name": "The last path segment.",
    "extension": "The lower-case extension, with the dot.",
    "format": "parquet, csv, jsonl, mcap, bag, db3, or other.",
    "size_bytes": "The size of the file in bytes.",
    "last_modified": "When the file was last modified.",
    "content_identity": "The checksum identity of the file contents (crc64nvme or sha256), or null.",
    "table_names": "The logical tables this file feeds.",
    "record_count": "Rows extracted or declared; null when unknown.",
    "start_time_ns": "Start time in nanoseconds (MCAP, bag and db3 summary, or the minimum of a table's time column); "
                     "null otherwise.",
    "end_time_ns": "End time in nanoseconds (MCAP, bag and db3 summary, or the maximum of a table's time column); "
                   "null otherwise.",
    "topics": "MCAP, bag and db3 topics.",
    "message_count": "MCAP, bag and db3 message count.",
    "schema_hash": "The catalog schema hash at extraction.",
    "cataloged_at": "When the file was catalogued.",
    "topic_stats": "Per-topic health statistics of a bag (message count, rate, largest gap, out-of-order count, "
                   "clock jumps, first and last time) as JSON; null until the file is reprocessed.",
}

_retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=_retry_config)
glue_client = boto3.client("glue", config=_retry_config)
sqs_client = boto3.client("sqs", config=_retry_config)

try:
    asset_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
    buckets_table = dynamodb.Table(get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE))
    catalog_state_table = dynamodb.Table(catalog_state_table_name())
except Exception:
    logger.exception("Failed loading resource names")
    raise

_ASSET_TABLE_NAME = asset_table.name


def _now_epoch() -> float:
    return time.time()


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


def _is(error: ClientError, *codes: str) -> bool:
    return error.response.get("Error", {}).get("Code") in codes


# --------------------------------------------------------------------------------------------------------------
# Asset routes
# --------------------------------------------------------------------------------------------------------------

def _read_asset(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str,
                action: str) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    """Tier 2 on the live row, then existence. Returns ``(row, None)`` or ``(None, response)``. A caller Tier 2
    denies gets the generic 403 whether or not the asset exists."""
    row = get_asset_record(asset_table, database_id, asset_id)
    if not authorize_asset(row, database_id, asset_id, action, claims_and_roles):
        return None, authorization_error(event=event)
    if not row or row.get("status") == "archived":
        return None, general_error(status_code=404, body={"message": ASSET_NOT_FOUND_MESSAGE}, event=event)
    return row, None


def _not_enabled(event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    return validation_error(body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET],
                                  "code": ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET}, event=event)


# The most tables a status or asset schema answer lists: ``file_index`` and the schema's 64 (the ``max_items`` of
# the response models; a test ties them). State rows past it are rows of tables that left the schema.
MAX_LISTED_TABLES = 65


def _within_listing_limit(items: List[Dict[str, Any]], what: str) -> List[Dict[str, Any]]:
    """``items`` (``file_index`` first) cut to ``MAX_LISTED_TABLES``, so an answer is never refused for the number of
    state rows. A cut is logged with the count only."""
    if len(items) <= MAX_LISTED_TABLES:
        return items
    logger.warning(f"The {what} lists {MAX_LISTED_TABLES} of {len(items)} table rows; the rest are stale rows")
    return items[:MAX_LISTED_TABLES]


def _table_summaries(table_records: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    summaries = []
    for record in table_records:
        key = record.get("recordKey", "")
        if key.startswith(TABLE_RECORD_PREFIX):
            summaries.append({"table": key[len(TABLE_RECORD_PREFIX):], "source": record.get("source", "")})
    ordered = sorted(summaries, key=lambda item: (item["table"] != FILE_INDEX_TABLE, item["table"]))
    return _within_listing_limit(ordered, "status")


# The file extensions the catalog pipeline reads as table data (``_EXTENSION_KINDS`` of ``catalogInference.py``; a
# test ties the two). A file with one of them directly at the asset root forms no table.
ROOT_DATA_FILE_EXTENSIONS = (".parquet", ".csv", ".jsonl", ".ndjson", ".mcap", ".bag", ".db3", ".db3.zstd")
NO_TABLE_REASON_ROOT_FILES = "dataFilesAtAssetRoot"
# Data files sit in folders the catalog reads, yet no table formed: the last run skipped them (an empty, truncated,
# unreadable or unsupported file); the run's catalog report names each file and its reason.
NO_TABLE_REASON_FILES_SKIPPED = "dataFilesSkipped"
# The asset has no live file outside its .vams-catalog/ folder (every file archived or deleted).
NO_TABLE_REASON_NO_LIVE_FILES = "noLiveFiles"
ROOT_DATA_FILE_COUNT_CAP = 1000
# Listing requests per status read: enough to step over a large .vams-catalog/ folder, never a walk of the asset.
ROOT_LISTING_CALL_CAP = 3


def _is_data_file(name: str) -> bool:
    """A file the catalog reads as table data, by extension; ``.db3.zstd`` is a two-part extension."""
    dot = name.rfind(".")
    lowered = name.lower()
    return bool(name) and dot > 0 and (lowered[dot:] in ROOT_DATA_FILE_EXTENSIONS
                                       or (lowered.endswith(".db3.zstd") and len(name) > len(".db3.zstd")))


CATALOG_FOLDER_NAME = ".vams-catalog"  # registered in common/addonConstants.py (ADDON_SYSTEM_OWNED_FOLDERS)


def _in_read_folder(folders: List[str]) -> bool:
    """Whether a file under these folders (relative to the asset root) is one the catalog reads: not under the
    asset's own ``.vams-catalog/`` folder and not under a folder whose name starts with ``_`` or ``.``."""
    if folders and folders[0] == CATALOG_FOLDER_NAME:
        return False
    return not any(folder.startswith(("_", ".")) for folder in folders)


def _list_outside_catalog(client: Any, bucket: str, prefix: str) -> Tuple[List[str], bool]:
    """Keys under ``prefix`` outside the asset's own ``.vams-catalog/`` folder, at most ``ROOT_DATA_FILE_COUNT_CAP`` of
    them, and whether the listing is complete. Keys list in byte order, so once a page reaches ``.vams-catalog/`` the next
    request starts after the whole folder (``StartAfter`` the key ``catalog0``, the character after ``/``): a
    ``.vams-catalog/`` folder of any size neither fills the page nor hides the root files that sort after it."""
    skip_to = f"{prefix}catalog0"
    folder = f"{prefix}.vams-catalog/"
    keys: List[str] = []
    start_after = ""
    for _ in range(ROOT_LISTING_CALL_CAP):
        request = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": ROOT_DATA_FILE_COUNT_CAP}
        if start_after:
            request["StartAfter"] = start_after
        page = client.list_objects_v2(**request)
        contents = page.get("Contents") or []
        keys.extend(str(item.get("Key", "")) for item in contents if not str(item.get("Key", "")).startswith(folder))
        if not page.get("IsTruncated"):
            return keys[:ROOT_DATA_FILE_COUNT_CAP], len(keys) <= ROOT_DATA_FILE_COUNT_CAP
        if len(keys) >= ROOT_DATA_FILE_COUNT_CAP or not contents:
            return keys[:ROOT_DATA_FILE_COUNT_CAP], False
        last = str(contents[-1].get("Key", ""))
        start_after = skip_to if last.startswith(folder) else last
    return keys[:ROOT_DATA_FILE_COUNT_CAP], False


def _no_table_reason(row: Dict[str, Any]) -> Tuple[Optional[str], int, int]:
    """``(reason, root data file count, folder data file count)`` for a ready catalog with no table beyond
    ``file_index``, from a bounded listing of the asset's folder that leaves out its own ``.vams-catalog/`` folder (at most
    ``ROOT_DATA_FILE_COUNT_CAP`` other objects, so a large asset is never walked). Data files at the root come first
    (``dataFilesAtAssetRoot``), then data files in folders the catalog reads (``dataFilesSkipped``), then an asset with
    no live file outside ``.vams-catalog/`` (``noLiveFiles``, only when the listing is complete). Files of another asset
    stored in a folder of this one count as this asset's files. ``(None, 0, 0)`` when the asset's location is not a
    folder, none applies, or the listing fails: the hint is advisory, so a failure never fails the status read."""
    try:
        details = asset_bucket_details(row, buckets_table=buckets_table)
        if location_state(row) != LOCATION_FOLDER:
            return None, 0, 0
        root = asset_root_key(row, details).strip("/")
        prefix = f"{root}/" if root else ""
        keys, complete = _list_outside_catalog(s3_client_for_bucket(details), details["bucketName"], prefix)
    except Exception as error:  # noqa: BLE001 - advisory only
        logger.warning(f"The asset folder could not be listed for the status: {exception_log_summary(error)}")
        return None, 0, 0
    root_count = folder_count = live = 0
    for key in keys:
        relative = key[len(prefix):]
        if not relative or relative.endswith("/"):
            continue
        *folders, name = relative.split("/")
        if folders and folders[0] == CATALOG_FOLDER_NAME:
            continue
        live += 1
        if not _is_data_file(name):
            continue
        if not folders:
            root_count += 1
        elif _in_read_folder(folders):
            folder_count += 1
    if root_count:
        return NO_TABLE_REASON_ROOT_FILES, root_count, folder_count
    if folder_count:
        return NO_TABLE_REASON_FILES_SKIPPED, 0, folder_count
    if not live and complete:
        return NO_TABLE_REASON_NO_LIVE_FILES, 0, 0
    return None, 0, 0


_DATABASE_CACHE_SECONDS = 60
_database_cache: Dict[str, Tuple[float, str]] = {}


def _database_created_at() -> str:
    """The Glue database's creation time, cached for ``_DATABASE_CACHE_SECONDS`` in this container (one ``GetDatabase``
    a minute at most, however many status reads). A failure is not cached and raises."""
    name = _env("ASSET_DATA_CATALOG_GLUE_DATABASE")
    now = _now_epoch()
    cached = _database_cache.get(name)
    if cached and now - cached[0] < _DATABASE_CACHE_SECONDS:
        return cached[1]
    created = current_catalog_instance_id(glue_client, name)
    _database_cache[name] = (now, created)
    return created


def _database_check(record: Optional[dict]) -> Tuple[Optional[str], bool]:
    """``(created_at, unreadable)`` for an ``enabled`` record that has a commit; ``(None, False)`` otherwise, so a
    status that cannot depend on the database makes no Glue call. A read that fails reports ``unreadable``: the status
    is then ``building``, not a ``ready`` nobody checked."""
    if not record or record.get("state") != STATE_ENABLED or not record.get("lastCatalogCompletedAt"):
        return None, False
    try:
        return _database_created_at(), False
    except Exception as error:  # noqa: BLE001 - reported as an unconfirmed status
        logger.warning(f"The Glue database could not be read for the status: {exception_log_summary(error)}")
        return None, True


def _status(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str):
    row, refusal = _read_asset(event, claims_and_roles, database_id, asset_id, "GET")
    if refusal:
        return refusal
    capability = has_data_catalog_capability(row)
    record = get_catalog_asset_record(catalog_state_table, database_id, asset_id)
    created_at, unreadable = _database_check(record)
    status, failure_reason = derive_catalog_status(record, capability, _now_epoch(), created_at, unreadable)
    tables = (_table_summaries(query_table_records(catalog_state_table, database_id, asset_id))
              if record and tables_are_registered(record) else [])
    generation = (record or {}).get("generation")
    no_table_reason, root_files, folder_files = (
        _no_table_reason(row)
        if status == STATUS_READY and capability and tables and all(t["table"] == FILE_INDEX_TABLE for t in tables)
        else (None, 0, 0))
    body = DataCatalogAssetStatusResponseModel(
        databaseId=database_id, assetId=asset_id, capabilityEnabled=capability, catalogStatus=status,
        generation=int(generation) if generation is not None else None,
        schemaHash=(record or {}).get("schemaHash"), schemaSource=(record or {}).get("schemaSource"),
        lastCatalogExecutionId=(record or {}).get("lastCatalogExecutionId"),
        lastCatalogCompletedAt=(record or {}).get("lastCatalogCompletedAt"),
        tables=tables, failureReason=failure_reason,
        failureDetail=catalog_failure_detail(record, failure_reason),
        noTableReason=no_table_reason,
        rootDataFileCount=root_files if root_files else None,
        folderDataFileCount=folder_files if folder_files else None)
    log_action(event, "assetDataCatalogStatusGet", entity_id=asset_id, database_id=database_id, asset_id=asset_id)
    return success(body=body.dict())


def _without_role(body: Dict[str, Any]) -> Dict[str, Any]:
    """The column shape of the asset and database schema routes is ``{name, type, nullable, description}``; ``role`` belongs to the schema file."""
    for table in body.get("tables", []):
        for column in table.get("columns", []):
            column.pop("role", None)
    return body


def _glue_columns(glue_table: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The top-level ``(name, type)`` pairs of a Glue table, in table order, that the query allow-list admits.
    Partition keys are not in ``StorageDescriptor.Columns``, so ``db_key`` and ``asset_key`` never appear."""
    allowed = allow_list_from_glue_table(glue_table)
    columns = []
    for column in (glue_table.get("StorageDescriptor") or {}).get("Columns") or []:
        name = column.get("Name")
        if name in allowed and isinstance(column.get("Type"), str):
            columns.append((name, column["Type"]))
    return columns


def _live_schema_columns(s3, bucket_name: str, key: str) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """``{table name: {column name: {nullable, description}}}`` from the live ``schema.json``. A missing, oversize
    or invalid file gives ``{}``, so every column falls back to ``nullable: true`` and no description. The read is
    bounded by the same limit as the pre-flight's (a ranged read of the largest valid file plus one byte, so a
    larger object reads as invalid). Only a missing key and a parse failure fall back: any other S3 error, an
    ``AccessDenied`` included, is logged and raised, since it is a deployment fault and not a schema that is
    missing (the route answers 500, never a schema with the descriptions silently lost)."""
    try:
        response = s3.get_object(Bucket=bucket_name, Key=key, Range=f"bytes=0-{SCHEMA_READ_LIMIT - 1}")
        raw = response["Body"].read(SCHEMA_READ_LIMIT)
        schema = parse_catalog_schema_bytes(raw)
    except ClientError as error:
        if _is(error, "NoSuchKey", "404", "NotFound", "InvalidRange"):
            return {}
        logger.error("schema.json could not be read", extra={"errorCode": error.response.get("Error", {}).get("Code")})
        raise
    except DataCatalogSchemaError:
        return {}
    return {table.name: {column.name: {"nullable": column.nullable, "description": column.description or ""}
                         for column in (table.columns or [])}
            for table in schema.tables}


def _schema(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str):
    row, refusal = _read_asset(event, claims_and_roles, database_id, asset_id, "GET")
    if refusal:
        return refusal
    if not has_data_catalog_capability(row):
        return _not_enabled(event)
    # After Tier 2 and the capability check, before any S3 call: a registration that is not connected raises
    # the core 409, and never falls into the schema.json fallback below.
    details = asset_bucket_details(row, buckets_table=buckets_table)
    record = get_catalog_asset_record(catalog_state_table, database_id, asset_id)
    table_records = query_table_records(catalog_state_table, database_id, asset_id)
    live: Dict[str, Dict[str, Dict[str, Any]]] = {}
    try:
        key = catalog_key(row, "schema.json", details, None)
    except CatalogPathError:
        key = None
    if key:
        live = _live_schema_columns(s3_client_for_bucket(details), details["bucketName"], key)
    glue_database = _env("ASSET_DATA_CATALOG_GLUE_DATABASE")
    tables = []
    for record_item in sorted(table_records, key=lambda item: (item.get("recordKey") != TABLE_RECORD_PREFIX + FILE_INDEX_TABLE,
                                                               item.get("recordKey", ""))):
        logical = record_item["recordKey"][len(TABLE_RECORD_PREFIX):]
        if live and logical != FILE_INDEX_TABLE and logical not in live:
            continue  # a row of a table the live schema no longer declares (the next commit removes it)
        if len(tables) >= MAX_LISTED_TABLES:
            logger.warning(f"The schema lists {MAX_LISTED_TABLES} tables; further table rows are left out")
            break
        try:
            glue_table = glue_client.get_table(DatabaseName=glue_database,
                                               Name=record_item.get("glueTableName", logical))["Table"]
        except ClientError as error:
            if _is(error, "EntityNotFoundException"):
                continue  # a table the commit has not registered, or deregistered since: it is not queryable
            raise
        described = live.get(logical, {})
        columns = []
        for name, column_type in _glue_columns(glue_table):
            detail = described.get(name, {})
            description = detail.get("description")
            if description is None and logical == FILE_INDEX_TABLE:
                description = FILE_INDEX_COLUMN_DESCRIPTIONS.get(name, "")
            columns.append({"name": name, "type": column_type, "nullable": detail.get("nullable", True),
                            "description": description or ""})
        tables.append({"table": logical, "source": record_item.get("source", ""), "columns": columns})
    body = DataCatalogAssetSchemaResponseModel(
        databaseId=database_id, assetId=asset_id, schemaHash=(record or {}).get("schemaHash"), tables=tables)
    log_action(event, "assetDataCatalogSchemaGet", entity_id=asset_id, database_id=database_id, asset_id=asset_id)
    return success(body=_without_role(body.dict()))


def _parse_reprocess_body(event: Dict[str, Any]) -> DataCatalogReprocessRequestModel:
    raw = event.get("body")
    if raw is None or raw == "" or raw == "null":
        return DataCatalogReprocessRequestModel()
    data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    if data is None:
        return DataCatalogReprocessRequestModel()
    if not isinstance(data, dict):
        raise VAMSGeneralErrorResponse("The request body must be a JSON object.", status_code=400)
    return DataCatalogReprocessRequestModel(**data)


def _folder_conflict(event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    return validation_error(
        body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_CATALOG_FOLDER_CONFLICT],
              "code": ERROR_CODE_DATA_CATALOG_CATALOG_FOLDER_CONFLICT}, event=event)


def _schema_is_valid(raw: bytes) -> bool:
    try:
        parse_catalog_schema_bytes(raw)
    except DataCatalogSchemaError:
        return False
    return True


def _launch_message(database_id: str, asset_id: str, relative: str, version_id: str, run_id: str) -> str:
    message = CatalogLaunchMessageModel(
        schemaVersion=SYSTEM_LAUNCH_SCHEMA_VERSION, databaseId=database_id, assetId=asset_id,
        relativeFileKey=relative, versionId=version_id, runId=run_id, chunk=0, deferCount=0, slotWaits=0,
        reason="reprocess")
    return json.dumps(message.dict())


def _claim_marker(key: Dict[str, str], run_id: str, now_epoch: float, *, require_record: bool) -> Tuple[str, Optional[str]]:
    """Claim a reprocess marker with one conditional write. ``("recorded", None)``: this call holds the marker.
    ``("pending", <run id>)``: a live marker exists (a concurrent or earlier call), and nothing is to be sent.
    ``("unrecorded", None)``: ``require_record`` and the asset has no ``ASSET`` record to hold one, or the marker
    changed on every attempt (a spare launch is cheaper than a lost one). A marker older than
    ``REPROCESS_MARKER_TTL_SECONDS`` is stale and is replaced by the write itself."""
    not_held = ("(attribute_not_exists(pendingReprocessRunId) OR attribute_not_exists(pendingReprocessSince) "
                "OR pendingReprocessSince < :cutoff)")
    condition = (f"attribute_exists(recordKey) AND {not_held}" if require_record else not_held)
    names = {":r": run_id, ":t": iso_at(now_epoch), ":cutoff": stale_marker_cutoff(now_epoch)}
    update = "SET pendingReprocessRunId = :r, pendingReprocessSince = :t"
    if not require_record:
        update += ", expiresAt = :e"  # the table's TTL removes the stub a finished or cleared per-file marker leaves
        names[":e"] = int(now_epoch) + 2 * REPROCESS_MARKER_TTL_SECONDS
    for _attempt in range(_RECORD_ATTEMPTS):
        try:
            catalog_state_table.update_item(Key=key, UpdateExpression=update, ConditionExpression=condition,
                                            ExpressionAttributeValues=names)
            return "recorded", None
        except ClientError as error:
            if not _is(error, "ConditionalCheckFailedException"):
                raise
        record = catalog_state_table.get_item(Key=key, ConsistentRead=True).get("Item")
        if record is None:
            if require_record:
                return "unrecorded", None
            continue
        if marker_is_live(record.get("pendingReprocessRunId"), record.get("pendingReprocessSince"), now_epoch):
            return "pending", str(record["pendingReprocessRunId"])
    return "unrecorded", None


def _live_marker(key: Dict[str, str], now_epoch: float) -> Optional[str]:
    """The run id of a live marker at ``key``, or None (no record, no marker, or a stale one). One read."""
    record = catalog_state_table.get_item(Key=key, ConsistentRead=True).get("Item")
    if record and marker_is_live(record.get("pendingReprocessRunId"), record.get("pendingReprocessSince"), now_epoch):
        return str(record["pendingReprocessRunId"])
    return None


def _release_marker(key: Dict[str, str], run_id: str) -> None:
    """Remove this run's marker, conditioned on the run id, so another run's marker is left alone."""
    try:
        catalog_state_table.update_item(
            Key=key, UpdateExpression="REMOVE pendingReprocessRunId, pendingReprocessSince",
            ConditionExpression="pendingReprocessRunId = :r", ExpressionAttributeValues={":r": run_id})
    except ClientError as error:
        if not _is(error, "ConditionalCheckFailedException"):
            logger.warning("The pending reprocess could not be cleared", extra={"runId": run_id})


def _file_marker_key(database_id: str, asset_id: str, relative: str) -> Dict[str, str]:
    digest = hashlib.sha1(relative.encode("utf-8")).hexdigest()  # nosec B324 - a record key, not a secret
    return catalog_state_key(database_id, asset_id, f"{REPROCESS_FILE_RECORD_PREFIX}{digest}")


def _already_queued(event: Dict[str, Any], database_id: str, asset_id: str, relative: str, pending_run: str):
    body = DataCatalogReprocessResponseModel(runId=pending_run, status="alreadyQueued")
    log_action(event, "assetDataCatalogReprocess", entity_id=asset_id, database_id=database_id, asset_id=asset_id,
               details={"relativeFileKey": relative, "result": "alreadyQueued"})
    return success(body=body.dict(exclude_none=True))


def _reprocess(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str):
    row, refusal = _read_asset(event, claims_and_roles, database_id, asset_id, "POST")
    if refusal:
        return refusal
    request = _parse_reprocess_body(event)
    if not has_data_catalog_capability(row):
        return _not_enabled(event)
    details = asset_bucket_details(row, buckets_table=buckets_table)
    if location_state(row) != LOCATION_FOLDER:
        return validation_error(body={"message": "The asset location does not support Data Catalog."}, event=event)
    asset_root = asset_root_key(row, details)
    bucket_name = details["bucketName"]
    s3 = s3_client_for_bucket(details)
    nested = nested_locations_of_asset(asset_table, buckets_table, row, bucket_name, asset_table_name=_ASSET_TABLE_NAME)

    requested = request.relativeFileKey or "/"
    key = None
    relative = "/"
    if requested != "/":
        key = assetLocations.object_key_for_request(asset_root, requested)
        if key is None:
            return validation_error(body={"message": RELATIVE_FILE_KEY_NOT_IN_ASSET_MESSAGE}, event=event)
        relative = assetLocations.relative_path_in(asset_root, key)
        if relative is None:
            return validation_error(body={"message": RELATIVE_FILE_KEY_NOT_IN_ASSET_MESSAGE}, event=event)
        if dataCatalogKeys.has_empty_segment(relative):
            return validation_error(body={"message": RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE}, event=event)
        if nested.holder(key) is not None:
            return general_error(status_code=404, body={"message": FILE_NOT_FOUND_MESSAGE}, event=event)

    # A marker means a launch message was sent (it is written only just before the send), so a live one is an
    # honest alreadyQueued. A request that ends in a refusal (a folder conflict, a missing file) writes no marker
    # and is never answered as queued, so a concurrent caller cannot be told a run is coming that never is. A marker
    # older than the launcher's redelivery window is stale and the claim replaces it.
    marker_key = (catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY) if relative == "/"
                  else _file_marker_key(database_id, asset_id, relative))
    pending_run = _live_marker(marker_key, _now_epoch())
    if pending_run is not None:
        return _already_queued(event, database_id, asset_id, relative, pending_run)  # a repeat costs one read

    if not run_preflight(s3, bucket_name, asset_root, _schema_is_valid).ok:
        return _folder_conflict(event)
    version_id = ""
    if key is not None:
        try:
            version_id = s3.head_object(Bucket=bucket_name, Key=key).get("VersionId") or ""
        except ClientError as error:
            if not _is(error, "404", "NoSuchKey", "NotFound"):
                raise
            return general_error(status_code=404, body={"message": FILE_NOT_FOUND_MESSAGE}, event=event)

    # Claim immediately before the send. Of concurrent valid calls one wins the conditional write and sends; the
    # others read its run id and answer alreadyQueued. The claim is released only when the send fails.
    run_id = uuid.uuid4().hex
    now_epoch = _now_epoch()
    outcome, pending_run = _claim_marker(marker_key, run_id, now_epoch, require_record=(relative == "/"))
    if outcome == "pending":
        return _already_queued(event, database_id, asset_id, relative, pending_run)
    try:
        sqs_client.send_message(
            QueueUrl=_env("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"),
            MessageBody=_launch_message(database_id, asset_id, relative, version_id, run_id))
    except Exception:
        if outcome == "recorded":
            _release_marker(marker_key, run_id)
        raise
    group_id = compose_execution_group_id(run_id)
    changes = ({"pendingReprocessRunId": run_id, "pendingReprocessSince": iso_at(now_epoch)}
               if outcome == "recorded" and relative == "/" else None)
    log_action(event, "assetDataCatalogReprocess", entity_id=asset_id, database_id=database_id, asset_id=asset_id,
               changes=changes,
               details={"relativeFileKey": relative, "result": "queued", "executionGroupId": group_id})
    body = DataCatalogReprocessResponseModel(runId=run_id, executionGroupId=group_id, status="queued")
    return success(body=body.dict(exclude_none=True))


# --------------------------------------------------------------------------------------------------------------
# Database route
# --------------------------------------------------------------------------------------------------------------

def _database_schema(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str):
    # The count is its own function in the scope module, apart from the scope builder: it does the database check,
    # the classification and the per-asset check itself, so the caller's database and asset rights are checked
    # once, and it never counts an asset the caller may not read. A quarantined asset stays in it.
    counted = count_readable_cataloged_assets(
        claims_and_roles, database_id, max_assets=int(_env("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY")),
        catalog_table=catalog_state_table, asset_table_name=_ASSET_TABLE_NAME, dynamodb=dynamodb)
    count = counted.count
    tables = []
    try:
        glue_table = glue_client.get_table(DatabaseName=_env("ASSET_DATA_CATALOG_GLUE_DATABASE"), Name=FILE_INDEX_TABLE)["Table"]
        tables = [{"table": FILE_INDEX_TABLE,
                   "columns": [{"name": name, "type": column_type, "nullable": True,
                                "description": FILE_INDEX_COLUMN_DESCRIPTIONS.get(name, "")}
                               for name, column_type in _glue_columns(glue_table)]}]
    except ClientError as error:
        if not _is(error, "EntityNotFoundException"):
            raise
    # The tables a query across assets can name (#3181): counts of readable holders only, never an id.
    try:
        found = logical_tables(counted.asset_ids,
                               read_table_rows=lambda asset_id: _table_rows(database_id, asset_id),
                               read_glue_columns=_glue_columns_of, ids_truncated=counted.truncated)
    except (ClientError, BotoCoreError) as error:
        # A table read that fails is a 503, never a list that leaves tables out without saying so.
        logger.warning("The logical tables could not be read", extra={"errorType": type(error).__name__})
        raise DataCatalogScopeUnavailable("logical tables unavailable") from error
    for logical in found.tables:
        entry: Dict[str, Any] = {
            "table": logical.table, "assetCount": logical.asset_count,
            "columns": [{"name": name, "type": column_type, "nullable": True, "description": ""}
                        for name, column_type in logical.columns]}
        if logical.count_truncated:
            entry["assetCountTruncated"] = True
        tables.append(entry)
    # True only when the cap or the time budget stopped the count, so the web app can say "at least N".
    body = DataCatalogDatabaseSchemaResponseModel(
        databaseId=database_id, tables=tables, catalogedAssetCount=count,
        catalogedAssetCountTruncated=True if counted.truncated else None,
        logicalTablesTruncated=True if found.truncated else None)
    log_action(event, "databaseDataCatalogSchemaGet", entity_id=database_id, database_id=database_id)
    out = _without_role(body.dict())
    for key in ("catalogedAssetCountTruncated", "logicalTablesTruncated"):
        if out.get(key) is None:
            out.pop(key, None)
    for entry in out.get("tables") or []:
        for key in ("assetCount", "assetCountTruncated"):
            if entry.get(key) is None:
                entry.pop(key, None)
    return success(body=out)


def _table_rows(database_id: str, asset_id: str) -> List[Dict[str, Any]]:
    """The asset's ``TABLE#`` rows (name, Glue name, source, columns hash) through the thread-safe client, all
    pages. A failed read raises, so the schema route answers 503 rather than an undercount."""
    client = dynamodb.meta.client
    kwargs: Dict[str, Any] = {
        "TableName": catalog_state_table.name,
        "KeyConditionExpression": "#p = :p AND begins_with(recordKey, :t)",
        "ProjectionExpression": "recordKey, glueTableName, #s, columnsHash",
        "ExpressionAttributeNames": {"#p": "databaseId:assetId", "#s": "source"},
        # The resource's client carries the resource's (de)serializer, so values are plain Python values.
        "ExpressionAttributeValues": {":p": partition_key(database_id, asset_id), ":t": "TABLE#"},
    }
    rows: List[Dict[str, Any]] = []
    while True:
        response = client.query(**kwargs)
        for item in response.get("Items", []):
            rows.append({key: value for key, value in item.items() if isinstance(value, str)})
        if "LastEvaluatedKey" not in response:
            return rows
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _glue_columns_of(glue_table_name: str) -> Optional[List[Tuple[str, str]]]:
    try:
        table = glue_client.get_table(DatabaseName=_env("ASSET_DATA_CATALOG_GLUE_DATABASE"),
                                      Name=glue_table_name)["Table"]
    except ClientError as error:
        if _is(error, "EntityNotFoundException"):
            return None
        raise
    return _glue_columns(table)


# --------------------------------------------------------------------------------------------------------------
# Entrypoint
# --------------------------------------------------------------------------------------------------------------

@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> APIGatewayProxyResponseV2:
    normalize_event(event)
    logger.info(event_log_summary(event))
    try:
        claims_and_roles = request_to_claims(event)
        method_allowed_on_api = False
        # Tier 1 first, as every API handler does: the generic 403 before any other answer, and the enforcer
        # audits the denial. CasbinEnforcer reads tokens[0], so empty tokens never reach it.
        if len(claims_and_roles.get("tokens", [])) > 0:
            if CasbinEnforcer(claims_and_roles).enforceAPI(event):
                method_allowed_on_api = True
        if not method_allowed_on_api:
            return authorization_error(event=event)

        http = event["requestContext"]["http"]
        path, method = http["path"], http["method"]
        path_parameters = event.get("pathParameters") or {}
        database_id = path_parameters.get("databaseId")
        asset_id = path_parameters.get("assetId")
        checks = {"databaseId": {"value": database_id, "validator": "ID"}}
        is_asset_route = not API_ADDON_DATA_CATALOG_DATABASE_SCHEMA.matches(path)
        if is_asset_route:
            checks["assetId"] = {"value": asset_id, "validator": "ASSET_ID"}
        valid, message = validate(checks)
        if not valid:
            return validation_error(body={"message": message}, event=event)

        if API_ADDON_DATA_CATALOG_ASSET_STATUS.matches(path) and method == "GET":
            return _status(event, claims_and_roles, database_id, asset_id)
        if API_ADDON_DATA_CATALOG_ASSET_SCHEMA.matches(path) and method == "GET":
            return _schema(event, claims_and_roles, database_id, asset_id)
        if API_ADDON_DATA_CATALOG_ASSET_REPROCESS.matches(path) and method == "POST":
            return _reprocess(event, claims_and_roles, database_id, asset_id)
        if API_ADDON_DATA_CATALOG_DATABASE_SCHEMA.matches(path) and method == "GET":
            return _database_schema(event, claims_and_roles, database_id)
        return general_error(status_code=404, body={"message": "Not Found"}, event=event)
    except ValidationError as error:
        return validation_error(body={"message": validation_error_message(error)}, event=event)
    except json.JSONDecodeError:
        return validation_error(body={"message": "The request body is not valid JSON."}, event=event)
    except DataCatalogScopeForbidden:
        return authorization_error(event=event)
    except DataCatalogScopeUnavailable:
        return service_unavailable(body={"message": "Service unavailable"}, event=event)
    except BucketNotConnectedError as error:
        return bucket_not_connected_error(error, event)
    except VAMSGeneralErrorResponse as error:
        return general_error(status_code=error.status_code, body={"message": error.user_message}, event=event)
    except Exception as error:
        logger.error("Asset Data Catalog request failed", extra={"errorType": type(error).__name__})
        return internal_error(event=event)
