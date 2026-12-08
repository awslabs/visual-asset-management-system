#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Give each asset whose notification topic name collides with another asset's its own topic.

Earlier releases named an asset's Amazon SNS topic from the database ID and the asset ID in a way that two
different pairs could both produce, and without anything that tells deployments in one account and Region
apart. The current naming (``common/snsTopicNames.py`` in the backend source) makes every (deployment,
database, asset) triple its own name. New topics already use it. This utility moves the assets that still
hold a colliding topic onto topics named the same way.

An asset needs work when the topic name at the end of its stored ARN is not its new name and the topic is
held by more than one asset, or carries the earlier-format name of another asset. The decision is made per
asset row on every run, so a run that was limited with ``--limit`` or that ended an asset in ``error`` is
finished by running it again. For each such asset:

1. the asset's own topic is created (``CreateTopic`` is idempotent);
2. the addresses the asset's own subscription row names are resolved the way the subscription handler does
   (the user's profile email, then the Amazon Cognito email when ``--user-pool-id`` is given, then the user
   ID when it is an email address), and each of them that holds a subscription on the old topic, confirmed
   or pending, is subscribed to the asset's own topic. Amazon SNS sends each of them a new confirmation
   email;
3. last, ``snsTopic`` is written on the asset's row (and on its archived row, held under the database ID
   plus ``#deleted``) with a condition that it still holds the old ARN. A row that changed since the scan
   is reported ``skipped-stale`` and left alone. The write comes last, so a failure never leaves an asset
   pointing at a topic with no subscribers.

An asset with no subscription row is left on its topic and reported ``skipped-no-subscription-row``: the
row is what names the addresses to move. Run the utility after the ``commentSubscriptionKeys`` step of the
v2.6 to v2.7 migration, which writes the subscription rows this utility reads; it refuses to run while the
earlier subscription table still holds rows and the current one is empty.

It never deletes a topic and never unsubscribes anyone. The old topic stays, with its subscribers; an
operator can delete it once the report shows every asset ``separated``. A dry run, the default, reads and
reports and writes nothing. An asset already on its own topic is not listed, so a run after a complete
``--execute`` run changes nothing.

The report is JSON Lines, one object per asset. The exit status is non-zero when any asset ended ``error``.
"""

import argparse
import hashlib
import json
import logging
import os
import re
import sys
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

try:
    from ssm_resource_lookup import ResourceParamKeys, SsmResourceLookup
except ImportError:  # imported as a package member
    from .ssm_resource_lookup import ResourceParamKeys, SsmResourceLookup

logger = logging.getLogger(__name__)

DEFAULT_BACKEND_PATH = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "backend", "backend")
)
DELETED_SUFFIX = "#deleted"
SUBSCRIPTION_EVENT_NAME = "Asset Version Change"
SUBSCRIPTION_ENTITY_NAME = "Asset"
_RETRY = Config(retries={"max_attempts": 8, "mode": "adaptive"})

OUTCOME_SEPARATED = "separated"
OUTCOME_WOULD_SEPARATE = "wouldSeparate"
OUTCOME_STALE = "skipped-stale"
OUTCOME_NO_ROW = "skipped-no-subscription-row"
OUTCOME_ERROR = "error"


def load_topic_names(backend_path: str):
    """The backend's topic naming module, imported from the backend source."""
    if backend_path not in sys.path:
        sys.path.insert(0, backend_path)
    from common import snsTopicNames  # noqa: E402
    return snsTopicNames


def _scan_all(table, **kwargs) -> Iterable[Dict[str, Any]]:
    while True:
        response = table.scan(**kwargs)
        yield from response.get("Items", [])
        if "LastEvaluatedKey" not in response:
            return
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _logical_pair(row: Dict[str, Any]) -> Tuple[str, str]:
    database_id = row["databaseId"]
    if database_id.endswith(DELETED_SUFFIX):
        database_id = database_id[: -len(DELETED_SUFFIX)]
    return database_id, row["assetId"]


