# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The database-user template's archive grant names the two archive routes and nothing else.

``{{ROLE_NAME}}-api-routes-delete-archive`` allows DELETE where the path starts with ``/database/``,
contains ``/assets/`` and ends with ``/archiveAsset`` or ``/archiveFile``. Each case imports the template
with the service's own substitution and conversion and evaluates the request path with the real Casbin
policy (only the two table reads are stubbed), for ids and names that hold either route's name at the
start, in the middle, at the end, as the whole value and in another case.
"""

import json
import pathlib
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module  # noqa: E402
from backend.backend.handlers.auth import authConstraintsTemplateService as svc  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
TEMPLATES_DIR = REPO_ROOT / "documentation" / "permissionsTemplates"

USER_ID = "archive-rule-user"
ROLE = "r"
DB = "dbX"
WORDS = ("archiveAsset", "archiveFile")
# Each word at the start, in the middle, at the end, as the whole id, and in another case.
HOLDING_IDS = [value for word in WORDS
               for value in (f"{word}-x", f"x-{word}-x", f"x-{word}", word, word.lower(), word.upper())]
# DELETE routes under an asset that the role does not hold, by their last segment.
OTHER_ASSET_DELETES = ("deleteAsset", "deleteFile", "deleteAssetPreview",
                       "deleteAuxiliaryPreviewAssetFiles", "metadata", "metadata/file")
# DELETE routes whose path carries a name an administrator chooses: (route with {name}, database-scoped).
NAMED_DELETES = (
    "/database/{name}",
    "/database/{name}/metadata",
    "/roles/{name}",
    "/user/cognito/{name}",
    "/auth/constraints/{name}",
    "/auth/api-keys/{name}",
    "/tags/{name}",
    "/tag-types/{name}",
    f"/database/{DB}/pipelines/{{name}}",
    f"/database/{DB}/workflows/{{name}}",
    f"/database/{DB}/metadataSchema/{{name}}",
    "/compliance/schemas/{name}",
)


def _stored_constraints(template_name):
    document = json.loads((TEMPLATES_DIR / template_name).read_text(encoding="utf-8"))
    constraints = [
        {
            "name": constraint["name"],
            "description": constraint["description"],
            "objectType": constraint["objectType"],
            "criteriaAnd": constraint.get("criteriaAnd", []),
            "criteriaOr": constraint.get("criteriaOr", []),
            "groupPermissions": constraint.get("groupPermissions", []),
        }
        for constraint in document["constraints"]
    ]
    substituted = svc.substitute_variables(constraints, {"ROLE_NAME": ROLE, "DATABASE_ID": DB})
    return [svc.build_constraint_data(constraint, ROLE, {"tokens": [USER_ID]}) for constraint in substituted]


def _api(path):
    return {"object__type": "api", "route__path": path}


def _asset_path(asset_id, suffix, database_id=DB):
    return f"/database/{database_id}/assets/{asset_id}/{suffix}"


@pytest.fixture
def template_enforcer():
    state = {"constraints": []}
    previous_policy_map = authz_module.casbin_user_policy_map
    previous_enforcer_map = authz_module.casbin_user_enforcer_map

    def build(template_name):
        state["constraints"] = _stored_constraints(template_name)
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        return authz_module.CasbinEnforcer({"tokens": [USER_ID], "roles": [ROLE], "mfaEnabled": True})

    with patch.object(
        authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
        return_value=[{"userId": USER_ID, "roleName": ROLE}],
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
def user(template_enforcer):
    return template_enforcer("database-user.json")


@pytest.fixture
def admin(template_enforcer):
    return template_enforcer("database-admin.json")


@pytest.mark.unit
class TestDatabaseUserArchiveRule:

    def test_the_archive_grant_has_its_own_anchored_constraint(self):
        constraints = {c["name"]: c for c in _stored_constraints("database-user.json")}
        archive = constraints[f"{ROLE}-api-routes-delete-archive"]
        assert archive["criteriaAnd"] == [
            {"field": "route__path", "operator": "starts_with", "value": "/database/"},
            {"field": "route__path", "operator": "contains", "value": "/assets/"},
        ]
        assert archive["criteriaOr"] == [
            {"field": "route__path", "operator": "ends_with", "value": "/archiveAsset"},
            {"field": "route__path", "operator": "ends_with", "value": "/archiveFile"},
        ]
        assert [(p["permission"], p["permissionType"]) for p in archive["groupPermissions"]] == [
            ("DELETE", "allow")]
        delete = constraints[f"{ROLE}-api-routes-delete"]
        assert all("archive" not in str(c["value"]) for c in delete["criteriaAnd"] + delete["criteriaOr"])

    def test_archive_stays_allowed_for_any_asset_id(self, user):
        refused = [(asset_id, word) for asset_id in ["a1", "Part 7", "x.y"] + HOLDING_IDS for word in WORDS
                   if not user.enforce(_api(_asset_path(asset_id, word)), "DELETE")]
        assert refused == []

    def test_other_asset_deletes_stay_refused_for_any_asset_id(self, user):
        allowed = [(asset_id, suffix) for asset_id in ["a1"] + HOLDING_IDS for suffix in OTHER_ASSET_DELETES
                   if user.enforce(_api(_asset_path(asset_id, suffix)), "DELETE")]
        assert allowed == []

    def test_a_name_holding_a_word_grants_no_delete(self, user):
        allowed = [(route, name) for route in NAMED_DELETES for name in HOLDING_IDS
                   if user.enforce(_api(route.replace("{name}", name)), "DELETE")]
        assert allowed == []

    def test_a_database_named_with_a_word_reaches_only_its_archive_routes(self, user):
        """Tier 1 names no database for archive; Tier 2 keeps the role to its own database."""
        for name in HOLDING_IDS:
            assert user.enforce(_api(_asset_path("a1", "archiveAsset", database_id=name)), "DELETE") is True
            assert user.enforce(_api(_asset_path("a1", "deleteAsset", database_id=name)), "DELETE") is False

    def test_a_path_that_does_not_end_in_an_archive_route_is_refused(self, user):
        allowed = [suffix for suffix in ("assets/a1/archiveAsset/x", "archiveAsset", "assets/a1/unarchiveAsset",
                                         "assets/a1/x-archiveFile", "assets/a1/archiveFilex")
                   if user.enforce(_api(f"/database/{DB}/{suffix}"), "DELETE")]
        assert allowed == []

    @pytest.mark.parametrize("path", [
        f"/database/{DB}/metadata",
        "/subscriptions",
        "/unsubscribe",
        "/asset-links/l1",
        "/comments/database/dbX/assets/a1/c1",
        "/workflows/executions/e1",
        f"/database/{DB}/assets/a1/download/zip/z1",
    ])
    def test_the_other_deletes_of_the_role_are_unchanged(self, user, path):
        assert user.enforce(_api(path), "DELETE") is True

    def test_permanent_execution_delete_stays_refused(self, user):
        assert user.enforce(_api("/workflows/executions/e1/permanent"), "DELETE") is False

    def test_the_database_admin_keeps_every_asset_delete(self, admin):
        refused = [(asset_id, suffix) for asset_id in ["a1"] + HOLDING_IDS
                   for suffix in ("deleteAsset", "deleteFile", "archiveAsset", "archiveFile")
                   if not admin.enforce(_api(_asset_path(asset_id, suffix)), "DELETE")]
        assert refused == []
