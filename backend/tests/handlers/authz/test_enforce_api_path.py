# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``CasbinEnforcer.enforceAPIPath``: a Tier 1 probe of a route other than the one being served.

It never auto-approves (it ignores ``lambdaCrossCall``), refuses a caller whose custom claims check
failed, and audits only when it is given an event.
"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import backend.backend.handlers.authz as authz
from backend.backend.handlers.authz import CasbinEnforcer

USER_ID = "probe-user"
CLAIMS = {"tokens": [USER_ID], "roles": [], "mfaEnabled": True}
MARKED = {**CLAIMS, "claimsCheckFailed": True}


def _service(allowed):
    """A cached service that allows an API route only when (path, method) is in `allowed`."""
    def enforce(obj, act):
        return obj.get("object__type") == "api" and (obj.get("route__path"), act) in allowed
    return SimpleNamespace(enforce=enforce, _dateTime_Cached=datetime.now(), _mfaEnabled=True)


@pytest.fixture
def isolated(monkeypatch):
    enforcers = {}
    monkeypatch.setattr(authz, "casbin_user_enforcer_map", enforcers)
    monkeypatch.setattr(authz, "casbin_user_policy_map", {})
    audit = MagicMock()
    monkeypatch.setattr(authz, "log_authorization_api", audit)
    monkeypatch.setattr(authz, "log_authorization", MagicMock())
    monkeypatch.setattr(authz.CasbinEnforcerService, "_create_policy_text",
                        MagicMock(return_value=authz.POLICY_TEXT_DENY_ALL))
    enforcers[USER_ID] = _service({("/probe/x", "POST")})
    return SimpleNamespace(audit=audit)


@pytest.mark.unit
class TestEnforceApiPath:
    def test_a_role_allowed_the_route_gets_true_and_other_routes_false(self, isolated):
        enforcer = CasbinEnforcer(dict(CLAIMS))
        assert enforcer.enforceAPIPath("/probe/x", "POST") is True
        assert enforcer.enforceAPIPath("/other", "POST") is False
        assert enforcer.enforceAPIPath("/probe/x", "GET") is False

    def test_a_cross_call_is_not_auto_approved(self, isolated, monkeypatch):
        monkeypatch.setattr(authz, "request_to_claims", lambda event: dict(CLAIMS))
        enforcer = CasbinEnforcer(dict(CLAIMS))
        event = {"lambdaCrossCall": True}
        # Control: enforceAPI auto-approves a cross-call that carries a user.
        assert enforcer.enforceAPI(event) is True
        assert enforcer.enforceAPIPath("/other", "POST") is False

    def test_a_failed_claims_check_is_refused_for_a_route_the_role_allows(self, isolated):
        assert CasbinEnforcer(dict(CLAIMS)).enforceAPIPath("/probe/x", "POST") is True
        marked = CasbinEnforcer(dict(MARKED))
        assert marked.enforceAPIPath("/probe/x", "POST") is False

    def test_the_check_is_audited_only_when_an_event_is_given(self, isolated):
        enforcer = CasbinEnforcer(dict(CLAIMS))
        enforcer.enforceAPIPath("/probe/x", "POST")
        isolated.audit.assert_not_called()
        event = {"requestContext": {"requestId": "r1"}}
        enforcer.enforceAPIPath("/probe/x", "POST", event)
        isolated.audit.assert_called_once_with(
            event, True, {"action": "POST", "obj": {"object__type": "api", "route__path": "/probe/x"}})

    def test_a_denial_is_audited_too(self, isolated):
        event = {"requestContext": {"requestId": "r1"}}
        CasbinEnforcer(dict(CLAIMS)).enforceAPIPath("/other", "POST", event)
        assert isolated.audit.call_args.args[1] is False

    def test_an_audit_failure_does_not_change_the_answer(self, isolated):
        isolated.audit.side_effect = RuntimeError("log group missing")
        event = {"requestContext": {"requestId": "r1"}}
        assert CasbinEnforcer(dict(CLAIMS)).enforceAPIPath("/probe/x", "POST", event) is True
