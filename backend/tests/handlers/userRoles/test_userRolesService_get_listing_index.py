# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The user-role listing reads a page from the listing index instead of scanning the table.

`get_user_roles` used to scan and group the whole table on every request. It now Queries
UserRolesByCreatedOnGSI (constant partition `allListPartition`, sort `userListKey` =
`<createdOn>#<userId>`), so the work follows the page. These suites run the real handler against an
in-memory table with that index (`_FakeTable`) and pin:

* the answer is the one the scan listing gives, page by page, for tables above one index page and
  above 10,000 rows, and a continuation token issued by either path is read by the other;
* the cost of a page does not grow with the table;
* rows without the index attributes (a table from before the index, or written by an older release
  during a deploy) are given them, and the request that finds them lists by scan;
* an index that cannot be queried falls back to the scan;
* authorization is unchanged: every row is decided by Casbin, the index attributes are not part of the
  object decided, and nothing a caller may not read reaches the response or the token.
"""

import json
import time

import pytest
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from backend.backend.handlers.userRoles import userRolesService
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing

_SER = TypeSerializer()
_DES = TypeDeserializer()
_PAGE_LIMIT = 100000


def _typed(row):
    return {k: _SER.serialize(v) for k, v in row.items()}


def _plain(row):
    return {k: _DES.deserialize(v) for k, v in row.items()}


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Query")


class _FakeTable:
    """The user-roles table and its listing index, behind the low-level client calls the handler makes."""

    def __init__(self, rows=(), index_enabled=True, scan_page_rows=1000):
        self.rows = {}
        for row in rows:
            self.rows[(row["userId"], row["roleName"])] = dict(row)
        self.index_enabled = index_enabled
        self.index_queries = 0
        self.index_rows_returned = 0
        self.scans = 0
        self.full_scans = 0
        self.updates = 0
        self.index_page_rows = 1000
        self.scan_page_rows = scan_page_rows

    # -- helpers
    def _index_rows(self):
        rows = [r for r in self.rows.values() if "userListKey" in r and "allListPartition" in r]
        # Rows sharing a sort value come back in no set order; reverse role name order here, so a
        # listing that relied on the table's role name order would fail.
        rows = sorted(rows, key=lambda r: r["roleName"], reverse=True)
        return sorted(rows, key=lambda r: r["userListKey"])

    @staticmethod
    def _page(sorted_rows, key_of, limit, start):
        begin = 0
        if start is not None:
            begin = next(i for i, r in enumerate(sorted_rows) if key_of(r) == start) + 1
        page = sorted_rows[begin:begin + limit]
        more = begin + limit < len(sorted_rows)
        return page, (key_of(page[-1]) if page and more else None)

    @staticmethod
    def _check_expression_names(kw, *expressions):
        """DynamoDB answers ValidationException for a name or value no expression uses."""
        text = " ".join(kw.get(e, "") for e in expressions)
        for name in kw.get("ExpressionAttributeNames", {}):
            if name not in text:
                raise _client_error("ValidationException")
        for value in kw.get("ExpressionAttributeValues", {}):
            if value not in text:
                raise _client_error("ValidationException")

    # -- client surface
    def query(self, **kw):
        self._check_expression_names(kw, "KeyConditionExpression", "FilterExpression")
        values = {k: list(v.values())[0] for k, v in kw["ExpressionAttributeValues"].items()}
        if kw.get("IndexName"):
            if not self.index_enabled:
                raise _client_error("ValidationException")
            self.index_queries += 1
            rows = [r for r in self._index_rows() if r["allListPartition"] == values[":p"]]
            if ":c" in values:
                rows = [r for r in rows if r["userListKey"] > values[":c"]]
            limit = kw.get("Limit", self.index_page_rows)
            start = kw.get("ExclusiveStartKey")
            start = (start["userId"]["S"], start["roleName"]["S"]) if start else None
            page, last = self._page(rows, lambda r: (r["userId"], r["roleName"]), limit, start)
            self.index_rows_returned += len(page)
            out = {"Items": [_typed(r) for r in page]}
            if last:
                out["LastEvaluatedKey"] = {"userId": {"S": last[0]}, "roleName": {"S": last[1]}}
            return out
        user_id = values[":id"]
        rows = sorted((r for r in self.rows.values() if r["userId"] == user_id), key=lambda r: r["roleName"])
        return {"Items": [_typed(r) for r in rows]}

    def scan(self, **kw):
        self._check_expression_names(kw, "FilterExpression", "ProjectionExpression")
        self.scans += 1
        assert kw.get("FilterExpression") == "attribute_not_exists(#k)"
        rows = sorted(self.rows.values(), key=lambda r: (r["userId"], r["roleName"]))
        start = kw.get("ExclusiveStartKey")
        start = (start["userId"]["S"], start["roleName"]["S"]) if start else None
        limit = min(kw.get("Limit", self.scan_page_rows), self.scan_page_rows)
        page, last = self._page(rows, lambda r: (r["userId"], r["roleName"]), limit, start)
        items = [{"userId": {"S": r["userId"]}} for r in page if "userListKey" not in r]
        out = {"Items": items, "ScannedCount": len(page)}
        if last:
            out["LastEvaluatedKey"] = {"userId": {"S": last[0]}, "roleName": {"S": last[1]}}
        return out

    def update_item(self, **kw):
        self._check_expression_names(kw, "UpdateExpression", "ConditionExpression")
        key = (kw["Key"]["userId"]["S"], kw["Key"]["roleName"]["S"])
        row = self.rows.get(key)
        if row is None or "userListKey" in row:
            raise _client_error("ConditionalCheckFailedException")
        row["allListPartition"] = kw["ExpressionAttributeValues"][":p"]["S"]
        row["userListKey"] = kw["ExpressionAttributeValues"][":k"]["S"]
        self.updates += 1

    def get_paginator(self, name):
        assert name == "scan"
        table = self

        class _Paginator:
            def paginate(self, **kw):
                result = MagicMock()
                table.full_scans += 1
                result.build_full_result.return_value = {
                    "Items": [_typed(r) for r in sorted(table.rows.values(),
                                                         key=lambda r: (r["userId"], r["roleName"]))]}
                return result

        return _Paginator()


class _Enforcer:
    """Allows the route and every row except those of users in `denied`; records the objects decided."""

    denied = frozenset()
    decided = []

    def __init__(self, claims_and_roles=None):
        pass

    def enforceAPI(self, event, *args, **kwargs):
        return True

    def enforce(self, obj, action=None, *args, **kwargs):
        type(self).decided.append(dict(obj))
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


def _row(user, role, created_on="2026-01-01T00:00:00", indexed=True):
    row = {"userId": user, "roleName": role}
    if created_on is not None:
        row["createdOn"] = created_on
    if indexed:
        row["allListPartition"] = "userRole"
        row["userListKey"] = f"{created_on or ''}#{user}"
    return row


@pytest.fixture(autouse=True)
def _fresh_index_check():
    userRolesService._index_check.update(verified_at=None, scan_position=None)
    _Enforcer.denied = frozenset()
    _Enforcer.decided = []
    yield
    userRolesService._index_check.update(verified_at=None, scan_position=None)


def _call(table, max_items, token=None, denied=frozenset(), expect=200):
    _Enforcer.denied = frozenset(denied)
    _Enforcer.decided = []
    with patch.object(userRolesService, "dynamodb_client", table), \
            patch.object(userRolesService, "user_roles_table_name", "user-roles"), \
            patch.object(userRolesService, "request_to_claims", _claims_of), \
            patch.object(userRolesService, "CasbinEnforcer", _Enforcer):
        response = userRolesService.lambda_handler(_event(max_items, token), MagicMock())
    assert response["statusCode"] == expect, response
    return json.loads(response["body"])["message"]


def _walk(table, max_items, denied=frozenset()):
    pages, token, users = [], None, []
    while True:
        page = _call(table, max_items, token, denied)
        pages.append(page)
        users.extend(page["Items"])
        token = page.get("NextToken")
        if not token:
            return users, pages
        assert len(pages) < _PAGE_LIMIT, "the walk did not end"


def _scan_listing(table, max_items, denied=frozenset()):
    """The same table listed by the scan path, the reference the index listing must equal."""
    with patch.object(userRolesService, "_check_index_coverage", return_value="healed"):
        return _walk(table, max_items, denied)


def _big_table(users, roles_every=3):
    rows = []
    for n in range(users):
        user = f"u-{n:06d}"
        created = None if n % 11 == 0 else f"2026-01-01T00:{(n // 600) % 60:02d}:{(n // 10) % 60:02d}"
        rows.append(_row(user, "viewer", created))
        if n % roles_every == 0:
            rows.append(_row(user, "editor", created))
    return rows


@pytest.mark.unit
class TestIndexListingEqualsTheScanListing:

    @pytest.mark.parametrize("max_items", [1, 2, 7, 100, 1000])
    @pytest.mark.parametrize("denied", [frozenset(), frozenset({"u-000003", "u-000010", "u-000011"})])
    def test_every_page_matches_the_scan_listing(self, max_items, denied):
        table = _FakeTable(_big_table(60))
        want, want_pages = _scan_listing(table, max_items, denied)
        got, got_pages = _walk(table, max_items, denied)

        assert table.index_queries > 0, "the index was not used, so this compares the scan with itself"
        assert [p["Items"] for p in got_pages] == [p["Items"] for p in want_pages]
        assert [("NextToken" in p) for p in got_pages] == [("NextToken" in p) for p in want_pages]
        assert len(got) == len({u["userId"] for u in got}), "a user was returned twice"

    def test_above_ten_thousand_rows_every_user_is_returned_once_in_order(self):
        table = _FakeTable(_big_table(12000))
        assert len(table.rows) > 10000

        users, pages = _walk(table, 500)

        assert len(users) == 12000
        assert len({u["userId"] for u in users}) == 12000
        order = [(u["createdOn"], u["userId"]) for u in users]
        assert order == sorted(order)
        assert len(pages) == 24
        assert table.full_scans == 0, "the table was scanned"

    def test_a_user_whose_rows_span_two_index_pages_is_returned_with_every_role(self):
        table = _FakeTable([_row("u-a", f"role-{n:03d}") for n in range(30)] + [_row("u-b", "viewer", "2027-01-01")])
        table.index_page_rows = 7

        with patch.object(userRolesService, "USER_LIST_QUERY_PAGE_ROWS", 7):
            users, _pages = _walk(table, 10)

        assert [u["userId"] for u in users] == ["u-a", "u-b"]
        assert users[0]["roleName"] == [f"role-{n:03d}" for n in range(30)], "roles not in role name order"

    def test_a_token_from_the_scan_listing_continues_on_the_index_and_back(self):
        table = _FakeTable(_big_table(40))
        want, _ = _scan_listing(table, 5)

        with patch.object(userRolesService, "_check_index_coverage", return_value="healed"):
            first = _call(table, 5)
        second = _call(table, 5, first["NextToken"])
        with patch.object(userRolesService, "_check_index_coverage", return_value="healed"):
            third = _call(table, 5, second["NextToken"])

        assert first["Items"] + second["Items"] + third["Items"] == want[:15]
        assert table.index_queries > 0

    def test_users_sharing_createdOn_are_each_returned_once_at_maxItems_1(self):
        table = _FakeTable([_row("vams-system", "admin", "2026-12-03T00:00:00.000Z"),
                            _row("admin-user", "admin", "2026-12-03T00:00:00.000Z")])

        users, _pages = _walk(table, 1)

        assert [u["userId"] for u in users] == ["admin-user", "vams-system"]


@pytest.mark.unit
class TestPageCostFollowsThePageNotTheTable:

    @pytest.mark.parametrize("users", [200, 12000])
    def test_first_page_reads_and_decides_only_what_it_needs(self, users):
        table = _FakeTable(_big_table(users))

        page = _call(table, 50)

        assert len(page["Items"]) == 50 and page["NextToken"]
        assert table.index_queries >= 1
        assert table.full_scans == 0, "the first page was listed by scan"
        assert table.index_rows_returned <= 1000, "the page read more than one index page"
        assert len(_Enforcer.decided) < 100, f"{len(_Enforcer.decided)} rows decided for 50 users"

    def test_a_late_page_costs_what_the_first_page_costs(self):
        table = _FakeTable(_big_table(12000))
        first = _call(table, 50)
        first_decided = len(_Enforcer.decided)
        token = first["NextToken"]
        for _ in range(100):
            page = _call(table, 50, token)
            token = page["NextToken"]

        assert len(_Enforcer.decided) <= first_decided + 5

    def test_a_request_stops_after_the_row_budget_with_a_token_that_continues(self):
        rows = [_row(f"h-{n:05d}", "viewer", "2026-01-01T00:00:00") for n in range(300)]
        rows += [_row("z-open", "viewer", "2027-01-01T00:00:00")]
        hidden = {r["userId"] for r in rows if r["userId"].startswith("h-")}
        table = _FakeTable(rows)

        with patch.object(userRolesService, "USER_LIST_MAX_ROWS_PER_REQUEST", 50):
            users, pages = _walk(table, 10, denied=hidden)

        assert [u["userId"] for u in users] == ["z-open"]
        assert len(pages) > 1, "the budget never ended a request early"
        assert max(len(p["Items"]) for p in pages) <= 1


@pytest.mark.unit
class TestRowsNotYetInTheIndex:

    def _unindexed(self):
        return _FakeTable([_row(f"u-{n}", "viewer", f"2026-01-01T00:00:0{n}", indexed=False) for n in range(5)]
                          + [_row("u-multi", "viewer", "2026-01-01T00:00:09", indexed=False),
                             _row("u-multi", "admin", "2026-02-01T00:00:00", indexed=False)])

    def test_the_request_that_finds_them_lists_by_scan_and_gives_them_the_attributes(self):
        table = self._unindexed()

        page = _call(table, 100)

        assert [u["userId"] for u in page["Items"]] == [f"u-{n}" for n in range(5)] + ["u-multi"]
        assert table.full_scans == 1, "the healing request did not list by scan"
        assert table.index_queries == 0
        assert all(r.get("userListKey") for r in table.rows.values())
        # A multi-role user keeps the key its first row (by role name) gives it, on every row.
        assert {r["userListKey"] for r in table.rows.values() if r["userId"] == "u-multi"} == {
            "2026-02-01T00:00:00#u-multi"}

    def test_the_next_request_lists_from_the_index(self):
        table = self._unindexed()
        first = _call(table, 100)
        table.full_scans = 0

        second = _call(table, 100)

        assert second == first
        assert table.full_scans == 0 and table.index_queries > 0

    def test_a_verified_table_is_not_scanned_again_inside_the_ttl(self):
        table = _FakeTable(_big_table(30))
        _call(table, 10)
        scans = table.scans

        _call(table, 10)
        _call(table, 10)

        assert table.scans == scans == 1

    def test_the_check_is_repeated_after_the_ttl(self):
        table = _FakeTable(_big_table(30))
        _call(table, 10)
        userRolesService._index_check["verified_at"] = time.monotonic() - 10_000

        _call(table, 10)

        assert table.scans == 2

    def test_a_row_deleted_before_it_is_healed_is_not_recreated(self):
        table = _FakeTable([_row("u-gone", "viewer", indexed=False)])
        real_query = table.query

        def query_then_delete(**kw):
            out = real_query(**kw)
            table.rows.clear()
            return out

        table.query = query_then_delete
        with patch.object(userRolesService, "dynamodb_client", table), \
                patch.object(userRolesService, "user_roles_table_name", "user-roles"):
            userRolesService._heal_user("u-gone")

        assert table.rows == {}
        assert table.updates == 0

    def test_a_scan_over_several_pages_heals_all_of_them(self):
        table = _FakeTable([_row(f"u-{n:04d}", "viewer", "2026-01-01T00:00:00", indexed=False) for n in range(3500)],
                           scan_page_rows=1000)

        page = _call(table, 5000)

        assert len(page["Items"]) == 3500
        assert all(r.get("userListKey") for r in table.rows.values())
        assert table.full_scans == 1

    def test_the_request_that_heals_a_large_table_lists_from_the_index(self):
        """A scan listing of a large table can outlast the API timeout, so it is not used."""
        table = _FakeTable([_row(f"u-{n:04d}", "viewer", "2026-01-01T00:00:00", indexed=False) for n in range(300)])

        with patch.object(userRolesService, "USER_LIST_HEALED_SCAN_MAX_ROWS", 100):
            page = _call(table, 1000)

        assert all(r.get("userListKey") for r in table.rows.values())
        assert table.full_scans == 0 and table.index_queries > 0
        assert len(page["Items"]) == 300

    def test_a_request_out_of_time_lists_from_the_index_and_the_next_one_continues(self):
        table = _FakeTable([_row(f"u-{n:04d}", "viewer", "2026-01-01T00:00:00", indexed=False) for n in range(200)])

        with patch.object(userRolesService, "USER_LIST_VERIFY_BUDGET_SECONDS", -1), \
                patch.object(userRolesService, "USER_LIST_HEAL_BATCH", 25):
            first = _call(table, 1000)
            healed_first = table.updates
            second = _call(table, 1000)

        assert healed_first == 25
        assert table.full_scans == 0, "a request out of time listed by scan"
        assert len(first["Items"]) == 25
        assert len(second["Items"]) == 50
        assert table.updates == 50

    def test_given_enough_requests_every_user_is_listed(self):
        table = _FakeTable([_row(f"u-{n:04d}", "viewer", "2026-01-01T00:00:00", indexed=False) for n in range(120)])

        with patch.object(userRolesService, "USER_LIST_VERIFY_BUDGET_SECONDS", -1), \
                patch.object(userRolesService, "USER_LIST_HEAL_BATCH", 25):
            sizes = [len(_call(table, 1000)["Items"]) for _ in range(8)]

        assert sizes[-1] == 120
        assert all(r.get("userListKey") for r in table.rows.values())


@pytest.mark.unit
class TestIndexUnavailable:

    @pytest.mark.parametrize("code", ["ValidationException", "ResourceNotFoundException"])
    def test_a_missing_index_falls_back_to_the_scan_with_the_same_answer(self, code):
        table = _FakeTable(_big_table(30))
        want, _ = _scan_listing(table, 7)
        table.index_enabled = False

        got, _pages = _walk(table, 7)

        assert got == want
        assert table.full_scans > 0

    def test_another_query_failure_is_an_error_not_a_silent_scan(self):
        table = _FakeTable(_big_table(5))
        table.query = MagicMock(side_effect=_client_error("ProvisionedThroughputExceededException"))

        _call(table, 5, expect=400)

    def test_a_failing_check_falls_back_to_the_scan(self):
        table = _FakeTable(_big_table(5))
        table.scan = MagicMock(side_effect=_client_error("AccessDeniedException"))

        page = _call(table, 5)

        assert len(page["Items"]) == 5 and table.full_scans == 1


@pytest.mark.unit
class TestAuthorizationIsUnchanged:

    def test_every_row_returned_by_the_index_is_decided_without_the_index_attributes(self):
        table = _FakeTable(_big_table(10))

        _call(table, 100)

        assert _Enforcer.decided, "nothing was decided"
        for obj in _Enforcer.decided:
            assert obj["object__type"] == "userRole"
            assert "allListPartition" not in obj and "userListKey" not in obj
            assert {"userId", "roleName"} <= set(obj)

    def test_a_denied_row_is_not_listed_and_does_not_count_toward_the_page(self):
        rows = [_row("u-a", "viewer", "2026-01-01"), _row("u-b", "viewer", "2026-01-02"),
                _row("u-c", "viewer", "2026-01-03"), _row("u-d", "viewer", "2026-01-04")]
        table = _FakeTable(rows)

        page = _call(table, 2, denied={"u-b"})

        assert [u["userId"] for u in page["Items"]] == ["u-a", "u-c"]
        assert "u-b" not in json.dumps(page)

    def test_only_the_readable_roles_of_a_user_are_listed(self):
        class _RoleEnforcer(_Enforcer):
            def enforce(self, obj, action=None, *args, **kwargs):
                type(self).decided.append(dict(obj))
                return obj["roleName"] != "secret"

        table = _FakeTable([_row("u-a", "admin"), _row("u-a", "secret"), _row("u-b", "secret")])
        with patch.object(userRolesService, "dynamodb_client", table), \
                patch.object(userRolesService, "user_roles_table_name", "user-roles"), \
                patch.object(userRolesService, "request_to_claims", _claims_of), \
                patch.object(userRolesService, "CasbinEnforcer", _RoleEnforcer):
            response = userRolesService.lambda_handler(_event(10), MagicMock())

        items = json.loads(response["body"])["message"]["Items"]
        assert items == [{"userId": "u-a", "roleName": ["admin"], "createdOn": "2026-01-01T00:00:00"}]

    def test_a_caller_with_no_identity_lists_nothing_and_reads_nothing(self):
        table = _FakeTable(_big_table(5))
        _Enforcer.denied = frozenset()
        with patch.object(userRolesService, "dynamodb_client", table), \
                patch.object(userRolesService, "user_roles_table_name", "user-roles"), \
                patch.object(userRolesService, "CasbinEnforcer", _Enforcer):
            userRolesService.claims_and_roles = {"tokens": []}
            result = userRolesService.get_user_roles({"maxItems": "10"})

        assert result == {"Items": []}
        assert table.index_queries == 0 and table.full_scans == 0 and table.scans == 0

    def test_the_token_is_sealed_and_names_no_user_the_caller_cannot_read(self):
        rows = [_row("u-secret-1", "viewer", "2026-01-01"), _row("u-open-1", "viewer", "2026-01-02"),
                _row("u-secret-2", "viewer", "2026-01-03"), _row("u-open-2", "viewer", "2026-01-04")]
        table = _FakeTable(rows)

        first = _call(table, 1, denied={"u-secret-1", "u-secret-2"})

        assert [u["userId"] for u in first["Items"]] == ["u-open-1"]
        assert_token_reveals_nothing(first["NextToken"], "u-secret-1", "u-secret-2", "2026-01-03")

    def test_a_token_that_is_not_ours_is_refused_before_any_table_read(self):
        table = _FakeTable(_big_table(5))
        table.query = MagicMock()
        table.scan = MagicMock()

        _call(table, 5, token="not-a-token", expect=400)

        table.query.assert_not_called()
        table.scan.assert_not_called()


@pytest.mark.unit
class TestWritersSetTheIndexAttributes:

    def _service(self, table):
        table_obj = MagicMock()
        written = []
        batch = MagicMock()
        batch.__enter__.return_value = batch
        batch.put_item.side_effect = lambda Item: written.append(Item)
        table_obj.batch_writer.return_value = batch
        return table_obj, written

    def _create(self, table, user, roles):
        table_obj, written = self._service(table)
        request = userRolesService.CreateUserRolesRequestModel(userId=user, roleName=roles)
        with patch.object(userRolesService, "dynamodb_client", table), \
                patch.object(userRolesService, "user_roles_table_name", "user-roles"), \
                patch.object(userRolesService, "user_roles_table", table_obj), \
                patch.object(userRolesService, "validate_roles_exist_strict"), \
                patch.object(userRolesService, "CasbinEnforcer", _Enforcer):
            userRolesService.create_user_roles(request, {"tokens": ["tester"]})
        return written

    def test_a_new_user_gets_the_key_of_its_createdOn(self):
        written = self._create(_FakeTable(), "u-new", ["viewer", "editor"])

        assert len(written) == 2
        keys = {w["userListKey"] for w in written}
        assert len(keys) == 1
        created = written[0]["createdOn"]
        assert keys == {f"{created}#u-new"}
        assert {w["allListPartition"] for w in written} == {"userRole"}

    def test_a_role_added_to_an_existing_user_takes_the_users_key(self):
        table = _FakeTable([_row("u-old", "viewer", "2020-05-05T00:00:00")])

        written = self._create(table, "u-old", ["admin"])

        assert [w["userListKey"] for w in written] == ["2020-05-05T00:00:00#u-old"]
        assert written[0]["createdOn"] > "2020-05-05T00:00:00"

    def test_a_role_added_to_a_user_not_yet_in_the_index_takes_the_key_the_heal_gives(self):
        table = _FakeTable([_row("u-old", "viewer", "2020-05-05T00:00:00", indexed=False)])

        written = self._create(table, "u-old", ["admin"])

        assert [w["userListKey"] for w in written] == ["2020-05-05T00:00:00#u-old"]

    def test_the_update_path_gives_new_rows_the_users_key(self):
        table = _FakeTable([_row("u-old", "viewer", "2020-05-05T00:00:00")])
        table_obj, written = self._service(table)
        request = userRolesService.UpdateUserRolesRequestModel(userId="u-old", roleName=["viewer", "admin"])
        with patch.object(userRolesService, "dynamodb_client", table), \
                patch.object(userRolesService, "user_roles_table_name", "user-roles"), \
                patch.object(userRolesService, "user_roles_table", table_obj), \
                patch.object(userRolesService, "validate_roles_exist_strict"), \
                patch.object(userRolesService, "CasbinEnforcer", _Enforcer):
            userRolesService.update_user_roles(request, {"tokens": ["tester"]})

        assert [(w["roleName"], w["userListKey"]) for w in written] == [("admin", "2020-05-05T00:00:00#u-old")]
