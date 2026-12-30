#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Usage metrics reconcile tool (#3103): finds and repairs the counter drift that the live write paths accept by design.
A release prerequisite of the favorites feature: run it after the upgrade, after turning ``app.usageMetrics.enabled``
off and on again, after a failed transaction left a count off, and before a release (see the README next to this file).

Sub-commands (each is a dry run unless ``--apply`` is given; ``all`` runs the repairs in the order below):

  favorite-counts           (a) each asset row's ``favCount`` = the number of favorite rows of that asset
                            (``FavoritesByEntityIndex`` on the asset's scope key).
  user-favorites            (c) the favorites of assets that no longer exist, live or archived, are deleted (their
                            asset is gone: nothing can show or restore them), and each user's counter row
                            (``favTotal``, the cap) is made equal to the number of favorite rows the user holds.
  orphan-metrics            (d) the asset rows and file rows of assets that no longer exist, and with
                            ``--include-databases`` the database rows of databases that no longer exist.
  orphan-file-rows          (d2) the file rows of assets that still exist whose file is no longer at that path
                            (rows left by a move, rename or permanent delete from before the file operations kept
                            their rows with the file). A redirect marker a move leaves (``movedTo``, expires after 24 hours) is
                            expected while it is live and is an orphan once its ``expiresAt`` has passed (DynamoDB
                            removes it later). Needs read access to the asset buckets; a file that cannot
                            be checked is reported as unverified and never deleted. An archived file counts as
                            existing. Deleted only with ``--apply --delete-orphans``.
  database-favorite-counts  (b) each database row's ``favCount`` = the sum of its assets' ``favCount``.
  database-rollups          (e) each database row's ``ulCount`` and ``wfCount`` is raised to the sum over its assets
                            when it is lower; a higher value is history (the counts of permanently deleted assets
                            stay in the database total) and is reported as ``history-kept``, never lowered. The
                            last upload and last workflow run only move forward.
  download-rollups          (f) report only: each database row's download counters versus the sum of its assets'.
                            Downloads cannot be recomputed from any table. ``--fix-rollups`` raises a database
                            download counter that is below the sum of its assets; a higher value is history.

  index-backfill            (g) not a repair and not part of ``all``: the counters recorded before the upgrade reach the
                            search indexes. The index sync reads the metrics table's stream from its start at the
                            deployment, so a counter that is not used again stays out of the search documents (Total
                            Downloads, the ``num_um_*`` sort fields) until its document is rewritten. This step sends
                            the current row of every asset and every file (path-keyed) to the deployment's own usage
                            metrics index sync function, as the stream records it expects, so the same partial
                            update runs with the function's own access to the search domain (no data access for the
                            person running the tool). Idempotent: an update writes the row's current values, so a run
                            can be repeated or stopped and resumed. Rows go in paged invocations, paced by
                            ``--max-requests-per-second`` (rows per second here), and a failed batch is retried.
                            Needs ``lambda:ListFunctions`` and ``lambda:InvokeFunction`` on the sync function (name it
                            with ``--sync-function`` or let the tool find the one function of that handler). The
                            function exists only with OpenSearch and ``app.usageMetrics.enabled`` on.

Order when run by hand: user-favorites, orphan-metrics, orphan-file-rows, favorite-counts, database-favorite-counts,
database-rollups, download-rollups. ``all`` does exactly that.

An asset EXISTS when its row is in the asset table, live or under ``<databaseId>#deleted`` (archived). Archive and a
soft database delete remove nothing from the counters or favorites (rev 3 section 7), so neither is repaired away; the
roll-up of a database is the sum over the assets that exist, which is what the live writers maintain (they never
subtract on archive).

Safe while the system is live
    No value is overwritten. Every repair is an ADD of a delta, or a SET of a count, guarded by a condition that the
    value still equals the one the tool read just before (consistent read), so a live add or remove that lands in
    between makes the guard fail and the tool skips that item and reports ``changed-during-run`` instead of writing
    a stale number. A favorite row and the user's counter change in one transaction in the API, so a user's counter
    is checked with a consistent read of the counter first and a consistent count of the rows second: any add or
    remove between the two reads moves the counter and fails the guard. The favorites index is eventually
    consistent, so a per-asset or roll-up difference is repaired only when two readings, ``--settle-seconds``
    apart, agree. A roll-up is repaired only when two full scans agree on the asset side and the database value
    did not move; the aggregator queue must be empty (checked, ``--skip-queue-check`` to waive) so that no event is
    half applied. An item that stays unstable is reported and the next run takes it.

