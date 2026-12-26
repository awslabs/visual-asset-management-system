# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /auth/routes/api/allowed with the optional ``databaseId`` and ``assetId`` scope parameters.

Pinned here, through the real ``CasbinEnforcer`` over the shipped permission templates (each imported
with the template service's own substitution and conversion):

* Without a scope parameter the response body is exactly the listing of the unscoped algorithm: every
  ``{param}`` segment probed as ``vams:any``, Tier 1 only, in registry order. The reference below is
  written out independently of the handler's helpers.
* The parameters are validated with the API's own id rules, and a bad combination is a 400.
* A scoped request reads no database or asset record.
"""

import json
import os
import pathlib
import re
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError as PydanticValidationError

os.environ.setdefault("AUDIT_LOG_AUTHORIZATION", "test-auditAuthorization")

import backend.backend.handlers.authz as authz_module  # noqa: E402
from backend.backend.models.assetsV3 import CreateAssetRequestModel  # noqa: E402
from backend.backend.handlers.auth import authConstraintsTemplateService as svc  # noqa: E402
from backend.backend.handlers.auth import routes as routes_module  # noqa: E402
from common.auth import scopedListingChecks as sc  # noqa: E402
from common.apiRoutes import get_public_api_routes  # noqa: E402
from tests.handlers.auth.scopedChecksHarness import CASES as HANDLER_CASES  # noqa: E402
from tests.handlers.auth.scopedChecksHarness import ALLOW_ALL_STOPS, REFUSAL_STATUS  # noqa: E402
from tests.handlers.auth.test_permission_templates_web_action_routes import (  # noqa: E402
    DATABASE_ID,
    ROLE_NAME,
    TEMPLATES_DIR,
    USER_ID,
    _stored_constraints,
)

TEMPLATES = sorted(path.name for path in TEMPLATES_DIR.glob("*.json"))
# deny-tagged-assets only takes access away, so on its own it grants no GET on the listing route.
TEMPLATES_WITHOUT_LISTING_ACCESS = {"deny-tagged-assets.json"}
CLAIMS = {"tokens": [USER_ID], "roles": [ROLE_NAME], "externalAttributes": [], "mfaEnabled": True}
LISTING_PATH = "/auth/routes/api/allowed"
_ABSENT = object()


def _event(query=_ABSENT):
    event = {
        "requestContext": {"http": {"method": "GET", "path": LISTING_PATH}},
        "headers": {"authorization": "Bearer test-token"},
    }
    if query is not _ABSENT:
        event["queryStringParameters"] = query
    return event


class _Listing:
    """Runs the handler for one role; counts the denial records the listing hands to the audit."""

    def __init__(self, constraints):
        self.constraints = constraints
        self.denials = []

    def __call__(self, query=_ABSENT):
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        denials = self.denials

        def _flush(batch):
            denials.extend(batch._denials)
            batch._denials = []

        with patch.object(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                          return_value=[{"userId": USER_ID, "roleName": ROLE_NAME}]), \
                patch.object(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                             side_effect=lambda role_names: self.constraints), \
                patch.object(authz_module, "log_authorization", MagicMock()), \
                patch.object(authz_module, "log_authorization_api", MagicMock()), \
                patch.object(authz_module, "request_to_claims", lambda event: dict(CLAIMS)), \
                patch.object(routes_module, "CasbinEnforcer", authz_module.CasbinEnforcer), \
                patch.object(routes_module, "request_to_claims", return_value=dict(CLAIMS)), \
                patch.object(routes_module._DenialAuditBatch, "flush", _flush):
            return routes_module.lambda_handler(_event(query), {})


@pytest.fixture
def listing():
    previous_policy_map = authz_module.casbin_user_policy_map
    previous_enforcer_map = authz_module.casbin_user_enforcer_map
    try:
        yield lambda constraints: _Listing(constraints)
    finally:
        authz_module.casbin_user_policy_map = previous_policy_map
        authz_module.casbin_user_enforcer_map = previous_enforcer_map


def _reference_unscoped_body(constraints):
    """The unscoped listing body, computed without the handler: each {param} -> 'vams:any'."""
    authz_module.casbin_user_policy_map = {}
    authz_module.casbin_user_enforcer_map = {}
    with patch.object(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                      return_value=[{"userId": USER_ID, "roleName": ROLE_NAME}]), \
            patch.object(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                         side_effect=lambda role_names: constraints):
        service = authz_module.CasbinEnforcerService(USER_ID, True)
        routes = []
        for route in get_public_api_routes():
            if route.unauthenticated:
                methods = list(route.methods)
            else:
                probe = re.sub(r"\{[^/{}]+\}", "vams:any", route.path)
                methods = [method for method in route.methods
                           if service.enforce({"object__type": "api", "route__path": probe}, method)]
            if methods:
                routes.append({"path": route.path, "methods": methods, "category": route.category})
    return json.dumps({"routes": routes, "userId": USER_ID})


def _payload(response):
    return json.loads(response["body"])


@pytest.mark.unit
class TestUnscopedListingUnchanged:
    """No scope parameter: the body is byte for byte the unscoped listing, for every template."""

    @pytest.mark.parametrize("template", TEMPLATES)
    @pytest.mark.parametrize("query", [_ABSENT, None, {}, {"unrelated": "value"}],
                             ids=["absent", "null", "empty", "unrelated-parameter"])
    def test_body_equals_the_reference_listing(self, listing, template, query):
        constraints = _stored_constraints(template)
        response = listing(constraints)(query)
        if response["statusCode"] == 403:
            # A template that grants no GET on the listing route itself is refused at Tier 1.
            assert template in TEMPLATES_WITHOUT_LISTING_ACCESS
            return
        assert response["statusCode"] == 200
        assert response["body"] == _reference_unscoped_body(constraints)
        assert "scope" not in _payload(response)

    def test_the_reference_is_not_vacuous(self, listing):
        """The admin template lists a templated route and a read-only one omits a write route."""
        admin = _payload(listing(_stored_constraints("database-admin.json"))())
        readonly = _payload(listing(_stored_constraints("database-readonly.json"))())
        admin_paths = {route["path"] for route in admin["routes"]}
        readonly_methods = {route["path"]: set(route["methods"]) for route in readonly["routes"]}
        assert "/database/{databaseId}/assets/{assetId}" in admin_paths
        assert "PUT" not in readonly_methods.get("/database/{databaseId}/assets/{assetId}", set())


@pytest.mark.unit
class TestScopeParameterValidation:
    """The scope ids follow the API's own id rules; a bad combination is a 400 naming the field."""

    @pytest.mark.parametrize("query, field", [
        ({"assetId": "asset1"}, "databaseId"),
        ({"databaseId": ""}, "databaseId"),
        ({"databaseId": "ab"}, "databaseId"),
        ({"databaseId": "db/1"}, "databaseId"),
        ({"databaseId": "db1#deleted"}, "databaseId"),
        ({"databaseId": "global"}, "databaseId"),
        ({"databaseId": "x" * 64}, "databaseId"),
        ({"databaseId": "GLOBAL", "assetId": "asset1"}, "databaseId"),
        ({"databaseId": DATABASE_ID, "assetId": ""}, "assetId"),
        ({"databaseId": DATABASE_ID, "assetId": "a/b"}, "assetId"),
        ({"databaseId": DATABASE_ID, "assetId": "asset."}, "assetId"),
        ({"databaseId": DATABASE_ID, "assetId": "a" * 257}, "assetId"),
    ], ids=["asset-without-database", "empty-database", "short-database", "slash-in-database",
            "archived-suffix", "lowercase-global", "long-database", "global-with-asset",
            "empty-asset", "slash-in-asset", "trailing-dot-asset", "long-asset"])
    def test_invalid_scope_is_a_400(self, listing, query, field):
        response = listing(_stored_constraints("database-admin.json"))(query)
        assert response["statusCode"] == 400
        assert field in _payload(response)["message"]

    @pytest.mark.parametrize("query, scope", [
        ({"databaseId": DATABASE_ID}, {"databaseId": DATABASE_ID}),
        ({"databaseId": "GLOBAL"}, {"databaseId": "GLOBAL"}),
        ({"databaseId": DATABASE_ID, "assetId": "my asset, v2"},
         {"databaseId": DATABASE_ID, "assetId": "my asset, v2"}),
    ], ids=["database", "global", "asset"])
    def test_valid_scope_is_echoed(self, listing, query, scope):
        response = listing(_stored_constraints("database-admin.json"))(query)
        assert response["statusCode"] == 200
        assert _payload(response)["scope"] == scope

    def test_refused_listing_is_refused_before_the_parameters_are_read(self, listing):
        """Tier 1 on the listing route itself comes first: a role without it gets 403, not 400."""
        response = listing(_stored_constraints("deny-tagged-assets.json"))({"assetId": "a1"})
        assert response["statusCode"] == 403


@pytest.mark.unit
class TestScopedListingReadsNoRecord:
    """No existence oracle: the scoped listing touches no table or bucket for the given ids."""

    def test_no_aws_client_is_created_or_called(self, listing):
        constraints = _stored_constraints("database-user.json")
        run = listing(constraints)
        table_client = MagicMock(side_effect=AssertionError("authz DynamoDB client called"))
        with patch("boto3.client", side_effect=AssertionError("boto3.client called")), \
                patch("boto3.resource", side_effect=AssertionError("boto3.resource called")), \
                patch.object(authz_module, "_dynamodb_client", table_client):
            responses = [run({"databaseId": DATABASE_ID, "assetId": "asset1"}),
                         run({"databaseId": "db-that-does-not-exist", "assetId": "asset1"})]
        assert [response["statusCode"] for response in responses] == [200, 200]
        assert table_client.mock_calls == []

    def test_an_unknown_database_answers_like_any_other_the_policy_does_not_name(self, listing):
        run = listing(_stored_constraints("global-readonly.json"))
        first = _payload(run({"databaseId": "db-one"}))
        second = _payload(run({"databaseId": "db-two-not-real"}))
        assert first["routes"] == second["routes"]


# ---------------------------------------------------------------------------------------------------
# Scoped decisions against the API's own answer
# ---------------------------------------------------------------------------------------------------

OWN = DATABASE_ID
OTHER = "other-db"
ASSET = "asset1"
OTHER_ASSET = "asset2"
ALL_ACTIONS = ("GET", "POST", "PUT", "DELETE", "HEAD")
OBJECT_TYPES = ("asset", "database", "pipeline", "workflow", "metadataSchema", "complianceSchema",
                "complianceBinding", "complianceEvaluation", "complianceCascade", "tag", "tagType")
DATABASE_ROUTES = [(route, method) for route in get_public_api_routes()
                   for method in route.methods if "{databaseId}" in route.path.split("/")]


def _custom_role(name, api_prefixes, object_criteria, object_actions=ALL_ACTIONS):
    """A role granting every method on each concrete api prefix, plus the routes the web needs."""
    raw = [{
        "name": f"{name}-api", "description": "scoped", "objectType": "api", "criteriaAnd": [],
        "criteriaOr": [{"field": "route__path", "operator": "starts_with", "value": value}
                       for value in api_prefixes],
        "groupPermissions": [{"action": action, "type": "allow"} for action in ALL_ACTIONS],
    }, {
        "name": f"{name}-api-base", "description": "scoped", "objectType": "api", "criteriaAnd": [],
        "criteriaOr": [{"field": "route__path", "operator": "starts_with", "value": value}
                       for value in ("/auth/routes", "/secure-config")],
        "groupPermissions": [{"action": action, "type": "allow"} for action in ("GET", "POST")],
    }]
    for object_type in OBJECT_TYPES:
        raw.append({
            "name": f"{name}-{object_type}", "description": "scoped", "objectType": object_type,
            "criteriaAnd": [], "criteriaOr": list(object_criteria),
            "groupPermissions": [{"action": action, "type": "allow"} for action in object_actions],
        })
    return [svc.build_constraint_data(constraint, ROLE_NAME, {"tokens": [USER_ID]}) for constraint in raw]


_OWN_DATABASE = [{"field": "databaseId", "operator": "equals", "value": OWN}]
ROLES = {template: (lambda template=template: _stored_constraints(template)) for template in TEMPLATES}
ROLES["database-user+deny-tagged-assets"] = lambda: (
    _stored_constraints("database-user.json") + _stored_constraints("deny-tagged-assets.json"))
ROLES["custom-database-scoped"] = lambda: _custom_role(
    "db-scoped", [f"/database/{OWN}/", f"/compliance/state/{OWN}"], _OWN_DATABASE)
ROLES["custom-asset-scoped"] = lambda: _custom_role(
    "asset-scoped", [f"/database/{OWN}/assets/{ASSET}"], _OWN_DATABASE)
# The database-scoped role, also allowed the create route, whose body names the database.
ROLES["custom-database-scoped-creator"] = lambda: _custom_role(
    "db-creator", [f"/database/{OWN}/", "/assets"], _OWN_DATABASE)


def _tag_rule_role():
    """Every route under /database/ and /assets and every object of any database, but asset actions
    only on an asset tagged "open"."""
    constraints = _custom_role(
        "tag-rule", ["/database/", "/assets"], [{"field": "databaseId", "operator": "contains", "value": ".*"}])
    for constraint in constraints:
        if constraint["objectType"] == "asset":
            constraint["criteriaOr"] = [{"field": "tags", "operator": "is_one_of", "value": "open"}]
    return constraints


ROLES["custom-tag-rule"] = _tag_rule_role
# Roles with an asset rule on a field the scope cannot give (the asset's tags): their asset routes keep
# the unscoped answer.
TAG_RULE_ROLES = {"database-user+deny-tagged-assets", "custom-tag-rule"}


def _concrete_path(template, database_id, asset_id):
    def fill(match):
        name = match.group(1)
        if name == "databaseId":
            return database_id
        if name == "assetId":
            return asset_id
        return "x1"
    return re.sub(r"\{([^/{}+]+)\+?\}", fill, template)


def _full_record(check, database_id, tags):
    """The object the handler builds from a stored record, with every field a constraint can read."""
    obj = {"object__type": check.object_type, "databaseId": database_id}
    if check.object_type == "asset":
        obj.update({"assetName": "an asset", "assetType": ".glb", "tags": tags})
    elif check.object_type == "pipeline":
        obj.update({"pipelineId": "p1", "name": "p1", "category": "c", "pipelineExecutionType": "Lambda"})
    elif check.object_type == "workflow":
        obj.update({"workflowId": "w1", "name": "w1", "category": "c"})
    if check.fixed_field is not None:
        obj[check.fixed_field[0]] = check.fixed_field[1]
    return obj


def _api_allows(service, route, method, database_id, asset_id, tags=()):
    """The API's answer on a real call: Tier 1 on the concrete path, then the handler's checks."""
    if not service.enforce({"object__type": "api",
                            "route__path": _concrete_path(route.path, database_id, asset_id)}, method):
        return False
    for check in sc.SCOPED_TIER_TWO_CHECKS[(route.path, method)]:
        if check.when == sc.WHEN_GLOBAL_DATABASE and database_id != "GLOBAL":
            continue
        if check.when == sc.WHEN_NOT_GLOBAL_DATABASE and database_id == "GLOBAL":
            continue
        if check.when == sc.WHEN_POLICY_HAS_ASSET_LINES and not service.policy_has_object_type("asset"):
            continue
        if check.record == sc.RECORD_UNKNOWN:
            continue
        stored_ids = {
            sc.RECORD_LIVE: [database_id],
            sc.RECORD_ARCHIVED: [database_id + sc.ARCHIVED_DATABASE_ID_SUFFIX],
            sc.RECORD_LIVE_AND_ARCHIVED: [database_id, database_id + sc.ARCHIVED_DATABASE_ID_SUFFIX],
        }[check.record]
        for stored_id in stored_ids:
            if not service.enforce(_full_record(check, stored_id, list(tags)), check.action):
                return False
    return True


def _listed(response):
    return {(route["path"], method) for route in _payload(response)["routes"] for method in route["methods"]}


@pytest.fixture
def role_answers(listing):
    """For a role: its unscoped and scoped listings, and an enforcer service for the API's answer."""
    def build(role):
        constraints = ROLES[role]()
        run = listing(constraints)
        listings = {"unscoped": run()}
        if listings["unscoped"]["statusCode"] != 200:
            return None
        for name, query in {
            "database": {"databaseId": OWN},
            "asset": {"databaseId": OWN, "assetId": ASSET},
            "other-asset": {"databaseId": OWN, "assetId": OTHER_ASSET},
            "other-database": {"databaseId": OTHER},
            "global": {"databaseId": "GLOBAL"},
        }.items():
            listings[name] = run(query)
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        with patch.object(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                          return_value=[{"userId": USER_ID, "roleName": ROLE_NAME}]), \
                patch.object(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                             side_effect=lambda role_names: constraints):
            service = authz_module.CasbinEnforcerService(USER_ID, True)
        return {name: _listed(response) for name, response in listings.items()}, service
    return build


_SCOPES = {
    "database": (OWN, ASSET), "asset": (OWN, ASSET), "other-asset": (OWN, OTHER_ASSET),
    "other-database": (OTHER, ASSET), "global": ("GLOBAL", ASSET),
}


@pytest.mark.unit
class TestScopedListingNeverOffersWhatTheApiRefuses:

    @pytest.mark.parametrize("role", sorted(ROLES))
    def test_a_method_the_scope_adds_is_one_the_api_allows(self, role_answers, role):
        """The invariant: a scope lists a method the unscoped listing withholds only when the API
        allows it on the scoped database or asset -- whatever the asset's tags."""
        answers = role_answers(role)
        if answers is None:
            pytest.skip("the role may not call the listing route")
        listings, service = answers
        wrong = []
        for scope, (database_id, asset_id) in _SCOPES.items():
            for route, method in DATABASE_ROUTES:
                key = (route.path, method)
                if key in listings[scope] and key not in listings["unscoped"]:
                    for tags in ((), ("locked",)):
                        if not _api_allows(service, route, method, database_id, asset_id, tags):
                            wrong.append(f"{scope}: {method} {route.path} tags={tags}")
        assert wrong == []

    @pytest.mark.parametrize("role", sorted(set(ROLES) - TAG_RULE_ROLES))
    def test_every_scoped_listing_matches_the_api_for_rules_on_the_database(self, role_answers, role):
        """Roles whose object rules read only the database id: a scoped answer is the API's answer,
        except where the scope cannot know it (named below)."""
        answers = role_answers(role)
        if answers is None:
            pytest.skip("the role may not call the listing route")
        listings, service = answers
        # The metadata schema routes are decided on the stored schema's own database.
        unknowable = {("/database/{databaseId}/metadataSchema/{metadataSchemaId}", "GET"),
                      ("/database/{databaseId}/metadataSchema/{metadataSchemaId}", "DELETE")}
        mismatches = []
        for scope, (database_id, asset_id) in _SCOPES.items():
            for route, method in DATABASE_ROUTES:
                key = (route.path, method)
                if key in unknowable:
                    continue
                listed = key in listings[scope]
                allowed = _api_allows(service, route, method, database_id, asset_id)
                # A database scope cannot answer for a grant that names one asset.
                if scope == "database" and role == "custom-asset-scoped" and "{assetId}" in route.path:
                    assert not listed
                    continue
                if listed != allowed:
                    mismatches.append(f"{scope}: {method} {route.path} listed={listed} api={allowed}")
        assert mismatches == []


@pytest.mark.unit
class TestScopedListingExamples:
    """The cases the change exists for, stated directly, each with a control that fails without it."""

    def test_a_database_scoped_role_gets_its_asset_actions_on_its_database_only(self, role_answers):
        listings, _ = role_answers("custom-database-scoped")
        archive_file = ("/database/{databaseId}/assets/{assetId}/archiveFile", "DELETE")
        assert archive_file not in listings["unscoped"]
        assert archive_file in listings["database"]
        assert archive_file in listings["asset"]
        assert archive_file not in listings["other-database"]

    def test_an_asset_scoped_role_gets_its_actions_on_its_asset_only(self, role_answers):
        listings, _ = role_answers("custom-asset-scoped")
        move = ("/database/{databaseId}/assets/{assetId}/moveFile", "POST")
        assert move in listings["asset"]
        assert move not in listings["other-asset"]
        assert move not in listings["database"]
        assert move not in listings["unscoped"]

    def test_database_user_pipeline_and_workflow_edits_stay_off_in_its_own_database(self, role_answers):
        """Tier 1 allows PUT on the role's own database; the pipeline and workflow checks refuse it."""
        listings, service = role_answers("database-user.json")
        for path in ("/database/{databaseId}/pipelines/{pipelineId}",
                     "/database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}",
                     "/database/{databaseId}/workflows/{workflowId}",
                     "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}"):
            assert service.enforce({"object__type": "api",
                                    "route__path": _concrete_path(path, OWN, ASSET)}, "PUT")
            assert (path, "PUT") not in listings["database"]
        # The control: an asset PUT, which the asset check allows, is listed.
        assert ("/database/{databaseId}/assets/{assetId}", "PUT") in listings["database"]

    def test_a_tag_rule_keeps_the_unscoped_answer(self, role_answers):
        """deny-tagged-assets reads the asset's tags, which the scope cannot give: asset routes keep
        the unscoped answer, while the database metadata routes (database checks) are decided."""
        listings, _ = role_answers("database-user+deny-tagged-assets")
        asset_put = ("/database/{databaseId}/assets/{assetId}", "PUT")
        assert asset_put not in listings["unscoped"]
        assert asset_put not in listings["asset"]
        assert ("/database/{databaseId}/metadata", "PUT") in listings["database"]

    def test_the_handler_action_decides_not_the_http_method(self, listing):
        """archiveFile is a DELETE route whose handler checks asset POST."""
        post_only = _custom_role("post-only", [f"/database/{OWN}/"], _OWN_DATABASE, ("GET", "POST"))
        delete_only = _custom_role("delete-only", [f"/database/{OWN}/"], _OWN_DATABASE, ("GET", "DELETE"))
        archive_file = ("/database/{databaseId}/assets/{assetId}/archiveFile", "DELETE")
        assert archive_file in _listed(listing(post_only)({"databaseId": OWN}))
        assert archive_file not in _listed(listing(delete_only)({"databaseId": OWN}))

    def test_unarchive_needs_the_archived_record_form(self, listing):
        live_only = _custom_role("live", [f"/database/{OWN}/"], _OWN_DATABASE)
        both = _custom_role("both", [f"/database/{OWN}/"], _OWN_DATABASE + [
            {"field": "databaseId", "operator": "equals", "value": OWN + "#deleted"}])
        unarchive = ("/database/{databaseId}/assets/{assetId}/unarchiveAsset", "PUT")
        assert unarchive not in _listed(listing(live_only)({"databaseId": OWN}))
        assert unarchive in _listed(listing(both)({"databaseId": OWN}))

    def test_a_global_pipeline_create_needs_pipeline_put(self, listing):
        prefixes = ["/database/GLOBAL/"]
        global_objects = [{"field": "databaseId", "operator": "equals", "value": "GLOBAL"}]
        create_only = _custom_role("create", prefixes, global_objects, ("GET", "POST"))
        create_and_put = _custom_role("create-put", prefixes, global_objects, ("GET", "POST", "PUT"))
        create = ("/database/{databaseId}/pipelines", "POST")
        assert create not in _listed(listing(create_only)({"databaseId": "GLOBAL"}))
        assert create in _listed(listing(create_and_put)({"databaseId": "GLOBAL"}))

    def test_a_compliance_check_skips_the_asset_check_for_a_policy_without_asset_rules(self, listing):
        """AssetAccess.decide checks asset GET only when the policy has asset rules."""
        no_asset_rules = [c for c in _custom_role(
            "compliance", [f"/compliance/state/{OWN}"], _OWN_DATABASE) if c["objectType"] != "asset"]
        state = ("/compliance/state/{databaseId}/{assetId}", "GET")
        assert state in _listed(listing(no_asset_rules)({"databaseId": OWN, "assetId": ASSET}))

    @pytest.mark.parametrize("asset_id, segment", [
        ("my asset", "my%20asset"),
        ("v2, final", "v2,%20final"),
        ("o'brien", "o'brien"),
        ("modèle", "mod%C3%A8le"),
        ("plain-id_1.0", "plain-id_1.0"),
    ])
    def test_the_asset_id_reaches_tier_one_as_the_request_path_carries_it(self, listing, asset_id, segment):
        role = _custom_role("encoded", [f"/database/{OWN}/assets/{segment}"], _OWN_DATABASE)
        move = ("/database/{databaseId}/assets/{assetId}/moveFile", "POST")
        assert move in _listed(listing(role)({"databaseId": OWN, "assetId": asset_id}))

    # An existing asset id may end in one of these (ASSET_ID's last-character rule); the web sends it
    # raw on the asset routes, as a browser leaves it raw in a URL path (measured in Chromium).
    @pytest.mark.parametrize("last", list("!$&()+;=@[]"))
    def test_a_trailing_character_the_browser_leaves_raw_reaches_tier_one_raw(self, listing, last):
        asset_id = "x" + last
        # A criterion value is a regular expression, so the id is escaped as a role author writes it.
        role = _custom_role("raw-tail", [f"/database/{OWN}/assets/{re.escape(asset_id)}/"], _OWN_DATABASE)
        move = ("/database/{databaseId}/assets/{assetId}/moveFile", "POST")
        assert move in _listed(listing(role)({"databaseId": OWN, "assetId": asset_id}))

    @pytest.mark.parametrize("asset_id, segment", [("x^", "x%5E"), ("x#", "x%23"), ("x%", "x%25"),
                                                   ("x{", "x%7B")])
    def test_a_trailing_character_the_browser_encodes_reaches_tier_one_encoded(
            self, listing, asset_id, segment):
        role = _custom_role("enc-tail", [f"/database/{OWN}/assets/{re.escape(segment)}/"], _OWN_DATABASE)
        move = ("/database/{databaseId}/assets/{assetId}/moveFile", "POST")
        assert move in _listed(listing(role)({"databaseId": OWN, "assetId": asset_id}))

    def test_a_path_deny_on_the_raw_id_withdraws_the_route(self, listing):
        """The deny a path constraint writes on the id as the web sends it also holds for the listing."""
        role = _custom_role("deny-raw", [f"/database/{OWN}/"], _OWN_DATABASE)
        role += [svc.build_constraint_data({
            "name": "deny-raw-path", "description": "scoped", "objectType": "api", "criteriaAnd": [],
            "criteriaOr": [{"field": "route__path", "operator": "starts_with",
                            "value": f"/database/{OWN}/assets/{re.escape('x!')}"}],
            "groupPermissions": [{"action": action, "type": "deny"} for action in ALL_ACTIONS],
        }, ROLE_NAME, {"tokens": [USER_ID]})]
        move = ("/database/{databaseId}/assets/{assetId}/moveFile", "POST")
        run = listing(role)
        assert move not in _listed(run({"databaseId": OWN, "assetId": "x!"}))
        # The control: another asset of the database keeps the route.
        assert move in _listed(run({"databaseId": OWN, "assetId": "y1"}))

    @pytest.mark.parametrize("route, prefix", [
        (("/comments/database/{databaseId}/assets/{assetId}", "POST"), "/comments/database/{db}/assets/{seg}"),
        (("/comments/database/{databaseId}/assets/{assetId}/{commentId}", "DELETE"),
         "/comments/database/{db}/assets/{seg}"),
        (("/database/{databaseId}/assets/{assetId}/download/zip", "POST"), "/database/{db}/assets/{seg}/download"),
        (("/database/{databaseId}/assets/{assetId}/download/zip-all-users", "GET"),
         "/database/{db}/assets/{seg}/download"),
        (("/database/{databaseId}/assets/{assetId}/download/stream/{proxy+}", "GET"),
         "/database/{db}/assets/{seg}/download"),
        (("/database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{proxy+}", "GET"),
         "/database/{db}/assets/{seg}/auxiliaryPreviewAssets"),
    ])
    def test_the_routes_the_web_encodes_with_encode_uri_component_carry_that_form(
            self, listing, route, prefix):
        """The web builds these paths with encodeURIComponent: a comma reaches the API as %2C."""
        asset_id = "v2,c"
        grant = prefix.format(db=OWN, seg="v2%2Cc")
        role = _custom_role("component", [grant], _OWN_DATABASE)
        listed = _listed(listing(role)({"databaseId": OWN, "assetId": asset_id}))
        assert route in listed
        # The control: on the asset's own routes the comma stays raw, so this grant does not reach them.
        assert ("/database/{databaseId}/assets/{assetId}/moveFile", "POST") not in listed

    def test_scoped_denials_reach_the_listing_audit_batch(self, listing):
        """Tier 1 and Tier 2 denials of a scoped listing are kept for the batched probe audit."""
        run = listing(_stored_constraints("database-user.json"))
        run({"databaseId": OTHER, "assetId": ASSET})
        assert ({"object__type": "asset", "databaseId": OTHER}, "DELETE") in run.denials
        assert ({"object__type": "api",
                 "route__path": f"/database/{OTHER}/assets/{ASSET}"}, "PUT") in run.denials


# ---------------------------------------------------------------------------------------------------
# Creating an asset: the scope's database decides POST /assets, whose body names the database
# ---------------------------------------------------------------------------------------------------

CREATE = ("/assets", "POST")
# A database id the scope accepts and the create's request model refuses (shorter than four characters).
SHORT_DATABASE = "abc"
_CREATE_SCOPES = {"database": OWN, "other-database": OTHER, "global": "GLOBAL", "short": SHORT_DATABASE}
BODY_DATABASE_ROUTES = set(sc.SCOPED_BODY_DATABASE_CHECKS)


def _create_request_accepted(database_id):
    """Whether the create handler's request model accepts the database id in the body."""
    try:
        CreateAssetRequestModel(databaseId=database_id, assetName="an asset", description="an asset",
                                isDistributable=True)
    except (PydanticValidationError, ValueError):
        return False
    return True


def _api_allows_create(service, database_id, tags=()):
    """The create handler's answer for a new asset in ``database_id``: its request model, Tier 1 on
    /assets, then asset PUT on the new asset as the handler builds it."""
    if not _create_request_accepted(database_id):
        return False
    if not service.enforce({"object__type": "api", "route__path": "/assets"}, "POST"):
        return False
    return service.enforce({"object__type": "asset", "databaseId": database_id, "assetName": "an asset",
                            "tags": list(tags)}, "PUT")


@pytest.fixture
def create_answers(listing):
    """For a role: whether its unscoped listing and each scope's listing list POST /assets, and an
    enforcer service for the API's answer."""
    def build(role):
        constraints = ROLES[role]()
        run = listing(constraints)
        unscoped = run()
        if unscoped["statusCode"] != 200:
            return None
        listed = {"unscoped": CREATE in _listed(unscoped)}
        for name, database_id in _CREATE_SCOPES.items():
            listed[name] = CREATE in _listed(run({"databaseId": database_id}))
        listed["asset"] = CREATE in _listed(run({"databaseId": OWN, "assetId": ASSET}))
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        with patch.object(authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
                          return_value=[{"userId": USER_ID, "roleName": ROLE_NAME}]), \
                patch.object(authz_module.CasbinEnforcerService, "_read_policies_batch_optimized",
                             side_effect=lambda role_names: constraints):
            service = authz_module.CasbinEnforcerService(USER_ID, True)
        return listed, service
    return build


@pytest.mark.unit
class TestScopedCreateAsset:

    def test_database_user_is_offered_create_in_its_own_database_only(self, create_answers):
        listed, service = create_answers("database-user.json")
        assert listed["database"] and listed["asset"]
        assert not listed["other-database"]
        # The control: Tier 1 allows the route, so the unscoped listing names it, and the create in
        # the other database is refused by the asset check.
        assert listed["unscoped"]
        assert not _api_allows_create(service, OTHER)

    def test_database_admin_is_offered_create_in_its_own_database_only(self, create_answers):
        listed, _ = create_answers("database-admin.json")
        assert listed["database"] and not listed["other-database"]

    @pytest.mark.parametrize("role", ["database-readonly.json", "global-readonly.json"])
    def test_a_read_only_role_is_never_offered_create(self, create_answers, role):
        listed, _ = create_answers(role)
        assert not any(listed.values())

    def test_a_role_allowed_every_database_is_offered_create_wherever_the_request_is_accepted(self, listing):
        every = _custom_role("every", ["/database/", "/assets"],
                             [{"field": "databaseId", "operator": "contains", "value": ".*"}])
        run = listing(every)
        for database_id in (OWN, OTHER, "x" * 63, "abcd"):
            assert CREATE in _listed(run({"databaseId": database_id})), database_id
        # GLOBAL holds no assets, and the request model refuses an id shorter than four characters.
        for database_id in ("GLOBAL", SHORT_DATABASE):
            assert not _create_request_accepted(database_id)
            assert CREATE not in _listed(run({"databaseId": database_id})), database_id
        # The control: the unscoped listing keeps the route.
        assert CREATE in _listed(run())

    def test_the_handler_action_decides_the_create(self, listing):
        """The create checks asset PUT, not the route's POST."""
        post_only = _custom_role("post-only", [f"/database/{OWN}/", "/assets"], _OWN_DATABASE, ("GET", "POST"))
        put_only = _custom_role("put-only", [f"/database/{OWN}/", "/assets"], _OWN_DATABASE, ("GET", "PUT"))
        # Both roles hold every method on the routes, so Tier 1 allows the route's POST to each.
        assert CREATE not in _listed(listing(post_only)({"databaseId": OWN}))
        assert CREATE in _listed(listing(put_only)({"databaseId": OWN}))

    @pytest.mark.parametrize("role", sorted(TAG_RULE_ROLES))
    def test_a_tag_rule_keeps_the_unscoped_answer(self, create_answers, role):
        """A rule on the new asset's tags cannot be decided from the database id: the create keeps the
        unscoped answer in every database the request model accepts, also where the create is refused."""
        listed, _ = create_answers(role)
        assert listed["unscoped"]
        assert listed["database"] and listed["other-database"] and listed["asset"]
        assert not listed["global"] and not listed["short"]

    @pytest.mark.parametrize("role", sorted(ROLES))
    def test_the_scope_never_offers_a_create_the_api_refuses(self, create_answers, role):
        """For every shipped template and the custom roles: a scope lists POST /assets only when the
        unscoped listing does, and, for a role whose asset rules read only the database id, exactly
        when the API accepts the create in that database, with or without tags."""
        answers = create_answers(role)
        if answers is None:
            pytest.skip("the role may not call the listing route")
        listed, service = answers
        wrong = []
        for scope, database_id in [*_CREATE_SCOPES.items(), ("asset", OWN)]:
            if listed[scope] and not listed["unscoped"]:
                wrong.append(f"{scope}: listed, but not in the unscoped listing")
            if role in TAG_RULE_ROLES:
                expected = listed["unscoped"] and _create_request_accepted(database_id)
                if listed[scope] != expected:
                    wrong.append(f"{scope}: listed={listed[scope]}, unscoped answer {expected}")
                continue
            for tags in ((), ("locked",)):
                allowed = _api_allows_create(service, database_id, tags)
                if listed[scope] != allowed:
                    wrong.append(f"{scope} tags={tags}: listed={listed[scope]} api={allowed}")
        assert wrong == []


@pytest.mark.unit
class TestScopedListingDecidesNoOtherRoute:

    @pytest.mark.parametrize("role", sorted(ROLES))
    def test_a_route_with_no_database_segment_and_no_body_entry_keeps_the_unscoped_answer(self, listing, role):
        """Every route a scope does not decide (no {databaseId} segment, no body-database entry, such as
        GET /assets) is answered as the unscoped listing answers it, in every scope."""
        run = listing(ROLES[role]())
        unscoped = run()
        if unscoped["statusCode"] != 200:
            pytest.skip("the role may not call the listing route")
        decided = {(route.path, method) for route, method in DATABASE_ROUTES} | BODY_DATABASE_ROUTES

        def others(response):
            return {key for key in _listed(response) if key not in decided}

        expected = others(unscoped)
        for query in ({"databaseId": OWN}, {"databaseId": OTHER}, {"databaseId": "GLOBAL"},
                      {"databaseId": OWN, "assetId": ASSET}):
            assert others(run(query)) == expected, query


@pytest.mark.unit
class TestUnscopedListingUnchangedForCustomRoles:
    """The unscoped listing is the reference listing for the custom roles too."""

    @pytest.mark.parametrize("role", sorted(set(ROLES) - set(TEMPLATES)))
    def test_body_equals_the_reference_listing(self, listing, role):
        constraints = ROLES[role]()
        response = listing(constraints)()
        assert response["statusCode"] == 200
        assert response["body"] == _reference_unscoped_body(constraints)


# Usage metrics and favorites routes declared ahead of their handlers (the permission slice). Each has
# its Tier 2 table entry; the handler slice adds the handler case and removes the route here.
PENDING_HANDLER_ROUTES = {
    ("/database/{databaseId}/assets/{assetId}/favorite", "PUT"),
    ("/database/{databaseId}/assets/{assetId}/favorite", "DELETE"),
    ("/database/{databaseId}/assets/{assetId}/metrics", "GET"),
    ("/database/{databaseId}/assets/{assetId}/metrics/files", "GET"),
}


@pytest.mark.unit
class TestScopedCheckTable:

    def test_every_database_route_has_an_entry_and_every_entry_is_a_route(self):
        from common.apiRoutes import ALL_API_ROUTES
        needed = {(route.path, method) for route in ALL_API_ROUTES for method in route.methods
                  if "{databaseId}" in route.path.split("/")}
        assert set(sc.SCOPED_TIER_TWO_CHECKS) == needed

    def test_the_archived_suffix_is_the_enforcers(self):
        assert sc.ARCHIVED_DATABASE_ID_SUFFIX == authz_module.ARCHIVED_DATABASE_ID_SUFFIX

    def test_the_handler_cases_are_one_per_table_entry(self):
        """Each entry of both tables is driven through its handler by a test_scoped_listing_checks_*.py
        module."""
        routes = [(case.template, case.method) for case in HANDLER_CASES]
        assert len(routes) == len(set(routes))
        assert set(routes) == (set(sc.SCOPED_TIER_TWO_CHECKS) | BODY_DATABASE_ROUTES) - PENDING_HANDLER_ROUTES

    def test_the_pending_routes_are_table_entries_and_are_removed_when_wired(self):
        """A route in the table ahead of its handler has no handler case yet; the slice that adds the
        handler adds the case and removes the route from PENDING_HANDLER_ROUTES."""
        assert PENDING_HANDLER_ROUTES <= set(sc.SCOPED_TIER_TWO_CHECKS)
        assert not PENDING_HANDLER_ROUTES & {(case.template, case.method) for case in HANDLER_CASES}

    def test_every_body_database_entry_is_a_route_whose_path_names_no_database(self):
        from common.apiRoutes import ALL_API_ROUTES
        routes = {(route.path, method) for route in ALL_API_ROUTES for method in route.methods}
        assert BODY_DATABASE_ROUTES
        assert BODY_DATABASE_ROUTES <= routes
        assert not BODY_DATABASE_ROUTES & set(sc.SCOPED_TIER_TWO_CHECKS)
        for (path, _), entry in sc.SCOPED_BODY_DATABASE_CHECKS.items():
            assert "{databaseId}" not in path.split("/"), path
            assert entry.checks and all(check.record == sc.RECORD_LIVE for check in entry.checks), path
            # A scope database id has at least three characters (the ID validator).
            assert entry.min_database_id_length >= 3, path

    def test_every_handler_case_directory_has_its_test_module(self):
        handlers_dir = pathlib.Path(__file__).resolve().parent.parent
        for directory in {case.module.split(".")[0] for case in HANDLER_CASES}:
            assert (handlers_dir / directory / f"test_scoped_listing_checks_{directory}.py").is_file()

    def test_the_handler_cases_cover_every_archived_form(self):
        archived = {route for route, checks in sc.SCOPED_TIER_TWO_CHECKS.items()
                    if any(check.record in (sc.RECORD_ARCHIVED, sc.RECORD_LIVE_AND_ARCHIVED)
                           for check in checks)}
        assert archived
        assert archived <= {(case.template, case.method) for case in HANDLER_CASES}

    def test_the_declared_stops_and_refusal_statuses_name_cases_and_their_passes(self):
        cases = {case.id: case for case in HANDLER_CASES}
        assert set(ALLOW_ALL_STOPS) <= set(cases) and set(REFUSAL_STATUS) <= set(cases)
        for case_id, stop in ALLOW_ALL_STOPS.items():
            passes = {"live", *cases[case_id].passes}
            assert isinstance(stop, tuple) or set(stop) <= passes, (case_id, stop)
            for status, cause in [stop] if isinstance(stop, tuple) else stop.values():
                # A plain success is the default, so declaring it would say nothing.
                assert (status, cause) != (200, ""), case_id
                # A run that is refused with every check allowed cannot be declared as a stop.
                assert status not in (401, 403, REFUSAL_STATUS.get(case_id, 403)), (case_id, status)
        # A refused caller is answered with a 4xx, never a success.
        assert all(400 <= status < 500 and status not in (401, 403) for status in REFUSAL_STATUS.values())

    def test_an_audit_logger_cloudwatch_call_is_refused_and_not_counted_as_a_stop_cause(self, monkeypatch):
        import boto3
        from tests.handlers.auth import scopedChecksHarness as harness
        # A call made from code of a module named like the audit logger (a handler test may load its own
        # copy of customLogging/auditLogging.py under such a name).
        audit_code = {"__name__": "loaded.customLogging.auditLogging",
                      "client": boto3.client("logs", region_name="us-east-1")}
        exec(compile("def write():\n    client.create_log_stream(logGroupName='g', logStreamName='s')\n",
                     "auditLogging.py", "exec"), audit_code)
        monkeypatch.setattr("botocore.client.BaseClient._make_api_call", harness._refuse_aws_call)
        monkeypatch.setattr(harness._Recorder, "aws_calls", [])
        # Still refused: the call never reaches AWS.
        with pytest.raises(AssertionError, match="a real AWS call: CreateLogStream"):
            audit_code["write"]()
        # Not a stop cause.
        assert harness._Recorder.aws_calls == []

    def test_any_other_refused_call_is_counted_as_a_stop_cause(self, monkeypatch):
        import boto3
        from tests.handlers.auth import scopedChecksHarness as harness
        monkeypatch.setattr("botocore.client.BaseClient._make_api_call", harness._refuse_aws_call)
        monkeypatch.setattr(harness._Recorder, "aws_calls", [])
        with pytest.raises(AssertionError, match="a real AWS call: GetItem"):
            boto3.client("dynamodb", region_name="us-east-1").get_item(TableName="t", Key={"k": {"S": "v"}})
        # A CloudWatch Logs call through a client other than the audit logger's is counted too.
        with pytest.raises(AssertionError, match="a real AWS call: CreateLogStream"):
            boto3.client("logs", region_name="us-east-1").create_log_stream(logGroupName="g", logStreamName="s")
        assert harness._Recorder.aws_calls == ["GetItem", "CreateLogStream"]
