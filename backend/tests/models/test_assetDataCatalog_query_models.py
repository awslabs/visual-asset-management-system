# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The query DSL and request models of the Asset Data Catalog."""

import base64
import json
from unittest import mock

import pytest
from pydantic import ValidationError

from models.addon import assetDataCatalog as m
from models.addon.assetDataCatalog import (
    DATA_CATALOG_ERROR_MESSAGES, DATA_CATALOG_RUNTIME_CAP_MESSAGE, DataCatalogQueryBodyError,
    DataCatalogQueryResultsRequestModel, DataCatalogQueryScopeModel, DataCatalogQueryStatusResponseModel,
    DataCatalogReprocessRequestModel, DataCatalogResolveRequestModel, PagingToken, RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE,
    decode_paging_token, encode_paging_token, format_validation_error, parse_query_body, request_audit_shape,
    request_literal_texts)

pytestmark = pytest.mark.unit

COL_I = {"kind": "column", "ref": {"column": "i"}}


def body(**fields):
    base = {"table": "t", "select": [COL_I]}
    base.update(fields)
    return base


def parse(document):
    return parse_query_body(json.dumps(document))


def cmp_node(column="i", literal=5, op="eq", **ref):
    return {"kind": "cmp", "ref": {"column": column, **ref}, "op": op, "literal": literal}


def and_of(*args):
    return {"kind": "and", "args": list(args)}


def chain(depth, leaf=None):
    """A predicate ``depth`` levels deep: not(not(...(leaf)))."""
    node = leaf if leaf is not None else cmp_node()
    for _ in range(depth - 1):
        node = {"kind": "not", "arg": node}
    return node


# ---- body and parsing ------------------------------------------------------------------------------------

def test_minimal_rows_request_defaults():
    model, warnings = parse(body())
    assert model.mode == "rows"
    assert model.limit == 1000
    assert warnings == []


def test_body_over_limit_refused_before_parse():
    raw = "x" * (m.MAX_QUERY_BODY_BYTES + 1)
    with mock.patch.object(m.json, "loads", side_effect=AssertionError("parsed")):
        with pytest.raises(DataCatalogQueryBodyError, match="exceeds 65536 bytes"):
            parse_query_body(raw)


def test_body_at_limit_passes_size_check():
    padding = m.MAX_QUERY_BODY_BYTES - len(json.dumps(body(table="t")))
    raw = json.dumps(body(table="t"))[:-1] + ',"pad":"' + "x" * (padding - 10) + '"}'
    assert len(raw.encode()) <= m.MAX_QUERY_BODY_BYTES
    parse_query_body(raw)
    with pytest.raises(DataCatalogQueryBodyError):
        parse_query_body(raw + " " * (m.MAX_QUERY_BODY_BYTES - len(raw.encode()) + 1))


def test_base64_body_is_decoded_then_sized():
    encoded = base64.b64encode(json.dumps(body()).encode()).decode()
    model, _ = parse_query_body(encoded, True)
    assert model.table == "t"
    big = base64.b64encode(b" " * (m.MAX_QUERY_BODY_BYTES + 1)).decode()
    with pytest.raises(DataCatalogQueryBodyError, match="exceeds"):
        parse_query_body(big, True)
    with pytest.raises(DataCatalogQueryBodyError, match="base64"):
        parse_query_body("!!!", True)


def test_raw_nul_refused_before_parse():
    with mock.patch.object(m.json, "loads", side_effect=AssertionError("parsed")):
        with pytest.raises(DataCatalogQueryBodyError, match="NUL"):
            parse_query_body('{"table": "t\x00"}')


def test_escaped_nul_refused_after_parse():
    document = body(where=cmp_node("s", "a\u0000b"))
    with pytest.raises(DataCatalogQueryBodyError, match="control characters"):
        parse_query_body(json.dumps(document))


