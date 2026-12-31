# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The job record and its DynamoDB access (``JobsStorageTable``).

Table: PK ``jobId`` (26-character time-sortable id); GSI ``ByOwnerIndex`` (``ownerUserId``, ``jobId``)
for "my jobs, newest first"; GSI ``ByScopeIndex`` (``scopeKey`` = ``databaseId#assetId``, ``jobId``)
for the jobs of one asset; TTL ``expiresAt``. A job with no asset has no ``scopeKey`` and is absent
from the scope index.

Every state write is conditional: it applies only while the stored state is one of the states the
caller expected and the transition is legal, so a terminal job never changes and two writers cannot
both win. The record stays small (a few KB): ``paramsJson`` holds the redacted params, large or
kind-private data stays in the kind's own table or S3.
"""

import json
import os
import secrets
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from common.jobs import states

OWNER_INDEX = "ByOwnerIndex"
SCOPE_INDEX = "ByScopeIndex"

# Crockford base32, the ULID alphabet: sorts by time, no ambiguous characters.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
JOB_ID_LENGTH = 26

# A record's open lifetime when nothing finishes it: the TTL is moved to the end time plus the kind's
# retention when the job reaches a terminal state.
OPEN_JOB_MAX_LIFETIME_SECONDS = 30 * 24 * 3600
MAX_PARAMS_JSON_BYTES = 4096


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


def scope_key(database_id: Optional[str], asset_id: Optional[str]) -> Optional[str]:
    if database_id and asset_id:
        return f"{database_id}#{asset_id}"
    return None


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
        "state": state, "createdAt": created, "updatedAt": created,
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
    if state in states.TERMINAL_STATES:
        item["endedAt"] = created
    return item


def terminal_expiry(ended_at: int, retention_days: int) -> int:
    return ended_at + retention_days * 24 * 3600


class JobStore:
    """Reads and conditional writes of the jobs table."""

    def __init__(self, table: Any):
        self.table = table

    def create(self, item: Dict[str, Any]) -> None:
        self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(jobId)")

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        if not is_valid_job_id(job_id):
            return None
        item = self.table.get_item(Key={"jobId": job_id}, ConsistentRead=True).get("Item")
        if not item:
            return None
        if int(item.get("expiresAt", 0)) and int(item["expiresAt"]) < now_epoch():
            return None  # past its TTL and not yet deleted by DynamoDB
        return item

    def update(self, job_id: str, expected_states: Iterable[str], values: Dict[str, Any],
               expected_updated_at: Optional[int] = None) -> Dict[str, Any]:
        """Set ``values`` while the stored state is one of ``expected_states`` (and, when given,
        ``updatedAt`` is unchanged). ``updatedAt`` is always set. Raises :class:`JobNotUpdated`."""
        expected = sorted(expected_states)
        names = {"#s": "state"}
        attrs: Dict[str, Any] = {}
        sets: List[str] = []
        for index, (name, value) in enumerate(sorted({**values, "updatedAt": now_epoch()}.items())):
            names[f"#v{index}"] = name
            attrs[f":v{index}"] = value
            sets.append(f"#v{index} = :v{index}")
        in_list = []
        for index, state in enumerate(expected):
            attrs[f":e{index}"] = state
            in_list.append(f":e{index}")
        condition = f"attribute_exists(jobId) AND #s IN ({', '.join(in_list)})"
        if expected_updated_at is not None:
            attrs[":u"] = expected_updated_at
            condition += " AND updatedAt = :u"
        try:
            result = self.table.update_item(
                Key={"jobId": job_id}, UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=condition, ExpressionAttributeNames=names,
                ExpressionAttributeValues=attrs, ReturnValues="ALL_NEW")
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobNotUpdated(job_id) from error
            raise
        return result.get("Attributes", {})

    def touch_reconciled(self, job_id: str, at: Optional[int] = None) -> None:
        """Record that a reconcile ran, so the next read does not repeat it at once. Best effort:
        a job that moved on meanwhile is left alone."""
        try:
            self.table.update_item(
                Key={"jobId": job_id}, UpdateExpression="SET reconciledAt = :t",
                ConditionExpression="attribute_exists(jobId) AND #s IN (:q, :r)",
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={":t": now_epoch() if at is None else at,
                                           ":q": states.QUEUED, ":r": states.RUNNING})
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def _query(self, index: str, key_condition, filters: List[Any], limit: int,
               start_key: Optional[Dict[str, Any]], max_reads: int = 5
               ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Newest first. A filter is applied after the read, so up to ``max_reads`` reads fill a page;
        the key to resume from is returned when more may follow."""
        items: List[Dict[str, Any]] = []
        key = start_key
        reads = 0
        filter_expression = None
        for condition in filters:
            filter_expression = condition if filter_expression is None else filter_expression & condition
        while reads < max_reads and len(items) < limit:
            args: Dict[str, Any] = {
                "IndexName": index, "KeyConditionExpression": key_condition,
                "ScanIndexForward": False, "Limit": max(limit - len(items), 1) if not filters else limit * 2,
            }
            if filter_expression is not None:
                args["FilterExpression"] = filter_expression
            if key:
                args["ExclusiveStartKey"] = key
            response = self.table.query(**args)
            reads += 1
            batch = response.get("Items", [])
            items.extend(batch)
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
                      scope: Optional[str] = None):
        filters = []
        if kind:
            filters.append(Attr("kind").eq(kind))
        if state:
            filters.append(Attr("state").eq(state))
        if scope:
            filters.append(Attr("scopeKey").eq(scope))
        return self._query(OWNER_INDEX, Key("ownerUserId").eq(owner), filters, limit, start_key)

    def list_by_scope(self, scope: str, limit: int, start_key: Optional[Dict[str, Any]] = None,
                      owner: Optional[str] = None, kind: Optional[str] = None,
                      state: Optional[str] = None):
        filters = []
        if owner:
            filters.append(Attr("ownerUserId").eq(owner))
        if kind:
            filters.append(Attr("kind").eq(kind))
        if state:
            filters.append(Attr("state").eq(state))
        return self._query(SCOPE_INDEX, Key("scopeKey").eq(scope), filters, limit, start_key)

    def count_open(self, owner: str, kind: str, cap: int) -> int:
        """Open jobs of one kind the owner has, counted up to ``cap`` (bounded: at most 5 reads)."""
        filters = [Attr("kind").eq(kind), Attr("state").is_in(sorted(states.OPEN_STATES))]
        items, _ = self._query(OWNER_INDEX, Key("ownerUserId").eq(owner), filters, cap, None)
        return len(items)
