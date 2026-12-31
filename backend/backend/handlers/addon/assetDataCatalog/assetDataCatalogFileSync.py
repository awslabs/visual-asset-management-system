# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog file subscriber (SQS consumer).

Bucket sync forwards each S3 event of a catalog-enabled bucket to this function's queue. Each ``s3`` unit is
routed by ``dataCatalogFileRouting.route_s3`` and its actions applied here: a single-file launch, a whole-asset
run request, the removal of a file's rows, and per asset one prune invoke for the removals and a file-index
restore. Stream and reconcile units on the queue are skipped. A record whose registration or attribution cannot be
read is reported as a batch item failure, so the queue redelivers it; a record that cannot be decoded is reported
too, and reaches the dead-letter queue.

The function logs the event summary, per-record identifiers and counts, and one ``dataCatalogMetrics`` line;
never an SQS record, a body or an S3 record.
"""

import json
import os
from collections import OrderedDict
from typing import Any, Dict, List, NamedTuple, Set, Tuple

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config
from botocore.exceptions import ClientError

from common.batchItemFailures import batch_item_identifier, with_batch_item_failures
from common.eventLogSummary import event_log_summary, exception_log_summary
from common.indexerEvents import UnreadableMessages
from common.indexing.envelopeWalker import KIND_DECODE_FAILURE, KIND_S3, iter_units
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import s3_asset_client
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger

from . import dataCatalogFileRouting, dataCatalogLaunches, dataCatalogState
from .dataCatalogFileRouting import (
    DropFileRows,
    Ignore,
    LaunchSingleFile,
    MarkCoverageCheckDue,
    RemoveFile,
    RequestWholeAsset,
    RestoreFileIndex,
    RouteContext,
    RouteDecision,
    route_s3,
)

logger = safeLogger(service_name="AssetDataCatalogFileSync")
# The Consumer dimension of this function's UnreadableIndexerMessages datapoints.
CONSUMER = "assetDataCatalogFileSync"

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
# The prune invoke is synchronous and waits for the callee's full run. One attempt per delivery: the queue
# redelivers the record when it fails, and the prune function is idempotent, so a botocore retry after a read
# timeout would only start a second prune beside the first. The read timeout (910 s) is above the prune function's
# own 900 s, as the pipeline's open-pipeline invoke client does (catalogClients.OPEN_PIPELINE_READ_TIMEOUT_SECONDS),
# so a prune that runs to its limit is not reported as failed by the client first.
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=910, connect_timeout=60)

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    bucket_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    state_table_name = get_table_name(ResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE)
except Exception as error:
    logger.exception("Failed loading resource names")
    raise error

s3_client = s3_asset_client
sqs_client = boto3.client("sqs", config=retry_config)
lambda_client = boto3.client("lambda", config=invoke_config)
_dynamodb = boto3.resource("dynamodb", config=retry_config)
asset_table = _dynamodb.Table(asset_table_name)
bucket_table = _dynamodb.Table(bucket_table_name)
state_table = _dynamodb.Table(state_table_name)

OPERATION_LAUNCH = "launch"
OPERATION_WHOLE_ASSET = "wholeAssetRun"
OPERATION_REMOVE_FILE = "removeFile"
OPERATION_DROP_FILE_ROWS = "dropFileRows"
OPERATION_COVERAGE_CHECK = "markCoverageCheckDue"
OPERATION_REMOVE_FILES = "removeFiles"
OPERATION_RESTORE_FILE_INDEX = "restoreFileIndex"

AUDIT_ACTION = "assetDataCatalogFileSync"

# The catalog's own writer functions as S3 event principals (`AWS:<role id>:<function name>`, from the stack); an
# object creation by one of them is skipped before any read. Empty: nothing is skipped early.
SELF_WRITER_PRINCIPALS = frozenset(
    p for p in os.environ.get("ASSET_DATA_CATALOG_SELF_WRITER_PRINCIPALS", "").split(",") if p)
SELF_WRITE_SCHEMA_SUFFIX = ".vams-catalog/schema.json"


def is_early_self_write(record: Any) -> bool:
    """An S3 event record that is an object creation by one of the catalog's writer functions, and not the inferred
    ``.vams-catalog/schema.json`` (whose hash the routing decides on). Any record this cannot prove is routed as before."""
    if not SELF_WRITER_PRINCIPALS or not isinstance(record, dict):
        return False
    if not str(record.get("eventName") or "").startswith("ObjectCreated"):
        return False
    principal = (record.get("userIdentity") or {}).get("principalId") if isinstance(
        record.get("userIdentity"), dict) else None
    if principal not in SELF_WRITER_PRINCIPALS:
        return False
    key = ((record.get("s3") or {}).get("object") or {}).get("key") if isinstance(record.get("s3"), dict) else None
    return isinstance(key, str) and not key.endswith(SELF_WRITE_SCHEMA_SUFFIX)


class FileSyncClients(NamedTuple):
    s3: Any
    sqs: Any
    lambda_client: Any
    asset_table: Any
    bucket_table: Any
    state_table: Any


def file_sync_clients() -> FileSyncClients:
    """The module's clients and tables, read at call time so tests replace them."""
    return FileSyncClients(s3_client, sqs_client, lambda_client, asset_table, bucket_table, state_table)


