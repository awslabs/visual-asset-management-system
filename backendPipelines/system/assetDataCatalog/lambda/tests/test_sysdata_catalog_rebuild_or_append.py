#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The rebuild-or-append rule (spec 7.5, AD-02; R25)."""

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

RECORD = {"location": "catalog/tables/t/aaaaaaaaaaaa/", "partCount": 3}


def decide(change, record=RECORD, supported=True):
    base = {"replaced": 0, "removed": 0, "new": 0, "column_change": None}
    base.update(change)
    return load_local("appendTables").decide_table_path(record, base, supported)


@pytest.mark.parametrize("change,expected", [
    ({"replaced": 1, "new": 1}, "rebuild"),
    ({"removed": 1}, "rebuild"),
    ({"column_change": "incompatible", "new": 1}, "rebuild"),
    ({"column_change": "additive", "new": 2}, "append"),
    ({"column_change": "additive", "new": 0}, "append"),
    ({"new": 3}, "rebuild"),
    ({"new": 2}, "append"),
])
def test_each_rule(change, expected):
    assert decide(change) == expected


def test_a_first_build_is_a_rebuild():
    assert decide({"new": 1}, record=None) == "rebuild"
    assert decide({"new": 1}, record={"partCount": 0}) == "rebuild"


def test_the_listed_part_count_wins_over_the_record():
    assert decide({"new": 2, "existing": 2}) == "rebuild"
    assert decide({"new": 2, "existing": 5}) == "append"


@pytest.mark.parametrize("change", [{"new": 1}, {"column_change": "additive"}, {"replaced": 1}])
def test_without_conditional_copy_every_case_rebuilds(change):
    assert decide(change, supported=False) == "rebuild"