@pytest.mark.parametrize("bad", ["a\nb", "a\tb", "a\u0085b", "a\x1fb"])
def test_control_characters_refused_in_every_string(bad):
    documents = [
        body(where=cmp_node("s", bad)),
        body(where=cmp_node("m", "v", mapKey=bad)),
        body(where={"kind": "in", "ref": {"column": "s"}, "literals": ["ok", bad]}),
        body(where=and_of(cmp_node(), {"kind": "not", "arg": cmp_node("s", bad)})),
        {**body(), bad: 1},
    ]
    for document in documents:
        with pytest.raises(DataCatalogQueryBodyError, match="control characters"):
            parse_query_body(json.dumps(document))


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_nan_and_infinity_refused(constant):
    raw = '{"table":"t","select":[{"kind":"column","ref":{"column":"i"}}],"where":{"kind":"cmp","ref":{"column":"d"},"op":"eq","literal":%s}}' % constant
    with pytest.raises(DataCatalogQueryBodyError, match="not valid JSON"):
        parse_query_body(raw)


def test_float_overflow_refused():
    raw = '{"table":"t","select":[{"kind":"column","ref":{"column":"i"}}],"where":{"kind":"cmp","ref":{"column":"d"},"op":"eq","literal":1e400}}'
    with pytest.raises(DataCatalogQueryBodyError, match="where.literal"):
        parse_query_body(raw)


def test_string_literals_not_trimmed():
    model, _ = parse(body(where=cmp_node("s", "  a ")))
    assert model.where.literal == "  a "
    assert request_literal_texts(model) == ["  a "]


@pytest.mark.parametrize("raw", ["[]", '"x"', "", None, "1"])
def test_non_object_body_refused(raw):
    with pytest.raises(DataCatalogQueryBodyError):
        parse_query_body(raw)


def test_a_very_deep_body_is_refused_not_crashed():
    raw = '{"table":"t","where":' + '{"kind":"not","arg":' * 5000 + "1" + "}" * 5000 + "}"
    with pytest.raises(DataCatalogQueryBodyError):
        parse_query_body(raw)


def test_a_deep_predicate_within_json_limits_is_refused_by_the_depth_check():
    node = cmp_node()
    for _ in range(300):
        node = {"kind": "not", "arg": node}
    with pytest.raises(DataCatalogQueryBodyError, match="depth"):
        parse(body(where=node))


# ---- scalars and unions -----------------------------------------------------------------------------------

def test_strict_scalars_not_coerced():
    model, _ = parse(body(where=and_of(cmp_node("s", "1"), cmp_node("b", True, "eq"), cmp_node("i", 1),
                                       cmp_node("d", 1.0))))
    literals = [node.literal for node in model.where.args]
    assert literals == ["1", True, 1, 1.0]
    assert [type(value) for value in literals] == [str, bool, int, float]


@pytest.mark.parametrize("document", [
    body(where={"kind": "zzz"}),
    body(select=[{"kind": "zzz"}]),
    body(where="x"),
    body(select=["x"]),
])
def test_unknown_kind_refused(document):
    with pytest.raises(DataCatalogQueryBodyError):
        parse(document)


def test_predicate_error_locates_the_failing_node():
    with pytest.raises(DataCatalogQueryBodyError) as caught:
        parse(body(where=and_of(cmp_node(), cmp_node("d", {"x": 1}))))
    assert "where.args.1.literal" in str(caught.value)
    assert "Model" not in str(caught.value)
    with pytest.raises(DataCatalogQueryBodyError) as caught:
        parse(body(where={"kind": "not", "arg": and_of(cmp_node(), cmp_node("d", {"x": 1}))}))
    assert "where.arg.args.1.literal" in str(caught.value)
    assert "Model" not in str(caught.value)


def test_error_message_never_echoes_the_value():
    document = body(where=cmp_node("ts", {"kind": "timestamp", "value": "secret-value-9"}))
    with pytest.raises(DataCatalogQueryBodyError) as caught:
        parse(document)
    assert "secret-value-9" not in str(caught.value)
    assert "secret-value-9" in json.dumps(document)
    document = body(where=cmp_node("secret_col_9!"))
    with pytest.raises(DataCatalogQueryBodyError) as caught:
        parse(document)
    assert "secret_col_9!" not in str(caught.value)
    assert "secret_col_9!" in json.dumps(document)


# ---- bounds -----------------------------------------------------------------------------------------------

def test_predicate_depth_8_passes_9_refused():
    model, _ = parse(body(where=chain(8)))
    assert request_audit_shape(model)["predicateNodes"] == 8
    with pytest.raises(DataCatalogQueryBodyError, match="depth"):
        parse(body(where=chain(9)))


