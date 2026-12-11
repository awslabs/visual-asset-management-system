# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Round-2 regressions of the P6b review: the reviewer's own hostile corpus and renderer mutations, the calendar and
text edge cases that raised an unhandled exception, the scope that must fail closed, and the keys module."""

import json

import pytest
from hypothesis import given, settings, strategies as st

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogGlueTypes import parse_hive_type
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import claim_record_key, schema_hash
from models.addon.assetDataCatalog import (
    DataCatalogDateLiteralModel, DataCatalogDecimalLiteralModel, DataCatalogQueryBodyError,
    DataCatalogQueryResultsRequestModel, DataCatalogResolveRequestModel, DataCatalogTimestampLiteralModel,
    parse_query_body)

from .dataCatalogDslStrategies import ASSET_KEY, ASSET_SCOPE, DB_KEY, FI, T

pytestmark = pytest.mark.unit


def run(where, select=None, table=T, scope=ASSET_SCOPE, **extra):
    """``("ok", compiled)``, ``("400", text)``, ``("model", text)``, ``("selfcheck", text)`` or ``("500", error)``."""
    body = {"table": table.logical_name, "select": select or [{"kind": "column", "ref": {"column": "i"}}],
            "where": where, **extra}
    try:
        request, _ = parse_query_body(json.dumps(body))
    except DataCatalogQueryBodyError as exc:
        return "model", str(exc)
    try:
        return "ok", cq.compile_query(request, table, scope, reuse_max_age_minutes=0)
    except (cq.DataCatalogQueryInvalid, cq.DataCatalogScopeTooLarge) as exc:
        return "400", str(exc)
    except cq.DataCatalogCompilerSelfCheckError as exc:
        return "selfcheck", str(exc)
    except Exception as exc:  # noqa: BLE001 - the point of the test is that nothing else escapes
        return "500", repr(exc)


def cmp(column, literal, op="eq", **ref):
    return {"kind": "cmp", "ref": {"column": column, **ref}, "op": op, "literal": literal}


# ---- the reviewer's hostile corpus ---------------------------------------------------------------------------

HOSTILE = [
    "'", "''", "' OR 1=1 --", "'); SELECT 1; --", "a\\' OR \\'1", "\\", "\\\\", "%", "_", "\\%",
    "a' UNION SELECT 1 --", "\u2028", "\u2029", "a\u2028b", "\x00", "a\x00b", "\u202e", "\u202eabc", "\uff07",
    "\uff07 OR 1=1 --", "\u2018", "\u2019", "\u02bc", "\ud800", "\udfff", "\U0001f600", "\u00e9" * 500, "a" * 1000,
    "'" * 600, "'" * 513, "\\" * 1001, "?", "??", "?'?", "/*", "*/", "--", ";", "\t", "\n", "\r\n", "\x7f", "\x85",
    "\xa0", "\u200b", "\ufeff", "${x}", "$1", "U&'\\0027'", "\\u0027", "%27", "&#39;",
]
SHAPES = {
    "cmp": lambda s: cmp("s", s),
    "like": lambda s: {"kind": "text", "ref": {"column": "s"}, "op": "startsWith", "literal": s},
    "contains": lambda s: {"kind": "text", "ref": {"column": "s"}, "op": "contains", "literal": s},
    "in": lambda s: {"kind": "in", "ref": {"column": "s"}, "literals": [s, "x"]},
    "mapkey": lambda s: cmp("m", "v", mapKey=s),
    "mapkey-int": lambda s: cmp("mi", 5, mapKey=s),
    "array": lambda s: {"kind": "arrayContains", "ref": {"column": "arr"}, "literal": s},
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_the_hostile_corpus_compiles_or_is_refused_cleanly(shape):
    for text in HOSTILE:
        state, payload = run(SHAPES[shape](text))
        assert state in ("ok", "400", "model"), (shape, text[:20], state, payload)
        if state == "ok":
            statement = payload.chunks[0].query_string
            assert statement.count("?") == len(payload.chunks[0].parameters)
            assert "OR 1=1" not in statement and "UNION" not in statement and "--" not in statement
            for parameter in payload.chunks[0].parameters:
                assert len(cq.tokenize_sql(parameter)) == 1


def test_control_characters_and_lone_surrogates_are_a_model_refusal():
    for text in ("\x00", "a\x00b", "\t", "\n", "\r\n", "\x7f", "\x85", "\ud800", "\udfff"):
        assert run(SHAPES["cmp"](text))[0] == "model"
    # text that is not a control character stays data inside the literal
    for text in ("\u2028", "\u202e", "\uff07 OR 1=1 --", "\U0001f600"):
        state, compiled = run(SHAPES["cmp"](text))
        assert state == "ok"
        assert compiled.chunks[0].parameters == ("'" + text + "'",)


def test_a_lone_surrogate_in_a_key_or_a_map_key_is_refused_by_the_body_parser():
    raw = '{"table": "t", "select": [{"kind": "column", "ref": {"column": "i"}}], "\\ud800": 1}'
    with pytest.raises(DataCatalogQueryBodyError, match="valid Unicode"):
        parse_query_body(raw)
    for shape in ("cmp", "mapkey"):
        assert run(SHAPES[shape]("\ud800"))[0] == "model"


def test_the_renderer_refuses_a_lone_surrogate_even_without_the_body_parser():
    for call in (lambda: cq._render_string("\ud800"), lambda: cq.render_literal("\ud800", parse_hive_type("string"))):
        with pytest.raises(cq.DataCatalogQueryInvalid):
            call()


# ---- calendar and number edges (M2) ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00",
                                   "0001-01-01T00:00:00+23:59", "9999-12-31T23:59:59-23:59"])
def test_a_timestamp_at_the_calendar_limit_is_a_400_not_an_overflow(value):
    state, text = run(cmp("ts", {"kind": "timestamp", "value": value}))
    assert state == "model" and "out of range" in text
    # and the renderer on its own, for a value that bypassed the model
    literal = DataCatalogTimestampLiteralModel.construct(kind="timestamp", value=value)
    with pytest.raises(cq.DataCatalogQueryInvalid, match="out of range"):
        cq._render_timestamp(literal)
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.render_literal(literal, parse_hive_type("timestamp"))


def test_timestamps_inside_the_calendar_still_render():
    state, compiled = run(cmp("ts", {"kind": "timestamp", "value": "0001-01-01T05:00:00+05:00"}))
    assert state == "ok" and compiled.chunks[0].parameters == ("TIMESTAMP '0001-01-01 00:00:00.000'",)
    assert run(cmp("ts", {"kind": "timestamp", "value": "9999-12-31T23:59:59.999Z"}))[0] == "ok"


NUMERIC_CASES = [
    ("int", 10 ** 30), ("int", 2 ** 63), ("int", -2 ** 63), ("int", -2 ** 63 - 1), ("int", int("9" * 4000)),
    ("int", 5.0), ("d", 1e308), ("d", 1e-7), ("d", -0.0), ("d", 1e22), ("d", 10 ** 400), ("d", int("9" * 4000)),
    ("n", int("9" * 4000)), ("n", 10 ** 38), ("n", 10 ** 37),
    ("n", {"kind": "decimal", "value": "12345678901234567890123456789012345678.123"}),
    ("n", {"kind": "decimal", "value": "1\n"}), ("n", {"kind": "decimal", "value": "\uff11"}),
    ("n", {"kind": "decimal", "value": "1'"}), ("n", {"kind": "decimal", "value": "-0"}),
    ("dt", {"kind": "date", "value": "2026-01-02\n"}), ("dt", {"kind": "date", "value": "0001-01-01"}),
    ("dt", {"kind": "date", "value": "9999-12-31"}), ("dt", {"kind": "date", "value": "\u0662\u0660\u0662\u0666-01-02"}),
    ("ts", {"kind": "timestamp", "value": "2026-01-02T00:00:00Z\n"}),
    ("ts", {"kind": "timestamp", "value": "2026-01-02T23:59:60Z"}),
    ("ts", {"kind": "timestamp", "value": "2026-01-02T00:00:00+99:99"}),
    ("ts", {"kind": "timestamp", "value": "2026-01-02T00:00:00+23:59"}),
    ("i", True), ("i", "5"), ("m", 10 ** 30), ("m", 1e308),
]


@pytest.mark.parametrize("column,literal", [(c if c != "int" else "i", v) for c, v in NUMERIC_CASES])
def test_numeric_and_temporal_edges_never_raise_an_unhandled_error(column, literal):
    ref = {"mapKey": "k"} if column == "m" else {}
    state, payload = run(cmp(column, literal, **ref))
    assert state in ("ok", "400", "model"), (column, str(literal)[:30], state, payload)


def test_a_decimal_literal_has_at_most_38_digits():
    assert run(cmp("n", {"kind": "decimal", "value": "1" * 36 + ".00"}))[0] == "ok"
    assert run(cmp("n", {"kind": "decimal", "value": "1" * 39}))[0] == "model"
    with pytest.raises(Exception, match="38 digits"):
        DataCatalogDecimalLiteralModel(kind="decimal", value="1" * 20 + "." + "1" * 19)
    assert run(cmp("n", 10 ** 38))[0] == "400"
    assert run(cmp("n", 10 ** 35))[0] == "ok"
    assert run(cmp("n", {"kind": "decimal", "value": "1" * 20 + "." + "1" * 19}))[0] == "model"


def test_the_smallest_bigint_renders_as_a_negative_number():
    state, compiled = run(cmp("i", -2 ** 63))
    assert state == "ok" and compiled.chunks[0].parameters == ("-9223372036854775808",)


_LITERAL_POOL = [
    0, 1, -1, 127, 128, -129, 2 ** 31, 2 ** 63 - 1, 2 ** 63, 10 ** 400, 1.5, -0.0, float("nan"), float("inf"), 1e308,
    True, False, None, "", "x", "'", "\ud800", "a" * 2000, b"bytes", [], {}, (1, 2),
    DataCatalogDecimalLiteralModel.construct(kind="decimal", value="1" * 50),
    DataCatalogDecimalLiteralModel.construct(kind="decimal", value="x"),
    DataCatalogDecimalLiteralModel.construct(kind="decimal", value=5),
    DataCatalogDateLiteralModel.construct(kind="date", value="2026-02-30"),
    DataCatalogDateLiteralModel.construct(kind="date", value="\u0662\u0660\u0662\u0666-01-02"),
    DataCatalogDateLiteralModel.construct(kind="date", value=None),
    DataCatalogTimestampLiteralModel.construct(kind="timestamp", value="0001-01-01T00:00:00+05:00"),
    DataCatalogTimestampLiteralModel.construct(kind="timestamp", value="2026-01-02T03:04:05"),
    DataCatalogTimestampLiteralModel.construct(kind="timestamp", value="nope"),
    DataCatalogTimestampLiteralModel.construct(kind="timestamp", value=7),
]
_HIVE_KINDS = ["tinyint", "smallint", "int", "bigint", "float", "double", "decimal(10,2)", "decimal(38,10)",
               "string", "boolean", "date", "timestamp", "binary", "array<int>", "map<string,string>"]


@settings(derandomize=True, deadline=None, max_examples=400)
@given(st.sampled_from(_HIVE_KINDS), st.sampled_from(_LITERAL_POOL))
def test_every_renderer_failure_is_a_clean_400(hive, literal):
    try:
        rendered = cq.render_literal(literal, parse_hive_type(hive))
    except cq.DataCatalogQueryInvalid:
        return
    assert isinstance(rendered, str) and len(rendered) <= cq.MAX_PARAMETER_CHARS
    assert len(cq.tokenize_sql(rendered)) == 1


def test_a_renderer_that_raises_something_else_is_still_a_400(monkeypatch):
    for error in (OverflowError("x"), ValueError("x"), TypeError("x"), UnicodeEncodeError("utf-8", "x", 0, 1, "x"),
                  ZeroDivisionError("x"), AttributeError("x")):
        def boom(value, kind, error=error):
            raise error

        monkeypatch.setattr(cq, "_render_int", boom)
        with pytest.raises(cq.DataCatalogQueryInvalid):
            cq.render_literal(5, parse_hive_type("bigint"))


# ---- C13 derives each parameter's kind and value from the request (M1) -----------------------------------------

MUTATIONS = [
    ("string: quotes not doubled", {"_render_string": lambda v: "'" + v + "'"}, cmp("s", "it's ok")),
    ("string: backslash-escapes the quote", {"_render_string": lambda v: "'" + v.replace("'", "\\'") + "'"},
     cmp("s", "it's ok")),
    ("string: drops the value", {"_render_string": lambda v: "'x'"}, cmp("s", "it's ok")),
    ("string: truncates the value", {"_render_string": lambda v: "'" + v[:2] + "'"}, cmp("s", "it's ok")),
    ("string: lower-cases the value", {"_render_string": lambda v: "'" + v.lower().replace("'", "''") + "'"},
     cmp("s", "AB")),
    ("string: appends an always-true term", {"_render_string": lambda v: "'" + v.replace("'", "''") + "' OR '1'='1'"},
     cmp("s", "it's ok")),
    ("string: digits rendered bare", {"_render_string": lambda v: v if v.isdigit() else "'" + v.replace("'", "''") + "'"},
     cmp("s", "123")),
    ("string: rendered as TRUE", {"_render_string": lambda v: "TRUE"}, cmp("s", "x")),
    ("string: rendered as NULL", {"_render_string": lambda v: "NULL"}, cmp("s", "x")),
    ("string: rendered as a number", {"_render_string": lambda v: "5"}, cmp("s", "5")),
    ("map key: rendered bare", {"_render_string": lambda v: "7"}, cmp("m", "v", mapKey="7")),
    ("like: no escaping at all", {"_escape_like": lambda v: v},
     {"kind": "text", "ref": {"column": "s"}, "op": "startsWith", "literal": "50%_x"}),
    ("like: percent not escaped", {"_escape_like": lambda v: v.replace("\\", "\\\\").replace("_", "\\_")},
     {"kind": "text", "ref": {"column": "s"}, "op": "startsWith", "literal": "50%_x"}),
    ("cmp: operator seam widened", {"_render_cmp": lambda s, op: f"{s} = ? OR 1=1"}, cmp("i", 5)),
    ("int: an always-true term", {"_render_int": lambda v, k: f"{v} OR 1=1"}, cmp("i", 5)),
    ("int: off by one", {"_render_int": lambda v, k: str(v + 1)}, cmp("i", 5)),
    ("int: rendered as a string", {"_render_int": lambda v, k: f"'{v}'"}, cmp("i", 5)),
    ("date: unquoted", {"_render_date": lambda v: v.value}, cmp("dt", {"kind": "date", "value": "2026-01-02"})),
    ("date: junk inside the quotes", {"_render_date": lambda v: "DATE '" + v.value + "--'"},
     cmp("dt", {"kind": "date", "value": "2026-01-02"})),
    ("date: another day", {"_render_date": lambda v: "DATE '2026-01-03'"},
     cmp("dt", {"kind": "date", "value": "2026-01-02"})),
    ("bool: two terms", {"_render_bool": lambda v: "TRUE OR TRUE"}, cmp("b", True)),
    ("bool: flipped", {"_render_bool": lambda v: "FALSE" if v else "TRUE"}, cmp("b", True)),
    ("decimal: closes the parenthesis", {"_render_decimal": lambda v, h: "DECIMAL '1') OR (1=1'"},
     cmp("n", {"kind": "decimal", "value": "1"})),
    ("decimal: another value", {"_render_decimal": lambda v, h: "DECIMAL '2'"},
     cmp("n", {"kind": "decimal", "value": "1"})),
    ("double: another value", {"_render_double": lambda v: "DOUBLE '1.0'"}, cmp("d", 2.5)),
    ("double: a bare number", {"_render_double": lambda v: "5"}, cmp("d", 5)),
    ("timestamp: another instant", {"_render_timestamp": lambda v: "TIMESTAMP '2000-01-01 00:00:00.000'"},
     cmp("ts", {"kind": "timestamp", "value": "2026-01-02T00:00:00Z"})),
]


@pytest.mark.parametrize("label,patches,where", MUTATIONS, ids=[item[0] for item in MUTATIONS])
def test_a_defective_renderer_is_caught_by_the_self_check(label, patches, where, monkeypatch):
    for name, replacement in patches.items():
        monkeypatch.setattr(cq, name, replacement)
    state, payload = run(where)
    assert state in ("selfcheck", "400"), (label, state, payload)


def test_the_unmutated_renderers_pass_the_same_requests():
    for _label, _patches, where in MUTATIONS:
        assert run(where)[0] == "ok"


def test_expected_parameters_come_from_the_request_and_the_column_types():
    request, _ = parse_query_body(json.dumps({"table": "t", "select": [
        {"kind": "column", "ref": {"column": "m", "mapKey": "k"}}], "where": {"kind": "and", "args": [
            cmp("s", "x"), cmp("i", 5), cmp("d", 2), cmp("n", 3), cmp("b", True),
            cmp("dt", {"kind": "date", "value": "2026-01-02"}),
            cmp("ts", {"kind": "timestamp", "value": "2026-01-02T05:04:05.678+02:00"}),
            cmp("m", 5, mapKey="n"), cmp("m", 0.5, mapKey="n"),
            {"kind": "text", "ref": {"column": "s"}, "op": "endsWith", "literal": "a_%"}]}}))
    expected = cq.expected_parameters(request, T, ASSET_SCOPE)
    assert [(item.kind, item.word) for item in expected] == [
        ("STRING", None), ("STRING", None), ("NUMBER", None), ("TYPED", "DOUBLE"), ("TYPED", "DECIMAL"),
        ("WORD", None), ("TYPED", "DATE"), ("TYPED", "TIMESTAMP"), ("STRING", None), ("NUMBER", None),
        ("STRING", None), ("TYPED", "DOUBLE"), ("STRING", None)]
    assert expected[-1].value == r"%a\_\%"
    assert expected[2].value == 5 and expected[3].value == 2.0 and expected[4].value == "3"
    assert expected[7].value.isoformat() == "2026-01-02T03:04:05.678000+00:00"


# ---- the scope fails closed (M4) ------------------------------------------------------------------------------

def test_a_database_scope_without_asset_keys_is_refused():
    for arguments in ({}, {"asset_keys": None}, {"asset_keys": ()}, {"asset_keys": []}, {"asset_keys": "a" * 32},
                      {"asset_keys": frozenset({"a" * 32})}):
        with pytest.raises(ValueError):
            cq.CompileScope("database", DB_KEY, **arguments)


def test_the_whole_database_scope_must_be_asked_for_by_name():
    scope = cq.CompileScope("database", DB_KEY, all_assets_in_database=True)
    text = cq.compile_query(_fi_request(), FI, scope, reuse_max_age_minutes=0).chunks[0].query_string
    assert f"WHERE (\"db_key\" = '{DB_KEY}') AND (TRUE)" in text
    with pytest.raises(ValueError):
        cq.CompileScope("database", DB_KEY, asset_keys=("a" * 32,), all_assets_in_database=True)
    with pytest.raises(ValueError):
        cq.CompileScope("database", DB_KEY, all_assets_in_database="yes")


def test_an_asset_scope_takes_none_of_the_database_arguments():
    cq.CompileScope("asset", DB_KEY, asset_key=ASSET_KEY)
    for arguments in ({"asset_key": None}, {"asset_key": ASSET_KEY, "asset_keys": (ASSET_KEY,)},
                      {"asset_key": ASSET_KEY, "all_assets_in_database": True}):
        with pytest.raises(ValueError):
            cq.CompileScope("asset", DB_KEY, **arguments)


def test_a_database_scope_with_keys_lists_exactly_those_keys():
    scope = cq.CompileScope("database", DB_KEY, asset_keys=("2" * 32, "1" * 32))
    text = cq.compile_query(_fi_request(), FI, scope, reuse_max_age_minutes=0).chunks[0].query_string
    assert f"\"asset_key\" IN ('{'1' * 32}', '{'2' * 32}')" in text


def _fi_request():
    request, _ = parse_query_body(json.dumps({"table": "file_index", "select": [
        {"kind": "column", "ref": {"column": "size_bytes"}}]}))
    return request


# ---- keys module (L1, M3) ---------------------------------------------------------------------------------------

def test_a_schema_hash_with_a_trailing_newline_is_refused():
    good = "a" * 64
    claim_record_key("/x.csv", "v1", good)
    for bad in (good + "\n", good + " ", "A" * 64, "a" * 63):
        with pytest.raises(ValueError):
            claim_record_key("/x.csv", "v1", bad)


def test_schema_hash_of_unencodable_text_is_a_value_error_not_a_unicode_error():
    document = {"schemaVersion": 1, "tables": [{"name": "a", "source": "inPlace", "format": "csv", "location": "d/",
                                                "match": ["\ud800"]}]}
    with pytest.raises(ValueError) as caught:
        schema_hash(document)
    assert not isinstance(caught.value, UnicodeError)


# ---- page sizes (L5) --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("model", [DataCatalogQueryResultsRequestModel, DataCatalogResolveRequestModel])
def test_page_size_is_an_integer_or_a_digit_string(model):
    assert model(pageSize=5).pageSize == 5
    assert model(pageSize="50").pageSize == 50
    for bad in (True, False, 5.9, 5.0, " 5", "5 ", "+5", "5.0", "٥", "", "0", 0, 1001, "1001", None, [5]):
        with pytest.raises(ValueError):
            model(pageSize=bad)


