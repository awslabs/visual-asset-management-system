#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Usage metrics aggregator (SQS-invoked, the usage metrics queue `UsageMetricsQueue`).

A producer sends one message per action (`common/usageMetrics.py`). This handler receives a batch
(a batch size up to 1,000 messages and a batching window, set on the event source mapping), sums the
events per table key and writes each key once:

  1. One atomic `UpdateItem` per key for all counters of the batch (no read-modify-write): the ADD
     and the last-time and last-actor SET in the same expression, guarded by "the stored time is
     absent or older than the batch's newest event of that key", so an older batch cannot move
     "last" backwards. Asset and database roll-ups come from the same events in the same pass, so the
     hot database row takes one write per batch, not one per event. A key costs ONE call in the usual
     case (a bulk download of 10 files is 10 calls per batch, not 20).
  2. If that condition fails (a late batch), nothing was written; the ADD is then applied alone and
     each metric's last-actor attributes are tried on their own, conditionally. A failed condition is
     the normal outcome of a late batch and is ignored.

Delivery is at least once. A duplicate event id inside one batch is dropped before summing. The
write order keeps a redelivery from counting twice what already succeeded:

  1. asset rows first. A record whose asset row cannot be written is failed, and nothing else of it is
     written (an UpdateItem that fails writes nothing);
  2. then database rows, from the records whose asset rows were written. The database row is retried
     in the invocation before its records are failed;
  3. last, the file rows of the records that got that far. A file row that cannot be written is
     logged and lost: it never fails its record, so a lost file row never recounts the asset or the
     database.

A record is therefore redelivered only when its asset or database counters were not (all) applied.
Residual double counts, all rare and accepted for usage statistics: the database row still failing
after its retries (the asset counters of those records are applied again on redelivery), a write that
commits but whose response is lost, a message that carries events for several assets (producers send
one event per message), and a batch that runs out of time between the asset and database tiers. A
failed last-actor write is logged and ignored (the counters are already applied).
A record that is not a valid message is reported as failed. An event with a metric id this version does
not know is logged and skipped without a retry (during a rolling upgrade a newer producer's events for
a new metric are dropped without a trace in the dead-letter queue). An event time more than
`MAX_FUTURE_SKEW_SECONDS` ahead of the aggregator's clock is replaced by the clock's time, so a wrong
clock cannot pin the last actor.

A file row that is a redirect marker (`movedTo`: the file was moved and its row re-keyed, see
`common/usageMetricsLifecycle.py`) is never written. The conditional write fails and returns the old
item, the same increment is applied to the row named by `movedTo` (a chain of moves is followed for at
most `MAX_REDIRECT_HOPS`), so a download counted before a move is applied to the file's new path even
when its event reaches the aggregator after the move. Only the failed condition costs a second write.

A record whose body carries `fileOp` is not an event batch: it is the rest of a folder-wide archive,
unarchive or permanent delete of file rows (`common/usageMetricsLifecycle.py`). After the events of the
batch are written, each such record is applied page by page under the same time bound; when time is up
the next page goes back to the queue as a new cursor message, and a failed page or send fails the record
so it is redelivered (every page is idempotent).

The user id in an event is a label for the last-actor attribute; this handler makes no access decision
from it and never reads another table.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from common.resourceNames import ResourceKeys, get_table_name
from common.usageMetrics import (
    MAX_REDIRECT_HOPS,
    MOVED_TO_ATTRIBUTE,
    asset_key,
    database_key,
    file_key,
    is_file_row_key,
)
from common.usageMetricsLifecycle import apply_prefix_page, apply_revive, send_file_op
from common.usageMetricsRegistry import (
    ENTITY_ASSET,
    ENTITY_DATABASE,
    ENTITY_FILE,
    PRODUCER_QUEUE,
    get_metric,
)
from models.usageMetrics import FAVORITE_METRIC_ID, ROLLUP_VARIANT
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger
from models.usageMetrics import FILE_OP_REVIVE, UsageMetricFileOpMessage, UsageMetricMessage, format_event_time

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.client("dynamodb", config=retry_config)
usage_metrics_table_name = get_table_name(ResourceKeys.USAGE_METRICS_STORAGE_TABLE)
logger = safeLogger(service_name="UsageMetricsAggregator")