def _wide_and(count):
    """``count`` cmp leaves under and-nodes of 20 arguments: nodes = count + the and-nodes."""
    leaves = [cmp_node() for _ in range(count)]
    while len(leaves) > 20:
        leaves = [and_of(*leaves[i:i + 20]) if len(leaves[i:i + 20]) > 1 else leaves[i]
                  for i in range(0, len(leaves), 20)]
    return and_of(*leaves) if len(leaves) > 1 else leaves[0]


def test_predicate_nodes_200_pass_201_refused():
    # 190 leaves + 10 and-nodes of 19 leaves each + the root: build exactly 200 and 201 nodes
    def tree(leaves):
        groups = [and_of(*[cmp_node() for _ in range(19)]) for _ in range(leaves // 19)]
        rest = leaves - 19 * len(groups)
        return and_of(*groups, *[cmp_node() for _ in range(rest)])

    ok = tree(190)  # 10 groups of 19 leaves = 190 leaves, 10 groups, 1 root = 201 nodes: shrink by one leaf
    ok["args"][0]["args"].pop()
    model, _ = parse(body(where=ok))
    assert request_audit_shape(model)["predicateNodes"] == 200
    ok["args"][0]["args"].append(cmp_node())
    with pytest.raises(DataCatalogQueryBodyError, match="200 nodes"):
        parse(body(where=ok))


def _literal_counts(kind, count):
    if kind == "in":
        return {"kind": "in", "ref": {"column": "i"}, "literals": list(range(count))}
    raise AssertionError(kind)


def test_literals_200_pass_201_refused_for_in_lists():
    # in-lists of 100 literals: two make 200; a cmp makes 201
    two = and_of(_literal_counts("in", 100), _literal_counts("in", 100))
    model, _ = parse(body(where=two))
    assert request_audit_shape(model)["literalCount"] == 200
    with pytest.raises(DataCatalogQueryBodyError, match="200 literals"):
        parse(body(where=and_of(two, cmp_node())))


def test_literals_200_pass_201_refused_for_between_pairs():
    pairs = and_of(*[{"kind": "between", "ref": {"column": "i"}, "literals": [1, 2]} for _ in range(20)])
    filler = [_literal_counts("in", 100), _literal_counts("in", 60)]  # 40 + 100 + 60 = 200 literals
    model, _ = parse(body(where=and_of(pairs, *filler)))
    assert request_audit_shape(model)["literalCount"] == 200
    with pytest.raises(DataCatalogQueryBodyError, match="200 literals"):
        parse(body(where=and_of(pairs, *filler, cmp_node())))


def test_literals_200_pass_201_refused_for_time_range_bounds():
    time_range = {"kind": "timeRange", "ref": {"column": "ts"},
                  "from": {"kind": "date", "value": "2026-01-01"}, "to": {"kind": "date", "value": "2026-02-01"}}
    groups = [and_of(*[time_range] * 20) for _ in range(4)] + [and_of(*[time_range] * 19)]  # 99 ranges
    root = and_of(*groups, cmp_node(), cmp_node())
    model, _ = parse(body(where=root))
    assert request_audit_shape(model)["literalCount"] == 99 * 2 + 2 == 200
    with pytest.raises(DataCatalogQueryBodyError, match="200 literals"):
        parse(body(where=and_of(*groups, cmp_node(), cmp_node(), cmp_node())))


@pytest.mark.parametrize("count,ok", [(1, False), (2, True), (20, True), (21, False)])
def test_and_or_args_2_to_20(count, ok):
    document = body(where={"kind": "or", "args": [cmp_node() for _ in range(count)]})
    if ok:
        parse(document)
    else:
        with pytest.raises(DataCatalogQueryBodyError):
            parse(document)


@pytest.mark.parametrize("count,ok", [(0, False), (1, True), (100, True), (101, False)])
def test_in_literals_1_to_100(count, ok):
    document = body(where=_literal_counts("in", count))
    if ok:
        parse(document)
    else:
        with pytest.raises(DataCatalogQueryBodyError):
            parse(document)


@pytest.mark.parametrize("literals", [[1], [1, 2, 3], []])
def test_between_needs_two(literals):
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(where={"kind": "between", "ref": {"column": "i"}, "literals": literals}))
    parse(body(where={"kind": "between", "ref": {"column": "i"}, "literals": [1, 2]}))


@pytest.mark.parametrize("length,ok", [(0, False), (1, True), (1000, True), (1001, False)])
def test_text_literal_1_to_1000(length, ok):
    document = body(where={"kind": "text", "ref": {"column": "s"}, "op": "contains", "literal": "x" * length})
    if ok:
        parse(document)
    else:
        with pytest.raises(DataCatalogQueryBodyError):
            parse(document)


# ---- request shape ----------------------------------------------------------------------------------------

def test_select_groupby_orderby_bounds():
    parse(body(select=[COL_I] * 64))
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(select=[COL_I] * 65))
    ref = {"column": "i"}
    agg = {"kind": "aggregate", "fn": "count", "as": "n"}
    parse({"table": "t", "mode": "aggregate", "select": [agg], "groupBy": [ref] * 8})
    with pytest.raises(DataCatalogQueryBodyError):
        parse({"table": "t", "mode": "aggregate", "select": [agg], "groupBy": [ref] * 9})
    order = {"ref": ref, "direction": "asc"}
    parse(body(orderBy=[order] * 4))
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(orderBy=[order] * 5))
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(select=[]))