class _AssetWork:
    """What one asset needs from the prune function after the walk, and the records behind it."""

    def __init__(self, generation: Any):
        self.generation = generation
        self.removals: Set[str] = set()
        self.removal_records: Set[str] = set()
        self.restore_file_index = False
        self.restore_records: Set[str] = set()


def _audit(operation: str, database_id: str, asset_id: str, file_path: Any = None, failed: bool = False) -> None:
    """Record one applied write. Best effort: an audit problem never fails the record."""
    ctx = current_audit_context()
    if ctx is None:
        return
    log_action(ctx.event, AUDIT_ACTION, outcome="failed" if failed else "success",
               reason="internal" if failed else None, database_id=database_id, asset_id=asset_id,
               file_path=file_path, details={"operation": operation})


def _removal_state(clients: FileSyncClients, action: Any, counts: Dict[str, int]) -> Any:
    """Whether the removal is applied as archived (True), as gone (False), or not at all (None). The state of the
    key is read again here, because the queue is not ordered and a restore or re-upload may have landed since the
    record was routed; a key that is live again keeps its rows."""
    if not action.bucket or not action.key:
        return getattr(action, "archived", False)
    truth = dataCatalogFileRouting.classify_key_truth(clients.s3, action.bucket, action.key)
    if truth.state == dataCatalogFileRouting.LIVE:
        counts["removalSupersededByLive"] = counts.get("removalSupersededByLive", 0) + 1
        return None
    return truth.state == dataCatalogFileRouting.ARCHIVED


def _apply(decision: RouteDecision, identifier: str, clients: FileSyncClients,
           launch_ctx: dataCatalogLaunches.LaunchContext, work: "OrderedDict[Tuple[str, str], _AssetWork]",
           counts: Dict[str, int]) -> None:
    database_id, asset_id = decision.database_id, decision.asset_id
    for action in decision.actions:
        if isinstance(action, Ignore):
            counts[action.metric] = counts.get(action.metric, 0) + 1
        elif isinstance(action, LaunchSingleFile):
            outcome = dataCatalogLaunches.launch_single_file(
                launch_ctx, database_id, asset_id, action.relative_file_key, action.version_id, action.reason,
                action.event_time, action.change_source, action.change_workflow_id)
            if outcome == dataCatalogLaunches.SENT:
                _audit(OPERATION_LAUNCH, database_id, asset_id, action.relative_file_key)
            elif outcome == dataCatalogLaunches.COALESCED:
                counts["launchCoalesced"] = counts.get("launchCoalesced", 0) + 1
                _audit(OPERATION_WHOLE_ASSET, database_id, asset_id)
            elif outcome == dataCatalogLaunches.ABSORBED:
                counts["launchAbsorbed"] = counts.get("launchAbsorbed", 0) + 1
            elif outcome == dataCatalogLaunches.RECORD_MISSING:
                counts["catalogRecordMissing"] = counts.get("catalogRecordMissing", 0) + 1
        elif isinstance(action, RequestWholeAsset):
            outcome = dataCatalogState.send_whole_asset_run(
                clients.state_table, clients.sqs, launch_ctx.queue_url, database_id, asset_id, action.reason,
                dataCatalogLaunches.utc_iso(launch_ctx.now))
            if outcome in dataCatalogState.SENT_OUTCOMES:
                _audit(OPERATION_WHOLE_ASSET, database_id, asset_id)
        elif isinstance(action, RemoveFile):
            archived = _removal_state(clients, action, counts)
            if archived is None:
                continue
            dataCatalogFileRouting.apply_file_removal(clients.state_table, database_id, asset_id,
                                                      action.relative_file_key, archived, launch_ctx.now)
            _audit(OPERATION_REMOVE_FILE, database_id, asset_id, action.relative_file_key)
            entry = work.setdefault((database_id, asset_id), _AssetWork(decision.generation))
            entry.removals.add(action.relative_file_key)
            entry.removal_records.add(identifier)
        elif isinstance(action, DropFileRows):
            if _removal_state(clients, action, counts) is None:
                continue
            dataCatalogFileRouting.apply_file_removal(clients.state_table, database_id, asset_id,
                                                      action.relative_file_key, False, launch_ctx.now)
            _audit(OPERATION_DROP_FILE_ROWS, database_id, asset_id, action.relative_file_key)
        elif isinstance(action, MarkCoverageCheckDue):
            try:
                clients.state_table.update_item(
                    Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
                    UpdateExpression="SET coverageCheckDue = :t", ConditionExpression="attribute_exists(recordKey)",
                    ExpressionAttributeValues={":t": True})
                _audit(OPERATION_COVERAGE_CHECK, database_id, asset_id)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
        elif isinstance(action, RestoreFileIndex):
            entry = work.setdefault((database_id, asset_id), _AssetWork(decision.generation))
            entry.restore_file_index = True
            entry.restore_records.add(identifier)