# Parallel writers inside one invocation. The boto3 client is thread safe.
WRITE_WORKERS = max(1, int(os.environ.get("USAGE_METRICS_WRITE_WORKERS", "16") or 16))
# File rows one event may write (the producer's cap, enforced again here).
MAX_FILE_ROWS_PER_EVENT = max(0, int(os.environ.get("USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION", "1000") or 1000))
# Seconds left in the invocation below which no further key is started; its records are redelivered.
DEADLINE_MARGIN_SECONDS = 10
# The database tier may use this much of the margin, so a batch that wrote its asset rows can finish
# the database rows of the same records instead of failing them (which would recount the assets).
DATABASE_TIER_GRACE_SECONDS = 7
# Extra in-invocation attempts for a database row write (the hot key), on top of the client's five.
DATABASE_EXTRA_ATTEMPTS = 3
DATABASE_RETRY_SLEEP_SECONDS = 0.25
# Event times further ahead of the aggregator's clock than this are replaced by the clock's time.
MAX_FUTURE_SKEW_SECONDS = 300

Key = Tuple[str, str]


class KeyUpdate:
    """Everything one batch writes to one table key."""

    __slots__ = ("counters", "last", "first", "records")

    def __init__(self):
        self.counters: Dict[str, int] = {}
        # metric id -> (time, user id, last-at attribute, last-by attribute or None)
        self.last: Dict[str, Tuple[str, str, str, Optional[str]]] = {}
        # first-counted time: attribute name -> earliest event time of the batch. Written once with
        # `if_not_exists`, so a later or out-of-order batch never moves it.
        self.first: Dict[str, str] = {}
        self.records: Set[str] = set()

    def set_first(self, attribute: str, when: str, record_id: str):
        current = self.first.get(attribute)
        if current is None or when < current:
            self.first[attribute] = when
        self.records.add(record_id)

    def add(self, attribute: str, amount: int, record_id: str):
        if amount:
            self.counters[attribute] = self.counters.get(attribute, 0) + amount
            self.records.add(record_id)

    def set_last(self, metric_id: str, when: str, user_id: str, at_attr: str, by_attr: Optional[str],
                 record_id: str):
        current = self.last.get(metric_id)
        if current is None or when > current[0]:
            self.last[metric_id] = (when, user_id, at_attr, by_attr)
        self.records.add(record_id)


def split_file_ops(records):
    """(event records, file operation records): a record whose body carries `fileOp` is the rest of a
    folder-wide file row update (common/usageMetricsLifecycle.py), not a batch of events."""
    events, file_ops = [], []
    for record in records or []:
        try:
            is_file_op = isinstance(record, dict) and '"fileOp"' in record.get("body", "") \
                and "fileOp" in json.loads(record["body"])
        except Exception:
            is_file_op = False
        (file_ops if is_file_op else events).append(record)
    return events, file_ops


def process_file_ops(records, deadline: float) -> Set[str]:
    """Apply each folder-wide file operation message page by page until its rows end or the deadline
    passes; the rest goes back to the queue as a new cursor message. Returns the ids of the records to
    redeliver (an invalid message, a failed page, or a continuation that could not be queued). A page
    applied twice changes nothing more, so redelivery is safe."""
    failed: Set[str] = set()
    for record in records:
        record_id = record.get("messageId", "")
        try:
            op = UsageMetricFileOpMessage.parse_obj(json.loads(record["body"])).fileOp
        except Exception as error:
            logger.warning(f"Usage metrics record {record_id} is not a valid message ({type(error).__name__})")
            failed.add(record_id)
            continue
        try:
            if op.op == FILE_OP_REVIVE:
                apply_revive(op.databaseId, op.assetId, op.prefix, op.at)
                continue
            cursor = apply_prefix_page(op.op, op.databaseId, op.assetId, op.prefix, op.at, op.cursor,
                                       None, deadline)
            if cursor is not None and not send_file_op(op.op, op.databaseId, op.assetId, op.prefix, op.at, cursor):
                failed.add(record_id)
        except Exception as error:
            logger.warning(f"Usage metrics file operation page failed ({type(error).__name__})")
            failed.add(record_id)
    return failed


