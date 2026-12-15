# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog asset reconciler (SQS consumer, spec 6.1, 6.6, 6.7).

The function reads three kinds of message from its queue ``AssetDataCatalogAssetSyncQueue``:

* asset-table stream records (SNS notifications of ``INSERT``, ``MODIFY`` and ``REMOVE``), routed by the table name
  in ``eventSourceARN``;
* ``vams:reconcile`` bodies the sweep and this function send: ``{eventSource, reconcileType: "asset", databaseId,
  assetId[, deregisterPass: 2]}``, built by ``asset_reconcile_body``;
* delayed ``{kind: "deleteSuperseded", databaseId, assetId, notBefore}`` bodies the catalog commit and prune send.
  A body with a top-level ``kind`` never reaches the envelope walker.

For each asset the reconciler derives the desired state from the live asset row, the archived (``#deleted``) row and
the capability (``derive_desired_state``), and moves the ``ASSET`` catalog-state record there. This module holds the
removal half: capability removed, archive and permanent delete (a deregistration, steps 1 to 5 of spec 6.6, taken
under the commit lease), the delayed second pass, and the delayed ``deleteSuperseded`` cleanup. The enable half is
Task 30b: a desired ``enabled`` state raises ``NotImplementedError`` here, which reports the record.

Every state write is conditional on the ``generation`` that was read, so two reconcilers (or a reconciler and a commit)
never overwrite each other; a lost race is read again, up to ``MAX_RECONCILE_ATTEMPTS`` times, then reported.
Nothing here reads or deletes an S3 object: a deregistration removes Glue entries and catalog-state rows only, so a
user's file is never touched, and ``catalog/`` files are kept (D-07) or purged by the asset delete (KF-C6).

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

from common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from common.batchItemFailures import batch_item_identifier, failed_records_log_line
from common.eventLogSummary import event_log_summary, exception_log_summary
from common.indexing.envelopeWalker import RECONCILE_EVENT_SOURCE, walk_with_failures
from common.resourceNames import ResourceKeys, get_table_name
from common.validators import id_pattern, validate_asset_id
from common.workflows.executionRecords import iso_now
from common.workflows.triggerMatching import GLOBAL_DATABASE
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger

from . import dataCatalogState
from .catalogLaunch import build_abort_event
from .dataCatalogKeys import DATA_CATALOG_INDEXABLE_CAPABILITY_ID, asset_key, db_key

logger = safeLogger(service_name="AssetDataCatalogAssetSync")

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
# The abort invoke is synchronous (the abort route answers inside the API's 29 s) and the prune invoke is
# asynchronous (``InvocationType="Event"``, accepted at once). One attempt per delivery: the queue redelivers the
# record, and both callees are idempotent, so a botocore retry after a read timeout would only start a second call
# beside the first.
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=120, connect_timeout=10)

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    state_table_name = get_table_name(ResourceKeys.DATASET_CATALOG_STATE_STORAGE_TABLE)
    inputs_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE)
except Exception as error:
    logger.exception("Failed loading resource names")
    raise error

_dynamodb = boto3.resource("dynamodb", config=retry_config)
asset_table = _dynamodb.Table(asset_table_name)
state_table = _dynamodb.Table(state_table_name)
inputs_table = _dynamodb.Table(inputs_table_name)
glue_client = boto3.client("glue", config=retry_config)
sqs_client = boto3.client("sqs", config=retry_config)
lambda_client = boto3.client("lambda", config=invoke_config)

RECONCILE_TYPE_ASSET = "asset"
RECONCILE_TYPE_FILE = "file"
DELETE_SUPERSEDED_KIND = "deleteSuperseded"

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

SECOND_PASS_DELAY_SECONDS = 60
ABORT_LOOKBACK_SECONDS = 43200
MAX_SQS_DELAY_SECONDS = 900
MAX_RECONCILE_ATTEMPTS = 3
# Distinct executions one pass aborts. A catalog run that this cap leaves running ends at its commit, whose guard
# (state ``enabling``/``enabled`` and the generation) refuses it once the record is no longer enabled (W4). If the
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
_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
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


