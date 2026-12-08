# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""common.pagingToken: listing continuation tokens are opaque, bound to the request, and expire."""
import base64
from unittest.mock import MagicMock, patch

import pytest

from common import pagingToken
from backend.tests.pagingTokenAssertions import (
    assert_token_reveals_nothing,
    bound_as,
    legacy_token,
)

CURSOR = {"databaseId": {"S": "db-secret-name"}, "assetId": {"S": "asset-hidden-7"}}


def _event(user_path="/assets", method="GET", query=None):
    return {"requestContext": {"http": {"method": method, "path": user_path}},
            "queryStringParameters": query}


def _claims(user="alice"):
    return {"tokens": [user], "roles": []}


def _issue(cursor=CURSOR, **binding):
    with bound_as(**binding):
        return pagingToken.issue_token(cursor)


def _read(token, purpose="list", **binding):
    with bound_as(**binding):
        return pagingToken.read_token(token, purpose)


class TestRoundTripAndOpacity:
    def test_a_token_reads_back_to_its_cursor(self):
        assert _read(_issue()) == CURSOR

    def test_the_token_reveals_no_part_of_the_cursor(self):
        assert_token_reveals_nothing(_issue(), "db-secret-name", "asset-hidden-7", "databaseId", "assetId")

    def test_two_tokens_for_one_cursor_differ(self):
        assert _issue() != _issue()

    def test_the_token_is_url_safe(self):
        token = _issue()
        assert set(token[3:]) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")

    def test_a_string_cursor_round_trips(self):
        botocore_token = legacy_token({"ExclusiveStartKey": CURSOR})
        with bound_as():
            assert pagingToken.read_token(pagingToken.issue_token(botocore_token)) == botocore_token


class TestRefusedTokens:
    @pytest.mark.parametrize("binding", [
        {"user": "bob"},
        {"method": "POST"},
        {"path": "/database/other/assets"},
        {"query": {"showArchived": "true"}},
    ], ids=["other-user", "other-method", "other-path", "other-scope-parameter"])
    def test_a_token_for_another_caller_or_request_is_refused(self, binding):
        token = _issue()
        with pytest.raises(pagingToken.InvalidPagingTokenError):
            _read(token, **binding)

    def test_a_token_for_another_purpose_is_refused(self):
        with pytest.raises(pagingToken.InvalidPagingTokenError):
            _read(_issue(), purpose="export")

    def test_paging_controls_may_change_between_pages(self):
        pagingToken.bind_request(_event(query={"databaseId": "a", "pageSize": "1", "maxItems": "5"}), _claims())
        token = pagingToken.issue_token(CURSOR)
        pagingToken.bind_request(_event(query={"databaseId": "a", "pageSize": "100", "startingToken": token}),
                                 _claims())
        assert pagingToken.read_token(token) == CURSOR
        pagingToken.bind_request(_event(query={"databaseId": "a", "NextToken": token}), _claims())
        assert pagingToken.read_token(token) == CURSOR

    @pytest.mark.parametrize("make", [
        lambda t: legacy_token(CURSOR),
        lambda t: "v1." + base64.urlsafe_b64encode(b"\x00" * 12 + b'{"c":{},"x":9999999999}').decode(),
        lambda t: t[:-2] + ("AA" if t[-2:] != "AA" else "BB"),
        lambda t: t[:20],
        lambda t: "v1.",
        lambda t: "v1.!!!!",
        lambda t: "v2." + t[3:],
        lambda t: "v1." + "A" * (70 * 1024),
        lambda t: 12345,
    ], ids=["pre-upgrade-format", "hand-made-v1", "edited", "truncated", "empty-body", "bad-base64",
            "other-version", "oversized", "not-a-string"])
    def test_a_token_the_server_did_not_issue_is_refused(self, make):
        with pytest.raises(pagingToken.InvalidPagingTokenError) as refused:
            _read(make(_issue()))
        assert refused.value.status_code == 400
        assert refused.value.user_message == "Invalid pagination token"

    def test_an_expired_token_is_refused(self):
        token = _issue()
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS + 5
        with patch.object(pagingToken.time, "time", return_value=later):
            with pytest.raises(pagingToken.InvalidPagingTokenError):
                _read(token)

    def test_a_token_inside_its_lifetime_is_accepted(self):
        token = _issue()
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS - 60
        with patch.object(pagingToken.time, "time", return_value=later):
            assert _read(token) == CURSOR

    def test_a_token_under_another_key_is_refused(self):
        token = _issue()
        pagingToken._state["key"] = b"\x08" * 32
        with pytest.raises(pagingToken.InvalidPagingTokenError):
            _read(token)


