# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-database listings answer only a caller who may read the database.

``GET /database/{databaseId}/assets``, ``GET /metadataschema?databaseId=`` (with or without
``metadataEntityType``), ``GET /database/{databaseId}/pipelines`` and ``GET /database/{databaseId}/workflows``
check Tier-2 ``database`` GET on the named database before the listing reads anything. The check is decided
on the id alone, so a database the caller may not read and an id that names no database get the same 403.
``GLOBAL`` names the global schemas, pipelines and workflows rather than a database, and is not checked.

Each case runs the Lambda's own ``lambda_handler`` with the real Casbin policy built from the role's
constraints (only the two policy reads are stubbed). The listing function is replaced by a recorder, so a
refused request is shown to read nothing, and an allowed one reaches the listing as before.

The template guard below holds every shipped permission template to the same rule: a role that may call a
listing and read the database's assets, schemas, pipelines or workflows also holds database GET on it, so
no template role loses a listing to the check.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz
from backend.backend.handlers.metadataschema import metadataSchemaService
from backend.backend.handlers.pipelines import pipelineService
from backend.backend.handlers.workflows import workflowService
from backend.tests.handlers.assets.test_assetService_history import _load as _load_asset_service
from tests.handlers.authz import shipped_constraints

USER = "listing-user"
ROLE = "listing-role"
DB = "db-a"
OTHER_DB = "db-b"
UNKNOWN_DB = "db-not-there"
TEMPLATE_VALUES = {"DATABASE_ID": DB, "TAG_VALUE": "locked", "ALLOWED_GROUPS": ".*"}


class _Result:
    """The shape the pipeline and workflow listings return."""
    Items = []

    def dict(self):
        return {"Items": []}


SCHEMA_LISTING_FUNCTIONS = ("get_metadata_schemas_by_database", "get_metadata_schemas_by_database_and_type",
                            "get_all_metadata_schemas")
# name -> (module key, listing functions to record, request builder, child object type and fields)
LISTINGS = {
    "assets": ("assets", ("get_assets",),
               lambda db: ("/database/{databaseId}/assets".replace("{databaseId}", db), {"databaseId": db}, {}),
               {"object__type": "asset", "assetId": "a1", "assetName": "a1", "assetType": ".glb", "tags": []}),
    "schemas": ("schemas", SCHEMA_LISTING_FUNCTIONS,
                lambda db: ("/metadataschema", {}, {"databaseId": db}),
                {"object__type": "metadataSchema", "metadataSchemaName": "s", "metadataSchemaEntityType": "asset"}),
    "schemasByType": ("schemas", SCHEMA_LISTING_FUNCTIONS,
                      lambda db: ("/metadataschema", {}, {"databaseId": db, "metadataEntityType": "assetMetadata"}),
                      {"object__type": "metadataSchema", "metadataSchemaName": "s",
                       "metadataSchemaEntityType": "assetMetadata"}),
    "pipelines": ("pipelines", ("get_database_pipelines", "get_all_pipelines"),
                  lambda db: (f"/database/{db}/pipelines", {"databaseId": db}, {}),
                  {"object__type": "pipeline", "pipelineId": "p1", "pipelineExecutionType": "Lambda",
                   "category": "c", "name": "n"}),
    "workflows": ("workflows", ("get_database_workflows", "get_all_workflows"),
                  lambda db: (f"/database/{db}/workflows", {"databaseId": db}, {}),
                  {"object__type": "workflow", "workflowId": "w1", "category": "c", "name": "n"}),
}
MODULES = {
    "assets": _load_asset_service,
    "schemas": lambda: metadataSchemaService,
    "pipelines": lambda: pipelineService,
    "workflows": lambda: workflowService,
}
# The listings whose databaseId may be GLOBAL (assets reject it as an id).
GLOBAL_LISTINGS = ("schemas", "schemasByType", "pipelines", "workflows")

