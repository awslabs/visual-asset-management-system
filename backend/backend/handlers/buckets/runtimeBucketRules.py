#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Keep the EventBridge rules of the run-time ingest in step with the registrations added at run time.

A bucket registered at run time reports its object changes to Amazon EventBridge. The deployment owns a
fixed set of rules on the default event bus (spec 8): in each Region that serves run-time buckets, pairs of
rules (`Object Created`, `Object Deleted`), each pattern listing at most RULE_BUCKET_LIMIT bucket names. This
function rebuilds every pattern from the S3 asset buckets table: the buckets of the run-time rows that are
`pending` (so the validation probe's event arrives), `active` or `disabled` (so a file written while a
registration is disabled reaches bucket sync, which drops it and counts it under the reason `disabled`, rather
than leaving no trace). Deleted (retired) and adopted rows (configuration rows) are left out. A rule is written (`DescribeRule`, then `PutRule` with the settings it
had) only when its pattern changed; a rule with no bucket lists SENTINEL_BUCKET_NAME, a name no bucket can
have. The rules are the deployment's: this function never creates or deletes one, and receives their names
from its environment.

Invoked asynchronously after every status change of a run-time registration (the bucket routes), at the end
of a deploy that adopted one (the table populator), and hourly. Runs are serialized (reserved concurrency 1
on the function), so two rebuilds never interleave; each reads the table again, so the last one wins. A
request carries its request time (`requestedAt`, `common.runtimeBucketEvents.request_rules_reconcile`); one
made before the start of the last rebuild the warm function completed is skipped (`_served_already`), so a
burst of status changes costs a few rebuilds, not one per change. The
hourly run (an EventBridge `Scheduled Event`, or `{"checkNotifications": true}`) also reports each active
run-time row whose bucket no longer sends events to EventBridge (`GetBucketNotificationConfiguration` with
`ExpectedBucketOwner`): a log line and a count, no write. This function reaches a run-time bucket only
through the generated bucket policy's `VamsRulesInspect` statement, which names this function's role by its
ARN (no identity grant on any bucket, no access tag, no object read), so a refused read (`AccessDenied`) is
its own outcome: counted as `notificationUnreadable` and logged as a bucket policy that does not admit the
deployment, never reported as a missing EventBridge setting.

Environment:
- `RUNTIME_BUCKET_RULES`: JSON object with the inputs the rule names are built from and the Regions that
  hold rules: `{"ruleNameBase": "<name>-<baseStackName>", "pairs": <rule pairs per Region>,
  "regions": ["<deployment Region>", "<other Region>", ...]}`. `rule_groups` rebuilds every rule name with
  `rule_name`, the twin of the CDK's `runtimeBucketRuleName` (infra/lib/helper/runtimeBucketRules.ts; both
  are pinned against one list of names), so the variable does not grow with the number of rules.