class TestBindingFromTheRequest:
    def test_bind_request_binds_user_method_path_and_scope_parameters(self):
        pagingToken.bind_request(_event("/database/a/assets", query={"showArchived": "true", "pageSize": "5",
                                                                     "startingToken": "x"}), _claims("alice"))
        assert pagingToken._state["binding"] == {"u": "alice", "m": "GET", "p": "/database/a/assets",
                                                 "q": {"showArchived": "true"}}

    def test_a_token_issued_to_one_user_is_refused_for_another(self):
        pagingToken.bind_request(_event(), _claims("alice"))
        token = pagingToken.issue_token(CURSOR)
        pagingToken.bind_request(_event(), _claims("bob"))
        with pytest.raises(pagingToken.InvalidPagingTokenError):
            pagingToken.read_token(token)
        pagingToken.bind_request(_event(), _claims("alice"))
        assert pagingToken.read_token(token) == CURSOR

    def test_a_null_query_binds_as_no_parameters(self):
        pagingToken.bind_request(_event(query=None), _claims())
        assert pagingToken._state["binding"]["q"] == {}

    def test_no_caller_leaves_the_request_unbound(self):
        pagingToken.bind_request(_event(), {"tokens": []})
        with pytest.raises(pagingToken.PagingTokenUnavailableError):
            pagingToken.issue_token(CURSOR)

    def test_an_unbound_request_issues_and_reads_nothing(self):
        token = _issue()
        pagingToken.clear_binding()
        with pytest.raises(pagingToken.PagingTokenUnavailableError):
            pagingToken.issue_token(CURSOR)
        with pytest.raises(pagingToken.PagingTokenUnavailableError):
            pagingToken.read_token(token)


class TestKeySource:
    def test_the_key_is_derived_from_the_secret_once_per_process(self, monkeypatch):
        pagingToken._state["key"] = None
        monkeypatch.setenv(pagingToken.SECRET_ARN_ENV, "arn:aws:secretsmanager:us-east-1:000000000000:secret:x")
        client = MagicMock()
        client.get_secret_value.return_value = {"SecretString": "s" * 64}
        with patch("boto3.client", return_value=client):
            token = _issue()
            assert _read(token) == CURSOR
        assert client.get_secret_value.call_count == 1
        assert pagingToken._state["key"] == pagingToken._derive_key("s" * 64)

    def test_no_secret_configured_fails_closed(self, monkeypatch):
        pagingToken._state["key"] = None
        monkeypatch.delenv(pagingToken.SECRET_ARN_ENV, raising=False)
        with pytest.raises(pagingToken.PagingTokenUnavailableError):
            _issue()

    def test_an_unreadable_secret_fails_closed(self, monkeypatch):
        pagingToken._state["key"] = None
        monkeypatch.setenv(pagingToken.SECRET_ARN_ENV, "arn:aws:secretsmanager:us-east-1:000000000000:secret:x")
        client = MagicMock()
        client.get_secret_value.side_effect = RuntimeError("AccessDenied")
        with patch("boto3.client", return_value=client):
            with pytest.raises(pagingToken.PagingTokenUnavailableError):
                _issue()
        assert pagingToken._state["key"] is None

    def test_read_optional_token_treats_absent_as_no_cursor(self):
        with bound_as():
            assert pagingToken.read_optional_token(None) is None
            assert pagingToken.read_optional_token("") is None
