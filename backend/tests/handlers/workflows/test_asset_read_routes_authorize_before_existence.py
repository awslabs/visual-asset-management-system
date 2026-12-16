# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset history and the asset execution list/detail GET routes decide Tier 2 before existence.

A caller refused an asset's database gets the same 403 and body whether the asset exists or not;
only a caller allowed the asset is told it does not exist (404). The archived stand-in id carries
the archived suffix so a caller who may not read archived records is refused for a missing id as
for an archived one. Roles: admin (everything), scoped (one database), none (nothing).
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("ASSET_HISTORY_STORAGE_TABLE_NAME", "test-asset-history-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")

from tests.handlers.assets import test_assetHistory_handler as hist  # noqa: E402
from tests.handlers.workflows.test_asset_execution_list_dual_cursor import MOD, le  # noqa: E402

OPEN, CLOSED = "open-db", "closed-db"
ROLES = {
    "admin": lambda obj: True,
    "scoped": lambda obj: obj.get("databaseId", "").split("#")[0] == OPEN,
    "none": lambda obj: False,
}


@pytest.fixture(autouse=True)
def _restore_module_state(monkeypatch):
    """The helpers below set the executions module's claims and the history module's enforcer, claims
    and tables; monkeypatch puts the values each test found back afterwards."""
    monkeypatch.setattr(le, "claims_and_roles", le.claims_and_roles)
    m = hist._load()
    for name in ("CasbinEnforcer", "request_to_claims", "asset_table", "history_table"):
        monkeypatch.setattr(m, name, getattr(m, name))


def _enforcer(role):
    e = MagicMock()
    e.enforceAPI.return_value = True
    e.enforce.side_effect = lambda obj, act: ROLES[role](obj)
    return e


def _history(role, db, exists):
    m = hist._load()
    m.CasbinEnforcer = MagicMock(return_value=_enforcer(role))
    m.request_to_claims = MagicMock(return_value={"tokens": ["u1"], "roles": []})
    m.asset_table = MagicMock()
    m.asset_table.get_item.side_effect = (
        lambda Key: {"Item": {"databaseId": Key["databaseId"], "assetId": "a1"}}
        if exists and Key["databaseId"] == db else {})
    m.history_table = MagicMock()
    m.history_table.query.return_value = {"Items": []}
    response = m.lambda_handler(hist._event(db=db, aid="a1"), MagicMock())
    return response["statusCode"], json.loads(response["body"]).get("message")


def _executions(role, db, exists, workflow=None):
    le.claims_and_roles = {"tokens": ["u1"], "roles": []}
    path = f"/database/{db}/assets/a1/workflows/executions" + (f"/{workflow}" if workflow else "")
    event = {"requestContext": {"http": {"method": "GET", "path": path}},
             "pathParameters": {"databaseId": db, "assetId": "a1", **({"workflowId": workflow} if workflow else {})},
             "queryStringParameters": {}}
    with patch(f"{MOD}.CasbinEnforcer", return_value=_enforcer(role)), \
            patch(f"{MOD}.get_asset_details",
                  return_value={"databaseId": db, "assetId": "a1"} if exists else None), \
            patch(f"{MOD}.dynamodb", MagicMock()):
        response = le.get_executions(event, db, "a1", "wf-db" if workflow else None, workflow, {})
    return response["statusCode"], json.loads(response["body"]).get("message")


ROUTES = {"history": _history, "executions": _executions,
          "execution-detail": lambda role, db, exists: _executions(role, db, exists, workflow="wf1")}


@pytest.mark.unit
@pytest.mark.parametrize("route", sorted(ROUTES))
class TestRefusedCallerCannotTellExistingFromMissing:
    def test_scoped_role_in_a_closed_database(self, route):
        call = ROUTES[route]
        existing = call("scoped", CLOSED, True)
        missing = call("scoped", CLOSED, False)
        assert existing == missing
        assert existing[0] == 403

    def test_role_with_no_access(self, route):
        call = ROUTES[route]
        assert call("none", OPEN, True) == call("none", OPEN, False)
        assert call("none", OPEN, True)[0] == 403

    def test_allowed_callers_keep_their_answers(self, route):
        call = ROUTES[route]
        assert call("scoped", OPEN, False)[0] == 404
        assert call("admin", OPEN, False)[0] == 404
        assert call("admin", CLOSED, False)[0] == 404
        assert call("scoped", OPEN, True)[0] == 200
        assert call("admin", CLOSED, True)[0] == 200
