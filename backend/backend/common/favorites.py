#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Favorites storage and writes (#3103): keys, the add and remove transactions, the per-user cap and the
batch flag read the asset list and search slices use.

UserFavoritesStorageTable (partition key `userId`, sort key `fav`, a typed entity key):
  - favorite row     `fav` = `A#<databaseId>#<assetId>` (an asset favorite). `F#...` is reserved for file
                     favorites and nothing writes it.
                     Attributes: addedAt, entityType, databaseId, assetId, scopeKey `<db>#<asset>`,
                     entityUser `<fav>|<userId>`.
  - counter row      `fav` = `#META`, attribute `favTotal`: the number of rows the user holds (the cap).
FavoritesByEntityIndex (keys only): partition key `scopeKey`, sort key `entityUser`.

Counters (UsageMetricsStorageTable, metric `fav`, attribute `favCount`): the asset row `A#<db>#<asset>/#A`
(exact: the number of users who favorited the asset) and the database row `D#<db>/#D` (the sum over its
assets, best effort).

Add is one `TransactWriteItems` of three items (the favorite row `attribute_not_exists`, the user's counter
with the cap condition, the asset's counter). A repeat changes nothing and answers success; a user at the cap
gets `FavoriteCapReached`. Remove is the mirror (the row `attribute_exists`, the two counters decremented only
while above zero, so a counter never goes below zero). When a counter is already zero for a row that exists
(drift), the remove runs again without that decrement, so a favorite can always be removed. The row, the
user's count and the asset's count are exact under concurrent calls: each changes in the transaction of the
row that causes it. The database row is the one hot row every favorite of every asset of a database would
write, and a transaction that conflicts on it is cancelled, so it stays out of the transaction: after a
committed add or remove the API sends one `fav` roll-up event (`common.usageMetrics.record_favorite_rollup`)
that the usage metrics aggregator adds to the database row, one write per key per batch. A lost event leaves
the database count off by one until the reconcile tool recomputes it; the reader never shows a negative.

The user id is always the authenticated caller's, taken by the handler from the verified claims.
"""

import os
import random
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError

from common.resourceNames import ResourceKeys, get_table_name
from common.validators import validate_asset_id, validate_id
from common.usageMetrics import asset_key, record_favorite_rollup
from customLogging.logger import safeLogger

logger = safeLogger()

ENV_MAX_FAVORITES = "USAGE_METRICS_MAX_FAVORITES_PER_USER"
DEFAULT_MAX_FAVORITES_PER_USER = 5000

ASSET_PREFIX = "A#"
FILE_PREFIX = "F#"  # reserved for file favorites; never written
COUNTER_SORT_KEY = "#META"
COUNTER_ATTRIBUTE = "favTotal"
COUNT_ATTRIBUTE = "favCount"
ENTITY_TYPE_ASSET = "asset"
BATCH_LIMIT = 100
TRANSACTION_ATTEMPTS = 8
BATCH_READ_ATTEMPTS = 3
BATCH_RETRY_SLEEP_SECONDS = 0.1


_client_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
_client = None
_resource = None
_serializer = TypeSerializer()
_names: Dict[Any, str] = {}


class FavoriteCapReached(Exception):
    """The user already holds the most favorites a user may hold."""


class FavoriteWriteError(Exception):
    """The transaction could not be applied (a failure of the service). Nothing was changed."""


class FavoriteBusy(FavoriteWriteError):
    """Conflicts or throttling outlasted the retries. Nothing was changed and the same call can be made again
    shortly; the API answers 429 with Retry-After."""


# ---------------------------------------------------------------------------
# Keys and names
# ---------------------------------------------------------------------------

def favorite_sort_key(database_id: str, asset_id: str) -> str:
    """The typed sort key of an asset favorite."""
    return f"{ASSET_PREFIX}{database_id}#{asset_id}"


def scope_key(database_id: str, asset_id: str) -> str:
    """Partition key of FavoritesByEntityIndex: every favorite on an asset (and, later, its files)."""
    return f"{database_id}#{asset_id}"


def entity_user(sort_key: str, user_id: str) -> str:
    return f"{sort_key}|{user_id}"


def parse_asset_sort_key(sort_key: str) -> Optional[Tuple[str, str]]:
    """(databaseId, assetId) of an asset favorite's sort key, or None for any other key. A database id holds no
    `#`, so the first `#` ends it; the asset id is the rest and may itself contain or end in `#`."""
    if not isinstance(sort_key, str) or not sort_key.startswith(ASSET_PREFIX):
        return None
    # A database id holds no `#`, so the first `#` ends it. An asset id is not a database id: it may hold
    # spaces, dots, commas and apostrophes, and an id stored by an earlier release may end in `#`. Each part
    # is checked with the rule of its own kind (the validators the database and asset routes use).
    database_id, separator, asset_id = sort_key[len(ASSET_PREFIX):].partition("#")
    if not separator or not validate_id("databaseId", database_id)[0] or not validate_asset_id("assetId", asset_id)[0]:
        return None
    return database_id, asset_id


def max_favorites_per_user() -> int:
    try:
        value = int(os.environ.get(ENV_MAX_FAVORITES, DEFAULT_MAX_FAVORITES_PER_USER))
    except (TypeError, ValueError):
        return DEFAULT_MAX_FAVORITES_PER_USER
    return value if value >= 1 else DEFAULT_MAX_FAVORITES_PER_USER


def _name(key) -> str:
    cached = _names.get(key)
    if cached is None:
        cached = _names[key] = get_table_name(key)
    return cached


def favorites_table_name() -> str:
    return _name(ResourceKeys.USER_FAVORITES_STORAGE_TABLE)


def metrics_table_name() -> str:
    return _name(ResourceKeys.USAGE_METRICS_STORAGE_TABLE)


def dynamodb_client():
    global _client
    if _client is None:
        _client = boto3.client("dynamodb", config=_client_config)
    return _client


def dynamodb_resource():
    global _resource
    if _resource is None:
        _resource = boto3.resource("dynamodb", config=_client_config)
    return _resource


def favorites_table():
    return dynamodb_resource().Table(favorites_table_name())


def _typed(values: Dict[str, Any]) -> Dict[str, Any]:
    return {key: _serializer.serialize(value) for key, value in values.items()}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------

def _counter_key(user_id: str) -> Dict[str, Any]:
    return _typed({"userId": user_id, "fav": COUNTER_SORT_KEY})


def _metric_key(key: Tuple[str, str]) -> Dict[str, Any]:
    return _typed({"pk": key[0], "sk": key[1]})


def build_add_transaction(user_id: str, database_id: str, asset_id: str, cap: int,
                          added_at: Optional[str] = None) -> List[Dict[str, Any]]:
    """The three items of an add, in the order `classify_add_cancellation` reads the cancellation reasons."""
    sort_key = favorite_sort_key(database_id, asset_id)
    row = {
        "userId": user_id, "fav": sort_key, "addedAt": added_at or _now(), "entityType": ENTITY_TYPE_ASSET,
        "databaseId": database_id, "assetId": asset_id, "scopeKey": scope_key(database_id, asset_id),
        "entityUser": entity_user(sort_key, user_id),
    }
    return [
        {"Put": {"TableName": favorites_table_name(), "Item": _typed(row),
                 "ConditionExpression": "attribute_not_exists(fav)"}},
        {"Update": {"TableName": favorites_table_name(), "Key": _counter_key(user_id),
                    "UpdateExpression": "ADD #total :one",
                    "ConditionExpression": "attribute_not_exists(#total) OR #total < :cap",
                    "ExpressionAttributeNames": {"#total": COUNTER_ATTRIBUTE},
                    "ExpressionAttributeValues": _typed({":one": 1, ":cap": cap})}},
        {"Update": {"TableName": metrics_table_name(), "Key": _metric_key(asset_key(database_id, asset_id)),
                    "UpdateExpression": "ADD #count :one",
                    "ExpressionAttributeNames": {"#count": COUNT_ATTRIBUTE},
                    "ExpressionAttributeValues": _typed({":one": 1})}},
    ]


def _decrement(table_name: str, key: Dict[str, Any], attribute: str) -> Dict[str, Any]:
    return {"Update": {"TableName": table_name, "Key": key,
                       "UpdateExpression": "ADD #count :minus",
                       "ConditionExpression": "#count >= :one",
                       "ExpressionAttributeNames": {"#count": attribute},
                       "ExpressionAttributeValues": _typed({":minus": -1, ":one": 1})}}


def build_remove_transaction(user_id: str, database_id: str, asset_id: str,
                             skip: Iterable[int] = (),
                             added_on_or_before: Optional[str] = None) -> Tuple[List[Dict[str, Any]], List[int]]:
    """The items of a remove and, for each, its index in the full three-item shape (items in `skip` are
    left out: a counter that is already zero). With `added_on_or_before` (an event time) the favorite is
    removed only if it was added at or before that time: the cleanup of a deleted asset uses it so it never
    removes a favorite of an asset created again with the same id."""
    sort_key = favorite_sort_key(database_id, asset_id)
    delete = {"TableName": favorites_table_name(),
              "Key": _typed({"userId": user_id, "fav": sort_key}),
              "ConditionExpression": "attribute_exists(fav)"}
    if added_on_or_before:
        delete["ConditionExpression"] = "attribute_exists(fav) AND addedAt <= :cut"
        delete["ExpressionAttributeValues"] = _typed({":cut": added_on_or_before})
    full = [
        {"Delete": delete},
        _decrement(favorites_table_name(), _counter_key(user_id), COUNTER_ATTRIBUTE),
        _decrement(metrics_table_name(), _metric_key(asset_key(database_id, asset_id)), COUNT_ATTRIBUTE),
    ]
    skipped = set(skip)
    indexes = [i for i in range(len(full)) if i not in skipped]
    return [full[i] for i in indexes], indexes


def _reasons(error: ClientError) -> List[str]:
    """The cancellation reason codes of a TransactionCanceledException, one per item ('None' for an item
    that did not fail)."""
    reasons = error.response.get("CancellationReasons") or []
    return [str(reason.get("Code") or "None") for reason in reasons]


def _is_canceled(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "TransactionCanceledException"


_RETRYABLE = {"TransactionConflict", "ThrottlingError", "ThrottlingException", "ProvisionedThroughputExceeded",
              "ProvisionedThroughputExceededException", "RequestLimitExceeded"}


def _sleep_before_retry(attempt: int) -> None:
    """Exponential backoff with jitter, at most about 1.5 s a wait; eight attempts wait about 3 s in all."""
    time.sleep(min(1.0, 0.04 * (2 ** attempt)) * (0.5 + random.random()))


def _transact(items: List[Dict[str, Any]]) -> None:
    dynamodb_client().transact_write_items(TransactItems=items)


def add_favorite(user_id: str, database_id: str, asset_id: str, cap: Optional[int] = None) -> bool:
    """Add the favorite. Returns True when this call added it, False when it already existed (nothing
    changed). Raises `FavoriteCapReached` at the cap and `FavoriteWriteError` when the transaction cannot
    be applied."""
    cap = max_favorites_per_user() if cap is None else cap
    items = build_add_transaction(user_id, database_id, asset_id, cap)
    for attempt in range(TRANSACTION_ATTEMPTS):
        try:
            _transact(items)
            record_favorite_rollup(database_id, asset_id, user_id, 1)
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if _is_canceled(error):
                reasons = _reasons(error)
                if reasons and reasons[0] == "ConditionalCheckFailed":
                    return False  # already a favorite: nothing was written, the answer is success
                if len(reasons) > 1 and reasons[1] == "ConditionalCheckFailed":
                    raise FavoriteCapReached()
                if reasons and any(r in _RETRYABLE for r in reasons):
                    _sleep_before_retry(attempt)
                    continue
                logger.warning(f"Favorite add canceled ({','.join(reasons)})")
                raise FavoriteWriteError("favorite add canceled") from error
            if code in _RETRYABLE or code in ("RequestLimitExceeded", "InternalServerError"):
                _sleep_before_retry(attempt)
                continue
            logger.warning(f"Favorite add failed ({code})")
            raise FavoriteWriteError("favorite add failed") from error
    raise FavoriteBusy("favorite add did not settle")


def remove_favorite(user_id: str, database_id: str, asset_id: str, rollup: bool = True,
                    count_asset: bool = True, added_on_or_before: Optional[str] = None) -> bool:
    """Remove the favorite. Returns True when this call removed it, False when there was none. A counter
    that is already zero for a row that exists is left alone (never below zero) and the row is removed.
    `rollup=False` leaves the database roll-up event to the caller (the cleanup sends one per page).
    `count_asset=False` leaves the asset's `favCount` alone (two items, not three): for the cleanup of an
    asset whose counter row is deleted right after, which also keeps the many removals of one asset off
    that one hot row, so they can run side by side."""
    skip: Set[int] = set() if count_asset else {2}
    for attempt in range(TRANSACTION_ATTEMPTS + 3):
        items, indexes = build_remove_transaction(user_id, database_id, asset_id, skip, added_on_or_before)
        try:
            _transact(items)
            if rollup:
                record_favorite_rollup(database_id, asset_id, user_id, -1)
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if _is_canceled(error):
                reasons = _reasons(error)
                by_index = dict(zip(indexes, reasons))
                if by_index.get(0) == "ConditionalCheckFailed":
                    return False  # no such favorite
                guarded = {i for i, r in by_index.items() if i != 0 and r == "ConditionalCheckFailed"}
                if guarded:
                    skip |= guarded  # a counter already at zero: drift, repaired by the reconcile tool
                    logger.warning(f"Favorite remove found a counter at zero (items {sorted(guarded)})")
                    continue
                if any(r in _RETRYABLE for r in reasons):
                    _sleep_before_retry(attempt)
                    continue
                logger.warning(f"Favorite remove canceled ({','.join(reasons)})")
                raise FavoriteWriteError("favorite remove canceled") from error
            if code in _RETRYABLE or code in ("RequestLimitExceeded", "InternalServerError"):
                _sleep_before_retry(attempt)
                continue
            logger.warning(f"Favorite remove failed ({code})")
            raise FavoriteWriteError("favorite remove failed") from error
    raise FavoriteBusy("favorite remove did not settle")


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

def get_favorite_flags(user_id: str, assets: Sequence[Tuple[str, str]]) -> Dict[Tuple[str, str], bool]:
    """Whether the user favorited each (databaseId, assetId): one batch read of at most 100 keys. Every
    requested pair is in the result. More than 100 pairs raise `ValueError`; a failed or incomplete read
    raises too, so a failure is never reported as 'not a favorite'."""
    pairs = list(dict.fromkeys(assets))
    if len(pairs) > BATCH_LIMIT:
        raise ValueError(f"at most {BATCH_LIMIT} assets per call")
    flags = {pair: False for pair in pairs}
    if not pairs or not user_id:
        return flags
    name = favorites_table_name()
    pending = [{"userId": user_id, "fav": favorite_sort_key(db, asset)} for db, asset in pairs]
    for attempt in range(BATCH_READ_ATTEMPTS):
        if not pending:
            break
        if attempt:
            time.sleep(BATCH_RETRY_SLEEP_SECONDS * attempt)
        response = dynamodb_resource().batch_get_item(
            RequestItems={name: {"Keys": pending, "ProjectionExpression": "userId, fav"}})
        for row in response.get("Responses", {}).get(name, []):
            parsed = parse_asset_sort_key(row.get("fav"))
            if parsed and parsed in flags:
                flags[parsed] = True
        pending = response.get("UnprocessedKeys", {}).get(name, {}).get("Keys", [])
    if pending:
        raise RuntimeError("favorites read incomplete")
    return flags
