# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Query slots, the per-user scan counter and the keys of the query-state table.

One table (``queryKey`` hash key, TTL ``expiresAt``) holds four kinds of row:

- ``QUERY#{queryId}``: a query record (written by ``dataCatalogQueryService``).
- ``SLOT#{k}``: one of ``maxConcurrentQueries`` deployment slots.
- ``USERSLOT#{userId}#{k}``: one of ``maxConcurrentQueriesPerUser`` slots of one user.
- ``USERBYTES#{userId}#{hourBucket}``: the bytes the user's queries scanned in one clock hour.

A slot is a lease. ``acquire_slots`` takes a free or expired row with one conditional ``PutItem``
(``attribute_not_exists(queryKey) OR leaseExpiresAt < :now``), so two callers can never hold one slot, and
DynamoDB decides the race, not the handler. A row whose lease has expired is taken over only after
``on_expired`` has stopped and recorded the previous owner, so a slot never counts two running queries.
Release is a delete conditioned on the owner, so a slot another query took over is never freed by a late caller.

Every ``ClientError`` other than a failed condition raises ``SlotsUnavailable``: the caller answers 503 and
releases whatever it took. Nothing here logs a user id, a key or a query text.
"""

import contextlib
import random
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, Iterable, List

from botocore.exceptions import BotoCoreError, ClientError

from customLogging.logger import safeLogger

logger = safeLogger(child=True)

QUERY_PREFIX = "QUERY#"
SLOT_PREFIX = "SLOT#"
USER_SLOT_PREFIX = "USERSLOT#"
USER_BYTES_PREFIX = "USERBYTES#"
# Added to ``maxQueryRuntimeSeconds`` for a lease, so a query the reaper has not yet stopped still holds its slot.
LEASE_GRACE_SECONDS = 60
# A slot or counter row is removed by the table's TTL one day after it can no longer matter.
ROW_TTL_AFTER_SECONDS = 86400
SECONDS_PER_HOUR = 3600


class NoSlotAvailable(Exception):
    """Every slot is held: the caller answers 429 and takes nothing."""


class SlotsUnavailable(Exception):
    """The query table could not be read or written (any ``ClientError`` but a failed condition): 503."""


class UpstreamUnavailable(Exception):
    """A dependency (Athena, S3, Glue, DynamoDB) could not answer within the request's budget: 503. Defined here
    so the slot code can name it; the query service re-exports it."""


# What a best-effort release can fail with: the budget, the table, or the transport. Anything else is a defect and
# is not swallowed.
_RELEASE_ERRORS = (SlotsUnavailable, UpstreamUnavailable, ClientError, BotoCoreError)


@dataclass(frozen=True)
class Lease:
    slot_key: str
    user_slot_key: str


def query_key(query_id: str) -> str:
    return f"{QUERY_PREFIX}{query_id}"


def hour_bucket(epoch: float) -> int:
    return int(epoch // SECONDS_PER_HOUR)


def seconds_to_next_hour(epoch: float) -> int:
    """Whole seconds until the next clock hour, at least 1 (the ``Retry-After`` of a spent budget)."""
    return max(1, int(SECONDS_PER_HOUR - (int(epoch) % SECONDS_PER_HOUR)))


def slot_key(index: int) -> str:
    return f"{SLOT_PREFIX}{index}"


def user_slot_key(user_id: str, index: int) -> str:
    return f"{USER_SLOT_PREFIX}{user_id}#{index}"


def user_bytes_key(user_id: str, bucket: int) -> str:
    return f"{USER_BYTES_PREFIX}{user_id}#{bucket}"


def _code(error: Exception) -> str:
    """The AWS error code of a ``ClientError``; a ``BotoCoreError`` (a timeout or a connection error) has none."""
    return getattr(error, "response", {}).get("Error", {}).get("Code", "") if isinstance(error, ClientError) else \
        type(error).__name__


def _condition_failed(error: Exception) -> bool:
    return isinstance(error, ClientError) and _code(error) == "ConditionalCheckFailedException"


def _unavailable(error: Exception, what: str) -> SlotsUnavailable:
    logger.warning("The query table could not be used", extra={"operation": what, "errorCode": _code(error)})
    return SlotsUnavailable(what)


def _no_check() -> None:
    return None


def _try_take(table: Any, key: str, query_id: str, now: int, lease_expires_at: int,
              on_expired: Callable[[str], None], check: Callable[[], None] = _no_check,
              cleanup_guard: Callable[[], Any] = contextlib.nullcontext) -> bool:
    """Take one slot row. ``False`` when it is held, or when its expired owner could not be stopped (the slot is
    then left alone: reusing it would count two running queries)."""
    check()  # the caller's time budget: one read per candidate row is the loop that can run long
    try:
        row = table.get_item(Key={"queryKey": key}, ConsistentRead=True).get("Item")
    except (ClientError, BotoCoreError) as error:
        raise _unavailable(error, "slotRead") from error
    if row is not None:
        if int(row.get("leaseExpiresAt", 0)) >= now:
            return False
        owner = row.get("leaseOwnerQueryId")
        if isinstance(owner, str) and owner:
            try:
                on_expired(owner)
            except SlotsUnavailable:
                raise
            except Exception as error:  # a takeover that fails leaves the slot as it is
                logger.warning("The previous owner of an expired slot could not be stopped",
                               extra={"errorType": type(error).__name__})
                return False
    try:
        table.put_item(
            Item={"queryKey": key, "leaseOwnerQueryId": query_id, "leaseExpiresAt": lease_expires_at,
                  "expiresAt": lease_expires_at + ROW_TTL_AFTER_SECONDS},
            ConditionExpression="attribute_not_exists(queryKey) OR leaseExpiresAt < :now",
            ExpressionAttributeValues={":now": now})
        return True
    except (ClientError, BotoCoreError) as error:
        if _condition_failed(error):
            return False
        if isinstance(error, BotoCoreError):
            # A timeout: the write may have landed. Free the row if it did, so the lease is not held for nothing.
            try:
                with cleanup_guard():
                    release_slots(table, query_id, [key])
            except _RELEASE_ERRORS as release_error:  # best effort: the lease expires on its own
                logger.warning("A lease whose write timed out could not be released",
                               extra={"errorType": type(release_error).__name__})
        raise _unavailable(error, "slotPut") from error


def _take_first(table: Any, keys: List[str], query_id: str, now: int, lease_expires_at: int,
                on_expired: Callable[[str], None], rng, check: Callable[[], None] = _no_check,
                cleanup_guard: Callable[[], Any] = contextlib.nullcontext) -> str:
    order = list(keys)
    rng.shuffle(order)
    for key in order:
        if _try_take(table, key, query_id, now, lease_expires_at, on_expired, check, cleanup_guard):
            return key
    raise NoSlotAvailable()


def acquire_slots(table: Any, query_id: str, user_id: str, *, max_concurrent: int, max_per_user: int,
                  max_runtime_seconds: int, now: float, on_expired: Callable[[str], None], rng=random,
                  check: Callable[[], None] = _no_check,
                  cleanup_guard: Callable[[], Any] = contextlib.nullcontext) -> Lease:
    """Take one user slot, then one deployment slot, both in random order. A deployment slot that cannot be had
    releases the user slot. Raises ``NoSlotAvailable`` (429) or ``SlotsUnavailable`` (503)."""
    moment = int(now)
    lease_expires_at = moment + int(max_runtime_seconds) + LEASE_GRACE_SECONDS
    user_key = _take_first(table, [user_slot_key(user_id, k) for k in range(max_per_user)], query_id, moment,
                           lease_expires_at, on_expired, rng, check, cleanup_guard)
    try:
        deployment_key = _take_first(table, [slot_key(k) for k in range(max_concurrent)], query_id, moment,
                                     lease_expires_at, on_expired, rng, check, cleanup_guard)
    except BaseException:
        try:
            with cleanup_guard():  # the caller's spent budget must not stop the release of what this call took
                release_slots(table, query_id, [user_key])
        except _RELEASE_ERRORS as release_error:  # the lease expires on its own; the caller's failure is the answer
            logger.warning("The user slot could not be released after a failed deployment slot",
                           extra={"errorType": type(release_error).__name__})
        raise
    return Lease(slot_key=deployment_key, user_slot_key=user_key)


def release_slots(table: Any, query_id: str, slot_keys: Iterable[str]) -> None:
    """Delete each slot row this query owns. A slot another query took over is left alone."""
    for key in slot_keys:
        if not key:
            continue
        try:
            table.delete_item(Key={"queryKey": key}, ConditionExpression="leaseOwnerQueryId = :q",
                              ExpressionAttributeValues={":q": query_id})
        except (ClientError, BotoCoreError) as error:
            if _condition_failed(error):
                continue
            raise _unavailable(error, "slotRelease") from error


def read_user_slot_owners(table: Any, user_id: str, max_per_user: int) -> List[str]:
    """The query ids that hold the user's slots right now (strongly consistent, one read per slot row, at most
    ``max_per_user`` reads). Rows whose lease has expired are not listed: ``acquire_slots`` takes those over itself."""
    owners: List[str] = []
    for index in range(max_per_user):
        try:
            row = table.get_item(Key={"queryKey": user_slot_key(user_id, index)}, ConsistentRead=True).get("Item")
        except (ClientError, BotoCoreError) as error:
            raise _unavailable(error, "slotRead") from error
        owner = (row or {}).get("leaseOwnerQueryId")
        if isinstance(owner, str) and owner and owner not in owners:
            owners.append(owner)
    return owners


def read_user_bytes(table: Any, user_id: str, bucket: int) -> int:
    """The bytes the user's queries scanned in the hour, strongly consistent; 0 when no row exists."""
    try:
        item = table.get_item(Key={"queryKey": user_bytes_key(user_id, bucket)}, ConsistentRead=True).get("Item")
    except (ClientError, BotoCoreError) as error:
        raise _unavailable(error, "bytesRead") from error
    value = (item or {}).get("bytes", 0)
    return int(value) if isinstance(value, (int, Decimal)) else 0


