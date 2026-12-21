# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The seeded permission templates and the resumable upload session routes (#1528).

Every session route sits under ``/uploads``, so the database user and database admin templates' ``starts_with
/uploads`` grants cover the GET and POST routes. Cancel and skip-file are DELETE routes: the database user's
DELETE grant names ``/uploads/sessions`` for them. The read-only templates grant nothing under ``/uploads``,
so they stay denied. The check reads the template JSON (allow lines only, ``starts_with`` and ``equals``
criteria), the same way the archive-route rule test reads it.
"""

import json
import pathlib

import pytest

import sys

apiRoutes = sys.modules["common.apiRoutes"]

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
TEMPLATES_DIR = REPO_ROOT / "documentation" / "permissionsTemplates"
SESSION = "11111111-2222-4333-8444-555555555555"
FILE = "a" * 26


def _allows(template_name: str, path: str, method: str) -> bool:
    document = json.loads((TEMPLATES_DIR / template_name).read_text(encoding="utf-8"))
    constraints = document["constraints"] if isinstance(document, dict) and "constraints" in document else document
    for constraint in constraints:
        if constraint.get("objectType") != "api":
            continue
        grants = [g for g in constraint.get("groupPermissions", []) if g.get("type") == "allow"
                  and g.get("action") == method]
        if not grants:
            continue
        if constraint.get("criteriaAnd"):
            continue  # a conjunction names a narrower route family (archive, zip downloads)
        for criterion in constraint.get("criteriaOr", []):
            if criterion["field"] != "route__path":
                continue
            value = criterion["value"]
            if criterion["operator"] == "starts_with" and path.startswith(value):
                return True
            if criterion["operator"] == "equals" and path == value:
                return True
    return False


def _concrete(route_path: str) -> str:
    return route_path.replace("{uploadId}", SESSION).replace("{fileId}", FILE)


SESSION_PAIRS = [(_concrete(route.path), method)
                 for route in apiRoutes.UPLOAD_SESSION_ROUTES for method in route.methods]


@pytest.mark.unit
class TestTemplates:
    @pytest.mark.parametrize("template", ["database-user.json", "database-admin.json"])
    @pytest.mark.parametrize("path,method", SESSION_PAIRS)
    def test_users_who_may_upload_may_use_every_session_route(self, template, path, method):
        assert _allows(template, path, method), (template, method, path)

    @pytest.mark.parametrize("template", ["database-readonly.json", "global-readonly.json", "audit-reader.json",
                                          "compliance-readonly.json"])
    @pytest.mark.parametrize("path,method", SESSION_PAIRS)
    def test_read_only_roles_stay_denied(self, template, path, method):
        assert not _allows(template, path, method), (template, method, path)

    def test_the_database_user_delete_grant_is_only_the_session_prefix_not_all_of_uploads(self):
        assert _allows("database-user.json", f"/uploads/sessions/{SESSION}", "DELETE")
        assert not _allows("database-user.json", f"/uploads/{SESSION}", "DELETE")
        assert not _allows("database-user.json", "/uploads", "DELETE")

    def test_there_are_twelve_route_methods_and_the_two_deletes_are_cancel_and_skip(self):
        assert len(SESSION_PAIRS) == 12
        assert sorted(p for p, m in SESSION_PAIRS if m == "DELETE") == sorted(
            [f"/uploads/sessions/{SESSION}", f"/uploads/sessions/{SESSION}/files/{FILE}"])
