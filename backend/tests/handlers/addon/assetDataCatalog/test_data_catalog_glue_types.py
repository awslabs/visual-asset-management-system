# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Hive type parser of the Asset Data Catalog (spec 5.2, 8.3 C2)."""

import ast
from pathlib import Path

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogGlueTypes as glue
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogGlueTypes import (
    HiveTypeError, MAX_NESTING_DEPTH, parse_hive_type, try_parse_hive_type)

pytestmark = pytest.mark.unit

SCALARS = ["boolean", "tinyint", "smallint", "int", "bigint", "float", "double", "string", "binary", "date",
           "timestamp"]


@pytest.mark.parametrize("text", SCALARS)
def test_scalars_parse_with_depth_zero(text):
    parsed = parse_hive_type(text)
    assert (parsed.kind, parsed.depth, parsed.children) == (text, 0, ())


def test_decimal_bounds():
    assert parse_hive_type("decimal(38,10)").params == (38, 10)
    assert parse_hive_type("decimal(1,0)").params == (1, 0)
    assert parse_hive_type("decimal(10,10)").depth == 0
    for bad in ("decimal(0,1)", "decimal(100,1)", "decimal(39,1)", "decimal(5,6)", "decimal(5)", "decimal(5,)",
                "decimal(a,b)", "decimal(05,1)"):
        with pytest.raises(HiveTypeError):
            parse_hive_type(bad)


def test_depth_four_passes_and_five_fails():
    assert parse_hive_type("array<array<array<array<int>>>>").depth == 4 == MAX_NESTING_DEPTH
    with pytest.raises(HiveTypeError):
        parse_hive_type("array<array<array<array<array<int>>>>>")


def test_a_very_long_run_of_openers_fails_without_recursing_past_the_limit():
    with pytest.raises(HiveTypeError):
        parse_hive_type("array<" * 400 + "int" + ">" * 400)


def test_struct_and_map():
    parsed = parse_hive_type("struct<a:int,b:map<string,array<double>>>")
    assert parsed.kind == "struct"
    assert parsed.depth == 3
    assert parsed.field_names == ("a", "b")
    assert [child.kind for child in parsed.children] == ["int", "map"]
    assert parse_hive_type("map<string,double>").depth == 1


@pytest.mark.parametrize("text", [
    "array<>", "map<string>", "struct<a int>", "int>", "varchar(10)", "", "Int", " int", "int ", "array<int",
    "array<int>>", "map<array<int>,int>", "struct<>", "struct<A:int>", "struct<a:int,a:int>",
    "struct<a:int, b:int>", "array<int>x", "list<int>", "x" * 2049,
])
def test_malformed_types_raise(text):
    with pytest.raises(HiveTypeError):
        parse_hive_type(text)
    assert try_parse_hive_type(text) is None


def test_the_message_does_not_echo_the_text():
    with pytest.raises(HiveTypeError) as caught:
        parse_hive_type("secret_type_9")
    assert "secret_type_9" not in str(caught.value)


def test_non_string_input_raises():
    with pytest.raises(HiveTypeError):
        parse_hive_type(None)  # type: ignore[arg-type]


def test_the_module_is_standard_library_only():
    tree = ast.parse(Path(glue.__file__).read_text(encoding="utf-8"))
    stdlib = {"re", "dataclasses", "typing"}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= stdlib
