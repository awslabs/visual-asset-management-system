# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Route criteria in the shipped permission templates match routes, not the values placed in them.

A Tier-1 ``api`` constraint is evaluated against the concrete request path (``route__path``), and that
path carries values its caller or an administrator chose: asset ids, file paths, database, pipeline,
workflow, role, user and constraint names. A route criterion is correct only when such a value cannot
satisfy it, so every allow criterion names whole, fixed route segments: ``equals`` or ``starts_with``
on a prefix, and ``ends_with`` / ``contains`` on a value that begins at a segment boundary (``/``).

Two checks hold every template to that:

* a static one on the criteria themselves (``contains`` or ``ends_with`` on a bare word is refused);
* an evaluation of every template, through its import's own substitution and the real Casbin policy,
  over every route of the API: each ``{parameter}`` of a route the template does not grant is set in
  turn to values built from the template's own allow criteria for that method (the word itself, and
  the word with text after and before it), and no such value may make the route allowed.
"""

import json
import pathlib
import re
from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.authz as authz_module  # noqa: E402
from backend.backend.common.apiRoutes import ALL_API_ROUTES  # noqa: E402
from backend.backend.handlers.auth import authConstraintsTemplateService as svc  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
TEMPLATES_DIR = REPO_ROOT / "documentation" / "permissionsTemplates"
TEMPLATE_NAMES = sorted(path.name for path in TEMPLATES_DIR.glob("*.json"))

USER_ID = "criteria-user"
ROLE_NAME = "criteria-role"
DATABASE_ID = "criteria-db"
VARIABLE_VALUES = {
    "ROLE_NAME": ROLE_NAME,
    "DATABASE_ID": DATABASE_ID,
    "TAG_VALUE": "locked",
    "ALLOWED_GROUPS": ".*",
}
# The value every {parameter} other than {databaseId} holds when it is not the one under test.
ORDINARY_SEGMENT = "probe-id"
PARAMETER = re.compile(r"\{[^/{}]+\}")
# Operators that compare a criterion value with part of the path rather than its start or the whole.
UNANCHORED_OPERATORS = {"contains", "ends_with"}


def _document(template_name):
    return json.loads((TEMPLATES_DIR / template_name).read_text(encoding="utf-8"))


def _stored_constraints(template_name):
    """The constraints an import of the template stores, in the shape the policy builder reads."""
    constraints = [
        {
            "name": constraint["name"],
            "description": constraint["description"],
            "objectType": constraint["objectType"],
            "criteriaAnd": constraint.get("criteriaAnd", []),
            "criteriaOr": constraint.get("criteriaOr", []),
            "groupPermissions": constraint.get("groupPermissions", []),
        }
        for constraint in _document(template_name)["constraints"]
    ]
    substituted = svc.substitute_variables(constraints, VARIABLE_VALUES)
    return [svc.build_constraint_data(constraint, ROLE_NAME, {"tokens": [USER_ID]})
            for constraint in substituted]


def _route_allow_criteria(template_name):
    """(constraint name, operator, value, methods) of every route__path criterion in an api allow."""
    found = []
    for constraint in svc.substitute_variables(_document(template_name)["constraints"],
                                               VARIABLE_VALUES):
        if constraint["objectType"] != "api":
            continue
        methods = {grant["action"] for grant in constraint.get("groupPermissions", [])
                   if grant.get("type") == "allow"}
        if not methods:
            continue
        for criterion in constraint.get("criteriaAnd", []) + constraint.get("criteriaOr", []):
            if criterion["field"] == "route__path":
                found.append((constraint["name"], criterion["operator"], criterion["value"], methods))
    return found


def _first_segment(path):
    return path.split("/")[1] if path.startswith("/") and "/" in path else ""


def _probe_words(template_name):
    """Per method, the words of the template's allow criteria for that method, keyed by the first route
    segment they can apply to ("" for a criterion that is not anchored at the start of the path)."""
    words = {}
    for _, operator, value, methods in _route_allow_criteria(template_name):
        for entry in (value if isinstance(value, list) else [value]):
            entry = str(entry)
            # An equals or starts_with value holds only on paths that begin with its own first segment.
            scope = _first_segment(entry) if operator in ("equals", "starts_with") else ""
            segments = {segment for segment in entry.split("/") if segment}
            for method in methods:
                words.setdefault(method, {}).setdefault(scope, set()).update(segments)
    return words


def _probes(words, method, route_path, parameter):
    """Values a caller or administrator could give ``parameter``: each word that can apply to the route,
    whole and as part of a segment (text after it, text before it). The template's own database id and
    GLOBAL in a database id parameter are the scope it names, not a widening, so they are left out."""
    by_scope = words.get(method, {})
    candidates = {DATABASE_ID} | by_scope.get("", set()) | by_scope.get(_first_segment(route_path), set())
    probes = {probe for word in candidates for probe in (word, f"{word}x", f"x{word}")}
    if parameter.lower().endswith("databaseid}"):
        probes -= {DATABASE_ID, "GLOBAL"}
    return sorted(probes)


def _path(route_path, overrides):
    """The route with each {parameter} filled: an override where given, else an ordinary value."""
    def fill(match):
        name = match.group(0)
        if name in overrides:
            return overrides[name]
        return DATABASE_ID if name == "{databaseId}" else ORDINARY_SEGMENT
    return PARAMETER.sub(fill, route_path)


def _api(path):
    return {"object__type": "api", "route__path": path}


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


@pytest.mark.unit
class TestTemplateRouteCriteria:

    def test_every_template_is_checked(self):
        assert "database-user.json" in TEMPLATE_NAMES
        assert len(TEMPLATE_NAMES) >= 12

    @pytest.mark.parametrize("template_name", TEMPLATE_NAMES)
    def test_no_allow_matches_part_of_a_segment(self, template_name):
        """A contains or ends_with allow names whole route segments, so it begins with '/'."""
        unanchored = [
            (name, operator, value)
            for name, operator, value, _ in _route_allow_criteria(template_name)
            if operator in UNANCHORED_OPERATORS
            for entry in (value if isinstance(value, list) else [value])
            if not str(entry).startswith("/")
        ]
        assert unanchored == []

    @pytest.mark.parametrize("template_name", TEMPLATE_NAMES)
    def test_no_value_in_a_route_parameter_grants_a_route(self, template_enforcer, template_name):
        enforcer = template_enforcer(_stored_constraints(template_name))
        words = _probe_words(template_name)
        widened = []
        for route in ALL_API_ROUTES:
            parameters = PARAMETER.findall(route.path)
            for method in set(route.methods) & set(words):
                if not parameters or enforcer.enforce(_api(_path(route.path, {})), method):
                    continue
                for parameter in parameters:
                    for probe in _probes(words, method, route.path, parameter):
                        path = _path(route.path, {parameter: probe})
                        if enforcer.enforce(_api(path), method):
                            widened.append((method, route.path, parameter, probe))
        assert widened == []