@pytest.mark.parametrize("limit,mode,ok", [
    (1, "rows", True), (10000, "rows", True), (0, "rows", False), (10001, "rows", False),
    (1500, "files", True), (1501, "files", False), ("5", "rows", False), (True, "rows", False)])
def test_limit_bounds(limit, mode, ok):
    document = {"table": "t", "mode": mode, "limit": limit}
    if mode == "rows":
        document["select"] = [COL_I]
    if ok:
        parse(document)
    else:
        with pytest.raises(DataCatalogQueryBodyError):
            parse(document)


@pytest.mark.parametrize("table", ["A", "1a", "a-b", "a" * 64, "", "a b"])
def test_table_pattern(table):
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(table=table))
    parse(body(table="a" * 63))


@pytest.mark.parametrize("column", ["A", "1a", "a-b", "a" * 129, ""])
def test_identifier_patterns(column):
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(select=[{"kind": "column", "ref": {"column": column}}]))
    parse(body(select=[{"kind": "column", "ref": {"column": "a" * 128}}]))


def test_field_path_and_map_key_bounds():
    ok = {"kind": "column", "ref": {"column": "st", "field": ["a", "b", "c"]}}
    parse(body(select=[ok]))
    for ref in ({"column": "st", "field": []}, {"column": "st", "field": ["a", "b", "c", "d"]},
                {"column": "m", "mapKey": ""}, {"column": "m", "mapKey": "k" * 257}, {"column": "m", "mapKey": 5}):
        with pytest.raises(DataCatalogQueryBodyError):
            parse(body(select=[{"kind": "column", "ref": ref}]))
    parse(body(select=[{"kind": "column", "ref": {"column": "m", "mapKey": "k" * 256}}]))


def test_order_key_exactly_one_of_ref_and_alias():
    parse(body(orderBy=[{"ref": {"column": "i"}, "direction": "asc"}]))
    parse(body(orderBy=[{"alias": "x", "direction": "desc", "nulls": "last"}]))
    for key in ({"direction": "asc"}, {"ref": {"column": "i"}, "alias": "x", "direction": "asc"},
                {"ref": {"column": "i"}, "direction": "up"}, {"ref": {"column": "i"}, "direction": "asc", "nulls": "x"}):
        with pytest.raises(DataCatalogQueryBodyError):
            parse(body(orderBy=[key]))


def test_count_alone_may_omit_ref():
    parse({"table": "t", "mode": "aggregate", "select": [{"kind": "aggregate", "fn": "count", "as": "n"}]})
    with pytest.raises(DataCatalogQueryBodyError, match="only count may omit ref"):
        parse({"table": "t", "mode": "aggregate", "select": [{"kind": "aggregate", "fn": "sum", "as": "n"}]})


# ---- mode rules -------------------------------------------------------------------------------------------

AGG = {"kind": "aggregate", "fn": "count", "as": "n"}


