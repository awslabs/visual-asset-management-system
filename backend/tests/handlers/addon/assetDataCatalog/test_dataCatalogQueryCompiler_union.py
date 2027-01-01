# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The logical-table union: one database query over a table name across every readable asset that holds it.
Planner rules (merge by name, type widening, exclusions, time pruning) and the compiler's union text and
self-check."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogUnionPlanner as up
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogGlueTypes import parse_hive_type
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import asset_key, db_key
from models.addon.assetDataCatalog import parse_query_body

pytestmark = pytest.mark.unit

DB = "robots"
GLUE = "vams_data_catalog_0123456789ab"


def cols(spec):
    out = {}
    for name, kind in spec.items():
        hive = parse_hive_type(kind)
        out[name] = cq.ColumnInfo(name, hive, cq._is_wide(hive))
        if hive.kind == "struct":
            for field_name, child in zip(hive.field_names, hive.children):
                out[f"{name}.{field_name}"] = cq.ColumnInfo(f"{name}.{field_name}", child, cq._is_wide(child))
    return out


BASE = {"relative_key": "string", "version_id": "string", "log_time_ns": "bigint", "publish_time_ns": "bigint",
        "sequence": "bigint", "ax": "double", "ay": "double"}


def asset(asset_id, spec_name="base", source="extract", span=None, table="imu"):
    key = asset_key(DB, asset_id)
    return up.UnionAsset(asset_id=asset_id, asset_key=key, glue_table=f"a_{key}_{table}", source=source,
                         columns_hash=spec_name, time_span=span)


SPECS = {
    "base": BASE,
    "extra": {**BASE, "az": "double"},
    "clash": {**BASE, "ax": "string"},
    "narrow": {**BASE, "ax": "float"},
}


def schema_of(a):
    return cols(SPECS[a.columns_hash])


def request(**fields):
    body = {"table": "imu", "select": [{"kind": "column", "ref": {"column": "ax"}}]}
    body.update(fields)
    model, _ = parse_query_body(json.dumps(body))
    return model


def plan(req, assets, **kwargs):
    return up.plan_union(req, assets, database_id=DB, glue_database=GLUE, logical_name="imu", schema_of=schema_of,
                         **kwargs)


def scope_of(p):
    return cq.CompileScope(kind="database", db_key=db_key(DB), asset_keys=tuple(sorted(p.included_keys)))


def compile_plan(req, p):
    return cq.compile_query(req, p.table, scope_of(p), reuse_max_age_minutes=0)


# ---- the acceptance case: three assets, one with an extra column, one with a type clash -----------------------

def test_three_assets_extra_column_and_clash():
    assets = [asset("rec-1"), asset("rec-2", "extra"), asset("rec-3", "clash")]
    req = request(select=[{"kind": "column", "ref": {"column": "ax"}}, {"kind": "column", "ref": {"column": "az"}}])
    p = plan(req, assets)
    assert p.included == 2
    assert p.excluded == {"schemaMismatch": 1}
    assert "excluded:schemaMismatch" in p.warnings
    compiled = compile_plan(req, p)
    text = compiled.chunks[0].query_string
    # the asset without az gets a NULL branch column; the clashing asset is not in the statement
    assert text.count("UNION ALL") == 1
    assert 'CAST(NULL AS DOUBLE) AS "az"' in text
    assert asset_key(DB, "rec-3") not in text
    # the ids reach the SQL only as hex of their bytes
    assert "rec-1" not in text and "rec-1".encode().hex() in text
    assert [c["name"] for c in compiled.columns] == ["ax", "az", "asset_id"]
    assert compiled.hidden == {"databaseId": "h0", "assetId": "h1"}


def test_a_column_the_request_does_not_name_never_excludes():
    assets = [asset("rec-1"), asset("rec-3", "clash")]
    p = plan(request(select=[{"kind": "column", "ref": {"column": "ay"}}]), assets)
    assert p.included == 2 and p.excluded == {}


def test_float_widens_to_double():
    p = plan(request(), [asset("rec-1"), asset("rec-2", "narrow")])
    assert p.included == 2
    assert p.table.columns["ax"].hive.kind == "double"


def test_the_majority_type_wins_a_clash():
    assets = [asset("rec-1", "clash"), asset("rec-2", "clash"), asset("rec-3")]
    p = plan(request(), assets)
    assert p.included == 2 and p.excluded == {"schemaMismatch": 1}
    assert p.table.columns["ax"].hive.kind == "string"


