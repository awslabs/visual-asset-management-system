# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who reaches ``GET /workflows/executions/queue`` (``API_WORKFLOW_EXECUTIONS_QUEUE``) by default, through the
real Casbin policy generation and evaluation.

The route is Tier 1 only and its figures count the runs of every database, so a role meant to see one
database must not reach it. The two seeded roles (``admin``, ``basicReadOnly``) and the shipped
``global-readonly.json`` template see every database and reach it; the database-scoped templates
(``database-admin``, ``database-user``, ``database-readonly``) deny it explicitly against their broad
``/workflows`` allow; every other template grants no ``/workflows`` path and so reaches nothing. A new
template must be added to ``REACHES`` or ``DOES_NOT_REACH``.
"""

import pathlib
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module
from backend.backend.common.apiRoutes import API_WORKFLOW_EXECUTIONS_QUEUE
from tests.handlers.authz import shipped_constraints

ROLE = "queue-role"
USER = "queue-user"
VALUES = {"ROLE_NAME": ROLE, "DATABASE_ID": "db1", "TAG_VALUE": "locked"}
TEMPLATES_DIR = pathlib.Path(shipped_constraints.TEMPLATES_DIR)

REACHES = {"global-readonly.json"}
DENIES_EXPLICITLY = {"database-admin.json", "database-user.json", "database-readonly.json"}
DOES_NOT_REACH = {
    "asset-data-catalog-readonly.json", "asset-data-catalog-user.json", "audit-reader.json",
    "compliance-admin.json", "compliance-global-admin.json", "compliance-readonly.json",
    "database-tag-admin.json", "deny-tagged-assets.json", "edh-admin.json", "edh-user.json",
} | DENIES_EXPLICITLY


@pytest.fixture
def enforcer_for():
    state = {"constraints": []}
    previous = (authz_module.casbin_user_policy_map, authz_module.casbin_user_enforcer_map)

    def build(constraints):
        for constraint in constraints:
            for permission in constraint.get("groupPermissions", []):
                permission["groupId"] = ROLE
        state["constraints"] = constraints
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


def _reaches(enforcer, path=API_WORKFLOW_EXECUTIONS_QUEUE.path):
    return enforcer.enforce({"object__type": "api", "route__path": path}, "GET")


def _template_names():
    return sorted(p.name for p in TEMPLATES_DIR.glob("*.json"))


@pytest.mark.unit
class TestQueueStatusRouteDefaults:

    def test_every_template_is_decided(self):
        # A template from another line of work (the Asset Data Catalog ones) may be absent on this branch.
        undecided = set(_template_names()) - (REACHES | DOES_NOT_REACH)
        assert undecided == set(), f"decide these templates: {sorted(undecided)}"

    @pytest.mark.parametrize("role", sorted(shipped_constraints.SEEDED_ROLE_CONSTRUCTS))
    def test_the_seeded_roles_reach_it(self, enforcer_for, role):
        assert _reaches(enforcer_for(shipped_constraints.seeded_constraints(role))) is True

    @pytest.mark.parametrize("template_name", _template_names())
    def test_a_template_reaches_it_only_when_it_has_a_global_view(self, enforcer_for, template_name):
        enforcer = enforcer_for(shipped_constraints.template_constraints(template_name, ROLE, VALUES))
        assert _reaches(enforcer) is (template_name in REACHES)

    @pytest.mark.parametrize("template_name", sorted(DENIES_EXPLICITLY))
    def test_the_database_templates_still_reach_the_execution_list(self, enforcer_for, template_name):
        # Control: the deny is for the queue route only, not the broad /workflows allow beside it.
        enforcer = enforcer_for(shipped_constraints.template_constraints(template_name, ROLE, VALUES))
        assert _reaches(enforcer, "/workflows/executions") is True