@pytest.mark.parametrize("document", [
    {"table": "t", "mode": "rows", "select": [COL_I, AGG]},
    {"table": "t", "mode": "aggregate", "select": [COL_I]},
    {"table": "t", "mode": "aggregate", "select": [AGG, COL_I], "groupBy": [{"column": "d"}]},
    {"table": "t", "mode": "rows", "select": [COL_I], "groupBy": [{"column": "i"}]},
    {"table": "t", "mode": "rows"},
    {"table": "t", "mode": "aggregate"},
    {"table": "t", "mode": "files", "groupBy": [{"column": "i"}]},
    {"table": "t", "mode": "nope", "select": [COL_I]},
])
def test_mode_rules(document):
    with pytest.raises(DataCatalogQueryBodyError):
        parse(document)


def test_mode_rules_accept_the_valid_shapes():
    parse({"table": "t", "mode": "aggregate", "select": [AGG, COL_I], "groupBy": [{"column": "i"}]})
    model, _ = parse({"table": "t", "mode": "files", "select": [{"kind": "zzz"}]})
    assert model.mode == "files"  # files mode ignores select


# ---- typed literals ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("literal", [
    {"kind": "date", "value": "2026-02-30"},
    {"kind": "date", "value": "2026-1-02"},
    {"kind": "timestamp", "value": "2026-01-02T03:04:05"},
    {"kind": "timestamp", "value": "2026-01-02T03:04:05.1234+00:00"},
    {"kind": "timestamp", "value": "2026-13-02T03:04:05Z"},
    {"kind": "decimal", "value": "1" * 39},
    {"kind": "decimal", "value": "1.5e3"},
    {"kind": "decimal", "value": ""},
])
def test_typed_literals_refused(literal):
    with pytest.raises(DataCatalogQueryBodyError):
        parse(body(where=cmp_node("ts", literal)))


@pytest.mark.parametrize("literal", [
    {"kind": "date", "value": "2026-01-02"},
    {"kind": "timestamp", "value": "2026-01-02T03:04:05.678+02:00"},
    {"kind": "timestamp", "value": "2026-01-02T03:04:05Z"},
    {"kind": "decimal", "value": "-12.50"},
    {"kind": "decimal", "value": "9" * 38},
])
def test_typed_literals_accepted(literal):
    model, _ = parse(body(where=cmp_node("ts", literal)))
    assert request_literal_texts(model) == [literal["value"]]


# ---- ignored fields ---------------------------------------------------------------------------------------

def test_sql_key_ignored_with_warning():
    model, warnings = parse_query_body(json.dumps({"table": "file_index", "sql": "DROP TABLE x",
                                                   "select": [{"kind": "column", "ref": {"column": "asset_id"}}]}))
    assert "sql" not in model.dict()
    assert warnings == ["ignoredField:sql"]


def test_odd_ignored_key_name_reported_generically():
    _, warnings = parse(body(**{"x-y": 1}))
    assert warnings == ["ignoredField"]


def test_ignored_warnings_deduplicated_and_capped_at_20():
    extras = {f"k{chr(97 + i % 26)}{chr(97 + i // 26)}": 1 for i in range(30)}
    _, warnings = parse(body(**extras))
    assert len(warnings) == 20
    assert len(set(warnings)) == 20
    _, warnings = parse(body(**{"x-1": 1, "x-2": 1, "x-3": 1}))
    assert warnings == ["ignoredField"]


# ---- messages ---------------------------------------------------------------------------------------------

