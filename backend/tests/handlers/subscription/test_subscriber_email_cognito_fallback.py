# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A subscriber with no VAMS user profile is subscribed with the email of their Amazon Cognito user (#1354).

The profile is written at a web or VamsCLI sign-in. A user created through the API
(`vamscli user cognito create -u <id> -e <email>`) who signed in nowhere, or who uses an API key, has none,
and was refused with "does not have a valid email to use" unless the user id was itself an email address.

- a signed-in user keeps the profile email, and Cognito is not read;
- a user with no profile gets the email of their Cognito user;
- a user who exists nowhere, a deployment without a pool (not Cognito, or Lambda functions in the VPC) and a
  Cognito read that fails behave as before.
"""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from tests.handlers.subscription.test_subscriptionService_sns_topic_name import _load_subscription_service

POOL = "us-east-1_TESTPOOL"


def _profiles(items):
    table = MagicMock()
    table.get_item.side_effect = lambda Key: {"Item": items[Key["userId"]]} if Key["userId"] in items else {}
    return table


def _cognito(users, error=None):
    client = MagicMock()

    def admin_get_user(UserPoolId, Username):
        assert UserPoolId == POOL
        if error:
            raise error
        if Username not in users:
            raise ClientError({"Error": {"Code": "UserNotFoundException", "Message": "x"}}, "AdminGetUser")
        return {"UserAttributes": [{"Name": "sub", "Value": "0"}, {"Name": "email", "Value": users[Username]}]}

    client.admin_get_user.side_effect = admin_get_user
    return client


def _service(with_pool=True, error=None):
    m = _load_subscription_service()
    dynamo = MagicMock()
    dynamo.Table.side_effect = lambda name: _profiles({"signed-in": {"userId": "signed-in", "email": "p@example.com"}})
    m.dynamodb = dynamo
    m.user_pool_id = POOL if with_pool else ""
    m.cognito_client = _cognito({"api-user": "api@example.com", "signed-in": "pool@example.com"}, error) \
        if with_pool else None
    return m


@pytest.mark.unit
class TestSubscriberEmail:
    def test_a_signed_in_user_keeps_the_profile_email_and_cognito_is_not_read(self):
        m = _service()
        assert m.get_userProfile_Email("signed-in") == "p@example.com"
        m.cognito_client.admin_get_user.assert_not_called()

    def test_a_user_with_no_profile_gets_the_cognito_email(self):
        assert _service().get_userProfile_Email("api-user") == "api@example.com"

    def test_a_user_that_exists_nowhere_is_refused_as_before(self):
        assert _service().get_userProfile_Email("nobody-1") == "INVALID_FORMAT"

    def test_an_email_shaped_id_with_no_record_is_used_as_it_is(self):
        assert _service().get_userProfile_Email("someone@example.com") == "someone@example.com"

    def test_a_deployment_without_a_pool_behaves_as_before(self):
        assert _service(with_pool=False).get_userProfile_Email("api-user") == "INVALID_FORMAT"

    def test_a_failed_cognito_read_behaves_as_before(self):
        denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "AdminGetUser")
        assert _service(error=denied).get_userProfile_Email("api-user") == "INVALID_FORMAT"
