# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""P6b round 3: the decimal literal is bounded by the column type, a group by a parameterised map key is refused until a
form is verified live (S0d), a rejected scalar literal reads clearly, and C13 compares canonical text."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogGlueTypes import parse_hive_type
from models.addon.assetDataCatalog import (
    DataCatalogDecimalLiteralModel, DataCatalogQueryBodyError, SCALAR_LITERAL_MESSAGE, parse_query_body)

from .dataCatalogDslStrategies import ASSET_SCOPE, T, make_request

pytestmark = pytest.mark.unit


def dec(text):
    return DataCatalogDecimalLiteralModel(kind="decimal", value=text)


def run(where, **extra):
    body = {"table": "t", "select": [{"kind": "column", "ref": {"column": "i"}}], "where": where, **extra}
    try:
        request, _ = parse_query_body(json.dumps(body))
    except DataCatalogQueryBodyError as exc:
        return "model", str(exc)
    try:
        return "ok", cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=0)
    except cq.DataCatalogQueryInvalid as exc:
        return "400", str(exc)
    except cq.DataCatalogCompilerSelfCheckError as exc:
        return "selfcheck", str(exc)


def cmp(column, literal, op="eq", **ref):
    return {"kind": "cmp", "ref": {"column": column, **ref}, "op": op, "literal": literal}


# ---- decimal bound by the column's decimal(p,s) ----------------------------------------------------------------

BOUNDS = [
    # (precision, scale, literal text, accepted)   rule: max(p - s, whole) + max(s, fraction) <= 38
    (10, 2, "99999999.99", True), (10, 2, "-99999999.99", True), (10, 2, "1" * 36 + ".00", True),
    (10, 2, "1" * 37, False), (10, 2, "-" + "1" * 37, False), (10, 2, "1" * 38, False),
    (10, 2, "1.234", True), (10, 2, "1." + "1" * 30, True), (10, 2, "1." + "1" * 31, False),
    (38, 10, "1" * 28, True), (38, 10, "1" * 29, False), (38, 10, "1." + "1" * 10, True),
    (38, 10, "1." + "1" * 11, False), (38, 10, "-" + "1" * 28 + "." + "1" * 10, True),
    (38, 0, "1" * 38, True), (38, 0, "1.5", False), (38, 0, "0", True),
    (1, 0, "9", True), (1, 0, "1" * 38, True), (1, 0, "1" * 36 + ".11", True), (1, 0, "1" * 35 + ".111", True),
    (5, 5, "0.12345", True), (5, 5, "1", True), (5, 5, "1" * 33, True), (5, 5, "1" * 34, False),
    (5, 5, "0." + "1" * 34, True), (5, 5, "0." + "1" * 33, True), (5, 3, "1" * 2 + "." + "1" * 36, True),
    (38, 38, "1" * 2, False), (38, 38, "0." + "1" * 38, True), (38, 38, "1." + "1" * 37, False),
]


@pytest.mark.parametrize("precision,scale,text,accepted", BOUNDS)
def test_a_decimal_literal_is_bounded_by_the_column_type(precision, scale, text, accepted):
    hive = parse_hive_type(f"decimal({precision},{scale})")
    if accepted:
        rendered = cq.render_literal(dec(text), hive)
        assert rendered == f"DECIMAL '{dec(text).value}'"
    else:
        with pytest.raises(cq.DataCatalogQueryInvalid) as caught:
            cq.render_literal(dec(text), hive)
        assert text not in str(caught.value)


def test_the_38_digit_literal_against_decimal_10_2_is_a_clean_400():
    state, text = run(cmp("n", {"kind": "decimal", "value": "1" * 38}))
    assert state == "400" and "too wide" in text and "1" * 5 not in text


def test_an_integer_on_a_decimal_column_is_bounded_the_same_way():
    hive = parse_hive_type("decimal(10,2)")
    assert cq.render_literal(10 ** 35, hive) == "DECIMAL '1" + "0" * 35 + "'"  # 36 digits + scale 2 = 38
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.render_literal(10 ** 36, hive)
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.render_literal(10 ** 400, hive)
    assert cq.render_literal(-5, hive) == "DECIMAL '-5'"