def parse_records(records) -> Tuple[List[Tuple[str, UsageMetricMessage]], Set[str]]:
    """The valid messages of a batch as (record id, message), and the ids of the records that are not
    valid messages. A malformed body is reported without its content."""
    messages: List[Tuple[str, UsageMetricMessage]] = []
    failed: Set[str] = set()
    for record in records or []:
        record_id = record.get("messageId", "") if isinstance(record, dict) else ""
        try:
            body = json.loads(record["body"])
            messages.append((record_id, UsageMetricMessage.parse_obj(body)))
        except Exception as error:
            logger.warning(f"Usage metrics record {record_id} is not a valid message ({type(error).__name__})")
            failed.add(record_id)
    return messages, failed


def dedupe_events(messages: List[Tuple[str, UsageMetricMessage]]):
    """The batch's (record id, event) pairs with each event id kept once, in arrival order."""
    seen: Set[str] = set()
    events = []
    for record_id, message in messages:
        for usage_event in message.events:
            if usage_event.eventId in seen:
                continue
            seen.add(usage_event.eventId)
            events.append((record_id, usage_event))
    return events


def clamp_event_time(when: str, now: Optional[datetime] = None) -> str:
    """The event time, or the clock's time when the event claims to be more than
    `MAX_FUTURE_SKEW_SECONDS` ahead of it."""
    current = now or datetime.now(timezone.utc)
    latest = format_event_time(current + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS))
    return format_event_time(current) if when > latest else when


def build_plan(events, entities: Iterable[str], exclude_records: FrozenSet[str] = frozenset(),
               now: Optional[datetime] = None) -> Dict[Key, KeyUpdate]:
    """Sum events per table key for the given entity tiers (`asset`, `database`, `file`). Events of an
    excluded record contribute nothing."""
    wanted = set(entities)
    plan: Dict[Key, KeyUpdate] = {}

    def update_for(key: Key) -> KeyUpdate:
        entry = plan.get(key)
        if entry is None:
            entry = plan[key] = KeyUpdate()
        return entry

    for record_id, usage_event in events:
        if record_id in exclude_records:
            continue
        metric = get_metric(usage_event.metricId)
        rollup_only = (usage_event.metricId == FAVORITE_METRIC_ID and usage_event.variant == ROLLUP_VARIANT)
        if metric is None or (metric.producer != PRODUCER_QUEUE and not rollup_only):
            logger.info("Usage metrics event skipped: unknown or unqueued metric id")
            continue
        when = clamp_event_time(usage_event.time, now)
        paths = (usage_event.filePaths or [])[:MAX_FILE_ROWS_PER_EVENT]
        # `fileCount` is the action's true file total (the first message of an action carries it).
        # Without it the list length counts, except on a continuation chunk (delta 0), whose files
        # the first message's total already includes.
        if usage_event.fileCount is not None:
            files_delivered = usage_event.fileCount
        else:
            files_delivered = len(usage_event.filePaths or []) if usage_event.delta > 0 else 0

        level_keys = []
        # The favorites roll-up event touches the database row only: the asset's count is written in the
        # favorites transaction itself.
        if ENTITY_ASSET in wanted and metric.carries(ENTITY_ASSET) and not rollup_only:
            level_keys.append((ENTITY_ASSET, asset_key(usage_event.databaseId, usage_event.assetId)))
        if ENTITY_DATABASE in wanted and metric.carries(ENTITY_DATABASE):
            level_keys.append((ENTITY_DATABASE, database_key(usage_event.databaseId)))
        for entity, key in level_keys:
            entry = update_for(key)
            entry.add(metric.count_attr, usage_event.delta, record_id)
            for extra in metric.extra_counters:
                if entity in extra.entities:
                    entry.add(metric.extra_attr(extra), files_delivered, record_id)
            if metric.has_last_at and usage_event.delta > 0:
                entry.set_last(metric.metric_id, when, usage_event.userId, metric.last_at_attr,
                               metric.last_by_attr, record_id)
            if metric.first_at_attr and usage_event.delta > 0 and entity in (ENTITY_ASSET, ENTITY_DATABASE):
                entry.set_first(metric.first_at_attr, when, record_id)

        if ENTITY_FILE in wanted and metric.file_rows and metric.carries(ENTITY_FILE):
            for path in paths:
                entry = update_for(file_key(usage_event.databaseId, usage_event.assetId, path))
                entry.add(metric.count_attr, 1, record_id)
                if metric.has_last_at:
                    entry.set_last(metric.metric_id, when, usage_event.userId, metric.last_at_attr,
                                   metric.last_by_attr, record_id)
    return plan


