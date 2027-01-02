# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog query compiler: golden outputs, the operator matrix, the skeleton, the
chunks, reuse and the Athena call shape."""

import json

import pytest
from botocore.stub import Stubber
import boto3

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogGlueTypes import parse_hive_type
from models.addon.assetDataCatalog import parse_query_body

from .dataCatalogDslStrategies import (
    ASSET_KEY, ASSET_SCOPE, CMP_I_EQ_5, DB_KEY, FI, GLUE_DATABASE, GOLDEN_CASES, NOID, P, T, make_request)

pytestmark = pytest.mark.unit

K1 = "1" * 32


def compile_case(case):
    request, _ = parse_query_body(json.dumps(case.request))
    return cq.compile_query(request, case.table, case.scope, reuse_max_age_minutes=case.reuse_max_age_minutes)


def golden(prefix):
    return [case for case in GOLDEN_CASES if case.id.startswith(prefix)]


def compile_body(table=T, scope=ASSET_SCOPE, age=0, **fields):
    return cq.compile_query(make_request(**fields), table, scope, reuse_max_age_minutes=age)


def text_of(**kwargs):
    return compile_body(**kwargs).chunks[0].query_string


def params_of(**kwargs):
    return compile_body(**kwargs).chunks[0].parameters


def where_of(where, **kwargs):
    return compile_body(where=where, **kwargs)


# ---- golden outputs ---------------------------------------------------------------------------------------

def test_golden_full_text():
    case = golden("skeleton:fi-asset")[0]
    compiled = compile_case(case)
    assert compiled.chunks[0].query_string == case.text
    assert compiled.chunks[0].parameters == case.parameters == ()


@pytest.mark.parametrize("case", GOLDEN_CASES, ids=[case.id for case in GOLDEN_CASES])
def test_every_golden_case(case):
    compiled = compile_case(case)
    assert compiled.chunks[0].query_string == case.text
    assert compiled.chunks[0].parameters == case.parameters


def test_the_golden_cases_cover_each_prefix():
    prefixes = {case.id.split(":")[0] for case in GOLDEN_CASES}
    assert {"skeleton", "cmp", "inbetween", "text", "array", "map", "struct", "timerange", "aggregate", "order",
            "files", "projection", "reuse"} <= prefixes


def test_golden_cmp_covers_every_operator():
    for op, sql in cq.CMP_OPS.items():
        assert text_of(where={"kind": "cmp", "ref": {"column": "i"}, "op": op, "literal": 1}).count(f'"i" {sql} ?') == 1


# ---- operator matrix refusals -----------------------------------------------------------------------------

@pytest.mark.parametrize("where", [
    {"kind": "cmp", "ref": {"column": "b"}, "op": "lt", "literal": True},
    {"kind": "cmp", "ref": {"column": "bin"}, "op": "eq", "literal": "x"},
    {"kind": "text", "ref": {"column": "i"}, "op": "contains", "literal": "1"},
    {"kind": "arrayContains", "ref": {"column": "s"}, "literal": "x"},
    {"kind": "cmp", "ref": {"column": "i"}, "op": "eq", "literal": "5"},
    {"kind": "cmp", "ref": {"column": "i"}, "op": "eq", "literal": 5.5},
    {"kind": "cmp", "ref": {"column": "t"}, "op": "eq", "literal": 200},
    {"kind": "cmp", "ref": {"column": "i"}, "op": "eq", "literal": 2 ** 63},
    {"kind": "in", "ref": {"column": "m", "mapKey": "k"}, "literals": ["a", 1]},
    {"kind": "in", "ref": {"column": "b"}, "literals": [True]},
    {"kind": "between", "ref": {"column": "bin"}, "literals": [1, 2]},
    {"kind": "cmp", "ref": {"column": "s"}, "op": "eq", "literal": 5},
    {"kind": "cmp", "ref": {"column": "dt"}, "op": "eq", "literal": "2026-01-01"},
    {"kind": "cmp", "ref": {"column": "ts"}, "op": "eq", "literal": {"kind": "date", "value": "2026-01-01"}},
    {"kind": "cmp", "ref": {"column": "n"}, "op": "eq", "literal": 1.5},
    {"kind": "cmp", "ref": {"column": "m"}, "op": "eq", "literal": "x"},
    {"kind": "cmp", "ref": {"column": "st"}, "op": "eq", "literal": "x"},
    {"kind": "cmp", "ref": {"column": "s", "mapKey": "k"}, "op": "eq", "literal": "x"},
    {"kind": "cmp", "ref": {"column": "m", "mapKey": "k"}, "op": "eq", "literal": True},
    {"kind": "arrayContains", "ref": {"column": "arr"}, "literal": 5},
    {"kind": "timeRange", "ref": {"column": "t"}, "from": 1, "to": 2},
    {"kind": "timeRange", "ref": {"column": "s"}, "from": "a", "to": "b"},
    {"kind": "timeRange", "ref": {"column": "ts"}, "from": 1, "to": 2},
    {"kind": "text", "ref": {"column": "d"}, "op": "contains", "literal": "x"},
])
def test_operator_matrix_refusals(where):
    with pytest.raises(cq.DataCatalogQueryInvalid):
        where_of(where)


def test_text_on_a_map_string_value_is_allowed():
    assert 'strpos(element_at("m", ?), ?) > 0' in text_of(
        where={"kind": "text", "ref": {"column": "m", "mapKey": "k"}, "op": "contains", "literal": "x"})


def test_a_double_column_takes_int_and_float_literals_and_refuses_the_rest():
    assert params_of(where={"kind": "between", "ref": {"column": "d"}, "literals": [1, 2.5]}) == (
        "DOUBLE '1.0'", "DOUBLE '2.5'")


def test_a_huge_int_on_a_double_column_is_refused_not_crashed():
    with pytest.raises(cq.DataCatalogQueryInvalid):
        where_of({"kind": "cmp", "ref": {"column": "d"}, "op": "eq", "literal": 10 ** 400})


# ---- projections and aggregates ---------------------------------------------------------------------------

def test_aggregates():
    compiled = compile_body(mode="aggregate", select=[
        {"kind": "aggregate", "fn": "count", "as": "n"},
        {"kind": "aggregate", "fn": "countDistinct", "ref": {"column": "s"}, "as": "u"},
        {"kind": "aggregate", "fn": "avg", "ref": {"column": "d"}, "as": "a"},
        {"kind": "aggregate", "fn": "min", "ref": {"column": "s"}, "as": "lo"},
        {"kind": "aggregate", "fn": "max", "ref": {"column": "ts"}, "as": "hi"},
        {"kind": "aggregate", "fn": "sum", "ref": {"column": "n"}, "as": "dec"},
        {"kind": "aggregate", "fn": "count", "ref": {"column": "s"}, "as": "cs"}])
    text = compiled.chunks[0].query_string
    assert text.startswith('SELECT count(*) AS "c0", approx_distinct("s") AS "c1", avg("d") AS "c2", '
                           'substr(min("s"), 1, 2049) AS "c3", max("ts") AS "c4", sum("n") AS "c5", count("s") AS "c6" ')
    assert compiled.warnings == ("approximate:countDistinct",)
    assert [column["type"] for column in compiled.columns] == [
        "bigint", "bigint", "double", "string", "timestamp", "decimal(38,2)", "bigint"]


@pytest.mark.parametrize("select", [
    [{"kind": "aggregate", "fn": "sum", "ref": {"column": "s"}, "as": "x"}],
    [{"kind": "aggregate", "fn": "min", "ref": {"column": "b"}, "as": "x"}],
    [{"kind": "aggregate", "fn": "avg", "ref": {"column": "dt"}, "as": "x"}],
    [{"kind": "aggregate", "fn": "countDistinct", "ref": {"column": "arr"}, "as": "x"}],
    [{"kind": "aggregate", "fn": "max", "ref": {"column": "m"}, "as": "x"}],
])
def test_aggregate_refusals(select):
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(mode="aggregate", select=select)


def test_projection_wrapping():
    case = golden("projection:wrapping")[0]
    compiled = compile_case(case)
    assert [column["type"] for column in compiled.columns] == ["binary", "string", "string", "string", "bigint",
                                                               "string"]


@pytest.mark.parametrize("wide_column", ["arr", "bin"])
def test_wide_projection_cap_16(wide_column):
    def select(count, wide):
        items = [{"kind": "column", "ref": {"column": wide_column if i == 0 and wide else "s"}, "as": f"a{i}"}
                 for i in range(count)]
        return items

    compile_body(select=select(16, True))
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(select=select(17, True))
    compile_body(select=select(17, False))


def test_the_wide_cap_counts_a_map_value_of_a_wide_type():
    table = cq.ResolvedTable("t", GLUE_DATABASE, T.glue_table, "extract", {
        **T.columns, "ma": cq.ColumnInfo("ma", parse_hive_type("map<string,array<int>>"), True)},
        frozenset(), True)
    items = [{"kind": "column", "ref": {"column": "s"}, "as": f"a{i}"} for i in range(16)]
    items.append({"kind": "column", "ref": {"column": "ma", "mapKey": "k"}, "as": "w"})
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(table=table, select=items)


def test_aliases_generated_and_caller_alias_only_in_columns():
    compiled = compile_body(select=[{"kind": "column", "ref": {"column": "i"}, "as": "my_total"},
                                    {"kind": "column", "ref": {"column": "s"}},
                                    {"kind": "column", "ref": {"column": "m", "mapKey": "k"}}])
    text = compiled.chunks[0].query_string
    assert "my_total" not in text
    assert compiled.aliases == ("c0", "c1", "c2")
    assert [column["name"] for column in compiled.columns] == ["my_total", "s", "m['k']"]


def test_duplicate_output_names_are_refused():
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(select=[{"kind": "column", "ref": {"column": "i"}}, {"kind": "column", "ref": {"column": "i"}}])


# ---- allow-list -------------------------------------------------------------------------------------------

def test_unknown_column_message_does_not_echo_the_name():
    request = make_request(select=[{"kind": "column", "ref": {"column": "secret_col"}}])
    assert "secret_col" in json.dumps(request.dict(by_alias=True))
    with pytest.raises(cq.DataCatalogQueryInvalid) as caught:
        cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=0)
    assert "secret_col" not in str(caught.value)


def test_unknown_struct_field_and_bad_map_key_use_are_refused():
    for ref in ({"column": "st", "field": ["nope"]}, {"column": "i", "field": ["x"]}, {"column": "i", "mapKey": "k"},
                {"column": "ai", "mapKey": "k"}):
        with pytest.raises(cq.DataCatalogQueryInvalid):
            compile_body(select=[{"kind": "column", "ref": ref}])


GLUE_TABLE = {
    "VersionId": "1",
    "StorageDescriptor": {"Columns": [
        {"Name": "ok", "Type": "bigint"}, {"Name": "db_key", "Type": "string"}, {"Name": "asset_key", "Type": "string"},
        {"Name": "$path", "Type": "string"}, {"Name": "Bad-Name", "Type": "string"},
        {"Name": "deep", "Type": "array<array<array<array<array<int>>>>>"},
        {"Name": "weird", "Type": "varchar(10)"},
        {"Name": "st", "Type": "struct<a:int,b:struct<c:string>>"}]},
    "PartitionKeys": [{"Name": "part", "Type": "string"}],
}


def test_allow_list_excludes():
    allow = cq.allow_list_from_glue_table(GLUE_TABLE)
    assert set(allow) == {"ok", "st", "st.a", "st.b", "st.b.c"}
    assert allow["st.b.c"].hive.kind == "string"
    assert allow["st"].wide is True and allow["ok"].wide is False


# ---- skeleton and scope -----------------------------------------------------------------------------------

def test_skeleton_asset_scope_file_index():
    text = cq.compile_query(make_request(table="file_index", select=[{"kind": "column", "ref": {"column": "size_bytes"}}]),
                            FI, ASSET_SCOPE, reuse_max_age_minutes=0).chunks[0].query_string
    assert f"WHERE (\"db_key\" = '{DB_KEY}' AND \"asset_key\" = '{ASSET_KEY}') AND (TRUE)" in text


def test_per_asset_table_scope_true_and_name_check():
    assert " WHERE (TRUE) AND (TRUE) " in text_of()
    wrong = cq.ResolvedTable("t", GLUE_DATABASE, "a_other_t", "extract", T.columns, frozenset(), True)
    with pytest.raises(cq.DataCatalogCompilerError):
        compile_body(table=wrong)
    wrong_file_index = cq.ResolvedTable("file_index", GLUE_DATABASE, "other", "extract", FI.columns, frozenset(), True)
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.compile_query(make_request(table="file_index"), wrong_file_index, ASSET_SCOPE, reuse_max_age_minutes=0)


def test_the_request_must_name_the_resolved_table():
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.compile_query(make_request(table="other"), T, ASSET_SCOPE, reuse_max_age_minutes=0)


def _database_scope(keys, generation=None):
    return cq.CompileScope("database", DB_KEY, asset_keys=tuple(keys), generation=generation)


def _fi_request(**fields):
    return make_request(table="file_index", select=[{"kind": "column", "ref": {"column": "size_bytes"}}], **fields)


def test_database_scope_sorted_keys_and_hidden_projections():
    scope = _database_scope(["c" * 32, K1, K1, "2" * 32])
    compiled = cq.compile_query(_fi_request(), FI, scope, reuse_max_age_minutes=5)
    text = compiled.chunks[0].query_string
    assert f"\"asset_key\" IN ('{K1}', '{'2' * 32}', '{'c' * 32}')" in text
    assert '"database_id" AS "h0", "asset_id" AS "h1"' in text
    assert compiled.hidden == {"databaseId": "h0", "assetId": "h1"}
    assert compiled.aliases == ("c0", "h0", "h1")
    assert compiled.reuse_eligible is False
    files = cq.compile_query(make_request(table="file_index", mode="files"), FI, scope, reuse_max_age_minutes=0)
    assert '"database_id" AS "h0", "asset_id" AS "h1"' in files.chunks[0].query_string
    aggregate = cq.compile_query(make_request(
        table="file_index", mode="aggregate", select=[{"kind": "aggregate", "fn": "count", "as": "n"}]),
        FI, scope, reuse_max_age_minutes=0)
    assert '"h0"' not in aggregate.chunks[0].query_string and aggregate.hidden == {}


def test_database_scope_db_key_only_fallback():
    text = cq.compile_query(_fi_request(), FI, cq.CompileScope("database", DB_KEY, all_assets_in_database=True), reuse_max_age_minutes=0
                            ).chunks[0].query_string
    assert f"WHERE (\"db_key\" = '{DB_KEY}') AND (TRUE)" in text
    assert "asset_key" not in text


def test_database_scope_needs_a_unified_table():
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.compile_query(make_request(), T, _database_scope([K1]), reuse_max_age_minutes=0)


def test_no_db_key_in_and_no_or_between_db_key_terms():
    for scope in (ASSET_SCOPE, _database_scope([K1, "2" * 32]),
                  cq.CompileScope("database", DB_KEY, all_assets_in_database=True)):
        text = cq.compile_query(_fi_request(where={"kind": "or", "args": [CMP_I_EQ_5 | {"ref": {"column": "size_bytes"}},
                                                                        CMP_I_EQ_5 | {"ref": {"column": "size_bytes"}}]}),
                                FI, scope, reuse_max_age_minutes=0).chunks[0].query_string
        assert '"db_key" IN' not in text
        assert 'OR "db_key"' not in text and '"db_key" = \'' + DB_KEY + "' OR" not in text
        assert text.count('"db_key"') == 1


@pytest.mark.parametrize("scope_args", [
    {"db_key": "A" * 32}, {"db_key": "a" * 31}, {"db_key": "g" * 32}, {"db_key": "a" * 32 + "\n"},
    {"db_key": DB_KEY, "asset_key": "x" * 32}, {"db_key": DB_KEY, "asset_key": DB_KEY + " "}])
def test_non_hex_scope_raises_before_compile(scope_args):
    kind = "asset" if "asset_key" in scope_args else "database"
    with pytest.raises(ValueError):
        cq.CompileScope(kind, **scope_args)
    with pytest.raises(ValueError):
        cq.CompileScope("database", DB_KEY, asset_keys=(K1, "'; DROP TABLE x; --" + "0" * 14))


def test_scope_shape_rules():
    with pytest.raises(ValueError):
        cq.CompileScope("asset", DB_KEY)
    with pytest.raises(ValueError):
        cq.CompileScope("database", DB_KEY, asset_key=ASSET_KEY)
    with pytest.raises(ValueError):
        cq.CompileScope("other", DB_KEY)
    with pytest.raises(ValueError):
        cq.CompileScope("asset", DB_KEY, asset_key=ASSET_KEY, generation=-1)
    with pytest.raises(ValueError):
        cq.CompileScope("asset", DB_KEY, asset_key=ASSET_KEY, generation=True)


# ---- chunks -----------------------------------------------------------------------------------------------

def _keys(count):
    return [f"{i:032x}" for i in range(count)]


def test_chunks():
    one = cq.compile_query(_fi_request(), FI, _database_scope(_keys(5000)), reuse_max_age_minutes=0)
    assert len(one.chunks) == 1
    two = cq.compile_query(_fi_request(), FI, _database_scope(_keys(5001)), reuse_max_age_minutes=0)
    assert [chunk.index for chunk in two.chunks] == [0, 1]
    assert two.chunks[1].query_string.count("'0000") == 1
    assert two.chunks[0].parameters == two.chunks[1].parameters
    five = cq.compile_query(_fi_request(), FI, _database_scope(_keys(25000)), reuse_max_age_minutes=0)
    assert len(five.chunks) == 5
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        cq.compile_query(_fi_request(), FI, _database_scope(_keys(25001)), reuse_max_age_minutes=0)


def test_an_aggregate_cannot_be_split_across_chunks():
    request = make_request(table="file_index", mode="aggregate", select=[{"kind": "aggregate", "fn": "count", "as": "n"}])
    cq.compile_query(request, FI, _database_scope(_keys(5000)), reuse_max_age_minutes=0)
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        cq.compile_query(request, FI, _database_scope(_keys(5001)), reuse_max_age_minutes=0)


def test_multi_chunk_order_warning():
    request = _fi_request(orderBy=[{"ref": {"column": "size_bytes"}, "direction": "asc"}])
    compiled = cq.compile_query(request, FI, _database_scope(_keys(5001)), reuse_max_age_minutes=0)
    assert "order:perChunk" in compiled.warnings


def test_statement_over_budget_raises_too_large(monkeypatch):
    scope = _database_scope(_keys(100))
    cq.compile_query(_fi_request(), FI, scope, reuse_max_age_minutes=0)
    monkeypatch.setattr(cq, "MAX_STATEMENT_BYTES", 1000)
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        cq.compile_query(_fi_request(), FI, scope, reuse_max_age_minutes=0)


def test_an_empty_key_list_is_refused():
    with pytest.raises(ValueError):
        _database_scope([])


# ---- ordering, limit and files mode ---------------------------------------------------------------------

def test_order_by_tiebreak():
    order = [{"ref": {"column": "i"}, "direction": "desc", "nulls": "first"}]
    assert text_of(orderBy=order).endswith('ORDER BY "i" DESC NULLS FIRST, "relative_key", "version_id" LIMIT 1000')
    no_identity = cq.compile_query(make_request(select=[{"kind": "column", "ref": {"column": "i"}},
                                                        {"kind": "column", "ref": {"column": "s"}}], orderBy=order),
                                   NOID, ASSET_SCOPE, reuse_max_age_minutes=0)
    assert no_identity.chunks[0].query_string.endswith('ORDER BY "i" DESC NULLS FIRST, "c0", "c1" LIMIT 1000')
    assert "ORDER BY" not in text_of()


def test_order_by_alias_uses_generated_alias():
    compiled = compile_body(select=[{"kind": "column", "ref": {"column": "i"}, "as": "total"}],
                            orderBy=[{"alias": "total", "direction": "asc"}])
    assert 'ORDER BY "c0" ASC, "relative_key", "version_id"' in compiled.chunks[0].query_string
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(orderBy=[{"alias": "nope", "direction": "asc"}])


def test_aggregate_order_by_ref_must_be_grouped():
    select = [{"kind": "column", "ref": {"column": "s"}}, {"kind": "aggregate", "fn": "count", "as": "n"}]
    compile_body(mode="aggregate", select=select, groupBy=[{"column": "s"}],
                 orderBy=[{"ref": {"column": "s"}, "direction": "asc"}])
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(mode="aggregate", select=select, groupBy=[{"column": "s"}],
                     orderBy=[{"ref": {"column": "i"}, "direction": "asc"}])


def test_group_by_and_order_by_refuse_wide_columns():
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(mode="aggregate", select=[{"kind": "aggregate", "fn": "count", "as": "n"}],
                     groupBy=[{"column": "arr"}])
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(orderBy=[{"ref": {"column": "m"}, "direction": "asc"}])


def test_limit_inline():
    assert text_of(limit=7).endswith(" LIMIT 7")
    assert compile_body(limit=7).limit == 7


def test_files_mode_identity_projection_file_index():
    compiled = cq.compile_query(make_request(table="file_index", mode="files"), FI, ASSET_SCOPE, reuse_max_age_minutes=0)
    assert compiled.chunks[0].query_string.startswith(
        'SELECT DISTINCT "database_id" AS "c0", "asset_id" AS "c1", "relative_key" AS "c2", "version_id" AS "c3"')


def test_files_mode_identity_projection_extract():
    text = text_of(mode="files")
    assert text.startswith('SELECT DISTINCT "relative_key" AS "c2", "version_id" AS "c3" FROM')
    assert "database_id" not in text and "asset_id" not in text
    without_identity = cq.ResolvedTable("t", GLUE_DATABASE, T.glue_table, "extract", NOID.columns, frozenset(), False)
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.compile_query(make_request(mode="files"), without_identity, ASSET_SCOPE, reuse_max_age_minutes=0)


def test_files_mode_in_place_projects_path():
    compiled = cq.compile_query(make_request(table="p", mode="files"), P, ASSET_SCOPE, reuse_max_age_minutes=0)
    assert compiled.chunks[0].query_string.startswith('SELECT DISTINCT "$path" AS "h2" FROM')
    assert compiled.hidden == {"path": "h2"}


def test_files_mode_order_by_identity_column():
    compiled = cq.compile_query(make_request(table="file_index", mode="files",
                                             orderBy=[{"ref": {"column": "relative_key"}, "direction": "asc"}]),
                                FI, ASSET_SCOPE, reuse_max_age_minutes=0)
    assert 'ORDER BY "c2" ASC, "c0", "c1", "c3"' in compiled.chunks[0].query_string
    with pytest.raises(cq.DataCatalogQueryInvalid):
        cq.compile_query(make_request(table="file_index", mode="files",
                                      orderBy=[{"ref": {"column": "size_bytes"}, "direction": "asc"}]),
                         FI, ASSET_SCOPE, reuse_max_age_minutes=0)


# ---- parameters, determinism and reuse --------------------------------------------------------------------

def test_parameter_over_1024_raises_invalid():
    with pytest.raises(cq.DataCatalogQueryInvalid):
        where_of({"kind": "cmp", "ref": {"column": "s"}, "op": "eq", "literal": "'" * 1000})
    where_of({"kind": "cmp", "ref": {"column": "s"}, "op": "eq", "literal": "x" * 1022})
    with pytest.raises(cq.DataCatalogQueryInvalid):
        where_of({"kind": "cmp", "ref": {"column": "s"}, "op": "eq", "literal": "x" * 1023})
    # a mapKey is at most 256 characters, so even with every quote doubled it renders to at most 514
    assert params_of(where={"kind": "cmp", "ref": {"column": "m", "mapKey": "'" * 256}, "op": "eq",
                            "literal": "x"})[0] == "'" + "''" * 256 + "'"


def test_no_literals_gives_empty_parameters():
    assert params_of() == ()


def test_deterministic_twice():
    request = make_request(where={"kind": "and", "args": [CMP_I_EQ_5, {"kind": "in", "ref": {"column": "s"},
                                                                       "literals": ["b", "a"]}]})
    first = cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=5)
    second = cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=5)
    assert first == second
    assert first.sql_sha256 == second.sql_sha256


def test_reuse_eligibility():
    base = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "size_bytes"}}]}
    eligible = cq.compile_query(make_request(**base), FI, ASSET_SCOPE, reuse_max_age_minutes=5)
    assert eligible.reuse_eligible and eligible.chunks[0].query_string.split(") AND (")[0].endswith("AND '17' <> ''")
    assert not cq.compile_query(make_request(**base), FI, ASSET_SCOPE, reuse_max_age_minutes=0).reuse_eligible
    with_params = cq.compile_query(make_request(**base, where={"kind": "cmp", "ref": {"column": "size_bytes"},
                                                                "op": "eq", "literal": 1}),
                                   FI, ASSET_SCOPE, reuse_max_age_minutes=5)
    assert not with_params.reuse_eligible and "'17'" not in with_params.chunks[0].query_string
    no_generation = cq.CompileScope("asset", DB_KEY, asset_key=ASSET_KEY)
    assert not cq.compile_query(make_request(**base), FI, no_generation, reuse_max_age_minutes=5).reuse_eligible
    assert not cq.compile_query(make_request(**base), FI, _database_scope([K1], 17), reuse_max_age_minutes=5
                                ).reuse_eligible


def test_per_asset_table_reuse_conjunct():
    compiled = compile_body(age=5)
    assert compiled.reuse_eligible
    assert " WHERE (TRUE AND '17' <> '') AND (TRUE)" in compiled.chunks[0].query_string


# ---- the Athena call --------------------------------------------------------------------------------------

def test_start_kwargs_shape():
    qid = "9" * 32
    compiled = compile_body(age=5, where={"kind": "cmp", "ref": {"column": "i"}, "op": "eq", "literal": 5})
    chunk = compiled.chunks[0]
    kwargs = cq.start_query_execution_kwargs(compiled, chunk, query_id=qid, workgroup="wg", glue_database=GLUE_DATABASE,
                                             reuse_max_age_minutes=5)
    assert set(kwargs) == {"QueryString", "WorkGroup", "QueryExecutionContext", "ClientRequestToken",
                           "ExecutionParameters"}
    assert kwargs["QueryExecutionContext"] == {"Catalog": "AwsDataCatalog", "Database": GLUE_DATABASE}
    assert kwargs["ClientRequestToken"] == f"vams-dc-{qid}-0" and 32 <= len(kwargs["ClientRequestToken"]) <= 128
    assert kwargs["ExecutionParameters"] == ["5"]
    assert "ResultConfiguration" not in kwargs and "ResultReuseConfiguration" not in kwargs

    eligible = cq.compile_query(make_request(table="file_index", select=[{"kind": "column", "ref": {"column": "size_bytes"}}]),
                                FI, ASSET_SCOPE, reuse_max_age_minutes=5)
    kwargs = cq.start_query_execution_kwargs(eligible, eligible.chunks[0], query_id=qid, workgroup="wg",
                                             glue_database=GLUE_DATABASE, reuse_max_age_minutes=5)
    assert "ExecutionParameters" not in kwargs
    assert kwargs["ResultReuseConfiguration"] == {"ResultReuseByAgeConfiguration": {"Enabled": True, "MaxAgeInMinutes": 5}}


def test_start_kwargs_token_per_chunk():
    qid = "9" * 32
    compiled = cq.compile_query(_fi_request(), FI, _database_scope(_keys(5001)), reuse_max_age_minutes=0)
    tokens = [cq.start_query_execution_kwargs(compiled, chunk, query_id=qid, workgroup="wg", glue_database="g",
                                              reuse_max_age_minutes=0)["ClientRequestToken"] for chunk in compiled.chunks]
    assert tokens == [f"vams-dc-{qid}-0", f"vams-dc-{qid}-1"]
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.start_query_execution_kwargs(compiled, compiled.chunks[0], query_id="short", workgroup="wg",
                                        glue_database="g", reuse_max_age_minutes=0)


# ---- table resolution -------------------------------------------------------------------------------------

def _glue():
    return boto3.client("glue", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")


def _table_response(version="1"):
    return {"Table": {"Name": "a_x_t", "VersionId": version,
                      "StorageDescriptor": {"Columns": [{"Name": "i", "Type": "bigint"}]}}}


def test_resolve_table_cache():
    client = _glue()
    clock = {"now": 100.0}
    cache = {}
    with Stubber(client) as stubber:
        expected = {"DatabaseName": GLUE_DATABASE, "Name": "a_x_t"}
        stubber.add_response("get_table", _table_response("1"), expected)
        first = cq.resolve_table(client, GLUE_DATABASE, "t", "a_x_t", "extract", cache=cache, now=lambda: clock["now"])
        clock["now"] = 159.0
        second = cq.resolve_table(client, GLUE_DATABASE, "t", "a_x_t", "extract", cache=cache, now=lambda: clock["now"])
        assert second.columns is first.columns
        clock["now"] = 160.0
        stubber.add_response("get_table", _table_response("1"), expected)
        third = cq.resolve_table(client, GLUE_DATABASE, "t", "a_x_t", "extract", cache=cache, now=lambda: clock["now"])
        assert third.columns is first.columns  # the same VersionId keeps the parsed allow-list
        clock["now"] = 300.0
        response = _table_response("2")
        response["Table"]["StorageDescriptor"]["Columns"].append({"Name": "s", "Type": "string"})
        stubber.add_response("get_table", response, expected)
        fourth = cq.resolve_table(client, GLUE_DATABASE, "t", "a_x_t", "extract", cache=cache, now=lambda: clock["now"])
        assert set(fourth.columns) == {"i", "s"}
        stubber.assert_no_pending_responses()


def test_resolve_table_keys_the_cache_by_database_and_table():
    client = _glue()
    cache = {}
    with Stubber(client) as stubber:
        stubber.add_response("get_table", _table_response(), {"DatabaseName": "db1", "Name": "a_x_t"})
        stubber.add_response("get_table", _table_response(), {"DatabaseName": "db2", "Name": "a_x_t"})
        cq.resolve_table(client, "db1", "t", "a_x_t", "extract", cache=cache, now=lambda: 0.0)
        cq.resolve_table(client, "db2", "t", "a_x_t", "extract", cache=cache, now=lambda: 0.0)
        stubber.assert_no_pending_responses()
    assert set(cache) == {("db1", "a_x_t"), ("db2", "a_x_t")}


def test_resolve_table_cache_is_bounded_and_drops_expired_entries_first(monkeypatch):
    monkeypatch.setattr(cq, "TABLE_CACHE_MAX_ENTRIES", 3)
    client = _glue()
    cache = {}
    with Stubber(client) as stubber:
        for index in range(5):
            stubber.add_response("get_table", _table_response(), {"DatabaseName": "db", "Name": f"a_x_t{index}"})
        for index in range(4):
            cq.resolve_table(client, "db", "t", f"a_x_t{index}", "extract", cache=cache, now=lambda i=index: float(i))
        assert len(cache) == 3 and ("db", "a_x_t0") not in cache  # the oldest went first
        # an entry past its age goes before any live one
        cq.resolve_table(client, "db", "t", "a_x_t4", "extract", cache=cache, now=lambda: 61.5)
        assert ("db", "a_x_t4") in cache and ("db", "a_x_t1") not in cache and len(cache) <= 3
        stubber.assert_no_pending_responses()


def test_resolve_table_flags_and_expected_name():
    client = _glue()
    with Stubber(client) as stubber:
        response = _table_response()
        response["Table"]["StorageDescriptor"]["Columns"] += [{"Name": "relative_key", "Type": "string"},
                                                              {"Name": "version_id", "Type": "string"}]
        stubber.add_response("get_table", response, {"DatabaseName": "d", "Name": "a_x_t"})
        table = cq.resolve_table(client, "d", "t", "a_x_t", "extract", time_columns=frozenset({"i"}),
                                 expected_glue_table="a_x_t", cache={})
        assert table.has_identity and table.time_columns == {"i"} and table.source == "extract"
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.resolve_table(client, "d", "t", "a_x_t", "extract", expected_glue_table="other", cache={})
