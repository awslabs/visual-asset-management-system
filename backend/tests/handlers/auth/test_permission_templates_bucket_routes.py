# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a role built from the Database Admin template is allowed on the bucket routes (#1735).

The template opens the Bucket Management page (the `/buckets` web route) read-only: its api grant on
`/buckets` is GET only, so the allowed-routes listing (``GET /auth/routes/api/allowed``) offers the role
the list and a registration's answer and refuses registering, changing, validating and deleting. Those
need `bucket` POST, PUT or DELETE at Tier 2, which the template's bucket constraint does not grant, so
the page shows Register bucket greyed instead of a wizard that ends in a 403.

The template is imported with the service's own substitution and conversion
(``tests/handlers/authz/shipped_constraints``) and every pair is decided by the real Casbin policy,
each ``{param}`` segment replaced by the listing's probe segment as ``get_allowed_api_routes`` does.
"""

import re
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module  # noqa: E402
from backend.backend.common.apiRoutes import ALL_API_ROUTES  # noqa: E402
from tests.handlers.authz import shipped_constraints  # noqa: E402

TEMPLATE = "database-admin.json"
ROLE_NAME = "template-role"
USER_ID = "template-user"
VARIABLE_VALUES = {"DATABASE_ID": "template-db"}
# routes.API_ROUTE_PROBE_SEGMENT: the value the listing evaluates each {param} segment with.
PROBE_SEGMENT = "vams:any"

# Every method of every /buckets route, and what the listing answers the role for it.
EXPECTED_BUCKET_ROUTES = {
    "/buckets": {"GET"},
    "/buckets/register": set(),
    "/buckets/{bucketId}": {"GET"},
    "/buckets/{bucketId}/validate": set(),
    # Allowed at Tier 1; the route needs `bucket` PUT at Tier 2, which the role lacks, and the page
    # offers the action only from the row's `permissions.accessPolicy` (false for this role).
    "/buckets/{bucketId}/accessPolicy": {"GET"},
}


def _probe_path(route_path):
    return re.sub(r"\{[^/{}]+\}", PROBE_SEGMENT, route_path)


@pytest.fixture
def template_enforcer():
    """The real CasbinEnforcer over the given constraints; only the two table reads are stubbed."""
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


@pytest.fixture
def database_admin(template_enforcer):
    return template_enforcer(
        shipped_constraints.template_constraints(TEMPLATE, ROLE_NAME, VARIABLE_VALUES))


def _bucket_routes():
    return {route.path: route for route in ALL_API_ROUTES if route.path.startswith("/buckets")}


@pytest.mark.unit
class TestTheDatabaseAdminTemplateReadsBuckets:

    def test_the_test_names_every_bucket_route(self):
        assert set(_bucket_routes()) == set(EXPECTED_BUCKET_ROUTES)

    def test_the_listing_offers_the_reads_and_refuses_every_change(self, database_admin):
        listing = {
            path: {
                method for method in route.methods
                if database_admin.enforce({"object__type": "api", "route__path": _probe_path(path)}, method)
            }
            for path, route in _bucket_routes().items()
        }
        assert listing == EXPECTED_BUCKET_ROUTES

    def test_each_change_route_is_refused_by_name(self, database_admin):
        # The calls the page and the CLI make, by method and path.
        for method, path in (("POST", "/buckets/register"), ("PUT", "/buckets/vams:any"),
                             ("DELETE", "/buckets/vams:any"), ("POST", "/buckets/vams:any/validate")):
            assert database_admin.enforce({"object__type": "api", "route__path": path}, method) is False, (
                method, path)
        # Control: the role is not refused everything.
        assert database_admin.enforce({"object__type": "api", "route__path": "/buckets"}, "GET") is True
        assert database_admin.enforce({"object__type": "api", "route__path": "/database"}, "POST") is True

    def test_the_role_opens_the_bucket_management_page(self, database_admin):
        assert database_admin.enforce({"object__type": "web", "route__path": "/buckets"}, "GET") is True
        # Control: a page the template does not open stays closed.
        assert database_admin.enforce({"object__type": "web", "route__path": "/auth/roles"}, "GET") is False

    def test_the_role_reads_registrations_and_changes_none(self, database_admin):
        registration = {"object__type": "bucket", "bucketId": "a0000000-0000-4000-8000-000000000001",
                        "bucketName": "team-data", "bucketRegion": "us-east-1", "source": "runtime"}
        assert database_admin.enforce(registration, "GET") is True
        for action in ("POST", "PUT", "DELETE"):
            assert database_admin.enforce(registration, action) is False, action
