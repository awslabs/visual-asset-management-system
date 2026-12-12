# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog query lifecycle (spec 9.1 A4, A6, A7; 9.4, 9.6): start, list-free status, cancel, and the
scheduled reaper. A8 (results) and A9 (file identities) answer 404 until their handler replaces the shell.

A query runs as the CALLER's scope, never the Lambda's: Athena reads the asset buckets with this function's role,
so the scope written into the SQL and the page filter of A8 and A9 are the only fences. Everything that decides
who may see what is therefore taken from the API and the stored rows, never from the request:

- Tier 1 (the route check of the core enforcer) runs first and answers the generic 403.
- Tier 2 is the real enforcer on the stored asset row (A4) or the database classification (A6); a missing and a
  denied asset answer alike until it has passed.
- The SQL comes only from ``dataCatalogQueryCompiler``; the stored record keeps its digest and never the request.
- A query record is visible, stoppable and observable only to its creator (a non-owner and an unknown id answer the
  same 404), and every A7 call runs Tier 2 again on the stored scope.

Lifecycle (one conditional write decides each race, DynamoDB being the arbiter):

- Start: compile, check the hourly bytes budget, lease a user slot and a deployment slot, put ``QUERY#`` as
  ``QUEUED``, start one Athena query per chunk, store the execution ids, answer. Nothing waits for Athena.
- Observe (``refresh_status``): the first call that sees every chunk finished (or decides the query must end: a
  failed chunk, the bytes cutoff, a cancel, the runtime cap) writes the terminal state, the scanned bytes and the
  chunk row counts in ONE ``TransactWriteItems`` with the user's hourly counter, conditioned on the record not being
  terminal yet. The winner releases the slots; a loser reads the winner's record. Bytes are therefore counted exactly
  once, and a crash cannot lose them.
- Takeover and reaper: a slot whose lease expired is taken only after its previous owner was stopped and recorded
  ``CANCELLED``; the five-minute reaper observes every query that holds a deployment slot.

Raw Athena, Glue, S3 and DynamoDB text is never returned. Athena's failure reason is never logged either (it can
echo a literal of the query): only its error category and type are.
"""

import os
import random
import re
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config
from botocore.exceptions import ClientError

from common.addonApiRoutes import (
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_QUERY,
)
from common.auditSearchText import search_text_parameters
from common.auth.apiEvent import normalize_event
from common.catalogPaths import CatalogPathError, catalog_key
from common.compliance.quarantineGuard import QuarantineBlockedResponse, quarantine_refusal
from common.dynamodb import batch_get_items, get_asset_record
from common.eventLogSummary import event_log_summary
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import s3_client_for_bucket
from common.validators import validate
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.addon.assetDataCatalog import (
    DATA_CATALOG_ERROR_MESSAGES,
    DATA_CATALOG_QUERY_FAILED_MESSAGE,
    DATA_CATALOG_RUNTIME_CAP_MESSAGE,
    ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED,
    ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED,
    ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT,
    ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET,
    ERROR_CODE_DATA_CATALOG_QUERY_INVALID,
    ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND,
    ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE,
    FILE_INDEX_TABLE,
    MAX_WARNINGS,
    DataCatalogQueryBodyError,
    DataCatalogQueryCancelResponseModel,
    DataCatalogQueryRequestModel,
    DataCatalogQueryScopeModel,
    DataCatalogQueryStartResponseModel,
    DataCatalogQueryStatusResponseModel,
    DataCatalogSchemaError,
    parse_catalog_schema_bytes,
    parse_query_body,
    request_audit_shape,
    request_literal_texts,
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
    too_many_requests,
    validation_error,
    validation_error_message,
)

from . import dataCatalogQuerySlots as slots
from .dataCatalogAuthzScope import (
    QUARANTINE_QUERY_BLOCK_MESSAGE,
    DataCatalogScopeForbidden,
    DataCatalogScopeUnavailable,
    ScopeResult,
    authorize_asset,
    build_asset_scope,
    build_database_scope,
    has_data_catalog_capability,
    quarantined_among,
    recheck_stored_scope,
)
from .dataCatalogKeys import db_key
from .dataCatalogPreflight import SCHEMA_READ_LIMIT
from .dataCatalogQueryCompiler import (
    CompiledQuery,
    CompileScope,
    DataCatalogCompilerError,
    DataCatalogCompilerSelfCheckError,
    DataCatalogQueryInvalid,
    DataCatalogScopeTooLarge,
    ResolvedTable,
    compile_query,
    resolve_table,
    start_query_execution_kwargs,
)
from .dataCatalogState import (
    STATUS_BUILDING,
    STATUS_DEREGISTERED,
    asset_bucket_details,
    catalog_state_key,
    catalog_state_table_name,
    derive_catalog_status,
    get_asset_record as get_catalog_asset_record,
    iso_at,
    table_record_key,
)

logger = safeLogger(service_name="DataCatalogQueryService")

# --------------------------------------------------------------------------------------------------------------
# Limits (set by the stack from app.addons.useAssetDataCatalog.query) and constants
# --------------------------------------------------------------------------------------------------------------


def _int_env(name: str) -> int:
    return int(os.environ[name])


MAX_CONCURRENT_QUERIES = _int_env("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES")
MAX_CONCURRENT_QUERIES_PER_USER = _int_env("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES_PER_USER")
MAX_QUERY_RUNTIME_SECONDS = _int_env("DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS")
RESULT_REUSE_MAX_AGE_MINUTES = _int_env("DATA_CATALOG_QUERY_RESULT_REUSE_MAX_AGE_MINUTES")
RESULTS_RETENTION_DAYS = _int_env("DATA_CATALOG_QUERY_RESULTS_RETENTION_DAYS")
MAX_BYTES_SCANNED_PER_USER_PER_HOUR = _int_env("DATA_CATALOG_QUERY_MAX_BYTES_SCANNED_PER_USER_PER_HOUR")
MAX_ASSETS_PER_DATABASE_QUERY = _int_env("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY")

ATHENA_TERMINAL_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
ATHENA_LIVE_STATES = frozenset({"QUEUED", "RUNNING"})
STATUS_QUEUED = "QUEUED"
STATUS_RUNNING = "RUNNING"
STATUS_SUCCEEDED = "SUCCEEDED"
STATUS_FAILED = "FAILED"
STATUS_CANCELLED = "CANCELLED"

TRANSACTION_ATTEMPTS = 3

CANCEL_BY_USER = "user"
CANCEL_BY_RUNTIME = "runtime"

# Athena's reason for a query the workgroup's bytes-scanned cutoff cancelled.
_BYTES_CUTOFF_REASON = re.compile(r"(?i)bytes scanned limit")
_QUERY_ID = re.compile(r"[0-9a-f]{32}\Z")

UNKNOWN_TABLE_MESSAGE = "Unknown table"
SERVICE_UNAVAILABLE_BODY = {"message": "Service unavailable"}
QUERY_NOT_FOUND_BODY = {"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND],
                        "code": ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND}
ASSET_NOT_FOUND_MESSAGE = "Asset not found"
CATALOG_BUILDING_WARNING = "catalog:building"
CONCURRENCY_RETRY_AFTER_SECONDS = 5
# Every path returns before the API Gateway limit of 29 s: a request that has used this much stops asking
# dependencies and answers 503, after it has cleaned up what it took.
# The budget plus one Athena call at its worst (two attempts of 5 s) stays under it.
REQUEST_BUDGET_SECONDS = 14.0
# The reaper works through at most this long, then leaves the rest to the next schedule (5 minutes).
REAPER_BUDGET_SECONDS = 14.0
ABSENT_SOURCE = "extract"
EMPTY_SCOPE_PLACEHOLDER_KEY = "0" * 32

_athena_read_config = Config(retries={"total_max_attempts": 2, "mode": "standard"}, connect_timeout=3, read_timeout=5)
# The start call is never retried by the SDK: an Athena TooManyRequestsException is the answer (429), not a fault.
_athena_start_config = Config(retries={"total_max_attempts": 1, "mode": "standard"}, connect_timeout=3, read_timeout=5)
_retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})  # Rule 6, as every shared client

dynamodb = boto3.resource("dynamodb", config=_retry_config)
glue_client = boto3.client("glue", config=_retry_config)
athena = boto3.client("athena", config=_athena_read_config)
athena_start = boto3.client("athena", config=_athena_start_config)

try:
    asset_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
    buckets_table = dynamodb.Table(get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE))
    catalog_state_table = dynamodb.Table(catalog_state_table_name())
    query_table = dynamodb.Table(get_table_name(ResourceKeys.DATASET_QUERY_STORAGE_TABLE))
except Exception:
    logger.exception("Failed loading resource names")
    raise

_ASSET_TABLE_NAME = asset_table.name


class UpstreamUnavailable(Exception):
    """A dependency (Athena, S3, Glue) could not answer within the request's budget: 503."""


