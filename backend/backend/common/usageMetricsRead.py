#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Read side of the usage metrics: batch reads of counter rows and their API shape.

The serializer reads the registry (`common/usageMetricsRegistry.py`), so a new metric appears in every
response without a code change here. A row that does not exist reads as zero: the response always
carries every metric the entity has, keyed by metric id.

Actor fields (`lastBy`) are returned only when the caller asked for them (`include_actors`), and the
handlers ask only for a caller who may edit the entity (the asset or database PUT check made by the
API). Nothing in this module decides access.
"""

from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

import boto3
from botocore.config import Config

from common.resourceNames import ResourceKeys, get_table_name
from common.usageMetrics import asset_key, database_key
from common.usageMetricsRegistry import USAGE_METRICS, ENTITY_ASSET, ENTITY_DATABASE, ENTITY_FILE
from customLogging.logger import safeLogger

logger = safeLogger()

class UsageMetricsReadError(Exception):
    """The counters could not be read (a failed or throttled batch, or keys left unprocessed). A caller
    returns an error or leaves `metrics` out; it never reports the rows it could not read as zero."""


BATCH_GET_LIMIT = 100
BATCH_GET_RETRIES = 3

_retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
_dynamodb = None
_table_name = None


def _resource():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb", config=_retry_config)
    return _dynamodb


def table_name() -> str:
    global _table_name
    if not _table_name:
        _table_name = get_table_name(ResourceKeys.USAGE_METRICS_STORAGE_TABLE)
    return _table_name


def metrics_table():
    return _resource().Table(table_name())


def _int(value: Any) -> int:
    """A counter as a non-negative int. The database favorites roll-up is a best-effort sum of +1 and -1
    events, so drift can leave it below zero; it reads as zero until the reconcile tool recomputes it."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def serialize_entity_metrics(item: Optional[Dict[str, Any]], entity: str,
                             include_actors: bool = False) -> Dict[str, Dict[str, Any]]:
    """The metrics of one entity as `{metricId: {count, <extra>Count..., lastAt?, lastBy?}}`.

    Every metric the entity carries is present; an absent row or attribute reads zero (and has no last
    time). `lastBy` appears only with `include_actors` and a stored actor."""
    row = item or {}
    result: Dict[str, Dict[str, Any]] = {}
    for metric in USAGE_METRICS:
        if not metric.carries(entity):
            continue
        entry: Dict[str, Any] = {"count": _int(row.get(metric.count_attr, 0))}
        for extra in metric.extra_counters:
            if entity in extra.entities:
                entry[f"{extra.name[0].lower()}{extra.name[1:]}Count"] = _int(
                    row.get(metric.extra_attr(extra), 0))
        if metric.last_at_attr and row.get(metric.last_at_attr):
            entry["lastAt"] = str(row[metric.last_at_attr])
            if include_actors and metric.last_by_attr and row.get(metric.last_by_attr):
                entry["lastBy"] = str(row[metric.last_by_attr])
        result[metric.metric_id] = entry
    return result


def batch_get_rows(keys: Iterable[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Read counter rows by (pk, sk), 100 keys per call, unprocessed keys retried a few times. A row that
    does not exist is absent from the result (it reads zero). Raises `UsageMetricsReadError` when a read
    fails or keys stay unprocessed, so a failed read is never mistaken for zero."""
    unique: List[Tuple[str, str]] = list(dict.fromkeys(keys))
    found: Dict[Tuple[str, str], Dict[str, Any]] = {}
    name = table_name()
    for start in range(0, len(unique), BATCH_GET_LIMIT):
        pending = [{"pk": pk, "sk": sk} for pk, sk in unique[start:start + BATCH_GET_LIMIT]]
        for _ in range(BATCH_GET_RETRIES):
            if not pending:
                break
            try:
                response = _resource().batch_get_item(RequestItems={name: {"Keys": pending}})
            except Exception as error:
                logger.warning(f"Usage metrics batch read failed ({type(error).__name__})")
                raise UsageMetricsReadError("usage metrics read failed") from error
            for row in response.get("Responses", {}).get(name, []):
                found[(row["pk"], row["sk"])] = row
            pending = response.get("UnprocessedKeys", {}).get(name, {}).get("Keys", [])
        if pending:
            logger.warning("Usage metrics batch read left keys unprocessed")
            raise UsageMetricsReadError("usage metrics read incomplete")
    return found


def asset_metrics_for(assets: Iterable[Tuple[str, str]],
                      actors_for: Optional[Dict[Tuple[str, str], bool]] = None
                      ) -> Dict[Tuple[str, str], Dict[str, Dict[str, Any]]]:
    """Metrics of many (databaseId, assetId) pairs in one batched read."""
    pairs = list(dict.fromkeys(assets))
    rows = batch_get_rows(asset_key(db, asset) for db, asset in pairs)
    return {
        (db, asset): serialize_entity_metrics(
            rows.get(asset_key(db, asset)), ENTITY_ASSET,
            include_actors=bool((actors_for or {}).get((db, asset), False)))
        for db, asset in pairs
    }


def database_metrics_for(database_ids: Iterable[str],
                         actors_for: Optional[Dict[str, bool]] = None
                         ) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Metrics of many databases in one batched read."""
    ids = list(dict.fromkeys(database_ids))
    rows = batch_get_rows(database_key(db) for db in ids)
    return {
        db: serialize_entity_metrics(rows.get(database_key(db)), ENTITY_DATABASE,
                                     include_actors=bool((actors_for or {}).get(db, False)))
        for db in ids
    }
