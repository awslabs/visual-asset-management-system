# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who an asset notification reaches, decided by the real policy built from shipped constraints.

``tests/handlers/sendEmail/test_sendEmail_send_time_check.py`` and
``tests/handlers/compliance/test_complianceNotificationRecipients.py`` cover the recipient check with a
stand-in engine. Here the change email and a quarantine notice run through the real claims for a
Lambda cross-call (``handlers/auth``), the real policy generation and the real Casbin evaluation. Only
the role and constraint reads, the subscription, user and asset reads, and SNS are stubbed. Four
subscribers of one asset in ``db1`` tagged ``restricted``:

* ``ann`` holds the ``database-user`` template for ``db1``: both tiers of the asset GET pass, so she
  stays on the topic and is notified;
* ``ben`` held the same role and it was removed (no role assignment left; his user record stays): he
  is refused and removed;
* ``cat`` holds the ``compliance-readonly`` template for ``db1``: it grants the asset object but not
  the asset route, so she cannot open the asset and is removed;
* ``dan`` holds ``database-user`` for ``db1`` plus a deny of asset ``GET`` on the ``restricted`` tag: he
  is removed.

The subscription row is never written.
"""

import importlib.util
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module
from backend.backend.handlers.sendEmail import sendEmail
from backend.tests.handlers.authz import shipped_constraints

recipients = sys.modules.get("common.notificationRecipients")

DB = "db1"
ASSET = "turbine-blade"
TOPIC = "arn:aws:sns:us-east-1:123456789012:AssetTopicdb1-turbine-blade-0123456789abcdef"  # pragma: allowlist secret - test fixture, an SNS topic ARN with an example account
TABLES = {"SUBSCRIPTIONS_STORAGE_TABLE": "subs", "USER_STORAGE_TABLE": "users",
          "USER_ROLES_STORAGE_TABLE": "user-roles", "ASSET_STORAGE_TABLE": "assets"}

DENY_RESTRICTED_GET = {
    "constraintId": "deny-restricted-get",
    "name": "deny-restricted-get",
    "objectType": "asset",
    "criteriaAnd": [{"field": "tags", "operator": "contains", "value": "restricted"}],
    "criteriaOr": [],
    "groupPermissions": [{"groupId": "restricted-deny", "permission": "GET", "permissionType": "deny"}],
}

ROLE_CONSTRAINTS = {
    "db1-user": shipped_constraints.template_constraints("database-user.json", "db1-user", {"DATABASE_ID": DB}),
    "db1-compliance-ro": shipped_constraints.template_constraints(
        "compliance-readonly.json", "db1-compliance-ro", {"DATABASE_ID": DB}),
    "restricted-deny": [DENY_RESTRICTED_GET],
}
ROLES_BY_USER = {
    "ann": ["db1-user"],
    "ben": [],
    "cat": ["db1-compliance-ro"],
    "dan": ["db1-user", "restricted-deny"],
}
ADDRESS = {user: f"{user}@example.com" for user in ROLES_BY_USER}
ARN = {user: f"{TOPIC}:{n:08d}-aaaa-bbbb-cccc-dddddddddddd" for n, user in enumerate(sorted(ROLES_BY_USER))}

ASSET_ROW = {
    "assetId": {"S": ASSET}, "databaseId": {"S": DB}, "assetName": {"S": "Turbine Blade"},
    "assetType": {"S": ".glb"}, "tags": {"L": [{"S": "restricted"}]}, "currentVersionId": {"S": "3"},
    "snsTopic": {"S": TOPIC},
}


def _real_auth_module():
    """The production handlers/auth/__init__.py under its own name (this directory stubs
    ``handlers.auth``), for the claims a Lambda cross-call gets."""
    path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend",
                                        "handlers", "auth", "__init__.py"))
    spec = importlib.util.spec_from_file_location("vams_real_handlers_auth_for_recipient_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _real_compliance_notifications():
    """handlers/compliance/complianceNotifications.py by path, as the compliance functions load it."""
    path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend",
                                        "handlers", "compliance", "complianceNotifications.py"))
    spec = importlib.util.spec_from_file_location("vams_compliance_notifications_for_recipient_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch("boto3.client", return_value=MagicMock()):
        spec.loader.exec_module(module)
    return module


class Dynamo:
    """The asset, subscription, user and user-role reads; any write is recorded."""

    def __init__(self):
        self.writes = []

    def query(self, **kwargs):
        if kwargs["TableName"] == TABLES["ASSET_STORAGE_TABLE"]:
            return {"Items": [ASSET_ROW]}
        if kwargs["TableName"] == TABLES["USER_ROLES_STORAGE_TABLE"]:
            user = kwargs["ExpressionAttributeValues"][":userId"]["S"]
            return {"Items": [{"userId": {"S": user}}] if ROLES_BY_USER[user] else []}
        raise AssertionError(kwargs["TableName"])

    def get_item(self, **kwargs):
        if kwargs["TableName"] == TABLES["SUBSCRIPTIONS_STORAGE_TABLE"]:
            return {"Item": {"subscribers": {"L": [{"S": user} for user in sorted(ROLES_BY_USER)]}}}
        if kwargs["TableName"] == TABLES["USER_STORAGE_TABLE"]:
            user = kwargs["Key"]["userId"]["S"]
            return {"Item": {"userId": {"S": user}, "email": {"S": ADDRESS[user]}}}
        raise AssertionError(kwargs["TableName"])

    def put_item(self, **kwargs):
        self.writes.append(kwargs)

    update_item = delete_item = put_item


class Sns:
    def __init__(self):
        self.unsubscribed = []
        self.published = []

    def list_subscriptions_by_topic(self, **kwargs):
        return {"Subscriptions": [{"SubscriptionArn": ARN[user], "Endpoint": ADDRESS[user].upper(),
                                   "Protocol": "email", "TopicArn": TOPIC} for user in sorted(ROLES_BY_USER)]}

    def unsubscribe(self, **kwargs):
        self.unsubscribed.append(kwargs["SubscriptionArn"])

    def publish(self, **kwargs):
        self.published.append(kwargs)
        return {"MessageId": "m-1"}


@pytest.fixture
def world(monkeypatch):
    """Real claims and the real engine behind the recipient check, with only the reads stubbed."""
    auth = _real_auth_module()
    dynamo, sns = Dynamo(), Sns()

    monkeypatch.setattr(authz_module, "casbin_user_policy_map", {})
    monkeypatch.setattr(authz_module, "casbin_user_enforcer_map", {})
    monkeypatch.setattr(authz_module, "log_authorization", MagicMock())
    monkeypatch.setattr(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                        lambda self: [{"userId": self._user_id, "roleName": role}
                                      for role in ROLES_BY_USER[self._user_id]])
    monkeypatch.setattr(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                        lambda self, role_names: [c for role in role_names for c in ROLE_CONSTRAINTS[role]])
    # raising=False: on a build whose check lives in sendEmail, the same names are bound there.
    for module in (sendEmail, recipients):
        if module is None:
            continue
        monkeypatch.setattr(module, "CasbinEnforcer", authz_module.CasbinEnforcer, raising=False)
        monkeypatch.setattr(module, "request_to_claims", auth.request_to_claims, raising=False)
        monkeypatch.setattr(module, "dynamodb_client", dynamo, raising=False)
        monkeypatch.setattr(module, "sns_client", sns, raising=False)
        monkeypatch.setattr(module, "log_authorization", MagicMock(), raising=False)
    for name, value in (("asset_table_name", "assets"), ("subscription_table_name", "subs"),
                        ("user_table_name", "users"), ("user_roles_table_name", "user-roles")):
        for module in (sendEmail, recipients):
            if module is not None:
                monkeypatch.setattr(module, name, value, raising=False)
    return dynamo, sns


def _kept(sns):
    return sorted(user for user in ROLES_BY_USER if ARN[user] not in sns.unsubscribed)


@pytest.mark.unit
class TestRecipientsDecidedByTheRealPolicy:
    def test_the_roles_decide_as_the_asset_routes_would(self):
        """Control: the four policies answer the two checks as described, before any notification."""
        auth = _real_auth_module()
        route = {"object__type": "api", "route__path": f"/database/{DB}/assets/{ASSET}"}
        obj = {"object__type": "asset", "databaseId": DB, "assetId": ASSET, "assetName": "Turbine Blade",
               "assetType": ".glb", "tags": ["restricted"]}
        answers = {}
        with patch.object(authz_module, "casbin_user_policy_map", {}), \
                patch.object(authz_module, "casbin_user_enforcer_map", {}), \
                patch.object(authz_module, "log_authorization", MagicMock()), \
                patch.object(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                             lambda self: [{"userId": self._user_id, "roleName": r}
                                           for r in ROLES_BY_USER[self._user_id]]), \
                patch.object(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                             lambda self, names: [c for r in names for c in ROLE_CONSTRAINTS[r]]):
            for user in sorted(ROLES_BY_USER):
                claims = auth.request_to_claims({"lambdaCrossCall": {"userName": user, "mfaEnabled": True}})
                service = authz_module.CasbinEnforcer(claims).service_object
                answers[user] = (service.enforce(route, "GET"), service.enforce(obj, "GET"))
        assert answers == {"ann": (True, True), "ben": (False, False), "cat": (False, True),
                           "dan": (True, False)}

    def test_change_email_reaches_only_the_subscriber_who_can_view_the_asset(self, world):
        dynamo, sns = world

        response = sendEmail.lambda_handler({"assetId": ASSET, "databaseId": DB}, None)

        assert _kept(sns) == ["ann"]
        assert response["statusCode"] == 200
        assert len(sns.published) == 1
        assert dynamo.writes == []

    def test_quarantine_notice_reaches_only_the_subscriber_who_can_view_the_asset(self, world, monkeypatch):
        dynamo, sns = world
        notifications = _real_compliance_notifications()
        monkeypatch.setattr(notifications, "dynamodb_client", dynamo)
        monkeypatch.setattr(notifications, "sns_client", sns)
        monkeypatch.setattr(notifications, "asset_table_name", "assets")

        notifications.notify_quarantine(DB, ASSET, "schema-1", ["rule-a"])

        assert _kept(sns) == ["ann"]
        assert len(sns.published) == 1
        assert dynamo.writes == []