# The query parameters of each listing's request forms beyond the first page of live items: a later page
# (any continuation token, as the check comes before the token is read), the archived items, and the
# workflows' trigger filter.
LATER_PAGE = {"startingToken": "eyJkYXRhYmFzZUlkIjogImRiLWEifQ=="}  # pragma: allowlist secret - test fixture, a pagination cursor (base64 of a stub database id), not a credential
REQUEST_FORMS = {
    "assets": {"firstPage": {}, "laterPage": LATER_PAGE, "archived": {"showArchived": "true"}},
    "schemas": {"firstPage": {}, "laterPage": LATER_PAGE},
    "schemasByType": {"firstPage": {}, "laterPage": LATER_PAGE},
    "pipelines": {"firstPage": {}, "laterPage": LATER_PAGE, "archived": {"includeArchived": "true"}},
    "workflows": {"firstPage": {}, "laterPage": LATER_PAGE, "archived": {"includeArchived": "true"},
                  "withTriggers": {"hasTriggers": "true"}, "withoutTriggers": {"hasTriggers": "false"}},
}
LISTING_FORMS = [(listing, form) for listing in sorted(LISTINGS) for form in REQUEST_FORMS[listing]]


def _route(operator, value):
    return {"field": "route__path", "operator": operator, "value": value}


def _allow(name, object_type, criteria_and, actions=("GET",), criteria_or=()):
    return {
        "identifier": name, "constraintId": name, "name": name, "description": name, "objectType": object_type,
        "criteriaAnd": list(criteria_and), "criteriaOr": list(criteria_or),
        "groupPermissions": [{"id": f"{name}-{a}", "groupId": ROLE, "permission": a, "permissionType": "allow"}
                             for a in actions],
        "userPermissions": [],
    }


def _database_equals(db):
    return [{"field": "databaseId", "operator": "equals", "value": db}]


def _custom_role(with_database_read):
    """Listing routes, and GET on db-a's assets, schemas, pipelines and workflows; database GET optional."""
    constraints = [
        _allow("routes", "api", [], criteria_or=[_route("starts_with", "/database/"),
                                                 _route("equals", "/metadataschema")]),
    ] + [_allow(f"{object_type}-read", object_type, _database_equals(DB))
         for object_type in ("asset", "metadataSchema", "pipeline", "workflow")]
    if with_database_read:
        constraints.append(_allow("database-read", "database", _database_equals(DB)))
    return constraints


def _event(path, path_parameters, query_parameters):
    return {
        "requestContext": {"http": {"path": path, "method": "GET"}},
        "pathParameters": dict(path_parameters),
        "queryStringParameters": dict(query_parameters),
        "headers": {},
        "body": None,
    }


@pytest.fixture
def call():
    """call(listing, database_id, constraints) -> (status, body, listing functions called)."""

    def run(listing, database_id, constraints, form="firstPage", role=ROLE):
        module_key, functions, request, _ = LISTINGS[listing]
        module = MODULES[module_key]()
        authz.casbin_user_policy_map = {}
        authz.casbin_user_enforcer_map = {}
        recorders = {name: MagicMock(return_value=_Result() if module in (pipelineService, workflowService)
                                     else {"Items": []}) for name in functions}
        claims = {"tokens": [USER], "roles": [role], "mfaEnabled": True}
        with patch.object(authz.CasbinEnforcerService, "_read_current_user_roles_from_table",
                          return_value=[{"userId": USER, "roleName": role}]), \
                patch.object(authz.CasbinEnforcerService, "_read_policies_batch_optimized",
                             side_effect=lambda role_names: constraints), \
                patch.object(authz, "log_authorization", MagicMock()), \
                patch.object(module, "CasbinEnforcer", authz.CasbinEnforcer), \
                patch.object(module, "request_to_claims", return_value=claims), \
                patch.multiple(module, **recorders):
            path, path_parameters, query_parameters = request(database_id)
            query_parameters = {**query_parameters, **REQUEST_FORMS[listing][form]}
            response = module.lambda_handler(_event(path, path_parameters, query_parameters), MagicMock())
        called = sorted(name for name, recorder in recorders.items() if recorder.called)
        return response["statusCode"], json.loads(response["body"]), called

    previous_policy_map, previous_enforcer_map = authz.casbin_user_policy_map, authz.casbin_user_enforcer_map
    try:
        yield run
    finally:
        authz.casbin_user_policy_map, authz.casbin_user_enforcer_map = previous_policy_map, previous_enforcer_map


