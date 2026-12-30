#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Usage metrics on the asset list routes (#3103): `favoritesOnly` and `includeMetrics`.

Both parameters belong to `GET /assets` and `GET /database/{databaseId}/assets`; both default to off, and a
request without them is answered exactly as before.

`favoritesOnly=true` is driven from the caller's favorites rows, not from the asset table (the asset table
cannot be filtered by "is a favorite" without scanning it). One page is one Query of the favorites table (the
sort-key prefix `A#`, or `A#<databaseId>#` on the database route, so the scope is a key condition), one batch
read of the asset rows by key (live partition first, the `<databaseId>#deleted` partition for the rows that
missed when `showArchived` is on), and the same per-row Tier 2 check the plain list makes (GET on the asset).
A favorite the caller may not read, or whose asset is gone, is dropped without a trace, so a page can be
shorter than the limit and even empty with a `NextToken`: a client follows `NextToken` until it is absent.
Order is the favorites key order (database id, then asset id, ascending); callers must not rely on it. The
paging token is sealed (`common.pagingToken`, purpose `assetFavorites`) and bound to the user, route and query,
so a token of the plain list is refused here and the reverse.

`includeMetrics=true` adds `metrics` (the metrics map of the metrics route), `isFavorite` (the caller's own
star) and `favCount` (how many users starred the asset, the `fav` count) to each listed asset: one batch read
of the counter rows and one of the caller's favorites rows per 100 assets. The last actor of a metric is in
the map only for a caller who may also edit that asset (PUT on the asset, decided here per asset, D5). A read
that fails never fails the list and never reads as zero: `metrics`, `isFavorite` and `favCount` are then null.
An archived asset (`<databaseId>#deleted`) is read under its original database id.

With `app.usageMetrics.enabled` off (`USAGE_METRICS_ENABLED` is not `true`), `includeMetrics` is accepted and
ignored (the items carry none of the three fields), and `favoritesOnly` answers 404, as the favorites routes
do. Nothing in this module decides access from a client-sent value: the user is the authenticated caller.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config

from common.dynamodb import (
    ARCHIVED_ASSET_DATABASE_SUFFIX,
    BATCH_GET_CHUNK_SIZE,
    batch_get_items,
)
from common.favorites import (
    ASSET_PREFIX,
    favorites_table,
    get_favorite_flags,
    parse_asset_sort_key,
)
from common.pagingToken import InvalidPagingTokenError, issue_token, read_token
from common.usageMetricsRead import UsageMetricsReadError, asset_metrics_for
from customLogging.logger import safeLogger
from models.common import VAMSGeneralErrorResponse

logger = safeLogger(service_name="AssetListUsage")

TOKEN_PURPOSE = "assetFavorites"
FAVORITES_ATTRIBUTE = "fav"

_retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
_dynamodb = None


def _resource():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb", config=_retry_config)
    return _dynamodb