def _prune(clients: FileSyncClients, work: "OrderedDict[Tuple[str, str], _AssetWork]",
           failures: Set[str]) -> None:
    for (database_id, asset_id), entry in work.items():
        calls: List[Tuple[str, dict, Set[str]]] = []
        if entry.removals:
            calls.append((OPERATION_REMOVE_FILES, {
                "operation": OPERATION_REMOVE_FILES, "databaseId": database_id, "assetId": asset_id,
                "relativeFileKeys": sorted(entry.removals), "tableNames": [], "generationSeen": entry.generation},
                entry.removal_records))
        if entry.restore_file_index:
            calls.append((OPERATION_RESTORE_FILE_INDEX, {
                "operation": OPERATION_RESTORE_FILE_INDEX, "databaseId": database_id, "assetId": asset_id,
                "generationSeen": entry.generation}, entry.restore_records))
        for operation, payload, records in calls:
            try:
                # Read here, not at import or at the top of the invocation: a deployment without the prune
                # function fails only the records that need it.
                function_name = os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"]
                dataCatalogFileRouting.invoke_prune(clients.lambda_client, function_name, payload)
                _audit(operation, database_id, asset_id)
            except Exception as error:  # noqa: BLE001 - every contributing record is redelivered
                logger.error(f"Prune {operation} failed for {len(records)} record(s): "
                             f"{exception_log_summary(error)}")
                _audit(operation, database_id, asset_id, failed=True)
                failures.update(records)


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Dict[str, Any]:
    logger.info(f"Asset data catalog file sync: {event_log_summary(event)}")
    clients = file_sync_clients()
    route_ctx = RouteContext(clients.s3, clients.asset_table, clients.bucket_table, clients.state_table)
    launch_ctx = dataCatalogLaunches.LaunchContext(
        clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], clients.state_table,
        dataCatalogLaunches.now_epoch(), set())
    failures: Set[str] = set()
    counts: Dict[str, int] = {}
    work: "OrderedDict[Tuple[str, str], _AssetWork]" = OrderedDict()
    order: List[str] = [batch_item_identifier(r) for r in ((event.get("Records") or []) if isinstance(event, dict) else [])]

    units = []
    # A body that carries no unit (not an SNS notification, here or nested) is logged once with its shape and
    # counted in UnreadableIndexerMessages, then skipped, as the other file indexer consumers do (#1735).
    unreadable = UnreadableMessages(CONSUMER, logger)
    for sqs_record in (event.get("Records") or []) if isinstance(event, dict) else []:
        # One record at a time: a body the envelope walker cannot read (a `Records` that is not a list, say) fails
        # that record, not the whole batch.
        try:
            units.extend(iter_units({"Records": [sqs_record]}, unreadable))
        except Exception as error:  # noqa: BLE001
            logger.error(f"Record {batch_item_identifier(sqs_record) or '(no id)'} could not be read: "
                         f"{exception_log_summary(error)}")
            failures.add(batch_item_identifier(sqs_record))
    # A standard queue does not keep time order. Within one batch the S3 events run in event-time order (stable
    # for equal times), so a removal never overtakes the write that followed it.
    units.sort(key=lambda unit: str((unit[2] or {}).get("eventTime") or "") if unit[1] == KIND_S3 else "")
    for sqs_record, kind, payload in units:
        identifier = batch_item_identifier(sqs_record)
        sent_at = (sqs_record.get("attributes") or {}).get("SentTimestamp")
        launch_ctx.delivery_key = f"{identifier}:{sent_at}" if identifier and sent_at else ""
        if kind == KIND_DECODE_FAILURE:
            logger.error(f"Record {identifier or '(no id)'} could not be decoded")
            failures.add(identifier)
            continue
        if kind != KIND_S3:
            continue
        if is_early_self_write(payload):
            counts["selfWriteEarlySkip"] = counts.get("selfWriteEarlySkip", 0) + 1
            continue
        try:
            decision = route_s3(payload, route_ctx)
            _apply(decision, identifier, clients, launch_ctx, work, counts)
        except Exception as error:  # noqa: BLE001 - the queue redelivers the record
            logger.error(f"Record {identifier or '(no id)'} failed: {exception_log_summary(error)}")
            failures.add(identifier)
    _prune(clients, work, failures)
    unreadable.report()

    logger.info(json.dumps({"dataCatalogMetrics": counts}, sort_keys=True))
    unreportable = [identifier for identifier in failures if not identifier]
    if unreportable:
        logger.error("A failed record has no identifier and cannot be reported")
    reported = [{"itemIdentifier": identifier} for identifier in order if identifier in failures and identifier]
    return with_batch_item_failures({"statusCode": 200}, event, reported)
