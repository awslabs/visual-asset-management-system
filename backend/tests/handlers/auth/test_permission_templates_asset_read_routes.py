# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the shipped roles get from the asset history and asset execution routes, through real Casbin.

The routes decide Tier 2 on the asset record, or on the archived ``<databaseId>#deleted`` stand-in when
there is none, before they answer 404. The ``database-user`` and ``database-readonly`` templates grant
only the live database id, so in their own database they are refused an archived asset and, the same
way, a missing one (``403`` for both). The seeded ``admin`` role and the ``database-admin`` template
also cover the archived id: they read an archived asset and are told a missing one is not found.

The policy comes from the templates and the seeded construct through the real policy builder and
Casbin, with only the user-role and policy table reads, the claims of the request and the audit
writers stubbed. Each test restores the module state it changes.
"""

import json
import re
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module  # noqa: E402
from backend.backend.common.apiRoutes import (  # noqa: E402
    API_GET_ASSET_HISTORY, API_WORKFLOW_EXECUTIONS, API_WORKFLOW_EXECUTIONS_BY_WORKFLOW, GET)
from backend.tests.handlers.authz import shipped_constraints  # noqa: E402
from tests.handlers.assets import test_assetHistory_handler as hist  # noqa: E402
from tests.handlers.workflows.test_asset_execution_list_dual_cursor import MOD, le  # noqa: E402

USER_ID = "read-routes-user"
DB = "dbX"
ASSET = "a1"
CLAIMS = {"tokens": [USER_ID], "roles": [], "mfaEnabled": True}


def _template(name):
    role = f"{name.split('.')[0]}-role"
    return role, shipped_constraints.template_constraints(name, role, {"DATABASE_ID": DB})


ROLES = {
    "seeded admin": lambda: ("admin", shipped_constraints.seeded_constraints("admin")),
    "database-admin template": lambda: _template("database-admin.json"),
    "database-user template": lambda: _template("database-user.json"),
    "database-readonly template": lambda: _template("database-readonly.json"),
}

COVERS_ARCHIVED = {"live": 200, "archived": 200, "missing": 404}
LIVE_ONLY = {"live": 200, "archived": 403, "missing": 403}
EXPECTED = {
    "seeded admin": COVERS_ARCHIVED,
    "database-admin template": COVERS_ARCHIVED,
    "database-user template": LIVE_ONLY,
    "database-readonly template": LIVE_ONLY,
}


def _record(state):
    if state == "live":
        return {"databaseId": DB, "assetId": ASSET, "assetName": "Part", "assetType": ".glb", "tags": []}
    if state == "archived":
        return {"databaseId": DB + "#deleted", "assetId": ASSET, "assetName": "Part", "assetType": ".glb",
                "tags": [], "status": "archived"}
    return None


@pytest.fixture
def enforcer_for():
    """Build the real CasbinEnforcer for a role. The policy and enforcer caches are cleared on every
    build and restored afterwards."""
    state = {"role": None, "constraints": []}
    previous_policy_map = authz_module.casbin_user_policy_map
    previous_enforcer_map = authz_module.casbin_user_enforcer_map

    def build(role):
        state["role"], state["constraints"] = ROLES[role]()
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        return authz_module.CasbinEnforcer(dict(CLAIMS, roles=[state["role"]]))

    with patch.object(
        authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
        side_effect=lambda *args, **kwargs: [{"userId": USER_ID, "roleName": state["role"]}],
    ), patch.object(
        authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
        side_effect=lambda role_names: state["constraints"],
    ), patch.object(authz_module, "request_to_claims", return_value=dict(CLAIMS)), \
            patch.object(authz_module, "log_authorization", MagicMock()), \
            patch.object(authz_module, "log_authorization_api", MagicMock()):
        try:
            yield build
        finally:
            authz_module.casbin_user_policy_map = previous_policy_map
            authz_module.casbin_user_enforcer_map = previous_enforcer_map


def _history(enforcer, state, monkeypatch):
    m = hist._load()
    record = _record(state)
    asset_table = MagicMock()
    asset_table.get_item.side_effect = (
        lambda Key: {"Item": record} if record and Key["databaseId"] == record["databaseId"] else {})
    history_table = MagicMock()
    history_table.query.return_value = {"Items": []}
    monkeypatch.setattr(m, "CasbinEnforcer", MagicMock(return_value=enforcer))
    monkeypatch.setattr(m, "request_to_claims", MagicMock(return_value=dict(CLAIMS)))
    monkeypatch.setattr(m, "asset_table", asset_table)
    monkeypatch.setattr(m, "history_table", history_table)
    return m.lambda_handler(hist._event(db=DB, aid=ASSET), MagicMock())


def _executions(enforcer, state, monkeypatch, workflow=None):
    monkeypatch.setattr(le, "claims_and_roles", dict(CLAIMS))
    path = f"/database/{DB}/assets/{ASSET}/workflows/executions" + (f"/{workflow}" if workflow else "")
    event = {"requestContext": {"http": {"method": "GET", "path": path}},
             "pathParameters": {"databaseId": DB, "assetId": ASSET, **({"workflowId": workflow} if workflow else {})},
             "queryStringParameters": {}}
    with patch(f"{MOD}.CasbinEnforcer", return_value=enforcer), \
            patch(f"{MOD}.get_asset_details", return_value=_record(state)), \
            patch(f"{MOD}.dynamodb", MagicMock()):
        return le.get_executions(event, DB, ASSET, "wf-db" if workflow else None, workflow, {})


ROUTES = {
    "history": (API_GET_ASSET_HISTORY, _history),
    "executions": (API_WORKFLOW_EXECUTIONS, _executions),
    "execution-detail": (API_WORKFLOW_EXECUTIONS_BY_WORKFLOW,
                         lambda enforcer, state, mp: _executions(enforcer, state, mp, workflow="wf1")),
}


def _route_path(route):
    return re.sub(r"\{[^/{}]+\}", "wf1", route.path.replace("{databaseId}", DB).replace("{assetId}", ASSET))


@pytest.mark.unit
@pytest.mark.parametrize("route", sorted(ROUTES))
@pytest.mark.parametrize("role", sorted(ROLES))
class TestAssetReadRoutesUnderTheShippedRoles:

    def test_every_role_reaches_the_route(self, enforcer_for, role, route):
        enforcer = enforcer_for(role)
        api_route, _ = ROUTES[route]
        assert enforcer.enforce({"object__type": "api", "route__path": _route_path(api_route)}, GET) is True

    @pytest.mark.parametrize("state", ["live", "archived", "missing"])
    def test_answer_for_a_live_an_archived_and_a_missing_asset(self, enforcer_for, monkeypatch, role, route,
                                                              state):
        enforcer = enforcer_for(role)
        _, call = ROUTES[route]
        response = call(enforcer, state, monkeypatch)
        assert response["statusCode"] == EXPECTED[role][state], (role, route, state, response.get("body"))
        if response["statusCode"] == 403:
            assert json.loads(response["body"]) == {"message": "Not Authorized"}
