# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who reaches the usage metrics and favorites routes: every shipped template and seeded role, per route.

The four routes (``API_FAVORITES``, ``API_ASSET_FAVORITE``, ``API_ASSET_METRICS``,
``API_ASSET_METRICS_FILES``) are declared before their handlers. Tier 1 is decided here with the real
Casbin policy built from each shipped template (the import's own substitution and conversion) and
each seeded role's construct; Tier 2 (GET on the asset) stays in each handler.

* ``GET /favorites`` is outside ``/database``, so only an explicit constraint reaches it.
* The favorite mark (PUT, DELETE) is the caller's own preference; roles that read assets get it.
* The metrics routes are reads under ``/database`` and follow the roles' existing GET grant.
"""

import pytest

# The scoped-listing test module is imported first: it sets up the handler import order the listing
# handler needs under the test harness.
from tests.handlers.auth.test_routes_allowed_scope import PENDING_HANDLER_ROUTES, routes_module  # noqa: E402
from backend.backend.common.apiRoutes import (  # noqa: E402
    API_ASSET_FAVORITE,
    API_ASSET_METRICS,
    API_ASSET_METRICS_FILES,
    API_FAVORITES,
    ALL_API_ROUTES,
    USAGE_METRICS_ROUTES,
)
from backend.tests.handlers.auth.test_permission_templates_file_download import (  # noqa: E402,F401
    DATABASE_ID,
    _api_request,
    _concrete_path,
    _seeded_as_role,
    _stored_constraints,
    template_enforcer,
)

OTHER_DATABASE_ID = "other-db"
REPO_BACKEND = __import__("pathlib").Path(__file__).resolve().parents[3] / "backend"
TEMPLATES_DIR = __import__("pathlib").Path(__file__).resolve().parents[4] / "documentation" / "permissionsTemplates"

# (route, method) -> path used in the request, for DATABASE_ID.
FAVORITES_LIST = (API_FAVORITES, "GET")
FAVORITE_PUT = (API_ASSET_FAVORITE, "PUT")
FAVORITE_DELETE = (API_ASSET_FAVORITE, "DELETE")
METRICS_GET = (API_ASSET_METRICS, "GET")
METRICS_FILES_GET = (API_ASSET_METRICS_FILES, "GET")
ALL_OPERATIONS = (FAVORITES_LIST, FAVORITE_PUT, FAVORITE_DELETE, METRICS_GET, METRICS_FILES_GET)

# Allowed set per shipped template, for the database the template is applied to. Table-driven: the
# whole matrix is written out so a change to a template moves a named row.
ALLOWED = {
    "database-admin.json": set(ALL_OPERATIONS),
    "database-user.json": set(ALL_OPERATIONS),
    "database-readonly.json": set(ALL_OPERATIONS),
    "global-readonly.json": set(ALL_OPERATIONS),
    # Templates for other purposes grant none of the routes.
    "database-tag-admin.json": set(),
    "audit-reader.json": set(),
    "compliance-readonly.json": set(),
    "edh-user.json": set(),
    "edh-admin.json": set(),
    # Compliance roles reach `/compliance`, `GET /database` and the workflow execute route only; the
    # deny overlay carries no api grant at all.
    "compliance-admin.json": set(),
    "compliance-global-admin.json": set(),
    "deny-tagged-assets.json": set(),
}
SEEDED_ALLOWED = {"admin": set(ALL_OPERATIONS), "basicReadOnly": set(ALL_OPERATIONS)}


def _path(route, database_id=DATABASE_ID):
    return _concrete_path(route.path.replace("{databaseId}", database_id))


def _reached(enforcer, database_id=DATABASE_ID):
    return {(route, method) for route, method in ALL_OPERATIONS
            if enforcer.enforce(_api_request(_path(route, database_id)), method)}


@pytest.mark.unit
class TestTheRoutesAreInTheRegistry:
    def test_the_four_constants_are_grouped_and_listed(self):
        assert set(USAGE_METRICS_ROUTES) == {
            API_FAVORITES, API_ASSET_FAVORITE, API_ASSET_METRICS, API_ASSET_METRICS_FILES}
        assert set(USAGE_METRICS_ROUTES) <= set(ALL_API_ROUTES)

    def test_the_methods_match_the_plan(self):
        assert API_FAVORITES.methods == ("GET",)
        assert set(API_ASSET_FAVORITE.methods) == {"PUT", "DELETE"}
        assert API_ASSET_METRICS.methods == ("GET",)
        assert API_ASSET_METRICS_FILES.methods == ("GET",)

    def test_the_paths_are_the_documented_ones(self):
        assert API_FAVORITES.path == "/favorites"
        assert API_ASSET_FAVORITE.path == "/database/{databaseId}/assets/{assetId}/favorite"
        assert API_ASSET_METRICS.path == "/database/{databaseId}/assets/{assetId}/metrics"
        assert API_ASSET_METRICS_FILES.path == "/database/{databaseId}/assets/{assetId}/metrics/files"


@pytest.mark.unit
class TestShippedTemplatesAgainstTheRoutes:
    @pytest.mark.parametrize("template_name", sorted(ALLOWED))
    def test_the_template_role_reaches_exactly_its_routes(self, template_enforcer, template_name):
        enforcer = template_enforcer(_stored_constraints(template_name))
        assert _reached(enforcer) == ALLOWED[template_name]

    @pytest.mark.parametrize("role", sorted(SEEDED_ALLOWED))
    def test_the_seeded_role_reaches_exactly_its_routes(self, template_enforcer, role):
        enforcer = template_enforcer(_seeded_as_role(role))
        assert _reached(enforcer) == SEEDED_ALLOWED[role]

    def test_database_user_marks_favorites_only_in_its_own_database(self, template_enforcer):
        enforcer = template_enforcer(_stored_constraints("database-user.json"))
        for route, method in (FAVORITE_PUT, FAVORITE_DELETE):
            assert enforcer.enforce(_api_request(_path(route)), method) is True
            assert enforcer.enforce(_api_request(_path(route, OTHER_DATABASE_ID)), method) is False

    @pytest.mark.parametrize("template_name", ("database-readonly.json", "global-readonly.json"))
    def test_a_read_only_role_gets_no_write_on_the_asset_through_the_favorite_route(
            self, template_enforcer, template_name):
        """The favorite constraint names its one route: no sibling write route follows from it."""
        enforcer = template_enforcer(_stored_constraints(template_name))
        for suffix in ("favorite/extra", "favorites", "favoriteX", "metrics/extra"):
            path = f"/database/{DATABASE_ID}/assets/probe-id/{suffix}"
            for method in ("PUT", "DELETE", "POST"):
                assert enforcer.enforce(_api_request(path), method) is False, (method, path)
        assert enforcer.enforce(_api_request(f"/database/{DATABASE_ID}/assets/probe-id/favorite"), "POST") is False
        assert enforcer.enforce(_api_request("/favorites"), "PUT") is False
        assert enforcer.enforce(_api_request("/favorites"), "DELETE") is False

    @pytest.mark.parametrize("template_name", ("database-readonly.json", "global-readonly.json"))
    def test_a_read_only_role_still_reads_the_asset_it_favorites(self, template_enforcer, template_name):
        enforcer = template_enforcer(_stored_constraints(template_name))
        asset = {"object__type": "asset", "databaseId": DATABASE_ID, "assetName": "probe",
                 "assetType": ".glb", "tags": []}
        assert enforcer.enforce(asset, "GET") is True


@pytest.mark.unit
class TestEveryShippedTemplateIsInTheMatrix:
    def test_the_matrix_names_every_shipped_template(self):
        shipped = {path.name for path in TEMPLATES_DIR.glob("*.json")}
        assert shipped == set(ALLOWED), (
            f"templates not in the matrix: {sorted(shipped - set(ALLOWED))}, "
            f"matrix rows without a template: {sorted(set(ALLOWED) - shipped)}")


@pytest.mark.unit
class TestScopingOfTheFavoriteMarkOnTheReadOnlyTemplate:
    """The Database Read-Only favorite constraint names the route shape, not the database, like the
    download and export constraints beside it: Tier 1 passes for any database, and the decision on an
    asset of another database is Tier 2 (the favorite handler checks GET on the asset, and the template's
    asset constraint is scoped to its own database). Database User scopes the same pattern to its own
    database at Tier 1 as well."""

    @pytest.fixture
    def enforcer(self, template_enforcer):
        return template_enforcer(_stored_constraints("database-readonly.json"))

    def test_tier_one_passes_for_the_route_shape_in_any_database(self, enforcer):
        for database in (DATABASE_ID, OTHER_DATABASE_ID):
            assert enforcer.enforce(_api_request(_path(API_ASSET_FAVORITE, database)), "PUT") is True

    def test_tier_two_refuses_an_asset_of_another_database(self, enforcer):
        own = {"object__type": "asset", "databaseId": DATABASE_ID, "assetName": "a", "assetType": ".glb",
               "tags": []}
        other = dict(own, databaseId=OTHER_DATABASE_ID)
        assert enforcer.enforce(own, "GET") is True
        assert enforcer.enforce(other, "GET") is False

    def test_the_pattern_matches_that_one_route_shape_only(self, enforcer):
        for suffix in ("favorite/extra", "favorites", "xfavorite", "metrics"):
            path = f"/database/{OTHER_DATABASE_ID}/assets/probe-id/{suffix}"
            assert enforcer.enforce(_api_request(path), "PUT") is False, path
            assert enforcer.enforce(_api_request(path), "DELETE") is False, path
        # An extra path segment in the database or asset position does not match `[^/]+`.
        assert enforcer.enforce(_api_request("/database/a/b/assets/probe-id/favorite"), "PUT") is False
        assert enforcer.enforce(_api_request("/database/a/assets/b/c/favorite"), "PUT") is False


@pytest.mark.unit
class TestPendingRoutesAreNotListed:
    """The four constants exist before their handlers; the listings must not offer a route the
    deployment does not serve (`GET /auth/routes/api`, the allowed-route listing)."""

    def test_the_pending_routes_are_in_the_master_list_but_not_the_public_one(self):
        from backend.backend.common import apiRoutes
        public = set(apiRoutes.get_public_api_routes())
        for route in apiRoutes.PENDING_ROUTES:
            assert route in apiRoutes.ALL_API_ROUTES
            assert route not in public

    def test_the_audit_pending_entries_are_exactly_the_pending_routes(self):
        """Both directions: a pending route must be audit-exempt as pending, and an entry exempt as pending
        must still be a pending route. A slice that wires a route removes it from both."""
        from backend.backend.common import apiRoutes, auditActions
        pending = {(route.path, method) for route in apiRoutes.PENDING_ROUTES for method in route.methods}
        exempt = {key for key, reason in auditActions.CORE_AUDIT_EXEMPT.items()
                  if reason == auditActions._PENDING_ROUTE_REASON}
        assert pending - exempt == set(), f"pending but not audit-exempt as pending: {sorted(pending - exempt)}"
        assert exempt - pending == set(), f"audit-exempt as pending but not pending: {sorted(exempt - pending)}"

    def test_the_database_scoped_pending_routes_are_the_pending_handler_cases(self):
        """The scoped listing's handler-case test lists the pending database routes by (path, method);
        it must name exactly the pending routes whose path has a database id."""
        from backend.backend.common import apiRoutes
        scoped = {(route.path, method) for route in apiRoutes.PENDING_ROUTES
                  if "{databaseId}" in route.path for method in route.methods}
        assert scoped == set(PENDING_HANDLER_ROUTES), (
            f"pending database routes {sorted(scoped)} != PENDING_HANDLER_ROUTES {sorted(PENDING_HANDLER_ROUTES)}")

    def test_the_pending_routes_are_an_explicit_tuple_of_declared_routes(self):
        """The tuple names each route (no alias for a group wired by several slices), each declared once."""
        from backend.backend.common import apiRoutes
        assert isinstance(apiRoutes.PENDING_ROUTES, tuple)
        assert len(set(apiRoutes.PENDING_ROUTES)) == len(apiRoutes.PENDING_ROUTES)
        assert set(apiRoutes.PENDING_ROUTES) <= set(apiRoutes.USAGE_METRICS_ROUTES)
        source = (REPO_BACKEND / "common" / "apiRoutes.py").read_text(encoding="utf-8")
        assert "PENDING_ROUTES: Tuple[ApiRoute, ...] = USAGE_METRICS_ROUTES" not in source

    def test_both_listings_leave_the_pending_routes_out(self, monkeypatch):
        """Behaviour: the route listing and the allowed-route listing (every check allowed) answer without
        any pending path, and with the served routes."""
        import json
        from backend.backend.common import apiRoutes

        class _AllowAll:
            def __init__(self, claims):
                self.service_object = self

            def enforce(self, obj, act):
                return True

        monkeypatch.setattr(routes_module, "CasbinEnforcer", _AllowAll)
        monkeypatch.setattr(routes_module, "claims_and_roles", {"tokens": ["user-1"], "roles": []})
        pending = {route.path for route in apiRoutes.PENDING_ROUTES}
        for answer in (routes_module.get_api_routes({}), routes_module.get_allowed_api_routes({})):
            assert answer["statusCode"] == 200
            listed = {item["path"] for item in json.loads(answer["body"])["routes"]}
            assert not listed & pending
            assert "/database" in listed and len(listed) > 50


@pytest.mark.unit
class TestTheGrantIsTheNewConstraint:
    """Controls: without the new constraints (a role built from an older template) the rows below hold.

    These are the upgrade facts: an existing deployment's role keeps what it matched before. A role
    reaches the new GET metrics routes through its existing ``/database`` GET prefix, Database User
    also reaches the favorite PUT through its ``/database/<db>/`` PUT prefix, and nothing else is
    granted until the template is applied again.
    """

    @staticmethod
    def _without_new_constraints(template_name):
        from backend.tests.handlers.auth import test_permission_templates_file_download as base
        document_names = ("{{ROLE_NAME}}-api-routes-favorites", "{{ROLE_NAME}}-api-routes-favorite")
        constraints = base._stored_constraints(template_name)
        # The stored names carry the substituted role name.
        dropped = {name.replace("{{ROLE_NAME}}", base.ROLE_NAME) for name in document_names}
        return [c for c in constraints if c["name"] not in dropped]

    @pytest.mark.parametrize("template_name,expected", [
        ("database-admin.json", {METRICS_GET, METRICS_FILES_GET, FAVORITE_PUT, FAVORITE_DELETE}),
        ("database-user.json", {METRICS_GET, METRICS_FILES_GET, FAVORITE_PUT}),
        ("database-readonly.json", {METRICS_GET, METRICS_FILES_GET}),
        ("global-readonly.json", {METRICS_GET, METRICS_FILES_GET}),
    ])
    def test_an_older_role_keeps_only_what_its_existing_patterns_match(
            self, template_enforcer, template_name, expected):
        enforcer = template_enforcer(self._without_new_constraints(template_name))
        assert _reached(enforcer) == expected


@pytest.mark.unit
class TestTheDocumentedCliExamplesParse:
    """Every `vamscli role constraint create` example on the permissions page is copy-pasteable: the shell
    reads it, and its `--json-input` argument is valid JSON."""

    def test_every_example_parses_as_shell_and_json(self):
        import json
        import shlex
        page = TEMPLATES_DIR.parent / "docusaurus-site" / "docs" / "developer" / "permissions.md"
        lines = [line for line in page.read_text(encoding="utf-8").split("\n")
                 if line.startswith("vamscli role constraint create")]
        assert len(lines) >= 5
        for line in lines:
            words = shlex.split(line)
            payload = json.loads(words[words.index("--json-input") + 1])
            assert payload["objectType"] == "api" and payload["name"].startswith("<role>-")


# Tier 2 is decided in the handlers on the asset: GET shows the counters, PUT also shows who acted.
# (GET allowed, PUT allowed) per template for the template's own database. Compliance roles hold GET on
# the asset object but reach no asset route at Tier 1, so they get no metrics (the matrix above).
TIER2_ASSET = {
    "database-admin.json": (True, True),
    "database-user.json": (True, True),
    "database-readonly.json": (True, False),
    "global-readonly.json": (True, False),
    "database-tag-admin.json": (False, False),
    "audit-reader.json": (False, False),
    "compliance-readonly.json": (True, False),
    "compliance-admin.json": (True, False),
    "compliance-global-admin.json": (False, False),
    "edh-user.json": (False, False),
    "edh-admin.json": (False, False),
    "deny-tagged-assets.json": (False, False),
}
TIER2_SEEDED = {"admin": (True, True), "basicReadOnly": (True, False)}


def _asset(database_id=DATABASE_ID):
    return {"object__type": "asset", "databaseId": database_id, "assetName": "probe",
            "assetType": ".glb", "tags": []}


@pytest.mark.unit
class TestTierTwoOnTheAsset:
    """Counters need GET on the asset; the actor names need PUT. The matrix is written out per role."""

    @pytest.mark.parametrize("template_name", sorted(TIER2_ASSET))
    def test_template_asset_rights(self, template_enforcer, template_name):
        enforcer = template_enforcer(_stored_constraints(template_name))
        got = (bool(enforcer.enforce(_asset(), "GET")), bool(enforcer.enforce(_asset(), "PUT")))
        assert got == TIER2_ASSET[template_name]

    @pytest.mark.parametrize("role", sorted(TIER2_SEEDED))
    def test_seeded_role_asset_rights(self, template_enforcer, role):
        enforcer = template_enforcer(_seeded_as_role(role))
        got = (bool(enforcer.enforce(_asset(), "GET")), bool(enforcer.enforce(_asset(), "PUT")))
        assert got == TIER2_SEEDED[role]

    def test_the_matrix_names_every_shipped_template(self):
        assert {p.name for p in TEMPLATES_DIR.glob("*.json")} == set(TIER2_ASSET)


def _route_constraint_shapes(constraints, names):
    """Criteria and permissions of the constraints whose stored name ends with one of ``names``."""
    shapes = {}
    for constraint in constraints:
        for name in names:
            if constraint["name"].endswith(name):
                shapes[name] = (
                    sorted((c["field"], c["operator"], c["value"]) for c in constraint["criteriaAnd"]),
                    sorted(c["value"] for c in constraint["criteriaOr"]),
                    sorted((p["permission"], p["permissionType"]) for p in constraint["groupPermissions"]),
                )
    return shapes


@pytest.mark.unit
class TestSeededReadOnlyMatchesTheGlobalReadOnlyTemplate:
    """The seeded read-only role and global-readonly.json grant the two new constraints identically."""

    def test_same_criteria_and_permissions(self):
        template = _route_constraint_shapes(
            _stored_constraints("global-readonly.json"), ("api-routes-favorites", "api-routes-favorite"))
        seeded = _route_constraint_shapes(
            _seeded_as_role("basicReadOnly"), ("allow-favorites", "allow-favorite"))
        assert len(template) == 2 and len(seeded) == 2
        assert [template["api-routes-favorites"], template["api-routes-favorite"]] == [
            seeded["allow-favorites"], seeded["allow-favorite"]]

    def test_same_reach_of_every_route_and_method_in_any_database(self, template_enforcer):
        template = template_enforcer(_stored_constraints("global-readonly.json"))
        seeded = template_enforcer(_seeded_as_role("basicReadOnly"))
        for database in (DATABASE_ID, OTHER_DATABASE_ID):
            for route, method in ALL_OPERATIONS:
                request = _api_request(_path(route, database))
                assert template.enforce(request, method) == seeded.enforce(request, method)
