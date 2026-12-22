# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A caller that authenticated with an API key can neither create an API key nor change a key's
expiration (issue #433), in the administrative and the self-service scope alike. Reads, description
changes, deactivation and deletes stay open to it. A user signed in through an identity provider is
unaffected. The requests carry the authorizer context API Gateway passes to the handler, read by the
real request_to_claims, and the refusal decides on the authorizer's vams:authMethod marking."""

import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault('API_KEY_STORAGE_TABLE_NAME', 'test-api-key-table')
os.environ.setdefault('USER_ROLES_STORAGE_TABLE_NAME', 'test-user-roles-table')

from backend.backend.handlers import auth as auth_module
from backend.backend.handlers.auth import apiKeyService
from backend.backend.handlers.auth.apiKeyService import lambda_handler

USER = "automation-user"
KEY_ID = "11111111-1111-4111-8111-111111111111"
CREATE_REFUSAL = ("API keys cannot be created with an API key. "
                  "Sign in through your identity provider to create one.")
EXPIRATION_REFUSAL = ("An API key's expiration cannot be changed with an API key. "
                      "Sign in through your identity provider to change it.")
LATER = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
CREATED = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

API_KEY_CALLER = {"vams:tokens": json.dumps([USER]), "vams:roles": json.dumps(["admin"]),
                  "vams:apiKeyId": KEY_ID, "vams:authMethod": "apiKey"}
JWT_CALLER = {"vams:tokens": json.dumps([USER]), "vams:roles": json.dumps(["admin"])}


def _record():
    return {"apiKeyId": KEY_ID, "apiKeyName": "ci", "apiKeyHash": "h",  # pragma: allowlist secret
            "description": "", "userId": USER, "createdBy": USER, "createdAt": CREATED,
            "updatedAt": CREATED, "expiresAt": LATER, "isActive": "true"}


def _real_to_update_expr(record, op="SET"):
    keys = list(record)
    names = ["#f%d" % n for n in range(len(keys))]
    values = [":v%d" % n for n in range(len(keys))]
    expr = op + " " + ", ".join("%s = %s" % (a, b) for a, b in zip(names, values))
    return dict(zip(names, keys)), {v: record[k] for k, v in zip(keys, values)}, expr


def _run(claims, method, path, body=None, key_id=None):
    table = MagicMock()
    table.get_item.return_value = {"Item": _record()}
    table.scan.return_value = {"Items": []}
    table.query.return_value = {"Items": []}
    roles = MagicMock()
    roles.query.return_value = {"Items": [{"userId": USER, "roleName": "admin"}]}
    enforcer = MagicMock()
    enforcer.enforceAPI.return_value = True
    event = {"requestContext": {"http": {"method": method, "path": path},
                                "authorizer": {"jwt": {"claims": claims}}},
             "headers": {"authorization": "Bearer t"}}
    if key_id:
        event["pathParameters"] = {"apiKeyId": key_id}
    if body is not None:
        event["body"] = json.dumps(body)
    # The suite stubs the handlers.auth import; bind the real claims reader.
    with patch.object(apiKeyService, "request_to_claims", auth_module.request_to_claims), \
         patch.object(apiKeyService, "CasbinEnforcer", return_value=enforcer), \
         patch.object(apiKeyService, "log_auth_changes"), \
         patch.object(apiKeyService, "to_update_expr", _real_to_update_expr), \
         patch.object(apiKeyService, "api_key_table", table), \
         patch.object(apiKeyService, "user_roles_table", roles):
        response = lambda_handler(event, {})
    return response, table


def _message(response):
    return json.loads(response["body"])["message"]


@pytest.mark.unit
class TestAnApiKeyCannotMintOrExtendAKey:
    @pytest.mark.parametrize("path,body", [
        ("/auth/api-keys", {"apiKeyName": "renewed", "userId": USER, "description": "x"}),
        ("/auth/user/api-keys", {"apiKeyName": "renewed", "description": "x", "expiresAt": LATER}),
    ], ids=["admin scope", "user scope"])
    def test_a_create_is_refused_and_nothing_is_written(self, path, body):
        response, table = _run(API_KEY_CALLER, "POST", path, body)
        assert response["statusCode"] == 403
        assert _message(response) == CREATE_REFUSAL
        table.put_item.assert_not_called()

    @pytest.mark.parametrize("path", ["/auth/api-keys/" + KEY_ID, "/auth/user/api-keys/" + KEY_ID],
                             ids=["admin scope", "user scope"])
    @pytest.mark.parametrize("expires", [LATER, ""], ids=["extend", "clear"])
    def test_an_expiration_change_is_refused_before_the_key_is_read(self, path, expires):
        if expires == "" and "/user/" in path:
            pytest.skip("the user scope refuses an empty expiration on its own")
        response, table = _run(API_KEY_CALLER, "PUT", path, {"expiresAt": expires}, KEY_ID)
        assert response["statusCode"] == 403
        assert _message(response) == EXPIRATION_REFUSAL
        table.get_item.assert_not_called()
        table.update_item.assert_not_called()

    def test_a_description_change_by_an_api_key_is_still_allowed(self):
        response, table = _run(API_KEY_CALLER, "PUT", "/auth/api-keys/" + KEY_ID, {"description": "d"}, KEY_ID)
        assert response["statusCode"] == 200
        table.update_item.assert_called_once()


@pytest.mark.unit
class TestASignedInUserIsUnaffected:
    def test_a_create_by_a_jwt_caller_is_not_refused(self):
        response, _table = _run(JWT_CALLER, "POST", "/auth/api-keys",
                                {"apiKeyName": "renewed", "userId": USER, "description": "x"})
        assert response["statusCode"] != 403

    def test_an_expiration_change_by_a_jwt_caller_is_not_refused(self):
        response, table = _run(JWT_CALLER, "PUT", "/auth/api-keys/" + KEY_ID, {"expiresAt": LATER}, KEY_ID)
        assert response["statusCode"] == 200
        table.update_item.assert_called_once()