_NEW_FORMAT_SUFFIX = re.compile(r"-[0-9a-f]{20}$")
_DISALLOWED = re.compile(r"[^a-zA-Z0-9_-]")


def _topic_name(topic_arn: str) -> str:
    return topic_arn.rsplit(":", 1)[-1]


def earlier_format_names(database_id: str, asset_id: str) -> set:
    """The names earlier releases gave the topic of (database ID, asset ID): the plain join, and the join
    with the first 16 hex characters of the asset ID's SHA-256, shortened to 256 characters."""
    plain = f"AssetTopic{database_id}-{asset_id}"
    segment = f"{_DISALLOWED.sub('-', asset_id)}-{hashlib.sha256(asset_id.encode('utf-8')).hexdigest()[:16]}"
    suffix = segment[-17:]
    hashed = (f"AssetTopic{database_id}-" + segment[:-17])[:256 - 17] + suffix
    return {plain, hashed}


def find_candidates(asset_table, topic_names, marker: str) -> Dict[str, Dict[Tuple[str, str], List[Dict[str, Any]]]]:
    """{topic ARN: {(databaseId, assetId): [asset rows]}} for each asset that still needs its own topic.

    The decision is per asset: the name at the end of its stored ARN is not its new name, and either the
    topic is held by more than one asset or the name is an earlier-format name of another asset. A live row
    and the archived row of the same asset are one pair. Archived rows are read."""
    by_topic: Dict[str, Dict[Tuple[str, str], List[Dict[str, Any]]]] = {}
    pairs = set()
    for row in _scan_all(asset_table, ProjectionExpression="databaseId, assetId, snsTopic"):
        pair = _logical_pair(row)
        pairs.add(pair)
        topic = row.get("snsTopic")
        if topic:
            by_topic.setdefault(topic, {}).setdefault(pair, []).append(row)

    owners: Dict[str, set] = {}
    for pair in pairs:
        for name in earlier_format_names(*pair):
            owners.setdefault(name, set()).add(pair)

    candidates: Dict[str, Dict[Tuple[str, str], List[Dict[str, Any]]]] = {}
    for topic, held in by_topic.items():
        name = _topic_name(topic)
        if not name.startswith("AssetTopic") or _NEW_FORMAT_SUFFIX.search(name):
            continue
        for pair, rows in held.items():
            if name == topic_names.asset_sns_topic_name(pair[0], pair[1], marker):
                continue
            if len(held) > 1 or (owners.get(name, set()) - {pair}):
                candidates.setdefault(topic, {})[pair] = rows
    return candidates


def subscriptions_migrated(subscription_table, earlier_subscription_table) -> bool:
    """False when the earlier subscription table holds rows and the current one holds none: the
    ``commentSubscriptionKeys`` migration step has not copied them yet."""
    def has_rows(table) -> bool:
        return bool(table.scan(Limit=1).get("Items"))
    return has_rows(subscription_table) or not has_rows(earlier_subscription_table)


def make_email_resolver(user_table, cognito_client=None, user_pool_id: str = "") -> Callable[[str], Optional[str]]:
    """Resolve a subscriber's user ID to an email address as the subscription handler does."""
    def resolve(user_id: str) -> Optional[str]:
        item = user_table.get_item(Key={"userId": user_id}).get("Item") or {}
        email = item.get("email")
        if not email and cognito_client is not None and user_pool_id:
            try:
                user = cognito_client.admin_get_user(UserPoolId=user_pool_id, Username=user_id)
                for attribute in user.get("UserAttributes", []):
                    if attribute.get("Name") == "email":
                        email = attribute.get("Value")
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "UserNotFoundException":
                    raise
        if not email and "@" in user_id:
            email = user_id
        return email or None
    return resolve


