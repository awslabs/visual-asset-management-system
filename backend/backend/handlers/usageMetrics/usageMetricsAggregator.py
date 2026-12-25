#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Usage metrics aggregator (SQS-invoked, the usage metrics queue `UsageMetricsQueue`).

A producer sends one message per action (`common/usageMetrics.py`). This handler receives a batch
(a batch size up to 1,000 messages and a batching window, set on the event source mapping), sums the
events per table key and writes each key once:

  1. One atomic `UpdateItem ... ADD` per key for all counters of the batch (no read-modify-write).
     Asset and database roll-ups come from the same events in the same pass, so the hot database row
     takes one write per batch, not one per event.
  2. One conditional `UpdateItem ... SET` per key and metric for the last-time and last-actor
     attributes: it applies only when the stored time is absent or older than the batch's newest
     event of that key, so an older batch cannot move "last" backwards. A failed condition is the
     normal outcome of a late batch and is ignored.

Delivery is at least once. A duplicate event id inside one batch is dropped before summing. A
duplicate across batches, or a retry after a partly applied batch, counts again: the counters are
usage statistics, not billing records. A key whose write fails fails every record that touched it
(`batchItemFailures`), so SQS redelivers those records and, past the queue's receive limit, keeps
them in the dead-letter queue. A record that is not a valid message is reported the same way. An
event with a metric id this version does not know is logged and skipped without a retry.

The user id in an event is a label for the last-actor attribute; this handler makes no access decision
from it and never reads another table.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Set, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from common.resourceNames import ResourceKeys, get_table_name
from common.usageMetrics import asset_key, database_key, file_key
from common.usageMetricsRegistry import (
    ENTITY_ASSET,
    ENTITY_DATABASE,
    ENTITY_FILE,
    PRODUCER_QUEUE,
    get_metric,
)
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger
from models.usageMetrics import UsageMetricMessage

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.client("dynamodb", config=retry_config)
usage_metrics_table_name = get_table_name(ResourceKeys.USAGE_METRICS_STORAGE_TABLE)
logger = safeLogger(service_name="UsageMetricsAggregator")

# Parallel writers inside one invocation. The boto3 client is thread safe.
WRITE_WORKERS = max(1, int(os.environ.get("USAGE_METRICS_WRITE_WORKERS", "8") or 8))
# File rows one event may write (the producer's cap, enforced again here).
MAX_FILE_ROWS_PER_EVENT = max(0, int(os.environ.get("USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION", "1000") or 1000))
# Seconds left in the invocation below which no further key is started; its records are redelivered.
DEADLINE_MARGIN_SECONDS = 10

Key = Tuple[str, str]


class KeyUpdate:
    """Everything one batch writes to one table key."""

    __slots__ = ("counters", "last", "records")

    def __init__(self):
        self.counters: Dict[str, int] = {}
        # metric id -> (time, user id, last-at attribute, last-by attribute or None)
        self.last: Dict[str, Tuple[str, str, str, Optional[str]]] = {}
        self.records: Set[str] = set()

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