@pytest.mark.unit
class TestTheListingChecksDatabaseRead:

    @pytest.mark.parametrize("listing, form", LISTING_FORMS)
    def test_a_role_without_database_read_is_refused_before_any_read(self, call, listing, form):
        status, body, called = call(listing, DB, _custom_role(with_database_read=False), form)
        assert status == 403
        assert called == []

    @pytest.mark.parametrize("listing, form", LISTING_FORMS)
    def test_an_unknown_database_gets_the_same_refusal(self, call, listing, form):
        known = call(listing, OTHER_DB, _custom_role(with_database_read=False), form)
        unknown = call(listing, UNKNOWN_DB, _custom_role(with_database_read=False), form)
        assert known[0] == unknown[0] == 403
        assert known[1] == unknown[1]
        assert known[2] == unknown[2] == []

    @pytest.mark.parametrize("listing, form", LISTING_FORMS)
    def test_each_request_form_reaches_the_listing_with_database_read(self, call, listing, form):
        """Control for the two tests above: each form is a request the listing accepts, so its 403 is
        the database check and not a refused parameter."""
        status, _, called = call(listing, DB, _custom_role(with_database_read=True), form)
        assert status == 200
        assert called

    @pytest.mark.parametrize("listing", sorted(LISTINGS))
    def test_a_role_with_database_read_reaches_the_listing(self, call, listing):
        status, _, called = call(listing, DB, _custom_role(with_database_read=True))
        assert status == 200
        assert called

    @pytest.mark.parametrize("listing", sorted(LISTINGS))
    def test_a_database_the_role_may_not_read_is_refused(self, call, listing):
        status, _, called = call(listing, OTHER_DB, _custom_role(with_database_read=True))
        assert status == 403
        assert called == []

    @pytest.mark.parametrize("listing", GLOBAL_LISTINGS)
    def test_global_is_not_a_database_and_is_not_checked(self, call, listing):
        status, _, called = call(listing, "GLOBAL", _custom_role(with_database_read=False))
        assert status == 200
        assert called


# Template roles that use each listing on their own database, and the GLOBAL listings they use.
OWN_DATABASE_TEMPLATES = ("database-admin.json", "database-readonly.json", "database-user.json",
                          "global-readonly.json")
GLOBAL_TEMPLATES = ("database-admin.json", "database-user.json", "global-readonly.json")
TEMPLATE_CASES = ([(template, listing, DB) for template in OWN_DATABASE_TEMPLATES for listing in sorted(LISTINGS)]
                  + [(template, listing, "GLOBAL") for template in GLOBAL_TEMPLATES for listing in GLOBAL_LISTINGS]
                  + [("global-readonly.json", listing, OTHER_DB) for listing in sorted(LISTINGS)])


@pytest.mark.unit
class TestTemplateRolesKeepTheirListings:

    @pytest.mark.parametrize("template, listing, database_id", TEMPLATE_CASES,
                             ids=[f"{t[:-5]}-{l}-{d}" for t, l, d in TEMPLATE_CASES])
    def test_the_template_role_reaches_the_listing(self, call, template, listing, database_id):
        constraints = shipped_constraints.template_constraints(template, ROLE, TEMPLATE_VALUES)
        status, _, called = call(listing, database_id, constraints)
        assert status == 200
        assert called


# Further sample items per listing, so a role that reads only some of a database's items (by type or
# by tag) still counts as using the listing.
MORE_CHILDREN = {
    "assets": ({"object__type": "asset", "assetId": "a2", "assetName": "a2", "assetType": ".e57",
                "tags": ["locked"]},),
}