class _OutOfTime(Exception):
    pass


class _Moved(Exception):
    """The file row of a key is a redirect marker: the file moved to `target_sk` (same partition)."""

    def __init__(self, target_sk: str):
        super().__init__("moved")
        self.target_sk = target_sk


# A file row is written only while it is not a redirect marker (a moved file's old path).
NOT_MOVED = f"attribute_not_exists({MOVED_TO_ATTRIBUTE})"


def _moved_target(error: Exception) -> Optional[str]:
    """The `movedTo` of the row a failed conditional write found (the write asked for the old item back),
    or None when the row is not a marker."""
    if not isinstance(error, ClientError):
        return None
    attribute = (error.response.get("Item") or {}).get(MOVED_TO_ATTRIBUTE)
    value = attribute.get("S") if isinstance(attribute, dict) else None
    return value if isinstance(value, str) and value else None


def _is_condition_failure(error: Exception) -> bool:
    return isinstance(error, ClientError) and \
        error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _update_counters(pk: str, sk: str, counters: Dict[str, int], extra_attempts: int,
                     last: Optional[Dict[str, Tuple[str, str, str, Optional[str]]]] = None,
                     first: Optional[Dict[str, str]] = None, guard_moved: bool = False):
    """One `UpdateItem` with the counters' ADD. With `last` it also carries the SET of each metric's
    last-time and last-actor attributes, guarded by a condition that every one of them is absent or
    older than the batch's newest event. A failed condition writes nothing (not even the ADD) and
    raises `ConditionalCheckFailedException` to the caller; it is never retried here. With `guard_moved` (a
    file row) the write also requires the row not to be a redirect marker; a marker raises `_Moved`."""
    names = {}
    values = {}
    parts = []
    for index, (attribute, amount) in enumerate(counters.items()):
        names[f"#c{index}"] = attribute
        values[f":c{index}"] = {"N": str(amount)}
        parts.append(f"#c{index} :c{index}")
    expression = "ADD " + ", ".join(parts)
    kwargs = {}
    sets = []
    for index, (attribute, when) in enumerate((first or {}).items()):
        names[f"#fa{index}"] = attribute
        values[f":fa{index}"] = {"S": when}
        sets.append(f"#fa{index} = if_not_exists(#fa{index}, :fa{index})")
    if last:
        conditions = []
        for index, (when, user_id, at_attr, by_attr) in enumerate(last.values()):
            names[f"#at{index}"] = at_attr
            values[f":t{index}"] = {"S": when}
            sets.append(f"#at{index} = :t{index}")
            conditions.append(f"(attribute_not_exists(#at{index}) OR #at{index} < :t{index})")
            if by_attr:
                names[f"#by{index}"] = by_attr
                values[f":u{index}"] = {"S": user_id}
                sets.append(f"#by{index} = :u{index}")
        kwargs["ConditionExpression"] = " AND ".join(conditions)
    if sets:
        expression = "SET " + ", ".join(sets) + " " + expression
    if guard_moved:
        kwargs["ConditionExpression"] = " AND ".join([NOT_MOVED] + (conditions if last else []))
        kwargs["ReturnValuesOnConditionCheckFailure"] = "ALL_OLD"
    attempt = 0
    while True:
        try:
            dynamodb.update_item(
                TableName=usage_metrics_table_name,
                Key={"pk": {"S": pk}, "sk": {"S": sk}},
                UpdateExpression=expression,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                **kwargs,
            )
            return
        except Exception as error:
            if guard_moved and _is_condition_failure(error) and _moved_target(error):
                raise _Moved(_moved_target(error)) from error
            if _is_condition_failure(error) or attempt >= extra_attempts:
                raise
            time.sleep(DATABASE_RETRY_SLEEP_SECONDS * (2 ** attempt))
            attempt += 1