class _StartRefused(Exception):
    """Athena refused to start a chunk for lack of capacity (TooManyRequestsException): 429."""


class _StartFailed(Exception):
    """Athena failed to start a chunk for any other reason: 500, generic body."""


class _Deadline:
    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def expired(self) -> bool:
        return self._clock() > self._end

    def check(self) -> None:
        if self.expired():
            logger.warning("The request used its time budget")
            raise UpstreamUnavailable("deadline")


def _now_epoch() -> float:
    return time.time()


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _number(value: Any, default: int = 0) -> int:
    return int(value) if isinstance(value, (int, Decimal)) and not isinstance(value, bool) else default


def _dedupe(warnings: List[str]) -> List[str]:
    return list(dict.fromkeys(warnings))[:MAX_WARNINGS]


# --------------------------------------------------------------------------------------------------------------
# Athena
# --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Chunk:
    execution_id: str
    state: str
    reason: str
    scanned_bytes: int


def _read_chunk(athena_client: Any, execution_id: str) -> _Chunk:
    """One chunk's Athena state. An id Athena does not know is a failed chunk; any other error is a dependency
    outage (503). The state-change reason is kept only for the bytes-cutoff test and is never logged."""
    try:
        execution = athena_client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
    except ClientError as error:
        if _code(error) == "InvalidRequestException":
            return _Chunk(execution_id, STATUS_FAILED, "", 0)
        logger.warning("Athena could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("athena") from error
    status = execution.get("Status") or {}
    state = status.get("State") or STATUS_FAILED
    if state == STATUS_FAILED:
        athena_error = status.get("AthenaError") or {}
        logger.info("A query chunk failed", extra={"errorCategory": athena_error.get("ErrorCategory"),
                                                   "errorType": athena_error.get("ErrorType")})
    scanned = _number((execution.get("Statistics") or {}).get("DataScannedInBytes"))
    return _Chunk(execution_id, state, str(status.get("StateChangeReason") or ""), scanned)


def _stop_chunk(athena_client: Any, execution_id: str) -> None:
    """Stop a chunk. A query that already finished answers InvalidRequestException, which is the goal reached."""
    try:
        athena_client.stop_query_execution(QueryExecutionId=execution_id)
    except ClientError as error:
        if _code(error) == "InvalidRequestException":
            return
        logger.warning("Athena could not stop a query", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("athena") from error


def _output_rows(athena_client: Any, execution_id: str) -> Optional[int]:
    try:
        stats = athena_client.get_query_runtime_statistics(QueryExecutionId=execution_id)["QueryRuntimeStatistics"]
        rows = (stats.get("Rows") or {}).get("OutputRows")
        return int(rows) if isinstance(rows, (int, Decimal)) and not isinstance(rows, bool) else None
    except (ClientError, KeyError, TypeError, ValueError) as error:
        logger.warning("Athena runtime statistics could not be read",
                       extra={"errorType": type(error).__name__})
        return None


# --------------------------------------------------------------------------------------------------------------
# Query records
# --------------------------------------------------------------------------------------------------------------

def _get_query_record(query_id: str) -> Optional[Dict[str, Any]]:
    try:
        return query_table.get_item(Key={"queryKey": slots.query_key(query_id)}, ConsistentRead=True).get("Item")
    except ClientError as error:
        logger.warning("The query record could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("queryRead") from error


def _release_record_slots(table: Any, record: Dict[str, Any]) -> None:
    keys = [key for key in (record.get("slotKey"), record.get("userSlotKey")) if isinstance(key, str)]
    try:
        slots.release_slots(table, record["queryId"], keys)
    except slots.SlotsUnavailable:
        pass  # the lease expires on its own and the reaper meets the record again; the observation stands


def _terminal_transaction(table: Any, record: Dict[str, Any], terminal: Dict[str, Any], scanned: int) -> bool:
    """Write the terminal state and add the scanned bytes to the user's hour in one transaction, conditioned on the
    record not being terminal yet. ``True`` when this call won; ``False`` when another observer already did."""
    names = {"#s": "status"}
    values: Dict[str, Any] = {":q": STATUS_QUEUED, ":r": STATUS_RUNNING}
    assignments = []
    for index, (attribute, value) in enumerate(terminal.items()):
        alias = f":v{index}"
        if attribute == "status":
            assignments.append(f"#s = {alias}")
        else:
            assignments.append(f"{attribute} = {alias}")
        values[alias] = value
    items = [{
        "Update": {
            "TableName": table.name, "Key": {"queryKey": slots.query_key(record["queryId"])},
            "UpdateExpression": "SET " + ", ".join(assignments),
            "ConditionExpression": "attribute_exists(queryKey) AND #s IN (:q, :r)",
            "ExpressionAttributeNames": names, "ExpressionAttributeValues": values,
        }}]
    if scanned > 0:
        bucket = slots.hour_bucket(_number(record.get("createdAtEpoch")))
        items.append({"Update": slots.user_bytes_update(table.name, record["createdBy"], bucket, scanned)})
    for attempt in range(TRANSACTION_ATTEMPTS):
        try:
            table.meta.client.transact_write_items(TransactItems=items)
            return True
        except ClientError as error:
            reasons = error.response.get("CancellationReasons") or []
            codes = [reason.get("Code") for reason in reasons]
            if _code(error) == "TransactionCanceledException" and codes and codes[0] == "ConditionalCheckFailed":
                return False
            # Two queries of one user that end together both add to the user's hour: DynamoDB cancels one of two
            # overlapping transactions on an item (TransactionConflict). The write is repeated a bounded number of
            # times after a short pause; nothing was written by the cancelled one.
            retryable = "TransactionConflict" in codes or _code(error) in (
                "TransactionInProgressException", "ThrottlingError")
            if retryable and attempt + 1 < TRANSACTION_ATTEMPTS:
                time.sleep(random.uniform(0.03, 0.12))
                continue
            logger.warning("The terminal state could not be written", extra={"errorCode": _code(error)})
            raise slots.SlotsUnavailable("terminalWrite") from error
    raise slots.SlotsUnavailable("terminalWrite")  # pragma: no cover - the loop returns or raises


def refresh_status(record: Dict[str, Any], *, athena: Any, table: Any, now: float,
                   cancel_reason: Optional[str] = None, deadline: Optional["_Deadline"] = None) -> Dict[str, Any]:
    """Observe a query in Athena and, when it must end, record its terminal state once.

    Returns the record as it now stands: terminal (``SUCCEEDED``, ``FAILED`` or ``CANCELLED``) or, while a chunk
    still runs, a copy whose ``status`` is ``RUNNING`` (never Athena's ``QUEUED``) and which is not written.

    ``cancel_reason`` ``"user"`` (A7 DELETE) or ``"runtime"`` (a takeover) stops the live chunks and records
    ``CANCELLED``. A query whose chunks have all finished is recorded as it finished, so a stop that races a finish
    leaves the finished result. A failed chunk, the bytes cutoff and the runtime cap end the query too, and every
    other live chunk is stopped. A write that cannot be made raises (``SlotsUnavailable`` or ``UpstreamUnavailable``)
    and the next observation repeats it: nothing is half recorded."""
    if record.get("status") in ATHENA_TERMINAL_STATES:
        return record
    execution_ids = [str(item) for item in (record.get("athenaQueryExecutionIds") or [])]
    over_runtime = now - _number(record.get("createdAtEpoch")) > MAX_QUERY_RUNTIME_SECONDS
    chunks = []
    for execution_id in execution_ids:
        if deadline is not None:
            deadline.check()
        chunks.append(_read_chunk(athena, execution_id))
    live = [chunk for chunk in chunks if chunk.state in ATHENA_LIVE_STATES]
    failed = [chunk for chunk in chunks if chunk.state == STATUS_FAILED]
    cut_off = any(chunk.state == STATUS_CANCELLED and _BYTES_CUTOFF_REASON.search(chunk.reason) for chunk in chunks)
    cancelled = any(chunk.state == STATUS_CANCELLED for chunk in chunks)

    status: str
    error_code: Optional[str] = None
    reason: Optional[str] = None
    if failed or cut_off:
        status = STATUS_FAILED
        error_code = ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED if cut_off else None
    elif cancelled:
        status = STATUS_CANCELLED
        reason = cancel_reason or (CANCEL_BY_RUNTIME if over_runtime else None)
    elif live or not chunks:
        if cancel_reason is not None or over_runtime:
            status = STATUS_CANCELLED
            reason = cancel_reason or CANCEL_BY_RUNTIME
        else:
            return {**record, "status": STATUS_RUNNING if chunks else STATUS_QUEUED}
    else:
        status = STATUS_SUCCEEDED

    for chunk in live:
        if deadline is not None:
            deadline.check()
        _stop_chunk(athena, chunk.execution_id)
    scanned = sum(chunk.scanned_bytes for chunk in chunks)
    completed = _now_epoch()
    terminal: Dict[str, Any] = {"status": status, "completedAt": iso_at(completed),
                                "completedAtEpoch": int(completed), "dataScannedInBytes": scanned}
    if error_code:
        terminal["errorCode"] = error_code
    if reason:
        terminal["cancelReason"] = reason
    if status == STATUS_SUCCEEDED and chunks:
        rows = []
        for chunk in chunks:
            if deadline is not None and deadline.expired():
                rows.append(None)  # the row counts are optional; the terminal state is not worth losing for them
            else:
                rows.append(_output_rows(athena, chunk.execution_id))
        if all(value is not None for value in rows):
            terminal["chunkOutputRows"] = rows
    if _terminal_transaction(table, record, terminal, scanned):
        _release_record_slots(table, record)
        query_id, sql_sha256 = record["queryId"], record.get("sqlSha256")
        logger.info("A query reached its end state", extra={
            "queryId": query_id, "status": status, "dataScannedInBytes": scanned, "sqlSha256": sql_sha256})
        return {**record, **terminal}
    try:
        current = table.get_item(Key={"queryKey": slots.query_key(record["queryId"])},
                                 ConsistentRead=True).get("Item")
    except ClientError as error:
        logger.warning("The query record could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("queryRead") from error
    return current if current is not None else {**record, **terminal}


def _observe(record: Dict[str, Any], cancel_reason: Optional[str] = None,
             deadline: Optional[_Deadline] = None) -> Dict[str, Any]:
    return refresh_status(record, athena=athena, table=query_table, now=_now_epoch(), cancel_reason=cancel_reason,
                          deadline=deadline)


def _takeover(previous_owner_query_id: str, deadline: Optional[_Deadline] = None) -> None:
    """Stop and record ``CANCELLED`` the query that held an expired slot, before the slot is reused (spec 9.6)."""
    record = _get_query_record(previous_owner_query_id)
    if record is None:
        return
    _observe(record, CANCEL_BY_RUNTIME, deadline)


def reap_queries(now: float, clock: Callable[[], float] = time.monotonic) -> Dict[str, int]:
    """The scheduled reaper: for every deployment slot, observe the query that holds it. A query over its runtime
    is stopped and recorded; one that finished (its caller stopped polling) is recorded and its slots and bytes
    are accounted; a slot whose query record is gone, or already terminal, is released."""
    deadline = _Deadline(REAPER_BUDGET_SECONDS, clock)
    keys = [{"queryKey": slots.slot_key(index)} for index in range(MAX_CONCURRENT_QUERIES)]
    rows, unresolved = batch_get_items(dynamodb, query_table.name, keys)
    counts = {"slots": len(rows), "observed": 0, "ended": 0, "released": 0, "failed": 0, "unresolved": len(unresolved)}
    for row in rows:
        if deadline.expired():
            counts["deferred"] = counts.get("deferred", 0) + 1
            continue
        owner = row.get("leaseOwnerQueryId")
        if not isinstance(owner, str) or not owner:
            continue
        try:
            record = _get_query_record(owner)
            if record is None:
                if _number(row.get("leaseExpiresAt")) < int(now):
                    slots.release_slots(query_table, owner, [row["queryKey"]])
                    counts["released"] += 1
                continue
            observed = refresh_status(record, athena=athena, table=query_table, now=now, deadline=deadline)
            counts["observed"] += 1
            if observed.get("status") in ATHENA_TERMINAL_STATES:
                if record.get("status") in ATHENA_TERMINAL_STATES:
                    _release_record_slots(query_table, record)  # an observer that crashed after its write
                    counts["released"] += 1
                else:
                    counts["ended"] += 1
        except (slots.SlotsUnavailable, UpstreamUnavailable, ClientError) as error:
            counts["failed"] += 1
            logger.warning("The reaper could not observe a query", extra={"errorType": type(error).__name__})
    logger.info("The query reaper finished", extra=counts)
    return counts


# --------------------------------------------------------------------------------------------------------------
# Start (A4, A6)
# --------------------------------------------------------------------------------------------------------------

def _read_asset(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str,
                action: str) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    row = get_asset_record(asset_table, database_id, asset_id)
    if not authorize_asset(row, database_id, asset_id, action, claims_and_roles):
        return None, authorization_error(event=event)
    if not row or row.get("status") == "archived":
        return None, general_error(status_code=404, body={"message": ASSET_NOT_FOUND_MESSAGE}, event=event)
    return row, None


def _not_enabled(event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    return validation_error(body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET],
                                  "code": ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET}, event=event)


def _unknown_table() -> DataCatalogQueryInvalid:
    return DataCatalogQueryInvalid(UNKNOWN_TABLE_MESSAGE)


def _live_time_columns(row: Dict[str, Any], details: Dict[str, Any], logical_table: str) -> frozenset:
    """The ``timeColumn`` of the table in the asset's live ``catalog/schema.json``, which a ``timeRange`` predicate
    may use. A missing, oversize or invalid file gives none (the compiler then refuses ``timeRange``); any other
    S3 error is a dependency outage."""
    try:
        key = catalog_key(row, "schema.json", details, None)
    except CatalogPathError:
        return frozenset()
    try:
        s3 = s3_client_for_bucket(details)
        response = s3.get_object(Bucket=details["bucketName"], Key=key, Range=f"bytes=0-{SCHEMA_READ_LIMIT - 1}")
        schema = parse_catalog_schema_bytes(response["Body"].read(SCHEMA_READ_LIMIT))
    except ClientError as error:
        if _code(error) in ("NoSuchKey", "404", "NotFound", "InvalidRange"):
            return frozenset()
        logger.warning("schema.json could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("s3") from error
    except DataCatalogSchemaError:
        return frozenset()
    for table in schema.tables:
        if table.name == logical_table and table.timeColumn:
            return frozenset({table.timeColumn})
    return frozenset()


def _resolve_asset_table(database_id: str, asset_id: str, asset_key_text: str, logical_table: str,
                         row: Dict[str, Any], details: Dict[str, Any]) -> ResolvedTable:
    """The ``TABLE#`` row of the asset names the Glue table; a table with no row, or one Glue no longer holds, is
    unknown. The compiler checks the Glue name against the one it derives for the asset."""
    try:
        record = catalog_state_table.get_item(
            Key=catalog_state_key(database_id, asset_id, table_record_key(logical_table)),
            ConsistentRead=True).get("Item")
    except ClientError as error:
        logger.warning("The table record could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("tableRead") from error
    if not record or not isinstance(record.get("glueTableName"), str):
        raise _unknown_table()
    expected = FILE_INDEX_TABLE if logical_table == FILE_INDEX_TABLE else f"a_{asset_key_text}_{logical_table}"
    time_columns = (frozenset() if logical_table == FILE_INDEX_TABLE
                    else _live_time_columns(row, details, logical_table))
    return _resolve_glue(logical_table, record["glueTableName"], str(record.get("source") or ABSENT_SOURCE),
                         expected, time_columns)


def _resolve_glue(logical_table: str, glue_table_name: str, source: str, expected: Optional[str],
                  time_columns: frozenset) -> ResolvedTable:
    try:
        return resolve_table(glue_client, _env("ASSET_DATA_CATALOG_GLUE_DATABASE"), logical_table, glue_table_name,
                             source, time_columns=time_columns, expected_glue_table=expected)
    except ClientError as error:
        if _code(error) == "EntityNotFoundException":
            raise _unknown_table() from error  # not registered yet, or deregistered since
        logger.warning("Glue could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("glue") from error


def _budget_refusal(now: float) -> APIGatewayProxyResponseV2:
    seconds = slots.seconds_to_next_hour(now)
    return too_many_requests(
        body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED],
              "code": ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED, "retryAfterSeconds": seconds},
        retry_after_seconds=seconds)


def _concurrency_refusal() -> APIGatewayProxyResponseV2:
    return too_many_requests(
        body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT],
              "code": ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT,
              "retryAfterSeconds": CONCURRENCY_RETRY_AFTER_SECONDS},
        retry_after_seconds=CONCURRENCY_RETRY_AFTER_SECONDS)


def _query_record(query_id: str, user_id: str, now: float, *, database_id: str, asset_id: Optional[str],
                  request: DataCatalogQueryRequestModel, compiled: CompiledQuery, scope_result: ScopeResult,
                  lease: Optional[slots.Lease], warnings: List[str], generation: Optional[int]) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "queryKey": slots.query_key(query_id), "queryId": query_id, "createdBy": user_id, "databaseId": database_id,
        "assetCount": scope_result.asset_count, "scopeDigest": scope_result.scope_digest,
        "sqlSha256": compiled.sql_sha256, "mode": request.mode, "status": STATUS_QUEUED,
        "scopeClass": scope_result.scope_class, "chunkCount": len(compiled.chunks),
        "athenaQueryExecutionIds": [], "columns": [dict(column) for column in compiled.columns],
        "hidden": dict(compiled.hidden), "aliases": list(compiled.aliases), "limit": compiled.limit,
        "warnings": list(warnings), "createdAt": iso_at(now), "createdAtEpoch": int(now),
        "expiresAt": int(now) + RESULTS_RETENTION_DAYS * 86400,
    }
    if asset_id is not None:
        record["assetId"] = asset_id
    if lease is not None:
        record["slotKey"] = lease.slot_key
        record["userSlotKey"] = lease.user_slot_key
    if generation is not None:
        record["generationAtStart"] = generation
    return record


def _abandon(query_id: str, lease: slots.Lease, started_ids: List[str]) -> None:
    """Undo a start that did not finish: stop the chunks that began, delete the record, free the slots. Each step
    is attempted whatever the earlier one did."""
    for execution_id in started_ids:
        try:
            _stop_chunk(athena, execution_id)
        except UpstreamUnavailable:
            pass  # the workgroup's bytes cutoff and the reaper bound it; the record is gone, so nothing observes it
    try:
        query_table.delete_item(Key={"queryKey": slots.query_key(query_id)})
    except ClientError as error:
        logger.warning("The query record could not be removed", extra={"errorCode": _code(error)})
    try:
        slots.release_slots(query_table, query_id, [lease.slot_key, lease.user_slot_key])
    except slots.SlotsUnavailable:
        pass


def _start_chunks(compiled: CompiledQuery, query_id: str, deadline: _Deadline, started: List[str]) -> None:
    """Start one Athena query per chunk, appending each execution id to ``started`` (owned by the caller, so the
    chunks that did begin can be stopped when a later one fails)."""
    for chunk in compiled.chunks:
        deadline.check()
        kwargs = start_query_execution_kwargs(
            compiled, chunk, query_id=query_id, workgroup=_env("ASSET_DATA_CATALOG_WORKGROUP"),
            glue_database=_env("ASSET_DATA_CATALOG_GLUE_DATABASE"), reuse_max_age_minutes=RESULT_REUSE_MAX_AGE_MINUTES)
        try:
            started.append(athena_start.start_query_execution(**kwargs)["QueryExecutionId"])
        except ClientError as error:
            logger.warning("A query chunk could not be started", extra={
                "queryId": query_id, "sqlSha256": compiled.sql_sha256, "errorCode": _code(error),
                "chunk": chunk.index, "startedChunks": len(started)})
            if _code(error) == "TooManyRequestsException":
                raise _StartRefused() from error
            raise _StartFailed() from error


def _launch(claims_and_roles: Dict[str, Any], *, database_id: str, asset_id: Optional[str],
            request: DataCatalogQueryRequestModel, compiled: CompiledQuery, scope_result: ScopeResult,
            warnings: List[str], generation: Optional[int], catalog_status: Optional[str], deadline: _Deadline,
            audit: Callable[[str], None]) -> APIGatewayProxyResponseV2:
    user_id = claims_and_roles["tokens"][0]
    now = _now_epoch()
    if MAX_BYTES_SCANNED_PER_USER_PER_HOUR > 0:
        used = slots.read_user_bytes(query_table, user_id, slots.hour_bucket(now))
        if used >= MAX_BYTES_SCANNED_PER_USER_PER_HOUR:
            return _budget_refusal(now)
    query_id = uuid.uuid4().hex
    deadline.check()
    try:
        lease = slots.acquire_slots(
            query_table, query_id, user_id, max_concurrent=MAX_CONCURRENT_QUERIES,
            max_per_user=MAX_CONCURRENT_QUERIES_PER_USER, max_runtime_seconds=MAX_QUERY_RUNTIME_SECONDS, now=now,
            on_expired=lambda owner: _takeover(owner, deadline))
    except slots.NoSlotAvailable:
        return _concurrency_refusal()
    record = _query_record(query_id, user_id, now, database_id=database_id, asset_id=asset_id, request=request,
                           compiled=compiled, scope_result=scope_result, lease=lease, warnings=warnings,
                           generation=generation)
    started: List[str] = []
    try:
        try:
            query_table.put_item(Item=record, ConditionExpression="attribute_not_exists(queryKey)")
        except ClientError as error:
            logger.warning("The query record could not be written", extra={"errorCode": _code(error)})
            raise slots.SlotsUnavailable("queryPut") from error
        _start_chunks(compiled, query_id, deadline, started)
        try:
            query_table.update_item(
                Key={"queryKey": slots.query_key(query_id)}, UpdateExpression="SET athenaQueryExecutionIds = :ids",
                ConditionExpression="attribute_exists(queryKey) AND #s = :q",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":ids": started, ":q": STATUS_QUEUED})
        except ClientError as error:
            logger.warning("The execution ids could not be stored", extra={"errorCode": _code(error)})
            raise slots.SlotsUnavailable("idsStore") from error
    except BaseException:
        # Whatever ended the start (a refusal, a fault, the time budget), nothing it took is left held.
        _abandon(query_id, lease, started)
        raise
    logger.info("A query was started", extra={
        "queryId": query_id, "sqlSha256": compiled.sql_sha256, "mode": request.mode,
        "scopeClass": scope_result.scope_class, "chunkCount": len(compiled.chunks),
        "assetCount": scope_result.asset_count})
    audit(query_id)
    body = DataCatalogQueryStartResponseModel(
        queryId=query_id, status=STATUS_QUEUED, catalogStatus=catalog_status, warnings=warnings)
    return success(body=body.dict(exclude_none=True))