def _subscribers_of(subscription_table, database_id: str, asset_id: str) -> Optional[List[str]]:
    """The user IDs of the asset's subscription row, or None when the asset has no row."""
    item = subscription_table.get_item(Key={
        "eventName": SUBSCRIPTION_EVENT_NAME,
        "entityName:databaseId:entityId": f"{SUBSCRIPTION_ENTITY_NAME}:{database_id}:{asset_id}",
    }).get("Item")
    if item is None:
        return None
    return list(item.get("subscribers") or [])


def _legacy_subscription_endpoints(sns, topic_arn: str) -> Dict[str, str]:
    """{lower-cased email endpoint: subscription ARN or 'PendingConfirmation'} on a topic."""
    endpoints: Dict[str, str] = {}
    for page in sns.get_paginator("list_subscriptions_by_topic").paginate(TopicArn=topic_arn):
        for subscription in page.get("Subscriptions", []):
            if subscription.get("Protocol") == "email":
                endpoints[subscription["Endpoint"].lower()] = subscription["SubscriptionArn"]
    return endpoints


def separate_pair(*, asset_table, subscription_table, sns, resolve_email, topic_names, marker: str,
                  legacy_arn: str, legacy_endpoints: Dict[str, str], database_id: str, asset_id: str,
                  rows: List[Dict[str, Any]], execute: bool) -> Dict[str, Any]:
    """Give one pair its own topic. Returns the report record."""
    new_name = topic_names.asset_sns_topic_name(database_id, asset_id, marker)
    record: Dict[str, Any] = {
        "databaseId": database_id, "assetId": asset_id, "legacyTopicArn": legacy_arn, "newTopicName": new_name,
        "rows": len(rows),
    }
    subscribers = _subscribers_of(subscription_table, database_id, asset_id)
    if subscribers is None:
        record["outcome"] = OUTCOME_NO_ROW
        return record
    addresses, unresolved = [], 0
    for user_id in subscribers:
        email = resolve_email(user_id)
        if email:
            addresses.append(email)
        else:
            unresolved += 1
    carry = sorted({a for a in addresses if a.lower() in legacy_endpoints}, key=str.lower)
    record["subscribersCarried"] = len(carry)
    record["subscribersUnresolved"] = unresolved
    if not execute:
        record["outcome"] = OUTCOME_WOULD_SEPARATE
        return record

    new_arn = sns.create_topic(Name=new_name)["TopicArn"]
    record["newTopicArn"] = new_arn
    for address in carry:
        sns.subscribe(TopicArn=new_arn, Protocol="email", Endpoint=address)

    written = 0
    for row in rows:
        try:
            asset_table.update_item(
                Key={"databaseId": row["databaseId"], "assetId": row["assetId"]},
                UpdateExpression="SET snsTopic = :new",
                ConditionExpression="snsTopic = :old",
                ExpressionAttributeValues={":new": new_arn, ":old": legacy_arn},
            )
            written += 1
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
    record["rowsWritten"] = written
    record["outcome"] = OUTCOME_SEPARATED if written == len(rows) else OUTCOME_STALE
    return record


