# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P6b round 5: SQL-text goldens for the review findings H1, H2, M1 and L1.

These tests pin the text the compiler writes. They cannot show that Athena accepts it: engine acceptance is verified
only by the live probes of ``s0d_group_by_forms.py`` (GB5-*, DEC-13), which are run by hand against an Athena
engine v3 workgroup. Do not read a green run here as a statement about the engine."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogGlueTypes import parse_hive_type
from models.addon.assetDataCatalog import DataCatalogDecimalLiteralModel, parse_query_body

from .dataCatalogDslStrategies import ASSET_SCOPE, T

pytestmark = pytest.mark.unit

COUNT = {"kind": "aggregate", "fn": "count", "as": "n"}


def compile_text(select, group_by, order_by=None):
    body = {"table": "t", "mode": "aggregate", "select": select, "groupBy": group_by}
    if order_by:
        body["orderBy"] = order_by
    request, _ = parse_query_body(json.dumps(body))
    chunk = cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=0).chunks[0]
    return chunk.query_string, chunk.parameters


def group_clause(text):
    return text.split(" GROUP BY ", 1)[1].split(" ORDER BY ", 1)[0].split(" LIMIT ", 1)[0]


def dec(text):
    return DataCatalogDecimalLiteralModel(kind="decimal", value=text)


# H1: a string column in ORDER BY must match its GROUP BY expression ---------------------------------------------

@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_h1_a_string_group_column_is_ordered_by_the_same_expression_it_is_grouped_by(direction):
    text, _ = compile_text([{"kind": "column", "ref": {"column": "s"}}, COUNT], [{"column": "s"}],
                           [{"ref": {"column": "s"}, "direction": direction}])
    assert group_clause(text) == '"s"'
    assert f'ORDER BY "s" {direction.upper()}, ' in text


def test_h1_a_wrapped_column_is_never_grouped_by_position():
    for column in ("s", "i"):
        text, _ = compile_text([{"kind": "column", "ref": {"column": column}}, COUNT], [{"column": column}])
        assert group_clause(text) == f'"{column}"'


# M1: two long strings that share their first 2,048 characters stay two groups ----------------------------------

def test_m1_a_long_string_is_grouped_by_the_column_and_not_by_its_2048_character_projection():
    text, parameters = compile_text([{"kind": "column", "ref": {"column": "s"}}, COUNT], [{"column": "s"}])
    assert text.startswith('SELECT substr("s", 1, 2048) AS "c0"')  # the projection is truncated
    assert group_clause(text) == '"s"' and parameters == ()  # the grouping is not


# H2: a map key selected twice has two parameters, so both positions are grouped ---------------------------------

def test_h2_a_map_key_selected_twice_is_grouped_by_both_positions():
    key = {"column": "m", "mapKey": "k"}
    select = [{"kind": "column", "ref": key}, {"kind": "column", "ref": key, "as": "again"}, COUNT]
    text, parameters = compile_text(select, [key])
    assert group_clause(text) == "1, 2" and parameters == ("'k'", "'k'")


def test_h2_every_position_of_each_grouped_key_is_listed_in_group_by_order():
    key, other = {"column": "m", "mapKey": "k"}, {"column": "m", "mapKey": "j"}
    select = [{"kind": "column", "ref": key}, {"kind": "column", "ref": other},
              {"kind": "column", "ref": key, "as": "second"}, {"kind": "column", "ref": key, "as": "third"}, COUNT]
    text, parameters = compile_text(select, [other, key])
    assert group_clause(text) == "2, 1, 3, 4" and parameters == ("'k'", "'j'", "'k'", "'k'")


def test_h2_ordering_by_a_twice_selected_map_key_uses_the_first_alias():
    key = {"column": "m", "mapKey": "k"}
    select = [COUNT, {"kind": "column", "ref": key}, {"kind": "column", "ref": key, "as": "again"}]
    text, _ = compile_text(select, [key], [{"ref": key, "direction": "asc"}])
    assert group_clause(text) == "2, 3" and ' ORDER BY "c1" ASC, ' in text


# L1: DECIMAL '0' is decimal(1,0), so decimal(38,38) cannot be compared with it ---------------------------------

@pytest.mark.parametrize("literal", ["0", "-0", "00", 0, -0])
def test_l1_zero_is_refused_against_decimal_38_38(literal):
    hive = parse_hive_type("decimal(38,38)")
    value = dec(literal) if isinstance(literal, str) else literal
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.render_literal(value, hive)


@pytest.mark.parametrize("literal", ["0.1", "0.0", "-0.5", "0." + "1" * 38])
def test_l1_a_pure_fraction_still_fits_decimal_38_38(literal):
    assert cq.render_literal(dec(literal), parse_hive_type("decimal(38,38)")) == f"DECIMAL '{dec(literal).value}'"


@pytest.mark.parametrize("hive_text", ["decimal(38,37)", "decimal(37,37)", "decimal(10,2)", "decimal(38,0)"])
def test_l1_zero_against_other_columns(hive_text):
    assert cq.render_literal(dec("0"), parse_hive_type(hive_text)) == "DECIMAL '0'"
