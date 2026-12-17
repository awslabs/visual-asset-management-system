# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cognito password reset, update and delete refuse the reserved system identity, as create does, and
still accept a normal user id and an id that normalizes to one."""

import json

import pytest

from backend.backend.handlers.auth.cognitoUserService import lambda_handler
from backend.tests.handlers.auth.test_cognitoUserService_password_reset import (  # noqa: F401
    CONFIRMED_BODY, auth_allowed, mock_cognito)

REFUSAL = "The system identity cannot be used or removed as a userId."


def _event(method, user_id, suffix="", body=None):
    event = {
        'requestContext': {'http': {'method': method, 'path': f"/user/cognito/{user_id}{suffix}"}},
        'pathParameters': {'userId': user_id},
        'headers': {'authorization': 'Bearer test-token'},
    }
    if body is not None:
        event['body'] = body
    return event


ROUTES = {
    "reset": lambda uid: _event("POST", uid, "/resetPassword", CONFIRMED_BODY),
    "update": lambda uid: _event("PUT", uid, "", json.dumps({"email": "a@example.com"})),
    "delete": lambda uid: _event("DELETE", uid),
}
ADMIN_CALLS = ("admin_set_user_password", "admin_create_user", "admin_update_user_attributes",
               "admin_delete_user")


@pytest.mark.unit
class TestReservedIdentityIsRefused:
    @pytest.mark.parametrize("route", ROUTES)
    @pytest.mark.parametrize("user_id", ["SYSTEM_USER", "system_user"])
    def test_the_reserved_identity_is_refused_before_any_cognito_call(self, mock_cognito, route, user_id):
        response = lambda_handler(ROUTES[route](user_id), None)
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["message"] == REFUSAL
        for name in ADMIN_CALLS:
            getattr(mock_cognito, name).assert_not_called()

    @pytest.mark.parametrize("route", ROUTES)
    def test_a_normal_user_id_passes_the_validator(self, mock_cognito, route):
        response = lambda_handler(ROUTES[route]("some.user@example.com"), None)
        assert REFUSAL not in response["body"]