def _listing_decisions(constraints, role):
    """(database, listing) -> (whether the role uses the listing, whether it may read the database)."""
    authz.casbin_user_policy_map = {}
    authz.casbin_user_enforcer_map = {}
    reads = (patch.object(authz.CasbinEnforcerService, "_read_current_user_roles_from_table",
                          return_value=[{"userId": USER, "roleName": role}]),
             patch.object(authz.CasbinEnforcerService, "_read_policies_batch_optimized",
                          side_effect=lambda role_names: constraints),
             patch.object(authz, "log_authorization", MagicMock()))
    for p in reads:
        p.start()
    try:
        enforcer = authz.CasbinEnforcer({"tokens": [USER], "roles": [role], "mfaEnabled": True})
        decisions = {}
        for database_id in (DB, OTHER_DB):
            database_read = enforcer.enforce({"object__type": "database", "databaseId": database_id}, "GET")
            for listing, (_, _, request, child) in LISTINGS.items():
                path = request(database_id)[0]
                route = enforcer.enforce({"object__type": "api", "route__path": path}, "GET")
                child_read = any(enforcer.enforce(dict(sample, databaseId=database_id), "GET")
                                 for sample in (child,) + MORE_CHILDREN.get(listing, ()))
                decisions[(database_id, listing)] = (route and child_read, database_read)
        return decisions
    finally:
        for p in reads:
            p.stop()


def _template_enforcer(template_name):
    constraints = shipped_constraints.template_constraints(template_name, ROLE, TEMPLATE_VALUES)
    return _listing_decisions(constraints, ROLE)


@pytest.mark.unit
class TestEveryTemplateRoleThatListsAlsoReadsTheDatabase:

    @pytest.mark.parametrize("template_name", shipped_constraints.template_names())
    def test_a_role_that_can_list_a_database_may_read_it(self, template_name):
        missing = [key for key, (uses_listing, database_read) in _template_enforcer(template_name).items()
                   if uses_listing and not database_read]
        assert missing == []

    def test_the_templates_hold_roles_that_use_every_listing(self):
        """Positive control: the guard above sees roles that use the listings, so it cannot pass vacuously."""
        assert len(shipped_constraints.template_names()) >= 12
        users = {listing for template in shipped_constraints.template_names()
                 for (database_id, listing), (uses_listing, _) in _template_enforcer(template).items()
                 if uses_listing and database_id == DB}
        assert users == set(LISTINGS)


# The roles the deploy seeds (``admin``, ``basicReadOnly``) read every database, so each reaches every
# listing on any database and on GLOBAL.
SEEDED_ROLES = tuple(sorted(shipped_constraints.SEEDED_ROLE_CONSTRUCTS))
SEEDED_CASES = ([(role, listing, database_id) for role in SEEDED_ROLES for listing in sorted(LISTINGS)
                 for database_id in (DB, OTHER_DB)]
                + [(role, listing, "GLOBAL") for role in SEEDED_ROLES for listing in GLOBAL_LISTINGS])


@pytest.mark.unit
class TestSeededRolesKeepTheirListings:

    @pytest.mark.parametrize("role, listing, database_id", SEEDED_CASES,
                             ids=[f"{r}-{l}-{d}" for r, l, d in SEEDED_CASES])
    def test_the_seeded_role_reaches_the_listing(self, call, role, listing, database_id):
        status, _, called = call(listing, database_id, shipped_constraints.seeded_constraints(role), role=role)
        assert status == 200
        assert called

    @pytest.mark.parametrize("role", SEEDED_ROLES)
    def test_a_seeded_role_that_can_list_a_database_may_read_it(self, role):
        decisions = _listing_decisions(shipped_constraints.seeded_constraints(role), role)
        missing = [key for key, (uses_listing, database_read) in decisions.items()
                   if uses_listing and not database_read]
        assert missing == []

    @pytest.mark.parametrize("role", SEEDED_ROLES)
    def test_the_seeded_role_uses_every_listing_on_any_database(self, role):
        """Positive control: the guard above sees each seeded role use every listing, so it cannot pass
        vacuously."""
        decisions = _listing_decisions(shipped_constraints.seeded_constraints(role), role)
        assert {key for key, (uses_listing, _) in decisions.items() if uses_listing} == {
            (database_id, listing) for database_id in (DB, OTHER_DB) for listing in LISTINGS}
