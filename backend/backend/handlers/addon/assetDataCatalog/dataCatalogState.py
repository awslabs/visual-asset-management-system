# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog-state records of the Asset Data Catalog: the table keys, the commit lease and the
pending whole-asset run.

The table is ``AssetDataCatalogStateStorageTable``: partition ``databaseId:assetId``, sort key ``recordKey``,
two sparse GSIs and a TTL on ``expiresAt``. Every helper takes the table (a boto3 ``Table``) from its caller,
so a handler resolves the name once, through ``catalog_state_table_name`` (the resource-name lookup, never a
literal), and tests pass a moto table. Every write that races another writer is a conditional write; a failed
condition is an answer, never an error.
"""

import json
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from boto3.dynamodb.conditions import Key

from common import assetLocations
from common.bucketRegistrations import bucket_status, require_connected
from common.indexing.envelopeWalker import RECONCILE_EVENT_SOURCE
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import bucket_region_fields
from models.common import VAMSGeneralErrorResponse
from customLogging.logger import safeLogger

from .catalogLaunch import SYSTEM_LAUNCH_SCHEMA_VERSION, CatalogLaunchMessageModel

logger = safeLogger(service_name="AssetDataCatalogState")

ASSET_RECORD_KEY = "ASSET"
RECONCILE_TYPE_ASSET = "asset"
STATE_ENABLING = "enabling"
STATE_ENABLED = "enabled"
STATE_DEREGISTERING = "deregistering"
STATE_DEREGISTERED = "deregistered"
CATALOG_LIST_PARTITION = "assetCatalog"
# The sparse ``DeregisteredAssetsGSI``: an ``ASSET`` record carries ``deregisteredListPartition`` only while
# it is ``deregistering`` or ``deregistered``, so the sweep queries those records instead of scanning every row.
DEREGISTERED_INDEX = "DeregisteredAssetsGSI"
DEREGISTERED_LIST_PARTITION = "assetDeregistered"
DEREGISTERED_LIST_ATTRIBUTE = "deregisteredListPartition"

# The commit lease outlives the longest commit step (the commit Lambda's 900 s timeout) plus a margin.
COMMIT_LEASE_SECONDS = 960
# The catalog state machine's 20,700 s timeout plus 900 s (the bundle's task timeout): a claim outlives every run that can
# hold it, and a run that ends TIMED_OUT (which skips its Catch) blocks a retry for at most that long. Inside the
# reconciler's 43,200 s abort lookback.
CLAIM_TTL_SECONDS = 21600
OPEN_RUNS_MAX = 20
# A reprocess is deduplicated by its own attribute (``pendingReprocessRunId``), never by this one.
WHOLE_ASSET_PENDING_REASONS = ("schemaChange", "capabilityEnabled", "reconcile", "coalesced")

SENT = "sent"
SENT_UNRECORDED = "sentUnrecorded"
ABSORBED = "absorbed"
# A run requested while the pending run is in flight (it has listed the asset): recorded as the asset's one next run.
QUEUED_NEXT = "queuedNext"
# Every answer that put a launch on the queue.
SENT_OUTCOMES = (SENT, SENT_UNRECORDED, QUEUED_NEXT)

# Per-asset micro-batching: at most one whole-asset run in flight (the pending run once it has
# ``plannedAt``) and one waiting per asset. The waiting one is the pending run before it lists the asset, or, while
# the pending run is in flight, the ``next`` run below. Every change that arrives in the meantime joins it.
NEXT_WHOLE_ASSET_ATTRIBUTES = ("nextWholeAssetRunId", "nextWholeAssetReason", "nextSince", "nextLaunchSentAt")
PENDING_LAUNCH_SENT_AT = "pendingLaunchSentAt"
NEXT_LAUNCH_SENT_AT = "nextLaunchSentAt"
# A marker whose launch was never stamped as sent is older than this: its sender stopped between the marker write and
# the send (a crash, a timeout), so the next caller that sees it sends the launch. Long enough that a sender still on
# its way between the two calls is not doubled.
LOST_LAUNCH_AFTER_SECONDS = 30
# A launch stamped as sent that never started a run after this long was lost after the send (the launcher dead-letters
# a launch it gives up on and clears its marker, so this is a backstop): the launcher's bounded wait (catalogLaunch
# MAX_SLOT_WAITS at the 120 s cap) plus the queue's visibility timeout (960 s) times its receive count (5); a test pins
# these two numbers to LAUNCHER_VISIBILITY_TIMEOUT_SECONDS and LAUNCHER_MAX_RECEIVE_COUNT below.
LAUNCH_MAX_LIFETIME_SECONDS = 180 * 120 + 960 * 5

# Attempts to record a pending run when the one that blocked it is cleared between the two reads.
_RECORD_ATTEMPTS = 3
_BATCH_WRITE_SIZE = 25


class CatalogRecordMissingError(LookupError):
    """The asset has no ``ASSET`` record, so no pending run can be recorded on it."""


def asset_reconcile_body(database_id: str, asset_id: str, deregister_pass: Optional[int] = None,
                         lease_waits: int = 0) -> Dict[str, Any]:
    """The ``vams:reconcile`` body that asks asset sync to reconcile one asset (``asset`` type, no pass, so it
    reaches an asset whose row is gone). ``deregisterPass`` marks the second pass of a deregistration and
    ``leaseWaits`` counts the times a body waited for a commit's lease."""
    body: Dict[str, Any] = {"eventSource": RECONCILE_EVENT_SOURCE, "reconcileType": RECONCILE_TYPE_ASSET,
                            "databaseId": database_id, "assetId": asset_id}
    if deregister_pass is not None:
        body["deregisterPass"] = deregister_pass
    if lease_waits:
        body["leaseWaits"] = lease_waits
    return body


