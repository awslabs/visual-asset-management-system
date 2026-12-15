# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch messages of the Asset Data Catalog file subscriber (spec 6.1, 6.5).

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

DATA_CATALOG_BURST_WINDOW_SECONDS = 60
DATA_CATALOG_BURST_COALESCE_THRESHOLD = 20
REASON_COALESCED = "coalesced"
_WORKFLOW_EXECUTION = "workflowExecution"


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
    record names the same run. Absorption comes first, so an absorbed record does not count in the window."""
    record = dataCatalogState.get_asset_record(ctx.state_table, database_id, asset_id)
    if _absorbed_by_pending_run(record, event_time):
        return ABSORBED
    run_id = dataCatalogKeys.single_file_run_id(database_id, asset_id, relative_file_key, version_id)
    if run_id in ctx.sent_run_ids:
        return DUPLICATE
    count = increment_burst_window(ctx.state_table, database_id, asset_id, ctx.now,
                                   burst_weight(change_source, change_workflow_id))
    if count > DATA_CATALOG_BURST_COALESCE_THRESHOLD:
        dataCatalogState.send_whole_asset_run(ctx.state_table, ctx.sqs_client, ctx.queue_url, database_id, asset_id,
                                              REASON_COALESCED, utc_iso(ctx.now))
        return COALESCED
    send_launch_message(ctx, build_launch_message(database_id, asset_id, relative_file_key, version_id, run_id,
                                                  reason))
    ctx.sent_run_ids.add(run_id)
    return SENT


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
