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

`includeMetrics` adds `isFavorite` to each asset hit and, as the parent asset's star, to each file hit (one batch
read of the caller's favorites rows per 100 distinct assets of the page, none per hit). The counters themselves are in each hit's `_source` (`num_um_*`, `date_um_*`), never the last actor.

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
    """Set `isFavorite` on each hit, in place: the star of the hit's asset (a file hit carries its parent
    asset's, shown as 'Favorite Asset'), from one batch read per 100 distinct assets of the page. A failed
    read sets None on the hits it covered, never False."""
    marked = [(hit, _hit_asset(hit)) for hit in hits]
    marked = [(hit, pair) for hit, pair in marked if pair]
    pairs = list(dict.fromkeys(pair for _, pair in marked))
    flags: Dict[Tuple[str, str], Optional[bool]] = {}
    for start in range(0, len(pairs), BATCH_LIMIT):
        chunk = pairs[start:start + BATCH_LIMIT]
        try:
            flags.update(get_favorite_flags(user_id, chunk))
        except Exception:
            flags.update({pair: None for pair in chunk})
    for hit, pair in marked:
        hit["isFavorite"] = flags.get(pair)


# ---------------------------------------------------------------------------
# Natural-language search (POST /search/nlp): the same favorites and usage answers, from the tables
# ---------------------------------------------------------------------------
#
# The vector index holds no counters, and the answer must not depend on OpenSearch, so every usage answer
# here is read from the usage metrics table and the caller's favorites table. Cost per request (bounded by
# the search window, at most MAX_TOP_K hits before the page cut):
#   favoritesOnly:  one Query of the caller's favorites rows per 1,000 (at most the per-user cap, 5,000 -> 5).
#   a usage filter: one BatchGetItem per 100 distinct entities of the full ranked answer.
#   includeMetrics: one BatchGetItem per 100 hits of the returned page, and one favorites BatchGetItem per
#                   100 distinct assets of the page.
# A hit whose counter row is absent has no activity: its count reads 0 and it has no last-upload time.

class UsageUnavailable(Exception):
    """The usage counters could not be read for a filter: the search answers an error, never a wrong list."""


def _row_key(hit: Dict[str, Any], entity: str) -> Optional[Tuple[str, str]]:
    from common.usageMetrics import asset_key, file_key
    source = hit.get("_source") or {}
    database_id = str(source.get("str_databaseid") or "").replace("#deleted", "")
    asset_id = source.get("str_assetid")
    if not database_id or not asset_id:
        return None
    if entity == "file":
        path = source.get("str_key")
        return file_key(database_id, str(asset_id), str(path)) if path else None
    return asset_key(database_id, str(asset_id))


def _read_rows(hits: List[Dict[str, Any]], entity: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    from common.usageMetricsRead import batch_get_rows
    keys = [key for key in (_row_key(hit, entity) for hit in hits) if key]
    return batch_get_rows(keys)


def _instant(value: Any) -> Optional[float]:
    from datetime import datetime, timezone
    try:
        text = str(value).strip().replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def date_bound(value: str, end_of_day: bool = False) -> float:
    """Epoch seconds of an ISO date or date-time bound; a date-only upper bound runs to the end of that day."""
    moment = _instant(value)
    if moment is None:
        raise ValueError("not an ISO 8601 date")
    if end_of_day and len(str(value).strip()) <= 10:
        moment += 86400 - 0.001
    return moment


def filter_hits_by_usage(hits: List[Dict[str, Any]], entity: str, user_id: str, *, favorites_only: bool = False,
                         downloads_min: Optional[int] = None, downloads_max: Optional[int] = None,
                         upload_from: Optional[str] = None, upload_to: Optional[str] = None) -> List[Dict[str, Any]]:
    """The hits that are the caller's favorites and/or inside the usage ranges, in their order. Raises
    `FavoritesUnavailable` or `UsageUnavailable` when a read fails (an error, never an empty answer)."""
    from common.usageMetricsIndex import document_fields
    from common.usageMetricsRead import UsageMetricsReadError

    kept = list(hits)
    if favorites_only:
        wanted = set(caller_favorite_assets(user_id))
        kept = [hit for hit in kept if _hit_asset(hit) in wanted]
    wants_downloads = downloads_min is not None or downloads_max is not None
    wants_upload = upload_from is not None or upload_to is not None
    if not (wants_downloads or wants_upload) or not kept:
        return kept
    try:
        rows = _read_rows(kept, entity)
    except UsageMetricsReadError as error:
        raise UsageUnavailable(type(error).__name__) from error
    low = date_bound(upload_from) if upload_from is not None else None
    high = date_bound(upload_to, end_of_day=True) if upload_to is not None else None
    result = []
    for hit in kept:
        key = _row_key(hit, entity)
        fields = document_fields(rows.get(key), entity) if key else {}
        if wants_downloads:
            count = fields.get("num_um_dl_count", 0)
            if (downloads_min is not None and count < downloads_min) or (downloads_max is not None and count > downloads_max):
                continue
        if wants_upload:
            moment = _instant(fields.get("date_um_ul_last")) if fields.get("date_um_ul_last") else None
            if moment is None or (low is not None and moment < low) or (high is not None and moment > high):
                continue
        result.append(hit)
    return result


def attach_usage_to_hits(hits: List[Dict[str, Any]], entity: str, user_id: str) -> None:
    """includeMetrics on a natural-language page, in place: the counters in each hit's `_source` under the
    same field names keyword search returns, and `isFavorite` (the asset's star; a file hit carries its parent
    asset's). A failed counter read sets every counter field of the entity to None (never zero); a failed
    favorites read sets `isFavorite` None."""
    from common.usageMetricsIndex import document_fields, empty_fields
    from common.usageMetricsRead import UsageMetricsReadError

    try:
        rows: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = _read_rows(hits, entity)
    except UsageMetricsReadError:
        rows = None
    for hit in hits:
        source = hit.setdefault("_source", {})
        if rows is None:
            source.update(empty_fields(entity))
        else:
            key = _row_key(hit, entity)
            source.update(document_fields(rows.get(key), entity) if key else {})
    mark_favorite_hits(hits, user_id)