def test_more_fractional_digits_than_the_scale_compare_exactly_when_the_common_type_fits():
    state, compiled = run(cmp("n", {"kind": "decimal", "value": "1.234"}))
    assert state == "ok" and compiled.chunks[0].parameters == ("DECIMAL '1.234'",)


@pytest.mark.parametrize("given,normal", [
    ("007.50", "7.50"), ("000123", "123"), ("0.5", "0.5"), ("00", "0"), ("-0", "0"), ("-0.00", "0.00"),
    ("-007.5", "-7.5"), ("-0.5", "-0.5"), ("10", "10"), ("0010.0100", "10.0100")])
def test_a_decimal_literal_is_normalised_by_the_model(given, normal):
    assert dec(given).value == normal
    state, compiled = run(cmp("n", {"kind": "decimal", "value": given}))
    assert state == "ok" and compiled.chunks[0].parameters == (f"DECIMAL '{normal}'",)


def test_leading_zeros_do_not_count_towards_the_bound():
    assert run(cmp("n", {"kind": "decimal", "value": "0" * 60 + "123.45"}))[0] == "ok"
    assert run(cmp("n", {"kind": "decimal", "value": "0" * 5 + "1" * 36 + ".00"}))[0] == "ok"
    assert run(cmp("n", {"kind": "decimal", "value": "0" * 5 + "1" * 37}))[0] == "400"
    state, text = run(cmp("n", {"kind": "decimal", "value": "1.5 "}))
    assert state == "model" and text == "where.literal.value: invalid decimal"


# ---- a rejected scalar literal reads clearly (N4) ------------------------------------------------------------------

def test_the_39_digit_refusal_names_the_reason_and_no_union_member():
    state, text = run(cmp("n", {"kind": "decimal", "value": "1" * 39}))
    assert state == "model"
    assert text == "where.literal.value: a decimal has at most 38 digits"
    assert "1" * 10 not in text


@pytest.mark.parametrize("literal", [{"x": 1}, [1], {"kind": "nope", "value": "x"}, {"kind": "date"}, None])
def test_a_rejected_scalar_literal_gets_one_generic_message(literal):
    state, text = run(cmp("s", literal))
    assert state == "model"
    assert text.startswith("where.literal: ") or text.startswith("where.literal.")
    assert "value is not a valid" not in text and "str type expected" not in text
    assert text.count(";") == 0 or SCALAR_LITERAL_MESSAGE in text


def test_the_generic_message_has_the_literal_location():
    state, text = run(cmp("s", {"x": "secret-9"}))
    assert text == f"where.literal: {SCALAR_LITERAL_MESSAGE}"
    state, text = run({"kind": "in", "ref": {"column": "s"}, "literals": ["a", {"x": "secret-9"}]})
    assert text == f"where.literals.1: {SCALAR_LITERAL_MESSAGE}"
    state, text = run({"kind": "timeRange", "ref": {"column": "ts"}, "from": {"x": 1},
                       "to": {"kind": "date", "value": "2026-01-01"}})
    assert text.startswith("where.from: ")


@pytest.mark.parametrize("literal,reason", [
    ({"kind": "date", "value": "2026-02-30"}, "invalid date"),
    ({"kind": "timestamp", "value": "9999-12-31T23:59:59-05:00"}, "timestamp out of range"),
    ({"kind": "timestamp", "value": "2026-13-02T03:04:05Z"}, "invalid timestamp"),
])
def test_our_own_validator_reasons_survive(literal, reason):
    state, text = run(cmp("ts", literal))
    assert state == "model" and text == f"where.literal.value: {reason}"


def test_other_errors_keep_their_pydantic_text():
    state, text = run({"kind": "cmp", "ref": {"column": "i"}, "op": "zz", "literal": 1})
    assert state == "model" and text.startswith("where.op: ")


# ---- GROUP BY a parameterised map key is refused until S0d ---------------------------------------------------------

