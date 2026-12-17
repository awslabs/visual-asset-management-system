# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog-state records of the Asset Data Catalog (spec 4.2, 6.5): the table keys, the commit lease and the
pending whole-asset run.

The table is ``AssetDataCatalogStateStorageTable``: partition ``databaseId:assetId``, sort key ``recordKey``,
two sparse GSIs and a TTL on ``expiresAt``. Every helper takes the table (a boto3 ``Table``) from its caller,
so a handler resolves the name once, through ``catalog_state_table_name`` (the resource-name lookup, never a
literal), and tests pass a moto table. Every write that races another writer is a conditional write; a failed
condition is an answer, never an error.
"""

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from boto3.dynamodb.conditions import Key

from common import assetLocations
from common.bucketRegistrations import bucket_status, require_connected
from common.indexing.envelopeWalker import RECONCILE_EVENT_SOURCE
from common.addonResourceNames import AddonResourceKeys
from common.resourceNames import get_table_name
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
# The sparse ``DeregisteredAssetsGSI`` (spec 6.9): an ``ASSET`` record carries ``deregisteredListPartition`` only while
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
    return get_table_name(AddonResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE)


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


def query_table_records(table: Any, database_id: str, asset_id: str) -> List[dict]:
    """The ``TABLE#`` records of the asset's partition, all pages (the ``FILE#`` and ``CLAIM#`` rows of a large
    asset are never read)."""
    items: List[dict] = []
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": "#p = :p AND begins_with(recordKey, :t)",
        "ExpressionAttributeNames": {"#p": "databaseId:assetId"},
        "ExpressionAttributeValues": {":p": partition_key(database_id, asset_id), ":t": "TABLE#"},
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
    """Set the three pending attributes on the ``ASSET`` record when none is pending. True when this call
    recorded the run; False when a run is already pending or the record does not exist. ``now_iso`` is UTC
    ISO 8601 with a ``Z`` suffix."""
    _require_pending_reason(reason)
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression=("SET pendingWholeAssetRunId = :run, pendingWholeAssetReason = :reason, "
                              "pendingSince = :since"),
            ConditionExpression="attribute_exists(recordKey) AND attribute_not_exists(pendingWholeAssetRunId)",
            ExpressionAttributeValues={":run": run_id, ":reason": reason, ":since": now_iso},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def _send_launch(sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str, run_id: str,
                 reason: str) -> None:
    message = CatalogLaunchMessageModel(
        schemaVersion=SYSTEM_LAUNCH_SCHEMA_VERSION, databaseId=database_id, assetId=asset_id,
        relativeFileKey="/", versionId="", runId=run_id, chunk=0, deferCount=0, slotWaits=0, reason=reason)
    sqs_client.send_message(QueueUrl=launcher_queue_url, MessageBody=json.dumps(message.dict()))


def resend_pending_whole_asset_run(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str,
                                   asset_id: str, min_age_seconds: int = 0, now_epoch: Optional[float] = None) -> bool:
    """Send the launch of the whole-asset run the ``ASSET`` record holds as pending and that the launcher has not
    planned yet (no ``plannedAt``), under the run id and reason it was recorded with. A run another function
    recorded (the prune function records one when it has no version of the ``file_index`` part to restore), or one
    whose message was lost after the marker was written, has no message until this call or the reconcile sweep sends
    it. With ``min_age_seconds`` the marker must have been recorded (``pendingSince``) at least that long ago, so a
    run whose message is still on its way is not sent twice. Returns ``True`` when a launch was sent."""
    record = get_asset_record(table, database_id, asset_id)
    run_id = (record or {}).get("pendingWholeAssetRunId")
    reason = (record or {}).get("pendingWholeAssetReason")
    if not run_id or record.get("plannedAt") or reason not in WHOLE_ASSET_PENDING_REASONS:
        return False
    if min_age_seconds:
        since = record.get("pendingSince")
        now = datetime.now(timezone.utc).timestamp() if now_epoch is None else now_epoch
        if not isinstance(since, str) or since > iso_at(now - min_age_seconds):
            return False
    _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
    return True


def send_whole_asset_run(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str,
                         reason: str, now_iso: str) -> str:
    """Request a whole-asset run (spec 6.5): record it as pending, then send the launch.

    Returns ``"sent"`` (recorded, then sent), ``"sentUnrecorded"`` (a ``schemaChange`` sent without being
    recorded, because the pending run has already listed the asset and the launcher defers this one behind it)
    or ``"absorbed"`` (a pending run that has not listed the asset yet will see the change; nothing is sent).
    When the pending state changes on each of ``_RECORD_ATTEMPTS`` (3) attempts, the call falls back to an
    unrecorded send of the requested reason (whatever it is, not only ``schemaChange``) and returns
    ``"sentUnrecorded"``, after logging a warning: a spare launch is cheaper than a lost change, and the launcher
    sees a run id that was never recorded and must treat it as an ordinary run.
    Raises ``CatalogRecordMissingError`` when the asset has no ``ASSET`` record. A message that cannot be sent
    leaves the pending record in place, and the reconcile sweep re-sends a pending run that never appears in
    ``openRuns``."""
    _require_pending_reason(reason)
    run_id = uuid.uuid4().hex
    for _attempt in range(_RECORD_ATTEMPTS):
        if record_pending_whole_asset_run(table, database_id, asset_id, run_id, reason, now_iso):
            _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
            return SENT
        record = get_asset_record(table, database_id, asset_id)
        if record is None:
            raise CatalogRecordMissingError(partition_key(database_id, asset_id))
        if not record.get("pendingWholeAssetRunId"):
            continue  # the pending run committed between the two reads; record this one
        if not record.get("plannedAt"):
            return ABSORBED
        if reason == "schemaChange":
            _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
            return SENT_UNRECORDED
        return ABSORBED
    # The pending state changed on every attempt. A launch that is not needed is cheaper than a lost change.
    logger.warning(f"Whole-asset run sent unrecorded after {_RECORD_ATTEMPTS} attempts "
                   f"(database {database_id}, asset {asset_id}, reason {reason})")
    _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
    return SENT_UNRECORDED


# --------------------------------------------------------------------------------------------------------------
# What the API routes read: the A1 status and an asset's bucket registration (spec 9.1)
# --------------------------------------------------------------------------------------------------------------

STATUS_NOT_ENABLED = "notEnabled"
STATUS_BUILDING = "building"
STATUS_READY = "ready"
STATUS_DEREGISTERED = "deregistered"
STATUS_FAILED = "failed"


# A reprocess marker (`pendingReprocessRunId` with `pendingReprocessSince`, or a per-file `REPROCESS#` record) is
# live for the longest time the launcher can still be working on its message: the queue's visibility timeout
# (960 s) times its receive count (3) plus 900 s for a conflict defer or a slot wait, which send the message
# again. `infra/.../catalogLauncherConstruct.ts` holds the two queue numbers and a test pins them here. After that
# the launch has finished or been dead-lettered, and the marker is stale: A1 ignores it, and A3 replaces it. The
# commit and the reconcile sweep also clear a marker (spec 6.5); this bound keeps a dead-lettered launch from
# blocking reprocess until the next sweep.
LAUNCHER_VISIBILITY_TIMEOUT_SECONDS = 960
LAUNCHER_MAX_RECEIVE_COUNT = 3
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
    readable time is stale (it was not written by A3, which sets both together)."""
    if not run_id or not isinstance(since, str):
        return False
    return since >= stale_marker_cutoff(now_epoch)


