# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The time-bucket projection: the model rules, the exact floor arithmetic for integer columns, date_trunc for
timestamp columns, grouping by position, the self-check and the bucket-count warning."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from models.addon.assetDataCatalog import DataCatalogQueryBodyError, parse_query_body

from .dataCatalogDslStrategies import ASSET_SCOPE, GLUE_DATABASE, T

pytestmark = pytest.mark.unit

AVG_I = {"kind": "aggregate", "fn": "avg", "ref": {"column": "i"}, "as": "mean"}
MAX_D = {"kind": "aggregate", "fn": "max", "ref": {"column": "d"}, "as": "top"}


def bucket(column="i", **extra):
    return {"kind": "bucket", "ref": {"column": column}, "as": "t", **extra}


def body(select, **fields):
    return {"table": "t", "mode": "aggregate", "select": select, **fields}


def compile_body(raw):
    request, _ = parse_query_body(json.dumps(raw))
    return cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=0)


def text(raw):
    return compile_body(raw).chunks[0].query_string


# ---- the model --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw", [
    {"table": "t", "select": [bucket(width=10)]},                                    # rows mode
    body([bucket(width=10), bucket(width=20)] + [AVG_I]),                             # two buckets
    body([bucket(width=0), AVG_I]),                                                   # width below 1
    body([bucket(width=2 ** 53 + 1), AVG_I]),                                         # width above the bound
    body([bucket(width="10"), AVG_I]),                                                # not an integer
    body([bucket(width=True), AVG_I]),                                                # a boolean
    body([bucket(width=2, unit="hour"), AVG_I]),                                      # a unit takes width 1
    body([bucket(unit="week"), AVG_I]),                                               # unknown unit
    body([{"kind": "bucket", "ref": {"column": "m", "mapKey": "k"}, "as": "t"}, AVG_I]),  # a map key
    body([{"kind": "bucket", "ref": {"column": "i"}}, AVG_I]),                        # no alias
])
def test_the_model_refuses(raw):
    with pytest.raises(DataCatalogQueryBodyError):
        parse_query_body(json.dumps(raw))


# ---- the compiler -----------------------------------------------------------------------------------------------

def test_integer_bucket_is_an_exact_floor_and_grouped_by_position():
    sql = text(body([bucket(width=1000000000), AVG_I]))
    assert sql == ('SELECT ("i" - ((("i" % 1000000000) + 1000000000) % 1000000000)) AS "c0", avg("i") AS "c1" '
                   f'FROM "{GLUE_DATABASE}"."{T.glue_table}" WHERE (TRUE) AND (TRUE) GROUP BY 1 LIMIT 1000')


def test_the_floor_is_right_below_zero():
    # Trino's % keeps the sign of the dividend, as C does; this reproduces it to check the expression.
    def trino_mod(a, b):
        return a - b * int(a / b)
    for value in (-2500, -1000, -1, 0, 1, 999, 1000, 2500):
        width = 1000
        start = value - trino_mod(trino_mod(value, width) + width, width)
        assert start == (value // width) * width


def test_width_one_is_the_column_itself():
    assert text(body([bucket(width=1), AVG_I])).startswith('SELECT "i" AS "c0", avg("i")')


def test_timestamp_bucket_uses_date_trunc():
    sql = text(body([bucket("ts", unit="hour"), AVG_I]))
    assert sql.startswith('SELECT date_trunc(\'hour\', "ts") AS "c0", avg("i") AS "c1"')
    assert sql.endswith("GROUP BY 1 LIMIT 1000")


@pytest.mark.parametrize("raw", [
    body([bucket("ts"), AVG_I]),                         # timestamp without a unit
    body([bucket("i", unit="hour"), AVG_I]),             # integer with a unit
    body([bucket("s", width=10), AVG_I]),                # a string column
    body([bucket("d", width=10), AVG_I]),                # a double column
    body([bucket("nope", width=10), AVG_I]),             # unknown column
])
def test_the_compiler_refuses(raw):
    with pytest.raises(cq.DataCatalogQueryInvalid):
        compile_body(raw)


def test_bucket_with_group_by_lists_the_group_then_the_bucket():
    raw = body([{"kind": "column", "ref": {"column": "s"}}, bucket(width=60), AVG_I], groupBy=[{"column": "s"}],
               orderBy=[{"alias": "t", "direction": "asc"}])
    sql = text(raw)
    assert 'GROUP BY "s", 2 ORDER BY "c1" ASC' in sql


def test_several_aggregates_per_bucket():
    compiled = compile_body(body([bucket(width=60), AVG_I, MAX_D,
                                  {"kind": "aggregate", "fn": "min", "ref": {"column": "d"}, "as": "low"}]))
    assert [c["name"] for c in compiled.columns] == ["t", "mean", "top", "low"]
    assert compiled.columns[0]["type"] == "bigint"


def test_bucket_and_time_range_parameters():
    raw = body([bucket(width=10), AVG_I],
               where={"kind": "timeRange", "ref": {"column": "i"}, "from": 0, "to": 100})
    compiled = compile_body(raw)
    assert compiled.chunks[0].parameters == ("0", "100")
    assert "buckets:overLimit" not in compiled.warnings


def test_too_many_buckets_for_the_limit_warns():
    raw = body([bucket(width=1), AVG_I], limit=10,
               where={"kind": "timeRange", "ref": {"column": "i"}, "from": 0, "to": 100})
    assert "buckets:overLimit" in compile_body(raw).warnings


def test_self_check_refuses_a_changed_width(monkeypatch):
    original = cq._Compiler._bucket

    def tampered(self, item, where):
        sql, kind = original(self, item, where)
        return sql.replace("% 60)", "% 61)", 1), kind

    monkeypatch.setattr(cq._Compiler, "_bucket", tampered)
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        compile_body(body([bucket(width=60), AVG_I]))


def test_a_percent_outside_a_bucket_is_still_refused_by_the_self_check(monkeypatch):
    original = cq._Compiler._aggregate

    def tampered(self, item, where):
        sql, kind = original(self, item, where)
        return f"({sql} % 2)", kind

    monkeypatch.setattr(cq._Compiler, "_aggregate", tampered)
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        compile_body(body([AVG_I]))


def test_one_series_per_recording_over_a_logical_table():
    from . import test_dataCatalogQueryCompiler_union as u
    req = u.request(mode="aggregate", groupBy=[{"column": "asset_id"}],
                    select=[{"kind": "column", "ref": {"column": "asset_id"}},
                            {"kind": "bucket", "ref": {"column": "log_time_ns"}, "width": 10 ** 9, "as": "t"},
                            {"kind": "aggregate", "fn": "avg", "ref": {"column": "ax"}, "as": "ax_avg"}],
                    orderBy=[{"alias": "t", "direction": "asc"}])
    plan = u.plan(req, [u.asset("rec-1"), u.asset("rec-2")])
    sql = u.compile_plan(req, plan).chunks[0].query_string
    assert '"log_time_ns" % 1000000000' in sql and "UNION ALL" in sql
    assert 'GROUP BY "asset_id", 2 ORDER BY "c1" ASC' in sql
