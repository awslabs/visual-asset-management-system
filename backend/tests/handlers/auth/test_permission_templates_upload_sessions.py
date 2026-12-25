# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The seeded permission templates and the resumable upload session routes (#1528).

Every session route is a GET or POST under ``/uploads``, so the Database User and Database Admin templates'
``starts_with /uploads`` grants cover all of them, cancel and skip-file included (they are POST actions on the
session, not DELETE routes). A role built from the Database User template as it was before sessions existed
can therefore end its own session and skip its own files. The read-only templates grant nothing under
``/uploads`` and stay denied. The check reads the template JSON (allow lines only, ``starts_with`` and
``equals`` criteria), the same way the archive-route rule test reads it.
"""

import json
import pathlib
import subprocess
import sys

import pytest

apiRoutes = sys.modules["common.apiRoutes"]

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
TEMPLATES_DIR = REPO_ROOT / "documentation" / "permissionsTemplates"
SESSION = "11111111-2222-4333-8444-555555555555"
FILE = "a" * 26
# The commit before upload sessions (the older template text a deployed role may have been built from).
PRE_SESSIONS_COMMIT = "1b5ba11ff0"


def _constraints(document):
    return document["constraints"] if isinstance(document, dict) and "constraints" in document else document


def _allows_in(document, path: str, method: str) -> bool:
    for constraint in _constraints(document):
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


def _allows(template_name: str, path: str, method: str) -> bool:
    return _allows_in(json.loads((TEMPLATES_DIR / template_name).read_text(encoding="utf-8")), path, method)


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

    def test_no_session_route_is_a_delete_route(self):
        assert all(method in ("GET", "POST") for _path, method in SESSION_PAIRS)
        assert len(SESSION_PAIRS) == 12

    def test_cancel_and_skip_are_post_actions_on_the_session(self):
        assert (f"/uploads/sessions/{SESSION}/cancel", "POST") in SESSION_PAIRS
        assert (f"/uploads/sessions/{SESSION}/files/{FILE}/skip", "POST") in SESSION_PAIRS

    def test_the_database_user_template_is_unchanged_by_upload_sessions(self):
        before = subprocess.run(["git", "-C", str(REPO_ROOT), "show",
                                 PRE_SESSIONS_COMMIT + ":documentation/permissionsTemplates/database-user.json"],
                                capture_output=True, text=True)
        if before.returncode != 0:  # a shallow checkout without that commit
            pytest.skip("the pre-sessions commit is not available")
        # Later changes to the template are not this test's concern: the Transfers page web route (#2931) is
        # set aside, every constraint the template had before sessions is still there, unchanged, and none
        # that was added names a session route.
        older = json.loads(before.stdout)["constraints"]
        current = json.loads((TEMPLATES_DIR / "database-user.json").read_text(encoding="utf-8"))["constraints"]
        for constraint in current:
            if "criteriaOr" in constraint:
                constraint["criteriaOr"] = [c for c in constraint["criteriaOr"] if c.get("value") != "/transfers"]
        assert older, "the earlier template has no constraints to compare"
        assert [constraint["name"] for constraint in older if constraint not in current] == []
        assert "/uploads/sessions" not in json.dumps([constraint for constraint in current if constraint not in older])


@pytest.mark.unit
class TestRoleBuiltFromTheOlderDatabaseUserTemplate:
    """The template text before sessions existed (no /uploads/sessions criterion anywhere in it)."""

    @pytest.fixture(scope="class")
    def older(self):
        shown = subprocess.run(["git", "-C", str(REPO_ROOT), "show",
                                PRE_SESSIONS_COMMIT + ":documentation/permissionsTemplates/database-user.json"],
                               capture_output=True, text=True)
        if shown.returncode != 0:
            pytest.skip("the pre-sessions commit is not available")
        assert "/uploads/sessions" not in shown.stdout
        return json.loads(shown.stdout)

    def test_it_can_create_a_session_and_end_its_own(self, older):
        for path, method in (("/uploads/sessions", "POST"), (f"/uploads/sessions/{SESSION}/cancel", "POST"),
                             (f"/uploads/sessions/{SESSION}/files/{FILE}/skip", "POST")):
            assert _allows_in(older, path, method), (method, path)

    def test_it_can_use_every_other_session_route_too(self, older):
        for path, method in SESSION_PAIRS:
            assert _allows_in(older, path, method), (method, path)

    def test_it_still_has_no_delete_grant_under_uploads(self, older):
        assert not _allows_in(older, f"/uploads/sessions/{SESSION}", "DELETE")
        assert not _allows_in(older, "/uploads", "DELETE")