def catalog_state_table_name() -> str:
    """The state table's name from the resource-name lookup (the environment override, else SSM)."""
    return get_table_name(ResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE)


def partition_key(database_id: str, asset_id: str) -> str:
    return f"{database_id}:{asset_id}"


def table_record_key(table_name: str) -> str:
    return f"TABLE#{table_name}"


def catalog_state_key(database_id: str, asset_id: str, record_key: str) -> Dict[str, str]:
    """The table key of one record of an asset's partition."""
    return {"databaseId:assetId": partition_key(database_id, asset_id), "recordKey": record_key}


def catalog_instance_id(create_time: datetime) -> str:
    """The Glue database ``CreateTime`` as UTC ``%Y-%m-%dT%H:%M:%SZ``."""
    if create_time.tzinfo is None:
        create_time = create_time.replace(tzinfo=timezone.utc)
    return create_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def current_catalog_instance_id(glue_client: Any, database_name: str) -> str:
    response = glue_client.get_database(Name=database_name)
    return catalog_instance_id(response["Database"]["CreateTime"])


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def get_asset_record(table: Any, database_id: str, asset_id: str) -> Optional[dict]:
    """The ``ASSET`` record, read strongly consistent, or None."""
    response = table.get_item(Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY), ConsistentRead=True)
    return response.get("Item")


def query_partition_items(table: Any, database_id: str, asset_id: str) -> List[dict]:
    """Every record of the asset's partition, all pages."""
    items: List[dict] = []
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": "#p = :p",
        "ExpressionAttributeNames": {"#p": "databaseId:assetId"},
        "ExpressionAttributeValues": {":p": partition_key(database_id, asset_id)},
        "ConsistentRead": True,
    }
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


DROPPED_RECORD_PREFIX = "DROPPED#"


def query_table_records(table: Any, database_id: str, asset_id: str, prefix: str = "TABLE#") -> List[dict]:
    """The ``TABLE#`` records of the asset's partition, all pages (the ``FILE#`` and ``CLAIM#`` rows of a large
    asset are never read). ``prefix`` ``DROPPED#`` reads the records of the run folders of dropped tables instead."""
    items: List[dict] = []
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": "#p = :p AND begins_with(recordKey, :t)",
        "ExpressionAttributeNames": {"#p": "databaseId:assetId"},
        "ExpressionAttributeValues": {":p": partition_key(database_id, asset_id), ":t": prefix},
        "ConsistentRead": True,
    }
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def delete_partition(table: Any, database_id: str, asset_id: str) -> int:
    """Delete every record of the asset's partition, 25 per ``BatchWriteItem`` call, retrying the unprocessed
    ones. Returns the number of records deleted."""
    keys = [{"databaseId:assetId": item["databaseId:assetId"], "recordKey": item["recordKey"]}
            for item in query_partition_items(table, database_id, asset_id)]
    client = table.meta.client
    for start in range(0, len(keys), _BATCH_WRITE_SIZE):
        pending = {table.name: [{"DeleteRequest": {"Key": key}} for key in keys[start:start + _BATCH_WRITE_SIZE]]}
        while pending:
            response = client.batch_write_item(RequestItems=pending)
            pending = response.get("UnprocessedItems") or {}
    return len(keys)


def acquire_commit_lease(table: Any, database_id: str, asset_id: str, owner: str, now_epoch: int) -> bool:
    """True when ``owner`` now holds the lease; False when another owner holds an unexpired one. It never
    raises for a held lease. The ``ASSET`` record must exist."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression="SET commitLeaseOwner = :me, commitLeaseExpiresAt = :exp",
            ConditionExpression=("attribute_exists(recordKey) AND (attribute_not_exists(commitLeaseOwner) "
                                 "OR commitLeaseExpiresAt < :now OR commitLeaseOwner = :me)"),
            ExpressionAttributeValues={":me": owner, ":exp": now_epoch + COMMIT_LEASE_SECONDS, ":now": now_epoch},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def release_commit_lease(table: Any, database_id: str, asset_id: str, owner: str) -> None:
    """Remove the lease when ``owner`` holds it; any other state is left as it is."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression="REMOVE commitLeaseOwner, commitLeaseExpiresAt",
            ConditionExpression="commitLeaseOwner = :me",
            ExpressionAttributeValues={":me": owner},
        )
    except ClientError as error:
        if not _condition_failed(error):
            raise