def _floor_at_zero(pk: str, sk: str, counters: Dict[str, int]) -> None:
    """A counter that received a negative amount (the favorite roll-up of a removed favorite) is never left
    below zero: a roll-up that reaches a row which does not hold the favorites it removes (a database
    created again with a deleted one's id, whose old assets are removed later) would otherwise make the
    total negative. The clamp is a conditional SET to zero, applied only to a counter that is below zero,
    so a concurrent increment is never overwritten. Best effort: a failure is logged and the row is left
    for the reconcile tool."""
    for attribute, amount in counters.items():
        if amount >= 0:
            continue
        try:
            dynamodb.update_item(
                TableName=usage_metrics_table_name,
                Key={"pk": {"S": pk}, "sk": {"S": sk}},
                UpdateExpression="SET #c = :zero",
                ConditionExpression="#c < :zero",
                ExpressionAttributeNames={"#c": attribute},
                ExpressionAttributeValues={":zero": {"N": "0"}},
            )
        except Exception as error:
            if not _is_condition_failure(error):
                logger.warning(f"Usage metrics counter floor failed ({type(error).__name__})")


def write_key(key: Key, entry: KeyUpdate, deadline: float, extra_attempts: int = 0) -> Dict[str, int]:
    """Write one key; a file row that is a redirect marker (the file moved) sends the same update to the
    row it names, following a chain of moves up to `MAX_REDIRECT_HOPS` (more are logged and dropped, the
    reconcile tool repairs). A marker is found by the failed write itself, so a normal key costs no
    extra call; the redirected write is the only extra call. See `_write_key_once`."""
    pk, sk = key
    hops = 0
    while True:
        try:
            result = _write_key_once((pk, sk), entry, deadline, extra_attempts)
            result["redirects"] = hops
            return result
        except _Moved as moved:
            hops += 1
            if hops > MAX_REDIRECT_HOPS:
                logger.warning("Usage metrics file row redirect chain too long; the count is dropped")
                return {"writes": 0, "lastSkipped": 0, "redirects": hops}
            sk = moved.target_sk


