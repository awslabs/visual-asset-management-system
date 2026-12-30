#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Favorites and usage counters in search (#3103, slice 4).

`favoritesOnly` on `POST /search` narrows both indexes to the caller's own favorite assets (and the files of
those assets). The favorites are read at query time from the favorites table, never stored per user in the
index: one Query by the caller's user id, at most the per-user cap of rows (`max_favorites_per_user`, 5,000 by
default, decision D9), so the filter is bounded. It is one `should` group per database (a term on the database
id and a terms on that database's asset ids), so the same asset id in two databases never matches the wrong one;
the existing authorization filters and per-hit checks still apply on top, so a favorite the caller can no longer
read is neither returned nor named. A caller with no favorites gets a filter that matches nothing.

`includeMetrics` adds `isFavorite` to each asset hit (one batch read of the caller's favorites rows per 100
hits). The counters themselves are in each hit's `_source` (`num_um_*`, `date_um_*`), never the last actor.

With usage metrics off (`USAGE_METRICS_ENABLED` not `true`) a `favoritesOnly` search answers 404 (as the
favorites routes and the asset list do) and `includeMetrics` is ignored.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple

from boto3.dynamodb.conditions import Key

from common.favorites import (
    ASSET_PREFIX,
    BATCH_LIMIT,
    favorites_table,
    get_favorite_flags,
    max_favorites_per_user,
    parse_asset_sort_key,
)

QUERY_PAGE_LIMIT = 1000


class FavoritesUnavailable(Exception):
    """The caller's favorites could not be read: the search answers an error, never 'no favorites'."""


def caller_favorite_assets(user_id: str, cap: Optional[int] = None) -> List[Tuple[str, str]]:
    """Every (databaseId, assetId) the user favorited, in key order, at most `cap` rows (default: the per-user
    cap). A failed read raises `FavoritesUnavailable`."""
    limit = cap if cap is not None else max_favorites_per_user()
    pairs: List[Tuple[str, str]] = []
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id) & Key("fav").begins_with(ASSET_PREFIX),
        "ProjectionExpression": "fav",
    }
    try:
        while len(pairs) < limit:
            kwargs["Limit"] = min(QUERY_PAGE_LIMIT, limit - len(pairs))
            response = favorites_table().query(**kwargs)
            for row in response.get("Items", []):
                parsed = parse_asset_sort_key(row.get("fav"))
                if parsed:
                    pairs.append(parsed)
            if "LastEvaluatedKey" not in response:
                break
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    except Exception as error:
        raise FavoritesUnavailable(type(error).__name__) from error
    return pairs[:limit]


def favorites_filter_clause(pairs: Iterable[Tuple[str, str]]) -> Dict[str, Any]:
    """An OpenSearch filter matching the documents of exactly these assets in both indexes (the database id
    is stored without `#deleted`, so archived assets match too). No pairs: a clause that matches nothing."""
    by_database: Dict[str, List[str]] = {}
    for database_id, asset_id in pairs:
        by_database.setdefault(database_id, [])
        if asset_id not in by_database[database_id]:
            by_database[database_id].append(asset_id)
    if not by_database:
        return {"bool": {"must_not": {"match_all": {}}}}
    return {"bool": {"minimum_should_match": 1, "should": [
        {"bool": {"filter": [
            {"term": {"str_databaseid.keyword": database_id}},
            {"terms": {"str_assetid.keyword": asset_ids}},
        ]}}
        for database_id, asset_ids in by_database.items()
    ]}}


def add_filter(query: Dict[str, Any], clause: Dict[str, Any]) -> Dict[str, Any]:
    """`query` (a search body) with `clause` added to its filters; a match_all becomes a bool with the filter."""
    inner = query.get("query") or {"match_all": {}}
    if "bool" in inner:
        bool_query = dict(inner["bool"])
        filters = bool_query.get("filter") or []
        if isinstance(filters, dict):
            filters = [filters]
        bool_query["filter"] = list(filters) + [clause]
        inner = {"bool": bool_query}
    else:
        inner = {"bool": {"must": [inner], "filter": [clause]}}
    return {**query, "query": inner}


def _hit_asset(hit: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    source = hit.get("_source") or {}
    database_id = source.get("str_databaseid")
    asset_id = source.get("str_assetid")
    if not database_id or not asset_id:
        return None
    return str(database_id).replace("#deleted", ""), str(asset_id)


def mark_favorite_hits(hits: List[Dict[str, Any]], user_id: str) -> None:
    """Set `isFavorite` on each asset hit, in place: one batch read per 100 assets. A failed read sets None on
    the hits it covered, never False. File hits are left as they are."""
    asset_hits = [(hit, _hit_asset(hit)) for hit in hits
                  if (hit.get("_index_type") or hit.get("_source", {}).get("str_rectype")) != "file"
                  and "str_key" not in (hit.get("_source") or {})]
    asset_hits = [(hit, pair) for hit, pair in asset_hits if pair]
    pairs = list(dict.fromkeys(pair for _, pair in asset_hits))
    flags: Dict[Tuple[str, str], Optional[bool]] = {}
    for start in range(0, len(pairs), BATCH_LIMIT):
        chunk = pairs[start:start + BATCH_LIMIT]
        try:
            flags.update(get_favorite_flags(user_id, chunk))
        except Exception:
            flags.update({pair: None for pair in chunk})
    for hit, pair in asset_hits:
        hit["isFavorite"] = flags.get(pair)