def _require_pending_reason(reason: str) -> None:
    if reason not in WHOLE_ASSET_PENDING_REASONS:
        raise ValueError(f"{reason!r} is not a pending whole-asset reason")


def record_pending_whole_asset_run(table: Any, database_id: str, asset_id: str, run_id: str, reason: str,
                                   now_iso: str) -> bool:
    """Set the pending attributes on the ``ASSET`` record when no run is pending and none is next. True when this
    call recorded the run; False when a run is already pending or next, or the record does not exist. ``now_iso`` is
    UTC ISO 8601 with a ``Z`` suffix. A send stamp an earlier run left behind is removed, so the new marker reads as
    not yet sent until its own send is stamped."""
    _require_pending_reason(reason)
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression=("SET pendingWholeAssetRunId = :run, pendingWholeAssetReason = :reason, "
                              "pendingSince = :since REMOVE pendingLaunchSentAt"),
            ConditionExpression=("attribute_exists(recordKey) AND attribute_not_exists(pendingWholeAssetRunId) "
                                 "AND attribute_not_exists(nextWholeAssetRunId)"),
            ExpressionAttributeValues={":run": run_id, ":reason": reason, ":since": now_iso},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def _record_next_whole_asset_run(table: Any, database_id: str, asset_id: str, pending_run_id: str, run_id: str,
                                 reason: str, now_iso: str) -> bool:
    """Record ``run_id`` as the asset's next run while ``pending_run_id`` is in flight. True when recorded; False when
    another next run is recorded already or the pending run changed (it committed or ended)."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression=("SET nextWholeAssetRunId = :run, nextWholeAssetReason = :reason, nextSince = :since "
                              "REMOVE nextLaunchSentAt"),
            ConditionExpression=("attribute_exists(recordKey) AND pendingWholeAssetRunId = :pending "
                                 "AND attribute_not_exists(nextWholeAssetRunId)"),
            ExpressionAttributeValues={":run": run_id, ":reason": reason, ":since": now_iso,
                                       ":pending": pending_run_id},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def _upgrade_next_reason(table: Any, database_id: str, asset_id: str, run_id: str, reason: str) -> None:
    """A ``schemaChange`` that joins a next run recorded for another reason makes that run a ``schemaChange`` run, so
    the change is not planned as an ordinary one. Best effort under a condition on the run id."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression="SET nextWholeAssetReason = :reason",
            ConditionExpression="nextWholeAssetRunId = :run",
            ExpressionAttributeValues={":run": run_id, ":reason": reason})
    except ClientError as error:
        if not _condition_failed(error):
            raise


