# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The reserved system identity (SYSTEM_USER) is only ever an internal cross-call's identity.

Pinned here, each with a control that still passes so a blanket refusal would not satisfy it:

* one constant (common/constants.py SYSTEM_USER_ID) and no repeated literal in backend code;
* the authorizer refuses a token or an API key that names the identity, or a spelling that reads as
  it, with the same answer a token that names no user gets, and a denial record is written;
* request_to_claims marks such a request denied (defence in depth) while a lambdaCrossCall event,
  which is how every internal caller acts as the identity, still resolves to it;
* a person, a role assignment and an API key cannot be created under the identity (a 400 message
  from the request model), while the cross-call paths keep their USERID validation.
"""

import io
import pathlib
import tokenize
import unicodedata
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.auth import apiGatewayAuthorizerRest as rest
from backend.backend.handlers.auth import request_to_claims, CLAIMS_CHECK_FAILED
from backend.backend.common.validators import (
    is_reserved_system_identity,
    validate,
)

METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/api/GET/database"
RESERVED = "SYSTEM_USER"

# Spellings that read as the identity: case, padding, a zero-width character inside, compatibility
# forms (NFKC) and Cyrillic / Greek lookalikes.
VARIANTS = [
    "SYSTEM_USER",
    "system_user",
    "System_User",
    " SYSTEM_USER ",
    "SYSTEM_USER\n",
    "SYSTEM_\u200bUSER",
    "SYSTEM\u00a0_USER",
    "ＳＹＳＴＥＭ＿ＵＳＥＲ",
    "SYSTЕM_USER",  # Cyrillic Ie
    "SYSΤEM_USER",  # Greek Tau
]
ORDINARY = ["alice", "system_users", "SYSTEM_USER_2", "system-user", "my.system_user", "SYSTEM"]


def _authorize(authorization, record=None, jwt_claims=None):
    core_globals = rest.authenticate_request.__globals__
    event = {"methodArn": METHOD_ARN, "requestContext": {"identity": {"sourceIp": "203.0.113.7"}},
             "headers": {"Authorization": authorization}, "path": "/database", "httpMethod": "GET"}
    audit = MagicMock()
    doubles = {
        "_lookup_api_key_by_hash": MagicMock(return_value=record),
        "_get_user_roles_table": MagicMock(return_value=MagicMock()),
        "_lookup_user_roles": MagicMock(return_value=["admin"]),
        "AUTH_MODE": "cognito",
        "verify_cognito_jwt": MagicMock(return_value=jwt_claims),
        "resolve_mfa_enabled": MagicMock(return_value=False),
    }
    with patch.dict(core_globals, doubles), \
            patch.dict(rest.lambda_handler.__globals__, {"log_authorization_gateway": audit}):
        return rest.lambda_handler(event, None), audit


@pytest.mark.unit
class TestReservedIdentityHelper:
    @pytest.mark.parametrize("value", VARIANTS)
    def test_every_spelling_reads_as_the_identity(self, value):
        assert is_reserved_system_identity(value) is True

    @pytest.mark.parametrize("value", ORDINARY + ["", None, 42, ["SYSTEM_USER"]])
    def test_ordinary_ids_and_non_strings_are_not_the_identity(self, value):
        assert is_reserved_system_identity(value) is False

    def test_the_constant_is_the_seeded_value(self):
        from backend.backend.common.constants import SYSTEM_USER_ID
        assert SYSTEM_USER_ID == RESERVED

    def test_identity_validator_refuses_it_and_the_plain_one_does_not(self):
        # IDENTITY_USERID is for people, role assignments and keys. USERID stays as it was because
        # changeUserId and executingUserName legitimately carry the identity.
        assert validate({"u": {"value": RESERVED, "validator": "IDENTITY_USERID"}})[0] is False
        assert validate({"u": {"value": RESERVED, "validator": "USERID"}})[0] is True
        assert validate({"u": {"value": "alice", "validator": "IDENTITY_USERID"}})[0] is True


@pytest.mark.unit
class TestAuthorizerRefusesTheIdentity:
    @pytest.mark.parametrize("name", VARIANTS)
    def test_a_token_naming_the_identity_is_unauthenticated_and_audited(self, name):
        with pytest.raises(Exception, match="^Unauthorized$"):
            _authorize("Bearer a.b.c", jwt_claims={"sub": "x", "cognito:username": name})

    def test_the_denial_is_audited_without_a_user_hint(self):
        audit = MagicMock()
        core_globals = rest.authenticate_request.__globals__
        event = {"methodArn": METHOD_ARN, "requestContext": {"identity": {"sourceIp": "203.0.113.7"}},
                 "headers": {"Authorization": "Bearer a.b.c"}, "path": "/database", "httpMethod": "GET"}
        doubles = {"AUTH_MODE": "cognito",
                   "verify_cognito_jwt": MagicMock(return_value={"cognito:username": RESERVED}),
                   "_lookup_user_roles": MagicMock(return_value=["admin"])}
        with patch.dict(core_globals, doubles), \
                patch.dict(rest.lambda_handler.__globals__, {"log_authorization_gateway": audit}):
            with pytest.raises(Exception, match="^Unauthorized$"):
                rest.lambda_handler(event, None)
        args = audit.call_args
        assert args.args[1] is False  # authorized
        assert args.args[2] == "Token names no user"  # same reason as a token with no username
        doubles["_lookup_user_roles"].assert_not_called()  # roles of the identity are never read

    def test_a_username_claim_fallback_is_refused_too(self):
        with pytest.raises(Exception, match="^Unauthorized$"):
            _authorize("Bearer a.b.c", jwt_claims={"username": RESERVED})

    def test_a_key_tied_to_the_identity_is_refused_like_a_key_with_no_user(self):
        # pragma: allowlist nextline secret - test fixture, "k1" is a fake key record's id, not a key
        record = {"apiKeyId": "k1", "isActive": "true", "userId": RESERVED, "expiresAt": "2999-12-31T23:59:59Z"}
        with pytest.raises(Exception, match="^Unauthorized$"):
            _authorize("vams_x", record=record)

    def test_control_an_ordinary_token_and_key_still_authorize(self):
        policy, _ = _authorize("Bearer a.b.c", jwt_claims={"cognito:username": "alice"})
        assert policy["policyDocument"]["Statement"][0]["Effect"] == "Allow"
        # pragma: allowlist nextline secret - test fixture, "k1" is a fake key record's id, not a key
        record = {"apiKeyId": "k1", "isActive": "true", "userId": "alice", "expiresAt": "2999-12-31T23:59:59Z"}
        policy, _ = _authorize("vams_x", record=record)
        assert policy["policyDocument"]["Statement"][0]["Effect"] == "Allow"


@pytest.mark.unit
class TestRequestToClaims:
    def test_a_cross_call_still_acts_as_the_identity(self):
        # Every internal caller (workflow dispatch, system pipelines, bucket sync, seeded writes).
        claims = request_to_claims({"lambdaCrossCall": {"userName": RESERVED}})
        assert claims["tokens"] == [RESERVED]
        assert CLAIMS_CHECK_FAILED not in claims

    def test_a_cross_call_without_a_user_defaults_to_the_identity(self):
        claims = request_to_claims({"lambdaCrossCall": {}})
        assert claims["tokens"] == [RESERVED]
        assert CLAIMS_CHECK_FAILED not in claims

    def test_a_cross_call_for_a_user_is_unchanged(self):
        claims = request_to_claims({"lambdaCrossCall": {"userName": "alice"}})
        assert claims["tokens"] == ["alice"]
        assert CLAIMS_CHECK_FAILED not in claims

    @pytest.mark.parametrize("name", VARIANTS)
    def test_an_api_request_naming_the_identity_is_marked_denied(self, name):
        event = {"requestContext": {"authorizer": {"vams:tokens": '["%s"]' % name.replace("\n", "\\n"),
                                                   "vams:roles": '["admin"]'}}}
        claims = request_to_claims(event)
        assert claims[CLAIMS_CHECK_FAILED] is True
        assert claims["roles"] == []

    def test_every_username_claim_source_is_covered(self):
        for claim in ("cognito:username", "username", "sub", "upn", "email"):
            claims = request_to_claims({"requestContext": {"authorizer": {claim: RESERVED, "vams:roles": '["admin"]'}}})
            assert claims.get(CLAIMS_CHECK_FAILED) is True, claim

    def test_a_hook_that_rewrites_the_tokens_cannot_reintroduce_the_identity(self):
        # The final token list, after customAuthClaimsCheckOverride, is what is checked.
        import backend.backend.handlers.auth as auth_module

        def rewriting_hook(claims_and_roles, request):
            claims_and_roles["tokens"] = [RESERVED]
            return claims_and_roles

        event = {"requestContext": {"requestId": "req-1", "authorizer": {"vams:tokens": '["alice"]',
                                                                       "vams:roles": '["admin"]'}}}
        with patch.object(auth_module, "customAuthClaimsCheckOverride", rewriting_hook):
            claims = request_to_claims(event)
        assert claims[CLAIMS_CHECK_FAILED] is True
        assert claims["roles"] == []

    def test_the_refusal_is_logged_with_the_request_id_and_no_token(self):
        import backend.backend.handlers.auth as auth_module
        event = {"requestContext": {"requestId": "req-42", "authorizer": {"vams:tokens": '["System_User"]'}}}
        with patch.object(auth_module, "logger") as log:
            request_to_claims(event)
        message = log.warning.call_args.args[0]
        assert "req-42" in message and "normalized match" in message
        assert "System_User" not in message

    def test_control_an_ordinary_api_request_is_untouched(self):
        claims = request_to_claims({"requestContext": {"authorizer": {"vams:tokens": '["alice"]',
                                                                     "vams:roles": '["admin"]'}}})
        assert claims["tokens"] == ["alice"]
        assert claims["roles"] == ["admin"]
        assert CLAIMS_CHECK_FAILED not in claims


@pytest.mark.unit
class TestIdentityCannotBeCreated:
    def _models(self):
        from backend.backend.models.user import CreateCognitoUserRequestModel
        from backend.backend.models.apiKeys import CreateApiKeyRequestModel
        from backend.backend.models.roleConstraints import (
            CreateUserRolesRequestModel, UpdateUserRolesRequestModel, DeleteUserRolesRequestModel)
        return CreateCognitoUserRequestModel, CreateApiKeyRequestModel, (
            CreateUserRolesRequestModel, UpdateUserRolesRequestModel, DeleteUserRolesRequestModel)

    @pytest.mark.parametrize("name", [v for v in VARIANTS if "\n" not in v])
    def test_cognito_user_create_refuses_it(self, name):
        user_model, _, _ = self._models()
        with pytest.raises(ValueError, match="cannot be used or removed|is invalid"):
            user_model(userId=name, email="a@example.com")

    @pytest.mark.parametrize("name", [v for v in VARIANTS if "\n" not in v])
    def test_api_key_create_refuses_it(self, name):
        _, key_model, _ = self._models()
        with pytest.raises(ValueError, match="cannot be used or removed|is invalid"):
            key_model(apiKeyName="k", userId=name, description="d")

    @pytest.mark.parametrize("name", [v for v in VARIANTS if "\n" not in v])
    def test_role_assignment_refuses_it(self, name):
        _, _, role_models = self._models()
        for model in role_models[:2]:
            with pytest.raises(ValueError, match="cannot be used or removed|is invalid"):
                model(userId=name, roleName=["admin"])
        with pytest.raises(ValueError, match="cannot be used or removed|is invalid"):
            role_models[2](userId=name)

    def test_controls_ordinary_ids_are_accepted(self):
        user_model, key_model, role_models = self._models()
        assert user_model(userId="alice", email="a@example.com").userId == "alice"
        assert key_model(apiKeyName="k", userId="alice", description="d").userId == "alice"
        assert role_models[0](userId="alice", roleName=["admin"]).userId == "alice"
        assert user_model(userId="system_users", email="a@example.com").userId == "system_users"


@pytest.mark.unit
class TestNoRepeatedLiteral:
    def test_backend_code_imports_the_constant_instead_of_repeating_the_literal(self):
        root = pathlib.Path(__file__).resolve().parents[3] / "backend"
        # The one other definition: a standard-library-only module a pipeline vendors byte-identical, so it
        # cannot import common.constants. Its literal is pinned equal to SYSTEM_USER_ID by
        # tests/common/test_workflowProvenance.py.
        vendorable = {root / "common" / "workflows" / "workflowProvenance.py"}
        offenders = []
        for path in root.rglob("*.py"):
            if path.name == "constants.py" and path.parent.name == "common":
                continue
            if path in vendorable:
                continue
            source = path.read_text(encoding="utf-8")
            if "SYSTEM_USER" not in source:
                continue
            for tok in tokenize.generate_tokens(io.StringIO(source).readline):
                if tok.type == tokenize.STRING and tok.string.strip("\"'") == RESERVED:
                    offenders.append(f"{path.relative_to(root)}:{tok.start[0]}")
        assert offenders == []

    def test_unicode_normalization_is_not_what_hides_the_variants(self):
        # Guard on the test data itself: the compatibility and lookalike spellings differ from the
        # plain one after NFKC, so the helper's folding is what is being exercised.
        assert unicodedata.normalize("NFKC", "SYSTЕM_USER") != RESERVED
