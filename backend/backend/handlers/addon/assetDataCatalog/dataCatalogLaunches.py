# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch messages of the Asset Data Catalog file subscriber (spec 6.1, 6.5).

Per-asset micro-batching (throughput item 2): an ``upload`` change no longer launches a run of its own. It requests
the asset's waiting whole-asset run (``dataCatalogState.request_whole_asset_run``, reason ``coalesced``), so an asset
has at most one run in flight and one waiting, and every upload that lands meanwhile joins the waiting run. The first
request of a waiting run is delayed by the batching window (``DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS``, from
``app.addons.useAssetDataCatalog.launcher.batchingWindowSeconds``, default 60), so a stream of uploads groups into one
run. Other single-file reasons (``catalogEdit`` repairs, which a whole-asset run would reuse instead of re-extracting)
keep the single-file launch below.

A single-file launch is one message on the launcher queue, v1 (``CatalogLaunchMessageModel``) with no trigger
type: the launcher marks every catalog run with the system trigger. Whole-asset launches go through
``dataCatalogState.send_whole_asset_run``.

Burst coalescing (spec 6.5): single-file launches of one asset are counted in a window of
``DATA_CATALOG_BURST_WINDOW_SECONDS`` on the asset's ``ASSET`` record. A record that arrives while a whole-asset
run is pending and has not listed the asset yet (``plannedAt`` absent, or the record is not newer than it) is
absorbed by that run and neither sent nor counted. The launch that would take the window past
``DATA_CATALOG_BURST_COALESCE_THRESHOLD`` is replaced by one whole-asset run (``coalesced``). A file written by
another workflow weighs as much as a whole burst, so a workflow that writes several outputs coalesces from its
second file.
"""

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from botocore.exceptions import ClientError

from . import dataCatalogKeys, dataCatalogState
from .catalogLaunch import CatalogLaunchMessageModel

SENT = "sent"
DUPLICATE = "duplicate"
ABSORBED = "absorbed"
COALESCED = "coalesced"
RECORD_MISSING = "recordMissing"

DATA_CATALOG_BURST_WINDOW_SECONDS = 60
DATA_CATALOG_BURST_COALESCE_THRESHOLD = 20
REASON_COALESCED = "coalesced"
REASON_UPLOAD = "upload"
_WORKFLOW_EXECUTION = "workflowExecution"
BATCHING_WINDOW_ENV = "DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS"
DEFAULT_BATCHING_WINDOW_SECONDS = 60


def batching_window_seconds() -> int:
    """The batching window from the function's environment, 0 to 900 seconds (SQS's delay bound); the default when
    the variable is absent or unreadable."""
    try:
        value = int(os.environ.get(BATCHING_WINDOW_ENV, DEFAULT_BATCHING_WINDOW_SECONDS))
    except (TypeError, ValueError):
        return DEFAULT_BATCHING_WINDOW_SECONDS
    return max(0, min(900, value))


def now_epoch() -> float:
    """The current time in epoch seconds. Handlers call it through the module, so tests replace it."""
    return time.time()


def utc_iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


@dataclass
class LaunchContext:
    sqs_client: Any
    queue_url: str
    state_table: Any
    now: float
    sent_run_ids: Set[str] = field(default_factory=set)
    # Identifies the queue message being handled (messageId and SentTimestamp), the same on every redelivery.
    # Empty: launches are counted every time.
    delivery_key: str = ""


def build_launch_message(database_id: str, asset_id: str, relative_file_key: str, version_id: str, run_id: str,
                         reason: str) -> Dict[str, Any]:
    return CatalogLaunchMessageModel(
        schemaVersion=1, chunk=0, deferCount=0, slotWaits=0, databaseId=database_id, assetId=asset_id,
        relativeFileKey=relative_file_key, versionId=version_id, runId=run_id, reason=reason).dict()


def send_launch_message(ctx: LaunchContext, message: Dict[str, Any]) -> None:
    ctx.sqs_client.send_message(QueueUrl=ctx.queue_url, MessageBody=json.dumps(message))


def launch_single_file(ctx: LaunchContext, database_id: str, asset_id: str, relative_file_key: str,
                       version_id: str, reason: str, event_time: str, change_source: str = "",
                       change_workflow_id: str = "") -> str:
    """Launch one file version. Returns ``absorbed`` (a pending whole-asset run will see it), ``duplicate`` (the
    same run id was already sent in this invocation), ``coalesced`` (the burst window is full, so one whole-asset
    run is requested instead) or ``sent``. The run id is derived from the path and the version, so a redelivered
    record names the same run. Absorption comes first, so an absorbed record does not count in the window.

    An ``upload`` is batched instead (per-asset micro-batching): it requests the asset's waiting whole-asset run and
    returns ``coalesced`` when that put a launch on the queue (a new waiting run) or ``absorbed`` when a waiting run
    already covers it."""
    if reason == REASON_UPLOAD:
        try:
            outcome = dataCatalogState.request_whole_asset_run(
                ctx.state_table, ctx.sqs_client, ctx.queue_url, database_id, asset_id, REASON_COALESCED,
                utc_iso(ctx.now), event_time=event_time, delay_seconds=batching_window_seconds())
        except dataCatalogState.CatalogRecordMissingError:
            # The asset's catalog record went away after routing read it (a deregistration race): nothing to
            # catalogue, and a redelivery would find the same. A recorded skip, never a failed record.
            return RECORD_MISSING
        return COALESCED if outcome in dataCatalogState.SENT_OUTCOMES else ABSORBED
    record = dataCatalogState.get_asset_record(ctx.state_table, database_id, asset_id)
    if _absorbed_by_pending_run(record, event_time):
        return ABSORBED
    run_id = dataCatalogKeys.single_file_run_id(database_id, asset_id, relative_file_key, version_id)
    if run_id in ctx.sent_run_ids:
        return DUPLICATE
    count = _count_launch(ctx, record, database_id, asset_id, run_id, burst_weight(change_source, change_workflow_id))
    if count > DATA_CATALOG_BURST_COALESCE_THRESHOLD:
        outcome = dataCatalogState.send_whole_asset_run(ctx.state_table, ctx.sqs_client, ctx.queue_url, database_id,
                                                        asset_id, REASON_COALESCED, utc_iso(ctx.now))
        if outcome in dataCatalogState.SENT_OUTCOMES:
            return COALESCED
        # The whole-asset run is already pending. It absorbs this file only while it has not listed the asset;
        # after that the file would be in no run, so it is launched on its own.
        if _absorbed_by_pending_run(dataCatalogState.get_asset_record(ctx.state_table, database_id, asset_id),
                                    event_time):
            return ABSORBED
    send_launch_message(ctx, build_launch_message(database_id, asset_id, relative_file_key, version_id, run_id,
                                                  reason))
    ctx.sent_run_ids.add(run_id)
    return SENT


def _count_launch(ctx: LaunchContext, record: Optional[dict], database_id: str, asset_id: str, run_id: str,
                  weight: int) -> int:
    """Add one launch to the window, once per queue message. A redelivered message finds its marker (a short-lived
    ``BURST#`` record) and adds nothing; the count it returns is the window's current one. The marker is written
    before the add, so a failure between the two under-counts a launch, never over-counts it."""
    if ctx.delivery_key:
        marker = dataCatalogState.catalog_state_key(database_id, asset_id, f"BURST#{ctx.delivery_key}#{run_id}")
        try:
            ctx.state_table.put_item(
                Item={**marker, "expiresAt": int(ctx.now) + 2 * DATA_CATALOG_BURST_WINDOW_SECONDS},
                ConditionExpression="attribute_not_exists(recordKey)")
        except ClientError as error:
            if not _condition_failed(error):
                raise
            started = int((record or {}).get("singleFileWindowStart") or 0)
            fresh = started > int(ctx.now) - DATA_CATALOG_BURST_WINDOW_SECONDS
            return int((record or {}).get("singleFileWindowCount") or 0) if fresh else 0
    return increment_burst_window(ctx.state_table, database_id, asset_id, ctx.now, weight)


def burst_weight(change_source: str, change_workflow_id: str) -> int:
    """What one launch adds to the window: the whole threshold for a file a workflow wrote (any workflow id that
    reached routing's provenance step), else one."""
    return DATA_CATALOG_BURST_COALESCE_THRESHOLD if change_source == _WORKFLOW_EXECUTION else 1


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def increment_burst_window(state_table: Any, database_id: str, asset_id: str, now: float, weight: int) -> int:
    """Add ``weight`` to the asset's window count and return the new count. The window starts at the first launch
    and restarts when it is older than ``DATA_CATALOG_BURST_WINDOW_SECONDS``. Epoch seconds are whole numbers
    (the DynamoDB serializer refuses floats). A concurrent restart retries the add once; a failure of that retry
    propagates, so the record fails and the queue redelivers it."""
    key = dataCatalogState.catalog_state_key(database_id, asset_id, dataCatalogState.ASSET_RECORD_KEY)
    now_seconds = int(now)
    floor = now_seconds - DATA_CATALOG_BURST_WINDOW_SECONDS

    def add() -> int:
        response = state_table.update_item(
            Key=key, UpdateExpression="ADD singleFileWindowCount :w",
            ConditionExpression="attribute_exists(recordKey) AND singleFileWindowStart > :floor",
            ExpressionAttributeValues={":w": weight, ":floor": floor}, ReturnValues="UPDATED_NEW")
        return int(response["Attributes"]["singleFileWindowCount"])

    try:
        return add()
    except ClientError as error:
        if not _condition_failed(error):
            raise
    try:
        state_table.update_item(
            Key=key, UpdateExpression="SET singleFileWindowStart = :now, singleFileWindowCount = :w",
            ConditionExpression=("attribute_exists(recordKey) AND (attribute_not_exists(singleFileWindowStart) "
                                 "OR singleFileWindowStart <= :floor)"),
            ExpressionAttributeValues={":now": now_seconds, ":w": weight, ":floor": floor})
        return weight
    except ClientError as error:
        if not _condition_failed(error):
            raise
    return add()


def _parse_utc(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _absorbed_by_pending_run(record: Optional[dict], event_time: str) -> bool:
    """Whether a pending whole-asset run will see the change: one is pending and has not listed the asset yet
    (``plannedAt`` absent), or the record is not newer than the moment it listed it."""
    if not record or not record.get("pendingWholeAssetRunId"):
        return False
    planned_at = _parse_utc(record.get("plannedAt"))
    if planned_at is None:
        return True
    occurred = _parse_utc(event_time)
    return occurred is not None and occurred <= planned_at