def _stamp_sent(table: Any, database_id: str, asset_id: str, run_attribute: str, run_id: str, stamp_attribute: str,
                now_iso: str) -> None:
    """Record that the launch of ``run_id`` was sent. Best effort: a missing stamp only lets a later caller send the
    launch again, which the launcher drops as a duplicate once the run has started."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression=f"SET {stamp_attribute} = :at",
            ConditionExpression=f"{run_attribute} = :run",
            ExpressionAttributeValues={":at": now_iso, ":run": run_id})
    except ClientError as error:
        if not _condition_failed(error):
            logger.warning(f"Stamping a sent launch failed: {type(error).__name__}")


def _send_launch(sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str, run_id: str,
                 reason: str, delay_seconds: int = 0) -> None:
    message = CatalogLaunchMessageModel(
        schemaVersion=SYSTEM_LAUNCH_SCHEMA_VERSION, databaseId=database_id, assetId=asset_id,
        relativeFileKey="/", versionId="", runId=run_id, chunk=0, deferCount=0, slotWaits=0, reason=reason)
    arguments: Dict[str, Any] = {"QueueUrl": launcher_queue_url, "MessageBody": json.dumps(message.dict())}
    if delay_seconds:
        arguments["DelaySeconds"] = max(0, min(900, int(delay_seconds)))
    sqs_client.send_message(**arguments)


def _epoch_of_iso(value: Any) -> Optional[float]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value, ISO_FORMAT).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _now_epoch(now_epoch: Optional[float]) -> float:
    return datetime.now(timezone.utc).timestamp() if now_epoch is None else now_epoch


def launch_presumed_lost(since: Any, sent_at: Any, run_started: bool, now_epoch: float,
                         min_age_seconds: int = LOST_LAUNCH_AFTER_SECONDS) -> bool:
    """Whether the launch of a recorded run must be sent (again): the run has not started, and either its send was
    never stamped and the marker is older than ``min_age_seconds``, or it was stamped longer ago than a launch can
    live. A stamp older than the marker was left by an earlier run (a writer that does not remove it) and does not
    count. A marker with no readable time is sent only when ``min_age_seconds`` is 0."""
    if run_started:
        return False
    sent, recorded = _epoch_of_iso(sent_at), _epoch_of_iso(since)
    if sent is not None and (recorded is None or sent >= recorded):
        return sent <= now_epoch - LAUNCH_MAX_LIFETIME_SECONDS
    # No stamp, or one an earlier marker left (older than this marker): this marker's launch was never stamped. A
    # marker with no readable time is sent only when no age is asked for (its age cannot be told).
    if recorded is None:
        return min_age_seconds <= 0
    return recorded <= now_epoch - min_age_seconds


def _run_started(record: dict, run_id: Optional[str]) -> bool:
    return bool(run_id) and any(isinstance(entry, dict) and entry.get("runId") == run_id
                                for entry in record.get("openRuns") or [])


def resend_lost_launches(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str,
                         record: Optional[dict], now_epoch: Optional[float] = None,
                         min_age_seconds: int = LOST_LAUNCH_AFTER_SECONDS, delay_seconds: int = 0) -> int:
    """Send the launch of the pending run (before it has listed the asset) and of the next run when it is presumed
    lost (``launch_presumed_lost``), under the run id and reason they were recorded with, and stamp the send. Returns
    the number of launches sent."""
    if not record:
        return 0
    now = _now_epoch(now_epoch)
    now_iso = iso_at(now)
    sent = 0
    run_id, reason = record.get("pendingWholeAssetRunId"), record.get("pendingWholeAssetReason")
    if (run_id and not record.get("plannedAt") and reason in WHOLE_ASSET_PENDING_REASONS
            and launch_presumed_lost(record.get("pendingSince"), record.get(PENDING_LAUNCH_SENT_AT),
                                     _run_started(record, run_id), now, min_age_seconds)):
        _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason, delay_seconds)
        _stamp_sent(table, database_id, asset_id, "pendingWholeAssetRunId", run_id, PENDING_LAUNCH_SENT_AT, now_iso)
        sent += 1
    run_id, reason = record.get("nextWholeAssetRunId"), record.get("nextWholeAssetReason")
    if (run_id and reason in WHOLE_ASSET_PENDING_REASONS
            and launch_presumed_lost(record.get("nextSince"), record.get(NEXT_LAUNCH_SENT_AT),
                                     _run_started(record, run_id), now, min_age_seconds)):
        _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason, delay_seconds)
        _stamp_sent(table, database_id, asset_id, "nextWholeAssetRunId", run_id, NEXT_LAUNCH_SENT_AT, now_iso)
        sent += 1
    return sent


def resend_pending_whole_asset_run(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str,
                                   asset_id: str, min_age_seconds: int = 0, now_epoch: Optional[float] = None) -> bool:
    """Send the launch of the whole-asset run the ``ASSET`` record holds as pending and that the launcher has not
    planned yet (no ``plannedAt``), under the run id and reason it was recorded with, and of the next run, when that
    launch is presumed lost (``launch_presumed_lost``: never stamped as sent and the marker older than
    ``min_age_seconds``, or stamped longer ago than a launch can live). A run another function recorded (the prune
    function records one when it has no version of the ``file_index`` part to restore) has no stamp, so with no
    ``min_age_seconds`` it is sent at once. A launch already stamped as sent is not sent again: before this rule
    every asset-table write re-sent a pending run, and each copy waited for a slot (a load test showed it). Returns ``True``
    when a launch was sent."""
    record = get_asset_record(table, database_id, asset_id)
    return resend_lost_launches(table, sqs_client, launcher_queue_url, database_id, asset_id, record, now_epoch,
                                min_age_seconds) > 0


def _occurred_before(event_time: Optional[str], planned_at: Optional[str]) -> bool:
    """Whether a change at ``event_time`` is seen by a listing that started at ``planned_at``."""
    if not planned_at:
        return True
    if not event_time:
        return False
    planned, occurred = _epoch_of_iso_any(planned_at), _epoch_of_iso_any(event_time)
    return planned is not None and occurred is not None and occurred <= planned


def _epoch_of_iso_any(value: Any) -> Optional[float]:
    """Epoch seconds of an ISO 8601 time with ``Z`` or an offset, with or without fractions."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