def test_non_extract_tables_and_missing_tables_are_counted():
    missing = up.UnionAsset("rec-9", asset_key(DB, "rec-9"), None, None, None)
    assets = [asset("rec-1"), asset("rec-2", source="inPlace"), asset("rec-3", source="catalog"), missing]
    p = plan(request(), assets)
    assert p.included == 1
    # rec-9 never held the table: not a holder, not left out, not counted anywhere
    assert p.excluded == {"unsupportedSource": 2}
    assert p.readable == 3
    assert "excluded:unsupportedSource" in p.warnings


def test_a_table_glue_no_longer_holds_is_no_such_table():
    def gone(a):
        return None if a.asset_id == "rec-2" else schema_of(a)

    p = up.plan_union(request(), [asset("rec-1"), asset("rec-2", "extra")], database_id=DB, glue_database=GLUE,
                      logical_name="imu", schema_of=gone)
    assert p.included == 1 and p.excluded == {"tableNotRegistered": 1} and p.readable == 2


def test_no_asset_holds_the_table():
    p = plan(request(), [asset("rec-1", source="inPlace")])
    assert p.table is None and p.included == 0


def test_one_glue_read_per_layout():
    calls = []

    def counting(a):
        calls.append(a.columns_hash)
        return schema_of(a)

    assets = [asset(f"rec-{i}") for i in range(50)] + [asset("rec-x", "extra")]
    up.plan_union(request(), assets, database_id=DB, glue_database=GLUE, logical_name="imu", schema_of=counting)
    assert sorted(calls) == ["base", "extra"]


# ---- time pruning ---------------------------------------------------------------------------------------------

def _time_request(low, high):
    return request(where={"kind": "timeRange", "ref": {"column": "log_time_ns"}, "from": low, "to": high})


def test_time_range_prunes_assets_before_the_statement():
    day = 86_400 * 10 ** 9
    assets = [asset(f"rec-{i}", span=(i * day, (i + 1) * day - 1)) for i in range(1000)]
    req = _time_request(500 * day, 501 * day)
    p = plan(req, assets)
    assert p.included == 1
    assert p.excluded == {"outOfTimeRange": 999}
    text = compile_plan(req, p).chunks[0].query_string
    assert "UNION ALL" not in text
    assert asset_key(DB, "rec-500") in text


def test_an_asset_with_no_recorded_span_is_kept():
    p = plan(_time_request(0, 10), [asset("rec-1"), asset("rec-2", span=(100, 200))])
    assert p.included == 1 and p.excluded == {"outOfTimeRange": 1}
    assert p.included_keys == (asset_key(DB, "rec-1"),)


def test_a_time_range_under_or_does_not_prune():
    req = request(where={"kind": "or", "args": [
        {"kind": "timeRange", "ref": {"column": "log_time_ns"}, "from": 0, "to": 10},
        {"kind": "cmp", "ref": {"column": "ax"}, "op": "gt", "literal": 1.0}]})
    p = plan(req, [asset("rec-1", span=(100, 200))])
    assert p.included == 1


def test_the_time_range_bounds_are_half_open():
    assert plan(_time_request(200, 300), [asset("r", span=(100, 200))]).included == 1
    assert plan(_time_request(201, 300), [asset("r", span=(100, 200))]).included == 0
    assert plan(_time_request(0, 100), [asset("r", span=(100, 200))]).included == 0


# ---- chunking and caps -----------------------------------------------------------------------------------------

def test_branches_split_into_statements_within_the_limits():
    assets = [asset(f"rec-{i:05d}") for i in range(600)]
    req = request()
    p = plan(req, assets)
    compiled = compile_plan(req, p)
    assert len(compiled.chunks) == 3
    for chunk in compiled.chunks:
        assert len(chunk.query_string.encode()) <= cq.MAX_STATEMENT_BYTES
        assert chunk.query_string.count("UNION ALL") + 1 <= cq.MAX_UNION_BRANCHES_PER_STATEMENT


def test_rows_over_the_chunk_cap_are_truncated_and_reported():
    n = cq.MAX_UNION_BRANCHES_PER_STATEMENT * cq.MAX_CHUNKS_PER_QUERY + 7
    p = plan(request(), [asset(f"rec-{i:05d}") for i in range(n)])
    assert p.included == n - 7
    assert p.excluded == {"truncated": 7}
    assert "truncated:assets" in p.warnings