def open_run_is_active(entry: object, now_epoch: float) -> bool:
    """An ``openRuns`` entry is a run still working when it has no ``endedAt`` and started less than
    ``CLAIM_TTL_SECONDS`` ago (the pipeline's ``catalogState.open_run_is_active``; spec 6.9 as amended 2026-12-14:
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
    ended without committing (an error exit) is over, and its marker must not hold the asset at ``building`` (D22).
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
    the run a restored file starts; A1 then lists no table and a query naming one answers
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
    """The A1 ``catalogStatus`` from the ``ASSET`` record, first matching row wins (spec 9.1, 7.6): no record is
    ``notEnabled`` whether or not the capability is present (the record is written by asset sync, so an asset that
    just gained the capability has none yet); ``deregistering`` or ``deregistered`` is ``deregistered``; a
    ``failureReason`` is ``failed``; ``enabling``, or ``enabled`` with a run still working (``open_run_is_active``), a pending whole-asset run that has not ended
    (``pending_run_is_live``) or a live reprocess marker, is ``building``; any other record is ``ready``. A stale reprocess marker is ignored
    (see ``REPROCESS_MARKER_TTL_SECONDS``). ``capability_present`` does not change the answer: a record that
    outlives a removed capability is reported as the record says, and asset sync deregisters it.

    ``database_created_at`` is the Glue database's creation time (``catalog_instance_id`` form), when the caller could
    read it, and ``database_unreadable`` says it tried and could not. An ``enabled`` record whose last commit
    (``lastCatalogCompletedAt``) is older than the database was committed into a database that no longer exists (the
    add-on was switched off and on, smoke F14): its tables are gone, so the answer is ``building`` until a run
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