def build_plan(messages: List[Tuple[str, UsageMetricMessage]]) -> Dict[Key, KeyUpdate]:
    """Sum a batch's events per table key. Duplicate event ids are counted once."""
    plan: Dict[Key, KeyUpdate] = {}
    seen: Set[str] = set()

    def update_for(key: Key) -> KeyUpdate:
        entry = plan.get(key)
        if entry is None:
            entry = plan[key] = KeyUpdate()
        return entry

    for record_id, message in messages:
        for usage_event in message.events:
            if usage_event.eventId in seen:
                continue
            seen.add(usage_event.eventId)
            metric = get_metric(usage_event.metricId)
            if metric is None or metric.producer != PRODUCER_QUEUE:
                logger.info(f"Usage metrics usage_event skipped: unknown or unqueued metric id {usage_event.metricId[:16]}")
                continue
            paths = (usage_event.filePaths or [])[:MAX_FILE_ROWS_PER_EVENT]
            # `fileCount` is the action's true file total (the first message of an action carries it).
            # Without it the list length counts, except on a continuation chunk (delta 0), whose files
            # the first message's total already includes.
            if usage_event.fileCount is not None:
                files_delivered = usage_event.fileCount
            else:
                files_delivered = len(usage_event.filePaths or []) if usage_event.delta > 0 else 0

            level_keys = []
            if metric.carries(ENTITY_ASSET):
                level_keys.append((ENTITY_ASSET, asset_key(usage_event.databaseId, usage_event.assetId)))
            if metric.carries(ENTITY_DATABASE):
                level_keys.append((ENTITY_DATABASE, database_key(usage_event.databaseId)))
            for entity, key in level_keys:
                entry = update_for(key)
                entry.add(metric.count_attr, usage_event.delta, record_id)
                for extra in metric.extra_counters:
                    if entity in extra.entities:
                        entry.add(metric.extra_attr(extra), files_delivered, record_id)
                if metric.has_last_at and usage_event.delta > 0:
                    entry.set_last(metric.metric_id, usage_event.time, usage_event.userId, metric.last_at_attr,
                                   metric.last_by_attr, record_id)

            if metric.file_rows and metric.carries(ENTITY_FILE):
                for path in paths:
                    entry = update_for(file_key(usage_event.databaseId, usage_event.assetId, path))
                    entry.add(metric.count_attr, 1, record_id)
                    if metric.has_last_at:
                        entry.set_last(metric.metric_id, usage_event.time, usage_event.userId, metric.last_at_attr,
                                       metric.last_by_attr, record_id)
    return plan


class _OutOfTime(Exception):
    pass


def write_key(key: Key, entry: KeyUpdate, deadline: float) -> Dict[str, int]:
    """Write one key: the counters in one ADD, then each metric's last-actor attributes conditionally.
    Returns the number of writes made. Raises on a failure other than a lost conditional write."""
    if time.monotonic() > deadline:
        raise _OutOfTime()
    pk, sk = key
    writes = 0
    skipped_last = 0
    if entry.counters:
        names = {}
        values = {}
        parts = []
        for index, (attribute, amount) in enumerate(entry.counters.items()):
            names[f"#c{index}"] = attribute
            values[f":c{index}"] = {"N": str(amount)}
            parts.append(f"#c{index} :c{index}")
        dynamodb.update_item(
            TableName=usage_metrics_table_name,
            Key={"pk": {"S": pk}, "sk": {"S": sk}},
            UpdateExpression="ADD " + ", ".join(parts),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        writes += 1
    for _metric_id, (when, user_id, at_attr, by_attr) in entry.last.items():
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
                ConditionExpression="attribute_not_exists(#at) OR #at < :t",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            writes += 1
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            skipped_last += 1
    return {"writes": writes, "lastSkipped": skipped_last}


def apply_plan(plan: Dict[Key, KeyUpdate], deadline: float) -> Tuple[Set[str], Dict[str, int]]:
    """Write every key of a plan. Returns the record ids that touched a failed key, and totals."""
    failed_records: Set[str] = set()
    totals = {"keys": len(plan), "writes": 0, "lastSkipped": 0, "failedKeys": 0}
    if not plan:
        return failed_records, totals

    def run(item):
        key, entry = item
        try:
            return key, entry, write_key(key, entry, deadline), None
        except Exception as error:
            return key, entry, None, error

    with ThreadPoolExecutor(max_workers=WRITE_WORKERS) as pool:
        for _key, entry, result, error in pool.map(run, plan.items()):
            if error is None:
                totals["writes"] += result["writes"]
                totals["lastSkipped"] += result["lastSkipped"]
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
    messages, failed = parse_records(records)
    plan = build_plan(messages)
    failed_by_key, totals = apply_plan(plan, _deadline(context))
    failed |= failed_by_key
    logger.info(
        f"Usage metrics batch: records={len(records)} keys={totals['keys']} writes={totals['writes']} "
        f"lastSkipped={totals['lastSkipped']} failedKeys={totals['failedKeys']} failedRecords={len(failed)}"
    )
    return {"batchItemFailures": [{"itemIdentifier": record_id} for record_id in sorted(failed) if record_id]}