def request_whole_asset_run(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str,
                            reason: str, now_iso: str, event_time: Optional[str] = None,
                            delay_seconds: int = 0) -> str:
    """Request a whole-asset run for a change of the asset (per-asset micro-batching).

    At most one run is in flight per asset (the pending run once it has ``plannedAt``) and one waits (the pending run
    before it lists the asset, or the ``next`` run while the pending one is in flight); every change that arrives
    meanwhile joins the waiting run. ``delay_seconds`` (the batching window) delays the launch of a new waiting run,
    so a stream of changes groups into it. Returns:

    * ``"sent"``: recorded as the pending run, then sent.
    * ``"queuedNext"``: the pending run has listed the asset (or listed it before ``event_time``), so this was
      recorded as the next run and sent; the launcher starts it once the pending run has ended.
    * ``"absorbed"``: a waiting run (the pending one before ``plannedAt``, or the next one) will see the change.
      A waiting run whose launch is presumed lost is sent again here, so a sender that stopped between the marker
      write and the send loses no change.
    * ``"sentUnrecorded"``: the state changed on each of ``_RECORD_ATTEMPTS`` attempts; the run is sent unrecorded
      (a spare run is cheaper than a lost change).

    A ``schemaChange`` that joins a next run recorded for another reason makes it a ``schemaChange`` run. Raises
    ``CatalogRecordMissingError`` when the asset has no ``ASSET`` record."""
    _require_pending_reason(reason)
    now = _epoch_of_iso(now_iso)
    for _attempt in range(_RECORD_ATTEMPTS):
        run_id = uuid.uuid4().hex
        if record_pending_whole_asset_run(table, database_id, asset_id, run_id, reason, now_iso):
            _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason, delay_seconds)
            _stamp_sent(table, database_id, asset_id, "pendingWholeAssetRunId", run_id, PENDING_LAUNCH_SENT_AT,
                        now_iso)
            return SENT
        record = get_asset_record(table, database_id, asset_id)
        if record is None:
            raise CatalogRecordMissingError(partition_key(database_id, asset_id))
        pending, next_run = record.get("pendingWholeAssetRunId"), record.get("nextWholeAssetRunId")
        if not pending and not next_run:
            continue  # the pending run committed between the two reads; record this one
        if next_run:
            # A next run waits, and has not listed the asset: it only becomes the pending run at its launch.
            if reason == "schemaChange" and record.get("nextWholeAssetReason") != "schemaChange":
                _upgrade_next_reason(table, database_id, asset_id, next_run, reason)
            resend_lost_launches(table, sqs_client, launcher_queue_url, database_id, asset_id, record, now)
            return ABSORBED
        if _occurred_before(event_time, record.get("plannedAt")):
            resend_lost_launches(table, sqs_client, launcher_queue_url, database_id, asset_id, record, now)
            return ABSORBED
        # The pending run is in flight and will not see this change: record it as the next run.
        if _record_next_whole_asset_run(table, database_id, asset_id, pending, run_id, reason, now_iso):
            _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason, delay_seconds)
            _stamp_sent(table, database_id, asset_id, "nextWholeAssetRunId", run_id, NEXT_LAUNCH_SENT_AT, now_iso)
            return QUEUED_NEXT
    # The pending state changed on every attempt. A launch that is not needed is cheaper than a lost change.
    logger.warning(f"Whole-asset run sent unrecorded after {_RECORD_ATTEMPTS} attempts "
                   f"(database {database_id}, asset {asset_id}, reason {reason})")
    _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, uuid.uuid4().hex, reason, delay_seconds)
    return SENT_UNRECORDED


# What the launcher decides from the ASSET record before it calls executeWorkflow.
GATE_LAUNCH = "launch"
GATE_DUPLICATE = "duplicate"
GATE_ASSET_BUSY = "assetBusy"
GATE_PROMOTE = "promote"


def _ended_entry(record: dict, run_id: Optional[str]) -> bool:
    return bool(run_id) and any(isinstance(entry, dict) and entry.get("runId") == run_id
                                and entry.get("endedAt") is not None for entry in record.get("openRuns") or [])


def pending_run_in_flight(record: dict, now_epoch: float) -> bool:
    """The pending whole-asset run still stands between the next run and its start: it has not ended (no ``openRuns``
    entry with ``endedAt``), and it has not listed the asset or listed it less than ``CLAIM_TTL_SECONDS`` ago (a run
    cannot last longer, so an older one is stale)."""
    pending = record.get("pendingWholeAssetRunId")
    if not pending or _ended_entry(record, pending):
        return False
    planned = _epoch_of_iso(record.get("plannedAt"))
    return planned is None or planned > now_epoch - CLAIM_TTL_SECONDS