- `DEPLOYMENT_ACCOUNT_ID`: the bucket owner every S3 call names.
- the S3 asset buckets table name (common.resourceNames).
"""

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.config import Config
from botocore.exceptions import ClientError

from common.bucketRegistrations import (
    REGISTRATION_SOURCE_FIELD,
    SOURCE_RUNTIME,
    STATE_ACTIVE,
    STATE_DISABLED,
    STATE_PENDING,
    is_retired,
    registration_source,
    registration_state,
)
from common.resourceNames import ResourceKeys, get_table_name
from common.runtimeBucketEvents import RULES_REQUESTED_AT_FIELD
from common.s3EventBridge import DETAIL_TYPE_OBJECT_CREATED, DETAIL_TYPE_OBJECT_DELETED, EVENTBRIDGE_S3_SOURCE
from common.vamsObjectTags import emit_bucket_sync_count
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger

logger = safeLogger(service_name="RuntimeBucketRules")
retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)
_events_clients: Dict[str, Any] = {}
_s3_clients: Dict[str, Any] = {}

# The event pattern limit is 2,048 characters (Amazon EventBridge quotas); 25 names of the longest legal
# bucket name (63 characters) fit with room to spare (tests/handlers/buckets/test_runtimeBucketRules.py).
RULE_BUCKET_LIMIT = 25
EVENT_PATTERN_MAX_CHARS = 2048
# Upper case is never part of a bucket name, so no bucket can have this one.
SENTINEL_BUCKET_NAME = "VAMS-NO-RUNTIME-BUCKET"
DETAIL_TYPES = {"created": DETAIL_TYPE_OBJECT_CREATED, "deleted": DETAIL_TYPE_OBJECT_DELETED}
LISTED_STATES = (STATE_PENDING, STATE_ACTIVE, STATE_DISABLED)

METRIC = "RuntimeBucketRules"
REASON_RULE_UPDATED = "ruleUpdated"
REASON_RULE_MISSING = "ruleMissing"
REASON_RULE_FAILED = "ruleWriteFailed"
REASON_OVER_CAPACITY = "overCapacity"
REASON_REGION_NOT_SERVED = "regionNotServed"
REASON_EVENTS_OFF = "eventBridgeOff"
REASON_NOTIFICATION_UNREADABLE = "notificationUnreadable"
# Error codes of a request the bucket policy refused.
ACCESS_DENIED_CODES = ("AccessDenied", "AccessDeniedException", "403")

# Rebuild requests are coalesced: the start time (epoch milliseconds) of the last rebuild this function
# completed with every rule written, kept for the warm function (runs are serialized by reserved concurrency
# 1, so a burst of requests reaches one warm instance one after the other). A request made before that start,
# less the clock margin, is skipped. A new instance has none and rebuilds once; the hourly run always rebuilds.
REBUILD_CLOCK_MARGIN_MS = 2000
_last_completed_rebuild: Dict[str, Optional[int]] = {"startedAt": None}

# An AWS Region name, the shape models/buckets.py REGION_PATTERN accepts.
_REGION = re.compile(r"^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$")
RULE_NAME_MAX = 64
_RULE_NAME = re.compile(r"^[\.\-_A-Za-z0-9]{1,64}$")
# The kind words of the rule names (both seven characters, so the names of one pair have one length).
RULE_KIND_WORDS = {"created": "Created", "deleted": "Deleted"}
# maxBuckets is at most 250 (infra RUNTIME_BUCKETS_MAX_LIMIT), so at most 10 pairs of RULE_BUCKET_LIMIT.
MAX_RULE_PAIRS = 10


class RulesConfigurationError(Exception):
    """RUNTIME_BUCKET_RULES is missing or not the documented shape."""


def rule_name(rule_name_base: str, kind: str, index: int) -> str:
    """The name of rule pair `index` of one kind (`created` or `deleted`): `<base>-rtBucketsCreated-<i>`; a
    name past RULE_NAME_MAX characters keeps a hash of the base in its place. The twin of the CDK's
    `runtimeBucketRuleNameFromBase`."""
    suffix = f"-rtBuckets{RULE_KIND_WORDS[kind]}-{index}"
    base = rule_name_base
    if len(base) + len(suffix) > RULE_NAME_MAX:
        digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:8]
        base = f"{base[:RULE_NAME_MAX - len(suffix) - len(digest) - 1]}-{digest}"
    return f"{base}{suffix}"


def rule_groups(environ=None) -> List[Dict[str, Any]]:
    """The rule groups RUNTIME_BUCKET_RULES stands for, rebuilt and checked: the deployment Region's group
    (listing the buckets of every Region) first, then one per other Region (listing its own), each with
    `pairs` names of each kind. Raises RulesConfigurationError."""
    environ = os.environ if environ is None else environ
    try:
        value = json.loads(environ.get("RUNTIME_BUCKET_RULES") or "")
    except ValueError:
        raise RulesConfigurationError("RUNTIME_BUCKET_RULES is not JSON")
    if not isinstance(value, dict):
        raise RulesConfigurationError("RUNTIME_BUCKET_RULES is not an object")
    base, pairs, regions = value.get("ruleNameBase"), value.get("pairs"), value.get("regions")
    if not isinstance(base, str) or not base:
        raise RulesConfigurationError("RUNTIME_BUCKET_RULES names no rule name base")
    if isinstance(pairs, bool) or not isinstance(pairs, int) or not 1 <= pairs <= MAX_RULE_PAIRS:
        raise RulesConfigurationError(f"RUNTIME_BUCKET_RULES needs 1 to {MAX_RULE_PAIRS} rule pairs")
    if not isinstance(regions, list) or not regions or not all(
            isinstance(r, str) and _REGION.match(r) for r in regions) or len(set(regions)) != len(regions):
        raise RulesConfigurationError("RUNTIME_BUCKET_RULES names no valid list of Regions")
    names = {kind: [rule_name(base, kind, index) for index in range(pairs)] for kind in RULE_KIND_WORDS}
    if not all(_RULE_NAME.match(name) for kind in names for name in names[kind]):
        raise RulesConfigurationError("RUNTIME_BUCKET_RULES gives rule names that are not valid")
    deployment_region, others = regions[0], regions[1:]
    return [{"region": region, "bucketRegions": list(bucket_regions),
             "created": list(names["created"]), "deleted": list(names["deleted"])}
            for region, bucket_regions in [(deployment_region, regions)] + [(r, [r]) for r in others]]


def event_pattern(detail_type: str, bucket_names: List[str]) -> Dict[str, Any]:
    """The pattern of one rule: Amazon S3 events of one type for the listed buckets (the sentinel when
    none)."""
    return {"source": [EVENTBRIDGE_S3_SOURCE], "detail-type": [detail_type],
            "detail": {"bucket": {"name": sorted(bucket_names) or [SENTINEL_BUCKET_NAME]}}}


def pattern_text(pattern: Dict[str, Any]) -> str:
    """The pattern as sent: compact JSON with sorted keys. Raises ValueError past the pattern limit."""
    text = json.dumps(pattern, separators=(",", ":"), sort_keys=True)
    if len(text) > EVENT_PATTERN_MAX_CHARS:
        raise ValueError(f"an event pattern of {len(text)} characters is over the {EVENT_PATTERN_MAX_CHARS} limit")
    return text


def _same_pattern(current: Any, wanted: Dict[str, Any]) -> bool:
    try:
        current = json.loads(current) if isinstance(current, str) else None
    except ValueError:
        return False
    if not isinstance(current, dict):
        return False
    names = (((current.get("detail") or {}).get("bucket") or {}).get("name"))
    if isinstance(names, list):
        current = {**current, "detail": {**current["detail"],
                                         "bucket": {**current["detail"]["bucket"], "name": sorted(names)}}}
    return current == wanted


def _events_client(region: str):
    client = _events_clients.get(region)
    if client is None:
        client = boto3.client("events", region_name=region, config=retry_config)
        _events_clients[region] = client
    return client


def _s3_client(region: str):
    client = _s3_clients.get(region)
    if client is None:
        client = boto3.client("s3", region_name=region, config=retry_config)
        _s3_clients[region] = client
    return client


def runtime_rows() -> List[Dict[str, Any]]:
    """Every run-time row of the S3 asset buckets table (a paged, strongly consistent scan, so a rebuild sees
    every change written before it started; the table holds one row per registration)."""
    table = dynamodb.Table(get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE))
    kwargs = {"FilterExpression": Attr(REGISTRATION_SOURCE_FIELD).eq(SOURCE_RUNTIME), "ConsistentRead": True}
    rows: List[Dict[str, Any]] = []
    while True:
        response = table.scan(**kwargs)
        rows.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return rows
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def listed_buckets(rows: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """The bucket names the patterns list, by the bucket's Region: run-time rows that are pending, active or
    disabled (LISTED_STATES)."""
    by_region: Dict[str, set] = {}
    for row in rows:
        if registration_source(row) != SOURCE_RUNTIME or is_retired(row):
            continue
        if registration_state(row) not in LISTED_STATES:
            continue
        name, region = row.get("bucketName"), row.get("bucketRegion")
        if isinstance(name, str) and name and isinstance(region, str) and region:
            by_region.setdefault(region, set()).add(name)
    return {region: sorted(names) for region, names in by_region.items()}


def wanted_patterns(groups: List[Dict[str, Any]], buckets: Dict[str, List[str]]) -> Tuple[List[Tuple[str, str, Dict]], Dict[str, int]]:
    """Every rule's wanted pattern as (rules' Region, rule name, pattern), and counts of what could not be
    placed: buckets over a group's capacity, buckets of a Region no group serves."""
    problems: Dict[str, int] = {}
    served = {region for group in groups for region in group["bucketRegions"]}
    for region, names in buckets.items():
        if region not in served:
            problems[REASON_REGION_NOT_SERVED] = problems.get(REASON_REGION_NOT_SERVED, 0) + len(names)
            logger.error(f"{len(names)} run-time bucket(s) in Region {region} are in no rule group; "
                         "their events are not received")
    wanted = []
    for group in groups:
        names = sorted({name for region in group["bucketRegions"] for name in buckets.get(region, [])})
        capacity = len(group["created"]) * RULE_BUCKET_LIMIT
        if len(names) > capacity:
            problems[REASON_OVER_CAPACITY] = problems.get(REASON_OVER_CAPACITY, 0) + len(names) - capacity
            logger.error(f"Rule group {group['region']} holds {capacity} bucket names and {len(names)} are "
                         "registered; the rest are not listed")
            names = names[:capacity]
        for index in range(len(group["created"])):
            chunk = names[index * RULE_BUCKET_LIMIT:(index + 1) * RULE_BUCKET_LIMIT]
            for kind in ("created", "deleted"):
                wanted.append((group["region"], group[kind][index], event_pattern(DETAIL_TYPES[kind], chunk)))
    return wanted, problems