Memory is bounded: scans are streamed page by page; the only collections that grow are one entry per database and
the cache of recent asset lookups.
"""

import argparse
import json
import logging
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import usage_metrics_common as common
from usage_metrics_common import (
    ASSET_SORT_KEY, DATABASE_SORT_KEY, DOWNLOAD_COUNTERS, FAV_ASSET_PREFIX, FAV_COUNT, FAV_COUNTER_ATTRIBUTE,
    FAV_COUNTER_SORT_KEY, FAV_INDEX_NAME, FAV_INDEX_PK, FAV_TABLE_PK, FAV_TABLE_SK, FILE_SORT_PREFIX, ROLLUP_METRICS,
    AssetExistence, Counters, RateLimiter, Report)
from ssm_resource_lookup import ResourceParamKeys

logger = logging.getLogger("usage_metrics_reconcile")

FAV_INDEX_SK = "entityUser"
PASSES_FOR_ROLLUP = 2
REPAIR_ATTEMPTS = 5

SYNC_HANDLER = "handlers.usageMetrics.usageMetricsIndexSync.lambda_handler"
BACKFILL_BATCH = 100
BACKFILL_ATTEMPTS = 3

COMMANDS = ("favorite-counts", "user-favorites", "orphan-metrics", "orphan-file-rows", "database-favorite-counts",
            "database-rollups", "download-rollups")


class Context:
    """The handles and settings one command run uses. `hooks` lets a test run code between a read and its write."""

    def __init__(self, args: argparse.Namespace, tables: "common.Tables", limiter: RateLimiter, report: Report):
        self.args = args
        self.apply = bool(args.apply)
        self.limiter = limiter
        self.report = report
        self.client = tables.client
        self.tables = tables
        self.session = tables.session
        self.metrics_name, self.metrics = tables.metrics()
        self.assets_name, self.assets = tables.assets()
        self.file_checker: Optional[Any] = None
        self.existence = AssetExistence(self.assets_name, tables.client, limiter)
        self.settle = float(getattr(args, "settle_seconds", 1.0))
        self.sleep: Callable[[float], None] = time.sleep
        self.hooks: Dict[str, Callable[..., None]] = {}
        self.drift_found = 0

    def hook(self, name: str, **info: Any) -> None:
        function = self.hooks.get(name)
        if function:
            function(**info)

    def note_drift(self, counters: Counters, step: str, **fields: Any) -> None:
        self.drift_found += 1
        self.report.write(step=step, **fields)


class S3FileChecker:
    """Answers whether a file is still in its asset: True (a version or a delete marker exists at its key, so an
    archived file counts), False (S3 answered and holds nothing at the key), None (cannot tell: no readable asset
    location, an access error, a single-file location). Only False lets the tool delete a row."""

    def __init__(self, ctx: "Context"):
        self.ctx = ctx
        self.s3 = ctx.tables.session.client("s3")
        self._assets: Dict[Tuple[str, str], Optional[Tuple[str, str]]] = {}
        self._buckets: Dict[str, Optional[str]] = {}
        self._buckets_table = None

    def _bucket_name(self, bucket_id: str) -> Optional[str]:
        if bucket_id not in self._buckets:
            if self._buckets_table is None:
                self._buckets_table = self.ctx.tables.table(getattr(self.ctx.args, "buckets_table", None),
                                                            ResourceParamKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)[1]
            self.ctx.limiter.acquire(1)
            # The registrations table has a sort key (`bucketName:baseAssetsPrefix`), so read by partition key
            items = self._buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id), Limit=1).get("Items")
            row = items[0] if items else {}
            self._buckets[bucket_id] = row.get("bucketName")
        return self._buckets[bucket_id]

    def _location(self, database_id: str, asset_id: str, use_cache: bool) -> Optional[Tuple[str, str]]:
        pair = (database_id, asset_id)
        if use_cache and pair in self._assets:
            return self._assets[pair]
        found = None
        for stored in (database_id, database_id + common.ARCHIVED_SUFFIX):
            self.ctx.limiter.acquire(1)
            row = self.ctx.assets.get_item(Key={"databaseId": stored, "assetId": asset_id}).get("Item")
            if row:
                key = (row.get("assetLocation") or {}).get("Key")
                bucket = self._bucket_name(row.get("bucketId")) if row.get("bucketId") else None
                # Only a folder location (ending in '/') maps a listed path to a key
                if bucket and isinstance(key, str) and key.endswith("/"):
                    found = (bucket, key.lstrip("/"))
                break
        self._assets[pair] = found
        return found

    def exists(self, database_id: str, asset_id: str, path: str, use_cache: bool = True) -> Optional[bool]:
        try:
            location = self._location(database_id, asset_id, use_cache)
            if not location or not path.startswith("/"):
                return None
            bucket, prefix = location
            key = prefix + path.lstrip("/")
            self.ctx.limiter.acquire(1)
            response = self.s3.list_object_versions(Bucket=bucket, Prefix=key, MaxKeys=5)
            names = [v["Key"] for v in response.get("Versions", [])] + \
                    [m["Key"] for m in response.get("DeleteMarkers", [])]
            return key in names or (response.get("IsTruncated") and None)
        except Exception as error:
            logger.warning("orphan-file-rows: a file could not be checked (%s)", type(error).__name__)
            return None


def _metrics_key(pk: str, sk: str) -> dict:
    return {"pk": {"S": pk}, "sk": {"S": sk}}


def _guard(attribute_name: str, current: Optional[int]) -> Tuple[str, Dict[str, Any]]:
    """Condition text and values that hold while a counter still has the value that was read."""
    if current is None:
        return f"attribute_not_exists({attribute_name})", {}
    return f"{attribute_name} = :cur", {":cur": {"N": str(current)}}


def adjust_counter(ctx: Context, table_name: str, key: dict, attribute: str, current: Optional[int],
                   target: int) -> str:
    """ADD (target - current) to `attribute`, only while it still equals `current` (absent when None).
    Returns `written` or `changed` (the guard failed: something else wrote the counter since it was read)."""
    delta = target - (current or 0)
    condition, values = _guard("#a", current)
    values[":d"] = {"N": str(delta)}
    ctx.hook("before-adjust", table=table_name, key=key, attribute=attribute, delta=delta)
    ctx.limiter.acquire(1)
    try:
        ctx.client.update_item(
            TableName=table_name, Key=key, UpdateExpression="ADD #a :d", ConditionExpression=condition,
            ExpressionAttributeNames={"#a": attribute}, ExpressionAttributeValues=values)
        return "written"
    except ClientError as error:
        if common.is_conditional_failure(error):
            return "changed"
        raise


def read_counter(ctx: Context, table_name: str, key: dict, attribute: str) -> Optional[int]:
    """A counter by a consistent read; None when the row or the attribute is absent."""
    ctx.limiter.acquire(1)
    response = ctx.client.get_item(TableName=table_name, Key=key, ConsistentRead=True,
                                   ProjectionExpression="#a", ExpressionAttributeNames={"#a": attribute})
    value = response.get("Item", {}).get(attribute)
    return int(value["N"]) if value and "N" in value else None


# ---------------------------------------------------------------------------
# (a) per-asset favCount
# ---------------------------------------------------------------------------

def favorite_rows_of_asset(ctx: Context, favorites: Any, database_id: str, asset_id: str) -> int:
    """The number of asset favorites of an asset, from FavoritesByEntityIndex (eventually consistent)."""
    ctx.limiter.acquire(1)
    return common.query_count(
        favorites, IndexName=FAV_INDEX_NAME, KeyConditionExpression="#p = :s AND begins_with(#e, :a)",
        ExpressionAttributeNames={"#p": FAV_INDEX_PK, "#e": FAV_INDEX_SK},
        ExpressionAttributeValues={":s": common.asset_scope(database_id, asset_id), ":a": FAV_ASSET_PREFIX})


def favorite_counts(ctx: Context, checkpoint: Optional[common.Checkpoint]) -> Dict[str, int]:
    counters = Counters(("asset-rows-scanned", "asset-rows-ok", "asset-rows-drifted", "asset-gone-skipped",
                         "unstable-skipped", "would-fix", "fixed", "changed-during-run", "errors"))
    _, favorites = ctx.tables.favorites()

    def page(items: List[dict]) -> None:
        rows = []
        for item in items:
            pair = common.split_asset_partition(item.get("pk"))
            if pair:
                rows.append((pair, item))
        existing = ctx.existence.check([pair for pair, _ in rows])
        for pair, item in rows:
            counters.add("asset-rows-scanned")
            if not existing.get(pair):
                counters.add("asset-gone-skipped")
                continue
            try:
                _repair_asset_favorite_count(ctx, favorites, counters, pair, item)
            except Exception as error:
                counters.add("errors")
                logger.error("favorite-counts: asset %s/%s failed (%s)", pair[0], pair[1], type(error).__name__)

    common.scan_segments(ctx.metrics, ctx.args.segments, checkpoint, page, ctx.limiter,
                         FilterExpression="sk = :a", ExpressionAttributeValues={":a": ASSET_SORT_KEY},
                         ProjectionExpression="pk, sk, #f", ExpressionAttributeNames={"#f": FAV_COUNT})
    return counters.snapshot()


def _repair_asset_favorite_count(ctx: Context, favorites: Any, counters: Counters, pair: Tuple[str, str],
                                 item: dict) -> None:
    database_id, asset_id = pair
    stored = common.number(item, FAV_COUNT)
    first = favorite_rows_of_asset(ctx, favorites, database_id, asset_id)
    if first == stored:
        counters.add("asset-rows-ok")
        return
    counters.add("asset-rows-drifted")
    # The index lags the table by a moment: believe a difference only when it is read twice.
    ctx.sleep(ctx.settle)
    second = favorite_rows_of_asset(ctx, favorites, database_id, asset_id)
    key = _metrics_key(f"A#{database_id}#{asset_id}", ASSET_SORT_KEY)
    current = read_counter(ctx, ctx.metrics_name, key, FAV_COUNT)
    if second != first or (current or 0) != stored:
        counters.add("unstable-skipped")
        ctx.report.write(step="favorite-counts", event="unstable", databaseId=database_id, assetId=asset_id)
        return
    if (current or 0) == second:
        counters.add("asset-rows-ok")
        return
    ctx.note_drift(counters, "favorite-counts", event="drift", databaseId=database_id, assetId=asset_id,
                   stored=current or 0, rows=second)
    if not ctx.apply:
        counters.add("would-fix")
        return
    outcome = adjust_counter(ctx, ctx.metrics_name, key, FAV_COUNT, current, second)
    counters.add("fixed" if outcome == "written" else "changed-during-run")
    if outcome != "written":
        ctx.report.write(step="favorite-counts", event="changed-during-run", databaseId=database_id,
                         assetId=asset_id)


# ---------------------------------------------------------------------------
# (c) orphan favorites and per-user counters
# ---------------------------------------------------------------------------

def _delete_orphan_favorite(ctx: Context, table_name: str, user_id: str, sort_key: str) -> str:
    """Delete one favorite row and take 1 off the user's counter in one transaction (the counter only while it is
    at least 1). Returns `deleted`, `already-gone`. A counter at zero for a row that exists (drift) is left to the
    per-user recount."""
    row_key = {FAV_TABLE_PK: {"S": user_id}, FAV_TABLE_SK: {"S": sort_key}}
    counter_key = {FAV_TABLE_PK: {"S": user_id}, FAV_TABLE_SK: {"S": FAV_COUNTER_SORT_KEY}}
    with_counter = [
        {"Delete": {"TableName": table_name, "Key": row_key, "ConditionExpression": "attribute_exists(#f)",
                    "ExpressionAttributeNames": {"#f": FAV_TABLE_SK}}},
        {"Update": {"TableName": table_name, "Key": counter_key, "UpdateExpression": "ADD #t :minus",
                    "ConditionExpression": "#t >= :one",
                    "ExpressionAttributeNames": {"#t": FAV_COUNTER_ATTRIBUTE},
                    "ExpressionAttributeValues": {":minus": {"N": "-1"}, ":one": {"N": "1"}}}},
    ]
    for attempt in range(common.TRANSACTION_RETRIES):
        ctx.limiter.acquire(2)
        try:
            ctx.client.transact_write_items(TransactItems=with_counter)
            return "deleted"
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "")
            if code == "TransactionCanceledException":
                reasons = common.cancellation_reasons(error)
                if reasons and reasons[0] == "ConditionalCheckFailed":
                    return "already-gone"
                if len(reasons) > 1 and reasons[1] == "ConditionalCheckFailed":
                    # The counter is below 1 already: remove the row alone; the recount settles the counter.
                    try:
                        ctx.client.delete_item(TableName=table_name, Key=row_key,
                                               ConditionExpression="attribute_exists(#f)",
                                               ExpressionAttributeNames={"#f": FAV_TABLE_SK})
                        return "deleted"
                    except ClientError as inner:
                        if common.is_conditional_failure(inner):
                            return "already-gone"
                        raise
                if any(reason in ("TransactionConflict", "ThrottlingError") for reason in reasons):
                    time.sleep(min(0.05 * (2 ** attempt), 1.0))
                    continue
                raise
            if common.retryable(error):
                time.sleep(min(0.05 * (2 ** attempt), 1.0))
                continue
            raise
    raise RuntimeError("A favorite row stayed busy; run the command again")


def recount_user(ctx: Context, favorites: Any, table_name: str, user_id: str, counters: Counters) -> str:
    """Make a user's counter equal to the number of favorite rows the user holds.

    Order matters: the counter is read FIRST (consistent), the rows are counted SECOND (consistent), and the write
    is guarded by the counter still having the value read. The API changes a row and the counter in one transaction,
    so any add or remove between the two reads moves the counter and fails the guard; the tool then reads again."""
    key = {FAV_TABLE_PK: {"S": user_id}, FAV_TABLE_SK: {"S": FAV_COUNTER_SORT_KEY}}
    for _ in range(REPAIR_ATTEMPTS):
        ctx.limiter.acquire(1)
        current_row = ctx.client.get_item(TableName=table_name, Key=key, ConsistentRead=True)
        value = current_row.get("Item", {}).get(FAV_COUNTER_ATTRIBUTE)
        current = int(value["N"]) if value and "N" in value else None
        ctx.limiter.acquire(1)
        rows = common.query_count(
            favorites, KeyConditionExpression="#u = :u", FilterExpression="#f <> :meta", ConsistentRead=True,
            ExpressionAttributeNames={"#u": FAV_TABLE_PK, "#f": FAV_TABLE_SK},
            ExpressionAttributeValues={":u": user_id, ":meta": FAV_COUNTER_SORT_KEY})
        if (current is not None and current == rows) or (current is None and rows == 0):
            return "ok"
        ctx.hook("before-user-counter-write", user=user_id, current=current, rows=rows)
        ctx.note_drift(counters, "user-favorites", event="user-counter-drift", user=common.user_label(user_id),
                       stored=current or 0, rows=rows)
        if not ctx.apply:
            counters.add("user-counters-would-fix")
            return "would-fix"
        condition, values = _guard("#t", current)
        values[":d"] = {"N": str(rows - (current or 0))}
        ctx.limiter.acquire(1)
        try:
            ctx.client.update_item(TableName=table_name, Key=key, UpdateExpression="ADD #t :d",
                                   ConditionExpression=condition,
                                   ExpressionAttributeNames={"#t": FAV_COUNTER_ATTRIBUTE},
                                   ExpressionAttributeValues=values)
            counters.add("user-counters-fixed")
            return "fixed"
        except ClientError as error:
            if not common.is_conditional_failure(error):
                raise
            # A live add or remove moved the counter: read both again.
    counters.add("changed-during-run")
    return "busy"


def user_favorites(ctx: Context, checkpoint: Optional[common.Checkpoint]) -> Dict[str, int]:
    counters = Counters(("rows-scanned", "orphan-favorites", "orphan-favorites-deleted", "users-checked",
                         "user-counters-would-fix", "user-counters-fixed", "changed-during-run", "errors"))
    table_name, favorites = ctx.tables.favorites()
    local = threading.local()

    def flush() -> None:
        user = getattr(local, "user", None)
        if user is None:
            return
        scanned_rows, scanned_counter, touched = local.rows, local.counter, local.touched
        local.user = None
        # A group the scan saw complete and consistent needs no read; anything else is recounted authoritatively.
        if not touched and scanned_counter is not None and scanned_counter == scanned_rows:
            return
        if not touched and scanned_counter is None and scanned_rows == 0:
            return
        counters.add("users-checked")
        try:
            recount_user(ctx, favorites, table_name, user, counters)
        except Exception as error:
            counters.add("errors")
            logger.error("user-favorites: a user counter failed (%s)", type(error).__name__)

    def page(items: List[dict]) -> None:
        asset_rows = []
        for item in items:
            sort_key = item.get(FAV_TABLE_SK)
            if isinstance(sort_key, str) and sort_key.startswith(FAV_ASSET_PREFIX):
                database_id, asset_id = item.get("databaseId"), item.get("assetId")
                if database_id and asset_id:
                    asset_rows.append((database_id, asset_id))
        existing = ctx.existence.check(asset_rows)
        for item in items:
            user, sort_key = item.get(FAV_TABLE_PK), item.get(FAV_TABLE_SK)
            if not isinstance(user, str) or not isinstance(sort_key, str):
                continue
            if user != getattr(local, "user", None):
                flush()
                local.user, local.rows, local.counter, local.touched = user, 0, None, False
            if sort_key == FAV_COUNTER_SORT_KEY:
                local.counter = common.number(item, FAV_COUNTER_ATTRIBUTE)
                continue
            counters.add("rows-scanned")
            local.rows += 1
            database_id, asset_id = item.get("databaseId"), item.get("assetId")
            if not (sort_key.startswith(FAV_ASSET_PREFIX) and database_id and asset_id):
                continue
            if existing.get((database_id, asset_id), True):
                continue
            # Re-read without the cache right before the delete: the id may have been created again.
            if ctx.existence.check([(database_id, asset_id)], use_cache=False)[(database_id, asset_id)]:
                continue
            counters.add("orphan-favorites")
            local.touched = True
            ctx.note_drift(counters, "user-favorites", event="orphan-favorite", databaseId=database_id,
                           assetId=asset_id, user=common.user_label(user))
            if ctx.apply:
                outcome = _delete_orphan_favorite(ctx, table_name, user, sort_key)
                if outcome == "deleted":
                    counters.add("orphan-favorites-deleted")

    def segment_end() -> None:
        flush()

    common.scan_segments(favorites, ctx.args.segments, checkpoint, page, ctx.limiter,
                         on_segment_end=segment_end, ProjectionExpression="#u, #f, databaseId, assetId, #t",
                         ExpressionAttributeNames={"#u": FAV_TABLE_PK, "#f": FAV_TABLE_SK,
                                                   "#t": FAV_COUNTER_ATTRIBUTE})
    return counters.snapshot()


# ---------------------------------------------------------------------------
# (d) orphan metrics rows
# ---------------------------------------------------------------------------

def orphan_metrics(ctx: Context, checkpoint: Optional[common.Checkpoint]) -> Dict[str, int]:
    counters = Counters(("rows-scanned", "orphan-asset-rows", "orphan-file-rows", "orphan-database-rows",
                         "deleted", "recreated-skipped", "changed-during-run", "download-counts-removed", "errors"))
    include_databases = bool(getattr(ctx.args, "include_databases", False))
    databases_table = ctx.tables.databases()[1] if include_databases else None

    def database_exists(database_id: str) -> bool:
        ctx.limiter.acquire(2)
        for stored in (database_id, database_id + common.ARCHIVED_SUFFIX):
            if databases_table.get_item(Key={"databaseId": stored}, ConsistentRead=True).get("Item"):
                return True
        return False

    def delete(item: dict, recheck: Optional[Tuple[str, str]]) -> None:
        """Delete one row only if it is still exactly what was read: the row is read again (consistent), the
        asset's existence is read again without the cache, and the delete names every counter attribute: equal to
        the value read, or absent when it was absent. A live counter that appeared or moved fails the condition."""
        key = _metrics_key(item["pk"], item["sk"])
        ctx.limiter.acquire(2)
        stored = ctx.client.get_item(TableName=ctx.metrics_name, Key=key, ConsistentRead=True).get("Item")
        if not stored:
            return
        ctx.hook("orphan-before-recheck", key=key)
        if recheck is not None and ctx.existence.check([recheck], use_cache=False)[recheck]:
            counters.add("recreated-skipped")
            return
        names: Dict[str, str] = {}
        values: Dict[str, Any] = {}
        clauses: List[str] = []
        for index, attribute in enumerate(sorted(set(common.ALL_COUNTER_ATTRIBUTES) | set(stored) - {"pk", "sk"})):
            names[f"#a{index}"] = attribute
            if attribute in stored:
                values[f":v{index}"] = stored[attribute]
                clauses.append(f"#a{index} = :v{index}")
            else:
                clauses.append(f"attribute_not_exists(#a{index})")
        ctx.hook("before-orphan-delete", key=key)
        try:
            ctx.client.delete_item(TableName=ctx.metrics_name, Key=key, ConditionExpression=" AND ".join(clauses),
                                   ExpressionAttributeNames=names,
                                   **({"ExpressionAttributeValues": values} if values else {}))
            counters.add("deleted")
        except ClientError as error:
            if not common.is_conditional_failure(error):
                raise
            counters.add("changed-during-run")
            ctx.report.write(step="orphan-metrics", event="changed-during-run", key=item["pk"])

    def page(items: List[dict]) -> None:
        pairs = []
        for item in items:
            pair = common.split_asset_partition(item.get("pk"))
            if pair:
                pairs.append(pair)
        existing = ctx.existence.check(pairs)
        for item in items:
            counters.add("rows-scanned")
            pk, sk = item.get("pk"), item.get("sk")
            try:
                pair = common.split_asset_partition(pk)
                if pair:
                    if existing.get(pair, True):
                        continue
                    if ctx.existence.check([pair], use_cache=False)[pair]:
                        continue
                    if sk == ASSET_SORT_KEY:
                        counters.add("orphan-asset-rows")
                        counters.add("download-counts-removed", common.number(item, "dlCount"))
                    elif isinstance(sk, str) and sk.startswith(FILE_SORT_PREFIX):
                        counters.add("orphan-file-rows")
                    else:
                        continue
                    ctx.note_drift(counters, "orphan-metrics", event="orphan-row", databaseId=pair[0],
                                   assetId=pair[1], kind="asset" if sk == ASSET_SORT_KEY else "file")
                    if ctx.apply:
                        delete(item, pair)
                elif include_databases and isinstance(pk, str) and pk.startswith(common.DATABASE_PARTITION_PREFIX) \
                        and sk == DATABASE_SORT_KEY:
                    database_id = pk[len(common.DATABASE_PARTITION_PREFIX):]
                    if database_exists(database_id):
                        continue
                    counters.add("orphan-database-rows")
                    ctx.note_drift(counters, "orphan-metrics", event="orphan-row", databaseId=database_id,
                                   kind="database")
                    if ctx.apply:
                        delete(item, None)
            except Exception as error:
                counters.add("errors")
                logger.error("orphan-metrics: a row failed (%s)", type(error).__name__)

    common.scan_segments(ctx.metrics, ctx.args.segments, checkpoint, page, ctx.limiter,
                         ProjectionExpression="pk, sk, dlCount")
    return counters.snapshot()


def orphan_file_rows(ctx: Context, checkpoint: Optional[common.Checkpoint]) -> Dict[str, int]:
    """(d2) File rows whose file is gone from an asset that still exists. A row is deleted only when S3 answered
    that nothing is at the key (twice, the second time without the cache) and the row still holds the counters it
    held when read."""
    counters = Counters(("rows-scanned", "orphan-file-rows", "unverified", "hashed-skipped", "deleted",
                         "changed-during-run", "download-counts-removed", "errors",
                         "redirect-markers-live", "redirect-markers-expired", "redirect-markers-deleted"))
    if ctx.file_checker is None:
        ctx.file_checker = S3FileChecker(ctx)
    checker = ctx.file_checker

    def delete(item: dict) -> None:
        key = _metrics_key(item["pk"], item["sk"])
        ctx.limiter.acquire(2)
        stored = ctx.client.get_item(TableName=ctx.metrics_name, Key=key, ConsistentRead=True).get("Item")
        if not stored:
            return
        ctx.hook("orphan-file-before-recheck", key=key)
        pair = common.split_asset_partition(item["pk"])
        path = item["sk"][len(FILE_SORT_PREFIX):]
        if checker.exists(pair[0], pair[1], path, use_cache=False) is not False:
            counters.add("unverified")
            return
        names: Dict[str, str] = {}
        values: Dict[str, Any] = {}
        clauses: List[str] = []
        for index, attribute in enumerate(sorted(set(common.ALL_COUNTER_ATTRIBUTES) | set(stored) - {"pk", "sk"})):
            names[f"#a{index}"] = attribute
            if attribute in stored:
                values[f":v{index}"] = stored[attribute]
                clauses.append(f"#a{index} = :v{index}")
            else:
                clauses.append(f"attribute_not_exists(#a{index})")
        ctx.hook("before-orphan-file-delete", key=key)
        try:
            ctx.client.delete_item(TableName=ctx.metrics_name, Key=key, ConditionExpression=" AND ".join(clauses),
                                   ExpressionAttributeNames=names,
                                   **({"ExpressionAttributeValues": values} if values else {}))
            counters.add("deleted")
        except ClientError as error:
            if not common.is_conditional_failure(error):
                raise
            counters.add("changed-during-run")
            ctx.report.write(step="orphan-file-rows", event="changed-during-run", key=item["pk"])

    def delete_expired_marker(item: dict) -> None:
        """Delete a redirect marker only while it is still the expired marker that was read."""
        try:
            ctx.limiter.acquire(1)
            ctx.client.delete_item(
                TableName=ctx.metrics_name, Key=_metrics_key(item["pk"], item["sk"]),
                ConditionExpression="attribute_exists(movedTo) AND expiresAt = :e",
                ExpressionAttributeValues={":e": {"N": str(int(item["expiresAt"]))}})
            counters.add("redirect-markers-deleted")
        except ClientError as error:
            if not common.is_conditional_failure(error):
                raise
            counters.add("changed-during-run")

    def page(items: List[dict]) -> None:
        for item in items:
            pk, sk = item.get("pk"), item.get("sk")
            pair = common.split_asset_partition(pk)
            if not pair or not (isinstance(sk, str) and sk.startswith(FILE_SORT_PREFIX)):
                continue
            counters.add("rows-scanned")
            try:
                if item.get("movedTo"):
                    # A redirect marker of a moved file holds no counters. Live: expected, the aggregator
                    # follows it. Expired: nothing refers to it any more, an orphan.
                    if common.number(item, "expiresAt") > time.time():
                        counters.add("redirect-markers-live")
                        continue
                    counters.add("redirect-markers-expired")
                    ctx.note_drift(counters, "orphan-file-rows", event="expired-redirect-marker",
                                   databaseId=pair[0], assetId=pair[1], kind="file")
                    if ctx.apply:
                        delete_expired_marker(item)
                    continue
                if sk.startswith(FILE_SORT_PREFIX + "sha256:"):
                    counters.add("hashed-skipped")  # a long path is stored as a hash: the path is unknown
                    continue
                if not ctx.existence.check([pair])[pair]:
                    continue  # the asset is gone: orphan-metrics handles it
                present = checker.exists(pair[0], pair[1], sk[len(FILE_SORT_PREFIX):])
                if present is None:
                    counters.add("unverified")
                    continue
                if present:
                    continue
                counters.add("orphan-file-rows")
                counters.add("download-counts-removed", common.number(item, "dlCount"))
                ctx.note_drift(counters, "orphan-file-rows", event="orphan-row", databaseId=pair[0],
                               assetId=pair[1], kind="file")
                if ctx.apply:
                    delete(item)
            except Exception as error:
                counters.add("errors")
                logger.error("orphan-file-rows: a row failed (%s)", type(error).__name__)

    common.scan_segments(ctx.metrics, ctx.args.segments, checkpoint, page, ctx.limiter,
                         ProjectionExpression="pk, sk, dlCount, movedTo, expiresAt")
    return counters.snapshot()


# ---------------------------------------------------------------------------
# (g) index backfill
# ---------------------------------------------------------------------------

def find_sync_function(client: Any, name: Optional[str]) -> str:
    """The usage metrics index sync function: `name` when given, else the one function with its handler."""
    if name:
        return name
    found: List[str] = []
    for page in client.get_paginator("list_functions").paginate():
        found.extend(function["FunctionName"] for function in page.get("Functions", [])
                     if function.get("Handler") == SYNC_HANDLER)
    if not found:
        raise RuntimeError("No usage metrics index sync function in this account and region. It exists only with "
                           "OpenSearch and app.usageMetrics.enabled on, so there is nothing to backfill.")
    if len(found) > 1:
        raise RuntimeError("More than one usage metrics index sync function here (" + ", ".join(sorted(found))
                           + "). Name the deployment's with --sync-function.")
    return found[0]


def stream_record(item: dict, sequence: str) -> dict:
    """A counter row as the stream record the index sync reads (a MODIFY with the new image)."""
    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    image = {name: serializer.serialize(value) for name, value in item.items()}
    return {"eventID": sequence, "eventName": "MODIFY", "eventSource": "aws:dynamodb",
            "dynamodb": {"Keys": {"pk": image["pk"], "sk": image["sk"]}, "NewImage": image,
                         "SequenceNumber": sequence, "StreamViewType": "NEW_IMAGE"}}


def indexable(item: dict) -> bool:
    """A row that has a search document: an asset row, or a file row keyed by its path (not by a path hash)."""
    pk, sk = item.get("pk"), item.get("sk")
    if not common.split_asset_partition(pk) or not isinstance(sk, str) or item.get("movedTo"):
        return False
    return sk == ASSET_SORT_KEY or (sk.startswith(FILE_SORT_PREFIX) and not sk.startswith(FILE_SORT_PREFIX + "sha256:"))


def index_backfill(ctx: Context, checkpoint: Optional[common.Checkpoint]) -> Dict[str, int]:
    """(g) Send every asset and file counter row to the deployment's usage metrics index sync function."""
    counters = Counters(("rows-scanned", "rows-to-index", "rows-sent", "rows-failed", "invocations", "errors"))
    lambda_client = ctx.session.client("lambda")
    function = find_sync_function(lambda_client, getattr(ctx.args, "sync_function", None))
    logger.info("index-backfill: sync function %s", function)
    batch_size = int(getattr(ctx.args, "invoke_batch", BACKFILL_BATCH))
    lock = threading.Lock()
    sequence = [0]

    def invoke(records: List[dict]) -> List[dict]:
        """Send records; returns the ones the function reports as failed."""
        ctx.limiter.acquire(len(records))
        counters.add("invocations")
        response = lambda_client.invoke(FunctionName=function, InvocationType="RequestResponse",
                                        Payload=json.dumps({"Records": records}).encode("utf-8"))
        payload = json.loads(response["Payload"].read() or b"{}")
        if response.get("FunctionError"):
            raise RuntimeError("the index sync function raised an error")
        failed = {entry.get("itemIdentifier") for entry in (payload or {}).get("batchItemFailures", [])}
        return [record for record in records if record["dynamodb"]["SequenceNumber"] in failed]

    def send(records: List[dict]) -> None:
        pending = records
        for attempt in range(BACKFILL_ATTEMPTS):
            try:
                pending = invoke(pending)
            except Exception as error:
                logger.error("index-backfill: an invocation failed (%s)", type(error).__name__)
                counters.add("errors")
            if not pending:
                break
            if attempt + 1 < BACKFILL_ATTEMPTS:
                ctx.sleep(1.0 * (attempt + 1))
        counters.add("rows-sent", len(records) - len(pending))
        if pending:
            counters.add("rows-failed", len(pending))
            counters.add("errors")

    local = threading.local()

    def flush() -> None:
        records = getattr(local, "records", [])
        local.records = []
        if records:
            send(records)

    def page(items: List[dict]) -> None:
        if not hasattr(local, "records"):
            local.records = []
        for item in items:
            counters.add("rows-scanned")
            if not indexable(item):
                continue
            counters.add("rows-to-index")
            if not ctx.apply:
                continue
            with lock:
                sequence[0] += 1
                number = f"backfill-{sequence[0]}"
            local.records.append(stream_record(item, number))
            if len(local.records) >= batch_size:
                flush()
        flush()

    common.scan_segments(ctx.metrics, ctx.args.segments, checkpoint, page, ctx.limiter)
    return counters.snapshot()


