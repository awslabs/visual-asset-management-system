# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixtures, golden cases and (for the property tests) strategies of the Asset Data Catalog query compiler.

This is not a test module. ``test_dataCatalogQueryCompiler.py`` and the C13 and property tests import it.
"""

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogGlueTypes as glue
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogQueryCompiler import (
    ColumnInfo, CompileScope, ResolvedTable)
from models.addon.assetDataCatalog import DataCatalogQueryRequestModel, parse_query_body

DB_KEY = "a" * 32
ASSET_KEY = "b" * 32
GLUE_DATABASE = "vams_data_catalog_0123456789ab"


def _columns(spec: Dict[str, str]) -> Dict[str, ColumnInfo]:
    allow: Dict[str, ColumnInfo] = {}

    def add(path, hive):
        allow[path] = ColumnInfo(path, hive, hive.kind in ("array", "map", "struct", "binary"))
        if hive.kind == "struct":
            for name, child in zip(hive.field_names, hive.children):
                add(f"{path}.{name}", child)

    for name, text in spec.items():
        add(name, glue.parse_hive_type(text))
    return allow


T_SPEC = {"i": "bigint", "t": "tinyint", "d": "double", "n": "decimal(10,2)", "s": "string", "b": "boolean",
          "dt": "date", "ts": "timestamp", "arr": "array<string>", "m": "map<string,string>",
          "st": "struct<f1:struct<f2:int>>", "bin": "binary", "relative_key": "string", "version_id": "string",
          "mi": "map<string,bigint>", "ai": "array<bigint>"}
T = ResolvedTable("t", GLUE_DATABASE, f"a_{'b' * 32}_t", "extract", _columns(T_SPEC), frozenset({"i"}), True)

FI_SPEC = {"database_id": "string", "asset_id": "string", "relative_key": "string", "version_id": "string",
           "file_name": "string", "extension": "string", "format": "string", "size_bytes": "bigint",
           "last_modified": "timestamp", "content_identity": "string", "table_names": "array<string>",
           "record_count": "bigint", "start_time_ns": "bigint", "end_time_ns": "bigint",
           "topics": "array<string>", "message_count": "bigint", "schema_hash": "string",
           "cataloged_at": "timestamp"}
FI = ResolvedTable("file_index", GLUE_DATABASE, "file_index", "extract", _columns(FI_SPEC), frozenset(), True)

# An in-place table (no identity columns) and a table without identity.
P = ResolvedTable("p", GLUE_DATABASE, f"a_{'b' * 32}_p", "inPlace", _columns({"x": "bigint", "y": "string"}),
                  frozenset(), False)
NOID = ResolvedTable("t", GLUE_DATABASE, f"a_{'b' * 32}_t", "extract", _columns({"i": "bigint", "s": "string"}),
                     frozenset(), False)

ASSET_SCOPE = CompileScope("asset", DB_KEY, asset_key=ASSET_KEY, generation=17)


def make_request(**fields: Any) -> DataCatalogQueryRequestModel:
    body = {"table": "t", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    body.update(fields)
    model, _ = parse_query_body(json.dumps(body))
    return model


CMP_I_EQ_5 = {"kind": "cmp", "ref": {"column": "i"}, "op": "eq", "literal": 5}


@dataclass(frozen=True)
class GoldenCase:
    id: str
    request: Dict[str, Any]
    table: ResolvedTable
    scope: CompileScope
    reuse_max_age_minutes: int
    text: str
    parameters: Tuple[str, ...]


def _col(name: str, **extra: Any) -> Dict[str, Any]:
    return {"kind": "column", "ref": {"column": name, **extra}}


def _case(case_id: str, request: Dict[str, Any], text: str, parameters: Tuple[str, ...] = (),
          table: ResolvedTable = T, scope: CompileScope = ASSET_SCOPE, age: int = 0) -> GoldenCase:
    return GoldenCase(case_id, request, table, scope, age, text, parameters)


PREFIX = 'SELECT substr("s", 1, 2048) AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (' % (GLUE_DATABASE, T.glue_table)
S0 = {"table": "t", "select": [_col("s")]}
I0 = {"table": "t", "select": [_col("i")]}
HEAD_I = 'SELECT "i" AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (' % (GLUE_DATABASE, T.glue_table)
TAIL = ") LIMIT 1000"


def _where_i(where: Dict[str, Any], expression: str, parameters: Tuple[str, ...], case_id: str) -> GoldenCase:
    return _case(case_id, {**I0, "where": where}, HEAD_I + expression + TAIL, parameters)


def _where_s(where: Dict[str, Any], expression: str, parameters: Tuple[str, ...], case_id: str) -> GoldenCase:
    return _case(case_id, {**S0, "where": where}, PREFIX + expression + TAIL, parameters)


def _cmp(column: str, op: str, literal: Any, **ref: Any) -> Dict[str, Any]:
    return {"kind": "cmp", "ref": {"column": column, **ref}, "op": op, "literal": literal}


_DATE = {"kind": "date", "value": "2026-01-02"}
_TS = {"kind": "timestamp", "value": "2026-01-02T05:04:05.678+02:00"}
_DEC = {"kind": "decimal", "value": "1.50"}

GOLDEN_CASES: List[GoldenCase] = [
    _case("skeleton:fi-asset",
          {"table": "file_index", "select": [_col("relative_key")]},
          f'SELECT substr("relative_key", 1, 2048) AS "c0" FROM "{GLUE_DATABASE}"."file_index" '
          f"WHERE (\"db_key\" = '{DB_KEY}' AND \"asset_key\" = '{ASSET_KEY}') AND (TRUE) LIMIT 1000",
          table=FI),
    _where_i(_cmp("i", "eq", 5), '"i" = ?', ("5",), "cmp:int"),
    _where_i(_cmp("t", "lt", 5), '"t" < ?', ("5",), "cmp:tinyint"),
    _where_i(_cmp("d", "eq", 5), '"d" = ?', ("DOUBLE '5.0'",), "cmp:double-from-int"),
    _where_i(_cmp("d", "eq", 0.1), '"d" = ?', ("DOUBLE '0.1'",), "cmp:double"),
    _where_i(_cmp("n", "eq", _DEC), '"n" = ?', ("DECIMAL '1.50'",), "cmp:decimal"),
    _where_i(_cmp("n", "ge", 3), '"n" >= ?', ("DECIMAL '3'",), "cmp:decimal-from-int"),
    _where_i(_cmp("s", "eq", "it's"), '"s" = ?', ("'it''s'",), "cmp:string-quote"),
    _where_i(_cmp("s", "ne", "a\\b"), '"s" <> ?', ("'a\\b'",), "cmp:string-backslash"),
    _where_i(_cmp("b", "eq", True), '"b" = ?', ("TRUE",), "cmp:boolean"),
    _where_i(_cmp("dt", "gt", _DATE), '"dt" > ?', ("DATE '2026-01-02'",), "cmp:date"),
    _where_i(_cmp("ts", "le", _TS), '"ts" <= ?', ("TIMESTAMP '2026-01-02 03:04:05.678'",), "cmp:timestamp"),
    _where_i({"kind": "in", "ref": {"column": "i"}, "literals": [1, 2, 3]}, '"i" IN (?, ?, ?)', ("1", "2", "3"),
             "inbetween:in"),
    _where_i({"kind": "in", "ref": {"column": "s"}, "literals": ["a"], "negate": True}, '"s" NOT IN (?)',
             ("'a'",), "inbetween:not-in"),
    _where_i({"kind": "between", "ref": {"column": "i"}, "literals": [1, 9]}, '("i" BETWEEN ? AND ?)',
             ("1", "9"), "inbetween:between"),
    _where_i({"kind": "null", "ref": {"column": "s"}}, '"s" IS NULL', (), "inbetween:null"),
    _where_i({"kind": "null", "ref": {"column": "s"}, "negate": True}, '"s" IS NOT NULL', (), "inbetween:not-null"),
    _where_i({"kind": "not", "arg": CMP_I_EQ_5}, 'NOT ("i" = ?)', ("5",), "inbetween:not"),
    _where_i({"kind": "and", "args": [CMP_I_EQ_5, _cmp("s", "eq", "x")]}, '"i" = ? AND "s" = ?', ("5", "'x'"),
             "inbetween:and"),
    _where_i({"kind": "or", "args": [CMP_I_EQ_5, {"kind": "and", "args": [_cmp("s", "eq", "x"), _cmp("b", "eq", False)]}]},
             '"i" = ? OR ("s" = ? AND "b" = ?)', ("5", "'x'", "FALSE"), "inbetween:or-nested"),
    _where_i({"kind": "text", "ref": {"column": "s"}, "op": "startsWith", "literal": "50%_\\"},
             "\"s\" LIKE ? ESCAPE '\\'", (r"'50\%\_\\%'",), "text:starts-with"),
    _where_i({"kind": "text", "ref": {"column": "s"}, "op": "endsWith", "literal": "a_"},
             "\"s\" LIKE ? ESCAPE '\\'", (r"'%a\_'",), "text:ends-with"),
    _where_i({"kind": "text", "ref": {"column": "s"}, "op": "contains", "literal": "t's"},
             'strpos("s", ?) > 0', ("'t''s'",), "text:contains"),
    _where_i({"kind": "arrayContains", "ref": {"column": "arr"}, "literal": "x"}, 'contains("arr", ?)', ("'x'",),
             "array:contains"),
    _where_i({"kind": "arrayContains", "ref": {"column": "ai"}, "literal": 7}, 'contains("ai", ?)', ("7",),
             "array:contains-int"),
    _where_i(_cmp("m", "eq", "v", mapKey="k"), 'element_at("m", ?) = ?', ("'k'", "'v'"), "map:string"),
    _where_i(_cmp("m", "gt", 5, mapKey="k"), 'TRY_CAST(element_at("m", ?) AS BIGINT) > ?', ("'k'", "5"),
             "map:try-cast-bigint"),
    _where_i(_cmp("m", "gt", 0.5, mapKey="k"), 'TRY_CAST(element_at("m", ?) AS DOUBLE) > ?',
             ("'k'", "DOUBLE '0.5'"), "map:try-cast-double"),
    _where_i({"kind": "in", "ref": {"column": "m", "mapKey": "k"}, "literals": [1, 2.5]},
             'TRY_CAST(element_at("m", ?) AS DOUBLE) IN (?, ?)', ("'k'", "DOUBLE '1.0'", "DOUBLE '2.5'"),
             "map:try-cast-in"),
    _where_i(_cmp("mi", "eq", 7, mapKey="k"), 'element_at("mi", ?) = ?', ("'k'", "7"), "map:bigint-values"),
    _where_i({"kind": "cmp", "ref": {"column": "st", "field": ["f1", "f2"]}, "op": "eq", "literal": 1},
             '"st"."f1"."f2" = ?', ("1",), "struct:path"),
    _where_i({"kind": "timeRange", "ref": {"column": "ts"}, "from": {"kind": "timestamp", "value": "2026-01-01T00:00:00Z"},
              "to": {"kind": "timestamp", "value": "2026-02-01T00:00:00Z"}},
             '("ts" >= ? AND "ts" < ?)', ("TIMESTAMP '2026-01-01 00:00:00.000'", "TIMESTAMP '2026-02-01 00:00:00.000'"),
             "timerange:timestamp"),
    _where_i({"kind": "timeRange", "ref": {"column": "i"}, "from": 10, "to": 20}, '("i" >= ? AND "i" < ?)',
             ("10", "20"), "timerange:integer-time-column"),
    _case("aggregate:count-star",
          {"table": "t", "mode": "aggregate", "select": [{"kind": "aggregate", "fn": "count", "as": "n"}]},
          'SELECT count(*) AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) LIMIT 1000' % (GLUE_DATABASE, T.glue_table)),
    _case("aggregate:count-distinct",
          {"table": "t", "mode": "aggregate",
           "select": [{"kind": "aggregate", "fn": "countDistinct", "ref": {"column": "s"}, "as": "n"}]},
          'SELECT approx_distinct("s") AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) LIMIT 1000'
          % (GLUE_DATABASE, T.glue_table)),
    _case("aggregate:group-and-order",
          {"table": "t", "mode": "aggregate", "limit": 50,
           "select": [_col("s"), {"kind": "aggregate", "fn": "sum", "ref": {"column": "i"}, "as": "total"}],
           "groupBy": [{"column": "s"}],
           "orderBy": [{"alias": "total", "direction": "desc", "nulls": "last"}]},
          'SELECT substr("s", 1, 2048) AS "c0", sum("i") AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          'GROUP BY "s" ORDER BY "c1" DESC NULLS LAST, "c0" LIMIT 50' % (GLUE_DATABASE, T.glue_table)),
    _case("order:rows-tiebreak",
          {"table": "t", "select": [_col("i")], "orderBy": [{"ref": {"column": "i"}, "direction": "asc"}]},
          'SELECT "i" AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) ORDER BY "i" ASC, "relative_key", "version_id" '
          "LIMIT 1000" % (GLUE_DATABASE, T.glue_table)),
    _case("files:file-index",
          {"table": "file_index", "mode": "files"},
          f'SELECT DISTINCT "database_id" AS "c0", "asset_id" AS "c1", "relative_key" AS "c2", "version_id" AS "c3" '
          f"FROM \"{GLUE_DATABASE}\".\"file_index\" WHERE (\"db_key\" = '{DB_KEY}' AND \"asset_key\" = '{ASSET_KEY}') "
          f"AND (TRUE) LIMIT 1000", table=FI),
    _case("files:extract",
          {"table": "t", "mode": "files"},
          'SELECT DISTINCT "relative_key" AS "c2", "version_id" AS "c3" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          "LIMIT 1000" % (GLUE_DATABASE, T.glue_table)),
    _case("files:in-place",
          {"table": "p", "mode": "files"},
          'SELECT DISTINCT "$path" AS "h2" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) LIMIT 1000'
          % (GLUE_DATABASE, P.glue_table), table=P),
    _case("projection:wrapping",
          {"table": "t", "select": [_col("bin"), _col("arr"), _col("m"), _col("st"), _col("i"), _col("m", mapKey="k")]},
          'SELECT substr("bin", 1, 2048) AS "c0", substr(json_format(CAST("arr" AS JSON)), 1, 2048) AS "c1", '
          'substr(json_format(CAST("m" AS JSON)), 1, 2048) AS "c2", substr(json_format(CAST("st" AS JSON)), 1, 2048) '
          'AS "c3", "i" AS "c4", substr(element_at("m", ?), 1, 2048) AS "c5" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          "LIMIT 1000" % (GLUE_DATABASE, T.glue_table), ("'k'",)),
    _case("reuse:eligible",
          {"table": "file_index", "select": [_col("relative_key")]},
          f'SELECT substr("relative_key", 1, 2048) AS "c0" FROM "{GLUE_DATABASE}"."file_index" '
          f"WHERE (\"db_key\" = '{DB_KEY}' AND \"asset_key\" = '{ASSET_KEY}' AND '17' <> '') AND (TRUE) LIMIT 1000",
          table=FI, age=5),
]