def apply_pattern(region: str, rule_name: str, pattern: Dict[str, Any]) -> str:
    """Write one rule's pattern when it changed, keeping the rule's other settings. Returns 'unchanged',
    'updated', REASON_RULE_MISSING or REASON_RULE_FAILED."""
    client = _events_client(region)
    try:
        current = client.describe_rule(Name=rule_name)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            logger.error(f"Rule {rule_name} in {region} does not exist; deploy again to restore it")
            return REASON_RULE_MISSING
        logger.error(f"Rule {rule_name} in {region} could not be read: {type(error).__name__}")
        return REASON_RULE_FAILED
    if _same_pattern(current.get("EventPattern"), pattern):
        return "unchanged"
    put = {"Name": rule_name, "EventPattern": pattern_text(pattern), "State": current.get("State") or "ENABLED",
           "EventBusName": current.get("EventBusName") or "default"}
    for field in ("Description", "RoleArn"):
        if current.get(field):
            put[field] = current[field]
    try:
        client.put_rule(**put)
    except ClientError as error:
        logger.error(f"Rule {rule_name} in {region} could not be written: {type(error).__name__}")
        return REASON_RULE_FAILED
    return "updated"


def buckets_without_events(rows: List[Dict[str, Any]], account_id: str) -> Tuple[List[str], int]:
    """The ids of the active run-time rows whose bucket has no EventBridge setting, and how many buckets
    could not be read. One read per bucket name."""
    off, unreadable, seen = [], 0, {}
    for row in rows:
        if registration_source(row) != SOURCE_RUNTIME or registration_state(row) != STATE_ACTIVE:
            continue
        name, region = row.get("bucketName"), row.get("bucketRegion")
        if not isinstance(name, str) or not isinstance(region, str):
            continue
        if name not in seen:
            try:
                configuration = _s3_client(region).get_bucket_notification_configuration(
                    Bucket=name, ExpectedBucketOwner=account_id)
                seen[name] = "EventBridgeConfiguration" in configuration
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code in ACCESS_DENIED_CODES:
                    # This function reaches a run-time bucket only through the bucket policy's
                    # VamsRulesInspect statement, which names its role, so a refusal says that policy is
                    # missing or changed; it says nothing about the bucket's EventBridge setting.
                    logger.warning(f"The event settings of a run-time bucket (registration {row.get('bucketId')}) "
                                   f"cannot be read: {code}. The bucket policy does not let this deployment "
                                   "read them; apply the registration's generated bucket policy again")
                else:
                    logger.warning(f"The event settings of a run-time bucket (registration {row.get('bucketId')}) "
                                   f"could not be read: {code}")
                seen[name] = None
                unreadable += 1
        if seen[name] is False:
            off.append(str(row.get("bucketId")))
    return off, unreadable


