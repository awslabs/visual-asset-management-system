# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``policy_unavailable`` tells a denial the policy gave from one the engine gave in its place.

When a user's policy cannot be read (the retries of ``_create_policy_text`` run out) or the enforcer
cannot be built from it, every check is denied. ``policy_unavailable`` is True for those, and False
for a user whose policy denies (no role assignments, or a policy that does not grant the check), for
a user whose policy allows, and for the deny-all service of a failed claims check.
"""

from unittest.mock import MagicMock

import pytest

import backend.backend.handlers.authz as authz
from backend.backend.handlers.authz import CasbinEnforcer, CasbinEnforcerService

ASSET = {"object__type": "asset", "databaseId": "db1", "assetId": "a1"}
ALLOW_DB1_ASSET_GET = "\n".join([
    "g, user::alice, 'role::reader'",
    r"p, 'role::reader', (regexMatch(r.obj.object__type, '^asset\\Z')) && (regexMatch(r.obj.databaseId, '^db1\\Z')), GET, allow",
])


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setattr(authz, "casbin_user_enforcer_map", {})
    monkeypatch.setattr(authz, "casbin_user_policy_map", {})
    monkeypatch.setattr(authz, "log_authorization", MagicMock())
    monkeypatch.setattr(authz, "CASBIN_GET_POLICY_RETRY_DELAY_SECONDS", 0)


def _claims(user_id):
    return {"tokens": [user_id], "roles": [], "mfaEnabled": True}


@pytest.mark.unit
class TestPolicyUnavailable:
    def test_failed_policy_read_is_unavailable(self, isolated, monkeypatch):
        def failing_read(self):
            raise Exception("ProvisionedThroughputExceededException")

        monkeypatch.setattr(CasbinEnforcerService, "_create_policy_text_helper", failing_read)
        enforcer = CasbinEnforcer(_claims("alice"))

        assert enforcer.enforce(ASSET, "GET") is False
        assert enforcer.policy_unavailable() is True

    def test_policy_that_cannot_be_built_is_unavailable(self, isolated, monkeypatch):
        real_build = CasbinEnforcerService._create_casbin_enforcer_helper

        def failing_build(self, policy_text):
            if policy_text != authz.POLICY_TEXT_DENY_ALL:
                raise Exception("policy text could not be parsed")
            return real_build(self, policy_text)

        monkeypatch.setattr(CasbinEnforcerService, "_create_policy_text", lambda self: "p, broken")
        monkeypatch.setattr(CasbinEnforcerService, "_create_casbin_enforcer_helper", failing_build)
        enforcer = CasbinEnforcer(_claims("alice"))

        assert enforcer.enforce(ASSET, "GET") is False
        assert enforcer.policy_unavailable() is True

    def test_user_without_roles_is_decided_by_policy(self, isolated, monkeypatch):
        monkeypatch.setattr(CasbinEnforcerService, "_create_policy_text_helper", lambda self: "")
        enforcer = CasbinEnforcer(_claims("nobody"))

        assert enforcer.enforce(ASSET, "GET") is False
        assert enforcer.policy_unavailable() is False

    def test_policy_that_allows_and_denies_is_available(self, isolated, monkeypatch):
        """Positive control: the same user is allowed one asset and refused another by policy."""
        monkeypatch.setattr(CasbinEnforcerService, "_create_policy_text_helper",
                            lambda self: ALLOW_DB1_ASSET_GET)
        enforcer = CasbinEnforcer(_claims("alice"))

        assert enforcer.enforce(ASSET, "GET") is True
        assert enforcer.enforce({**ASSET, "databaseId": "db2"}, "GET") is False
        assert enforcer.policy_unavailable() is False

    def test_failed_claims_check_is_decided_by_policy(self, isolated):
        enforcer = CasbinEnforcer({**_claims("alice"), authz.CLAIMS_CHECK_FAILED: True})

        assert enforcer.enforce(ASSET, "GET") is False
        assert enforcer.policy_unavailable() is False