def _audit_start(event: Dict[str, Any], action: str, request: DataCatalogQueryRequestModel, query_id: str,
                 database_id: str, asset_id: Optional[str], item_count: Optional[int] = None) -> None:
    parameters = {"databaseId": database_id, **({"assetId": asset_id} if asset_id else {}),
                  **request_audit_shape(request)}
    log_action(event, action, entity_id=query_id, database_id=database_id, asset_id=asset_id, item_count=item_count,
               request_parameters=search_text_parameters(parameters, {"literals": request_literal_texts(request)}))


def _start_asset_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str,
                       deadline: _Deadline) -> APIGatewayProxyResponseV2:
    request, warnings = parse_query_body(event.get("body"), bool(event.get("isBase64Encoded")))
    row, refusal = _read_asset(event, claims_and_roles, database_id, asset_id, "GET")
    if refusal:
        return refusal
    if not has_data_catalog_capability(row):
        return _not_enabled(event)
    now = _now_epoch()
    state_record = get_catalog_asset_record(catalog_state_table, database_id, asset_id)
    catalog_status, _reason = derive_catalog_status(state_record, True, now)
    if catalog_status == STATUS_DEREGISTERED:
        return _not_enabled(event)
    if catalog_status == STATUS_BUILDING:
        warnings = warnings + [CATALOG_BUILDING_WARNING]
    # OD-7 (a): the read of the quarantine state is the page filter's own, one batch read that fails closed (503),
    # and the refusal has its own text. A no-op while the block is off.
    if quarantined_among(database_id, [asset_id]):
        raise QuarantineBlockedResponse(database_id, asset_id, QUARANTINE_QUERY_BLOCK_MESSAGE)
    # After Tier 2 and the quarantine check, before a table is resolved, a query compiled or a slot taken: a
    # registration that is not connected answers the core 409 and leaves nothing behind.
    details = asset_bucket_details(row, buckets_table=buckets_table)
    scope_result = build_asset_scope(database_id, asset_id, generation=_generation(state_record))
    deadline.check()
    table = _resolve_asset_table(database_id, asset_id, scope_result.scope.asset_key, request.table, row, details)
    compiled = compile_query(request, table, scope_result.scope, reuse_max_age_minutes=RESULT_REUSE_MAX_AGE_MINUTES)
    warnings = _dedupe(warnings + list(scope_result.warnings) + list(compiled.warnings))
    return _launch(
        claims_and_roles, database_id=database_id, asset_id=asset_id, request=request, compiled=compiled,
        scope_result=scope_result, warnings=warnings, generation=_generation(state_record),
        catalog_status=catalog_status, deadline=deadline,
        audit=lambda query_id: _audit_start(event, "assetDataCatalogQueryStart", request, query_id, database_id,
                                            asset_id))