# ---------------------------------------------------------------------------
# (b) (e) (f) database roll-ups
# ---------------------------------------------------------------------------

class RollupState:
    """Per database: the sums over its existing assets, the newest last-actor of each metric, and the database
    row's own values. One entry per database, so memory follows the number of databases, not of rows."""

    def __init__(self, attributes: Tuple[str, ...], lasts: Dict[str, Tuple[str, Optional[str]]]):
        self.attributes = attributes
        self.lasts = lasts  # last-at attribute -> (last-by attribute or None, metric)
        self.lock = threading.Lock()
        self.sums: Dict[str, Dict[str, int]] = {}
        self.newest: Dict[str, Dict[str, Tuple[str, Optional[str]]]] = {}
        self.database_values: Dict[str, Dict[str, Optional[int]]] = {}
        self.database_lasts: Dict[str, Dict[str, Optional[str]]] = {}

    def add_asset(self, database_id: str, item: dict) -> None:
        with self.lock:
            sums = self.sums.setdefault(database_id, {name: 0 for name in self.attributes})
            for name in self.attributes:
                sums[name] += max(common.number(item, name), 0)
            newest = self.newest.setdefault(database_id, {})
            for at_attr, by_attr in self.lasts.items():
                value = item.get(at_attr)
                if isinstance(value, str) and (at_attr not in newest or value > newest[at_attr][0]):
                    newest[at_attr] = (value, item.get(by_attr) if by_attr else None)

    def add_database(self, database_id: str, item: dict) -> None:
        with self.lock:
            self.database_values[database_id] = {name: (int(item[name]) if name in item else None)
                                                 for name in self.attributes}
            self.database_lasts[database_id] = {at_attr: item.get(at_attr) for at_attr in self.lasts}

    def drifted(self) -> Dict[str, List[str]]:
        found: Dict[str, List[str]] = {}
        for database_id in set(self.sums) | set(self.database_values):
            for name in self.attributes:
                total = self.sums.get(database_id, {}).get(name, 0)
                stored = (self.database_values.get(database_id) or {}).get(name)
                if total != (stored or 0):
                    found.setdefault(database_id, []).append(name)
        return found


