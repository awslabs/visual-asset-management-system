# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the two roles a deployment seeds may do on the Asset Data Catalog routes, through the real Casbin
policy generation and evaluation.

* ``admin``: its api constraint matches every path, so every catalog route and method is allowed.
* ``basicReadOnly``: while the add-on is on, the deploy appends the add-on's criteria
  (``infra/lib/nestedStacks/addon/addonDefaultRoutes.ts``) to its ``allow_get_apis`` and
  ``allow_post_apis`` constraints. It may read status, schemas, query status and results, and start and
  resolve queries (reads through a POST body), but not reprocess an asset or cancel a query.

The seeded arrays are read from the CDK source by ``shipped_constraints``, which skips the add-on spreads;
the add-on criteria are read here from ``addonDefaultRoutes.ts`` (the ``useAssetDataCatalog`` blocks) and
appended where the spreads sit. A role without those criteria (the add-on off) reaches no catalog route.
"""

import pathlib
import re
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module
from backend.backend.common.addonApiRoutes import (
    ADDON_ASSET_DATA_CATALOG_ROUTES,
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS,
)
from tests.handlers.authz import shipped_constraints

REPO_ROOT = pathlib.Path(__file__).resolve().parents[5]
ADDON_ROUTES_TS = REPO_ROOT / "infra" / "lib" / "nestedStacks" / "addon" / "addonDefaultRoutes.ts"
ROLE = "seeded-role"
USER = "seeded-user"


def _catalog_criteria(function_name):
    """(operator, value) of the ``useAssetDataCatalog`` block inside one exported criteria function."""
    source = ADDON_ROUTES_TS.read_text(encoding="utf-8")
    start = source.index(f"export function {function_name}(")
    end = source.find("\nexport function ", start + 1)
    body = source[start:end if end > 0 else len(source)]
    block_start = body.index("useAssetDataCatalog?.enabled")
    block = body[block_start:body.find(": [])", block_start)]
    pairs = re.findall(r'S:\s*"(starts_with|equals|contains|ends_with)",\s*\},\s*value:\s*\{\s*S:\s*"([^"]+)"',
                       block)
    assert pairs, f"no Asset Data Catalog criteria found in {function_name}"
    return pairs


def _read_only(with_catalog):
    constraints = shipped_constraints.seeded_constraints("basicReadOnly")
    extra = {
        "allow_get_apis": _catalog_criteria("addonReadOnlyApiRouteCriteria"),
        "allow_post_apis": _catalog_criteria("addonReadOnlyApiPostRouteCriteria"),
    }
    for constraint in constraints:
        for suffix, pairs in extra.items():
            if with_catalog and constraint["constraintId"].endswith(suffix):
                constraint["criteriaOr"] = constraint["criteriaOr"] + [
                    {"field": "route__path", "id": f"catalog_{suffix}_{n}", "operator": op, "value": value}
                    for n, (op, value) in enumerate(pairs)]
    return constraints


def _as_role(constraints):
    for constraint in constraints:
        for permission in constraint["groupPermissions"]:
            permission["groupId"] = ROLE
    return constraints


@pytest.fixture
def enforcer_for():
    state = {"constraints": []}
    previous = (authz_module.casbin_user_policy_map, authz_module.casbin_user_enforcer_map)

    def build(constraints):
        state["constraints"] = _as_role(constraints)
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        return authz_module.CasbinEnforcer({"tokens": [USER], "roles": [ROLE], "mfaEnabled": True})

    with patch.object(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                      return_value=[{"userId": USER, "roleName": ROLE}]), \
            patch.object(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                         side_effect=lambda role_names: state["constraints"]), \
            patch.object(authz_module, "log_authorization", MagicMock()):
        try:
            yield build
        finally:
            authz_module.casbin_user_policy_map, authz_module.casbin_user_enforcer_map = previous


def _path(route):
    return re.sub(r"\{[^/{}]+\}", "probe-id", route.path)


def _allowed(enforcer, route):
    request = {"object__type": "api", "route__path": _path(route)}
    return {method for method in route.methods if enforcer.enforce(request, method)}


READ_ONLY_DENIED = {
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS.path: {"POST"},
}


@pytest.mark.unit
class TestSeededRolesOnTheCatalogRoutes:

    @pytest.mark.parametrize("route", ADDON_ASSET_DATA_CATALOG_ROUTES, ids=lambda r: r.path)
    def test_admin_reaches_every_method(self, enforcer_for, route):
        enforcer = enforcer_for(shipped_constraints.seeded_constraints("admin"))
        assert _allowed(enforcer, route) == set(route.methods)

    @pytest.mark.parametrize("route", ADDON_ASSET_DATA_CATALOG_ROUTES, ids=lambda r: r.path)
    def test_read_only_reaches_the_reads_and_not_reprocess_or_cancel(self, enforcer_for, route):
        enforcer = enforcer_for(_read_only(with_catalog=True))
        expected = set(route.methods) - READ_ONLY_DENIED.get(route.path, set())
        assert _allowed(enforcer, route) == expected

    @pytest.mark.parametrize("route", ADDON_ASSET_DATA_CATALOG_ROUTES, ids=lambda r: r.path)
    def test_read_only_without_the_add_on_reaches_no_catalog_route(self, enforcer_for, route):
        enforcer = enforcer_for(_read_only(with_catalog=False))
        assert _allowed(enforcer, route) == set()

    def test_the_add_on_criteria_are_found(self):
        # Control: the parse reads the four criteria the seed appends.
        # GET: the catalog routes and a query's job; POST: a query start (POST /jobs) and the resolve route.
        assert len(_catalog_criteria("addonReadOnlyApiRouteCriteria")) == 2
        assert len(_catalog_criteria("addonReadOnlyApiPostRouteCriteria")) == 2
