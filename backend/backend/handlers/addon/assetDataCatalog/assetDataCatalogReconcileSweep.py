# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog reconcile sweep (schedule and operator invoke).

The sweep backs up every event the catalog depends on: it finds work the subscribers missed and finishes work the
pipeline left half done. One pass walks four phases in order and continues itself when time runs short:

* ``assetScan``: a ``Scan`` of the asset table for assets that carry the capability and have no catalog record, which
  get a synthetic ``vams:reconcile`` body (a lost stream event, and the add-on switched on over existing assets).
* ``catalogedAssets``: each ``enabling`` or ``enabled`` record (``CatalogedAssetsGSI``, or the per-database index):
  synthetic reconcile for a gone, archived or opted-out asset, a record of another Glue database and a stuck
  ``enabling`` record; the coverage diff for ``coverageCheckDue`` and for a stored root the location index does not
  cover yet; stale pending runs sent again; schema drift; superseded run folders; finished ``openRuns`` entries
  (their folders deleted through the prune function, their pending markers cleared); ``appendPendingRunIds``.
* ``deregisteredRecords``: a ``Scan`` of the catalog-state table for ``deregistering`` and ``deregistered`` records
  (the cataloged-assets index holds neither): a stuck ``deregistering`` record, ``openRuns`` and
  ``appendPendingRunIds``.
* ``orphans``: Glue tables and ``file_index`` partitions that no cataloged record owns.

Cost and safety: every read is paged (``limit`` is the page size), the pass checks the time left before each record
and continues itself (``MAX_SWEEP_INVOCATIONS`` bounds the chain), a registration that is not active skips an asset's
rows, the orphan purge reads Glue before it reads the owners and leaves young entries, and nothing here deletes an
S3 object: the only deletions are Glue tables and partitions of the catalog's own database, and the prune function
deletes only objects the catalog wrote. ``dryRun`` performs no send, invoke (apart from the details reads), update
or delete.

Every action performed is recorded as the audit action ``assetDataCatalogSweep``. Logs carry ids, phases and counts,
never a record, a page or a payload.
"""

import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

from common import assetLocations, catalogPaths, fileAttribution
from common.addonAssetCapabilities import DATA_CATALOG_INDEXABLE_CAPABILITY_ID
from common.bucketRegistrations import bucket_status
from common.eventLogSummary import event_log_summary, exception_log_summary
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import s3_asset_client
from common.workflows.executionOutputs import TERMINAL_STATUSES
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger
from models.addon.assetDataCatalog import (
    MAX_SCHEMA_BYTES,
    SWEEP_PHASES,
    DataCatalogSchemaError,
    ReconcileSweepRequestModel,
    decode_start_after,
    encode_start_after,
    parse_catalog_schema_bytes,
)

from . import dataCatalogFileRouting, dataCatalogLaunches, dataCatalogState
from .catalogLaunch import build_execution_details_event
from .dataCatalogCoverageDiff import CoverageContext, CoverageListingTooLargeError, run_coverage_diff
from .dataCatalogKeys import asset_key, schema_hash

logger = safeLogger(service_name="AssetDataCatalogReconcileSweep")

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
# One attempt per call: the prune function and the details read are idempotent, and a botocore retry after a read
# timeout would only start a second call beside the first. 910 s is above the prune function's own 900 s.
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=910, connect_timeout=10)

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    bucket_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    state_table_name = get_table_name(ResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE)
except Exception as error:
    logger.exception("Failed loading resource names")
    raise error

s3_client = s3_asset_client
sqs_client = boto3.client("sqs", config=retry_config)
glue_client = boto3.client("glue", config=retry_config)
lambda_client = boto3.client("lambda", config=invoke_config)
_dynamodb = boto3.resource("dynamodb", config=retry_config)
asset_table = _dynamodb.Table(asset_table_name)
bucket_table = _dynamodb.Table(bucket_table_name)
state_table = _dynamodb.Table(state_table_name)

MAX_SWEEP_INVOCATIONS = 200
SWEEP_CONTINUE_BELOW_MS = 120000
# A call that can take as long as the prune function (a coverage diff, a prune invoke) starts only with this much
# time left; otherwise the record is left for the continuation.
HEAVY_CALL_MIN_MS = 240000
PENDING_RUN_RESEND_AFTER_SECONDS = 1200
OPEN_RUN_DETAILS_AFTER_SECONDS = 1800
DEREGISTERING_STUCK_SECONDS = 900
CATALOG_STATE_MACHINE_TIMEOUT_SECONDS = 20700
GLUE_TABLE_WARN_THRESHOLD = 160000
GLUE_TABLE_QUOTA = "200,000"
OPEN_RUN_REMOVE_ATTEMPTS = 3
DEFAULT_PAGE_SIZE = 100
GLUE_PARTITION_DELETE_BATCH = 25
# An orphan candidate younger than this is left alone: the cataloged-assets index is eventually consistent, and a
# table is created moments after its record.
ORPHAN_MIN_AGE_SECONDS = 3600
SCHEMA_RELATIVE_KEY = ".vams-catalog/schema.json"
FILE_INDEX_TABLE = "file_index"
_ORPHAN_TABLE = re.compile(r"^a_[0-9a-f]{32}_.+\Z")
AUDIT_ACTION = "assetDataCatalogSweep"
DELETED_SUFFIX = "#deleted"

_ENABLED_STATES = (dataCatalogState.STATE_ENABLING, dataCatalogState.STATE_ENABLED)
_DEREGISTER_STATES = (dataCatalogState.STATE_DEREGISTERING, dataCatalogState.STATE_DEREGISTERED)
_PENDING_RUN_ATTRIBUTES = ("pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt")
_REPROCESS_ATTRIBUTES = ("pendingReprocessRunId", "pendingReprocessSince")

__all__ = ["MAX_SWEEP_INVOCATIONS", "SWEEP_PHASES", "TERMINAL_STATUSES", "decode_start_after", "encode_start_after",
           "lambda_handler", "sweep_clients"]


class SweepClients(NamedTuple):
    s3: Any
    sqs: Any
    glue: Any
    lambda_client: Any
    asset_table: Any
    bucket_table: Any
    state_table: Any


def sweep_clients() -> SweepClients:
    """The module's clients and tables, read at call time so tests replace them."""
    return SweepClients(s3_client, sqs_client, glue_client, lambda_client, asset_table, bucket_table, state_table)


