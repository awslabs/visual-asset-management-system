# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch rate limits for file-upload trigger launches, and the delay arithmetic of a deferred launch.

A workflow may set `systemConfig.launchRate`:

    {"perAssetPerMinute": 10, "perWorkflowPerMinute": 120}

Each field is a whole number from 1 to MAX_LAUNCH_RATE; an absent, null or 0 field is unlimited, and a
workflow without the block is unlimited (today's behaviour). The dispatcher asks `LaunchRateLimiter` for a
launch just before it invokes executeWorkflow; a launch over a limit is deferred (re-sent to the dispatch
queue with a growing, jittered delay, at most MAX_RATE_DEFERS times) and then moved to the dispatch
dead-letter queue with a reason, never dropped.

Counters live in WorkflowExecutionLocksStorageTable, the table the concurrency locks and a system
launcher's slot rows already use: a TTL'd key-value table with conditional writes, so no new table, key or
grant family is needed. A counter row is keyed

    {workflowDatabaseId}:{workflowId}|launchRate|workflow|{minute}
    {workflowDatabaseId}:{workflowId}|launchRate|asset|{databaseId}:{assetId}|{minute}

where `minute` is the UTC minute since the epoch. A row carries no holder, so it never appears in the
holder index, and its `expiresAt` (the table's TTL attribute) is a few minutes after its window.

A limit counts launches per calendar minute: the counter is raised with one conditional UpdateItem
(`attribute_not_exists(launchCount) OR launchCount < :cap`), so concurrent dispatchers cannot take more
than the cap in a minute. Two neighbouring minutes can each hold the cap, so a rolling 60 seconds may see
up to twice the cap around a minute boundary.

A count is spent when a launch is admitted, before the launch is attempted. An attempt that then launches
nothing (a lock refusal, a full execution queue that defers the launch, an error answer) keeps its count, and a
deferred launch takes a new count on its next attempt. The limit is an approximation that errs towards fewer
launches per minute, never more.
"""

import random
import time
from decimal import Decimal
from typing import Any, Callable, Dict, NamedTuple, Optional

from botocore.exceptions import ClientError

from customLogging.logger import safeLogger

logger = safeLogger()

LAUNCH_RATE_KEY = "launchRate"
PER_ASSET_FIELD = "perAssetPerMinute"
PER_WORKFLOW_FIELD = "perWorkflowPerMinute"
LAUNCH_RATE_FIELDS = (PER_ASSET_FIELD, PER_WORKFLOW_FIELD)
# Upper bound of a configured rate. Far above what a deployment launches in a minute, and small enough
# that a typo (a 1 followed by many zeros) is refused rather than read as "unlimited in practice".
MAX_LAUNCH_RATE = 6000

LOCK_KEY_ATTRIBUTE = "lockKey"
SCOPE_ATTRIBUTE = "lockScope"
COUNT_ATTRIBUTE = "launchCount"
EXPIRES_AT_ATTRIBUTE = "expiresAt"
LAUNCH_RATE_SCOPE = "launchRate"
# A counter row outlives its window by this long, then DynamoDB's TTL removes it.
COUNTER_TTL_SECONDS = 300

# Deferral. A launch over a limit waits RATE_DEFER_BASE_SECONDS, doubling each time up to the 900 s SQS
# DelaySeconds ceiling, each wait cut by up to half at random so deferred launches do not return together.
RATE_DEFER_BASE_SECONDS = 15
RATE_DEFER_MAX_SECONDS = 900
RATE_DEFER_JITTER_FLOOR = 0.5
# Defers before a launch goes to the dead-letter queue: about an hour of waiting at the schedule above.
MAX_RATE_DEFERS = 10
RATE_DEFER_LIMIT_REASON = "launchRateDeferLimit"


class LaunchRate(NamedTuple):
    """The limits of one workflow; None for a field means unlimited."""
    per_asset: Optional[int]
    per_workflow: Optional[int]

    @property
    def limited(self) -> bool:
        return self.per_asset is not None or self.per_workflow is not None


UNLIMITED = LaunchRate(None, None)


def _as_int(value: Any) -> Optional[int]:
    """`value` as an int when it is a whole number: an int, or a finite `Decimal` with no fractional part
    (the boto3 DynamoDB resource returns every stored number as a `Decimal`, so a value read from the
    workflow row is one). None for a bool, a fractional or non-finite Decimal, and anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    return None


def _whole_number(value: Any) -> Optional[int]:
    """A positive whole number as an int, or None for absent, null, 0, a bool or anything else."""
    number = _as_int(value)
    return number if number is not None and number >= 1 else None


def parse_launch_rate(system_config: Optional[Dict[str, Any]]) -> LaunchRate:
    """The workflow's limits from its stored `systemConfig`. A missing, malformed or all-empty block is
    unlimited: a stored value is validated on save, so a bad one read here means "no limit", not an
    error that stops a launch."""
    block = (system_config or {}).get(LAUNCH_RATE_KEY)
    if not isinstance(block, dict):
        return UNLIMITED
    return LaunchRate(_whole_number(block.get(PER_ASSET_FIELD)), _whole_number(block.get(PER_WORKFLOW_FIELD)))


def validate_launch_rate(system_config: Any) -> None:
    """Raise ValueError when `systemConfig.launchRate` is supplied and malformed: an object whose only keys
    are the two fields, each null/absent/0 (unlimited) or a whole number up to MAX_LAUNCH_RATE."""
    if not isinstance(system_config, dict) or LAUNCH_RATE_KEY not in system_config:
        return
    block = system_config[LAUNCH_RATE_KEY]
    if block is None:
        return
    if not isinstance(block, dict):
        raise ValueError("systemConfig.launchRate must be an object")
    unknown = sorted(set(block) - set(LAUNCH_RATE_FIELDS))
    if unknown:
        raise ValueError(
            f"systemConfig.launchRate allows only {', '.join(LAUNCH_RATE_FIELDS)}")
    for field in LAUNCH_RATE_FIELDS:
        value = block.get(field)
        if value is None:
            continue
        number = _as_int(value)
        if number is None:
            raise ValueError(f"systemConfig.launchRate.{field} must be a whole number")
        if number < 0 or number > MAX_LAUNCH_RATE:
            raise ValueError(
                f"systemConfig.launchRate.{field} must be between 0 (unlimited) and {MAX_LAUNCH_RATE}")


def defer_delay_seconds(defer_count: int, rng: Callable[[], float] = random.random) -> int:
    """Seconds a launch deferred `defer_count` times already waits before its next try: the base doubled
    per earlier defer, capped, then cut by a random share of up to half. Always 1 to RATE_DEFER_MAX_SECONDS."""
    exponent = max(0, min(int(defer_count), 20))
    ceiling = min(RATE_DEFER_MAX_SECONDS, RATE_DEFER_BASE_SECONDS * (2 ** exponent))
    scaled = ceiling * (RATE_DEFER_JITTER_FLOOR + (1.0 - RATE_DEFER_JITTER_FLOOR) * rng())
    return max(1, min(RATE_DEFER_MAX_SECONDS, int(scaled)))


class RateDecision(NamedTuple):
    allowed: bool
    # The limit that refused the launch ("asset" or "workflow"); "" when allowed.
    scope: str = ""


ALLOWED = RateDecision(True)


def workflow_counter_key(workflow_key: str, minute: int) -> str:
    return f"{workflow_key}|{LAUNCH_RATE_KEY}|workflow|{minute}"


def asset_counter_key(workflow_key: str, asset_key: str, minute: int) -> str:
    return f"{workflow_key}|{LAUNCH_RATE_KEY}|asset|{asset_key}|{minute}"


class LaunchRateLimiter:
    """Takes launches against the per-minute counters. `table` is a boto3 DynamoDB Table resource (or any
    object with `update_item`); `now` returns epoch seconds."""

    def __init__(self, table, now: Callable[[], float] = time.time):
        self._table = table
        self._now = now

    def _take(self, key: str, cap: int, minute: int) -> bool:
        """Raise one counter if it is below `cap`; False when it is at the cap."""
        try:
            self._table.update_item(
                Key={LOCK_KEY_ATTRIBUTE: key},
                UpdateExpression=f"ADD {COUNT_ATTRIBUTE} :one SET {SCOPE_ATTRIBUTE} = :scope, "
                                 f"{EXPIRES_AT_ATTRIBUTE} = :expires",
                ConditionExpression=f"attribute_not_exists({COUNT_ATTRIBUTE}) OR {COUNT_ATTRIBUTE} < :cap",
                ExpressionAttributeValues={
                    ":one": 1, ":cap": cap, ":scope": LAUNCH_RATE_SCOPE,
                    ":expires": (minute + 1) * 60 + COUNTER_TTL_SECONDS,
                })
            return True
        except ClientError as e:
            if (e.response.get("Error") or {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def _give_back(self, key: str, minute: int) -> None:
        """Return one count taken for a launch that a second limit then refused. Best effort: a failed
        give-back leaves the counter one too high for the rest of its minute."""
        try:
            self._table.update_item(
                Key={LOCK_KEY_ATTRIBUTE: key},
                UpdateExpression=f"ADD {COUNT_ATTRIBUTE} :minusOne",
                ExpressionAttributeValues={":minusOne": -1})
        except Exception as e:
            logger.warning(f"Could not give back a launch-rate count for minute {minute}: {e}")

    def acquire(self, workflow_key: str, asset_key: str, rate: LaunchRate) -> RateDecision:
        """Whether one launch of `workflow_key` for `asset_key` fits the limits this minute. With no limit
        set it touches nothing. The asset counter is taken first, then the workflow counter; a refusal
        by the second returns the first's count. Raises on a DynamoDB error other than the cap being
        reached: the caller decides what an unreadable limit means (the dispatcher launches)."""
        if not rate.limited:
            return ALLOWED
        minute = int(self._now() // 60)
        asset_taken = None
        if rate.per_asset is not None:
            key = asset_counter_key(workflow_key, asset_key, minute)
            if not self._take(key, rate.per_asset, minute):
                return RateDecision(False, "asset")
            asset_taken = key
        if rate.per_workflow is not None:
            if not self._take(workflow_counter_key(workflow_key, minute), rate.per_workflow, minute):
                if asset_taken:
                    self._give_back(asset_taken, minute)
                return RateDecision(False, "workflow")
        return ALLOWED