def test_error_messages_match_spec():
    assert DATA_CATALOG_ERROR_MESSAGES == {
        "DATA_CATALOG_NOT_ENABLED_FOR_ASSET": "Asset is not set for Data Catalog",
        "DATA_CATALOG_CATALOG_FOLDER_CONFLICT": "The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json.",
        "DATA_CATALOG_TABLES_NOT_REGISTERED":
            "The asset's tables are not registered yet. Restore the asset's files so that the catalog is rebuilt.",
        "DATA_CATALOG_SCOPE_TOO_LARGE": "The query scope exceeds the maximum number of assets.",
        "DATA_CATALOG_QUERY_NOT_FOUND": "Query not found",
        "DATA_CATALOG_CONCURRENCY_LIMIT": "Too many concurrent queries. Retry later.",
        "DATA_CATALOG_BYTES_BUDGET_EXCEEDED": "The hourly query scan budget is used up. Retry after the next hour.",
        "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED": "The query exceeded the bytes-scanned limit.",
    }
    codes = {name[len("ERROR_CODE_"):]: getattr(m, name) for name in dir(m) if name.startswith("ERROR_CODE_DATA_CATALOG_")}
    assert len(codes) == 9
    assert all(name == value for name, value in codes.items())
    assert set(codes) == set(DATA_CATALOG_ERROR_MESSAGES) | {"DATA_CATALOG_QUERY_INVALID"}
    assert DATA_CATALOG_RUNTIME_CAP_MESSAGE == "The query exceeded the maximum runtime."
    assert m.DATA_CATALOG_QUERY_FAILED_MESSAGE == "The query failed."
    assert m.RELATIVE_FILE_KEY_NOT_IN_ASSET_MESSAGE == "relativeFileKey names no file in this asset"
    assert RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE == "path has an empty folder name (emptySegment)"
    assert m.TABLE_NOT_JOINABLE_REASON == "tableNotJoinable"
    assert m.TABLE_NOT_JOINABLE_MESSAGE == (
        "This table reads files in place and cannot be queried across assets. Query it from its asset.")


# ---- audit shape ------------------------------------------------------------------------------------------

def test_audit_shape_holds_no_typed_text():
    document = body(where={"kind": "cmp", "ref": {"column": "m", "mapKey": "k-needle"}, "op": "eq",
                           "literal": "needle-5d2f"})
    model, _ = parse(document)
    shape = request_audit_shape(model)
    assert shape == {"table": "t", "mode": "rows", "limit": 1000, "predicateNodes": 1, "literalCount": 1}
    assert "needle" not in json.dumps(shape)
    assert request_literal_texts(model) == ["k-needle", "needle-5d2f"]
    assert "k-needle" in json.dumps(document) and "needle-5d2f" in json.dumps(document)


def test_literal_texts_follow_request_order():
    model, _ = parse({
        "table": "t",
        "select": [{"kind": "column", "ref": {"column": "m", "mapKey": "s1"}}],
        "where": and_of(cmp_node("m", "w1", mapKey="w0"),
                        {"kind": "in", "ref": {"column": "m", "mapKey": "w2"}, "literals": ["a", 7, True]},
                        {"kind": "timeRange", "ref": {"column": "ts"}, "from": {"kind": "date", "value": "2026-01-01"},
                         "to": {"kind": "date", "value": "2026-02-01"}}),
        "orderBy": [{"ref": {"column": "m", "mapKey": "o1"}, "direction": "asc"}],
    })
    assert request_literal_texts(model) == ["s1", "w0", "w1", "w2", "a", "7", "True", "2026-01-01", "2026-02-01", "o1"]


# ---- paging token -----------------------------------------------------------------------------------------

def _token(**fields):
    base = {"v": 1, "q": "q" * 32, "c": 0, "t": None, "s": 0}
    base.update(fields)
    return base


def _encode(document):
    return base64.urlsafe_b64encode(json.dumps(document).encode()).decode().rstrip("=")


def test_paging_token_round_trip():
    token = PagingToken(1, "q" * 32, 1, "athena-token", 17)
    encoded = encode_paging_token(token)
    assert "=" not in encoded
    assert decode_paging_token(encoded, "q" * 32, 2) == token
    none_token = PagingToken(1, "q" * 32, 0, None, 0)
    assert decode_paging_token(encode_paging_token(none_token), "q" * 32, 1) == none_token


@pytest.mark.parametrize("raw", [
    "***not base64***",
    base64.urlsafe_b64encode(b"not json").decode(),
    _encode(_token(v=2)),
    _encode(_token(q="z" * 32)),
    _encode(_token(c=-1)),
    _encode(_token(c=2)),
    _encode(_token(s=1000)),
    _encode(_token(s=-1)),
    _encode(_token(t="x" * 1025)),
    _encode(_token(v=True)),
    _encode(_token(c=1.0)),
    _encode({"v": 1, "q": "q" * 32, "c": 0, "t": None}),
    _encode([1, 2]),
    "",
])
def test_paging_token_refusals(raw):
    with pytest.raises(DataCatalogQueryBodyError) as caught:
        decode_paging_token(raw, "q" * 32, 2)
    assert str(caught.value) == "Invalid paging token"


