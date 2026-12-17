# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The user-role listing tolerates a row stored without `createdOn`, orders totally, and pages
each user exactly once on a sealed continuation token (#2554).

`get_user_roles` scans the whole user-roles table and groups it by userId. Every writer in this
repo sets `createdOn` -- both create paths and the CDK auth-defaults seeds -- but rows without it
exist in the field (operator-inserted, or a pre-V2 vintage table), and the grouping loop read the
attribute directly. One such row therefore failed the request for EVERY caller: the read is a
whole-table scan feeding one shared loop, so there is no partial result and no in-product
workaround, and role assignment is how VAMS grants access.

Three properties are pinned, and they are separable defects:

* **A row without the attribute does not fail the listing.** The absent value takes a default.
* **The default is a CONSTANT.** The order is `(createdOn, userId)` and the continuation token
  carries the position of the last user returned. A default computed per request (a timestamp of
  now) would move the defaulted users in the order between two requests, so a walk would skip or
  repeat them. The default is asserted to be identical across two separate requests rather than
  asserted to equal a literal, because it is the stability that matters.
* **The default is not `None`.** A bare `.get("createdOn")` -- the idiom the sibling
  `roleService.py` uses -- is not sufficient here, because roleService never sorts by the value
  and this listing does: `sorted` raises `TypeError: '<' not supported between instances of 'str'
  and 'NoneType'` on a mixed page, which converts one failure into another. A row carrying an
  explicit DynamoDB NULL exercises that path.

Separately, the ordering must be TOTAL. `createdOn` is not unique -- the grouping keeps the first
row's value per userId and nothing stops two users sharing a timestamp -- and a single-key sort is
merely stable, so tied users come back in whatever order the scan happened to return them. Across
two requests that order can differ, which by itself skips or repeats users at a page boundary.
`TestOrderingIsTotal` presents the same two tied users in both scan orders and requires one
answer; that case is independent of `createdOn` being absent and fails on its own.

Every case is paired with a positive control, because a listing that returned nothing at all
would satisfy several of the assertions above on its own.

Paging (#2554). The token used to be the `createdOn` of the next user, and a request resumed at
the first user whose value equalled it. `createdOn` is not unique (the two CDK seeds share one),
so a walk with a small `maxItems` repeated users or returned the same page forever, a token that
matched nothing returned an empty page that read as the end of the list, and a page boundary
inside the defaulted rows emitted an empty token. The token is now sealed by `common.pagingToken`
(bound to the caller and the route, 24 hours) and carries the `(createdOn, userId)` of the last
user returned; the next page starts strictly after it. `TestPagingOnTheSealedToken` drives this
through `lambda_handler`, which binds the request as a deployed Lambda does.
"""

import json

import pytest
from unittest.mock import MagicMock, patch

from boto3.dynamodb.types import TypeDeserializer

from common import pagingToken
from backend.backend.handlers.userRoles import userRolesService
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing, cursor_of, token_for


_TOKENS = ["tester"]

#: Distinct, ordered timestamps. Spelled out rather than generated so the expected page
#: boundaries below can be read off the fixture.
_T1 = "2026-01-01T00:00:01"
_T2 = "2026-01-01T00:00:02"
_T3 = "2026-01-01T00:00:03"


def _row(user_id, role_name, created_on="__omit__"):
    """One raw, DynamoDB-typed user-role row as the low-level scan returns it.

    `created_on="__omit__"` omits the attribute entirely -- the legacy shape. `None` stores an
    explicit DynamoDB NULL, which deserializes to Python `None`.
    """
    row = {"userId": {"S": user_id}, "roleName": {"S": role_name}}
    if created_on is None:
        row["createdOn"] = {"NULL": True}
    elif created_on != "__omit__":
        row["createdOn"] = {"S": created_on}
    return row


class _AllowAllEnforcer:
    """A CasbinEnforcer stand-in that permits every object, and counts what it was asked.

    The count is what keeps these tests non-vacuous: it proves the scan stub was consumed and
    the grouping loop actually ran over every raw row, rather than the listing having been
    short-circuited somewhere above it.
    """

    calls = 0

    def __init__(self, claims_and_roles):
        pass

    def enforce(self, obj, action):
        type(self).calls += 1
        return True

    def enforceAPI(self, event):
        return True


def _event(max_items=100, starting_token=None):
    params = {"maxItems": str(max_items), "pageSize": "1000"}
    if starting_token is not None:
        params["startingToken"] = starting_token
    return {
        "requestContext": {"http": {"method": "GET", "path": "/user-roles"}},
        "pathParameters": None,
        "queryStringParameters": params,
        "headers": {"authorization": "Bearer test-token"},
    }


def _list_user_roles(rows, max_items=100, starting_token=None):
    """Run the GET request handler against a scanned page of `rows`.

    Returns (statusCode, the listing payload). The handler wraps the result in the legacy
    `{"message": ...}` envelope, which is unwrapped here so the assertions read against the
    listing itself.
    """
    paginate_result = MagicMock()
    paginate_result.build_full_result.return_value = {"Items": list(rows)}
    paginator = MagicMock()
    paginator.paginate.return_value = paginate_result
    client = MagicMock()
    client.get_paginator.return_value = paginator

    _AllowAllEnforcer.calls = 0
    saved_claims = userRolesService.claims_and_roles
    with patch.object(userRolesService, "dynamodb_client", client), \
            patch.object(userRolesService, "CasbinEnforcer", _AllowAllEnforcer):
        userRolesService.claims_and_roles = {"tokens": list(_TOKENS)}
        try:
            response = userRolesService.handle_get_request(
                _event(max_items=max_items, starting_token=starting_token)
            )
        finally:
            userRolesService.claims_and_roles = saved_claims

    body = json.loads(response["body"])
    return response["statusCode"], body.get("message")


def _user_ids(payload):
    return [item["userId"] for item in payload["Items"]]


@pytest.mark.unit
class TestALegacyRowDoesNotFailTheListing:
    """One row without `createdOn` must not remove the page for everybody."""

    def test_missing_attribute_is_tolerated(self):
        rows = [
            _row("u-legacy", "admin"),
            _row("u-a", "editor", _T1),
            _row("u-b", "viewer", _T2),
        ]

        status, payload = _list_user_roles(rows)

        assert status == 200, (
            f"one user-role row without createdOn failed the whole listing: {payload}"
        )
        assert set(_user_ids(payload)) == {"u-legacy", "u-a", "u-b"}, (
            f"the legacy row was dropped rather than defaulted: {payload}"
        )
        assert _AllowAllEnforcer.calls == len(rows), (
            "the grouping loop did not run over every scanned row, so this test does not "
            "exercise the path it claims to"
        )

    def test_explicit_null_is_tolerated(self):
        """A bare `.get()` default of None would raise TypeError sorting against a str."""
        rows = [
            _row("u-null", "admin", None),
            _row("u-a", "editor", _T1),
        ]

        status, payload = _list_user_roles(rows)

        assert status == 200, (
            f"a createdOn stored as NULL failed the listing; the default must not be None: "
            f"{payload}"
        )
        assert set(_user_ids(payload)) == {"u-null", "u-a"}

    def test_every_row_missing_the_attribute_is_tolerated(self):
        """A pre-V2 vintage table has the attribute on no row at all.

        The rows are presented in DESCENDING userId order, so the expected order below is the
        reverse of the scan order. A single-key sort over values that are all equal is merely
        stable and would return them as scanned, which makes the ordering assertion real
        rather than one the fixture satisfies by accident.
        """
        rows = [_row("u-b", "viewer"), _row("u-a", "admin")]

        status, payload = _list_user_roles(rows)

        assert status == 200, f"a table with no createdOn anywhere failed the listing: {payload}"
        assert _user_ids(payload) == ["u-a", "u-b"], (
            "with every value tied the order must still be total, by userId; got "
            f"{_user_ids(payload)} which is the scan order"
        )

    def test_the_legacy_fixture_row_really_lacks_the_attribute(self):
        """Negative control: the row the cases above rely on genuinely omits `createdOn`.

        Every assertion in this class rests on the fixture reproducing the field shape, and a
        fixture that quietly carried the attribute would let them all pass while exercising
        nothing. This reads the attribute the way the grouping loop used to and requires the
        failure the field report carried.
        """
        deserializer = TypeDeserializer()
        legacy = {k: deserializer.deserialize(v) for k, v in _row("u-legacy", "admin").items()}

        assert "createdOn" not in legacy
        with pytest.raises(KeyError):
            legacy["createdOn"]

    def test_a_fully_populated_listing_still_works(self):
        """Positive control: the ordinary case is unchanged, grouped and ordered by createdOn."""
        rows = [
            _row("u-b", "viewer", _T2),
            _row("u-a", "admin", _T1),
            _row("u-a", "editor", _T1),
        ]

        status, payload = _list_user_roles(rows)

        assert status == 200, f"an ordinary listing was refused: {payload}"
        assert _user_ids(payload) == ["u-a", "u-b"], (
            f"createdOn ordering was not preserved: {payload}"
        )
        assert payload["Items"][0]["roleName"] == ["admin", "editor"], (
            f"the two rows for u-a were not grouped: {payload}"
        )


@pytest.mark.unit
class TestTheDefaultIsConstant:
    """A computed default would make the pagination token unusable on the next request."""

    def test_two_requests_report_the_same_value_for_a_legacy_row(self):
        rows = [_row("u-legacy", "admin"), _row("u-a", "editor", _T1)]

        status_one, first = _list_user_roles(rows)
        status_two, second = _list_user_roles(rows)

        assert status_one == 200 and status_two == 200, (
            f"the listing failed with a legacy row present: {first} / {second}"
        )
        first_value = first["Items"][0]["createdOn"]
        second_value = second["Items"][0]["createdOn"]
        assert first_value == second_value, (
            "createdOn for a legacy row differed between two identical requests; a token "
            "handed out for one page would match nothing on the next and the page would come "
            f"back empty ({first_value!r} then {second_value!r})"
        )

    def test_the_populated_value_is_passed_through_unchanged(self):
        """Positive control: defaulting must not rewrite a value that IS stored."""
        _, payload = _list_user_roles([_row("u-a", "admin", _T1)])

        assert payload["Items"][0]["createdOn"] == _T1


@pytest.mark.unit
class TestOrderingIsTotal:
    """Two users sharing a timestamp must come back in one order, whatever the scan returned."""

    _TIED = "2026-02-02T00:00:00"

    def test_a_timestamp_tie_is_broken_deterministically(self):
        forwards = [_row("u-b", "viewer", self._TIED), _row("u-a", "admin", self._TIED)]
        backwards = list(reversed(forwards))

        _, from_forwards = _list_user_roles(forwards)
        _, from_backwards = _list_user_roles(backwards)

        assert _user_ids(from_forwards) == _user_ids(from_backwards), (
            "two users sharing a createdOn were returned in scan order, so the ordering is "
            f"only stable and not total: {_user_ids(from_forwards)} vs "
            f"{_user_ids(from_backwards)}"
        )

    def test_distinct_timestamps_still_order_by_createdOn(self):
        """Positive control: the tie-break must not displace the primary ordering."""
        rows = [_row("u-z", "viewer", _T1), _row("u-a", "admin", _T2)]

        _, payload = _list_user_roles(rows)

        assert _user_ids(payload) == ["u-z", "u-a"], (
            f"userId was applied ahead of createdOn rather than as the tie-break: {payload}"
        )


@pytest.mark.unit
class TestPagingOverALegacyRow:
    """The page-1 token must reach page 2 with the legacy row in the walk."""

    _ROWS = [
        _row("u-legacy", "admin"),
        _row("u-a", "editor", _T1),
        _row("u-b", "viewer", _T2),
        _row("u-c", "viewer", _T3),
    ]

    def test_the_token_walk_covers_every_user_exactly_once(self):
        status_one, page_one = _list_user_roles(self._ROWS, max_items=2)

        assert status_one == 200, f"page 1 failed with a legacy row present: {page_one}"
        assert "NextToken" in page_one, (
            f"four users over a page of two produced no NextToken: {page_one}"
        )

        status_two, page_two = _list_user_roles(
            self._ROWS, max_items=2, starting_token=page_one["NextToken"]
        )

        assert status_two == 200, f"page 2 failed: {page_two}"
        assert page_two["Items"], (
            "page 2 came back empty for the token page 1 handed out; the pagination token is "
            "not stable across requests"
        )

        walked = _user_ids(page_one) + _user_ids(page_two)
        assert walked == ["u-legacy", "u-a", "u-b", "u-c"], (
            f"the token walk skipped or repeated a user: {walked}"
        )

    def test_the_page_boundary_is_identical_between_requests(self):
        status_one, first = _list_user_roles(self._ROWS, max_items=2)
        status_two, second = _list_user_roles(self._ROWS, max_items=2)

        assert status_one == 200 and status_two == 200, (
            f"page 1 failed with a legacy row present: {first} / {second}"
        )
        # Each sealed token has its own nonce, so the position inside is what must match.
        first_cursor, second_cursor = cursor_of(first["NextToken"]), cursor_of(second["NextToken"])
        assert first_cursor == second_cursor, (
            "two identical page-1 requests resume from different positions: "
            f"{first_cursor!r} then {second_cursor!r}"
        )
        assert _user_ids(first) == _user_ids(second)

    def test_paging_a_fully_populated_table_still_works(self):
        """Positive control: paging is unchanged when no row is missing createdOn."""
        rows = [
            _row("u-a", "admin", _T1),
            _row("u-b", "viewer", _T2),
            _row("u-c", "viewer", _T3),
        ]

        _, page_one = _list_user_roles(rows, max_items=2)
        assert _user_ids(page_one) == ["u-a", "u-b"], f"unexpected page 1: {page_one}"

        _, page_two = _list_user_roles(
            rows, max_items=2, starting_token=page_one["NextToken"]
        )
        assert _user_ids(page_two) == ["u-c"], f"unexpected page 2: {page_two}"

    def test_a_boundary_inside_the_defaulted_rows_still_carries_a_token(self):
        """More grouped users lack `createdOn` than `maxItems` admits (#2554).

        The token used to BE the value, and the defaulted value is falsy, so a page boundary
        inside the defaulted rows emitted an empty NextToken that reads as end-of-list. The
        token now carries the last user's (createdOn, userId), so the walk reaches every user.
        """
        rows = [_row(f"u-{i}", "admin") for i in range(5)]

        walked, token, pages = [], None, 0
        while True:
            status, page = _list_user_roles(rows, max_items=2, starting_token=token)
            assert status == 200, f"page {pages + 1} failed: {page}"
            walked += _user_ids(page)
            token = page.get("NextToken")
            pages += 1
            if not token or pages >= 10:
                break

        assert walked == [f"u-{i}" for i in range(5)], (
            f"the walk over five users without createdOn did not return each once: {walked}"
        )


# --------------------------------------------------------------------------------------------
# Paging on the sealed token, through lambda_handler (#2554)
# --------------------------------------------------------------------------------------------

#: The CDK auth-defaults seed both seeded user-role rows with this one value
#: (infra/lib/helper/seedCustomResource.ts), so every new deployment has a tie.
_SEED = "2026-12-03T00:00:00.000Z"
_LATER = "2026-12-04T00:00:00.000Z"
_INVALID = "Invalid pagination token"
_PAGE_LIMIT = 10


class _MarkedEnforcer:
    """Allows the route, and a user-role row unless its userId is marked hidden."""

    def __init__(self, claims_and_roles=None):
        pass

    def enforceAPI(self, event, *args, **kwargs):
        return True

    def enforce(self, obj, action=None, *args, **kwargs):
        return "hidden" not in obj.get("userId", "")


def _handler_event(user, max_items, starting_token=None, path="/user-roles"):
    params = {"maxItems": str(max_items), "pageSize": "1000"}
    if starting_token is not None:
        params["startingToken"] = starting_token
    return {
        "requestContext": {"http": {"method": "GET", "path": path},
                           "authorizer": {"lambda": {"vams:tokens": json.dumps([user])}},
                           "requestId": "req"},
        "pathParameters": {},
        "queryStringParameters": params,
        "headers": {},
    }


def _claims_of(event):
    return {"tokens": json.loads(event["requestContext"]["authorizer"]["lambda"]["vams:tokens"]),
            "roles": [], "externalAttributes": [], "mfaEnabled": True}


def _call(rows, max_items, token=None, user="alice", path="/user-roles"):
    """(statusCode, listing payload or error body, whether the table was read) of one request."""
    paginate_result = MagicMock()
    paginate_result.build_full_result.return_value = {"Items": list(rows)}
    paginator = MagicMock()
    paginator.paginate.return_value = paginate_result
    client = MagicMock()
    client.get_paginator.return_value = paginator
    with patch.object(userRolesService, "dynamodb_client", client), \
            patch.object(userRolesService, "request_to_claims", _claims_of), \
            patch.object(userRolesService, "CasbinEnforcer", _MarkedEnforcer):
        response = userRolesService.lambda_handler(
            _handler_event(user, max_items, token, path), MagicMock())
    body = json.loads(response["body"])
    payload = body.get("message") if response["statusCode"] == 200 else body
    return response["statusCode"], payload, client.get_paginator.called


def _walk(rows, max_items, user="alice", between_pages=None):
    """Every userId of a token walk, page by page, bounded at _PAGE_LIMIT pages.

    `between_pages(page_number)` returns the rows the next page scans (a change between pages).
    """
    walked, token, pages, tokens = [], None, 0, []
    while True:
        status, payload, _read = _call(rows, max_items, token, user)
        assert status == 200, f"page {pages + 1} failed: {payload}"
        walked += _user_ids(payload)
        token = payload.get("NextToken")
        pages += 1
        if not token or pages >= _PAGE_LIMIT:
            return walked, pages, tokens
        tokens.append(token)
        if between_pages is not None:
            rows = between_pages(pages)


def _one_page(rows, user="alice"):
    status, payload, _read = _call(rows, 1000, user=user)
    assert status == 200 and "NextToken" not in payload, payload
    return _user_ids(payload)


@pytest.mark.unit
class TestPagingOnTheSealedToken:
    """#2554: each user once, whatever createdOn ties; a token this listing did not issue is 400."""

    _TIED_PAIR = [_row("vams-system", "admin", _SEED), _row("admin-user", "admin", _SEED)]
    _ROWS = [
        _row("u-early", "viewer", _T1),
        _row("u-tie-c", "viewer", _T2),
        _row("u-tie-a", "editor", _T2),
        _row("u-tie-b", "viewer", _T2),
        _row("u-late", "admin", _T3),
    ]

    def test_two_seeded_users_sharing_createdOn_page_once_each_at_maxItems_1(self):
        walked, pages, _tokens = _walk(self._TIED_PAIR, max_items=1)

        assert pages < _PAGE_LIMIT, f"the walk did not end: {walked}"
        assert walked == ["admin-user", "vams-system"], (
            f"two users sharing a createdOn were not each returned once: {walked}"
        )

    def test_three_tied_users_behind_an_earlier_one_are_not_repeated(self):
        walked, pages, _tokens = _walk(self._ROWS, max_items=2)

        assert pages < _PAGE_LIMIT, f"the walk did not end: {walked}"
        assert walked == _one_page(self._ROWS), f"the walk skipped or repeated a user: {walked}"
        assert len(walked) == len(set(walked)) == 5

    def test_maxItems_may_change_between_pages(self):
        status, first, _read = _call(self._ROWS, 1)
        assert status == 200 and first.get("NextToken"), first

        status, rest, _read = _call(self._ROWS, 4, token=first["NextToken"])

        assert status == 200, rest
        assert _user_ids(first) + _user_ids(rest) == _one_page(self._ROWS)
        assert "NextToken" not in rest, rest

    def test_the_walk_continues_when_the_next_user_is_removed_between_pages(self):
        """The first user page 2 would have shown loses its roles before page 2 is asked for."""
        rows = [_row("u-a", "admin", _T1), _row("u-b", "admin", _T2),
                _row("u-c", "admin", _T3), _row("u-d", "admin", _LATER)]
        removed = [row for row in rows if row["userId"]["S"] != "u-c"]

        walked, _pages, _tokens = _walk(rows, max_items=2, between_pages=lambda _page: removed)

        assert walked == ["u-a", "u-b", "u-d"], (
            f"the users after a removed user were lost: {walked}"
        )

    def test_a_restricted_caller_walks_exactly_its_one_page_answer(self):
        rows = [_row("u-hidden-1", "admin", _SEED), _row("u-open-1", "viewer", _SEED),
                _row("u-hidden-2", "admin", _SEED), _row("u-open-2", "viewer", _SEED),
                _row("u-open-3", "viewer", _LATER)]

        walked, pages, _tokens = _walk(rows, max_items=1)

        assert pages < _PAGE_LIMIT, f"the walk did not end: {walked}"
        assert walked == _one_page(rows) == ["u-open-1", "u-open-2", "u-open-3"], walked

    def test_the_walk_passes_a_userId_of_256_letters_outside_the_bmp(self):
        """The longest userId the USERID validator accepts gives the longest token.

        Each letter outside the Basic Multilingual Plane is sealed as a 12-character escape, so
        the token issued after this user is longer than the 4096 characters the other listings
        accept; the next page must still take it.
        """
        long_user = "\U00020000" * 256
        rows = [_row("u-before", "viewer", _T1), _row(long_user, "viewer", _T2),
                _row("u-after", "viewer", _T3)]

        walked, pages, tokens = _walk(rows, max_items=1)

        assert max(len(token) for token in tokens) > 4096, "the fixture no longer exercises the bound"
        assert pages == 3 and walked == ["u-before", long_user, "u-after"], (
            f"the walk did not get past the 256-letter userId: {[u[:8] for u in walked]}"
        )

    def test_every_token_is_opaque(self):
        _walked, _pages, tokens = _walk(self._ROWS, max_items=1)

        assert len(tokens) == 4, tokens
        for token in tokens:
            assert_token_reveals_nothing(token, *{row["userId"]["S"] for row in self._ROWS},
                                         *{row["createdOn"]["S"] for row in self._ROWS})

    @pytest.mark.parametrize("token", [
        "not-a-token",
        _T2,
        "v1.",
        "v1." + "A" * 64,
    ], ids=["garbage", "plain-createdOn-from-before-the-upgrade", "empty-sealed", "forged-sealed"])
    def test_a_token_this_listing_did_not_issue_is_refused_before_any_table_read(self, token):
        status, body, read = _call(self._ROWS, 2, token=token)

        assert status == 400 and _INVALID in body["message"], (status, body)
        assert not read, "the table was scanned for a refused token"

    def test_an_edited_token_is_refused(self):
        status, first, _read = _call(self._ROWS, 2)
        token = first["NextToken"]
        edited = token[:-2] + ("A" if token[-2] != "A" else "B") + token[-1]

        status, body, read = _call(self._ROWS, 2, token=edited)

        assert status == 400 and _INVALID in body["message"], (status, body)
        assert not read

    def test_another_users_token_is_refused(self):
        _status, first, _read = _call(self._ROWS, 2, user="alice")

        status, body, read = _call(self._ROWS, 2, token=first["NextToken"], user="bob")

        assert status == 400 and _INVALID in body["message"], (status, body)
        assert not read

    def test_another_listings_token_is_refused(self):
        token = token_for(["", "u-a"], user="alice", path="/roles")

        status, body, _read = _call(self._ROWS, 2, token=token)

        assert status == 400 and _INVALID in body["message"], (status, body)

    def test_an_expired_token_is_refused(self):
        _status, first, _read = _call(self._ROWS, 2)
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS + 5

        with patch.object(pagingToken.time, "time", return_value=later):
            status, body, read = _call(self._ROWS, 2, token=first["NextToken"])

        assert status == 400 and _INVALID in body["message"], (status, body)
        assert not read

    def test_a_sealed_cursor_of_another_shape_is_refused(self):
        token = token_for({"ExclusiveStartKey": "u-a"}, user="alice", path="/user-roles")

        status, body, read = _call(self._ROWS, 2, token=token)

        assert status == 400 and _INVALID in body["message"], (status, body)
        assert not read

    def test_a_key_that_cannot_be_read_is_a_500_naming_nothing(self, monkeypatch):
        monkeypatch.delenv(pagingToken.SECRET_ARN_ENV, raising=False)
        pagingToken._state.update(key=None, aead=None, aead_key=None, client=None, failure=None)

        status, body, _read = _call(self._ROWS, 2)

        assert status == 500, (status, body)
        assert "secret" not in json.dumps(body).lower() and _INVALID not in json.dumps(body)

    def test_one_page_issues_no_token(self):
        """Positive control: the default listing (web app, vamscli) is one page, as before."""
        status, payload, read = _call(self._ROWS, 30000)

        assert status == 200 and read
        assert "NextToken" not in payload
        assert _user_ids(payload) == ["u-early", "u-tie-a", "u-tie-b", "u-tie-c", "u-late"]