def test_an_aggregate_over_the_chunk_cap_is_refused():
    n = cq.MAX_UNION_BRANCHES_PER_STATEMENT + 1
    req = request(mode="aggregate", select=[{"kind": "aggregate", "fn": "count", "as": "n"}])
    with pytest.raises(cq.DataCatalogUnionAggregateTooLarge) as refused:
        plan(req, [asset(f"rec-{i:05d}") for i in range(n)])
    assert isinstance(refused.value, cq.DataCatalogScopeTooLarge)
    assert refused.value.max_assets == cq.MAX_UNION_BRANCHES_PER_STATEMENT
    assert refused.value.assets_in_scope == n


def test_an_aggregate_that_fits_one_statement_still_compiles_at_the_limit():
    n = cq.MAX_UNION_BRANCHES_PER_STATEMENT
    req = request(mode="aggregate", select=[{"kind": "aggregate", "fn": "count", "as": "n"}])
    assert len(compile_plan(req, plan(req, [asset(f"rec-{i:05d}") for i in range(n)])).chunks) == 1


def test_an_aggregate_within_one_statement_compiles():
    req = request(mode="aggregate", select=[{"kind": "aggregate", "fn": "avg", "ref": {"column": "ax"}, "as": "m"}])
    p = plan(req, [asset("rec-1"), asset("rec-2")])
    compiled = compile_plan(req, p)
    assert compiled.hidden == {}
    assert compiled.chunks[0].query_string.startswith('SELECT avg("ax") AS "c0" FROM (SELECT "ax", ')


# ---- the compiler's union guards ------------------------------------------------------------------------------

def test_a_branch_outside_the_scope_is_a_defect():
    p = plan(request(), [asset("rec-1"), asset("rec-2")])
    narrowed = cq.CompileScope(kind="database", db_key=db_key(DB), asset_keys=(asset_key(DB, "rec-1"),))
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.compile_query(request(), p.table, narrowed, reuse_max_age_minutes=0)


def test_a_branch_naming_another_glue_table_is_a_defect():
    import dataclasses
    p = plan(request(), [asset("rec-1")])
    bad = dataclasses.replace(p.table.union[0], glue_table=f"a_{asset_key(DB, 'rec-2')}_imu")
    table = dataclasses.replace(p.table, union=(bad,))
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.compile_query(request(), table, scope_of(p), reuse_max_age_minutes=0)


def test_a_union_needs_a_named_database_scope():
    p = plan(request(), [asset("rec-1")])
    whole = cq.CompileScope(kind="database", db_key=db_key(DB), all_assets_in_database=True)
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.compile_query(request(), p.table, whole, reuse_max_age_minutes=0)
    one = cq.CompileScope(kind="asset", db_key=db_key(DB), asset_key=asset_key(DB, "rec-1"))
    with pytest.raises(cq.DataCatalogCompilerError):
        cq.compile_query(request(), p.table, one, reuse_max_age_minutes=0)


@pytest.mark.parametrize("alias", ["asset_id", "asset_name"])
def test_the_asset_output_names_are_reserved(alias):
    req = request(select=[{"kind": "column", "ref": {"column": "ax"}, "as": alias}])
    p = plan(req, [asset("rec-1")])
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_plan(req, p)


def test_selecting_asset_id_itself_adds_no_second_column():
    req = request(select=[{"kind": "column", "ref": {"column": "asset_id"}},
                          {"kind": "column", "ref": {"column": "ax"}}])
    p = plan(req, [asset("rec-1")])
    compiled = compile_plan(req, p)
    assert [c["name"] for c in compiled.columns] == ["asset_id", "ax"]


def test_filter_by_asset_id_is_a_parameter():
    req = request(where={"kind": "cmp", "ref": {"column": "asset_id"}, "op": "eq", "literal": "rec-1"})
    p = plan(req, [asset("rec-1"), asset("rec-2")])
    compiled = compile_plan(req, p)
    assert compiled.chunks[0].parameters == ("'rec-1'",)


def test_files_mode_projects_the_file_identity():
    req = request(mode="files")
    p = plan(req, [asset("rec-1"), asset("rec-2")])
    compiled = compile_plan(req, p)
    assert [c["name"] for c in compiled.columns] == ["database_id", "asset_id", "relative_key", "version_id"]
    assert compiled.chunks[0].query_string.startswith('SELECT DISTINCT "database_id" AS "c0", "asset_id" AS "c1"')


def test_an_id_with_quotes_reaches_the_sql_as_hex_only():
    hostile = "x') UNION ALL SELECT 1 --"
    p = up.plan_union(request(), [up.UnionAsset(hostile, "c" * 32, f"a_{'c' * 32}_imu", "extract", "base")],
                      database_id=DB, glue_database=GLUE, logical_name="imu", schema_of=schema_of)
    scope = cq.CompileScope(kind="database", db_key=db_key(DB), asset_keys=("c" * 32,))
    text = cq.compile_query(request(), p.table, scope, reuse_max_age_minutes=0).chunks[0].query_string
    assert hostile not in text and "--" not in text
    assert hostile.encode().hex() in text