def scan_rollup_state(ctx: Context, attributes: Tuple[str, ...], lasts: Dict[str, Optional[str]]) -> RollupState:
    """One full scan of the asset rows and database rows. No resume: a scan writes nothing, so a stopped run
    starts it again."""
    state = RollupState(attributes, lasts)
    names = {"#sk": "sk"}
    projection = ["pk", "#sk"]
    for index, name in enumerate(list(attributes) + list(lasts) + [by for by in lasts.values() if by]):
        names[f"#n{index}"] = name
        projection.append(f"#n{index}")

    def page(items: List[dict]) -> None:
        pairs = []
        for item in items:
            if item.get("sk") == ASSET_SORT_KEY:
                pair = common.split_asset_partition(item.get("pk"))
                if pair:
                    pairs.append(pair)
        existing = ctx.existence.check(pairs, use_cache=False)
        for item in items:
            if item.get("sk") == ASSET_SORT_KEY:
                pair = common.split_asset_partition(item.get("pk"))
                if pair and existing.get(pair):
                    state.add_asset(pair[0], item)
            elif item.get("sk") == DATABASE_SORT_KEY and str(item.get("pk", "")).startswith(
                    common.DATABASE_PARTITION_PREFIX):
                state.add_database(item["pk"][len(common.DATABASE_PARTITION_PREFIX):], item)

    common.scan_segments(ctx.metrics, ctx.args.segments, None, page, ctx.limiter,
                         FilterExpression="#sk IN (:a, :d)",
                         ExpressionAttributeValues={":a": ASSET_SORT_KEY, ":d": DATABASE_SORT_KEY},
                         ProjectionExpression=", ".join(projection), ExpressionAttributeNames=names)
    return state