def _generation(state_record: Optional[Dict[str, Any]]) -> Optional[int]:
    value = (state_record or {}).get("generation")
    return int(value) if isinstance(value, (int, Decimal)) and not isinstance(value, bool) else None


def _empty_query(claims_and_roles: Dict[str, Any], database_id: str, request: DataCatalogQueryRequestModel,
                 compiled: CompiledQuery, scope_result: ScopeResult, warnings: List[str],
                 audit: Callable[[str], None]) -> APIGatewayProxyResponseV2:
    """A database query whose caller may read no catalogued asset: answered as a finished query with no rows, so a
    client polls and reads it like any other. No slot, no Athena call and no scan are involved."""
    user_id = claims_and_roles["tokens"][0]
    now = _now_epoch()
    query_id = uuid.uuid4().hex
    record = _query_record(query_id, user_id, now, database_id=database_id, asset_id=None, request=request,
                           compiled=compiled, scope_result=scope_result, lease=None, warnings=warnings,
                           generation=None)
    record.update({"status": STATUS_SUCCEEDED, "chunkCount": 0, "completedAt": iso_at(now),
                   "completedAtEpoch": int(now), "dataScannedInBytes": 0, "chunkOutputRows": []})
    try:
        query_table.put_item(Item=record, ConditionExpression="attribute_not_exists(queryKey)")
    except ClientError as error:
        logger.warning("The query record could not be written", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("queryPut") from error
    audit(query_id)
    body = DataCatalogQueryStartResponseModel(queryId=query_id, status=STATUS_SUCCEEDED, warnings=warnings)
    return success(body=body.dict(exclude_none=True))


def _start_database_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str,
                          deadline: _Deadline) -> APIGatewayProxyResponseV2:
    request, warnings = parse_query_body(event.get("body"), bool(event.get("isBase64Encoded")))
    if request.table != FILE_INDEX_TABLE:
        raise _unknown_table()  # a request-only check, made before the enumeration that costs the most
    scope_result = build_database_scope(
        claims_and_roles, database_id, request.mode, max_assets=MAX_ASSETS_PER_DATABASE_QUERY,
        catalog_table=catalog_state_table, asset_table_name=_ASSET_TABLE_NAME, dynamodb=dynamodb)
    deadline.check()
    table = _resolve_glue(FILE_INDEX_TABLE, FILE_INDEX_TABLE, ABSENT_SOURCE, FILE_INDEX_TABLE, frozenset())

    def audit(query_id: str) -> None:
        _audit_start(event, "databaseDataCatalogQueryStart", request, query_id, database_id, None,
                     item_count=scope_result.asset_count)

    if scope_result.scope is None:
        # Nothing is readable: the compiler validates the request against a placeholder key that is never run.
        placeholder = CompileScope(kind="database", db_key=db_key(database_id),
                                   asset_keys=(EMPTY_SCOPE_PLACEHOLDER_KEY,))
        compiled = compile_query(request, table, placeholder, reuse_max_age_minutes=0)
        warnings = _dedupe(warnings + list(scope_result.warnings) + list(compiled.warnings))
        return _empty_query(claims_and_roles, database_id, request, compiled, scope_result, warnings, audit)
    compiled = compile_query(request, table, scope_result.scope, reuse_max_age_minutes=RESULT_REUSE_MAX_AGE_MINUTES)
    warnings = _dedupe(warnings + list(scope_result.warnings) + list(compiled.warnings))
    return _launch(claims_and_roles, database_id=database_id, asset_id=None, request=request, compiled=compiled,
                   scope_result=scope_result, warnings=warnings, generation=None, catalog_status=None,
                   deadline=deadline, audit=audit)


