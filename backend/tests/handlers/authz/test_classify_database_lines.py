# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""CasbinEnforcer.classify: FULL, NONE or PARTIAL per database from the caller's asset policy lines."""

from unittest.mock import patch

import pytest

import backend.backend.handlers.authz as authz_module
from backend.tests.handlers.authz import shipped_constraints
from backend.tests.handlers.authz.search_authz_harness import (
    ALLOW_ALL, CLAIMS, ROLE, constraint, crit, policies,
)


def classify(constraints, ids, act="GET", object_type="asset"):
    with policies(constraints, (ROLE,)):
        return authz_module.CasbinEnforcer(CLAIMS).classify(object_type, act, ids)


@pytest.mark.unit
class TestClassifyDatabaseLines:
    def test_allow_all_is_full(self):
        assert classify([ALLOW_ALL], ["db1", "db2"]) == {"db1": "FULL", "db2": "FULL"}

    def test_one_database_equals(self):
        c = constraint("c", [crit("databaseId", "equals", "db1(#deleted)?")])
        assert classify([c], ["db1", "db2"]) == {"db1": "FULL", "db2": "NONE"}

    def test_a_rule_that_does_not_allow_the_archived_form_is_partial(self):
        c = constraint("c", [crit("databaseId", "equals", "db1")])
        assert classify([c], ["db1", "db2"]) == {"db1": "PARTIAL", "db2": "NONE"}

    def test_an_id_holding_a_hash_is_partial(self):
        assert classify([ALLOW_ALL], ["db1#deleted", "a#b"]) == {"db1#deleted": "PARTIAL", "a#b": "PARTIAL"}

    def test_an_object_type_without_a_database_field_is_never_full(self):
        c = constraint("c", [crit("databaseId", "equals", "db1")], object_type="tag")
        assert classify([c], ["db1", "db2"], object_type="tag") == {"db1": "PARTIAL", "db2": "PARTIAL"}

    def test_ids_are_evaluated_verbatim(self):
        c = constraint("c", [crit("databaseId", "equals", "db1(#deleted)?")])
        assert classify([c], ["DB1", "db1\n"]) == {"DB1": "NONE", "db1\n": "NONE"}

    def test_criteria_or_over_databases(self):
        c = constraint("c", criteria_or=[crit("databaseId", "equals", "db1(#deleted)?"),
                                         crit("databaseId", "equals", "db2(#deleted)?")])
        assert classify([c], ["db1", "db2", "db3"]) == {"db1": "FULL", "db2": "FULL", "db3": "NONE"}

    def test_tag_rule_role_is_partial_in_its_database(self):
        c = constraint("c", [crit("databaseId", "equals", "db1"), crit("tags", "contains", "red")])
        assert classify([c], ["db1", "db2"]) == {"db1": "PARTIAL", "db2": "NONE"}

    def test_a_non_regex_tag_rule_is_partial_in_its_database(self):
        c = constraint("c", [crit("databaseId", "equals", "db1"), crit("tags", "is_one_of", "red")])
        assert classify([c], ["db1", "db2"]) == {"db1": "PARTIAL", "db2": "NONE"}

    def test_deny_on_tags_is_partial(self):
        deny = constraint("d", [crit("tags", "contains", "red")], effect="deny")
        assert classify([ALLOW_ALL, deny], ["db1", "db2"]) == {"db1": "PARTIAL", "db2": "PARTIAL"}

    def test_deny_on_database_is_none_there(self):
        deny = constraint("d", [crit("databaseId", "equals", "db1")], effect="deny")
        assert classify([ALLOW_ALL, deny], ["db1", "db2"]) == {"db1": "NONE", "db2": "FULL"}

    def test_only_a_database_object_constraint_is_none(self):
        c = constraint("c", [crit("databaseId", "equals", "db1")], object_type="database")
        assert classify([c], ["db1"]) == {"db1": "NONE"}
        assert authz_module.classify_database_lines([], ["db1"]) == {"db1": "NONE"}

    def test_lines_none_is_partial(self):
        with policies([ALLOW_ALL], (ROLE,)), patch.object(
            authz_module.CasbinEnforcer, "effective_object_policies", return_value=None
        ):
            assert authz_module.CasbinEnforcer(CLAIMS).classify("asset", "GET", ["a", "b"]) == {
                "a": "PARTIAL", "b": "PARTIAL"}

    def test_no_service_object_is_partial_and_agrees_with_policy_unavailable(self):
        with policies([ALLOW_ALL], (ROLE,)):
            enforcer = authz_module.CasbinEnforcer(CLAIMS)
            enforcer.service_object = None
            with patch.object(authz_module.CasbinEnforcer, "effective_object_policies") as lines:
                assert enforcer.classify("asset", "GET", ["a", "b"]) == {"a": "PARTIAL", "b": "PARTIAL"}
            lines.assert_not_called()
            assert enforcer.policy_unavailable() is True

    @pytest.mark.parametrize("operator, value", [("equals", "(unclosed"), ("contains", "(unclosed"),
                                                 ("no_such_operator", "db1")])
    def test_a_line_that_raises_is_partial(self, operator, value):
        lines = [{"effect": "allow", "criteriaAnd": [crit("databaseId", operator, value)], "criteriaOr": []}]
        assert authz_module.classify_database_lines(lines, ["db1"]) == {"db1": "PARTIAL"}

    def test_a_tag_rule_with_a_regex_operator_never_makes_a_database_full(self):
        c = constraint("c", [crit("databaseId", "equals", "db1"), crit("tags", "contains", "red")])
        assert classify([c], ["db1"]) == {"db1": "PARTIAL"}

    def test_a_raising_value_in_a_list_is_not_skipped_by_a_matching_one(self):
        lines = [{"effect": "allow", "criteriaAnd": [crit("databaseId", "is_one_of", ["db1", "(x"])],
                  "criteriaOr": []}]
        assert authz_module.classify_database_lines(lines, ["db1"]) == {"db1": "FULL"}
        lines = [{"effect": "allow", "criteriaAnd": [crit("databaseId", "equals", ["db1", "(x"])],
                  "criteriaOr": []}]
        assert authz_module.classify_database_lines(lines, ["db1"]) == {"db1": "PARTIAL"}

    @pytest.mark.parametrize("name", shipped_constraints.template_names())
    def test_shipped_templates_are_never_wrongly_full(self, name):
        values = {"DATABASE_ID": "db-a", "TAG_VALUE": "secret"}
        constraints = shipped_constraints.template_constraints(name, "tpl", values)
        with policies(constraints, ("tpl",)):
            classes = authz_module.CasbinEnforcer(CLAIMS).classify("asset", "GET", ["db-a", "db-b"])
        assert classes["db-b"] == "NONE" or name == "global-readonly.json", (name, classes)
        assert set(classes.values()) <= {"FULL", "NONE", "PARTIAL"}

    def test_at_least_one_shipped_template_gives_full(self):
        values = {"DATABASE_ID": "db-a", "TAG_VALUE": "secret"}
        found = False
        for name in shipped_constraints.template_names():
            constraints = shipped_constraints.template_constraints(name, "tpl", values)
            with policies(constraints, ("tpl",)):
                found |= authz_module.CasbinEnforcer(CLAIMS).classify("asset", "GET", ["db-a"])["db-a"] == "FULL"
        assert found


