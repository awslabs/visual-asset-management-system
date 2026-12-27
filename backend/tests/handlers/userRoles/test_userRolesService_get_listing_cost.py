# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The user-role listing builds one enforcer per request and groups rows in linear time (#2565).

`get_user_roles` built a `CasbinEnforcer` for every scanned row and grouped rows by userId with a
linear search through the users already collected. The listing still reads the whole table (an
index-backed read is left open in #2565), but the grouping after the read is now linear in the
rows read.

Pinned here:

* **One enforcer per request**, however many rows the table holds, and still one `enforce` call
  per row (each row is still decided).
* **The answer is unchanged.** A walk of every page on the sealed continuation token, for several
  page sizes, is compared page by page with the listing as the per-row-enforcer loop computes it
  (`_reference_pages`, a copy of that grouping, sort and cursor), over a table with multi-role
  users, tied and missing `createdOn` values and rows the caller may not read.
"""

import json

import pytest
from unittest.mock import MagicMock, patch

from backend.backend.handlers.userRoles import userRolesService


_PAGE_LIMIT = 100


def _row(user_id, role_name, created_on=None):
    row = {"userId": {"S": user_id}, "roleName": {"S": role_name}}
    if created_on is not None:
        row["createdOn"] = {"S": created_on}
    return row


class _CountingEnforcer:
    """Allows the route and every row except those of users in `denied`.

    Records which enforcer instances decided rows, and how many rows were decided.
    """

    deciders = set()
    calls = 0
    denied = frozenset()

    def __init__(self, claims_and_roles=None):
        pass

    def enforceAPI(self, event, *args, **kwargs):
        return True

    def enforce(self, obj, action=None, *args, **kwargs):
        type(self).deciders.add(id(self))
        type(self).calls += 1
        return obj["userId"] not in type(self).denied


def _event(max_items, starting_token=None):
    params = {"maxItems": str(max_items), "pageSize": "1000"}
    if starting_token is not None:
        params["startingToken"] = starting_token
    return {
        "requestContext": {"http": {"method": "GET", "path": "/user-roles"},
                           "authorizer": {"lambda": {"vams:tokens": json.dumps(["tester"])}},
                           "requestId": "req"},
        "pathParameters": {},
        "queryStringParameters": params,
        "headers": {},
    }


def _claims_of(event):
    return {"tokens": json.loads(event["requestContext"]["authorizer"]["lambda"]["vams:tokens"]),
            "roles": [], "externalAttributes": [], "mfaEnabled": True}


def _list(rows, max_items, starting_token=None, denied=frozenset()):
    """One request through `lambda_handler`, which binds the token as a deployed Lambda does."""
    paginate_result = MagicMock()
    paginate_result.build_full_result.return_value = {"Items": list(rows)}
    paginator = MagicMock()
    paginator.paginate.return_value = paginate_result
    client = MagicMock()
    client.get_paginator.return_value = paginator

    _CountingEnforcer.deciders = set()
    _CountingEnforcer.calls = 0
    _CountingEnforcer.denied = frozenset(denied)
    with patch.object(userRolesService, "dynamodb_client", client), \
            patch.object(userRolesService, "request_to_claims", _claims_of), \
            patch.object(userRolesService, "CasbinEnforcer", _CountingEnforcer):
        response = userRolesService.lambda_handler(_event(max_items, starting_token), MagicMock())
    assert response["statusCode"] == 200, response
    return json.loads(response["body"])["message"]


def _reference_users(rows, denied=frozenset()):
    """Users in listing order, grouped as the per-row-enforcer loop grouped them."""
    grouped = {"Items": []}
    for raw in rows:
        doc = {k: list(v.values())[0] for k, v in raw.items()}
        if doc["userId"] in denied:
            continue
        for item in grouped["Items"]:
            if item["userId"] == doc["userId"]:
                item["roleName"].append(doc["roleName"])
                break
        else:
            grouped["Items"].append({"userId": doc["userId"], "roleName": [doc["roleName"]],
                                     "createdOn": doc.get("createdOn") or ""})
    return sorted(grouped["Items"], key=lambda x: (x["createdOn"], x["userId"]))


def _reference_pages(rows, max_items, denied=frozenset()):
    """Every page of a walk: (items, whether a NextToken follows), resuming after the last user."""
    users = _reference_users(rows, denied)
    pages, cursor = [], None
    while True:
        remaining = users if cursor is None else \
            [user for user in users if (user["createdOn"], user["userId"]) > cursor]
        page = remaining[:max_items]
        more = len(remaining) > max_items
        pages.append((page, more))
        if not more:
            return pages
        cursor = (page[-1]["createdOn"], page[-1]["userId"])


def _table():
    rows = []
    for n in range(40):
        user = f"u-{n:02d}"
        # Every fifth user shares a timestamp with the next one; every seventh has none.
        created = None if n % 7 == 0 else f"2026-01-01T00:00:{(n - n % 5 // 4):02d}"
        rows.append(_row(user, "viewer", created))
        if n % 3 == 0:
            rows.append(_row(user, "editor", "2027-01-01T00:00:00"))
    # Scan order is not sorted order.
    return rows[::-1]


@pytest.mark.unit
class TestOneEnforcerPerRequest:

    def test_one_enforcer_decides_every_row_of_the_table(self):
        rows = _table()
        payload = _list(rows, max_items=1000)

        assert len(_CountingEnforcer.deciders) == 1, (
            f"{len(_CountingEnforcer.deciders)} enforcers decided {len(rows)} rows; one "
            "request needs one"
        )
        assert _CountingEnforcer.calls == len(rows), "every row must still be decided"
        assert len(payload["Items"]) == 40

    def test_roles_of_one_user_are_grouped_in_role_name_order(self):
        rows = [_row("u-a", "viewer", "2026-01-01"), _row("u-b", "admin", "2026-01-02"),
                _row("u-a", "editor", "2026-01-03")]
        payload = _list(rows, max_items=10)

        assert payload["Items"] == [
            {"userId": "u-b", "roleName": ["admin"], "createdOn": "2026-01-02"},
            {"userId": "u-a", "roleName": ["editor", "viewer"], "createdOn": "2026-01-03"},
        ]

    def test_a_denied_row_is_left_out(self):
        rows = [_row("u-a", "viewer", "2026-01-01"), _row("u-b", "admin", "2026-01-02")]
        payload = _list(rows, max_items=10, denied={"u-b"})

        assert [item["userId"] for item in payload["Items"]] == ["u-a"]


@pytest.mark.unit
class TestTheAnswerIsUnchanged:

    @pytest.mark.parametrize("max_items", [1, 2, 3, 7, 39, 40, 41, 1000])
    @pytest.mark.parametrize("denied", [frozenset(), frozenset({"u-03", "u-10", "u-11"})])
    def test_every_page_matches_the_per_row_enforcer_listing(self, max_items, denied):
        rows = _table()
        want = _reference_pages(rows, max_items, denied)
        token = None
        for number, (want_items, want_more) in enumerate(want, start=1):
            got = _list(rows, max_items, token, denied)
            assert got["Items"] == want_items, f"page {number} differs"
            assert ("NextToken" in got) == want_more, f"page {number}: NextToken presence differs"
            token = got.get("NextToken")
        assert token is None
        assert len(want) <= _PAGE_LIMIT