def aggregate(group_ref, project_ref=None):
    return dict(mode="aggregate", select=[{"kind": "column", "ref": project_ref or group_ref},
                                          {"kind": "aggregate", "fn": "count", "as": "n"}], groupBy=[group_ref])


def test_grouping_by_a_map_key_is_a_clean_400():
    state, text = run(None, **aggregate({"column": "m", "mapKey": "k"}))
    assert state == "400" and text == "groupBy.0: grouping by a map key is not supported yet"


def test_the_refusal_names_no_key_and_comes_with_no_statement():
    state, text = run(None, **aggregate({"column": "m", "mapKey": "secret-key-9"}))
    assert state == "400" and "secret-key-9" not in text


def test_grouping_by_plain_and_struct_columns_still_compiles():
    for ref in ({"column": "s"}, {"column": "i"}, {"column": "st", "field": ["f1", "f2"]}):
        assert run(None, **aggregate(ref))[0] == "ok"


def test_a_map_key_is_still_fine_in_the_select_list_where_and_order_by():
    state, compiled = run(cmp("m", "v", mapKey="k"), select=[{"kind": "column", "ref": {"column": "m", "mapKey": "k"}}],
                          orderBy=[{"ref": {"column": "m", "mapKey": "k"}, "direction": "asc"}])
    assert state == "ok" and len(compiled.chunks[0].parameters) == 4  # select, where key and literal, order


def test_the_verified_form_switch_is_one_isolated_name(monkeypatch):
    assert cq.GROUP_BY_MAP_KEY_FORM is None
    monkeypatch.setattr(cq, "GROUP_BY_MAP_KEY_FORM", "subquery")
    request = make_request(**aggregate({"column": "m", "mapKey": "k"}))
    with pytest.raises(cq.DataCatalogCompilerError, match="not implemented"):
        cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=0)


# ---- C13 compares canonical text (N1) ---------------------------------------------------------------------------------

CANONICAL = [
    ("int: leading zero", {"_render_int": lambda v, k: "0" + str(v)}, cmp("i", 5)),
    ("int: minus zero", {"_render_int": lambda v, k: "-0"}, cmp("i", 0)),
    ("int: plus sign", {"_render_int": lambda v, k: "+" + str(v)}, cmp("i", 5)),
    ("double: underscore", {"_render_double": lambda v: "DOUBLE '2_5'"}, cmp("d", 25)),
    ("double: leading space", {"_render_double": lambda v: "DOUBLE ' 2.5'"}, cmp("d", 2.5)),
    ("double: hex float", {"_render_double": lambda v: "DOUBLE '0x1.4p1'"}, cmp("d", 2.5)),
    ("double: exponent spelling", {"_render_double": lambda v: "DOUBLE '2.50'"}, cmp("d", 2.5)),
    ("decimal: stripped zeros", {"_render_decimal": lambda v, h: "DECIMAL '1.5'"},
     cmp("n", {"kind": "decimal", "value": "1.50"})),
    ("date: unpadded", {"_render_date": lambda v: "DATE '2026-1-2'"}, cmp("dt", {"kind": "date", "value": "2026-01-02"})),
    ("timestamp: unpadded", {"_render_timestamp": lambda v: "TIMESTAMP '2026-1-2 3:4:5.678'"},
     cmp("ts", {"kind": "timestamp", "value": "2026-01-02T03:04:05.678Z"})),
    ("timestamp: no milliseconds", {"_render_timestamp": lambda v: "TIMESTAMP '2026-01-02 03:04:05'"},
     cmp("ts", {"kind": "timestamp", "value": "2026-01-02T03:04:05Z"})),
]


@pytest.mark.parametrize("label,patches,where", CANONICAL, ids=[item[0] for item in CANONICAL])
def test_a_numerically_equal_but_non_canonical_parameter_is_refused(label, patches, where, monkeypatch):
    assert run(where)[0] == "ok"
    for name, replacement in patches.items():
        monkeypatch.setattr(cq, name, replacement)
    assert run(where)[0] in ("selfcheck", "400"), label