class AssetSyncClients(NamedTuple):
    asset_table: Any
    state_table: Any
    inputs_table: Any
    glue: Any
    sqs: Any
    lambda_client: Any


def asset_sync_clients() -> AssetSyncClients:
    """The module's clients and tables, read at call time so tests replace them."""
    return AssetSyncClients(asset_table, state_table, inputs_table, glue_client, sqs_client, lambda_client)


# --------------------------------------------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------------------------------------------

def asset_reconcile_body(database_id: str, asset_id: str, deregister_pass: Optional[int] = None) -> Dict[str, Any]:
    """The ``vams:reconcile`` asset body. The sweep sends it without a pass, so it reaches an asset whose row is
    gone; the second pass of a deregistration carries ``deregisterPass: 2``."""
    body: Dict[str, Any] = {"eventSource": RECONCILE_EVENT_SOURCE, "reconcileType": RECONCILE_TYPE_ASSET,
                            "databaseId": database_id, "assetId": asset_id}
    if deregister_pass is not None:
        body["deregisterPass"] = deregister_pass
    return body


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
    """The §6.6 table. It reads the live row's ``assetCapabilities`` as a level, never as a change: a MODIFY stream
    record carries only the new image, so what was removed cannot be read from it."""
    if live_row is not None:
        if DATA_CATALOG_INDEXABLE_CAPABILITY_ID in (live_row.get("assetCapabilities") or []):
            return DESIRED_ENABLED, None
        return DESIRED_DEREGISTERED, CAUSE_CAPABILITY_REMOVED
    if deleted_row is not None:
        return DESIRED_DEREGISTERED, CAUSE_ARCHIVED
    return DESIRED_GONE, None


def _enable_asset(*_args: Any, **_kwargs: Any) -> str:
    """The enable half (spec 6.6, none or ``deregistered`` to ``enabled``) is Task 30b."""
    raise NotImplementedError("the enable path is not built yet (Task 30b)")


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
               cause: Optional[str] = None, *, drop_registration: bool = False) -> int:
    """One conditional state write: ``state`` set, ``generation`` + 1. Returns the new generation. A failed
    condition raises ``_GenerationConflict`` (the caller reads again)."""
    condition, values = _generation_condition(record)
    names = {"#state": "state"}
    sets = ["#state = :state", "generation = if_not_exists(generation, :zero) + :one", "dateModified = :now"]
    values.update({":state": state, ":zero": 0, ":one": 1, ":now": iso_now()})
    if cause is not None:
        sets.append("deregisterCause = :cause")
        values[":cause"] = cause
    update = "SET " + ", ".join(sets)
    if drop_registration:
        update += " REMOVE catalogedDatabaseId, allListPartition"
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
# Step 2: abort the catalog runs
# --------------------------------------------------------------------------------------------------------------

