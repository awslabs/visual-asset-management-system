# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The username chain takes the first claim that is a non-empty string, and skips a claim of any other type.

Without a configured user id claim the authorizer names the caller by the first of ``cognito:username``,
``username`` and ``sub`` that is a string other than ``""``, the rule ``resolveExternalUserId`` in
``web/src/utils/authTokenUtils.ts`` applies in the browser. A number, a list, an object or a boolean in
an earlier claim is skipped, so a token with a valid ``sub`` is authorized as that ``sub``. A token with
no string claim in the chain is unauthenticated (401). A whitespace-only string is taken and then refused,
as the shared parity cases in ``tools/VamsMCP/tests/parity/external_token_cases.json`` pin; those cases
also cover a non-string ``cognito:username`` and a token accepted through an additional audience.

For a token accepted through an additional audience (``_external_token_names_a_user``) the identity the
chain falls through to must still differ from the token's client identifier.

These tests run the real REST authorizer handler, ``authenticate_request`` and ``verify_external_jwt``
(real RS256 verification; only the key-set fetch, the role read, the MFA hook and the audit record are
replaced).
"""

import base64
import json
import sys
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from backend.backend.handlers.auth import apiGatewayAuthorizerRest as rest

# The authorizer module object the REST handler actually calls.
core = sys.modules[rest.authenticate_request.__module__]

ISSUER = "https://idp.example.com"
AUDIENCE = "vams-web"
ADDITIONAL_AUDIENCE = "vams-mcp"
KID = "test-kid"
METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:api1/api/GET/database"
SOURCE_IP = "203.0.113.7"

CALLER = "user-a"

_SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64url_int(value):
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


_NUMBERS = _SIGNING_KEY.public_key().public_numbers()
JWK = {"kid": KID, "kty": "RSA", "alg": "RS256", "use": "sig",
       "n": _b64url_int(_NUMBERS.n), "e": _b64url_int(_NUMBERS.e)}


def _external_token(drop=(), **claims):
    now = int(time.time())
    body = {"sub": CALLER, "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 600}
    body.update(claims)
    for name in drop:
        body.pop(name, None)
    return jwt.encode(body, _SIGNING_KEY, algorithm="RS256", headers={"kid": KID})


def _authorizer_event(token):
    return {"type": "REQUEST", "methodArn": METHOD_ARN,
            "headers": {"Authorization": f"Bearer {token}"},
            "requestContext": {"identity": {"sourceIp": SOURCE_IP}}}


def _effect(policy):
    return policy["policyDocument"]["Statement"][0]["Effect"]


def _assert_unauthenticated(token, role_lookups):
    result = core.authenticate_request(_authorizer_event(token), fronted="none")
    assert result["authorized"] is False
    assert result["failure"] == core.FAILURE_UNAUTHENTICATED
    with pytest.raises(Exception, match="Unauthorized"):
        rest.lambda_handler(_authorizer_event(token), None)
    assert role_lookups == []


@pytest.fixture
def external_idp(monkeypatch):
    """An external IdP with the default username chain; returns the user ids the role lookup was asked for."""
    looked_up = []
    monkeypatch.setattr(core, "ALLOWED_IP_RANGES", [])
    monkeypatch.setattr(core, "_lookup_user_roles", lambda user_id: looked_up.append(user_id) or [])
    monkeypatch.setattr(core, "resolve_mfa_enabled", lambda *args, **kwargs: False)
    monkeypatch.setattr(rest, "log_authorization_gateway", lambda *args, **kwargs: None)
    monkeypatch.setattr(core, "AUTH_MODE", "external")
    monkeypatch.setattr(core, "JWT_ISSUER_URL", ISSUER)
    monkeypatch.setattr(core, "JWT_AUDIENCE", AUDIENCE)
    monkeypatch.setattr(core, "JWT_ADDITIONAL_AUDIENCES", [ADDITIONAL_AUDIENCE])
    monkeypatch.setattr(core, "JWT_AUDIENCE_CLAIMS", ["aud"])
    monkeypatch.setattr(core, "JWT_USER_ID_CLAIM", "")
    monkeypatch.setattr(core, "get_external_keys", lambda *args, **kwargs: [JWK])
    return looked_up


NON_STRING_VALUES = [12345, [CALLER], {"name": CALLER}, True]
NON_STRING_IDS = ["number", "list", "object", "boolean"]


@pytest.mark.unit
class TestUsernameChainSkipsNonStringClaims:

    @pytest.mark.parametrize("username", NON_STRING_VALUES, ids=NON_STRING_IDS)
    def test_a_non_string_username_falls_through_to_sub(self, external_idp, username):
        policy = rest.lambda_handler(_authorizer_event(_external_token(username=username)), None)

        assert _effect(policy) == "Allow"
        assert policy["context"]["vams:tokens"] == json.dumps([CALLER])
        assert external_idp == [CALLER]

    def test_a_token_with_no_string_claim_in_the_chain_is_unauthenticated(self, external_idp):
        token = _external_token(drop=("sub",), **{"cognito:username": 1, "username": [CALLER]})

        _assert_unauthenticated(token, external_idp)

    def test_an_additional_audience_token_whose_sub_is_its_client_id_is_refused(self, external_idp):
        token = _external_token(aud=ADDITIONAL_AUDIENCE, username=12345, sub="app-client", client_id="app-client")

        _assert_unauthenticated(token, external_idp)