def launch_gate(record: Optional[dict], run_id: str, whole_asset: bool, now_epoch: float) -> str:
    """What the launcher does with a launch before any slot or executeWorkflow call:

    * ``duplicate``: a whole-asset launch whose run id already has an ``openRuns`` entry (the run started; a copy of
      its message is dropped). Single-file run ids come from the path and version, so a later repair of the same
      version is never taken for a copy.
    * ``assetBusy``: another run of the asset is active (``open_run_is_active``), or this is the asset's next run and
      the pending run is still in flight. At most one catalog run per asset holds a launch slot, so one busy asset
      cannot take the slots while other assets wait (fair launch scheduling, item 3).
    * ``promote``: this is the asset's next run and the pending run is over; it becomes the pending run, then launches.
    * ``launch``: anything else."""
    record = record or {}
    runs = [entry for entry in record.get("openRuns") or [] if isinstance(entry, dict)]
    if whole_asset and any(entry.get("runId") == run_id for entry in runs):
        return GATE_DUPLICATE
    if any(entry.get("runId") != run_id and open_run_is_active(entry, now_epoch) for entry in runs):
        return GATE_ASSET_BUSY
    if whole_asset and run_id == record.get("nextWholeAssetRunId"):
        if record.get("pendingWholeAssetRunId") != run_id and pending_run_in_flight(record, now_epoch):
            return GATE_ASSET_BUSY
        return GATE_PROMOTE
    return GATE_LAUNCH


def promote_next_whole_asset_run(table: Any, record: dict, database_id: str, asset_id: str, run_id: str,
                                 now_iso: str) -> bool:
    """Make the next run ``run_id`` the pending run, replacing a pending marker that is over (``launch_gate`` said
    ``promote``). Conditioned on the record still holding what was read, so a concurrent change makes it ``False``
    and the launcher reads again."""
    reason = record.get("nextWholeAssetReason")
    if reason not in WHOLE_ASSET_PENDING_REASONS:
        reason = "coalesced"
    since = record.get("nextSince") if isinstance(record.get("nextSince"), str) else now_iso
    stale = record.get("pendingWholeAssetRunId")
    condition = "nextWholeAssetRunId = :run AND "
    values: Dict[str, Any] = {":run": run_id, ":reason": reason, ":since": since, ":at": now_iso}
    if stale:
        condition += "pendingWholeAssetRunId = :stale"
        values[":stale"] = stale
    else:
        condition += "attribute_not_exists(pendingWholeAssetRunId)"
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression=("SET pendingWholeAssetRunId = :run, pendingWholeAssetReason = :reason, "
                              "pendingSince = :since, pendingLaunchSentAt = :at "
                              "REMOVE plannedAt, " + ", ".join(NEXT_WHOLE_ASSET_ATTRIBUTES)),
            ConditionExpression=condition, ExpressionAttributeValues=values)
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def release_launch_marker(table: Any, database_id: str, asset_id: str, run_id: str, now_iso: str,
                          mark_coverage: bool = True) -> None:
    """The launch of ``run_id`` will not start a run: the launcher gave it up (DLQ), or dropped or rejected it. Its
    waiting marker is removed (the pending marker only while the run has not listed the asset, or the next marker),
    so later changes start a new run instead of joining one that never comes. With ``mark_coverage``,
    ``coverageCheckDue`` is set with ``launchDeadLetteredAt``, so the reconcile sweep's next pass runs the coverage
    diff for the asset and launches what is missing (the diff clears both). Each write is conditional and best
    effort against a concurrent change; a missing record writes nothing."""
    key = catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY)
    attempts = [
        ("REMOVE pendingWholeAssetRunId, pendingWholeAssetReason, pendingSince, pendingLaunchSentAt",
         "pendingWholeAssetRunId = :run AND attribute_not_exists(plannedAt)", {":run": run_id}),
        ("REMOVE " + ", ".join(NEXT_WHOLE_ASSET_ATTRIBUTES), "nextWholeAssetRunId = :run", {":run": run_id}),
    ]
    if mark_coverage:
        attempts.append(("SET coverageCheckDue = :t, launchDeadLetteredAt = :at", "attribute_exists(recordKey)",
                         {":t": True, ":at": now_iso}))
    for update, condition, values in attempts:
        try:
            table.update_item(Key=key, UpdateExpression=update, ConditionExpression=condition,
                              ExpressionAttributeValues=values)
        except ClientError as error:
            if not _condition_failed(error):
                raise


def release_dead_lettered_launch(table: Any, database_id: str, asset_id: str, run_id: str, now_iso: str) -> None:
    """``release_launch_marker`` with the asset marked for the sweep's coverage diff."""
    release_launch_marker(table, database_id, asset_id, run_id, now_iso, mark_coverage=True)


def send_whole_asset_run(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str,
                         reason: str, now_iso: str) -> str:
    """Request a whole-asset run for a change at ``now_iso`` with no batching delay: ``request_whole_asset_run``.
    A change requested while the pending run is in flight becomes the asset's next run (``"queuedNext"``), never a
    second unrecorded launch."""
    return request_whole_asset_run(table, sqs_client, launcher_queue_url, database_id, asset_id, reason, now_iso,
                                   event_time=now_iso)


# --------------------------------------------------------------------------------------------------------------
# What the API routes read: the status of an asset and an asset's bucket registration
# --------------------------------------------------------------------------------------------------------------

