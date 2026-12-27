# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A sign-in POST with no body keeps the email a user recorded through the API.

A user whose token has no ``email`` claim records a profile email with
``POST /auth/loginProfile/{userId}`` and a JSON body. The web app's sign-in sends the same
POST with no body; that must not replace the recorded email with "". A token email still
takes precedence, and an explicit body email is still honoured.

The handler runs against a moto DynamoDB table and the real default
``customAuthProfileLoginWriteOverride`` (the shared conftest stubs it out).
"""

import importlib.util
import json
import os
import sys
import types
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.auth.authLoginProfile import lambda_handler

lp = sys.modules[lambda_handler.__module__]

_USER = "test-user-id"
_HOOK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
    "backend", "customConfigCommon", "customAuthLoginProfile.py",
)


# Names the hook imports at load time. The default email override uses none of them, so
# stand-ins are enough; they are set through monkeypatch so the shared modules are restored.
_HOOK_IMPORTS = {
    "handlers.auth": {"request_to_claims": MagicMock()},
    "handlers.authz": {"CasbinEnforcer": MagicMock()},
    "common.constants": {"STANDARD_JSON_RESPONSE": {}},
    "customLogging.logger": {"safeLogger": MagicMock()},
}


def _real_override(monkeypatch):
    for name, attrs in _HOOK_IMPORTS.items():
        if name not in sys.modules:
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        for attr, value in attrs.items():
            if not hasattr(sys.modules[name], attr):
                monkeypatch.setattr(sys.modules[name], attr, value, raising=False)
    spec = importlib.util.spec_from_file_location("_real_customAuthLoginProfile_2237", _HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.customAuthProfileLoginWriteOverride


def _post(body=None, token_email=None):
    authorizer = {'principalId': _USER, 'sub': _USER}
    if token_email is not None:
        authorizer['email'] = token_email
    event = {
        'requestContext': {
            'http': {'method': 'POST', 'path': f'/auth/loginProfile/{_USER}'},
            'authorizer': authorizer,
        },
        'pathParameters': {'userId': _USER},
        'headers': {'Authorization': 'Bearer test-token'},
    }
    if body is not None:
        event['body'] = json.dumps(body)
    return event


def _stored(table):
    return table.get_item(Key={'userId': _USER}, ConsistentRead=True).get('Item')


@pytest.fixture
def user_table(monkeypatch):
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    monkeypatch.setattr(lp, "CasbinEnforcer", enforcer)
    monkeypatch.setattr(lp, "request_to_claims", lambda event: {"tokens": [_USER], "roles": ["r"]})
    monkeypatch.setattr(lp, "customAuthProfileLoginWriteOverride", _real_override(monkeypatch))

    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table = resource.create_table(
            TableName="test-user-table-2237",
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(lp, "user_table", table)
        yield table


def test_sign_in_without_body_or_token_email_keeps_recorded_email(user_table):
    response = lambda_handler(_post(body={'email': 'someone@example.com'}), {})
    assert response['statusCode'] == 200
    assert _stored(user_table) == {'userId': _USER, 'email': 'someone@example.com'}

    response = lambda_handler(_post(), {})

    assert response['statusCode'] == 200
    assert json.loads(response['body'])['email'] == 'someone@example.com'
    assert _stored(user_table) == {'userId': _USER, 'email': 'someone@example.com'}


def test_body_without_email_keeps_recorded_email(user_table):
    lambda_handler(_post(body={'email': 'someone@example.com'}), {})

    response = lambda_handler(_post(body={}), {})

    assert response['statusCode'] == 200
    assert _stored(user_table) == {'userId': _USER, 'email': 'someone@example.com'}


def test_token_email_replaces_recorded_email(user_table):
    lambda_handler(_post(body={'email': 'someone@example.com'}), {})

    response = lambda_handler(_post(token_email='token@example.com'), {})

    assert response['statusCode'] == 200
    assert _stored(user_table) == {'userId': _USER, 'email': 'token@example.com'}


def test_body_email_replaces_recorded_email(user_table):
    lambda_handler(_post(body={'email': 'someone@example.com'}), {})

    response = lambda_handler(_post(body={'email': 'other@example.com'}), {})

    assert response['statusCode'] == 200
    assert _stored(user_table) == {'userId': _USER, 'email': 'other@example.com'}


def test_new_user_without_body_or_token_email_stores_empty_email(user_table):
    response = lambda_handler(_post(), {})

    assert response['statusCode'] == 200
    assert _stored(user_table) == {'userId': _USER, 'email': ''}


def test_body_empty_email_clears_recorded_email(user_table):
    lambda_handler(_post(body={'email': 'someone@example.com'}), {})

    response = lambda_handler(_post(body={'email': ''}), {})

    assert response['statusCode'] == 200
    assert _stored(user_table) == {'userId': _USER, 'email': ''}
