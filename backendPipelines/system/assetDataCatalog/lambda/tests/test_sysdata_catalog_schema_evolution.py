#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Schema evolution of a table's columns (spec 5.4, D-04)."""

import pytest

from sysdata_catalog_harness import load_local

evolution = load_local("schemaEvolution")

pytestmark = pytest.mark.unit


def table(columns, fmt="parquet"):
    return {"format": fmt, "columns": [{"name": name, "type": kind} for name, kind in columns]}


def test_identical_columns_are_unchanged():
    columns = [("a", "int"), ("b", "string")]
    assert evolution.classify_column_change(table(columns), table(columns)) == "unchanged"


def test_description_and_nullable_are_ignored():
    old = table([("a", "int")])
    new = {"format": "parquet", "columns": [{"name": "a", "type": "int", "nullable": False, "description": "x"}]}
    assert evolution.classify_column_change(old, new) == "unchanged"


def test_a_new_column_is_additive():
    assert evolution.classify_column_change(table([("a", "int")]), table([("a", "int"), ("b", "string")])) \
        == "additive"


@pytest.mark.parametrize("old,new", [("int", "bigint"), ("float", "double")])
def test_lossless_widening_is_additive(old, new):
    assert evolution.classify_column_change(table([("a", old)]), table([("a", new)])) == "additive"


@pytest.mark.parametrize("old,new", [("bigint", "int"), ("double", "float"), ("int", "string"),
                                     ("string", "int"), ("smallint", "int"), ("int", "double")])
def test_narrowing_and_type_changes_are_incompatible(old, new):
    assert evolution.classify_column_change(table([("a", old)]), table([("a", new)])) == "incompatible"


def test_a_removed_column_is_incompatible():
    assert evolution.classify_column_change(table([("a", "int"), ("b", "int")]), table([("a", "int")])) \
        == "incompatible"


def test_a_csv_reorder_is_incompatible_and_a_parquet_reorder_is_not():
    old, new = [("a", "int"), ("b", "int")], [("b", "int"), ("a", "int")]
    assert evolution.classify_column_change(table(old, "csv"), table(new, "csv")) == "incompatible"
    assert evolution.classify_column_change(table(old), table(new)) == "additive"


def test_a_csv_column_added_in_the_middle_is_incompatible_and_at_the_end_additive():
    old = [("a", "int"), ("b", "int")]
    assert evolution.classify_column_change(table(old, "csv"), table(old + [("c", "int")], "csv")) == "additive"
    assert evolution.classify_column_change(table(old, "csv"), table([("a", "int"), ("c", "int"), ("b", "int")],
                                                                      "csv")) == "incompatible"


def test_a_format_change_is_incompatible():
    assert evolution.classify_column_change(table([("a", "int")], "csv"), table([("a", "int")], "parquet")) \
        == "incompatible"


def test_names_compare_in_lower_case():
    assert evolution.classify_column_change(table([("A", "int")]), table([("a", "int")])) == "unchanged"
