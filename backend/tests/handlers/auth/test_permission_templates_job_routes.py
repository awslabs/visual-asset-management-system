# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a role built from the four job-holding templates may reach on the Jobs routes (#3341).

The route constraint names `/jobs` and the paths under `/jobs/`, not every path that starts with the
text `/jobs`: a later sibling route such as `/jobsAdmin` must not be granted by a template written
before it existed. The shared view also needs the `job` object constraint the same templates carry.
Every decision is made by the real Casbin policy over the imported template.
"""

from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module  # noqa: E402
from tests.handlers.authz import shipped_constraints  # noqa: E402

TEMPLATES = ("database-admin.json", "database-user.json", "database-readonly.json",
             "global-readonly.json")
ROLE_NAME = "template-role"
USER_ID = "template-user"
VARIABLE_VALUES = {"DATABASE_ID": "template-db"}


@pytest.fixture
def template_enforcer():
    state = {"constraints": []}
    previous_policy_map = authz_module.casbin_user_policy_map
    previous_enforcer_map = authz_module.casbin_user_enforcer_map

    def build(constraints):
        state["constraints"] = constraints
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        return authz_module.CasbinEnforcer(
            {"tokens": [USER_ID], "roles": [ROLE_NAME], "mfaEnabled": True})

    with patch.object(
        authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
        return_value=[{"userId": USER_ID, "roleName": ROLE_NAME}],
    ), patch.object(
        authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
        side_effect=lambda role_names: state["constraints"],
    ), patch.object(authz_module, "log_authorization", MagicMock()):
        try:
            yield build
        finally:
            authz_module.casbin_user_policy_map = previous_policy_map
            authz_module.casbin_user_enforcer_map = previous_enforcer_map


def _api(path):
    return {"object__type": "api", "route__path": path}


def _job(**fields):
    base = {"object__type": "job", "databaseId": "template-db", "jobId": "J1", "jobKind": "core.Test",
            "jobAssetId": "a1", "jobOwnerUserId": "someone"}
    base.update(fields)
    return base


@pytest.mark.unit
@pytest.mark.parametrize("template", TEMPLATES)
class TestTheJobRoutesOfTheTemplates:

    def test_the_jobs_routes_are_reached(self, template_enforcer, template):
        enforcer = template_enforcer(
            shipped_constraints.template_constraints(template, ROLE_NAME, VARIABLE_VALUES))
        for path in ("/jobs", "/jobs/kinds", "/jobs/all-users", "/jobs/01ABC", "/jobs/01ABC/cancel"):
            assert enforcer.enforce(_api(path), "GET") is True, path
        assert enforcer.enforce(_api("/jobs"), "POST") is True
        assert enforcer.enforce(_api("/jobs/01ABC/cancel"), "POST") is True

    def test_a_sibling_route_that_only_starts_with_the_same_text_is_not_reached(
            self, template_enforcer, template):
        enforcer = template_enforcer(
            shipped_constraints.template_constraints(template, ROLE_NAME, VARIABLE_VALUES))
        for path in ("/jobsAdmin", "/jobs-export", "/jobs2/x"):
            assert enforcer.enforce(_api(path), "GET") is False, path

    def test_the_shared_view_constraint_reads_a_job_and_nothing_more(self, template_enforcer, template):
        enforcer = template_enforcer(
            shipped_constraints.template_constraints(template, ROLE_NAME, VARIABLE_VALUES))
        assert enforcer.enforce(_job(), "GET") is True
        for action in ("POST", "PUT", "DELETE"):
            assert enforcer.enforce(_job(), action) is False, action

    def test_without_the_job_constraint_the_shared_view_is_refused(self, template_enforcer, template):
        constraints = [c for c in shipped_constraints.template_constraints(
            template, ROLE_NAME, VARIABLE_VALUES) if c.get("objectType") != "job"]
        enforcer = template_enforcer(constraints)
        assert enforcer.enforce(_job(), "GET") is False
        # Control: the route constraint is still there.
        assert enforcer.enforce(_api("/jobs"), "GET") is True
