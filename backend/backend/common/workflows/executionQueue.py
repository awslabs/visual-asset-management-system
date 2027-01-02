# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run cap and fair queue for workflow executions (WorkflowExecutionQueueStorageTable).

With the queue switched on, at most ``maxInFlight`` runs per lane hold a slot at once. A launch over the
cap is accepted, recorded as QUEUED and started later by the promoter when a slot frees.

Table layout (partition key ``lane``, sort key ``sortKey``, TTL attribute ``expiresAt``):

    COUNTER                         inFlight, queued, vclock
    GROUP#<group>                   lastVtime (start-time fair queuing state of one fairness group)
    Q#<vtime:012d>#<ts>#<id>        one queued run, in the order it will be promoted
    RUN#<executionId>               one running slot: acquiredAt, expiresAt

Every state change is one TransactWriteItems, so the counter and the rows cannot disagree for longer than a
transaction:

- enqueue:  update the group row (compare-and-set), put the queued row, counter ``queued + 1`` while below
            ``maxQueued``
- promote:  delete the queued row (must exist), put the slot row (must not exist), counter
            ``queued - 1, inFlight + 1`` while ``inFlight < cap``
- abort:    delete the queued row (must exist), counter ``queued - 1``
- release:  delete the slot row (must exist), counter ``inFlight - 1``. A second release finds no row and
            changes nothing, so the counter cannot go negative.

Fair order is start-time fair queuing: a run's virtual time is ``max(group.lastVtime, counter.vclock) + 1``,
so a burst on one asset interleaves with single runs on others, and runs of one group stay first in, first
out. Promotion reads the queued rows in sort-key order.

The module names no capability, pipeline or add-on. A lane is a plain string chosen by the caller.
"""

import os
import random
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from customLogging.logger import safeLogger

logger = safeLogger()

LANE_USER = "user"
LANE_SYSTEM = "system"
LANES = (LANE_USER, LANE_SYSTEM)

PARTITION_KEY = "lane"
SORT_KEY = "sortKey"
EXPIRES_AT_ATTRIBUTE = "expiresAt"
COUNTER_SORT_KEY = "COUNTER"
GROUP_PREFIX = "GROUP#"
QUEUE_PREFIX = "Q#"
RUN_PREFIX = "RUN#"

# Public status of a run waiting for a slot. Not terminal.
EXECUTION_STATUS_QUEUED = "QUEUED"

FAIRNESS_PER_ASSET = "perAsset"
FAIRNESS_PER_WORKFLOW = "perWorkflow"
FAIRNESS_NONE = "none"
FAIRNESS_MODES = (FAIRNESS_PER_ASSET, FAIRNESS_PER_WORKFLOW, FAIRNESS_NONE)

# Environment variables the CDK builder sets on every function that reads the queue.
ENV_ENABLED = "EXECUTION_QUEUE_ENABLED"
ENV_MAX_IN_FLIGHT = "EXECUTION_QUEUE_MAX_IN_FLIGHT"
ENV_SYSTEM_MAX_IN_FLIGHT = "EXECUTION_QUEUE_SYSTEM_MAX_IN_FLIGHT"
ENV_MAX_QUEUED = "EXECUTION_QUEUE_MAX_QUEUED"
ENV_MAX_WAIT_HOURS = "EXECUTION_QUEUE_MAX_WAIT_HOURS"
ENV_FAIRNESS = "EXECUTION_QUEUE_FAIRNESS"

DEFAULT_MAX_IN_FLIGHT = 100
DEFAULT_SYSTEM_MAX_IN_FLIGHT = 25
DEFAULT_MAX_QUEUED = 5000
DEFAULT_MAX_WAIT_HOURS = 24

# The file-upload trigger dispatcher matches this text to defer a launch (workflowTriggerDispatch.QUEUE_FULL_MESSAGE).
QUEUE_FULL_MESSAGE = "The workflow execution queue is full. Try again later."
# Stable code in the 429 body, so a client tells a full queue from throttling without matching text.
QUEUE_FULL_ERROR_CODE = "WORKFLOW_EXECUTION_QUEUE_FULL"

# A slot row with no run behind it expires on its own; a counter row never does.
GROUP_ROW_TTL_SECONDS = 7 * 86400
VTIME_WIDTH = 12
MAX_TRANSACTION_RETRIES = 6
# An enqueue that loses races to concurrent writers (the counter and the fairness group are hot rows)
# retries with jittered backoff for up to this long. It stays well under the launch Lambda timeout and
# API Gateway's 29 second limit. Only a lane that really holds maxQueued runs answers "full".
ENQUEUE_RETRY_BUDGET_SECONDS = 12.0
ENQUEUE_BACKOFF_BASE_SECONDS = 0.02
ENQUEUE_BACKOFF_CAP_SECONDS = 0.5

# Test hook: the promoter sleeps this many seconds between claiming a slot and calling StartExecution.
# A no-op environment variable, set only on a sandbox function to prove the abort race live.
ENV_PROMOTION_DELAY_SECONDS = "EXECUTION_QUEUE_TEST_PROMOTION_DELAY_SECONDS"


class QueueFull(Exception):
    """The lane already holds ``maxQueued`` runs."""


class QueueBusy(Exception):
    """The lane has room, but concurrent writers won every attempt within the retry budget. Retryable."""


# Stable code in the 503 body for a busy (not full) queue.
QUEUE_BUSY_MESSAGE = "The workflow execution queue is busy. Try again."
QUEUE_BUSY_ERROR_CODE = "WORKFLOW_EXECUTION_QUEUE_BUSY"


@dataclass(frozen=True)
class QueueConfig:
    enabled: bool = False
    max_in_flight: int = DEFAULT_MAX_IN_FLIGHT
    system_max_in_flight: int = DEFAULT_SYSTEM_MAX_IN_FLIGHT
    max_queued: int = DEFAULT_MAX_QUEUED
    max_wait_hours: int = DEFAULT_MAX_WAIT_HOURS
    fairness: str = FAIRNESS_PER_ASSET

    def cap_for(self, lane: str) -> Optional[int]:
        """The lane's in-flight cap; None for unlimited (configured as 0)."""
        value = self.system_max_in_flight if lane == LANE_SYSTEM else self.max_in_flight
        return value if value > 0 else None

    @property
    def max_wait_seconds(self) -> int:
        return self.max_wait_hours * 3600