STATUS_NOT_ENABLED = "notEnabled"
STATUS_BUILDING = "building"
STATUS_READY = "ready"
STATUS_DEREGISTERED = "deregistered"
STATUS_FAILED = "failed"


# A reprocess marker (`pendingReprocessRunId` with `pendingReprocessSince`, or a per-file `REPROCESS#` record) is
# live for the longest time the launcher can still be working on its message: the queue's visibility timeout
# (960 s) times its receive count (5) plus 900 s for a conflict defer or a slot wait, which send the message
# again. `infra/.../catalogLauncherConstruct.ts` holds the two queue numbers and a test pins them here. After that
# the launch has finished or been dead-lettered, and the marker is stale: the status route ignores it, and the reprocess route replaces it. The
# commit and the reconcile sweep also clear a marker; this bound keeps a dead-lettered launch from
# blocking reprocess until the next sweep.
LAUNCHER_VISIBILITY_TIMEOUT_SECONDS = 960
LAUNCHER_MAX_RECEIVE_COUNT = 5
REPROCESS_MARKER_MARGIN_SECONDS = 900
REPROCESS_MARKER_TTL_SECONDS = (LAUNCHER_VISIBILITY_TIMEOUT_SECONDS * LAUNCHER_MAX_RECEIVE_COUNT
                                + REPROCESS_MARKER_MARGIN_SECONDS)
ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
REPROCESS_FILE_RECORD_PREFIX = "REPROCESS#"