def run(*, asset_table, subscription_table, sns, resolve_email, topic_names, marker: str, execute: bool,
        limit: Optional[int] = None, report: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, int]:
    """Scan, then give every asset that needs it its own topic. Returns outcome counts."""
    counts: Dict[str, int] = {}
    shared = find_candidates(asset_table, topic_names, marker)
    logger.info(f"{sum(len(p) for p in shared.values())} asset(s) on a colliding topic found")
    processed = 0
    for legacy_arn, pairs in sorted(shared.items()):
        legacy_endpoints = _legacy_subscription_endpoints(sns, legacy_arn)
        for (database_id, asset_id), rows in sorted(pairs.items()):
            if limit is not None and processed >= limit:
                return counts
            try:
                record = separate_pair(
                    asset_table=asset_table, subscription_table=subscription_table, sns=sns,
                    resolve_email=resolve_email, topic_names=topic_names, marker=marker, legacy_arn=legacy_arn,
                    legacy_endpoints=legacy_endpoints, database_id=database_id, asset_id=asset_id, rows=rows,
                    execute=execute)
            except Exception as e:  # one pair's failure never stops the others
                logger.exception("Pair failed")
                record = {"databaseId": database_id, "assetId": asset_id, "legacyTopicArn": legacy_arn,
                          "outcome": OUTCOME_ERROR, "error": f"{type(e).__name__}: {e}"}
            counts[record["outcome"]] = counts.get(record["outcome"], 0) + 1
            if record["outcome"] != OUTCOME_NO_ROW:
                processed += 1  # --limit counts the assets attempted, not the ones left as they are
            if report:
                report(record)
    return counts


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Give each asset whose notification topic name collides its own topic (dry run unless --execute).")
    parser.add_argument("--resource-param-prefix", required=True,
                        help="The core stack output ResourceNamesSSMParamPrefixOutput; it also names the deployment.")
    parser.add_argument("--deployment-marker", default=None,
                        help="Override the deployment marker (defaults to the resource parameter prefix; use the "
                             "deployment's VAMS_RESOURCE_PARAM_PREFIX value if it differs).")
    parser.add_argument("--user-pool-id", default="",
                        help="Amazon Cognito user pool ID, to read the email of a subscriber with no profile.")
    parser.add_argument("--execute", action="store_true", help="Apply the changes (default: dry run).")
    parser.add_argument("--report", default=None, help="Write the JSON Lines report to this file.")
    parser.add_argument("--limit", type=int, default=None, help="Attempt at most this many assets (assets left as they are, with no subscription row, are not counted).")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--region", default=None)
    parser.add_argument("--backend-path", default=DEFAULT_BACKEND_PATH)
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")

    topic_names = load_topic_names(args.backend_path)
    marker = topic_names.deployment_marker(args.deployment_marker or args.resource_param_prefix)

    session_kwargs = {k: v for k, v in (("profile_name", args.profile), ("region_name", args.region)) if v}
    session = boto3.Session(**session_kwargs)
    lookup = SsmResourceLookup(args.resource_param_prefix, args.profile, args.region)
    dynamodb = session.resource("dynamodb", config=_RETRY)
    asset_table = dynamodb.Table(lookup.resolve(ResourceParamKeys.ASSET_STORAGE_TABLE))
    subscription_table = dynamodb.Table(lookup.resolve(ResourceParamKeys.SUBSCRIPTIONS_STORAGE_TABLE))
    user_table = dynamodb.Table(lookup.resolve(ResourceParamKeys.USER_STORAGE_TABLE))
    try:
        earlier_subscriptions = dynamodb.Table(lookup.resolve(ResourceParamKeys.LEGACY_SUBSCRIPTIONS_STORAGE_TABLE_V1))
    except KeyError:
        earlier_subscriptions = None
    if earlier_subscriptions is not None and not subscriptions_migrated(subscription_table, earlier_subscriptions):
        logger.error("The subscription rows have not been migrated to the current keys: run the commentSubscriptionKeys "
                     "step of the v2.6 to v2.7 migration first.")
        return 2
    cognito = session.client("cognito-idp", config=_RETRY) if args.user_pool_id else None
    resolve_email = make_email_resolver(user_table, cognito, args.user_pool_id)

    report_file = open(args.report, "w", encoding="utf-8") if args.report else None

    def report(record: Dict[str, Any]) -> None:
        line = json.dumps(record, sort_keys=True)
        if report_file:
            report_file.write(line + "\n")
        else:
            print(line)

    logger.info(f"Mode: {'EXECUTE' if args.execute else 'DRY RUN (nothing is written)'}")
    try:
        counts = run(asset_table=asset_table, subscription_table=subscription_table,
                     sns=session.client("sns", config=_RETRY), resolve_email=resolve_email,
                     topic_names=topic_names, marker=marker, execute=args.execute, limit=args.limit, report=report)
    finally:
        if report_file:
            report_file.close()
    logger.info(f"Summary: {json.dumps(counts, sort_keys=True)}")
    return 1 if counts.get(OUTCOME_ERROR) else 0


if __name__ == "__main__":
    sys.exit(main())
