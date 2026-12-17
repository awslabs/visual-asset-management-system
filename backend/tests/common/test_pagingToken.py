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

    def test_an_export_sized_cursor_round_trips_with_little_overhead(self):
        tree = [{"assetId": f"x{i:06d}-asset", "databaseId": "db-export"} for i in range(6000)]
        raw_length = len(legacy_token(tree))
        with bound_as():
            token = pagingToken.issue_token(tree, purpose="assetExport")
            assert pagingToken.read_token(token, purpose="assetExport") == tree
        assert raw_length > 300_000
        assert len(token) - raw_length < 200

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
        pagingToken.bind_request(_event(query={"databaseId": "a", "limit": "7"}), _claims())
        assert pagingToken.read_token(token) == CURSOR

    @pytest.mark.parametrize("make", [
        lambda t: legacy_token(CURSOR),
        lambda t: "v1." + base64.urlsafe_b64encode(b"\x00" * 12 + b'{"c":{},"x":9999999999}').decode(),
        lambda t: t[:-2] + ("AA" if t[-2:] != "AA" else "BB"),
        lambda t: t[:20],
        lambda t: "v1.",
        lambda t: "v1.!!!!",
        lambda t: "v2." + t[3:],
        lambda t: "v1." + "A" * (520 * 1024),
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

    def test_a_token_longer_than_the_cap_is_refused_before_any_key_read_or_decrypt(self, monkeypatch):
        client = _secret_client(monkeypatch)
        from cryptography.hazmat.primitives.ciphers import aead as aead_module
        real = aead_module.AESGCM
        prefix = pagingToken.TOKEN_VERSION_PREFIX
        # Well formed: the prefix and whole base64url quanta that decode to more than a nonce and a tag.
        room = pagingToken._MAX_TOKEN_CHARS - len(prefix)
        oversized = prefix + "A" * (room + 4 - room % 4)
        at_cap = prefix + "A" * (room - room % 4)
        assert len(oversized) > pagingToken._MAX_TOKEN_CHARS >= len(at_cap)
        with patch("boto3.client", return_value=client), \
                patch.object(aead_module, "AESGCM", side_effect=real) as make_aead:
            with bound_as():
                with pytest.raises(pagingToken.InvalidPagingTokenError) as refused:
                    pagingToken.read_token(oversized)
                assert refused.value.status_code == 400
                client.get_secret_value.assert_not_called()
                make_aead.assert_not_called()
                # Control: a token of the cap's length goes on to the key read and the tag check.
                with pytest.raises(pagingToken.InvalidPagingTokenError):
                    pagingToken.read_token(at_cap)
        client.get_secret_value.assert_called()
        make_aead.assert_called()


class TestPaddedLength:
    """The plaintext is padded to a multiple of _PAD_BYTES, so the length of a token tells only which
    band of that size its cursor's length falls in."""

    def test_tokens_for_cursors_of_different_lengths_within_one_band_are_equally_long(self):
        with bound_as():
            lengths = {len(pagingToken.issue_token({"k": "a" * n})) for n in range(1, 21)}
            longer = pagingToken.issue_token({"k": "a" * 200})
        assert len(lengths) == 1
        # Control: a cursor in a later band gives a longer token.
        assert len(longer) > lengths.pop()

    def test_the_length_changes_only_from_one_band_to_the_next(self):
        with bound_as():
            lengths = [len(pagingToken.issue_token({"k": "a" * n})) for n in range(300)]
        assert len(set(lengths)) <= 300 // pagingToken._PAD_BYTES + 2
        assert lengths == sorted(lengths)

    @pytest.mark.parametrize("size", [0, 1, 27, 28, 29, 63, 64, 65, 500])
    def test_a_padded_token_reads_back_its_cursor(self, size):
        cursor = {"k": "a" * size, "n": size}
        with bound_as():
            assert pagingToken.read_token(pagingToken.issue_token(cursor)) == cursor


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
        assert client.get_secret_value.call_count <= 1  # the issue and read above needed the key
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


SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:paging-test"  # placeholder, tests only  # pragma: allowlist secret - test fixture, a placeholder secret ARN in the all-zero account, not a credential


def _secret_client(monkeypatch, side_effect=None):
    """A Secrets Manager client stand-in installed for the process; the key is read from it on first use."""
    pagingToken._state.update(key=None, aead=None, aead_key=None, client=None, failure=None)
    monkeypatch.setenv(pagingToken.SECRET_ARN_ENV, SECRET_ARN)
    client = MagicMock()
    if side_effect is not None:
        client.get_secret_value.side_effect = side_effect
    else:
        client.get_secret_value.return_value = {"SecretString": "k" * 64}
    return client


class TestOneKeyReadPerProcess:
    def test_many_tokens_issued_and_read_make_one_secret_read_and_one_cipher(self, monkeypatch):
        client = _secret_client(monkeypatch)
        from cryptography.hazmat.primitives.ciphers import aead as aead_module
        real = aead_module.AESGCM
        with patch("boto3.client", return_value=client) as make_client, \
                patch.object(aead_module, "AESGCM", side_effect=real) as make_aead:
            with bound_as():
                tokens = [pagingToken.issue_token({"n": i}) for i in range(25)]
                assert [pagingToken.read_token(t) for t in tokens] == [{"n": i} for i in range(25)]
        assert client.get_secret_value.call_count <= 1  # 50 tokens sealed and opened above
        assert make_client.call_count <= 1
        assert make_aead.call_count <= 1

    def test_nothing_is_read_until_a_token_is_issued_or_read(self, monkeypatch):
        client = _secret_client(monkeypatch)
        with patch("boto3.client", return_value=client):
            pagingToken.bind_request(_event(), _claims())
            assert pagingToken.read_optional_token(None) is None
        client.get_secret_value.assert_not_called()

    def test_a_failed_read_is_not_cached_and_the_next_request_reads_again(self, monkeypatch):
        client = _secret_client(monkeypatch, side_effect=[RuntimeError("AccessDeniedException: " + SECRET_ARN),
                                                          {"SecretString": "k" * 64}])
        with patch("boto3.client", return_value=client):
            with pytest.raises(pagingToken.PagingTokenUnavailableError) as failed:
                _issue()
            assert pagingToken._state["key"] is None
            assert SECRET_ARN not in str(failed.value) and "AccessDenied" not in str(failed.value)
            monkeypatch.setattr(pagingToken, "KEY_FAILURE_RETRY_SECONDS", 0.0)
            assert _read(_issue()) == CURSOR
        # The second issue succeeded, so the failed read was not cached; and nothing read more.
        assert client.get_secret_value.call_count <= 2

    def test_a_failed_read_makes_reads_in_the_next_seconds_fail_at_once(self, monkeypatch):
        client = _secret_client(monkeypatch, side_effect=RuntimeError("ConnectTimeoutError"))
        with patch("boto3.client", return_value=client):
            for _ in range(4):
                with pytest.raises(pagingToken.PagingTokenUnavailableError) as failed:
                    _issue()
                assert str(failed.value) == "could not read the paging token key: RuntimeError"
        assert client.get_secret_value.call_count <= 1

    def test_the_failure_window_ends_and_a_later_read_succeeds(self, monkeypatch):
        client = _secret_client(monkeypatch, side_effect=[RuntimeError("x"), {"SecretString": "k" * 64}])
        clock = [1000.0]
        monkeypatch.setattr(pagingToken.time, "monotonic", lambda: clock[0])
        with patch("boto3.client", return_value=client):
            with pytest.raises(pagingToken.PagingTokenUnavailableError):
                _issue()
            clock[0] += pagingToken.KEY_FAILURE_RETRY_SECONDS + 0.1
            assert _read(_issue()) == CURSOR
        assert client.get_secret_value.call_count <= 2

    def test_the_client_uses_the_standard_retry_mode(self, monkeypatch):
        client = _secret_client(monkeypatch)
        with patch("boto3.client", return_value=client) as make_client:
            _issue()
        config = make_client.call_args.kwargs["config"]
        assert config.retries["mode"] == "standard"
        assert config.retries["max_attempts"] == 2
        assert config.connect_timeout == 2


class TestKeyReadDeadline:
    def test_a_read_slower_than_the_deadline_fails_closed_within_the_deadline(self, monkeypatch):
        import threading
        import time as real_time

        release = threading.Event()

        def slow(**_kwargs):
            release.wait(10)  # stands for a connect attempt per resolved address with no route
            return {"SecretString": "k" * 64}

        client = _secret_client(monkeypatch, side_effect=slow)
        monkeypatch.setattr(pagingToken, "KEY_READ_DEADLINE_SECONDS", 0.2)
        started = real_time.monotonic()
        try:
            with patch("boto3.client", return_value=client):
                with pytest.raises(pagingToken.PagingTokenUnavailableError) as failed:
                    _issue()
        finally:
            release.set()
        assert real_time.monotonic() - started < 2
        assert str(failed.value) == "could not read the paging token key: DeadlineExceeded"
        assert pagingToken._state["key"] is None

    def test_a_timed_out_read_is_not_repeated_inside_the_failure_window(self, monkeypatch):
        import threading

        release = threading.Event()
        client = _secret_client(monkeypatch, side_effect=lambda **_k: release.wait(10))
        monkeypatch.setattr(pagingToken, "KEY_READ_DEADLINE_SECONDS", 0.1)
        try:
            with patch("boto3.client", return_value=client):
                for _ in range(3):
                    with pytest.raises(pagingToken.PagingTokenUnavailableError):
                        _issue()
        finally:
            release.set()
        assert client.get_secret_value.call_count <= 1


def test_seal_and_open_time_per_token(capsys):
    """Microbenchmark (printed): sealing and opening a DynamoDB-key cursor with the cached cipher."""
    import time as _time
    n = 2000
    with bound_as():
        pagingToken.issue_token(CURSOR)  # builds the cipher
        start = _time.perf_counter()
        tokens = [pagingToken.issue_token(CURSOR) for _ in range(n)]
        sealed = _time.perf_counter()
        for t in tokens:
            pagingToken.read_token(t)
        opened = _time.perf_counter()
    seal_us = (sealed - start) / n * 1e6
    open_us = (opened - sealed) / n * 1e6
    with capsys.disabled():
        print(f"\n[paging token timing] seal {seal_us:.1f} us/token, open {open_us:.1f} us/token, "
              f"token length {len(tokens[0])} chars, n={n}")
    assert seal_us < 2000 and open_us < 2000


class TestReadFailureLabel:
    @staticmethod
    def _fail(monkeypatch, error):
        client = _secret_client(monkeypatch, side_effect=error)
        with patch("boto3.client", return_value=client):
            with pytest.raises(pagingToken.PagingTokenUnavailableError) as failed:
                _issue()
        return str(failed.value)

    @staticmethod
    def _client_error(code, message="denied for " + SECRET_ARN):
        from botocore.exceptions import ClientError

        return ClientError({"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"RequestId": "req-123"}},
                           "GetSecretValue")

    @pytest.mark.parametrize("code", ["AccessDeniedException", "ResourceNotFoundException"])
    def test_the_aws_error_code_is_named(self, monkeypatch, code):
        message = self._fail(monkeypatch, self._client_error(code))
        assert message == f"could not read the paging token key: ClientError ({code})"
        assert SECRET_ARN not in message and "denied for" not in message and "req-123" not in message

    def test_an_unsafe_code_becomes_unknown(self, monkeypatch):
        for code in ["Bad Code\n{x}", "a" * 65, "", None, 5]:
            message = self._fail(monkeypatch, self._client_error(code))
            assert message == "could not read the paging token key: ClientError (Unknown)"

    def test_a_non_client_error_keeps_its_class_name(self, monkeypatch):
        message = self._fail(monkeypatch, TimeoutError("timed out talking to " + SECRET_ARN))
        assert message == "could not read the paging token key: TimeoutError"
        assert SECRET_ARN not in message
