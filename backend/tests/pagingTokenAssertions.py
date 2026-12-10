# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Shared checks for listing continuation tokens (common.pagingToken) in handler tests."""
import base64
import binascii
import contextlib
import json

from common import pagingToken


def _decodings(token):
    """Every byte string a client could get by base64-decoding the token, whole or past the prefix."""
    out = [token.encode("utf-8")]
    for text in (token, token[len(pagingToken.TOKEN_VERSION_PREFIX):]):
        for decode in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                out.append(decode(text + "=" * (-len(text) % 4)))
            except (binascii.Error, ValueError):
                pass
    return out


def assert_token_reveals_nothing(token, *values):
    """The token is a sealed v1 token, and no value appears in it or in any base64 decoding of it."""
    assert isinstance(token, str) and token.startswith(pagingToken.TOKEN_VERSION_PREFIX), token
    for raw in _decodings(token):
        for value in values:
            assert str(value).encode("utf-8") not in raw, f"{value!r} readable from the token"
    for raw in _decodings(token)[1:]:
        try:
            json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        raise AssertionError("the token decodes to JSON")


def legacy_token(cursor):
    """A token in the format listings issued before tokens were sealed: base64 of the cursor's JSON."""
    return base64.b64encode(json.dumps(cursor).encode("utf-8")).decode("utf-8")


@contextlib.contextmanager
def bound_as(user="test-user", method="GET", path="/test", query=None):
    """Bind the paging tokens issued and read inside the block to this caller and request."""
    previous = pagingToken._state.get("binding")
    pagingToken._state["binding"] = {"u": user, "m": method, "p": path, "q": dict(query or {})}
    try:
        yield
    finally:
        pagingToken._state["binding"] = previous


def cursor_of(token, user="test-user", method="GET", path="/test", query=None, purpose="list"):
    """The cursor inside a token issued for this caller and request (test-side read)."""
    with bound_as(user, method, path, query):
        return pagingToken.read_token(token, purpose)


def token_for(cursor, user="test-user", method="GET", path="/test", query=None, purpose="list"):
    """A token the server would issue for this caller and request."""
    with bound_as(user, method, path, query):
        return pagingToken.issue_token(cursor, purpose)
