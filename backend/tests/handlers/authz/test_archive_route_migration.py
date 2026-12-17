# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The v2.6 to v2.7 migration's `archiveRouteConstraints` step, decided by the real authorizer.

The step (infra/deploymentDataMigration/v2.6_to_v2.7/upgrade/archive_route_constraints.py) moves the archive
grant of a role imported from the `database-user` template before v2.7 to the anchored constraint the v2.7
template carries (`<role>-api-routes-delete-archive`), and removes the two `contains archiveAsset` /
`contains archiveFile` criteria from the role's `<role>-api-routes-delete`. Each case seeds the stored
(denormalized, wire-format) items, runs the step against an in-memory constraints table, and then reads the
items back through the real policy builder and Casbin enforcer (GroupPermissionsIndex read path included):
after the step the role is decided exactly as a role imported from the v2.7 template, archive still works,
and a repeat writes nothing. Shapes the step does not decide are reported and left unchanged.

The migration tree carries no committed tests (infra Development Rule 6); this file tests the step from the
backend's side because the decision it must match lives here.
"""

import copy
import importlib.util
import json
import pathlib
import re
import sys
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError, EndpointConnectionError

import backend.backend.handlers.authz as authz_module
from backend.backend.common.apiRoutes import ALL_API_ROUTES
from backend.backend.handlers.auth import authConstraintsTemplateService as template_service
from tests.handlers.authz import shipped_constraints

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"
ROLE = "r"
OTHER_ROLE = "r2"
DB = "db-a"
USER_ID = "archive-user"
TEMPLATE_VALUES = {"DATABASE_ID": DB, "TAG_VALUE": "locked", "ALLOWED_GROUPS": ".*"}
NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
_SERIALIZER = TypeSerializer()
PARAMETER = re.compile(r"\{[^/{}]+\}")
DELETE_ROUTES_OUTSIDE_ARCHIVE = ("deleteAsset", "deleteFile", "deleteAssetPreview",
                                 "deleteAuxiliaryPreviewAssetFiles", "metadata", "metadata/file")


def _load_step():
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in the migration tree
    sys.path.insert(0, str(UPGRADE_DIR))
    try:
        spec = importlib.util.spec_from_file_location("archive_route_constraints",
                                                      UPGRADE_DIR / "archive_route_constraints.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(UPGRADE_DIR))
        sys.dont_write_bytecode = previous
    return module


step = _load_step()


def _template(template_name, role=ROLE):
    return shipped_constraints.template_constraints(template_name, role, TEMPLATE_VALUES)


V27_PRERELEASE_DESCRIPTION = next(d for d in step.DELETE_DESCRIPTIONS if "database metadata removal" in d)


def _pre_v27_database_user(role=ROLE, description=V27_PRERELEASE_DESCRIPTION):
    """A database-user role as an import before v2.7 stored it: the archive words in the delete constraint,
    and no anchored archive constraint."""
    constraints = []
    for constraint in _template("database-user.json", role):
        if constraint["name"] == f"{role}-api-routes-delete-archive":
            continue
        if constraint["name"] == f"{role}-api-routes-delete":
            constraint = copy.deepcopy(constraint)
            constraint["description"] = description.replace("{{ROLE_NAME}}", role)
            constraint["criteriaOr"] = [_route("contains", "archiveAsset"),
                                        _route("contains", "archiveFile")] + constraint["criteriaOr"]
        constraints.append(constraint)
    return constraints


def _route(operator, value):
    return {"field": "route__path", "operator": operator, "value": value}


def _api(name, criteria_and=(), criteria_or=(), permissions=(("DELETE", "allow"),), role=ROLE, user=None):
    principal = {"userId": user} if user else {"groupId": role}
    entries = [dict(principal, id=f"{name}-{i}", permission=action, permissionType=effect)
               for i, (action, effect) in enumerate(permissions)]
    return {
        "identifier": name, "name": name, "description": name, "objectType": "api",
        "criteriaAnd": list(criteria_and), "criteriaOr": list(criteria_or),
        "groupPermissions": [] if user else entries, "userPermissions": entries if user else [],
        "dateCreated": "2026-01-01T00:00:00+00:00", "createdBy": "SYSTEM_USER", "modifiedBy": "SYSTEM_USER",
    }


def _stored_items(constraints):
    items = []
    for constraint in constraints:
        for item in template_service._transform_to_denormalized_format(constraint):
            items.append({key: _SERIALIZER.serialize(value) for key, value in item.items()})
    return items


def _failed(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "op")


def _holds(item, clause, values):
    """One `attribute = :value` or `attribute_not_exists(attribute)` clause of a condition expression."""
    if clause.startswith("attribute_not_exists("):
        return clause[len("attribute_not_exists("):-1] not in item
    attribute, placeholder = clause.split(" = ")
    return item.get(attribute) == values[placeholder]


class _Table:
    """The constraints table: the step's ObjectTypeIndex query and writes, and the authorizer's reads."""

    def __init__(self, items, fail_puts=False):
        self.items = {item["constraintId"]["S"]: copy.deepcopy(item) for item in items}
        self.writes = []
        self.fail_puts = fail_puts

    def query(self, **kwargs):
        key = {"ObjectTypeIndex": "objectType", "GroupPermissionsIndex": "groupId",
               "UserPermissionsIndex": "userId"}[kwargs["IndexName"]]
        value = next(iter(kwargs["ExpressionAttributeValues"].values()))["S"]
        return {"Items": [copy.deepcopy(i) for i in self.items.values() if i.get(key, {}).get("S") == value]}

    def put_item(self, TableName, Item, ConditionExpression):
        assert ConditionExpression == "attribute_not_exists(constraintId)"
        self.writes.append(("put", Item["constraintId"]["S"]))
        if self.fail_puts:
            raise _failed("ProvisionedThroughputExceededException")
        if Item["constraintId"]["S"] in self.items:
            raise _failed("ConditionalCheckFailedException")
        self.items[Item["constraintId"]["S"]] = copy.deepcopy(Item)

    def update_item(self, TableName, Key, UpdateExpression, ConditionExpression, ExpressionAttributeValues):
        constraint_id = Key["constraintId"]["S"]
        self.writes.append(("update", constraint_id))
        item = self.items.get(constraint_id)
        if item is None or not all(_holds(item, clause, ExpressionAttributeValues)
                                   for clause in ConditionExpression.split(" AND ")):
            raise _failed("ConditionalCheckFailedException")
        assignments = dict(part.strip().split(" = ") for part in UpdateExpression[len("SET "):].split(","))
        for attribute, placeholder in assignments.items():
            item[attribute] = ExpressionAttributeValues[placeholder]

    def delete_item(self, TableName, Key, ConditionExpression, ExpressionAttributeValues):
        constraint_id = Key["constraintId"]["S"]
        self.writes.append(("delete", constraint_id))
        item = self.items.get(constraint_id)
        if item is None or item.get("criteriaOr") != ExpressionAttributeValues[":read"]:
            raise _failed("ConditionalCheckFailedException")
        del self.items[constraint_id]

    def stored(self):
        return [copy.deepcopy(item) for item in self.items.values()]


@pytest.fixture
def enforcer_for():
    """A real CasbinEnforcer for USER_ID holding `roles`, reading `items` through the real batch read."""
    state = {"roles": []}
    table = _Table([])
    previous_policy_map = authz_module.casbin_user_policy_map
    previous_enforcer_map = authz_module.casbin_user_enforcer_map

    def build(items, roles=(ROLE,)):
        state["roles"] = [{"userId": USER_ID, "roleName": name} for name in roles]
        table.items = {item["constraintId"]["S"]: copy.deepcopy(item) for item in items}
        authz_module.casbin_user_policy_map = {}
        authz_module.casbin_user_enforcer_map = {}
        return authz_module.CasbinEnforcer({"tokens": [USER_ID], "roles": list(roles), "mfaEnabled": True})

    with patch.object(
        authz_module.CasbinEnforcerService, "_read_current_user_roles_from_table",
        side_effect=lambda *_args, **_kwargs: state["roles"],
    ), patch.object(authz_module, "_dynamodb_client", table), \
            patch.object(authz_module, "log_authorization", MagicMock()):
        try:
            yield build
        finally:
            authz_module.casbin_user_policy_map = previous_policy_map
            authz_module.casbin_user_enforcer_map = previous_enforcer_map


def _run(table, tmp_path, dry_run=False, now=NOW):
    return step.run_archive_route_constraints(table, "constraints", dry_run, str(tmp_path), now=now)


def _report(result):
    with open(result["report"], encoding="utf-8") as report:
        return [json.loads(line) for line in report]


def _api_obj(path):
    return {"object__type": "api", "route__path": path}


def _asset_path(asset_id, suffix, database_id=DB):
    return f"/database/{database_id}/assets/{asset_id}/{suffix}"


def _decisions(enforcer):
    """Tier-1 decision of every API route and method, its database filled and other ids set to a probe id."""
    decided = {}
    for route in ALL_API_ROUTES:
        path = PARAMETER.sub(lambda m: DB if m.group(0) == "{databaseId}" else "probe-id", route.path)
        for method in sorted(route.methods):
            decided[(method, route.path)] = enforcer.enforce(_api_obj(path), method)
    return decided


# Asset id shapes the route-matching checks use, built from the archive routes' segment names.
ID_SHAPES = [f"{word}{text}" for word in step.ARCHIVE_WORDS for text in ("", "-x")] + \
            [f"x-{word}{text}" for word in step.ARCHIVE_WORDS for text in ("", "-x")]


@pytest.mark.unit
class TestTheEarlierFormIsMoved:

    def test_the_seeded_role_holds_the_two_earlier_criteria(self):
        """The seeded items are the pre-v2.7 shape: the delete constraint holds the two criteria, and the role
        has no anchored archive constraint."""
        constraints = {c["name"]: c for c in _pre_v27_database_user()}
        assert f"{ROLE}-api-routes-delete-archive" not in constraints
        criteria_or = constraints[f"{ROLE}-api-routes-delete"]["criteriaOr"]
        assert _route("contains", "archiveAsset") in criteria_or
        assert _route("contains", "archiveFile") in criteria_or

    def test_a_dry_run_writes_nothing_and_names_each_change(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user()))
        before = table.stored()
        result = _run(table, tmp_path, dry_run=True)
        assert table.writes == []
        assert table.stored() == before
        lines = _report(result)
        assert [(line["kind"], line["outcome"]) for line in lines] == [
            ("anchoredConstraint", step.OUTCOME_WOULD_ADD), ("earlierForm", step.OUTCOME_WOULD_NARROW)]
        assert lines[0]["suffixes"] == ["/archiveAsset", "/archiveFile"]
        assert lines[1]["name"] == f"{ROLE}-api-routes-delete"
        assert lines[1]["removed"] == [_route("contains", "archiveAsset"), _route("contains", "archiveFile")]
        assert pathlib.Path(result["report"]).name.startswith("archiveRouteConstraints-dry-run-report-")
        assert step.exit_status(result) == 0

    def test_after_the_step_the_role_is_decided_as_a_v27_import(self, tmp_path, enforcer_for):
        table = _Table(_stored_items(_pre_v27_database_user()))
        result = _run(table, tmp_path)
        assert step.exit_status(result) == 0
        assert result["counts"][step.OUTCOME_ADDED] == 1
        assert result["counts"][step.OUTCOME_NARROWED] == 1
        migrated = _decisions(enforcer_for(table.stored()))
        imported = _decisions(enforcer_for(_stored_items(_template("database-user.json"))))
        assert migrated == imported
        assert migrated[("DELETE", "/database/{databaseId}/assets/{assetId}/archiveAsset")] is True
        assert migrated[("DELETE", "/database/{databaseId}/assets/{assetId}/archiveFile")] is True

    @pytest.mark.parametrize("asset_id", ID_SHAPES)
    def test_after_the_step_the_archive_rule_matches_only_the_archive_routes(self, tmp_path, enforcer_for,
                                                                             asset_id):
        table = _Table(_stored_items(_pre_v27_database_user()))
        _run(table, tmp_path)
        enforcer = enforcer_for(table.stored())
        for suffix in DELETE_ROUTES_OUTSIDE_ARCHIVE:
            assert enforcer.enforce(_api_obj(_asset_path(asset_id, suffix)), "DELETE") is False, suffix
        for suffix in step.ARCHIVE_WORDS:
            assert enforcer.enforce(_api_obj(_asset_path(asset_id, suffix)), "DELETE") is True, suffix

    def test_the_description_and_the_other_criteria_of_the_delete_constraint_are_kept(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user()))
        _run(table, tmp_path)
        expected = next(c for c in _template("database-user.json") if c["name"] == f"{ROLE}-api-routes-delete")
        stored = next(i for i in table.stored() if i["name"]["S"] == f"{ROLE}-api-routes-delete")
        assert json.loads(stored["criteriaOr"]["S"]) == expected["criteriaOr"]
        assert stored["description"]["S"] == expected["description"]
        assert stored["modifiedBy"]["S"] == "SYSTEM_USER"

    @pytest.mark.parametrize("earlier", sorted(step.DELETE_DESCRIPTIONS))
    def test_each_released_description_is_replaced_without_the_archive_grant(self, tmp_path, earlier):
        table = _Table(_stored_items(_pre_v27_database_user(description=earlier)))
        _run(table, tmp_path)
        stored = next(i for i in table.stored() if i["name"]["S"] == f"{ROLE}-api-routes-delete")
        expected = step.DELETE_DESCRIPTIONS[earlier].replace("{{ROLE_NAME}}", ROLE)
        assert stored["description"]["S"] == expected
        assert "archive operations" not in expected and expected.endswith("-api-routes-delete-archive.")

    def test_a_description_an_administrator_wrote_is_kept(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user(description="our own words")))
        _run(table, tmp_path)
        stored = next(i for i in table.stored() if i["name"]["S"] == f"{ROLE}-api-routes-delete")
        assert stored["description"]["S"] == "our own words"

    def test_the_written_constraint_is_the_v27_template_constraint(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user()))
        _run(table, tmp_path)
        expected = next(c for c in _template("database-user.json")
                        if c["name"] == f"{ROLE}-api-routes-delete-archive")
        written = table.items[f"{step.anchored_constraint_id(ROLE)}#group#{ROLE}"]
        assert written["name"]["S"] == expected["name"]
        assert written["description"]["S"] == expected["description"]
        assert json.loads(written["criteriaAnd"]["S"]) == expected["criteriaAnd"]
        assert json.loads(written["criteriaOr"]["S"]) == expected["criteriaOr"]
        assert [(p["groupId"], p["permission"], p["permissionType"])
                for p in json.loads(written["groupPermissions"]["S"])] == [(ROLE, "DELETE", "allow")]

    @pytest.mark.parametrize("words", [("archiveAsset",), ("archiveFile",), ("archiveAsset", "archiveFile")],
                             ids=["archiveAsset", "archiveFile", "both"])
    def test_the_written_description_names_the_routes_its_criteria_cover(self, tmp_path, words):
        table = _Table(_stored_items([_api("words", [], [_route("contains", word) for word in words])]))
        _run(table, tmp_path)
        written = table.items[f"{step.anchored_constraint_id(ROLE)}#group#{ROLE}"]
        assert json.loads(written["criteriaOr"]["S"]) == [_route("ends_with", f"/{word}") for word in words]
        description = written["description"]["S"]
        for word in step.ARCHIVE_WORDS:
            assert (f"/{word}" in description) is (word in words), word
        if len(words) == 2:
            expected = next(c for c in _template("database-user.json")
                            if c["name"] == f"{ROLE}-api-routes-delete-archive")
            assert description == expected["description"]

    def test_a_repeat_writes_nothing(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user()))
        _run(table, tmp_path)
        after_first = table.stored()
        table.writes = []
        result = _run(table, tmp_path, now=NOW.replace(hour=13))
        assert table.writes == []
        assert table.stored() == after_first
        assert result["counts"]["rolesWithEarlierForm"] == 0
        assert _report(result) == []

    def test_a_role_that_already_holds_the_anchored_constraint_gets_no_second_one(self, tmp_path, enforcer_for):
        """A v2.7 template re-import added the anchored constraint next to the earlier one."""
        reimported = _pre_v27_database_user() + [
            c for c in _template("database-user.json") if c["name"] == f"{ROLE}-api-routes-delete-archive"]
        table = _Table(_stored_items(reimported))
        result = _run(table, tmp_path)
        assert result["counts"][step.OUTCOME_ALREADY_ANCHORED] == 1
        assert result["counts"][step.OUTCOME_NARROWED] == 1
        assert [kind for kind, _ in table.writes] == ["update"]
        enforcer = enforcer_for(table.stored())
        assert enforcer.enforce(_api_obj(_asset_path("x-archiveAsset", "deleteAsset")), "DELETE") is False
        assert enforcer.enforce(_api_obj(_asset_path("a1", "archiveAsset")), "DELETE") is True

    def test_each_role_is_moved_on_its_own_items(self, tmp_path, enforcer_for):
        table = _Table(_stored_items(_pre_v27_database_user(ROLE) + _pre_v27_database_user(OTHER_ROLE)))
        result = _run(table, tmp_path)
        assert result["counts"][step.OUTCOME_ADDED] == 2
        enforcer = enforcer_for(table.stored(), roles=(ROLE, OTHER_ROLE))
        assert enforcer.enforce(_api_obj(_asset_path("x-archiveFile", "deleteFile")), "DELETE") is False
        assert enforcer.enforce(_api_obj(_asset_path("x-archiveFile", "archiveFile")), "DELETE") is True

    def test_a_constraint_holding_only_the_words_is_deleted_and_its_grant_moved(self, tmp_path, enforcer_for):
        only = _api("only-archive", [], [_route("contains", "archiveAsset")])
        table = _Table(_stored_items([only]))
        result = _run(table, tmp_path)
        assert result["counts"][step.OUTCOME_REMOVED] == 1
        assert "only-archive#group#r" not in table.items
        written = table.items[f"{step.anchored_constraint_id(ROLE)}#group#{ROLE}"]
        assert json.loads(written["criteriaOr"]["S"]) == [_route("ends_with", "/archiveAsset")]
        enforcer = enforcer_for(table.stored())
        assert enforcer.enforce(_api_obj(_asset_path("a1", "archiveAsset")), "DELETE") is True
        assert enforcer.enforce(_api_obj(_asset_path("a1", "archiveFile")), "DELETE") is False
        assert enforcer.enforce(_api_obj(_asset_path("x-archiveAsset", "deleteAsset")), "DELETE") is False

    def test_a_failed_anchored_write_leaves_the_earlier_form_in_place(self, tmp_path, enforcer_for):
        table = _Table(_stored_items(_pre_v27_database_user()), fail_puts=True)
        before = table.stored()
        result = _run(table, tmp_path)
        assert step.exit_status(result) == 1
        assert result["counts"][step.OUTCOME_FAILED] == 1
        assert result["counts"][step.OUTCOME_NOT_CHANGED] == 1
        assert table.stored() == before
        assert enforcer_for(table.stored()).enforce(_api_obj(_asset_path("a1", "archiveAsset")), "DELETE") is True

    def test_an_item_changed_since_it_was_read_is_left_as_it_is(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user()))
        original_update = table.update_item

        def edited_meanwhile(**kwargs):
            table.items[kwargs["Key"]["constraintId"]["S"]]["criteriaOr"] = {"S": "[]"}
            return original_update(**kwargs)

        table.update_item = edited_meanwhile
        result = _run(table, tmp_path)
        assert result["counts"][step.OUTCOME_CHANGED] == 1
        assert step.exit_status(result) == 0

    def test_a_narrower_anchored_constraint_is_not_taken_as_covering_the_role(self, tmp_path, enforcer_for):
        """An anchored archive constraint with a further criteriaAnd grants less than the template's, so the
        role is reported and keeps its archive grant in every database."""
        table = _Table(_stored_items(_pre_v27_database_user() + [_narrower_anchored()]))
        before = table.stored()
        other_database = _api_obj(_asset_path("a1", "archiveAsset", database_id="db-b"))
        assert enforcer_for(before).enforce(other_database, "DELETE") is True
        result = _run(table, tmp_path)
        assert table.writes == []
        assert table.stored() == before
        assert [(line["name"], line["outcome"]) for line in _report(result)] == [
            (f"{ROLE}-api-routes-delete", step.OUTCOME_REVIEW)]
        assert enforcer_for(table.stored()).enforce(other_database, "DELETE") is True

    def test_a_narrower_anchored_constraint_next_to_the_template_one_is_moved_as_usual(self, tmp_path):
        template_anchored = [c for c in _template("database-user.json")
                             if c["name"] == f"{ROLE}-api-routes-delete-archive"]
        table = _Table(_stored_items(_pre_v27_database_user() + template_anchored + [_narrower_anchored()]))
        result = _run(table, tmp_path)
        assert result["counts"][step.OUTCOME_ALREADY_ANCHORED] == 1
        assert result["counts"][step.OUTCOME_NARROWED] == 1
        assert result["counts"][step.OUTCOME_REVIEW] == 0

    @pytest.mark.parametrize("suffixes, added", [(["/archiveAsset", "/archiveFile"], []),
                                                 (["/archiveAsset"], ["/archiveFile"])], ids=["both", "one"])
    def test_an_anchored_constraint_with_a_list_value_covers_its_words(
            self, tmp_path, enforcer_for, suffixes, added):
        """A list value is the OR of its members, as the authorizer reads it."""
        listed = _api("listed-archive", [_route("starts_with", "/database/"), _route("contains", "/assets/")],
                      [_route("ends_with", suffixes)])
        table = _Table(_stored_items(_pre_v27_database_user() + [listed]))
        result = _run(table, tmp_path)
        lines = _report(result)
        assert [(line["kind"], line["outcome"]) for line in lines] == [
            ("anchoredConstraint", step.OUTCOME_ADDED if added else step.OUTCOME_ALREADY_ANCHORED),
            ("earlierForm", step.OUTCOME_NARROWED)]
        assert lines[0].get("suffixes", []) == added
        assert (_written_id() in table.items) is bool(added)
        enforcer = enforcer_for(table.stored())
        for word in step.ARCHIVE_WORDS:
            assert enforcer.enforce(_api_obj(_asset_path("a1", word)), "DELETE") is True, word
        assert enforcer.enforce(_api_obj(_asset_path("x-archiveAsset", "deleteAsset")), "DELETE") is False

    def test_a_network_error_midway_keeps_the_lines_decided_before_it(self, tmp_path):
        table = _Table(_stored_items(_pre_v27_database_user(ROLE) + _pre_v27_database_user(OTHER_ROLE)))
        original_update = table.update_item

        def connection_lost(**kwargs):
            if kwargs["Key"]["constraintId"]["S"].endswith(f"#group#{OTHER_ROLE}"):
                raise EndpointConnectionError(endpoint_url="https://dynamodb.example")
            return original_update(**kwargs)

        table.update_item = connection_lost
        output = tmp_path / "reports"
        with pytest.raises(EndpointConnectionError):
            step.run_archive_route_constraints(table, "constraints", False, str(output), now=NOW)
        reports = list(output.glob("archiveRouteConstraints-execute-report-*.jsonl"))
        assert len(reports) == 1
        lines = [json.loads(line) for line in reports[0].read_text(encoding="utf-8").splitlines()]
        assert [(line["role"], line["kind"], line["outcome"]) for line in lines] == [
            (ROLE, "anchoredConstraint", step.OUTCOME_ADDED), (ROLE, "earlierForm", step.OUTCOME_NARROWED),
            (OTHER_ROLE, "anchoredConstraint", step.OUTCOME_ADDED)]
        table.update_item = original_update
        repeat = _run(table, tmp_path / "repeat")
        assert [(line["role"], line["outcome"]) for line in _report(repeat)] == [
            (OTHER_ROLE, step.OUTCOME_ALREADY_ANCHORED), (OTHER_ROLE, step.OUTCOME_NARROWED)]

    def test_the_report_is_created_before_the_first_read(self, tmp_path):
        table = _Table([])

        def connection_lost(**kwargs):
            raise EndpointConnectionError(endpoint_url="https://dynamodb.example")

        table.query = connection_lost
        output = tmp_path / "new" / "reports"
        with pytest.raises(EndpointConnectionError):
            step.run_archive_route_constraints(table, "constraints", True, str(output), now=NOW)
        assert [path.name for path in output.iterdir()] == [
            pathlib.Path(step.report_path(str(output), True, NOW)).name]


def _template_anchored():
    return next(c for c in _template("database-user.json") if c["name"] == f"{ROLE}-api-routes-delete-archive")


def _written_id(role=ROLE):
    return f"{step.anchored_constraint_id(role)}#group#{role}"


def _migrated_with(first, tmp_path):
    """A role the step moved while its items named only `first`; returns the table after that run."""
    table = _Table(_stored_items([_api("first", [], [_route("contains", first)])]))
    _run(table, tmp_path / "first")
    assert json.loads(table.items[_written_id()]["criteriaOr"]["S"]) == [_route("ends_with", f"/{first}")]
    return table


def _gains(table, name, word):
    """The role gains an item of the pre-v2.7 form naming `word` (an earlier template re-imported, or by hand)."""
    for item in _stored_items([_api(name, [], [_route("contains", word)])]):
        table.items[item["constraintId"]["S"]] = item
    table.writes = []


def _edit_written(table, attribute, edit):
    item = table.items[_written_id()]
    item[attribute] = {"S": json.dumps(edit(json.loads(item[attribute]["S"])))}


WORD_ORDERS = [("archiveAsset", "archiveFile"), ("archiveFile", "archiveAsset")]


@pytest.mark.unit
class TestARunAfterTheRoleGainsTheOtherWord:
    """The step moved a role whose items named one archive word; later the role gains an item of the earlier
    form naming the other word, and the step runs again. The role keeps every archive route it held."""

    @pytest.mark.parametrize("first, second", WORD_ORDERS, ids=["asset-then-file", "file-then-asset"])
    def test_the_earlier_runs_constraint_gains_the_route(self, tmp_path, enforcer_for, first, second):
        table = _migrated_with(first, tmp_path)
        _gains(table, "second", second)
        result = _run(table, tmp_path / "second", now=NOW.replace(hour=13))
        migrated = enforcer_for(table.stored())
        for word in step.ARCHIVE_WORDS:
            assert migrated.enforce(_api_obj(_asset_path("a1", word)), "DELETE") is True, word
        decided = _decisions(migrated)
        assert decided == _decisions(enforcer_for(_stored_items([_template_anchored()])))
        assert [(line["kind"], line["outcome"]) for line in _report(result)] == [
            ("anchoredConstraint", step.OUTCOME_EXTENDED), ("earlierForm", step.OUTCOME_REMOVED)]
        assert _report(result)[0]["suffixes"] == [f"/{second}"]
        assert step.exit_status(result) == 0
        anchored = [i for i in table.stored() if i["name"]["S"] == f"{ROLE}-api-routes-delete-archive"]
        assert [i["constraintId"]["S"] for i in anchored] == [_written_id()]
        assert json.loads(anchored[0]["criteriaOr"]["S"]) == _template_anchored()["criteriaOr"]
        assert anchored[0]["description"]["S"] == _template_anchored()["description"]
        assert anchored[0]["dateModified"]["S"] == NOW.replace(hour=13).isoformat()

    def test_a_dry_run_names_the_extension_and_writes_nothing(self, tmp_path):
        table = _migrated_with("archiveAsset", tmp_path)
        _gains(table, "second", "archiveFile")
        before = table.stored()
        result = _run(table, tmp_path / "dry", dry_run=True)
        assert table.writes == []
        assert table.stored() == before
        assert [(line["kind"], line["outcome"], line.get("constraintId")) for line in _report(result)] == [
            ("anchoredConstraint", step.OUTCOME_WOULD_EXTEND, _written_id()),
            ("earlierForm", step.OUTCOME_WOULD_REMOVE, "second#group#r")]

    def test_a_repeat_after_the_extension_writes_nothing(self, tmp_path):
        table = _migrated_with("archiveAsset", tmp_path)
        _gains(table, "second", "archiveFile")
        _run(table, tmp_path / "second")
        after = table.stored()
        table.writes = []
        repeat = _run(table, tmp_path / "repeat", now=NOW.replace(hour=14))
        assert table.writes == []
        assert table.stored() == after
        assert _report(repeat) == []

    def test_a_description_an_administrator_wrote_is_kept(self, tmp_path):
        table = _migrated_with("archiveAsset", tmp_path)
        table.items[_written_id()]["description"] = {"S": "our own words"}
        _gains(table, "second", "archiveFile")
        _run(table, tmp_path / "second")
        written = table.items[_written_id()]
        assert written["description"]["S"] == "our own words"
        assert json.loads(written["criteriaOr"]["S"]) == _template_anchored()["criteriaOr"]

    @pytest.mark.parametrize("attribute, edit", [
        ("userPermissions", lambda entries: entries + [
            {"userId": "someone", "id": "u", "permission": "DELETE", "permissionType": "allow"}]),
        ("groupPermissions", lambda entries: entries + [
            {"groupId": ROLE, "id": "g", "permission": "GET", "permissionType": "allow"}]),
        ("groupPermissions", lambda entries: [dict(entry, permissionType="deny") for entry in entries]),
        ("criteriaOr", lambda criteria: criteria + [_route("ends_with", "/unarchiveAsset")]),
    ], ids=["a-user-added", "another-action-added", "made-a-deny", "another-route-added"])
    def test_an_edited_constraint_from_an_earlier_run_leaves_the_role_for_review(
            self, tmp_path, enforcer_for, attribute, edit):
        table = _migrated_with("archiveAsset", tmp_path)
        _edit_written(table, attribute, edit)
        _gains(table, "second", "archiveFile")
        before = table.stored()
        result = _run(table, tmp_path / "second")
        assert enforcer_for(table.stored()).enforce(_api_obj(_asset_path("a1", "archiveFile")), "DELETE") is True
        assert table.writes == []
        assert table.stored() == before
        lines = _report(result)
        assert [(line["name"], line["outcome"]) for line in lines] == [("second", step.OUTCOME_REVIEW)]
        assert "earlier run" in lines[0]["reason"]

    def test_an_anchored_item_stored_after_the_read_leaves_the_role_as_it_is(self, tmp_path, enforcer_for):
        """Another run stored an anchored item under the step's id between this run's read and its write."""
        table = _Table(_stored_items([_api("words", [], [_route("contains", w) for w in step.ARCHIVE_WORDS])]))
        original_put = table.put_item

        def stored_meanwhile(**kwargs):
            table.items[_written_id()] = step.build_anchored_item(ROLE, ["archiveAsset"], NOW.isoformat())
            return original_put(**kwargs)

        table.put_item = stored_meanwhile
        result = _run(table, tmp_path)
        assert enforcer_for(table.stored()).enforce(_api_obj(_asset_path("a1", "archiveFile")), "DELETE") is True
        assert "words#group#r" in table.items
        assert [(line["kind"], line["outcome"]) for line in _report(result)] == [
            ("anchoredConstraint", step.OUTCOME_CHANGED), ("earlierForm", step.OUTCOME_NOT_CHANGED)]
        assert step.exit_status(result) == 1

    def test_a_constraint_edited_between_the_read_and_the_extension_is_left_as_it_is(self, tmp_path, enforcer_for):
        table = _migrated_with("archiveAsset", tmp_path)
        _gains(table, "second", "archiveFile")
        original_update = table.update_item

        def edited_meanwhile(**kwargs):
            if kwargs["Key"]["constraintId"]["S"] == _written_id():
                _edit_written(table, "userPermissions", lambda entries: entries + [
                    {"userId": "someone", "id": "u", "permission": "DELETE", "permissionType": "allow"}])
            return original_update(**kwargs)

        table.update_item = edited_meanwhile
        result = _run(table, tmp_path / "second")
        assert enforcer_for(table.stored()).enforce(_api_obj(_asset_path("a1", "archiveFile")), "DELETE") is True
        assert "second#group#r" in table.items
        assert json.loads(table.items[_written_id()]["criteriaOr"]["S"]) == [_route("ends_with", "/archiveAsset")]
        assert [(line["kind"], line["outcome"]) for line in _report(result)] == [
            ("anchoredConstraint", step.OUTCOME_CHANGED), ("earlierForm", step.OUTCOME_NOT_CHANGED)]
        assert step.exit_status(result) == 1


def _narrower_anchored(name="ops-archive"):
    """The anchored archive constraint for the role with one more criteriaAnd, scoping it to one database."""
    return _api(name, [_route("starts_with", "/database/"), _route("contains", "/assets/"),
                       _route("starts_with", f"/database/{DB}/")],
                [_route("ends_with", "/archiveAsset"), _route("ends_with", "/archiveFile")])


def _role_and_user_grant(name):
    """One constraint granting DELETE to the role and to a user, with a word in criteriaOr."""
    constraint = _api(name, [], [_route("contains", "archiveAsset")])
    constraint["userPermissions"] = [
        {"userId": "someone", "id": f"{name}-u", "permission": "DELETE", "permissionType": "allow"}]
    return constraint


# Shapes the step reports and does not change: (case id, constraints)
REVIEW_CASES = [
    ("words-in-criteria-and", [_api("c", [_route("contains", "archiveAsset")], [])]),
    ("words-with-another-action",
     [_api("c", [], [_route("contains", "archiveAsset")], permissions=[("DELETE", "allow"), ("GET", "allow")])]),
    ("words-with-a-deny", [_api("c", [], [_route("contains", "archiveFile")],
                                permissions=[("DELETE", "allow"), ("PUT", "deny")])]),
    ("words-in-a-list", [_api("c", [], [_route("contains", ["archiveAsset", "archiveFile"])])]),
    ("words-with-slash", [_api("c", [], [_route("contains", "/archiveAsset")])]),
    ("user-level-grant", [_api("c", [], [_route("contains", "archiveAsset")], user="someone")]),
    ("another-bare-word", [_api("c", [], [_route("contains", "deleteAsset")], permissions=[("DELETE", "allow")])]),
    ("bare-ends-with", [_api("c", [], [_route("ends_with", "Asset")])]),
    ("words-and-another-bare-word",
     [_api("c", [], [_route("contains", "archiveAsset"), _route("contains", "metadata")])]),
    ("words-next-to-criteria-and",
     [_api("c", [_route("starts_with", f"/database/{DB}/")], [_route("contains", "archiveAsset")])]),
    ("words-for-a-role-and-a-user", [_role_and_user_grant("c")]),
    ("delete-contains-one-segment", [_api("c", [], [_route("contains", "/comments")])]),
]


@pytest.mark.unit
class TestShapesTheStepDoesNotDecide:

    @pytest.mark.parametrize("case, constraints", REVIEW_CASES, ids=[case for case, _ in REVIEW_CASES])
    def test_the_item_is_reported_and_left_unchanged(self, tmp_path, case, constraints):
        table = _Table(_stored_items(constraints))
        before = table.stored()
        result = _run(table, tmp_path)
        assert table.writes == []
        assert table.stored() == before
        lines = _report(result)
        assert lines and all(line["outcome"] == step.OUTCOME_REVIEW and line["reason"] for line in lines)
        assert step.exit_status(result) == 0

    def test_an_unreadable_item_is_reported(self, tmp_path):
        items = _stored_items([_api("c", [], [_route("contains", "archiveAsset")])])
        items[0]["criteriaOr"] = {"S": "not json"}
        table = _Table(items)
        result = _run(table, tmp_path)
        assert table.writes == []
        assert [line["outcome"] for line in _report(result)] == [step.OUTCOME_UNREADABLE]

    @pytest.mark.parametrize("value", [{"a": 1}, ["/archiveAsset", 1]], ids=["object", "list-with-a-number"])
    def test_an_anchored_form_value_that_is_not_text_is_unreadable_and_the_rest_is_decided(self, tmp_path, value):
        odd = _api("odd", [_route("starts_with", "/database/"), _route("contains", "/assets/")],
                   [_route("ends_with", value)])
        table = _Table(_stored_items([odd] + _pre_v27_database_user(OTHER_ROLE)))
        result = _run(table, tmp_path)
        assert [(line.get("role"), line["kind"], line["outcome"]) for line in _report(result)] == [
            (OTHER_ROLE, "anchoredConstraint", step.OUTCOME_ADDED),
            (OTHER_ROLE, "earlierForm", step.OUTCOME_NARROWED),
            (ROLE, "unreadable", step.OUTCOME_UNREADABLE)]
        assert "odd#group#r" in table.items
        assert step.exit_status(result) == 0

    def test_a_deny_with_a_word_is_not_reported(self, tmp_path):
        table = _Table(_stored_items([_api("d", [], [_route("contains", "archiveAsset")],
                                           permissions=[("DELETE", "deny")])]))
        result = _run(table, tmp_path)
        assert table.writes == []
        assert _report(result) == []

    @pytest.mark.parametrize("template_name", shipped_constraints.template_names())
    def test_a_role_imported_from_a_v27_template_is_left_alone(self, tmp_path, template_name):
        table = _Table(_stored_items(_template(template_name)))
        result = _run(table, tmp_path)
        assert table.writes == []
        assert _report(result) == []

    @pytest.mark.parametrize("role", ["admin", "basicReadOnly"])
    def test_the_seeded_roles_are_left_alone(self, tmp_path, role):
        seeded = [dict(c, identifier=c["constraintId"]) for c in shipped_constraints.seeded_constraints(role)]
        table = _Table(_stored_items(seeded))
        result = _run(table, tmp_path)
        assert table.writes == []
        assert _report(result) == []