def check_queue_idle(ctx: Context) -> Optional[str]:
    """None when the usage metrics queue holds no message and none is in flight; otherwise why not."""
    if getattr(ctx.args, "skip_queue_check", False):
        return None
    session = ctx.tables.session
    url = getattr(ctx.args, "queue_url", None) or ctx.tables.name(None, ResourceParamKeys.USAGE_METRICS_QUEUE)
    attributes = session.client("sqs").get_queue_attributes(
        QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible",
                                      "ApproximateNumberOfMessagesDelayed"])["Attributes"]
    busy = sum(int(attributes.get(name, 0)) for name in attributes)
    if busy:
        return (f"The usage metrics queue still holds {busy} message(s) (waiting, in flight or delayed). Wait until "
                "it is empty so that no event is half applied, or give --skip-queue-check.")
    return None


def rollups(ctx: Context, step: str, metric_ids: Tuple[str, ...], extra_attributes: Tuple[str, ...] = (),
            write_allowed: bool = True, history: bool = False) -> Dict[str, int]:
    """Recompute database roll-ups from the asset rows. `write_allowed` False reports only. With `history` a
    database value above the asset sum is kept (the totals of permanently deleted assets stay in the database,
    owner ruling 2026-12-28): it is reported as `history-kept` and only a value below the sum is raised."""
    counters = Counters(("databases-checked", "databases-drifted", "unstable-skipped", "would-fix", "fixed",
                         "changed-during-run", "lowered-total", "history-kept", "errors"))
    attributes: List[str] = list(extra_attributes)
    lasts: Dict[str, Optional[str]] = {}
    for metric_id in metric_ids:
        counts, last_at, last_by = ROLLUP_METRICS[metric_id]
        attributes.extend(counts)
        if last_at:
            lasts[last_at] = last_by
    attributes_tuple = tuple(attributes)
    first = scan_rollup_state(ctx, attributes_tuple, lasts)
    counters.add("databases-checked", len(set(first.sums) | set(first.database_values)))
    drifted = first.drifted()
    if history:
        kept: Dict[str, List[str]] = {}
        for database_id, names in drifted.items():
            for name in names:
                stored = (first.database_values.get(database_id) or {}).get(name) or 0
                if first.sums.get(database_id, {}).get(name, 0) < stored:
                    counters.add("history-kept", stored - first.sums.get(database_id, {}).get(name, 0))
                    ctx.report.write(step=step, event="history-kept", databaseId=database_id, attribute=name)
                else:
                    kept.setdefault(database_id, []).append(name)
        drifted = kept
    last_gaps = {}
    for database_id, newest in first.newest.items():
        for at_attr, (moment, _user) in newest.items():
            stored = (first.database_lasts.get(database_id) or {}).get(at_attr)
            if stored is None or moment > stored:
                last_gaps.setdefault(database_id, []).append(at_attr)
    if not drifted and not last_gaps:
        return counters.snapshot()
    counters.add("databases-drifted", len(drifted))
    for database_id, names in sorted(drifted.items()):
        for name in names:
            stored = (first.database_values.get(database_id) or {}).get(name) or 0
            assets = first.sums.get(database_id, {}).get(name, 0)
            if assets < stored:
                counters.add("lowered-total", stored - assets)
            ctx.note_drift(counters, step, event="rollup-drift", databaseId=database_id, attribute=name,
                           stored=stored, assets=assets, change=assets - stored)
    if not (ctx.apply and write_allowed):
        counters.add("would-fix", sum(len(v) for v in drifted.values()))
        return counters.snapshot()
    problem = check_queue_idle(ctx)
    if problem:
        raise RuntimeError(problem)
    # Second full scan: a database is repaired only when the asset side and its own value read the same twice.
    second = scan_rollup_state(ctx, attributes_tuple, lasts)
    for database_id, names in sorted(drifted.items()):
        key = _metrics_key(f"D#{database_id}", DATABASE_SORT_KEY)
        for name in names:
            try:
                total = second.sums.get(database_id, {}).get(name, 0)
                stable = (total == first.sums.get(database_id, {}).get(name, 0)
                          and (second.database_values.get(database_id) or {}).get(name)
                          == (first.database_values.get(database_id) or {}).get(name))
                if not stable:
                    counters.add("unstable-skipped")
                    ctx.report.write(step=step, event="unstable", databaseId=database_id, attribute=name)
                    continue
                current = read_counter(ctx, ctx.metrics_name, key, name)
                if current != (second.database_values.get(database_id) or {}).get(name):
                    counters.add("changed-during-run")
                    ctx.report.write(step=step, event="changed-during-run", databaseId=database_id, attribute=name)
                    continue
                if (current or 0) == total:
                    continue
                outcome = adjust_counter(ctx, ctx.metrics_name, key, name, current, total)
                if outcome == "written":
                    counters.add("fixed")
                else:
                    counters.add("changed-during-run")
                    ctx.report.write(step=step, event="changed-during-run", databaseId=database_id, attribute=name)
            except Exception as error:
                counters.add("errors")
                logger.error("%s: database %s failed (%s)", step, database_id, type(error).__name__)
    # The last upload and last workflow run only move forward (never lowered by a recompute).
    for database_id, at_attrs in sorted(last_gaps.items()):
        for at_attr in at_attrs:
            moment, user = second.newest.get(database_id, {}).get(at_attr, (None, None))
            if not moment:
                continue
            by_attr = lasts[at_attr]
            names_map = {"#at": at_attr}
            values = {":t": {"S": moment}}
            expression = "SET #at = :t"
            if by_attr and user:
                names_map["#by"] = by_attr
                values[":u"] = {"S": user}
                expression += ", #by = :u"
            ctx.limiter.acquire(1)
            try:
                ctx.client.update_item(
                    TableName=ctx.metrics_name, Key=_metrics_key(f"D#{database_id}", DATABASE_SORT_KEY),
                    UpdateExpression=expression, ConditionExpression="attribute_not_exists(#at) OR #at < :t",
                    ExpressionAttributeNames=names_map, ExpressionAttributeValues=values)
                counters.add("fixed")
            except ClientError as error:
                if not common.is_conditional_failure(error):
                    raise
    return counters.snapshot()


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Find and repair usage metrics counter drift (#3103). A dry run unless --apply is given.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS + ("index-backfill", "all"):
        command = sub.add_parser(name, help=f"run {name}")
        common.add_common_arguments(command)
        command.add_argument("--favorites-table", dest="favorites_table", default=None,
                             help="override: the user favorites table name")
        command.add_argument("--databases-table", dest="databases_table", default=None,
                             help="override: the database table name")
        command.add_argument("--settle-seconds", dest="settle_seconds", type=float, default=1.0,
                             help="wait between two readings of the eventually consistent favorites index")
        command.add_argument("--queue-url", dest="queue_url", default=None,
                             help="override: the usage metrics queue URL checked before a roll-up repair")
        command.add_argument("--skip-queue-check", dest="skip_queue_check", action="store_true",
                             help="do not require the usage metrics queue to be empty before a roll-up repair")
        command.add_argument("--fail-on-drift", dest="fail_on_drift", action="store_true",
                             help="exit 3 when drift was found (a dry run for a pipeline or a check)")
        if name == "index-backfill":
            command.add_argument("--sync-function", dest="sync_function", default=None,
                                 help="the deployment's usage metrics index sync function (name or ARN); found by "
                                      "its handler when the account and region hold only one")
            command.add_argument("--invoke-batch", dest="invoke_batch", type=common.positive_int,
                                 default=BACKFILL_BATCH, help="rows per invocation (default 100)")
        if name in ("orphan-file-rows", "all"):
            command.add_argument("--buckets-table", dest="buckets_table", default=None,
                                 help="override: the asset bucket registrations table name (orphan-file-rows)")
        if name in ("orphan-metrics", "orphan-file-rows", "all"):
            command.add_argument("--delete-orphans", dest="delete_orphans", action="store_true",
                                 help="needed beside --apply to delete orphan rows: their download counts are "
                                      "removed for good (review the dry run first)")
            command.add_argument("--include-databases", dest="include_databases", action="store_true",
                                 help="also delete the database rows of databases that no longer exist (off by "
                                      "default: their download counts cannot be rebuilt)")
        if name in ("download-rollups", "all"):
            command.add_argument("--fix-rollups", dest="fix_rollups", action="store_true",
                                 help="sum the asset rows into the database row's download counters. Without it "
                                      "the download counters are only compared and reported.")
        command.add_argument("--allow-empty-asset-table", dest="allow_empty_asset_table", action="store_true",
                             help="allow --apply when the asset table holds no row (otherwise refused: every "
                                  "asset would look deleted)")
    return parser


def run_command(ctx: Context, name: str) -> Dict[str, int]:
    path = common.default_checkpoint_path(ctx.args, f"usageMetricsReconcile-{name}")
    fingerprint = {"command": name, "segments": ctx.args.segments, "metrics": ctx.metrics_name}
    if name in ("favorite-counts", "user-favorites", "orphan-metrics", "orphan-file-rows", "index-backfill"):
        checkpoint = common.Checkpoint(path, fingerprint, ctx.args.resume)
        function = {"favorite-counts": favorite_counts, "user-favorites": user_favorites,
                    "orphan-metrics": orphan_metrics, "orphan-file-rows": orphan_file_rows,
                    "index-backfill": index_backfill}[name]
        result = function(ctx, checkpoint)
        if not result.get("errors"):
            checkpoint.finish()
        return result
    if name == "database-favorite-counts":
        return rollups(ctx, name, ("fav",))
    if name == "database-rollups":
        return rollups(ctx, name, ("ul", "wf"), history=True)
    if name == "download-rollups":
        return rollups(ctx, name, (), DOWNLOAD_COUNTERS, write_allowed=bool(getattr(ctx.args, "fix_rollups", False)),
                       history=True)
    raise ValueError(name)


def run(args: argparse.Namespace, session: Any = None, limiter: Optional[RateLimiter] = None,
        hooks: Optional[Dict[str, Callable[..., None]]] = None, sleep: Optional[Callable[[float], None]] = None) -> int:
    common.configure_logging(args.log_level)
    session = session or common.make_session(args)
    problem = common.check_account(session, args)
    if problem:
        print(problem, file=sys.stderr)
        return common.EXIT_USAGE
    tables = common.Tables(session, args)
    limiter = limiter or RateLimiter(args.rate)
    report = Report(args.report_file)
    ctx = Context(args, tables, limiter, report)
    if hooks:
        ctx.hooks.update(hooks)
    if sleep:
        ctx.sleep = sleep
    if args.apply and args.command != "index-backfill" and not args.allow_empty_asset_table:
        _, assets = tables.assets()
        if not assets.scan(Limit=1).get("Items"):
            print("The asset table holds no row, so every asset would look deleted. Check --assets-table or "
                  "--resource-prefix, or give --allow-empty-asset-table.", file=sys.stderr)
            return common.EXIT_USAGE
    if args.apply and args.command in ("orphan-metrics", "orphan-file-rows", "all") and not args.delete_orphans:
        # The flag is only needed when there is something to delete. Look first (a read-only pass, nothing is
        # written), so a run with no orphan rows applies as documented and a run with orphans is refused whole,
        # before any step writes.
        ctx.apply = False
        found = {}
        try:
            if args.command in ("orphan-metrics", "all"):
                found = orphan_metrics(ctx, None)
            if args.command in ("orphan-file-rows", "all"):
                found_files = orphan_file_rows(ctx, None)
                found = {name: found.get(name, 0) + found_files.get(name, 0)
                         for name in set(found) | set(found_files)}
        finally:
            ctx.apply = True
        orphans = sum(found.get(name, 0) for name in ("orphan-asset-rows", "orphan-file-rows", "orphan-database-rows"))
        if found.get("errors"):
            print("The check for orphan rows failed; nothing was written. Fix the errors and run again.",
                  file=sys.stderr)
            report.close()
            return common.EXIT_ERRORS
        if orphans:
            print(f"{orphans} orphan row(s) would be deleted, and that removes the download counts of deleted assets "
                  "for good (no table can rebuild them). Nothing was written. Review the dry run "
                  "(download-counts-removed), then add --delete-orphans.", file=sys.stderr)
            report.close()
            return common.EXIT_USAGE
    order = ("user-favorites", "orphan-metrics", "orphan-file-rows", "favorite-counts", "database-favorite-counts", "database-rollups",
             "download-rollups") if args.command == "all" else (args.command,)
    errors = 0
    logger.info("%s: %s", "APPLY" if args.apply else "DRY RUN (nothing is written)", ", ".join(order))
    for name in order:
        try:
            result = run_command(ctx, name)
        except RuntimeError as error:
            print(f"{name}: {error}", file=sys.stderr)
            report.close()
            return common.EXIT_USAGE
        result = dict(result, step=name, mode="apply" if args.apply else "dry-run")
        print(json.dumps(result, sort_keys=True))
        errors += result.get("errors", 0)
    report.close()
    if errors:
        return common.EXIT_ERRORS
    if args.fail_on_drift and ctx.drift_found:
        return 3
    return common.EXIT_OK


def main(argv: Optional[list] = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