@pytest.mark.unit
def test_a_database_rule_that_denies_the_stored_archived_form_is_not_full():
    c = constraint("c", [crit("databaseId", "equals", "db1")])
    with policies([c], (ROLE,)):
        e = authz_module.CasbinEnforcer(CLAIMS)
        archived_allowed = e.enforce({"object__type": "asset", "databaseId": "db1#deleted"}, "GET")
        assert e.classify("asset", "GET", ["db1"])["db1"] != "FULL" or archived_allowed


@pytest.mark.unit
def test_archived_assets_are_not_covered_by_full():
    """Archived assets are enforced on '<db>#deleted' (searchAuthzFilter module docstring). FULL for db1 on
    'databaseId equals db1' is therefore not 'every asset of db1'. FULL needs the stored form allowed too, so this is PARTIAL."""
    c = constraint("c", [crit("databaseId", "equals", "db1")])
    with policies([c], (ROLE,)):
        e = authz_module.CasbinEnforcer(CLAIMS)
        assert e.classify("asset", "GET", ["db1"]) == {"db1": "PARTIAL"}
        assert e.enforce({"object__type": "asset", "databaseId": "db1", "assetName": "a"}, "GET")
        assert not e.enforce({"object__type": "asset", "databaseId": "db1#deleted", "assetName": "a"}, "GET")


@pytest.mark.unit
def test_an_archived_id_passed_to_classify_is_not_called_full_when_enforce_denies():
    """enforce() on '<db>#deleted' first requires the live form '<db>', so classify of such an id must not
    be decided on the stored form alone. """
    c = constraint("c", [], [crit("databaseId", "does_not_contain", "db1\\Z")])
    with policies([c], (ROLE,)):
        e = authz_module.CasbinEnforcer(CLAIMS)
        denied = not e.enforce({"object__type": "asset", "databaseId": "db1#deleted", "assetName": "a"}, "GET")
        assert denied and e.classify("asset", "GET", ["db1#deleted"])["db1#deleted"] != "FULL"