def iso_at(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(ISO_FORMAT)


def stale_marker_cutoff(now_epoch: float) -> str:
    """The ISO time before which a marker's ``pendingReprocessSince`` is stale. UTC ISO 8601 with ``Z`` compares
    as text, so a conditional write can test it."""
    return iso_at(now_epoch - REPROCESS_MARKER_TTL_SECONDS)


def marker_is_live(run_id: Optional[str], since: Optional[str], now_epoch: float) -> bool:
    """Whether a marker still stands: it names a run and its time is not older than the TTL. A marker with no
    readable time is stale (it was not written by the reprocess route, which sets both together)."""
    if not run_id or not isinstance(since, str):
        return False
    return since >= stale_marker_cutoff(now_epoch)


def open_run_is_active(entry: object, now_epoch: float) -> bool:
    """An ``openRuns`` entry is a run still working when it has no ``endedAt`` and started less than
    ``CLAIM_TTL_SECONDS`` ago (the pipeline's ``catalogState.open_run_is_active``:
    every recorded exit stamps ``endedAt`` and the entry stays for the reconcile sweep)."""
    if not isinstance(entry, dict) or entry.get("endedAt") is not None:
        return False
    started = entry.get("startedAt")
    if started is None or isinstance(started, (bool, str)):
        return False
    try:
        return int(started) > int(now_epoch) - CLAIM_TTL_SECONDS
    except (TypeError, ValueError):
        return False


def pending_run_is_live(asset_record: dict) -> bool:
    """A pending whole-asset run counts toward ``building`` unless its ``openRuns`` entry carries ``endedAt``: a run that
    ended without committing (an error exit) is over, and its marker must not hold the asset at ``building``.
    A pending run with no entry yet (queued, not started) is live."""
    pending = asset_record.get("pendingWholeAssetRunId")
    if not pending:
        return False
    return not any(isinstance(run, dict) and run.get("runId") == pending and run.get("endedAt") is not None
                   for run in asset_record.get("openRuns") or [])


def tables_are_registered(asset_record: Optional[dict]) -> bool:
    """False when the asset's stored table rows are not registered in AWS Glue: asset sync enabled the asset with no
    run because it had no live file (an unarchive without files), and neither a commit (``lastCatalogCompletedAt``) nor
    a re-registration (``tablesRegisteredAt``) has happened since (``tablesNotRegisteredAt``). The rows are kept for
    the run a restored file starts; the status route then lists no table and a query naming one answers
    ``DATA_CATALOG_TABLES_NOT_REGISTERED``."""
    if not asset_record:
        return False
    marked = asset_record.get("tablesNotRegisteredAt")
    if not isinstance(marked, str) or not marked:
        return True
    later = [value for value in (asset_record.get("lastCatalogCompletedAt"), asset_record.get("tablesRegisteredAt"))
             if isinstance(value, str) and value]
    return bool(later) and max(later) > marked


def catalog_status(asset_record: Optional[dict], capability_present: bool, now_epoch: Optional[float] = None,
                   database_created_at: Optional[str] = None, database_unreadable: bool = False) -> str:
    """The ``catalogStatus`` of the status route from the ``ASSET`` record, first matching row wins: no record is
    ``notEnabled`` whether or not the capability is present (the record is written by asset sync, so an asset that
    just gained the capability has none yet); ``deregistering`` or ``deregistered`` is ``deregistered``; a
    ``failureReason`` is ``failed``; ``enabling``, or ``enabled`` with a run still working (``open_run_is_active``), a pending whole-asset run that has not ended
    (``pending_run_is_live``) or a live reprocess marker, is ``building``; any other record is ``ready``. A stale reprocess marker is ignored
    (see ``REPROCESS_MARKER_TTL_SECONDS``). ``capability_present`` does not change the answer: a record that
    outlives a removed capability is reported as the record says, and asset sync deregisters it.

    ``database_created_at`` is the Glue database's creation time (``catalog_instance_id`` form), when the caller could
    read it, and ``database_unreadable`` says it tried and could not. An ``enabled`` record whose last commit
    (``lastCatalogCompletedAt``) is older than the database was committed into a database that no longer exists (the
    add-on was switched off and on): its tables are gone, so the answer is ``building`` until a run
    commits into the new one or asset sync registers the stored tables again (a reprocess does the same). Both put the
    tables in the current database, and each leaves its time on the record: ``lastCatalogCompletedAt`` for a commit
    and ``tablesRegisteredAt`` for a re-registration that started no run (the coverage diff found nothing to do), so
    the later of the two is compared with the database. An ``enabled`` record with
    a commit whose database could not be read is ``building`` too: ``ready`` would be a claim nobody checked. A record
    with no commit yet holds no tables and is not judged."""
    if not asset_record:
        return STATUS_NOT_ENABLED
    state = asset_record.get("state")
    if state in (STATE_DEREGISTERING, STATE_DEREGISTERED):
        return STATUS_DEREGISTERED
    if asset_record.get("failureReason"):
        return STATUS_FAILED
    if state == STATE_ENABLING:
        return STATUS_BUILDING
    completed = asset_record.get("lastCatalogCompletedAt")
    registered = asset_record.get("tablesRegisteredAt")
    if isinstance(completed, str) and completed and isinstance(registered, str) and registered > completed:
        completed = registered      # a re-registration after the commit put the tables in the current database
    if state == STATE_ENABLED and isinstance(completed, str) and completed and (
            database_unreadable or (database_created_at and completed < database_created_at)):
        return STATUS_BUILDING
    now = datetime.now(timezone.utc).timestamp() if now_epoch is None else now_epoch
    if state == STATE_ENABLED and (
            any(open_run_is_active(run, now) for run in asset_record.get("openRuns") or [])
            or pending_run_is_live(asset_record)
            or marker_is_live(asset_record.get("pendingReprocessRunId"),
                              asset_record.get("pendingReprocessSince"), now)):
        return STATUS_BUILDING
    return STATUS_READY


def derive_catalog_status(asset_record: Optional[dict], capability_present: bool,
                          now_epoch: Optional[float] = None, database_created_at: Optional[str] = None,
                          database_unreadable: bool = False) -> Tuple[str, Optional[str]]:
    """``(catalogStatus, failureReason)``. The reason is the stored pipeline code (PascalCase), never an HTTP
    ``code``."""
    return (catalog_status(asset_record, capability_present, now_epoch, database_created_at, database_unreadable),
            (asset_record or {}).get("failureReason"))


FAILURE_DETAIL_LIMIT = 1000


def catalog_failure_detail(asset_record: Optional[dict], failure_reason: Optional[str]) -> Optional[str]:
    """The stored failure text for the status route: only next to a ``failureReason``, as plain text (every control,
    format or unassigned character replaced with ``?``) and at most ``FAILURE_DETAIL_LIMIT`` characters."""
    detail = (asset_record or {}).get("failureDetail")
    if not failure_reason or not isinstance(detail, str) or not detail:
        return None
    clean = "".join(ch if ch.isprintable() and unicodedata.category(ch) not in ("Cf", "Co", "Cn", "Zl", "Zp") else "?"
                    for ch in detail)
    return clean[:FAILURE_DETAIL_LIMIT]


def asset_bucket_details(asset_row: Optional[dict], *, buckets_table: Any) -> Dict[str, Any]:
    """The asset's bucket registration, the one place the add-on's routes read it. Call it after Tier 2, never
    before. A registration that is not connected raises ``BucketNotConnectedError`` (the core 409); an asset row
    without ``bucketId``, a missing registration or one without ``bucketName`` raises
    ``VAMSGeneralErrorResponse("Error getting bucket details.")``."""
    bucket_id = (asset_row or {}).get("bucketId")
    if not bucket_id:
        raise VAMSGeneralErrorResponse("Error getting bucket details.")
    items = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id)).get("Items", [])
    row = items[0] if items else None
    if not row or not row.get("bucketName"):
        raise VAMSGeneralErrorResponse("Error getting bucket details.")
    require_connected(row)
    return {
        "bucketId": row["bucketId"],
        "bucketName": row["bucketName"],
        "baseAssetsPrefix": assetLocations.normalize_base_prefix(row.get("baseAssetsPrefix")),
        "bucketStatus": bucket_status(row),
        **assetLocations.layout_fields(row),
        **bucket_region_fields(row),
    }