def _requested_at(event: Any) -> Optional[int]:
    """The request time a rebuild request carries (`RULES_REQUESTED_AT_FIELD`, epoch milliseconds), or None
    (the hourly run, a manual run, or a request from an earlier version)."""
    value = event.get(RULES_REQUESTED_AT_FIELD) if isinstance(event, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _served_already(event: Any) -> bool:
    """Whether a rebuild request is older than the start of the last rebuild this function completed (with
    REBUILD_CLOCK_MARGIN_MS for the clocks of two hosts): that rebuild read the table after the request's change
    was written, so a rebuild for it would change nothing. A request without a time, and the hourly run, are
    never skipped."""
    requested = _requested_at(event)
    if requested is None or _last_completed_rebuild["startedAt"] is None or _wants_notification_check(event):
        return False
    return requested < _last_completed_rebuild["startedAt"] - REBUILD_CLOCK_MARGIN_MS


def _wants_notification_check(event: Any) -> bool:
    if not isinstance(event, dict):
        return False
    if event.get("checkNotifications") is True:
        return True
    return event.get("source") == "aws.events" and event.get("detail-type") == "Scheduled Event"


@audited_handler
def lambda_handler(event, context):
    """Rebuild the run-time ingest rules from the table; on the hourly run also report buckets whose events
    are off. The event says which run this is and, for a rebuild request, when it was requested; nothing else
    in it is read. A request older than the start of the last rebuild this function completed is skipped,
    with a log line and no table read or EventBridge call."""
    if _served_already(event):
        requested_at = _requested_at(event)
        logger.info(f"Run-time bucket rules: request of {requested_at} skipped, the rebuild started at "
                    f"{_last_completed_rebuild['startedAt']} already read the table after it")
        return {"skipped": True}
    started_at = int(time.time() * 1000)
    groups = rule_groups()
    rows = runtime_rows()
    wanted, problems = wanted_patterns(groups, listed_buckets(rows))
    outcomes: Dict[str, int] = {}
    for region, rule_name, pattern in wanted:
        outcome = apply_pattern(region, rule_name, pattern)
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    for reason, count in sorted({**problems,
                                 **{k: v for k, v in outcomes.items() if k != "unchanged"}}.items()):
        emit_bucket_sync_count(METRIC, REASON_RULE_UPDATED if reason == "updated" else reason, count=count)
    summary = {"rules": len(wanted), "updated": outcomes.get("updated", 0),
               "missing": outcomes.get(REASON_RULE_MISSING, 0), "failed": outcomes.get(REASON_RULE_FAILED, 0),
               **problems}
    if _wants_notification_check(event):
        account_id = os.environ.get("DEPLOYMENT_ACCOUNT_ID", "")
        if not account_id:
            logger.error("DEPLOYMENT_ACCOUNT_ID is not set; the bucket event settings are not checked")
        else:
            off, unreadable = buckets_without_events(rows, account_id)
            for bucket_id in off:
                logger.warning(f"Run-time registration {bucket_id} is active and its bucket no longer sends "
                               "events to EventBridge; turn on the bucket's Amazon EventBridge setting")
            if off:
                emit_bucket_sync_count(METRIC, REASON_EVENTS_OFF, count=len(off))
            if unreadable:
                emit_bucket_sync_count(METRIC, REASON_NOTIFICATION_UNREADABLE, count=unreadable)
            summary.update({"eventsOff": off, "notificationUnreadable": unreadable})
    # Only a rebuild that wrote every rule serves the requests made before it started; after a missing rule or
    # a failed write the next request rebuilds again.
    if not outcomes.get(REASON_RULE_MISSING) and not outcomes.get(REASON_RULE_FAILED):
        _last_completed_rebuild["startedAt"] = max(started_at, _last_completed_rebuild["startedAt"] or 0)
    logger.info(f"Run-time bucket rules: {json.dumps(summary, sort_keys=True)}")
    return summary