def user_bytes_expiry(bucket: int) -> int:
    """The end of the hour plus a day, as epoch seconds."""
    return (bucket + 1) * SECONDS_PER_HOUR + ROW_TTL_AFTER_SECONDS


def user_bytes_update(table_name: str, user_id: str, bucket: int, n: int) -> Dict[str, Any]:
    """The ``Update`` item of a ``TransactWriteItems`` that adds ``n`` bytes to the user's hour (``bytes`` is a
    DynamoDB reserved word, so it is aliased)."""
    return {
        "TableName": table_name,
        "Key": {"queryKey": user_bytes_key(user_id, bucket)},
        "UpdateExpression": "ADD #b :n SET expiresAt = :e",
        "ExpressionAttributeNames": {"#b": "bytes"},
        "ExpressionAttributeValues": {":n": int(n), ":e": user_bytes_expiry(bucket)},
    }


def add_user_bytes(table: Any, user_id: str, bucket: int, n: int) -> None:
    """Add ``n`` bytes to the user's hour counter (``ADD`` is atomic, so concurrent observations add up)."""
    update = user_bytes_update(table.name, user_id, bucket, n)
    try:
        table.update_item(Key=update["Key"], UpdateExpression=update["UpdateExpression"],
                          ExpressionAttributeNames=update["ExpressionAttributeNames"],
                          ExpressionAttributeValues=update["ExpressionAttributeValues"])
    except (ClientError, BotoCoreError) as error:
        raise _unavailable(error, "bytesAdd") from error


__all__ = [
    "QUERY_PREFIX", "SLOT_PREFIX", "USER_SLOT_PREFIX", "USER_BYTES_PREFIX", "LEASE_GRACE_SECONDS",
    "NoSlotAvailable", "SlotsUnavailable", "Lease", "query_key", "hour_bucket", "seconds_to_next_hour",
    "slot_key", "user_slot_key", "user_bytes_key", "acquire_slots", "release_slots", "read_user_bytes",
    "add_user_bytes", "read_user_slot_owners", "user_bytes_update", "user_bytes_expiry",
]