class _Continue(Exception):
    """The pass runs short of time: carry on in a new invocation from this position."""

    def __init__(self, phase: str, last_key: Optional[dict]):
        super().__init__(phase)
        self.phase = phase
        self.last_key = last_key


# --------------------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------------------

def _epoch_of(value: Any) -> Optional[int]:
    """Epoch seconds of a UTC ISO 8601 text, or None."""
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return int((parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp())


def _number(value: Any) -> Optional[int]:
    if value is None or isinstance(value, (bool, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _key_of(item: dict, names: Tuple[str, ...]) -> dict:
    return {name: item[name] for name in names if name in item}


class _Sweep:
    """One invocation: its request, clients, clock, and the actions it takes."""

    def __init__(self, request: ReconcileSweepRequestModel, context: Any, event: Any):
        self.request = request
        self.context = context
        self.event = event
        self.clients = sweep_clients()
        self.now = dataCatalogLaunches.now_epoch()
        self.dry_run = request.dryRun
        self.actions: List[Dict[str, Any]] = []
        self.page_size = request.limit or DEFAULT_PAGE_SIZE
        self._instance_id: Optional[str] = None
        self.counts: Dict[str, int] = {}
        self.finished: Optional[dict] = None
        self.owned: Optional[Set[str]] = None
        self.flag_set_by_this_sweep = False

    # -- time ------------------------------------------------------------------------------------------------

    def remaining_ms(self) -> float:
        try:
            return float(self.context.get_remaining_time_in_millis())
        except Exception:  # noqa: BLE001 - a context without the call has no deadline to respect
            return float("inf")

    def check_time(self, phase: str, last_key: Optional[dict]) -> None:
        if self.remaining_ms() < SWEEP_CONTINUE_BELOW_MS:
            raise _Continue(phase, last_key)

    def check_heavy(self, phase: str, last_key: Optional[dict]) -> None:
        if self.remaining_ms() < HEAVY_CALL_MIN_MS:
            raise _Continue(phase, last_key)

    # -- recording -------------------------------------------------------------------------------------------

    def record(self, action: str, database_id: Optional[str] = None, asset_id: Optional[str] = None,
               **fields: Any) -> None:
        entry: Dict[str, Any] = {"action": action}
        if database_id is not None:
            entry["databaseId"] = database_id
            entry["assetId"] = asset_id
        entry.update(fields)
        self.actions.append(entry)
        self.counts[action] = self.counts.get(action, 0) + 1

    def audit(self, action: str, database_id: Optional[str] = None, asset_id: Optional[str] = None,
              failed: bool = False, entity_type: Optional[str] = None, entity_id: Optional[str] = None) -> None:
        """Record one performed action. Best effort: an audit problem never stops the pass."""
        if self.dry_run:
            return
        ctx = current_audit_context()
        if ctx is None:
            return
        kwargs: Dict[str, Any] = {"outcome": "failed" if failed else "success",
                                  "reason": "internal" if failed else None, "details": {"operation": action}}
        if entity_type:
            kwargs["entity_type"] = entity_type
            kwargs["entity_id"] = entity_id
        else:
            kwargs["database_id"] = database_id
            kwargs["asset_id"] = asset_id
        log_action(ctx.event, AUDIT_ACTION, **kwargs)

    # -- shared reads ----------------------------------------------------------------------------------------

    def instance_id(self) -> str:
        if self._instance_id is None:
            self._instance_id = dataCatalogState.current_catalog_instance_id(
                self.clients.glue, os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"])
        return self._instance_id

    def launch_ctx(self) -> dataCatalogLaunches.LaunchContext:
        return dataCatalogLaunches.LaunchContext(
            self.clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], self.clients.state_table,
            self.now, set())

    def registration_of(self, live_row: dict) -> Optional[dict]:
        rows = fileAttribution.registrations_of_bucket_id(self.clients.bucket_table, live_row.get("bucketId"))
        return rows[0] if rows else None

    def send_synthetic(self, database_id: str, asset_id: str, reason: str) -> None:
        if os.environ.get("ASSET_DATA_CATALOG_SUBSCRIBERS_ENABLED", "true") == "false":
            # Nothing reads the asset sync queue if the subscriber mappings are turned off; a body sent now would wait
            # in the queue (14 days) and be sent again by every pass.
            self.record("syntheticRecord", database_id, asset_id, reason=reason, held=True)
            return
        self.record("syntheticRecord", database_id, asset_id, reason=reason)
        if self.dry_run:
            return
        self.clients.sqs.send_message(QueueUrl=os.environ["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"],
                                      MessageBody=json.dumps(dataCatalogState.asset_reconcile_body(database_id,
                                                                                                    asset_id)))
        self.audit("syntheticRecord", database_id, asset_id)

    def not_connected(self, database_id: str, asset_id: str) -> None:
        self.record("skipped", database_id, asset_id, reason="bucketNotConnected")

    # -- phases ----------------------------------------------------------------------------------------------

    def run(self, phases: List[str], start_phase: str, last_key: Optional[dict]) -> Optional[_Continue]:
        """Walk ``phases`` from ``start_phase`` (after ``last_key``). Returns the position to continue from, or None."""
        handlers = {"assetScan": self.phase_asset_scan, "catalogedAssets": self.phase_cataloged_assets,
                    "deregisteredRecords": self.phase_deregistered_records, "orphans": self.phase_orphans}
        started = False
        try:
            for phase in phases:
                if phase == start_phase:
                    started = True
                if not started:
                    continue
                handlers[phase](last_key if phase == start_phase else None)
        except _Continue as position:
            return position
        return None

    def _scan_pages(self, phase: str, call: Any, last_key: Optional[dict], limit: Optional[int]) -> Iterator[dict]:
        """Items of a paged ``Scan`` or ``Query`` after ``last_key``. The position a continuation resumes from is the
        ``LastEvaluatedKey`` of the last page that was read to its end (``self.finished``), whether or not the page
        held a match: a filtered ``Scan`` evaluates many items to return few, so a position kept per match would not
        advance over empty pages. A continuation inside a page reads that page again (every row step is idempotent).
        ``limit`` is the evaluated page size; ``None`` leaves the page at DynamoDB's 1 MB."""
        self.finished = last_key
        start = last_key
        while True:
            self.check_time(phase, self.finished)
            kwargs: Dict[str, Any] = {}
            if limit:
                kwargs["Limit"] = limit
            if start:
                kwargs["ExclusiveStartKey"] = start
            page = call(**kwargs)
            for item in page.get("Items") or []:
                self.check_time(phase, self.finished)
                yield item
            if "LastEvaluatedKey" not in page:
                return
            start = page["LastEvaluatedKey"]
            self.finished = start

    # assetScan ------------------------------------------------------------------------------------------------

    def phase_asset_scan(self, last_key: Optional[dict]) -> None:
        filter_expression = Attr("assetCapabilities").contains(DATA_CATALOG_INDEXABLE_CAPABILITY_ID)
        if self.request.databaseId:
            filter_expression = filter_expression & Attr("databaseId").eq(self.request.databaseId)
        scan = self.clients.asset_table.scan
        pages = self._scan_pages(
            "assetScan", lambda **kw: scan(FilterExpression=filter_expression, **kw), last_key, self.request.limit)
        for row in pages:
            database_id, asset_id = row.get("databaseId"), row.get("assetId")
            if not isinstance(database_id, str) or not isinstance(asset_id, str) or database_id.endswith(
                    DELETED_SUFFIX):
                continue
            try:
                if dataCatalogState.get_asset_record(self.clients.state_table, database_id, asset_id) is not None:
                    continue
                registration = self.registration_of(row)
                if registration is None or bucket_status(registration) != "active":
                    self.not_connected(database_id, asset_id)
                    continue
                self.send_synthetic(database_id, asset_id, "noRecord")
            except _Continue:
                raise
            except Exception as error:  # noqa: BLE001 - one asset never stops the pass
                logger.error(f"Asset scan failed for database {database_id} asset {asset_id}: "
                             f"{exception_log_summary(error)}")

    # catalogedAssets ------------------------------------------------------------------------------------------

    def phase_cataloged_assets(self, last_key: Optional[dict]) -> None:
        if last_key is None:
            self.warn_when_glue_is_large()
        state = self.clients.state_table
        if self.request.databaseId:
            call = lambda **kw: state.query(  # noqa: E731
                IndexName="CatalogedAssetsByDatabaseGSI",
                KeyConditionExpression=Key("catalogedDatabaseId").eq(self.request.databaseId), **kw)
        else:
            call = lambda **kw: state.query(  # noqa: E731
                IndexName="CatalogedAssetsGSI",
                KeyConditionExpression=Key("allListPartition").eq(dataCatalogState.CATALOG_LIST_PARTITION), **kw)
        for item in self._scan_pages("catalogedAssets", call, last_key, self.page_size):
            database_id, asset_id = item.get("databaseId"), item.get("assetId")
            if not isinstance(database_id, str) or not isinstance(asset_id, str):
                continue
            try:
                self.sweep_record("catalogedAssets", database_id, asset_id)
            except _Continue:
                raise
            except Exception as error:  # noqa: BLE001
                logger.error(f"Sweep failed for database {database_id} asset {asset_id}: "
                             f"{exception_log_summary(error)}")

    def warn_when_glue_is_large(self) -> None:
        """One count of the add-on database's tables at the start of the cataloged-assets phase. It stops as soon
        as the count passes the threshold or the time runs short."""
        count = 0
        token: Optional[str] = None
        try:
            while True:
                kwargs: Dict[str, Any] = {"DatabaseName": os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]}
                if token:
                    kwargs["NextToken"] = token
                page = self.clients.glue.get_tables(**kwargs)
                count += len(page.get("TableList") or [])
                if count > GLUE_TABLE_WARN_THRESHOLD:
                    logger.warning(f"The catalog database holds at least {count} tables; Glue allows {GLUE_TABLE_QUOTA} "
                                   f"per database")
                    return
                token = page.get("NextToken")
                if not token or self.remaining_ms() < SWEEP_CONTINUE_BELOW_MS:
                    return
        except ClientError as error:
            logger.warning(f"The catalog database's tables could not be counted: {_code(error)}")

    # deregisteredRecords --------------------------------------------------------------------------------------

    def phase_deregistered_records(self, last_key: Optional[dict]) -> None:
        """The records of the sparse ``DeregisteredAssetsGSI`` (set on a record while it is ``deregistering`` or
        ``deregistered``). ``backfillDeregistered`` reads the whole table with a filtered ``Scan`` instead and sets the
        attribute on records an earlier build left without it (a one-time repair for a stack that already holds such
        records; the index backfills only the rows that carry the attribute)."""
        state = self.clients.state_table
        backfill = self.request.backfillDeregistered
        if backfill:
            condition = Attr("recordKey").eq(dataCatalogState.ASSET_RECORD_KEY) & Attr("state").is_in(
                list(_DEREGISTER_STATES))
            if self.request.databaseId:
                condition = condition & Attr("databaseId").eq(self.request.databaseId)
            call = lambda **kw: state.scan(FilterExpression=condition, **kw)  # noqa: E731
            limit = self.request.limit
        else:
            key = Key(dataCatalogState.DEREGISTERED_LIST_ATTRIBUTE).eq(dataCatalogState.DEREGISTERED_LIST_PARTITION)
            extra = {"FilterExpression": Attr("databaseId").eq(self.request.databaseId)} if self.request.databaseId \
                else {}
            call = lambda **kw: state.query(  # noqa: E731
                IndexName=dataCatalogState.DEREGISTERED_INDEX, KeyConditionExpression=key, **extra, **kw)
            limit = self.page_size
        for item in self._scan_pages("deregisteredRecords", call, last_key, limit):
            database_id, asset_id = item.get("databaseId"), item.get("assetId")
            if not isinstance(database_id, str) or not isinstance(asset_id, str):
                continue
            try:
                if backfill and not item.get(dataCatalogState.DEREGISTERED_LIST_ATTRIBUTE) and not self.dry_run:
                    self.mark_deregistered(database_id, asset_id)
                self.sweep_record("deregisteredRecords", database_id, asset_id)
            except _Continue:
                raise
            except Exception as error:  # noqa: BLE001
                logger.error(f"Sweep failed for database {database_id} asset {asset_id}: "
                             f"{exception_log_summary(error)}")

    def mark_deregistered(self, database_id: str, asset_id: str) -> None:
        self.clients.state_table.update_item(
            Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
            UpdateExpression=f"SET {dataCatalogState.DEREGISTERED_LIST_ATTRIBUTE} = :p",
            ConditionExpression="attribute_exists(recordKey) AND #s IN (:a, :b)",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={":p": dataCatalogState.DEREGISTERED_LIST_PARTITION,
                                       ":a": dataCatalogState.STATE_DEREGISTERING,
                                       ":b": dataCatalogState.STATE_DEREGISTERED})
        self.audit("backfillDeregistered", database_id, asset_id)

    # orphans --------------------------------------------------------------------------------------------------

    def phase_orphans(self, last_key: Optional[dict]) -> None:
        """Glue tables (``a_`` prefix) and ``file_index`` partitions whose asset key no cataloged record holds.
        Resumable: the position is the stage (``tables``, then ``partitions``) and Glue's own ``NextToken``, so a
        continuation does not list again what an earlier invocation finished. The owners are read once per
        invocation, when the first candidate is found. Entries younger than ``ORPHAN_MIN_AGE_SECONDS`` are left:
        a record is written before its tables, and the owner index is eventually consistent, so an entry that
        young may belong to a record the owner read did not see.

        ``GetTables`` ``Expression`` is a regular expression in Glue's documentation and its anchoring is not
        relied on: it only narrows the pages, and every name is checked again here against ``a_{32 hex}_``."""
        database = os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]
        glue = self.clients.glue
        stage = (last_key or {}).get("stage", "tables")
        token = (last_key or {}).get("token")
        self.owned: Optional[Set[str]] = None
        while stage == "tables":
            self.check_time("orphans", {"stage": "tables", "token": token})
            kwargs: Dict[str, Any] = {"DatabaseName": database, "Expression": "a_.*"}
            if token:
                kwargs["NextToken"] = token
            page = glue.get_tables(**kwargs)
            for table in page.get("TableList") or []:
                name = table.get("Name", "")
                if not _ORPHAN_TABLE.match(name) or not self._old_enough(table.get("CreateTime")):
                    continue
                if name[2:34] not in self.owners():
                    self.record("purgeTable", table=name)
                    if not self.dry_run:
                        self.purge_table(database, name)
            token = page.get("NextToken")
            if not token:
                stage = "partitions"
        while stage == "partitions":
            self.check_time("orphans", {"stage": "partitions", "token": token})
            kwargs = {"DatabaseName": database, "TableName": FILE_INDEX_TABLE}
            if token:
                kwargs["NextToken"] = token
            page = glue.get_partitions(**kwargs)
            stale = []
            for partition in page.get("Partitions") or []:
                values = partition.get("Values") or []
                if len(values) == 2 and self._old_enough(partition.get("CreationTime")) and values[1] not in self.owners():
                    stale.append(list(values))
            for values in stale:
                self.record("purgePartition", assetKey=values[1])
            if stale and not self.dry_run:
                for start in range(0, len(stale), GLUE_PARTITION_DELETE_BATCH):
                    self.purge_partitions(database, stale[start:start + GLUE_PARTITION_DELETE_BATCH])
            token = page.get("NextToken")
            if not token:
                return

    def owners(self) -> Set[str]:
        if self.owned is None:
            self.owned = self.owned_asset_keys()
        return self.owned

    def _old_enough(self, created: Any) -> bool:
        if not isinstance(created, datetime):
            return True
        stamp = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
        return stamp.timestamp() <= self.now - ORPHAN_MIN_AGE_SECONDS

    def owned_asset_keys(self) -> Set[str]:
        keys: Set[str] = set()
        kwargs: Dict[str, Any] = {
            "IndexName": "CatalogedAssetsGSI",
            "KeyConditionExpression": Key("allListPartition").eq(dataCatalogState.CATALOG_LIST_PARTITION),
            "Limit": 1000}
        while True:
            page = self.clients.state_table.query(**kwargs)
            for item in page.get("Items") or []:
                if item.get("assetKey"):
                    keys.add(item["assetKey"])
                elif item.get("databaseId") and item.get("assetId"):
                    keys.add(asset_key(item["databaseId"], item["assetId"]))
            if "LastEvaluatedKey" not in page:
                return keys
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def purge_table(self, database: str, name: str) -> None:
        try:
            self.clients.glue.delete_table(DatabaseName=database, Name=name)
            self.audit("purgeTable", entity_type="system", entity_id=name)
        except ClientError as error:
            if _code(error) != "EntityNotFoundException":
                logger.error(f"Deleting an orphan table failed: {_code(error)}")
                self.audit("purgeTable", failed=True, entity_type="system", entity_id=name)

    def purge_partitions(self, database: str, batch: List[List[str]]) -> None:
        response = self.clients.glue.batch_delete_partition(
            DatabaseName=database, TableName=FILE_INDEX_TABLE,
            PartitionsToDelete=[{"Values": values} for values in batch])
        errors = response.get("Errors") or []
        if errors:
            codes = sorted({(e.get("ErrorDetail") or {}).get("ErrorCode", "unknown") for e in errors})
            logger.error(f"Deleting orphan partitions failed for {len(errors)} of {len(batch)}: {codes}")
        for values in batch:
            self.audit("purgePartition", failed=bool(errors), entity_type="system", entity_id=values[1])

    # -- one record ------------------------------------------------------------------------------------------

    def sweep_record(self, phase: str, database_id: str, asset_id: str) -> None:
        clients = self.clients
        record = dataCatalogState.get_asset_record(clients.state_table, database_id, asset_id)
        if record is None:
            return
        state = record.get("state")
        if phase == "catalogedAssets" and state not in _ENABLED_STATES:
            return
        if phase == "deregisteredRecords":
            if state not in _DEREGISTER_STATES:
                return
            if state == dataCatalogState.STATE_DEREGISTERED and not record.get("openRuns") and not record.get(
                    "appendPendingRunIds"):
                return                                    # nothing to read for a quiet deregistered record
        live_row, archived = fileAttribution.read_asset_row(clients.asset_table, database_id, asset_id, True)
        registration = None
        if live_row is not None and not archived:
            registration = self.registration_of(live_row)
            if registration is None or bucket_status(registration) != "active":
                self.not_connected(database_id, asset_id)
                return
        diff_done = False
        self.flag_set_by_this_sweep = False

        if phase == "catalogedAssets":
            reason = self.synthetic_reason(record, live_row, archived)
            if reason:
                self.send_synthetic(database_id, asset_id, reason)
        elif state == dataCatalogState.STATE_DEREGISTERING and self.age(record) > DEREGISTERING_STUCK_SECONDS:
            self.send_synthetic(database_id, asset_id, "stuckDeregistering")

        live = (live_row is not None and not archived and registration is not None
                and DATA_CATALOG_INDEXABLE_CAPABILITY_ID in (live_row.get("assetCapabilities") or []))
        asset_root = None
        if live and assetLocations.is_folder_location((live_row.get("assetLocation") or {}).get("Key")):
            asset_root = catalogPaths.asset_root_key(live_row, registration)

        # Each step runs on its own: one that keeps failing (a schema read that answers 403, say) never keeps the
        # open runs of the record from being cleaned. The steps are in order, with the cleanup
        # of finished runs before the schema read.
        if phase == "catalogedAssets" and live:
            if asset_root is not None:
                cause = self.diff_cause(record, live_row, registration, asset_root)
                if cause:
                    diff_done = bool(self.step("coverageDiff", database_id, asset_id, self.run_diff, phase,
                                               database_id, asset_id, asset_root, cause))
            self.step("resendPendingRun", database_id, asset_id, self.resend_pending_runs, record, database_id,
                      asset_id)
        cleaned = self.step("openRuns", database_id, asset_id, self.clean_open_runs, phase, record, database_id,
                            asset_id)
        record = cleaned if isinstance(cleaned, dict) else record
        cleared = self.step("appendPending", database_id, asset_id, self.clear_append_pending, record, database_id,
                            asset_id)
        record = cleared if isinstance(cleared, dict) else record
        if phase == "catalogedAssets" and live:
            self.step("supersededLocations", database_id, asset_id, self.delete_superseded, record, database_id,
                      asset_id)
            if asset_root is not None:
                self.step("schemaCheck", database_id, asset_id, self.check_schema, record, registration, live_row,
                          asset_root, database_id, asset_id)
        if (state in _ENABLED_STATES and not diff_done and asset_root is not None and record is not None
                and record.get("coverageCheckDue") and self.flag_set_by_this_sweep):
            self.step("coverageDiff", database_id, asset_id, self.run_diff, phase, database_id, asset_id, asset_root,
                      "appendPending")

    def step(self, name: str, database_id: str, asset_id: str, call: Any, *args: Any) -> Any:
        """Run one step of a record. Anything but running out of time is recorded as that step's outcome
        (``stepFailed``, with the error class or the AWS error code) and logged with the ids; the record's other
        steps still run."""
        try:
            return call(*args)
        except _Continue:
            raise
        except Exception as error:  # noqa: BLE001
            code = _code(error) if isinstance(error, ClientError) else type(error).__name__
            self.record("stepFailed", database_id, asset_id, step=name, error=code)
            logger.error(f"Sweep step {name} failed for database {database_id} asset {asset_id}: "
                         f"{exception_log_summary(error)}")
            return None

    def age(self, record: dict) -> float:
        stamp = _epoch_of(record.get("dateModified"))
        return 0 if stamp is None else self.now - stamp

    def synthetic_reason(self, record: dict, live_row: Optional[dict], archived: bool) -> Optional[str]:
        if live_row is None:
            return "assetGone"
        if archived:
            return "assetArchived"
        if DATA_CATALOG_INDEXABLE_CAPABILITY_ID not in (live_row.get("assetCapabilities") or []):
            return "notOptedIn"
        if record.get("catalogInstanceId") != self.instance_id():
            return "catalogInstanceMismatch"
        if record.get("state") == dataCatalogState.STATE_ENABLING and self.age(record) > (
                2 * CATALOG_STATE_MACHINE_TIMEOUT_SECONDS):
            return "stuckEnabling"
        return None

    def diff_cause(self, record: dict, live_row: dict, registration: dict, asset_root: str) -> Optional[str]:
        if record.get("coverageCheckDue"):
            return "coverageCheckDue"
        derived = assetLocations.derive_location(
            registration, fileAttribution.live_database_id(live_row["databaseId"]), live_row["assetId"])
        if asset_root != derived and not (assetLocations.index_ready(self.clients.asset_table.name)
                                          or assetLocations.has_location_attributes(live_row)):
            return "nestedRoot"
        return None

    def run_diff(self, phase: str, database_id: str, asset_id: str, asset_root: str, cause: str) -> bool:
        self.record("coverageDiff", database_id, asset_id, cause=cause)
        if self.dry_run:
            return True
        self.check_heavy(phase, self.finished)
        clients = self.clients
        context = CoverageContext(clients.s3, clients.state_table, clients.asset_table, clients.bucket_table,
                                  clients.lambda_client, os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"],
                                  self.launch_ctx())
        try:
            run_coverage_diff(context, database_id, asset_id, asset_root)
            self.audit("coverageDiff", database_id, asset_id)
        except CoverageListingTooLargeError:
            # A repeat would list the same keys again, so the diff leaves no flag; a reprocess catalogs the asset.
            logger.error(f"The folder of asset {asset_id} in database {database_id} is too large for a coverage "
                         f"diff; reprocess the asset to catalog it")
            self.record("stepFailed", database_id, asset_id, step="coverageDiff", error="listingTooLarge")
            self.audit("coverageDiff", database_id, asset_id, failed=True)
        except Exception as error:  # noqa: BLE001 - the diff restores its own flag; the next pass tries again
            logger.error(f"Coverage diff failed for database {database_id} asset {asset_id}: "
                         f"{exception_log_summary(error)}")
            self.audit("coverageDiff", database_id, asset_id, failed=True)
        return True

    # pending runs ---------------------------------------------------------------------------------------------

    @staticmethod
    def open_run_ids(record: dict) -> Set[str]:
        return {entry.get("runId") for entry in record.get("openRuns") or [] if isinstance(entry, dict)}

    def resend_pending_runs(self, record: dict, database_id: str, asset_id: str) -> None:
        open_ids = self.open_run_ids(record)
        cutoff = self.now - PENDING_RUN_RESEND_AFTER_SECONDS
        # The waiting whole-asset runs (the pending run before it lists the asset, and the next run): sent again when
        # their launch is presumed lost (never stamped as sent, or stamped longer ago than a launch can live).
        due = []
        for run_attribute, reason_attribute, since_attribute, sent_attribute, planned in (
                ("pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince",
                 dataCatalogState.PENDING_LAUNCH_SENT_AT, record.get("plannedAt")),
                ("nextWholeAssetRunId", "nextWholeAssetReason", "nextSince", dataCatalogState.NEXT_LAUNCH_SENT_AT,
                 None)):
            run_id, reason = record.get(run_attribute), record.get(reason_attribute)
            since = _epoch_of(record.get(since_attribute))
            if (run_id and run_id not in open_ids and since is not None and since <= cutoff and not planned
                    and reason in dataCatalogState.WHOLE_ASSET_PENDING_REASONS
                    and dataCatalogState.launch_presumed_lost(record.get(since_attribute), record.get(sent_attribute),
                                                              False, self.now, PENDING_RUN_RESEND_AFTER_SECONDS)):
                due.append((run_id, reason))
        for run_id, reason in due:
            self.record("resendPendingRun", database_id, asset_id, runId=run_id, reason=reason)
        if due and not self.dry_run:
            try:
                dataCatalogState.resend_lost_launches(
                    self.clients.state_table, self.clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"],
                    database_id, asset_id, record, now_epoch=self.now, min_age_seconds=PENDING_RUN_RESEND_AFTER_SECONDS)
                self.audit("resendPendingRun", database_id, asset_id)
            except ClientError as error:
                logger.error(f"Sending a pending run again failed: {_code(error)}")
                self.audit("resendPendingRun", database_id, asset_id, failed=True)
        run_id, since = record.get("pendingReprocessRunId"), _epoch_of(record.get("pendingReprocessSince"))
        if run_id and run_id not in open_ids and since is not None and since <= cutoff:
            self.record("resendPendingRun", database_id, asset_id, runId=run_id, reason="reprocess")
            if not self.dry_run:
                try:
                    dataCatalogLaunches.send_launch_message(self.launch_ctx(), dataCatalogLaunches.build_launch_message(
                        database_id, asset_id, "/", "", run_id, "reprocess"))
                    self.audit("resendPendingRun", database_id, asset_id)
                except ClientError as error:
                    logger.error(f"Sending a reprocess run again failed: {_code(error)}")
                    self.audit("resendPendingRun", database_id, asset_id, failed=True)

    # schema drift ---------------------------------------------------------------------------------------------

    def check_schema(self, record: dict, registration: dict, live_row: dict, asset_root: str, database_id: str,
                     asset_id: str) -> None:
        if record.get("pendingWholeAssetRunId"):
            return
        bucket = registration.get("bucketName")
        key = asset_root + SCHEMA_RELATIVE_KEY
        try:
            head = self.clients.s3.head_object(Bucket=bucket, Key=key)
        except ClientError as error:
            if _code(error) in ("404", "NoSuchKey", "NotFound"):
                return                                    # the record keeps its last schema
            raise
        if head.get("VersionId") and head.get("VersionId") == record.get("schemaVersionId"):
            return
        body = self.clients.s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{MAX_SCHEMA_BYTES}")["Body"].read()
        try:
            parse_catalog_schema_bytes(body)
            current = schema_hash(json.loads(body))
        except (DataCatalogSchemaError, ValueError, TypeError):
            current = None                                # a rejected body counts as changed
        if current is not None and current == record.get("schemaHash"):
            return
        self.record("schemaChange", database_id, asset_id)
        if self.dry_run:
            return
        dataCatalogState.send_whole_asset_run(
            self.clients.state_table, self.clients.sqs, os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"],
            database_id, asset_id, "schemaChange", dataCatalogLaunches.utc_iso(self.now))
        self.audit("schemaChange", database_id, asset_id)

    # superseded run folders -----------------------------------------------------------------------------------

    def delete_superseded(self, record: dict, database_id: str, asset_id: str) -> None:
        grace = int(os.environ.get("DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS", "600")) + 60
        due = False
        rows = dataCatalogState.query_table_records(self.clients.state_table, database_id, asset_id)
        # The run folders of a table dropped when its files were removed wait in ``DROPPED#`` records.
        rows += [{"supersededLocations": [row]} for row in dataCatalogState.query_table_records(
            self.clients.state_table, database_id, asset_id, dataCatalogState.DROPPED_RECORD_PREFIX)]
        for row in rows:
            for entry in row.get("supersededLocations") or []:
                at = _number(entry.get("supersededAt")) if isinstance(entry, dict) else None
                if at is not None and at <= self.now - grace:
                    due = True
        if not due:
            return
        self.record("deleteSuperseded", database_id, asset_id)
        if self.dry_run:
            return
        self.check_heavy("catalogedAssets", self.finished)
        self.prune({"operation": "deleteSuperseded", "databaseId": database_id, "assetId": asset_id},
                   "deleteSuperseded", database_id, asset_id)

    def prune(self, payload: dict, action: str, database_id: str, asset_id: str) -> bool:
        try:
            dataCatalogFileRouting.invoke_prune(self.clients.lambda_client,
                                                os.environ["ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME"], payload)
            self.audit(action, database_id, asset_id)
            return True
        except dataCatalogFileRouting.PruneInvokeError as error:
            logger.error(f"Prune {action} failed for database {database_id} asset {asset_id}: "
                         f"{exception_log_summary(error)}")
            self.audit(action, database_id, asset_id, failed=True)
            return False

    # open runs ------------------------------------------------------------------------------------------------

    def execution_status(self, execution_id: str) -> Tuple[bool, str]:
        """``(terminal, status)`` from the execution details function. A 404 "Execution not found" is terminal; any
        other answer, a 404 "Not Found" (a function that does not serve the route) included, is not."""
        response = self.clients.lambda_client.invoke(
            FunctionName=os.environ["EXECUTION_DETAILS_FUNCTION_NAME"], InvocationType="RequestResponse",
            Payload=json.dumps(build_execution_details_event(execution_id)).encode("utf-8"))
        if response.get("FunctionError") or response.get("StatusCode") != 200:
            return False, ""
        raw = response.get("Payload")
        raw = raw.read() if hasattr(raw, "read") else raw
        try:
            payload = json.loads(raw or b"{}")
            message = json.loads(payload.get("body") or "{}").get("message")
        except (ValueError, TypeError, AttributeError):
            return False, ""
        status_code = payload.get("statusCode")
        if status_code == 404 and message == "Execution not found":
            return True, "NOT_FOUND"
        if status_code == 200 and isinstance(message, dict) and message.get("executionStatus") in TERMINAL_STATUSES:
            return True, message["executionStatus"]
        return False, ""

    def entry_is_terminal(self, entry: dict) -> Tuple[bool, str]:
        if entry.get("endedAt") is not None:
            return True, "ENDED"                          # a recorded exit stamps endedAt
        started = _number(entry.get("startedAt"))
        if started is None:
            return False, ""
        age = self.now - started
        if age > 2 * CATALOG_STATE_MACHINE_TIMEOUT_SECONDS:
            return True, "EXPIRED"
        if age <= OPEN_RUN_DETAILS_AFTER_SECONDS:
            return False, ""
        return self.execution_status(str(entry.get("executionId") or ""))

    def clean_open_runs(self, phase: str, record: Optional[dict], database_id: str, asset_id: str) -> Optional[dict]:
        if record is None or not record.get("openRuns"):
            return record
        for entry in list(reversed(record.get("openRuns") or [])):
            if not isinstance(entry, dict) or not entry.get("executionId"):
                continue
            terminal, status = self.entry_is_terminal(entry)
            if not terminal:
                continue
            run_key = entry.get("runKey")
            if self.dry_run:
                self.record("deleteRunFolder", database_id, asset_id, runKey=run_key)
                self.record("removeOpenRun", database_id, asset_id, executionId=entry["executionId"])
                continue
            if run_key:
                self.check_heavy(phase, self.finished)
                self.record("deleteRunFolder", database_id, asset_id, runKey=run_key)
                if not self.prune({"operation": "deleteRunFolder", "databaseId": database_id, "assetId": asset_id,
                                   "runKey": run_key}, "deleteRunFolder", database_id, asset_id):
                    continue                              # the entry stays for the next pass
            self.record("removeOpenRun", database_id, asset_id, executionId=entry["executionId"])
            if self.remove_open_run(record, database_id, asset_id, entry, status):
                self.audit("removeOpenRun", database_id, asset_id)
            else:
                self.audit("removeOpenRun", database_id, asset_id, failed=True)
            record = dataCatalogState.get_asset_record(self.clients.state_table, database_id, asset_id) or record
        return record

    def remove_open_run(self, record: dict, database_id: str, asset_id: str, entry: dict, status: str) -> bool:
        """One update that removes the entry by ``executionId`` and clears what names its run. Reads again and tries
        again when the list moved, at most ``OPEN_RUN_REMOVE_ATTEMPTS`` times."""
        execution_id, run_id = entry["executionId"], entry.get("runId")
        key = dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY)
        for attempt in range(OPEN_RUN_REMOVE_ATTEMPTS):
            entries = record.get("openRuns") or []
            index = next((i for i, e in enumerate(entries) if isinstance(e, dict)
                          and e.get("executionId") == execution_id), None)
            if index is None:
                return True
            removes = [f"openRuns[{index}]"]
            conditions = [f"openRuns[{index}].executionId = :e"]
            values: Dict[str, Any] = {":e": execution_id}
            sets: List[str] = []
            deletes: List[str] = []
            if status != "SKIPPED" and run_id:
                if record.get("pendingWholeAssetRunId") == run_id:
                    removes += list(_PENDING_RUN_ATTRIBUTES)
                    conditions.append("pendingWholeAssetRunId = :pw")
                    values[":pw"] = run_id
                if record.get("pendingReprocessRunId") == run_id:
                    removes += list(_REPROCESS_ATTRIBUTES)
                    conditions.append("pendingReprocessRunId = :pr")
                    values[":pr"] = run_id
                if run_id in (record.get("appendPendingRunIds") or set()):
                    deletes.append("appendPendingRunIds :ap")
                    values[":ap"] = {run_id}
                    sets.append("coverageCheckDue = :t")
                    values[":t"] = True
            expression = (("SET " + ", ".join(sets) + " ") if sets else "") + "REMOVE " + ", ".join(removes)
            if deletes:
                expression += " DELETE " + ", ".join(deletes)
            try:
                self.clients.state_table.update_item(
                    Key=key, UpdateExpression=expression, ConditionExpression=" AND ".join(conditions),
                    ExpressionAttributeValues=values)
                if sets:
                    self.flag_set_by_this_sweep = True
                return True
            except ClientError as error:
                if _code(error) != "ConditionalCheckFailedException":
                    raise
                record = dataCatalogState.get_asset_record(self.clients.state_table, database_id, asset_id) or {}
        logger.error(f"Removing an open run entry did not settle in {OPEN_RUN_REMOVE_ATTEMPTS} attempts "
                     f"(database {database_id}, asset {asset_id})")
        return False

    def clear_append_pending(self, record: Optional[dict], database_id: str, asset_id: str) -> Optional[dict]:
        """Run ids in ``appendPendingRunIds`` that no ``openRuns`` entry holds, while no commit holds the lease,
        are removed and ``coverageCheckDue`` is set."""
        if record is None:
            return record
        pending = record.get("appendPendingRunIds")
        if not pending:
            return record
        lease_expires = _number(record.get("commitLeaseExpiresAt"))
        if record.get("commitLeaseOwner") and lease_expires is not None and lease_expires >= self.now:
            return record
        stale = {run_id for run_id in pending if run_id not in self.open_run_ids(record)}
        if not stale:
            return record
        for run_id in sorted(stale):
            self.record("clearAppendPending", database_id, asset_id, runId=run_id)
        if self.dry_run:
            return record
        try:
            self.clients.state_table.update_item(
                Key=dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY),
                UpdateExpression="SET coverageCheckDue = :t DELETE appendPendingRunIds :ap",
                ConditionExpression="attribute_exists(recordKey)",
                ExpressionAttributeValues={":t": True, ":ap": set(stale)})
            self.flag_set_by_this_sweep = True
            for _run_id in stale:
                self.audit("clearAppendPending", database_id, asset_id)
        except ClientError as error:
            if _code(error) != "ConditionalCheckFailedException":
                raise
        return dataCatalogState.get_asset_record(self.clients.state_table, database_id, asset_id) or record