def _iso_before(seconds: int) -> str:
    return datetime.fromtimestamp(_now_epoch() - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _catalog_execution_ids(clients: AssetSyncClients, database_id: str, asset_id: str,
                           record: Optional[dict]) -> List[str]:
    """The distinct ids of the catalog runs that may still be working on the asset: the ``openRuns`` entries of the
    ``ASSET`` record that have not ended, then the input rows of the catalog workflow started inside the look-back
    window (``WorkflowExecInputsByAssetGSI``). The collection stops at one id past ``MAX_ABORTS_PER_PASS`` and
    after ``MAX_INPUT_PAGES`` pages, so an asset that launches constantly cannot grow it without bound."""
    ids: Dict[str, None] = {}
    for run in (record or {}).get("openRuns") or []:
        if isinstance(run, dict) and run.get("executionId") and run.get("endedAt") is None:
            ids.setdefault(str(run["executionId"]), None)
    kwargs: Dict[str, Any] = {
        "IndexName": "WorkflowExecInputsByAssetGSI",
        "KeyConditionExpression": (Key("databaseId:assetId").eq(f"{database_id}:{asset_id}")
                                   & Key("executionStartDate").gte(_iso_before(ABORT_LOOKBACK_SECONDS))),
    }
    for _page in range(MAX_INPUT_PAGES):
        response = clients.inputs_table.query(**kwargs)
        for row in response.get("Items", []):
            if (row.get("workflowId") == SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
                    and row.get("workflowDatabaseId") == GLOBAL_DATABASE and row.get("workflowExecutionId")):
                ids.setdefault(str(row["workflowExecutionId"]), None)
        if "LastEvaluatedKey" not in response or len(ids) > MAX_ABORTS_PER_PASS:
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


def _abort_catalog_runs(clients: AssetSyncClients, database_id: str, asset_id: str, record: Optional[dict]) -> int:
    ids = _catalog_execution_ids(clients, database_id, asset_id, record)
    if len(ids) > MAX_ABORTS_PER_PASS:
        logger.warning(f"{len(ids)} catalog runs for asset {asset_id} in database {database_id}; aborting the "
                       f"first {MAX_ABORTS_PER_PASS}")
        ids = ids[:MAX_ABORTS_PER_PASS]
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
    """The commit lease (AD-13) held while Glue and the rows are cleaned, so a commit or prune cannot interleave
    with the cleanup (P10b M2). A lease another owner holds raises ``CommitLeaseHeld``; the record is redelivered."""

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
    """The second pass (W5): the Glue cleanup again, plus the table listing by prefix, and for a permanently
    deleted asset the rows again. It leaves the record's state alone."""
    work.wrote = True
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
    """Spec 6.6 steps 1 to 5. A permanently deleted asset runs the same steps and then deletes the partition; its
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
        return _enable_asset(database_id, asset_id, record, live)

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


def reconcile_asset(database_id: str, asset_id: str, deregister_pass: int = 1) -> str:
    """Move one asset's catalog state to the state its rows ask for. Returns ``"deregistered"`` (steps 1 to 5 ran),
    ``"gone"`` (steps 2 to 4 and ``delete_partition`` ran), ``"cleaned"`` (a second-pass cleanup ran),
    ``"unchanged"`` (nothing to do; nothing is written and Glue is not called), or, for a desired ``enabled`` state,
    the value of ``_enable_asset`` (Task 30b). A write that loses its generation race is read again, up to
    ``MAX_RECONCILE_ATTEMPTS`` times, then ``ReconcileConflict`` is raised."""
    if not _valid_database_id(database_id) or not _valid_asset_id(asset_id):
        raise ValueError("databaseId or assetId is not a valid id")
    clients = asset_sync_clients()
    work = _Work()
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
            _audit(RESULT_CLEANED if deregister_pass == 2 else RESULT_DEREGISTERED, database_id, asset_id, failed=True)
        raise
    if work.wrote and result in (RESULT_DEREGISTERED, RESULT_GONE, RESULT_CLEANED):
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
    """RC-45: a MODIFY whose new image agrees with the ``ASSET`` record (the capability present on an ``enabled``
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
    return reconcile_asset(database_id, asset_id)


def _on_stream(message: Dict[str, Any]) -> bool:
    process_stream_record(message)
    return True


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
    reconcile_asset(database_id, asset_id, 2 if second == 2 and not isinstance(second, bool) else 1)
    return True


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
    # by the next prune or the reconcile sweep, which backs the message up (spec 6.6, 6.9).
    response = clients.lambda_client.invoke(
        FunctionName=os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"], InvocationType="Event",
        Payload=json.dumps({"operation": DELETE_SUPERSEDED_KIND, "databaseId": database_id,
                            "assetId": asset_id}).encode("utf-8"))
    if response.get("FunctionError") or response.get("StatusCode") != 202:
        raise PruneHandoverFailed(f"prune {DELETE_SUPERSEDED_KIND} was not accepted")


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
            if body.get("kind") != DELETE_SUPERSEDED_KIND:
                raise InvalidAssetSyncMessage("unknown kind")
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