def _read_asset_rows(table_name: str, pairs: Iterable[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Asset rows of (databaseId, assetId) keys in the table, by key. A row that does not exist is absent. A key
    the read could not complete raises: it is never read as 'the asset is gone'."""
    keys = [{"databaseId": database_id, "assetId": asset_id} for database_id, asset_id in pairs]
    if not keys:
        return {}
    rows, unresolved = batch_get_items(_resource(), table_name, keys)
    if unresolved:
        logger.error("Asset read incomplete for a favorites page")
        raise VAMSGeneralErrorResponse("Error retrieving assets.")
    return {(row["databaseId"], row["assetId"]): row for row in rows}


def list_favorite_assets(asset_table_name: str, claims_and_roles: Dict[str, Any], enforcer,
                         limit: int, starting_token: Optional[str], database_id: Optional[str],
                         show_archived: bool) -> Dict[str, Any]:
    """One page of the caller's favorite assets that the caller may read.

    `enforcer` is a CasbinEnforcer built from the same claims. Returns `{"Items": [asset rows with
    object__type], "NextToken"?, "truncated"?}`; the caller enriches and formats the rows like the plain list.
    Raises `InvalidPagingTokenError` for a token that is not this caller's for this request."""
    user_id = claims_and_roles["tokens"][0]
    prefix = f"{ASSET_PREFIX}{database_id}#" if database_id else ASSET_PREFIX
    query_kwargs: Dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id) & Key(FAVORITES_ATTRIBUTE).begins_with(prefix),
        "Limit": limit,
        "ProjectionExpression": "userId, #f",
        "ExpressionAttributeNames": {"#f": FAVORITES_ATTRIBUTE},
    }
    if starting_token:
        cursor = read_token(starting_token, purpose=TOKEN_PURPOSE)
        # The cursor was issued for this caller and request; it must still point inside their own rows.
        if not isinstance(cursor, dict) or cursor.get("userId") != user_id \
                or not str(cursor.get(FAVORITES_ATTRIBUTE, "")).startswith(prefix):
            raise InvalidPagingTokenError()
        query_kwargs["ExclusiveStartKey"] = {"userId": cursor["userId"], FAVORITES_ATTRIBUTE: cursor[FAVORITES_ATTRIBUTE]}
    response = favorites_table().query(**query_kwargs)

    pairs: List[Tuple[str, str]] = []
    for row in response.get("Items", []):
        parsed = parse_asset_sort_key(row.get(FAVORITES_ATTRIBUTE))
        if parsed:
            pairs.append(parsed)
    live = _read_asset_rows(asset_table_name, pairs)
    archived: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if show_archived:
        missed = [(f"{db}{ARCHIVED_ASSET_DATABASE_SUFFIX}", asset) for db, asset in pairs if (db, asset) not in live]
        archived = _read_asset_rows(asset_table_name, missed)

    items: List[Dict[str, Any]] = []
    for database, asset_id in pairs:
        record = live.get((database, asset_id))
        if record is None:
            record = archived.get((f"{database}{ARCHIVED_ASSET_DATABASE_SUFFIX}", asset_id))
            if record is None:
                continue  # archived without showArchived, permanently deleted, or in a deleted database
            record = dict(record)
            record.setdefault("status", "archived")
        else:
            record = dict(record)
        record["object__type"] = "asset"
        # Tier 2, the check the plain list makes. A refusal drops the row and says nothing about it.
        if enforcer.enforce(record, "GET"):
            items.append(record)

    result: Dict[str, Any] = {"Items": items}
    last = response.get("LastEvaluatedKey")
    if last:
        result["NextToken"] = issue_token({"userId": last["userId"], FAVORITES_ATTRIBUTE: last[FAVORITES_ATTRIBUTE]},
                                          purpose=TOKEN_PURPOSE)
        result["truncated"] = True
    return result


def _original_database(database_id: str) -> str:
    return database_id[:-len(ARCHIVED_ASSET_DATABASE_SUFFIX)] if database_id.endswith(
        ARCHIVED_ASSET_DATABASE_SUFFIX) else database_id


def attach_usage(formatted_items: List[Dict[str, Any]], source_items: List[Dict[str, Any]],
                 claims_and_roles: Dict[str, Any], enforcer) -> None:
    """Set `metrics`, `isFavorite` and `favCount` on each formatted asset of a page, in place.

    `source_items` are the asset rows the page was built from (they carry the fields Tier 2 needs); the PUT
    check that decides whether the last actor shows is made on the matching row. A failed read leaves the
    three fields null for the page and never raises."""
    keys = [(_original_database(str(item.get("databaseId", ""))), str(item.get("assetId", "")))
            for item in formatted_items]
    pairs = list(dict.fromkeys(keys))

    actors: Dict[Tuple[str, str], bool] = {}
    for row in source_items:
        pair = (_original_database(str(row.get("databaseId", ""))), str(row.get("assetId", "")))
        try:
            actors[pair] = bool(enforcer.enforce({**row, "object__type": "asset"}, "PUT"))
        except Exception:
            actors[pair] = False

    metrics: Optional[Dict[Tuple[str, str], Dict[str, Any]]]
    try:
        metrics = asset_metrics_for(pairs, actors)
    except UsageMetricsReadError:
        metrics = None
    except Exception as error:
        logger.warning(f"Usage metrics not attached to the asset list ({type(error).__name__})")
        metrics = None

    flags: Optional[Dict[Tuple[str, str], bool]] = {}
    try:
        user_id = claims_and_roles["tokens"][0]
        for start in range(0, len(pairs), BATCH_GET_CHUNK_SIZE):
            flags.update(get_favorite_flags(user_id, pairs[start:start + BATCH_GET_CHUNK_SIZE]))
    except Exception as error:
        logger.warning(f"Favorite flags not attached to the asset list ({type(error).__name__})")
        flags = None

    for item, key in zip(formatted_items, keys):
        entry = metrics.get(key) if metrics is not None else None
        item["metrics"] = entry
        item["favCount"] = entry["fav"]["count"] if entry and "fav" in entry else None
        item["isFavorite"] = flags.get(key, False) if flags is not None else None