# --------------------------------------------------------------------------------------------------------------
# Status and cancel (A7)
# --------------------------------------------------------------------------------------------------------------

def _query_not_found(event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    return general_error(status_code=404, body=dict(QUERY_NOT_FOUND_BODY), event=event)


def _owned_record(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str
                  ) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    """The caller's own, live query record after Tier 2 on its stored scope. An unknown, expired or foreign id
    answers one 404; a scope the caller may no longer read answers the generic 403."""
    if not _QUERY_ID.match(query_id or ""):
        return None, _query_not_found(event)
    record = _get_query_record(query_id)
    if (record is None or record.get("createdBy") != claims_and_roles["tokens"][0]
            or _number(record.get("expiresAt")) <= _now_epoch()):
        return None, _query_not_found(event)
    if recheck_stored_scope(record, claims_and_roles, asset_table=asset_table) is None:
        return None, authorization_error(event=event)
    return record, None


def _status_message(record: Dict[str, Any]) -> Optional[str]:
    status = record.get("status")
    if status == STATUS_FAILED:
        return DATA_CATALOG_ERROR_MESSAGES.get(record.get("errorCode") or "", DATA_CATALOG_QUERY_FAILED_MESSAGE)
    if status == STATUS_CANCELLED and record.get("cancelReason") == CANCEL_BY_RUNTIME:
        return DATA_CATALOG_RUNTIME_CAP_MESSAGE
    return None


def _status_body(record: Dict[str, Any]) -> Dict[str, Any]:
    terminal = record.get("status") in ATHENA_TERMINAL_STATES
    body = DataCatalogQueryStatusResponseModel(
        queryId=record["queryId"], status=record["status"],
        scope=DataCatalogQueryScopeModel(databaseId=record["databaseId"], assetId=record.get("assetId"),
                                         assetCount=_number(record.get("assetCount"))),
        mode=record["mode"],
        dataScannedInBytes=_number(record.get("dataScannedInBytes")) if terminal else None,
        code=record.get("errorCode") if record.get("status") == STATUS_FAILED else None,
        message=_status_message(record), createdAt=record.get("createdAt"),
        completedAt=record.get("completedAt") if terminal else None)
    return body.dict()


def _get_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str,
               deadline: _Deadline) -> APIGatewayProxyResponseV2:
    record, refusal = _owned_record(event, claims_and_roles, query_id)
    if refusal:
        return refusal
    observed = _observe(record, None, deadline)
    log_action(event, "dataCatalogQueryGet", entity_id=query_id, database_id=record["databaseId"],
               asset_id=record.get("assetId"), request_parameters={"queryId": query_id})
    return success(body=_status_body(observed))