def _int_env(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if value >= 0 else default


def config_from_env() -> QueueConfig:
    """The queue settings of this function. Any other value than the string 'true' means disabled."""
    fairness = os.environ.get(ENV_FAIRNESS, FAIRNESS_PER_ASSET)
    return QueueConfig(
        enabled=os.environ.get(ENV_ENABLED, "false").strip().lower() == "true",
        max_in_flight=_int_env(ENV_MAX_IN_FLIGHT, DEFAULT_MAX_IN_FLIGHT),
        system_max_in_flight=_int_env(ENV_SYSTEM_MAX_IN_FLIGHT, DEFAULT_SYSTEM_MAX_IN_FLIGHT),
        max_queued=_int_env(ENV_MAX_QUEUED, DEFAULT_MAX_QUEUED),
        max_wait_hours=max(1, _int_env(ENV_MAX_WAIT_HOURS, DEFAULT_MAX_WAIT_HOURS)),
        fairness=fairness if fairness in FAIRNESS_MODES else FAIRNESS_PER_ASSET,
    )


def lane_for(is_system: bool) -> str:
    return LANE_SYSTEM if is_system else LANE_USER


def fairness_group(mode: str, workflow_key: str, first_input: Optional[dict]) -> str:
    """The fairness group of a run: the first input's asset, the workflow, or one group for all."""
    if mode == FAIRNESS_PER_WORKFLOW:
        return workflow_key or "workflow"
    if mode == FAIRNESS_PER_ASSET and first_input:
        return "{}:{}".format(first_input.get("databaseId", ""), first_input.get("assetId", "")) or "asset"
    if mode == FAIRNESS_PER_ASSET:
        return workflow_key or "workflow"
    return "all"


def queue_sort_key(vtime: int, enqueued_at: str, execution_id: str) -> str:
    return f"{QUEUE_PREFIX}{vtime:0{VTIME_WIDTH}d}#{enqueued_at}#{execution_id}"


def run_sort_key(execution_id: str) -> str:
    return f"{RUN_PREFIX}{execution_id}"


def group_sort_key(group: str) -> str:
    return f"{GROUP_PREFIX}{group}"


def vtime_of(sort_key: str) -> int:
    return int(sort_key[len(QUEUE_PREFIX):].split("#", 1)[0])


def slot_ttl_seconds(lock_ttl_seconds: int) -> int:
    """Lifetime of a slot row. It matches the run's lock row, so the slot never outlives what bounds the run."""
    return lock_ttl_seconds


def execution_arn_for(state_machine_arn: str, execution_id: str) -> str:
    """The execution ARN of a run started on a state machine ARN, "" when the ARN is not a state machine ARN.

    A state machine ARN may carry a version or alias qualifier (``...:stateMachine:name:1``); the execution ARN
    never does (``...:execution:name:<id>``), so the qualifier is dropped rather than copied."""
    parts = (state_machine_arn or "").split(":")
    if len(parts) < 7 or parts[0] != "arn" or parts[5] != "stateMachine" or not parts[6] or not execution_id:
        return ""
    return ":".join(parts[:5] + ["execution", parts[6], execution_id])


def execution_id_from_arn(execution_arn: str) -> str:
    """The execution name (the VAMS execution id) at the end of an execution ARN."""
    parts = (execution_arn or "").split(":")
    return parts[7] if len(parts) >= 8 and parts[5] == "execution" else ""


def _client(table):
    return table.meta.client


def _reasons(error: ClientError) -> List[str]:
    return [(r or {}).get("Code", "None") for r in error.response.get("CancellationReasons", []) or []]


def _is_cancel(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "TransactionCanceledException"


def _transact(table, items: List[dict]) -> Optional[List[str]]:
    """Run one transaction. None on success, else the per-item cancellation codes (a conditional failure
    shows as ConditionalCheckFailed, a concurrent transaction as TransactionConflict)."""
    try:
        _client(table).transact_write_items(TransactItems=items)
        return None
    except ClientError as error:
        if _is_cancel(error):
            return _reasons(error)
        raise


def _tname(table) -> str:
    return table.name


def _counter_key(lane: str) -> dict:
    return {PARTITION_KEY: lane, SORT_KEY: COUNTER_SORT_KEY}


def get_counter(table, lane: str) -> Dict[str, int]:
    item = table.get_item(Key=_counter_key(lane), ConsistentRead=True).get("Item") or {}
    return {name: int(item.get(name, 0) or 0) for name in ("inFlight", "queued", "vclock")}


# --- fast path: a slot straight away ------------------------------------------------------------------

def try_acquire_slot(table, lane: str, cap: Optional[int], execution_id: str, ttl_seconds: int,
                     now: Optional[int] = None) -> bool:
    """Take a slot when the lane is below its cap and nothing is waiting. One transaction."""
    now = int(now if now is not None else time.time())
    names = {"#i": "inFlight", "#q": "queued"}
    values = {":one": 1, ":zero": 0}
    condition = "attribute_not_exists(#q) OR #q = :zero"
    if cap is not None:
        values[":cap"] = cap
        condition = f"(attribute_not_exists(#i) OR #i < :cap) AND ({condition})"
    for _ in range(MAX_TRANSACTION_RETRIES):
        reasons = _transact(table, [
            {"Update": {
                "TableName": _tname(table), "Key": _counter_key(lane),
                "UpdateExpression": "ADD #i :one", "ConditionExpression": condition,
                "ExpressionAttributeNames": names, "ExpressionAttributeValues": values}},
            {"Put": {
                "TableName": _tname(table),
                "Item": {PARTITION_KEY: lane, SORT_KEY: run_sort_key(execution_id), "acquiredAt": now,
                         EXPIRES_AT_ATTRIBUTE: now + ttl_seconds},
                "ConditionExpression": "attribute_not_exists(#s)",
                "ExpressionAttributeNames": {"#s": SORT_KEY}}},
        ])
        if reasons is None:
            return True
        if "TransactionConflict" in reasons:
            time.sleep(0.05)
            continue
        return False
    return False


# --- enqueue ------------------------------------------------------------------------------------------

def enqueue(table, lane: str, group: str, execution_id: str, max_queued: int, payload: dict,
            enqueued_at: str, ttl_seconds: int, now: Optional[int] = None) -> str:
    """Put a run in the queue and return its sort key. Raises QueueFull at ``max_queued``, QueueBusy when contention outlasts the retry budget.

    ``payload`` is stored on the queued row (state machine ARN, input location, workflow ids), so the
    promoter needs no other lookup to start the run."""
    now = int(now if now is not None else time.time())
    deadline = time.monotonic() + ENQUEUE_RETRY_BUDGET_SECONDS
    attempt = 0
    while True:
        counter = get_counter(table, lane)
        group_item = table.get_item(
            Key={PARTITION_KEY: lane, SORT_KEY: group_sort_key(group)}, ConsistentRead=True).get("Item")
        previous = int(group_item["lastVtime"]) if group_item and "lastVtime" in group_item else None
        vtime = max(previous or 0, counter["vclock"]) + 1
        sort_key = queue_sort_key(vtime, enqueued_at, execution_id)
        if previous is None:
            group_condition = "attribute_not_exists(lastVtime)"
            group_values = {":v": vtime, ":exp": now + GROUP_ROW_TTL_SECONDS}
        else:
            group_condition = "lastVtime = :prev"
            group_values = {":v": vtime, ":prev": previous, ":exp": now + GROUP_ROW_TTL_SECONDS}
        item = {PARTITION_KEY: lane, SORT_KEY: sort_key, "executionId": execution_id, "group": group,
                "vtime": vtime, "enqueuedAt": enqueued_at, EXPIRES_AT_ATTRIBUTE: now + ttl_seconds}
        item.update(payload)
        reasons = _transact(table, [
            {"Update": {
                "TableName": _tname(table), "Key": {PARTITION_KEY: lane, SORT_KEY: group_sort_key(group)},
                "UpdateExpression": f"SET lastVtime = :v, {EXPIRES_AT_ATTRIBUTE} = :exp",
                "ConditionExpression": group_condition, "ExpressionAttributeValues": group_values}},
            {"Put": {"TableName": _tname(table), "Item": item,
                     "ConditionExpression": "attribute_not_exists(#s)",
                     "ExpressionAttributeNames": {"#s": SORT_KEY}}},
            {"Update": {
                "TableName": _tname(table), "Key": _counter_key(lane),
                "UpdateExpression": "ADD #q :one",
                "ConditionExpression": "attribute_not_exists(#q) OR #q < :max",
                "ExpressionAttributeNames": {"#q": "queued"},
                "ExpressionAttributeValues": {":one": 1, ":max": max_queued}}},
        ])
        if reasons is None:
            return sort_key
        if len(reasons) > 2 and reasons[2] == "ConditionalCheckFailed":
            # The counter condition failed: the lane holds maxQueued. Read it again to be sure.
            if get_counter(table, lane)["queued"] >= max_queued:
                raise QueueFull(QUEUE_FULL_MESSAGE)
        # The group row moved under us (a concurrent enqueue in the same group) or a transaction
        # conflicted on a hot row: back off with full jitter, read again and retry, within the budget.
        attempt += 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise QueueBusy(QUEUE_BUSY_MESSAGE)
        ceiling = min(ENQUEUE_BACKOFF_CAP_SECONDS, ENQUEUE_BACKOFF_BASE_SECONDS * (2 ** attempt))
        time.sleep(min(remaining, random.uniform(0, ceiling)))


# --- promote / abort / release -------------------------------------------------------------------------

PROMOTED = "promoted"
GONE = "gone"
LANE_FULL = "full"


def promote(table, lane: str, cap: Optional[int], queue_key: str, execution_id: str, ttl_seconds: int,
            now: Optional[int] = None, extra: Optional[dict] = None) -> str:
    """Claim a slot for one queued run. PROMOTED, GONE (another promoter or an abort took the row) or
    LANE_FULL (no slot). ``extra`` is copied onto the slot row, so a run claimed but never started can
    be started again from the slot row alone."""
    now = int(now if now is not None else time.time())
    names = {"#i": "inFlight", "#q": "queued"}
    values = {":one": 1, ":m1": -1}
    condition = None
    if cap is not None:
        values[":cap"] = cap
        condition = "attribute_not_exists(#i) OR #i < :cap"
    counter_update = {
        "TableName": _tname(table), "Key": _counter_key(lane),
        "UpdateExpression": "ADD #q :m1, #i :one", "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": values}
    if condition:
        counter_update["ConditionExpression"] = condition
    for _ in range(MAX_TRANSACTION_RETRIES):
        reasons = _transact(table, [
            {"Delete": {"TableName": _tname(table), "Key": {PARTITION_KEY: lane, SORT_KEY: queue_key},
                        "ConditionExpression": "attribute_exists(#s)",
                        "ExpressionAttributeNames": {"#s": SORT_KEY}}},
            {"Put": {"TableName": _tname(table),
                     "Item": {**(extra or {}), PARTITION_KEY: lane, SORT_KEY: run_sort_key(execution_id),
                              "acquiredAt": now, EXPIRES_AT_ATTRIBUTE: now + ttl_seconds,
                              "queueKey": queue_key},
                     "ConditionExpression": "attribute_not_exists(#s)",
                     "ExpressionAttributeNames": {"#s": SORT_KEY}}},
            {"Update": counter_update},
        ])
        if reasons is None:
            _advance_vclock(table, lane, vtime_of(queue_key))
            return PROMOTED
        if "TransactionConflict" in reasons:
            time.sleep(0.05)
            continue
        if reasons[0] == "ConditionalCheckFailed" or reasons[1] == "ConditionalCheckFailed":
            return GONE
        return LANE_FULL
    return LANE_FULL


def _advance_vclock(table, lane: str, vtime: int) -> None:
    """Move the lane's virtual clock up to the promoted run's virtual time. Best-effort."""
    try:
        table.update_item(
            Key=_counter_key(lane), UpdateExpression="SET vclock = :v",
            ConditionExpression="attribute_not_exists(vclock) OR vclock < :v",
            ExpressionAttributeValues={":v": vtime})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not advance the queue clock of lane {lane}: {error}")


def abort_queued(table, lane: str, queue_key: str) -> bool:
    """Remove one queued run. True when this call removed it, False when it was already gone (promoted,
    aborted or expired).

    When the removed run was its group's newest (the group row's lastVtime is its virtual time), the group
    row is moved back one step, so a group whose burst was aborted is not pushed behind the other groups the
    next time it queues. Best-effort: losing that write only affects order, never the cap."""
    row = table.get_item(Key={PARTITION_KEY: lane, SORT_KEY: queue_key}, ConsistentRead=True).get("Item")
    removed = _abort_queued_row(table, lane, queue_key)
    if removed and row and row.get("group") is not None:
        _rewind_group(table, lane, str(row["group"]), vtime_of(queue_key))
    return removed


def _rewind_group(table, lane: str, group: str, vtime: int) -> None:
    try:
        table.update_item(
            Key={PARTITION_KEY: lane, SORT_KEY: group_sort_key(group)},
            UpdateExpression="SET lastVtime = :prev", ConditionExpression="lastVtime = :v",
            ExpressionAttributeValues={":prev": max(vtime - 1, 0), ":v": vtime})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not rewind the queue group of lane {lane}: {error}")


def _abort_queued_row(table, lane: str, queue_key: str) -> bool:
    for _ in range(MAX_TRANSACTION_RETRIES):
        reasons = _transact(table, [
            {"Delete": {"TableName": _tname(table), "Key": {PARTITION_KEY: lane, SORT_KEY: queue_key},
                        "ConditionExpression": "attribute_exists(#s)",
                        "ExpressionAttributeNames": {"#s": SORT_KEY}}},
            {"Update": {"TableName": _tname(table), "Key": _counter_key(lane),
                        "UpdateExpression": "ADD #q :m1", "ExpressionAttributeNames": {"#q": "queued"},
                        "ExpressionAttributeValues": {":m1": -1}}},
        ])
        if reasons is None:
            return True
        if "TransactionConflict" in reasons:
            time.sleep(0.05)
            continue
        return False
    return False


def release_slot(table, execution_id: str, lane: Optional[str] = None) -> bool:
    """Free the slot of one run. Idempotent: True only for the call that removed the slot row.

    With no lane given, the run's row is looked for in each lane. A lane that holds no slot row for the run
    is skipped after one read, so an event for a run the table never held costs reads only."""
    return release_slot_lane(table, execution_id, lane) is not None


def release_slot_lane(table, execution_id: str, lane: Optional[str] = None) -> Optional[str]:
    """release_slot, answering the lane whose slot this call freed (None when it freed none)."""
    for candidate in ([lane] if lane else list(LANES)):
        if not lane and get_run_row(table, candidate, execution_id) is None:
            continue
        for _ in range(MAX_TRANSACTION_RETRIES):
            reasons = _transact(table, [
                {"Delete": {"TableName": _tname(table),
                            "Key": {PARTITION_KEY: candidate, SORT_KEY: run_sort_key(execution_id)},
                            "ConditionExpression": "attribute_exists(#s)",
                            "ExpressionAttributeNames": {"#s": SORT_KEY}}},
                {"Update": {"TableName": _tname(table), "Key": _counter_key(candidate),
                            "UpdateExpression": "ADD #i :m1", "ExpressionAttributeNames": {"#i": "inFlight"},
                            "ExpressionAttributeValues": {":m1": -1}}},
            ])
            if reasons is None:
                return candidate
            if "TransactionConflict" in reasons:
                time.sleep(0.05)
                continue
            if reasons[:1] != ["ConditionalCheckFailed"]:
                # Another run took the row first is normal; any other cancellation is not, and was silent before.
                logger.warning(f"SlotReleaseRefused lane={candidate} executionId={execution_id} "
                               f"reasons={reasons}")
            break
    return None


def record_execution_arn(table, lane: str, execution_id: str, execution_arn: str) -> None:
    """Keep the run's execution ARN on its slot row, so the sweeper never depends on the main row for it.
    Conditioned on the row existing; best-effort."""
    if not execution_arn:
        return
    try:
        table.update_item(
            Key={PARTITION_KEY: lane, SORT_KEY: run_sort_key(execution_id)},
            # The Step Functions input and state machine ARN are only needed to (re)start a run that has no ARN
            # yet; once it is recorded they are dropped, so a long-lived slot row stays small.
            UpdateExpression="SET executionArn = :a REMOVE sfnInput, stateMachineArn",
            ConditionExpression="attribute_exists(#s)",
            ExpressionAttributeNames={"#s": SORT_KEY}, ExpressionAttributeValues={":a": execution_arn})
    except Exception as error:
        logger.warning(f"Could not record the execution ARN on the slot of {execution_id}: {error}")


# --- reads --------------------------------------------------------------------------------------------

# The attributes the sweeper reads from queued and slot rows. The rows themselves can carry the whole Step
# Functions input (up to 256 KB), which the sweeper never needs to read.
SWEEP_QUEUED_ATTRIBUTES = ("sortKey", "executionId", "enqueuedAt", "workflowDatabaseId", "workflowId", "group")
SWEEP_RUNNING_ATTRIBUTES = ("sortKey", "acquiredAt", EXPIRES_AT_ATTRIBUTE, "workflowDatabaseId", "workflowId",
                            "executionArn", "stateMachineArn", "queueKey", "group")


def _projection(attributes) -> dict:
    """ProjectionExpression arguments with every name aliased (group and others are reserved words)."""
    names = {f"#p{i}": name for i, name in enumerate(attributes)}
    return {"ProjectionExpression": ", ".join(names), "ExpressionAttributeNames": names}


def _query_prefix(table, lane: str, prefix: str, limit: Optional[int] = None, consistent: bool = True,
                  attributes=None, count_only: bool = False):
    """Rows of one lane under a sort-key prefix. `attributes` limits what is read; `count_only` returns the
    number of rows (Select=COUNT, no item data is returned)."""
    items: List[dict] = []
    count = 0
    kwargs = {"KeyConditionExpression": Key(PARTITION_KEY).eq(lane) & Key(SORT_KEY).begins_with(prefix),
              "ConsistentRead": consistent}
    if count_only:
        kwargs["Select"] = "COUNT"
    elif attributes:
        kwargs.update(_projection(attributes))
    if limit:
        kwargs["Limit"] = limit
    while True:
        page = table.query(**kwargs)
        items.extend(page.get("Items", []))
        count += int(page.get("Count", len(page.get("Items", []))))
        if (limit and (count if count_only else len(items)) >= limit) or "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    if count_only:
        return count
    return items[:limit] if limit else items


def list_queued(table, lane: str, limit: Optional[int] = None, attributes=None) -> List[dict]:
    """Queued rows in promotion order."""
    return _query_prefix(table, lane, QUEUE_PREFIX, limit, attributes=attributes)


def list_running(table, lane: str, attributes=None) -> List[dict]:
    return _query_prefix(table, lane, RUN_PREFIX, attributes=attributes)


def count_queued(table, lane: str) -> int:
    return _query_prefix(table, lane, QUEUE_PREFIX, count_only=True)


def get_run_row(table, lane: str, execution_id: str) -> Optional[dict]:
    return table.get_item(Key={PARTITION_KEY: lane, SORT_KEY: run_sort_key(execution_id)},
                          ConsistentRead=True).get("Item")


def status_summary(table, lane: str, now: Optional[int] = None) -> dict:
    """Counter figures plus the age of the oldest queued run, for the metrics and the status route."""
    now = int(now if now is not None else time.time())
    counter = get_counter(table, lane)
    oldest = list_queued(table, lane, limit=1)
    oldest_age = 0
    if oldest:
        try:
            from datetime import datetime, timezone
            started = datetime.strptime(oldest[0]["enqueuedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc)
            oldest_age = max(0, now - int(started.timestamp()))
        except (KeyError, ValueError):
            oldest_age = 0
    return {"lane": lane, "inFlight": counter["inFlight"], "queued": counter["queued"],
            "oldestQueuedAgeSeconds": oldest_age}


def reconcile_counter(table, lane: str) -> Tuple[int, int]:
    """Set the lane counter to the number of slot rows and queued rows that exist. Returns (inFlight,
    queued). Run by the sweeper only: a transaction racing this write is corrected by the next sweep."""
    now = int(time.time())
    # The counter is read BEFORE the rows, and the write is conditioned on it being unchanged: a promote,
    # release or enqueue that lands between the reads moves the counter, the write is skipped, and the next
    # sweep reconciles from a consistent pair. The counter is never set from rows older than its own value.
    counter = get_counter(table, lane)
    running = [r for r in list_running(table, lane, attributes=(SORT_KEY, EXPIRES_AT_ATTRIBUTE))
               if int(r.get(EXPIRES_AT_ATTRIBUTE, now + 1)) >= now]
    queued = count_queued(table, lane)
    if counter["inFlight"] != len(running) or counter["queued"] != queued:
        try:
            table.update_item(
                Key=_counter_key(lane), UpdateExpression="SET inFlight = :i, queued = :q",
                ConditionExpression="(attribute_not_exists(inFlight) OR inFlight = :oi) AND "
                                    "(attribute_not_exists(queued) OR queued = :oq)",
                ExpressionAttributeValues={":i": len(running), ":q": queued,
                                           ":oi": counter["inFlight"], ":oq": counter["queued"]})
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return counter["inFlight"], counter["queued"]
            raise
        logger.warning(f"Queue counter of lane {lane} corrected: inFlight {counter['inFlight']} -> "
                       f"{len(running)}, queued {counter['queued']} -> {queued}")
    return len(running), queued


# --- promoter lease (bounds concurrent promoters) -----------------------------------------------------

LEASE_SORT_KEY = "LEASE"
LEASE_SECONDS = 120


def acquire_promoter_lease(table, lane: str, holder: str, now: Optional[int] = None) -> bool:
    """Take the lane's promoter lease. One invocation promotes a lane at a time; every other invocation that
    a burst of status-change events starts only frees its slot and leaves. The lease expires on its own after
    LEASE_SECONDS, so a promoter that died holds nothing for long."""
    now = int(now if now is not None else time.time())
    try:
        table.put_item(
            Item={PARTITION_KEY: lane, SORT_KEY: LEASE_SORT_KEY, "holder": holder, "until": now + LEASE_SECONDS,
                  EXPIRES_AT_ATTRIBUTE: now + LEASE_SECONDS * 10},
            ConditionExpression="attribute_not_exists(#s) OR #u < :now OR holder = :h",
            ExpressionAttributeNames={"#s": SORT_KEY, "#u": "until"},
            ExpressionAttributeValues={":now": now, ":h": holder})
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def release_promoter_lease(table, lane: str, holder: str) -> None:
    try:
        table.delete_item(Key={PARTITION_KEY: lane, SORT_KEY: LEASE_SORT_KEY},
                          ConditionExpression="holder = :h", ExpressionAttributeValues={":h": holder})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not release the promoter lease of lane {lane}: {error}")



# --- promoter wake (a freed slot is filled at once, not at the next event) ------------------------------

ENV_PROMOTER_FUNCTION = "EXECUTION_QUEUE_PROMOTER_FUNCTION_NAME"
WAKE_SORT_KEY = "WAKE"
# A wake whose promoter never cleared it (it died) stops coalescing after this long.
WAKE_STALE_SECONDS = 90
_lambda_client = None


def _invoke_promoter(function_name: str, payload: dict) -> None:
    global _lambda_client
    import json
    if _lambda_client is None:
        import boto3
        from botocore.config import Config
        _lambda_client = boto3.client("lambda", config=Config(retries={"max_attempts": 5, "mode": "adaptive"}))
    _lambda_client.invoke(FunctionName=function_name, InvocationType="Event",
                          Payload=json.dumps(payload).encode("utf-8"))


def wake_promoter(table, lane: str, now: Optional[int] = None, invoke=None) -> bool:
    """After a slot release, start the promoter at once when the lane has queued runs, instead of leaving the
    slot idle until the Step Functions status event (about 15 s later) or the one-minute tick.

    Coalesced: the conditional WAKE row of the lane admits one asynchronous invoke until the woken promoter
    clears it (clear_wake), so a burst of releases starts one promoter, not one per release. A release whose
    wake is refused is still covered: the promoter clears the row and then re-reads the counter, so a slot
    freed before the clear is seen. True when this call invoked the promoter. Best-effort: never raises."""
    function_name = os.environ.get(ENV_PROMOTER_FUNCTION, "")
    if not function_name:
        return False
    now = int(now if now is not None else time.time())
    try:
        if int(get_counter(table, lane).get("queued", 0)) <= 0:
            logger.info(f"PromoterWake lane={lane} outcome=no-queued-runs")
            return False
        # UpdateItem (not PutItem): the releasing functions hold only the release actions on the table.
        table.update_item(
            Key={PARTITION_KEY: lane, SORT_KEY: WAKE_SORT_KEY},
            UpdateExpression="SET #a = :now, #e = :exp",
            ConditionExpression="attribute_not_exists(#s) OR #a < :stale",
            ExpressionAttributeNames={"#s": SORT_KEY, "#a": "at", "#e": EXPIRES_AT_ATTRIBUTE},
            ExpressionAttributeValues={":now": now, ":exp": now + WAKE_STALE_SECONDS * 10,
                                       ":stale": now - WAKE_STALE_SECONDS})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not record the promoter wake of lane {lane}: {error}")
        else:
            logger.info(f"PromoterWake lane={lane} outcome=coalesced")
        return False
    except Exception as error:
        logger.warning(f"Could not read the queue counter of lane {lane} for a wake: {error}")
        return False
    try:
        (invoke or _invoke_promoter)(function_name, {"action": "promote", "source": "release", "lane": lane})
        logger.info(f"PromoterWake lane={lane} outcome=invoked")
        return True
    except Exception as error:
        # The status-change event and the tick still promote; clear the row so the next release can wake.
        logger.warning(f"Could not wake the queue promoter for lane {lane}: {error}")
        clear_wake(table, lane)
        return False


def clear_wake(table, lane: str) -> None:
    """The promoter's end of a wake: delete the lane's WAKE row, so the next release wakes it again."""
    try:
        table.delete_item(Key={PARTITION_KEY: lane, SORT_KEY: WAKE_SORT_KEY})
    except Exception as error:
        logger.warning(f"Could not clear the promoter wake of lane {lane}: {error}")


def has_promotable_work(table, lane: str, cap: Optional[int]) -> bool:
    """A queued run and a free slot in the lane, by the counter row."""
    counter = get_counter(table, lane)
    return int(counter.get("queued", 0)) > 0 and (cap is None or int(counter.get("inFlight", 0)) < cap)

# --- metrics ------------------------------------------------------------------------------------------

METRIC_NAMESPACE = "VAMS/WorkflowExecutionQueue"
METRIC_NAMES = ("QueueDepth", "OldestQueuedAgeSeconds", "InFlight", "Promoted", "QueueFull", "SlotsReclaimed")


def emit_metrics(lane: str, values: Dict[str, int], deployment: Optional[str] = None) -> None:
    """One embedded-metric log line for a lane (dimensions Deployment and Lane); every metric is present,
    zero when not given. Best-effort: never raises."""
    import json
    import sys
    try:
        from common.vamsObjectTags import metric_deployment
        sys.stdout.write(json.dumps({
            "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
                "Namespace": METRIC_NAMESPACE, "Dimensions": [["Deployment", "Lane"]],
                "Metrics": [{"Name": name, "Unit": "Seconds" if name.endswith("Seconds") else "Count"}
                            for name in METRIC_NAMES]}]},
            "Deployment": deployment if deployment is not None else metric_deployment(), "Lane": lane,
            **{name: int(values.get(name, 0)) for name in METRIC_NAMES}}) + "\n")
    except Exception:  # nosec B110 - a metric line is best-effort
        pass


def release_slot_if_enabled(dynamo, execution_id: str) -> bool:
    """Free a run's queue slot from a terminal site (end-state step, error handler, abort, read-time
    reconcile). A no-op with the queue switched off, so a deployment without the queue pays nothing per run.
    A slot a run held when the queue was turned off is not given back then; when the queue is turned on
    again the sweeper releases every slot whose run has ended. Best-effort: a failure is logged, never raised, and
    the sweeper reclaims the slot. Every call to ``release_locks_for_execution`` is paired with this one
    (a parity test enforces it). A release that frees a slot wakes the promoter when the lane has queued runs
    (wake_promoter)."""
    if not execution_id or not config_from_env().enabled:
        return False
    try:
        from common.resourceNames import get_table_name, ResourceKeys
        table = dynamo.Table(get_table_name(ResourceKeys.WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE))
        lane = release_slot_lane(table, execution_id)
        if lane is None:
            return False
        wake_promoter(table, lane)
        return True
    except Exception as error:
        logger.warning(f"Could not release the queue slot of execution {execution_id} "
                       f"(the sweeper recovers it): {error}")
        return False
