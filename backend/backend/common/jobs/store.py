# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The job record and its DynamoDB access (``JobsStorageTable``).

Table: PK ``jobId`` (26-character time-sortable id); TTL ``expiresAt``. Indexes:

* ``ByOwnerIndex`` (``ownerUserId``, ``jobId``): "my jobs, newest first".
* ``ByScopeIndex`` (``scopeKey`` = ``databaseId#assetId`` for an asset job, ``databaseId#`` for a database
  job, ``jobId``): the jobs of one asset or of one database. A deployment-level job has no ``scopeKey`` and is
  absent from it.
* ``ByOwnerOpenIndex`` (``ownerOpenKey`` = ``ownerUserId#kind``, ``jobId``, keys only): SPARSE. A row
  carries ``ownerOpenKey`` while it is QUEUED or RUNNING and loses it in the same write that ends it, so
  the index holds only open jobs and counts them exactly for the open-job cap.

Every state write is conditional: it applies only while the stored state is one of the states the
caller expected (and, when given, the stored ``version`` is the one it read), so a terminal job never
changes and two writers cannot both win. ``version`` counts writes of the job's state and content; the
reconcile timestamp is written apart from it. The record stays small (a few KB): ``paramsJson`` holds
the redacted params, large or kind-private data stays in the kind's own table or S3.
"""

import json
import secrets
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from common.jobs import states

OWNER_INDEX = "ByOwnerIndex"
SCOPE_INDEX = "ByScopeIndex"
OPEN_INDEX = "ByOwnerOpenIndex"

# Crockford base32, the ULID alphabet: sorts by time, no ambiguous characters.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
JOB_ID_LENGTH = 26

# A record's open lifetime when nothing finishes it: the TTL is moved to the end time plus the kind's
# retention when the job reaches a terminal state.
OPEN_JOB_MAX_LIFETIME_SECONDS = 30 * 24 * 3600
# A job whose launch was refused or failed before it ran is kept this long (a refused one is hidden).
REFUSED_LAUNCH_RETENTION_SECONDS = 24 * 3600
MAX_PARAMS_JSON_BYTES = 4096
MAX_SCOPE_ID_LENGTH = 256

REASON_LAUNCH_REJECTED = "launchRejected"
# A list read evaluates at least this many index rows (twice the page when larger), at most five times per page,
# so rows a filter or the caller drops (another kind, a state, a row the reader may not see) do not leave short
# pages after a handful of reads.
MIN_ROWS_PER_READ = 50
REASON_LAUNCH_FAILED = "launchFailed"


class JobNotUpdated(Exception):
    """A conditional write did not apply: the job moved, ended or is gone."""


def now_epoch() -> int:
    return int(time.time())


_id_lock = threading.Lock()
_last_id = {"ms": -1, "rand": 0}


def new_job_id(now_ms: Optional[int] = None) -> str:
    """A 26-character, time-sortable, unguessable id (48-bit millisecond time, 80 random bits).

    Within one process the ids are strictly increasing, also inside one millisecond (the random part
    is incremented, as in a monotonic ULID), so the newest-first order of a listing is the creation
    order."""
    millis = int(time.time() * 1000) if now_ms is None else now_ms
    with _id_lock:
        if millis <= _last_id["ms"] and _last_id["rand"] < (1 << 80) - 1:
            millis, rand = _last_id["ms"], _last_id["rand"] + 1
        else:
            rand = secrets.randbits(79)  # leaves room to increment
        _last_id["ms"], _last_id["rand"] = millis, rand
    value = (millis << 80) | rand
    chars = []
    for _ in range(JOB_ID_LENGTH):
        chars.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def is_valid_job_id(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == JOB_ID_LENGTH
            and all(char in _ALPHABET for char in value))


def is_valid_scope_id(value: Any) -> bool:
    """A database or asset id as it may appear in a scope key: a non-empty printable string without the
    ``#`` the key joins on (``a#b`` + ``c`` and ``a`` + ``b#c`` would otherwise be one scope)."""
    return (isinstance(value, str) and 0 < len(value) <= MAX_SCOPE_ID_LENGTH and "#" not in value
            and value.isprintable())


def scope_key(database_id: Optional[str], asset_id: Optional[str]) -> Optional[str]:
    """The ``ByScopeIndex`` key of a job's scope: ``databaseId#assetId`` for an asset job, ``databaseId#``
    for a database job, None for a deployment-level job (absent from the index)."""
    if database_id and asset_id:
        return f"{database_id}#{asset_id}"
    if database_id:
        return f"{database_id}#"
    return None


SCOPE_ASSET = "asset"
SCOPE_DATABASE = "database"
SCOPE_NONE = "none"


def scope_level(database_id: Optional[str], asset_id: Optional[str]) -> str:
    if database_id and asset_id:
        return SCOPE_ASSET
    if database_id:
        return SCOPE_DATABASE
    return SCOPE_NONE


def open_key(owner: str, kind_id: str) -> str:
    return f"{owner}#{kind_id}"


def build_record(job_id: str, kind_id: str, kind_version: int, owner: str, state: str,
                 params: Dict[str, Any], database_id: Optional[str], asset_id: Optional[str],
                 backend_ref: Optional[Dict[str, Any]] = None, now: Optional[int] = None) -> Dict[str, Any]:
    """The item a new job is stored as. ``params`` is the kind's already redacted copy."""
    created = now_epoch() if now is None else now
    params_json = json.dumps(params, sort_keys=True, default=str)
    if len(params_json.encode("utf-8")) > MAX_PARAMS_JSON_BYTES:
        params_json = json.dumps({"truncated": True})
    item: Dict[str, Any] = {
        "jobId": job_id, "kind": kind_id, "kindVersion": kind_version, "ownerUserId": owner,
        "state": state, "createdAt": created, "updatedAt": created, "version": 1,
        "expiresAt": created + OPEN_JOB_MAX_LIFETIME_SECONDS, "paramsJson": params_json,
    }
    if database_id:
        item["databaseId"] = database_id
    if asset_id:
        item["assetId"] = asset_id
    key = scope_key(database_id, asset_id)
    if key:
        item["scopeKey"] = key
    if backend_ref:
        item["backendRef"] = backend_ref
    if state in states.OPEN_STATES:
        item["ownerOpenKey"] = open_key(owner, kind_id)
    else:
        item["endedAt"] = created
    return item


def terminal_expiry(ended_at: int, retention_days: int) -> int:
    return ended_at + retention_days * 24 * 3600


class JobStore:
    """Reads and conditional writes of the jobs table."""

    def __init__(self, table: Any, clock: Any = None):
        self.table = table
        self._clock = clock or now_epoch

    def create(self, item: Dict[str, Any]) -> None:
        self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(jobId)")

    def get(self, job_id: str, consistent: bool = False) -> Optional[Dict[str, Any]]:
        """One row. An eventual read by default (half the cost): a read that finds nothing is repeated
        consistently, so a job created a moment ago is not answered 404. ``consistent`` reads consistently at
        once, for a read that decides a write (cancel) or follows one."""
        if not is_valid_job_id(job_id):
            return None
        item = self.table.get_item(Key={"jobId": job_id}, ConsistentRead=consistent).get("Item")
        if not item and not consistent:
            item = self.table.get_item(Key={"jobId": job_id}, ConsistentRead=True).get("Item")
        if not item:
            return None
        if int(item.get("expiresAt", 0)) and int(item["expiresAt"]) < self._clock():
            return None  # past its TTL and not yet deleted by DynamoDB
        return item

    def update(self, job_id: str, expected_states: Iterable[str], values: Dict[str, Any],
               expected_version: Optional[int] = None, remove: Iterable[str] = ()) -> Dict[str, Any]:
        """Set ``values`` while the stored state is one of ``expected_states`` (and, when given, the
        stored ``version`` is ``expected_version``). ``updatedAt`` is always set and ``version`` is
        incremented. A write that ends the job also removes its open-index key. Raises
        :class:`JobNotUpdated`."""
        expected = sorted(expected_states)
        names = {"#s": "state"}
        attrs: Dict[str, Any] = {":one": 1}
        sets: List[str] = ["version = if_not_exists(version, :zero) + :one"]
        attrs[":zero"] = 0
        for index, (name, value) in enumerate(sorted({**values, "updatedAt": self._clock()}.items())):
            names[f"#v{index}"] = name
            attrs[f":v{index}"] = value
            sets.append(f"#v{index} = :v{index}")
        expression = "SET " + ", ".join(sets)
        removed = ["ownerOpenKey"] if values.get("state") in states.TERMINAL_STATES else []
        for index, name in enumerate(n for n in remove if n not in values):
            names[f"#r{index}"] = name
            removed.append(f"#r{index}")
        if removed:
            expression += " REMOVE " + ", ".join(removed)
        in_list = []
        for index, state in enumerate(expected):
            attrs[f":e{index}"] = state
            in_list.append(f":e{index}")
        condition = f"attribute_exists(jobId) AND #s IN ({', '.join(in_list)})"
        if expected_version is not None:
            attrs[":ver"] = expected_version
            condition += " AND version = :ver"
        try:
            result = self.table.update_item(
                Key={"jobId": job_id}, UpdateExpression=expression,
                ConditionExpression=condition, ExpressionAttributeNames=names,
                ExpressionAttributeValues=attrs, ReturnValues="ALL_NEW")
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobNotUpdated(job_id) from error
            raise
        return result.get("Attributes", {})

    def end_refused(self, job_id: str, reason: str, owner: Optional[str] = None) -> None:
        """End a job whose launch did not happen as FAILED with a short retention. Best effort: a job
        that already moved is left as it is.

        A refused launch (``launchRejected``) is hidden from every route, so its row also leaves the listing
        indexes in the same write: ``ownerUserId`` and ``scopeKey`` are removed (the owner is kept as
        ``refusedOwnerUserId``), as ``ownerOpenKey`` is for every ended job. Otherwise a burst of refused
        creates fills the owner's and the asset's index pages with rows no list shows."""
        now = self._clock()
        values: Dict[str, Any] = {
            "state": states.FAILED, "stateReason": reason, "endedAt": now,
            "expiresAt": now + REFUSED_LAUNCH_RETENTION_SECONDS}
        remove: List[str] = []
        if reason == REASON_LAUNCH_REJECTED:
            remove = ["ownerUserId", "scopeKey"]
            if owner:
                values["refusedOwnerUserId"] = owner
        try:
            self.update(job_id, states.OPEN_STATES, values, remove=remove)
        except JobNotUpdated:
            pass

    def touch_reconciled(self, job_id: str, at: Optional[int] = None) -> None:
        """Record that a reconcile ran (whatever its outcome), so the next read does not repeat it at
        once. Does not change ``version``. Best effort: a job that moved on meanwhile is left alone."""
        try:
            self.table.update_item(
                Key={"jobId": job_id}, UpdateExpression="SET reconciledAt = :t",
                ConditionExpression="attribute_exists(jobId) AND #s IN (:q, :r)",
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={":t": self._clock() if at is None else at,
                                           ":q": states.QUEUED, ":r": states.RUNNING})
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def _query(self, index: str, key_condition, filters: List[Any], limit: int,
               start_key: Optional[Dict[str, Any]], max_reads: int = 5,
               keep: Optional[Callable[[Dict[str, Any]], bool]] = None
               ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Newest first. A filter is applied after the read, so up to ``max_reads`` reads fill a page;
        the key to resume from is returned when more may follow. Rows past their ``expiresAt`` that
        DynamoDB has not deleted yet are never returned (the same rule as :meth:`get`), nor rows of a refused
        launch (which leave the index when they end, but a row written before that rule may still be in it).
        ``keep`` is the caller's own test of a row (hidden kinds, read checks); a row it drops does not count
        toward the page, so the reads go on until the page is full or the index is exhausted within the budget."""
        items: List[Dict[str, Any]] = []
        key = start_key
        reads = 0
        filter_expression = Attr("expiresAt").gt(self._clock()) & (
            Attr("stateReason").not_exists() | Attr("stateReason").ne(REASON_LAUNCH_REJECTED))
        for condition in filters:
            filter_expression = filter_expression & condition
        while reads < max_reads and len(items) < limit:
            args: Dict[str, Any] = {
                "IndexName": index, "KeyConditionExpression": key_condition,
                "ScanIndexForward": False, "Limit": max(limit * 2, MIN_ROWS_PER_READ),
                "FilterExpression": filter_expression,
            }
            if key:
                args["ExclusiveStartKey"] = key
            response = self.table.query(**args)
            reads += 1
            items.extend(item for item in response.get("Items", []) if keep is None or keep(item))
            if "LastEvaluatedKey" not in response:
                key = None
                break
            key = response["LastEvaluatedKey"]
        if len(items) > limit:
            # Resume after the last item returned, not after the last one read.
            items = items[:limit]
            last = items[-1]
            key = {"jobId": last["jobId"], "ownerUserId": last["ownerUserId"]} \
                if index == OWNER_INDEX else \
                {"jobId": last["jobId"], "scopeKey": last["scopeKey"]}
        return items, key

    def list_by_owner(self, owner: str, limit: int, start_key: Optional[Dict[str, Any]] = None,
                      kind: Optional[str] = None, state: Optional[str] = None,
                      scope: Optional[str] = None, keep: Optional[Callable[[Dict[str, Any]], bool]] = None):
        filters = []
        if kind:
            filters.append(Attr("kind").eq(kind))
        if state:
            filters.append(Attr("state").eq(state))
        if scope:
            filters.append(Attr("scopeKey").eq(scope))
        return self._query(OWNER_INDEX, Key("ownerUserId").eq(owner), filters, limit, start_key, keep=keep)

    def list_by_scope(self, scope: str, limit: int, start_key: Optional[Dict[str, Any]] = None,
                      owner: Optional[str] = None, kind: Optional[str] = None,
                      state: Optional[str] = None, keep: Optional[Callable[[Dict[str, Any]], bool]] = None):
        filters = []
        if owner:
            filters.append(Attr("ownerUserId").eq(owner))
        if kind:
            filters.append(Attr("kind").eq(kind))
        if state:
            filters.append(Attr("state").eq(state))
        return self._query(SCOPE_INDEX, Key("scopeKey").eq(scope),
                           filters, limit, start_key, keep=keep)

    def open_job_ids(self, owner: str, kind: str, limit: int) -> List[str]:
        """The ids of the owner's open jobs of one kind, at most ``limit``: one read of the sparse
        index. A row leaves the index in the write that ends it; a global secondary index is eventually
        consistent, so the count is exact except for a window of about a second."""
        response = self.table.query(
            IndexName=OPEN_INDEX, KeyConditionExpression=Key("ownerOpenKey").eq(open_key(owner, kind)),
            Limit=limit)
        return [item["jobId"] for item in response.get("Items", [])]