def test_paging_token_edges_pass():
    decode_paging_token(_encode(_token(c=1, s=999, t="x" * 1024)), "q" * 32, 2)


# ---- other models -----------------------------------------------------------------------------------------

def test_results_request_page_size():
    assert DataCatalogQueryResultsRequestModel().pageSize == 200
    assert DataCatalogQueryResultsRequestModel(pageSize="50").pageSize == 50
    for bad in (0, 1001):
        with pytest.raises(ValidationError):
            DataCatalogQueryResultsRequestModel(pageSize=bad)
    with pytest.raises(ValidationError) as caught:
        DataCatalogQueryResultsRequestModel(pageSize=1001)
    assert format_validation_error(caught.value) == "pageSize: ensure this value is less than or equal to 1000"


def test_results_starting_token_max_2048():
    DataCatalogQueryResultsRequestModel(startingToken="x" * 2048)
    with pytest.raises(ValidationError):
        DataCatalogQueryResultsRequestModel(startingToken="x" * 2049)


def test_resolve_request_page_size():
    assert DataCatalogResolveRequestModel().pageSize == 200
    for bad in (0, 1001):
        with pytest.raises(ValidationError):
            DataCatalogResolveRequestModel(pageSize=bad)
    with pytest.raises(ValidationError):
        DataCatalogResolveRequestModel(startingToken="x" * 2049)


def test_reprocess_request():
    assert DataCatalogReprocessRequestModel().relativeFileKey == "/"
    assert DataCatalogReprocessRequestModel(relativeFileKey="/a/b.csv").relativeFileKey == "/a/b.csv"
    assert DataCatalogReprocessRequestModel(relativeFileKey="a1/b.csv").relativeFileKey == "a1/b.csv"
    with pytest.raises(ValidationError):
        DataCatalogReprocessRequestModel(relativeFileKey="../x")
    with pytest.raises(ValidationError):
        DataCatalogReprocessRequestModel(relativeFileKey=5)


@pytest.mark.parametrize("value", ["//x", "///x", "/a//b.csv"])
def test_reprocess_request_refuses_an_empty_segment_path(value):
    with pytest.raises(ValidationError) as caught:
        DataCatalogReprocessRequestModel(relativeFileKey=value)
    text = format_validation_error(caught.value)
    assert text == "relativeFileKey: " + RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE
    assert "emptySegment" in text
    assert DataCatalogReprocessRequestModel(relativeFileKey="a1//x").relativeFileKey == "a1//x"


def test_response_lists_bounded():
    from models.addon.assetDataCatalog import (
        DataCatalogQueryResultsResponseModel, DataCatalogQueryStartResponseModel, DataCatalogResolveResponseModel)
    with pytest.raises(ValidationError):
        DataCatalogQueryStartResponseModel(queryId="q", status="QUEUED", warnings=["w"] * 21)
    DataCatalogQueryStartResponseModel(queryId="q", status="QUEUED", warnings=["w"] * 20)
    with pytest.raises(ValidationError):
        DataCatalogQueryResultsResponseModel(columns=[], rows=[[1]] * 1001)
    DataCatalogQueryResultsResponseModel(columns=[], rows=[[1]] * 1000)
    file = {"databaseId": "d", "assetId": "a", "relativeFileKey": "/x", "versionId": "v"}
    with pytest.raises(ValidationError):
        DataCatalogResolveResponseModel(files=[file] * 1001)
    DataCatalogResolveResponseModel(files=[file] * 1000)


def test_status_response_scope():
    model = DataCatalogQueryStatusResponseModel(
        queryId="q", status="RUNNING", mode="rows", scope={"databaseId": "d", "assetId": None, "assetCount": 3})
    assert isinstance(model.scope, DataCatalogQueryScopeModel)
    assert model.scope.assetCount == 3 and model.scope.assetId is None
    with pytest.raises(ValidationError):
        DataCatalogQueryStatusResponseModel(queryId="q", status="DONE", mode="rows", scope={"databaseId": "d", "assetCount": 1})