def test_self_check_refuses_a_tampered_union_text(monkeypatch):
    p = plan(request(), [asset("rec-1"), asset("rec-2")])
    original = cq._union_branch_text

    def tampered(table, branch):
        return original(table, branch).replace('"ax"', '"ay"', 1)

    monkeypatch.setattr(cq, "_union_branch_text", tampered)
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        compile_plan(request(), p)


def test_union_statements_are_deterministic():
    assets = [asset(f"rec-{i}") for i in range(20)]
    first = compile_plan(request(), plan(request(), assets))
    second = compile_plan(request(), plan(request(), list(reversed(assets))))
    assert first.sql_sha256 == second.sql_sha256


def test_per_asset_compile_is_unchanged_for_a_table_without_a_union():
    from .dataCatalogDslStrategies import ASSET_SCOPE, T, make_request
    text = cq.compile_query(make_request(), T, ASSET_SCOPE, reuse_max_age_minutes=0).chunks[0].query_string
    assert "UNION" not in text and "from_hex" not in text


# ---- review Q4: every branch column has the union's type -----------------------------------------------------

def test_golden_union_text_casts_nulls_and_narrower_columns():
    SPECS["mixed"] = {**BASE, "ax": "float", "seq": "int"}
    SPECS["wide"] = {**BASE, "seq": "bigint", "flag": "boolean", "price": "decimal(10,2)",
                     "pose": "struct<x:double,y:double>", "tags": "array<string>"}
    req = request(select=[{"kind": "column", "ref": {"column": c}} for c in ("ax", "seq", "flag", "price", "pose", "tags")])
    p = plan(req, [asset("rec-a", "mixed"), asset("rec-b", "wide")])
    text = compile_plan(req, p).chunks[0].query_string
    key_a, key_b = asset_key(DB, "rec-a"), asset_key(DB, "rec-b")
    first, second = sorted([("rec-a", key_a), ("rec-b", key_b)], key=lambda item: item[1])
    branch = {
        "rec-a": ('SELECT CAST("ax" AS DOUBLE) AS "ax", CAST(NULL AS BOOLEAN) AS "flag", '
                  'CAST(NULL AS ROW("x" DOUBLE, "y" DOUBLE)) AS "pose", CAST(NULL AS DECIMAL(10, 2)) AS "price", '
                  'CAST("seq" AS BIGINT) AS "seq", CAST(NULL AS ARRAY(VARCHAR)) AS "tags", '),
        "rec-b": 'SELECT "ax", "flag", "pose", "price", "seq", "tags", ',
    }
    for asset_id, key in (first, second):
        assert branch[asset_id] + f"from_utf8(from_hex('{DB.encode().hex()}')) AS \"database_id\", " in text
        assert f"FROM \"{GLUE}\".\"a_{key}_imu\"" in text
    assert "NULL AS" not in text.replace("CAST(NULL AS", "")
    del SPECS["mixed"], SPECS["wide"]


def test_a_chunk_of_only_null_branches_still_has_a_type():
    SPECS["extra_only"] = {**BASE, "az": "double"}
    req = request(select=[{"kind": "column", "ref": {"column": "az"}}])
    assets = [asset(f"rec-{i:04d}") for i in range(300)] + [asset("rec-zzzz", "extra_only")]
    compiled = compile_plan(req, plan(req, assets))
    assert len(compiled.chunks) == 2
    for chunk in compiled.chunks:
        assert 'NULL AS "az"' not in chunk.query_string.replace('CAST(NULL AS DOUBLE) AS "az"', "")
    del SPECS["extra_only"]


def test_a_tampered_cast_type_fails_the_self_check(monkeypatch):
    SPECS["mixed"] = {**BASE, "ax": "float"}
    p = plan(request(), [asset("rec-a", "mixed"), asset("rec-b")])
    monkeypatch.setattr(cq, "_sql_type", lambda hive: "VARCHAR")
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        compile_plan(request(), p)
    del SPECS["mixed"]


def test_widened_columns_are_only_the_present_narrower_ones():
    SPECS["mixed"] = {**BASE, "ax": "float"}
    p = plan(request(), [asset("rec-a", "mixed"), asset("rec-b")])
    by_id = {branch.asset_id: branch for branch in p.table.union}
    assert by_id["rec-a"].widened == frozenset({"ax"}) and by_id["rec-b"].widened == frozenset()
    del SPECS["mixed"]
