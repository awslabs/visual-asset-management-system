# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The user-role listing builds one enforcer per request and pages without rescanning its list (#2565).

`get_user_roles` built a `CasbinEnforcer` for every scanned row, grouped rows by userId with a
linear search through the users already collected, and cut the page by removing items from the
list one at a time. The listing still reads the whole table (an index-backed read is left open in
#2565), but the work after the read is now linear in the rows read.

Pinned here:

* **One enforcer per request**, however many rows the table holds, and still one `enforce` call
  per row (each row is still decided).
* **The answer is unchanged.** A walk of every page, for several page sizes and starting tokens,
  is compared with the listing as the previous implementation computed it (`_reference_listing`,
  a copy of that code), over a table with multi-role users, tied and missing `createdOn` values
  and rows the caller may not read.
"""

import json

import pytest
from unittest.mock import MagicMock, patch

from backend.backend.handlers.userRoles import userRolesService


def _row(user_id, role_name, created_on=None):
    row = {"userId": {"S": user_id}, "roleName": {"S": role_name}}
    if created_on is not None:
        row["createdOn"] = {"S": created_on}
    return row


class _CountingEnforcer:
    """Permits every row except those of users in `denied`, and counts constructions and calls."""

    constructed = 0
    calls = 0
    denied = frozenset()

    def __init__(self, claims_and_roles):
        type(self).constructed += 1

    def enforce(self, obj, action):
        type(self).calls += 1
        return obj["userId"] not in type(self).denied


def _list(rows, max_items, starting_token=None, denied=frozenset()):
    paginate_result = MagicMock()
    paginate_result.build_full_result.return_value = {"Items": list(rows)}
    paginator = MagicMock()
    paginator.paginate.return_value = paginate_result
    client = MagicMock()
    client.get_paginator.return_value = paginator

    _CountingEnforcer.constructed = 0
    _CountingEnforcer.calls = 0
    _CountingEnforcer.denied = frozenset(denied)
    params = {"maxItems": str(max_items), "pageSize": "1000"}
    if starting_token is not None:
        params["startingToken"] = starting_token
    event = {
        "requestContext": {"http": {"method": "GET", "path": "/user-roles"}},
        "pathParameters": None,
        "queryStringParameters": params,
        "headers": {"authorization": "Bearer test-token"},
    }
    saved_claims = userRolesService.claims_and_roles
    with patch.object(userRolesService, "dynamodb_client", client), \
            patch.object(userRolesService, "CasbinEnforcer", _CountingEnforcer):
        userRolesService.claims_and_roles = {"tokens": ["tester"]}
        try:
            response = userRolesService.handle_get_request(event)
        finally:
            userRolesService.claims_and_roles = saved_claims
    assert response["statusCode"] == 200, response
    return json.loads(response["body"])["message"]


def _reference_listing(rows, max_items, starting_token=None, denied=frozenset()):
    """The listing as the implementation before #2565 computed it (grouping, sort and paging)."""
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
    grouped["Items"].sort(key=lambda x: (x["createdOn"], x["userId"]))
    if starting_token:
        for item in grouped["Items"][:]:
            if item["createdOn"] != starting_token:
                grouped["Items"].remove(item)
            else:
                break
    next_is_token = False
    removing = False
    count = 0
    for item in grouped["Items"][:]:
        count += 1
        if next_is_token:
            grouped["NextToken"] = item["createdOn"]
            next_is_token = False
            removing = True
        if removing:
            grouped["Items"].remove(item)
        if count == int(max_items):
            next_is_token = True
    return grouped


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

    def test_the_enforcer_is_built_once_for_the_whole_table(self):
        rows = _table()
        payload = _list(rows, max_items=1000)

        assert _CountingEnforcer.constructed == 1, (
            f"{_CountingEnforcer.constructed} enforcers were built for {len(rows)} rows; one "
            "request needs one"
        )
        assert _CountingEnforcer.calls == len(rows), "every row must still be decided"
        assert len(payload["Items"]) == 40

    def test_roles_of_one_user_are_grouped_in_scan_order(self):
        rows = [_row("u-a", "viewer", "2026-01-01"), _row("u-b", "admin", "2026-01-02"),
                _row("u-a", "editor", "2026-01-03")]
        payload = _list(rows, max_items=10)

        assert payload["Items"] == [
            {"userId": "u-a", "roleName": ["viewer", "editor"], "createdOn": "2026-01-01"},
            {"userId": "u-b", "roleName": ["admin"], "createdOn": "2026-01-02"},
        ]

    def test_a_denied_row_is_left_out(self):
        rows = [_row("u-a", "viewer", "2026-01-01"), _row("u-b", "admin", "2026-01-02")]
        payload = _list(rows, max_items=10, denied={"u-b"})

        assert [item["userId"] for item in payload["Items"]] == ["u-a"]


@pytest.mark.unit
class TestTheAnswerIsUnchanged:

    @pytest.mark.parametrize("max_items", [1, 2, 3, 7, 39, 40, 41, 1000])
    @pytest.mark.parametrize("denied", [frozenset(), frozenset({"u-03", "u-10", "u-11"})])
    def test_every_page_matches_the_previous_implementation(self, max_items, denied):
        rows = _table()
        token = None
        for _page in range(100):
            got = _list(rows, max_items, token, denied)
            want = _reference_listing(rows, max_items, token, denied)
            assert got == want, f"page from token {token!r} differs"
            token = got.get("NextToken")
            if not token:
                break

    @pytest.mark.parametrize("token", ["2026-01-01T00:00:05", "2027-01-01T00:00:00", "no-such-token"])
    def test_a_starting_token_gives_the_same_page(self, token):
        rows = _table()
        assert _list(rows, 4, token) == _reference_listing(rows, 4, token)