def _cancel_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str,
                  deadline: _Deadline) -> APIGatewayProxyResponseV2:
    record, refusal = _owned_record(event, claims_and_roles, query_id)
    if refusal:
        return refusal
    observed = _observe(record, CANCEL_BY_USER, deadline)
    log_action(event, "dataCatalogQueryCancel", entity_id=query_id, database_id=record["databaseId"],
               asset_id=record.get("assetId"), request_parameters={"queryId": query_id})
    body = DataCatalogQueryCancelResponseModel(queryId=query_id, status=observed["status"])
    return success(body=body.dict())


# --------------------------------------------------------------------------------------------------------------
# Entrypoint
# --------------------------------------------------------------------------------------------------------------

def _is_reaper_event(event: Any) -> bool:
    return isinstance(event, dict) and "requestContext" not in event and event.get("operation") == "reapQueries"


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> APIGatewayProxyResponseV2:
    # The scheduled rule invokes the function with {"operation": "reapQueries"} and no HTTP request: IAM
    # authorizes it, and an API event always carries a requestContext, so a caller cannot reach this branch.
    if _is_reaper_event(event):
        logger.info(event_log_summary(event))
        return reap_queries(_now_epoch())  # type: ignore[return-value]
    normalize_event(event)
    logger.info(event_log_summary(event))
    deadline = _Deadline(REQUEST_BUDGET_SECONDS)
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

        if API_ADDON_DATA_CATALOG_ASSET_QUERIES.matches(path) and method == "POST":
            database_id, asset_id = path_parameters.get("databaseId"), path_parameters.get("assetId")
            valid, message = validate({"databaseId": {"value": database_id, "validator": "ID"},
                                       "assetId": {"value": asset_id, "validator": "ASSET_ID"}})
            if not valid:
                return validation_error(body={"message": message}, event=event)
            return _start_asset_query(event, claims_and_roles, database_id, asset_id, deadline)
        if API_ADDON_DATA_CATALOG_DATABASE_QUERIES.matches(path) and method == "POST":
            database_id = path_parameters.get("databaseId")
            valid, message = validate({"databaseId": {"value": database_id, "validator": "ID"}})
            if not valid:
                return validation_error(body={"message": message}, event=event)
            return _start_database_query(event, claims_and_roles, database_id, deadline)
        if API_ADDON_DATA_CATALOG_QUERY.matches(path) and method == "GET":
            return _get_query(event, claims_and_roles, path_parameters.get("queryId") or "", deadline)
        if API_ADDON_DATA_CATALOG_QUERY.matches(path) and method == "DELETE":
            return _cancel_query(event, claims_and_roles, path_parameters.get("queryId") or "", deadline)
        # A8 and A9 answer as the shell did until their handler replaces it.
        return general_error(status_code=404, body={"message": "Not Found"}, event=event)
    except ValidationError as error:
        return validation_error(body={"message": validation_error_message(error)}, event=event)
    except QuarantineBlockedResponse as refusal:
        return quarantine_refusal(refusal, event)
    except BucketNotConnectedError as error:
        return bucket_not_connected_error(error, event)
    except DataCatalogQueryBodyError as error:
        return validation_error(body={"message": str(error), "code": ERROR_CODE_DATA_CATALOG_QUERY_INVALID},
                                event=event)
    except DataCatalogScopeTooLarge:
        return general_error(
            status_code=400,
            body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE],
                  "code": ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE}, event=event)
    except DataCatalogScopeForbidden:
        return authorization_error(event=event)
    except _StartRefused:
        return _concurrency_refusal()
    except _StartFailed:
        return internal_error(event=event)
    except (DataCatalogScopeUnavailable, slots.SlotsUnavailable, UpstreamUnavailable):
        return service_unavailable(body=dict(SERVICE_UNAVAILABLE_BODY), event=event)
    except DataCatalogCompilerSelfCheckError:
        logger.error("The compiled query did not pass its self-check")
        return internal_error(event=event)
    except DataCatalogCompilerError:
        logger.error("The query could not be compiled for a stored table")
        return internal_error(event=event)
    except VAMSGeneralErrorResponse as error:
        return general_error(status_code=error.status_code, body={"message": error.user_message}, event=event)
    except Exception as error:
        logger.error("Asset Data Catalog query request failed", extra={"errorType": type(error).__name__})
        return internal_error(event=event)