# --------------------------------------------------------------------------------------------------------------
# Handler
# --------------------------------------------------------------------------------------------------------------

def _phases_for(operation: str) -> List[str]:
    if operation == "purgeOrphans":
        return ["orphans"]
    if operation == "enqueue":
        return [phase for phase in SWEEP_PHASES if phase != "orphans"]
    return list(SWEEP_PHASES)


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Dict[str, Any]:
    logger.info(f"Asset data catalog reconcile sweep: {event_log_summary(event)}")
    request = ReconcileSweepRequestModel(**(event if isinstance(event, dict) else {}))
    phases = _phases_for(request.operation)
    start_phase, last_key = decode_start_after(request.startAfter) if request.startAfter else (phases[0], None)
    sweep = _Sweep(request, context, event)
    position = sweep.run(phases, start_phase, last_key) if start_phase in phases else None
    continued = False
    if position is not None:
        token = encode_start_after(position.phase, position.last_key)
        if request.invocation >= MAX_SWEEP_INVOCATIONS:
            logger.error(f"The sweep stopped at its cap of {MAX_SWEEP_INVOCATIONS} invocations; resume it with "
                         f"startAfter {token}")
        else:
            body = request.dict(exclude_none=True)
            body.update({"startAfter": token, "invocation": request.invocation + 1})
            sweep.clients.lambda_client.invoke(FunctionName=context.function_name, InvocationType="Event",
                                               Payload=json.dumps(body).encode("utf-8"))
            continued = True
    logger.info(json.dumps({"dataCatalogSweep": sweep.counts, "continued": continued}, sort_keys=True))
    return {"operation": request.operation, "dryRun": request.dryRun, "actions": sweep.actions,
            "continued": continued}
