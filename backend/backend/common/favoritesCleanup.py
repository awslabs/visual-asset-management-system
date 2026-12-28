#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Cleanup of a permanently deleted asset's usage rows and favorites (#3103).

`cleanup_asset(databaseId, assetId, deadline)` removes, for an asset that has no row left (live or
archived):

  1. every user's favorite of the asset, found through FavoritesByEntityIndex on the asset's scope key,
     a page at a time. Each removal is the same transaction as a user's remove
     (`common.favorites.remove_favorite`): the favorite row, the user's counter and the asset's `favCount`
     change together, so the per-user cap stays exact however often the cleanup is retried. The database
     roll-up is one event per page (`record_favorite_rollup`, delta minus the rows the page removed), not
     one per row;
  2. the asset's counter rows in the usage metrics table: every file row, then the asset row. The database
     row's download, upload and workflow totals are history and keep what the asset contributed (owner
     ruling 2026-12-28, the same rule as for a file delete); only its favorite count drops, through the
     roll-up of step 1, because those favorites no longer exist.

Safe to repeat: every step is conditional or idempotent, and a run that finds nothing does nothing. The cost
is bounded by the asset's own favorites and file rows, never by the deployment's size. `deadline` (a
`time.monotonic()` value) ends a run between two writes; the caller then asks for the message again within
seconds and the next run continues where the deleted rows left off (it starts from the index again, which no
longer lists the rows already removed). Progress is the rows themselves, so no cursor is stored and a
repeated run never removes or counts a row twice.

An asset created again with the same id after the cleanup starts at zero. The consumer
(`handlers/usageMetrics/favoritesCleanup.py`) cleans only an asset that has no row, live or archived, when it
reads the asset table; an id created again before that read keeps the old rows (a window of seconds).
"""

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional

from boto3.dynamodb.conditions import Key

from common.favorites import (
    dynamodb_resource,
    favorites_table,
    metrics_table_name,
    remove_favorite,
    scope_key,
)
from common.usageMetrics import asset_key, record_favorite_rollup
from customLogging.logger import safeLogger

logger = safeLogger()

INDEX_NAME = "FavoritesByEntityIndex"
QUERY_PAGE = 100
FILE_ROW_PREFIX = "F#"
# The label of the roll-up event; it names no user (the roll-up has no last actor).
ROLLUP_USER_LABEL = "favoritesCleanup"
# Removals of one page that run at the same time. Each one is a two-item transaction on that user's own
# rows (their favorite and their counter), so they do not contend; the asset's counter row is not touched.
CLEANUP_WORKERS = 8


class OutOfTime(Exception):
    """The run reached its deadline before the asset was cleaned."""


def _check(deadline: Optional[float]) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise OutOfTime()


def _metrics_table():
    return dynamodb_resource().Table(metrics_table_name())


def remove_all_favorites(database_id: str, asset_id: str, deadline: Optional[float] = None) -> int:
    """Remove every user's favorite of the asset. Returns the number of rows this run removed."""
    removed = 0
    query_kwargs: Dict[str, Any] = {
        "IndexName": INDEX_NAME,
        "KeyConditionExpression": Key("scopeKey").eq(scope_key(database_id, asset_id)),
        "Limit": QUERY_PAGE,
    }
    table = favorites_table()
    own_sort_key = f"A#{database_id}#{asset_id}"

    def remove_one(row) -> bool:
        user_id, sort_key = row.get("userId"), row.get("fav")
        if not user_id or not sort_key or sort_key != own_sort_key:
            # A file favorite (future) of this asset: its row is removed by the file-favorite code
            # that writes it; nothing writes one today.
            return False
        _check(deadline)
        return bool(remove_favorite(user_id, database_id, asset_id, rollup=False, count_asset=False))

    with ThreadPoolExecutor(max_workers=CLEANUP_WORKERS) as pool:
        while True:
            _check(deadline)
            response = table.query(**query_kwargs)
            page_removed = 0
            failure: Optional[BaseException] = None
            try:
                futures = [pool.submit(remove_one, row) for row in response.get("Items", [])]
                for future in futures:
                    try:
                        if future.result():
                            page_removed += 1
                    except BaseException as error:  # the page is finished (or has stopped) before it propagates
                        failure = failure or error
            finally:
                # One roll-up event for what this page removed, also when the page was cut short.
                if page_removed:
                    record_favorite_rollup(database_id, asset_id, ROLLUP_USER_LABEL, -page_removed)
                removed += page_removed
            if failure is not None:
                raise failure
            if "LastEvaluatedKey" not in response:
                return removed
            query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def remove_asset_counters(database_id: str, asset_id: str, deadline: Optional[float] = None) -> int:
    """Delete the asset's file rows and asset row from the usage metrics table. The database row keeps the
    asset's download, upload and workflow counts as history. Returns the number of rows this run deleted."""
    pk, asset_sk = asset_key(database_id, asset_id)
    table = _metrics_table()
    deleted = 0
    query_kwargs: Dict[str, Any] = {
        "KeyConditionExpression": Key("pk").eq(pk) & Key("sk").begins_with(FILE_ROW_PREFIX),
        "ProjectionExpression": "pk, sk",
    }
    while True:
        _check(deadline)
        response = table.query(**query_kwargs)
        rows = response.get("Items", [])
        if rows:
            with table.batch_writer() as batch:
                for row in rows:
                    batch.delete_item(Key={"pk": row["pk"], "sk": row["sk"]})
            deleted += len(rows)
        if "LastEvaluatedKey" not in response:
            break
        query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    _check(deadline)
    old = table.delete_item(Key={"pk": pk, "sk": asset_sk}, ReturnValues="ALL_OLD").get("Attributes")
    if old:
        deleted += 1
    return deleted


def cleanup_asset(database_id: str, asset_id: str, deadline: Optional[float] = None) -> Dict[str, int]:
    """Clean up one permanently deleted asset. Raises `OutOfTime` when the deadline ends the run; every
    other failure propagates for the queue to retry."""
    favorites = remove_all_favorites(database_id, asset_id, deadline)
    rows = remove_asset_counters(database_id, asset_id, deadline)
    return {"favoritesRemoved": favorites, "counterRowsDeleted": rows}