def _write_key_once(key: Key, entry: KeyUpdate, deadline: float, extra_attempts: int = 0) -> Dict[str, int]:
    """Write one key. Raises `_Moved` when the key is a file row that is a redirect marker and nothing was
    written. The usual case is ONE `UpdateItem`: the counters' ADD and the last-actor SET
    together, guarded by "every last-time is absent or older". When that condition fails (a late
    batch) nothing was written, so the counters are applied alone with a plain ADD and each metric's
    last-actor attributes are then tried on their own, conditionally, so one metric whose stored time
    is newer cannot hold back another. The counter write raises on failure; a failed last-actor write
    is logged and ignored, because the counters are applied and failing the record would count them
    again."""
    if time.monotonic() > deadline:
        raise _OutOfTime()
    pk, sk = key
    guard = is_file_row_key(pk, sk)
    writes = 0
    skipped_last = 0
    remaining_last = dict(entry.last)
    if entry.counters:
        applied_with_last = False
        if remaining_last:
            try:
                _update_counters(pk, sk, entry.counters, extra_attempts, remaining_last, entry.first, guard)
                applied_with_last = True
            except Exception as error:
                if not _is_condition_failure(error):
                    raise
        if applied_with_last:
            remaining_last = {}
        else:
            _update_counters(pk, sk, entry.counters, extra_attempts, None, entry.first, guard)
        writes += 1
        _floor_at_zero(pk, sk, entry.counters)
    for _metric_id, (when, user_id, at_attr, by_attr) in remaining_last.items():
        names = {"#at": at_attr}
        values = {":t": {"S": when}}
        assignment = "SET #at = :t"
        if by_attr:
            names["#by"] = by_attr
            values[":u"] = {"S": user_id}
            assignment += ", #by = :u"
        try:
            dynamodb.update_item(
                TableName=usage_metrics_table_name,
                Key={"pk": {"S": pk}, "sk": {"S": sk}},
                UpdateExpression=assignment,
                ConditionExpression=("attribute_not_exists(#at) OR #at < :t" if not guard else
                                     f"{NOT_MOVED} AND (attribute_not_exists(#at) OR #at < :t)"),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            writes += 1
        except ClientError as error:
            skipped_last += 1
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                logger.warning("Usage metrics last-actor write failed (ClientError)")
        except Exception as error:
            skipped_last += 1
            logger.warning(f"Usage metrics last-actor write failed ({type(error).__name__})")
    return {"writes": writes, "lastSkipped": skipped_last}


def apply_plan(plan: Dict[Key, KeyUpdate], deadline: float,
               extra_attempts: int = 0) -> Tuple[Set[str], Dict[str, int]]:
    """Write every key of a plan. Returns the record ids that touched a failed key, and totals."""
    failed_records: Set[str] = set()
    totals = {"keys": len(plan), "writes": 0, "lastSkipped": 0, "failedKeys": 0, "redirects": 0}
    if not plan:
        return failed_records, totals

    def run(item):
        key, entry = item
        try:
            return key, entry, write_key(key, entry, deadline, extra_attempts), None
        except Exception as error:
            return key, entry, None, error

    with ThreadPoolExecutor(max_workers=WRITE_WORKERS) as pool:
        for _key, entry, result, error in pool.map(run, plan.items()):
            if error is None:
                totals["writes"] += result["writes"]
                totals["lastSkipped"] += result["lastSkipped"]
                totals["redirects"] += result.get("redirects", 0)
            else:
                totals["failedKeys"] += 1
                failed_records |= entry.records
                if not isinstance(error, _OutOfTime):
                    logger.warning(f"Usage metrics key write failed ({type(error).__name__})")
    return failed_records, totals


def _deadline(context) -> float:
    try:
        remaining = context.get_remaining_time_in_millis() / 1000
    except Exception:
        remaining = 60
    return time.monotonic() + max(1, remaining - DEADLINE_MARGIN_SECONDS)


@audited_handler
def lambda_handler(event, context):
    """Sum one SQS batch and write it. Returns `batchItemFailures` for the records to redeliver."""
    records = event.get("Records", []) if isinstance(event, dict) else []
    records, file_op_records = split_file_ops(records)
    messages, failed = parse_records(records)
    events = dedupe_events(messages)
    deadline = _deadline(context)

    asset_failed, asset_totals = apply_plan(build_plan(events, [ENTITY_ASSET]), deadline)
    database_failed, database_totals = apply_plan(
        build_plan(events, [ENTITY_DATABASE], frozenset(asset_failed)),
        deadline + DATABASE_TIER_GRACE_SECONDS, DATABASE_EXTRA_ATTEMPTS)
    failed |= asset_failed | database_failed
    # File rows last, for the records whose counters were applied; a lost file row fails nothing.
    _file_failed, file_totals = apply_plan(
        build_plan(events, [ENTITY_FILE], frozenset(asset_failed | database_failed)), deadline)

    # Folder-wide file row updates last: the counters of the batch's events come first.
    failed |= process_file_ops(file_op_records, deadline)

    logger.info(
        f"Usage metrics batch: records={len(records)} "
        f"assetKeys={asset_totals['keys']} databaseKeys={database_totals['keys']} fileKeys={file_totals['keys']} "
        f"writes={asset_totals['writes'] + database_totals['writes'] + file_totals['writes']} "
        f"lastSkipped={asset_totals['lastSkipped'] + database_totals['lastSkipped'] + file_totals['lastSkipped']} "
        f"failedKeys={asset_totals['failedKeys'] + database_totals['failedKeys']} "
        f"lostFileKeys={file_totals['failedKeys']} fileRedirects={file_totals['redirects']} failedRecords={len(failed)}"
    )
    return {"batchItemFailures": [{"itemIdentifier": record_id} for record_id in sorted(failed) if record_id]}
