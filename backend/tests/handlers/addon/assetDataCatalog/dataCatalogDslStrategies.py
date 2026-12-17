# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixtures, golden cases and (for the property tests) strategies of the Asset Data Catalog query compiler.

This is not a test module. ``test_dataCatalogQueryCompiler.py`` and the C13 and property tests import it.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from hypothesis import strategies as st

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


PREFIX = 'SELECT substr("s", 1, 2049) AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (' % (GLUE_DATABASE, T.glue_table)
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
          f'SELECT substr("relative_key", 1, 2049) AS "c0" FROM "{GLUE_DATABASE}"."file_index" '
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
          'SELECT substr("s", 1, 2049) AS "c0", sum("i") AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          'GROUP BY "s" ORDER BY "c1" DESC NULLS LAST, "c0" LIMIT 50' % (GLUE_DATABASE, T.glue_table)),
    _case("group:mapkey",
          {"table": "t", "mode": "aggregate", "select": [_col("m", mapKey="k"), {"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "m", "mapKey": "k"}]},
          'SELECT substr(element_at("m", ?), 1, 2049) AS "c0", count(*) AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          "GROUP BY 1 LIMIT 1000" % (GLUE_DATABASE, T.glue_table), ("'k'",)),
    _case("group:mapkey-non-first-position",
          {"table": "t", "mode": "aggregate", "select": [{"kind": "aggregate", "fn": "count", "as": "n"}, _col("m", mapKey="k")],
           "groupBy": [{"column": "m", "mapKey": "k"}]},
          'SELECT count(*) AS "c0", substr(element_at("m", ?), 1, 2049) AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          "GROUP BY 2 LIMIT 1000" % (GLUE_DATABASE, T.glue_table), ("'k'",)),
    _case("group:two-map-keys-and-a-plain-column-in-another-order",
          {"table": "t", "mode": "aggregate",
           "select": [_col("s"), _col("m", mapKey="k"), _col("mi", mapKey="x"), {"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "mi", "mapKey": "x"}, {"column": "s"}, {"column": "m", "mapKey": "k"}]},
          'SELECT substr("s", 1, 2049) AS "c0", substr(element_at("m", ?), 1, 2049) AS "c1", element_at("mi", ?) AS "c2", '
          'count(*) AS "c3" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) GROUP BY 3, "s", 2 LIMIT 1000'
          % (GLUE_DATABASE, T.glue_table), ("'k'", "'x'")),
    _case("group:where-on-the-same-key-order-by-alias-and-limit",
          {"table": "t", "mode": "aggregate", "limit": 1, "where": _cmp("m", "eq", "v", mapKey="k"),
           "select": [_col("m", mapKey="k"), {"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "m", "mapKey": "k"}], "orderBy": [{"alias": "n", "direction": "desc"}]},
          'SELECT substr(element_at("m", ?), 1, 2049) AS "c0", count(*) AS "c1" FROM "%s"."%s" WHERE (TRUE) AND '
          '(element_at("m", ?) = ?) GROUP BY 1 ORDER BY "c1" DESC, "c0" LIMIT 1' % (GLUE_DATABASE, T.glue_table),
          ("'k'", "'k'", "'v'")),
    _case("group:order-by-the-map-key-goes-through-its-alias",
          {"table": "t", "mode": "aggregate", "select": [{"kind": "aggregate", "fn": "count", "as": "n"}, _col("m", mapKey="k")],
           "groupBy": [{"column": "m", "mapKey": "k"}],
           "orderBy": [{"ref": {"column": "m", "mapKey": "k"}, "direction": "asc", "nulls": "last"}]},
          'SELECT count(*) AS "c0", substr(element_at("m", ?), 1, 2049) AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          'GROUP BY 2 ORDER BY "c1" ASC NULLS LAST, "c0" LIMIT 1000' % (GLUE_DATABASE, T.glue_table), ("'k'",)),
    # The cases below pin the text of round 5 (review H1, H2, M1). They check the SQL text only; that Athena accepts
    # these forms is verified by the live probes of S0d (GB5-*), not by any test in this repository.
    _case("group:order-by-a-plain-string-ref-matches-its-group-expression",
          {"table": "t", "mode": "aggregate", "select": [_col("s"), {"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "s"}], "orderBy": [{"ref": {"column": "s"}, "direction": "asc"}]},
          'SELECT substr("s", 1, 2049) AS "c0", count(*) AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          'GROUP BY "s" ORDER BY "s" ASC, "c0", "c1" LIMIT 1000' % (GLUE_DATABASE, T.glue_table)),
    _case("group:a-map-key-selected-twice-groups-by-every-position",
          {"table": "t", "mode": "aggregate",
           "select": [_col("m", mapKey="k"), {**_col("m", mapKey="k"), "as": "again"}, {"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "m", "mapKey": "k"}]},
          'SELECT substr(element_at("m", ?), 1, 2049) AS "c0", substr(element_at("m", ?), 1, 2049) AS "c1", '
          'count(*) AS "c2" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) GROUP BY 1, 2 LIMIT 1000'
          % (GLUE_DATABASE, T.glue_table), ("'k'", "'k'")),
    _case("group:a-long-string-is-grouped-by-the-column-not-its-truncation",
          {"table": "t", "mode": "aggregate", "select": [_col("s"), {"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "s"}]},
          'SELECT substr("s", 1, 2049) AS "c0", count(*) AS "c1" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          'GROUP BY "s" LIMIT 1000' % (GLUE_DATABASE, T.glue_table)),
    _case("group:an-unprojected-plain-column-keeps-its-expression",
          {"table": "t", "mode": "aggregate", "select": [{"kind": "aggregate", "fn": "count", "as": "n"}],
           "groupBy": [{"column": "s"}]},
          'SELECT count(*) AS "c0" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) GROUP BY "s" LIMIT 1000'
          % (GLUE_DATABASE, T.glue_table)),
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
          'SELECT substr("bin", 1, 2049) AS "c0", substr(json_format(CAST("arr" AS JSON)), 1, 2049) AS "c1", '
          'substr(json_format(CAST("m" AS JSON)), 1, 2049) AS "c2", substr(json_format(CAST("st" AS JSON)), 1, 2049) '
          'AS "c3", "i" AS "c4", substr(element_at("m", ?), 1, 2049) AS "c5" FROM "%s"."%s" WHERE (TRUE) AND (TRUE) '
          "LIMIT 1000" % (GLUE_DATABASE, T.glue_table), ("'k'",)),
    _case("reuse:eligible",
          {"table": "file_index", "select": [_col("relative_key")]},
          f'SELECT substr("relative_key", 1, 2049) AS "c0" FROM "{GLUE_DATABASE}"."file_index" '
          f"WHERE (\"db_key\" = '{DB_KEY}' AND \"asset_key\" = '{ASSET_KEY}' AND '17' <> '') AND (TRUE) LIMIT 1000",
          table=FI, age=5),
]


# ---------------------------------------------------------------------------------------------------------------
# Strategies for the property tests (Task 48b)
# ---------------------------------------------------------------------------------------------------------------

HEX = "0123456789abcdef"
_INT_RANGES = {"tinyint": (-128, 127), "smallint": (-32768, 32767), "int": (-2 ** 31, 2 ** 31 - 1),
               "bigint": (-2 ** 63, 2 ** 63 - 1)}

# Strings an attacker would try. None holds a control character (the model refuses those before the compiler).
HOSTILE_STRINGS = [
    "'", "''", "'''", "\\", "\\'", "'\\", "a'b", "it's", "x' OR '1'='1", "'; DROP TABLE x; --", "-- comment",
    "/* c */", "*/", ";", "a;b", "%", "_", "50%_\\", "\\%", "\\\\", "?", "? ?", "\"", "\"x\"", "\"$path\"", "$path",
    "SELECT", "UNION SELECT 1", "OR 1=1", "1 OR 1=1", "') OR TRUE --", "TRUE", "NULL", "ESCAPE '\\'",
    "line\u2028sep", "para\u2029sep", "é", "日本語", "😀", "\u00a0nbsp", "\u200bzero", "a" * 1000, "'" * 400,
    "\\" * 400, "%" * 1000, " lead and trail ", "  ", "0", "-1", "1e5", "DATE '2020-01-01'", "{{x}}", "${x}",
    "\ufeffbom", "\\u0000", "%00",
]


def hostile_text(max_size: int = 1000):
    safe_alphabet = st.characters(blacklist_categories=("Cs",),
                                  blacklist_characters=[chr(c) for c in list(range(0, 32)) + list(range(127, 160))])
    drawn = st.text(alphabet=safe_alphabet, min_size=1, max_size=40)
    pieces = st.lists(st.sampled_from(HOSTILE_STRINGS) | drawn, min_size=1, max_size=3).map("".join)
    # a rendered string literal (quotes doubled, LIKE escapes added, two quotes around it) must stay within 1,024
    return pieces.filter(lambda text: 1 <= len(text) <= max_size and len(text) + 2 + sum(
        text.count(character) for character in "'\\%_") <= 1024)


def _map_key():
    return st.sampled_from(["k", "k2", "it's", "a b", "\\", "'", "--", "é", "$path"]) | hostile_text(256)


DATES = st.dates(min_value=datetime(1971, 1, 1).date(), max_value=datetime(2099, 12, 31).date())
TIMESTAMPS = st.datetimes(min_value=datetime(1971, 1, 1), max_value=datetime(2099, 12, 31),
                          timezones=st.sampled_from([timezone.utc]) | st.timezones()
                          ).map(lambda value: value.replace(microsecond=(value.microsecond // 1000) * 1000))


def _timestamp_literal(value: datetime) -> Dict[str, str]:
    text = value.isoformat(timespec="milliseconds")
    return {"kind": "timestamp", "value": text.replace("+00:00", "Z") if value.utcoffset().total_seconds() == 0 else text}


def _literal_strategy(kind: str):
    if kind in _INT_RANGES:
        low, high = _INT_RANGES[kind]
        return st.integers(min_value=low, max_value=high)
    if kind in ("float", "double"):
        return st.integers(min_value=-10 ** 6, max_value=10 ** 6) | st.floats(
            min_value=-1e9, max_value=1e9, allow_nan=False, allow_infinity=False)
    if kind == "decimal":
        decimal = st.tuples(st.booleans(), st.integers(0, 10 ** 8), st.integers(0, 99)).map(
            lambda parts: {"kind": "decimal", "value": f"{'-' if parts[0] else ''}{parts[1]}.{parts[2]:02d}"})
        return decimal | st.integers(min_value=-10 ** 6, max_value=10 ** 6)
    if kind == "string":
        return hostile_text()
    if kind == "boolean":
        return st.booleans()
    if kind == "date":
        return DATES.map(lambda value: {"kind": "date", "value": value.isoformat()})
    if kind == "timestamp":
        return TIMESTAMPS.map(_timestamp_literal)
    raise AssertionError(kind)


def _refs(table: ResolvedTable):
    """``(ref strategy, hive, path, is_map_element)`` for every column the matrix lets a predicate use."""
    entries = []
    for path, info in table.columns.items():
        segments = path.split(".")
        ref = {"column": segments[0]}
        if len(segments) > 1:
            ref["field"] = segments[1:]
        hive = info.hive
        if hive.kind == "map" and hive.children[0].kind == "string":
            entries.append((_map_key().map(lambda key, ref=ref: {**ref, "mapKey": key}), hive.children[1], path, True))
        entries.append((st.just(ref), hive, path, False))
    return entries


@st.composite
def _leaf(draw, table: ResolvedTable):
    ref_strategy, hive, path, is_element = draw(st.sampled_from(_refs(table)))
    ref = draw(ref_strategy)
    kind = hive.kind
    kinds = ["null"]
    if kind in _INT_RANGES or kind in ("float", "double", "decimal", "string", "date", "timestamp"):
        kinds += ["cmp", "in", "between"]
    if kind == "boolean":
        kinds += ["cmp"]
    if kind == "string":
        kinds += ["text"]
    if kind == "array" and hive.children[0].kind in ("string", "bigint"):
        kinds = ["null", "arrayContains"]
    if kind in ("date", "timestamp") and not is_element:
        kinds += ["timeRange"]
    if kind in _INT_RANGES and not is_element and path in table.time_columns:
        kinds += ["timeRange"]
    chosen = draw(st.sampled_from(kinds))
    if chosen == "null":
        return {"kind": "null", "ref": ref, "negate": draw(st.booleans())}
    if chosen == "text":
        return {"kind": "text", "ref": ref, "op": draw(st.sampled_from(["startsWith", "contains", "endsWith"])),
                "literal": draw(hostile_text())}
    if chosen == "arrayContains":
        return {"kind": "arrayContains", "ref": ref, "literal": draw(_literal_strategy(hive.children[0].kind))}
    # a numeric comparison on a string map value is compiled with TRY_CAST; keep the literals one family
    literal_kind = draw(st.sampled_from(["string", "bigint", "double"])) if is_element and kind == "string" else kind
    literal = _literal_strategy(literal_kind)
    if is_element and kind == "string" and literal_kind == "double":
        literal = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)
    if chosen == "cmp":
        ops = ["eq", "ne"] if kind == "boolean" else ["eq", "ne", "lt", "le", "gt", "ge"]
        return {"kind": "cmp", "ref": ref, "op": draw(st.sampled_from(ops)), "literal": draw(literal)}
    if chosen == "in":
        return {"kind": "in", "ref": ref, "literals": draw(st.lists(literal, min_size=1, max_size=4)),
                "negate": draw(st.booleans())}
    if chosen == "between":
        return {"kind": "between", "ref": ref, "literals": draw(st.lists(literal, min_size=2, max_size=2))}
    bound = _literal_strategy("bigint" if kind in _INT_RANGES else kind)
    return {"kind": "timeRange", "ref": ref, "from": draw(bound), "to": draw(bound)}


def _predicates(table: ResolvedTable):
    return st.recursive(
        _leaf(table),
        lambda children: st.one_of(
            st.builds(lambda kind, args: {"kind": kind, "args": args}, st.sampled_from(["and", "or"]),
                      st.lists(children, min_size=2, max_size=3)),
            st.builds(lambda arg: {"kind": "not", "arg": arg}, children)),
        max_leaves=5)


_NUMERIC = tuple(_INT_RANGES) + ("float", "double", "decimal")


def _scalar_paths(table: ResolvedTable) -> List[Tuple[str, Any]]:
    return [(path, info.hive) for path, info in table.columns.items() if not info.wide]


def scalars_and_maps(table: ResolvedTable) -> List[Tuple[str, Any]]:
    """Map columns with a string key and a scalar value: ``map<string,string>`` and ``map<string,bigint>`` here."""
    return [(path, info.hive) for path, info in table.columns.items()
            if info.hive.kind == "map" and info.hive.children[0].kind == "string" and not info.hive.children[1].kind
            in ("array", "map", "struct", "binary")]


def _ref_dict(path: str) -> Dict[str, Any]:
    segments = path.split(".")
    return {"column": segments[0], **({"field": segments[1:]} if len(segments) > 1 else {})}


@st.composite
def requests(draw, table: ResolvedTable):
    """A valid request for ``table``, drawn as a parsed model."""
    mode = draw(st.sampled_from(["rows", "rows", "aggregate", "files"]))
    body: Dict[str, Any] = {"table": table.logical_name, "mode": mode,
                            "limit": draw(st.integers(1, 1500 if mode == "files" else 10000))}
    scalars = _scalar_paths(table)
    if mode == "rows":
        chosen = draw(st.lists(st.sampled_from(sorted(table.columns)), min_size=1, max_size=5, unique=True))
        select = []
        for index, path in enumerate(chosen):
            ref = _ref_dict(path)
            hive = table.columns[path].hive
            if hive.kind == "map" and hive.children[0].kind == "string" and draw(st.booleans()):
                ref["mapKey"] = draw(_map_key())
            select.append({"kind": "column", "ref": ref, "as": f"a{index}"})
        body["select"] = select
        if draw(st.booleans()):
            body["orderBy"] = [{"ref": _ref_dict(draw(st.sampled_from([p for p, _ in scalars]))),
                                "direction": draw(st.sampled_from(["asc", "desc"])),
                                **({"nulls": draw(st.sampled_from(["first", "last"]))} if draw(st.booleans()) else {})}]
    elif mode == "aggregate":
        map_refs = [{"column": path, "mapKey": key} for path, hive in scalars_and_maps(table)
                    for key in ("k", "it's", "--")] if draw(st.booleans()) else []
        plain = draw(st.lists(st.sampled_from([p for p, _ in scalars]), min_size=0, max_size=2, unique=True))
        chosen_maps = draw(st.lists(st.sampled_from(map_refs), min_size=0, max_size=2, unique_by=lambda r: (r["column"], r["mapKey"]))) if map_refs else []
        group_refs = [_ref_dict(path) for path in plain] + chosen_maps
        group_refs = draw(st.permutations(group_refs)) if group_refs else []
        # every map key is projected (the compiler needs it); a plain column may be left out of the select list
        projected = [ref for ref in group_refs if "mapKey" in ref or draw(st.booleans())]
        grouped = [ref["column"] for ref in group_refs]
        select = [{"kind": "column", "ref": ref, "as": f"g{i}"} for i, ref in enumerate(projected)]
        if draw(st.booleans()):
            select.insert(0, {"kind": "aggregate", "fn": "count", "as": "n0"})
        select.append({"kind": "aggregate", "fn": "count", "as": "n"})
        numeric = [p for p, hive in scalars if hive.kind in _NUMERIC]
        if numeric and draw(st.booleans()):
            select.append({"kind": "aggregate", "fn": draw(st.sampled_from(["sum", "avg", "min", "max"])),
                           "ref": _ref_dict(draw(st.sampled_from(numeric))), "as": "v"})
        select.append({"kind": "aggregate", "fn": "countDistinct",
                       "ref": _ref_dict(draw(st.sampled_from([p for p, _ in scalars]))), "as": "d"})
        body["select"] = select
        if group_refs:
            body["groupBy"] = group_refs
            choice = draw(st.sampled_from(["none", "alias", "ref"]))
            if choice == "alias":
                body["orderBy"] = [{"alias": "n", "direction": draw(st.sampled_from(["asc", "desc"]))}]
            elif choice == "ref":
                body["orderBy"] = [{"ref": draw(st.sampled_from(projected or group_refs)),
                                    "direction": draw(st.sampled_from(["asc", "desc"]))}]
    elif draw(st.booleans()) and table.has_identity:
        body["orderBy"] = [{"ref": {"column": "relative_key"}, "direction": draw(st.sampled_from(["asc", "desc"]))}]
    if draw(st.booleans()):
        body["where"] = draw(_predicates(table))
    model, _ = parse_query_body(json.dumps(body))
    return model


@st.composite
def scopes(draw, allow_database: bool = True):
    """Asset scope, database scope with 1 to 20 keys, or a ``db_key``-only scope, all from hex text."""
    hex32 = st.text(alphabet=HEX, min_size=32, max_size=32)
    kind = draw(st.sampled_from(["asset", "database", "dbOnly"] if allow_database else ["asset"]))
    db_key = draw(hex32)
    generation = draw(st.none() | st.integers(0, 10 ** 6))
    if kind == "asset":
        return CompileScope("asset", db_key, asset_key=draw(hex32), generation=generation)
    if kind == "database":
        return CompileScope("database", db_key, asset_keys=tuple(draw(st.lists(hex32, min_size=1, max_size=20))))
    return CompileScope("database", db_key, all_assets_in_database=True)


def insertions():
    """Tokens a mutation inserts: a quote, a doubled quote, a comment opener, a terminator, a keyword, an
    identifier, a marker and a closing parenthesis."""
    return st.sampled_from(["'", "''", "--", ";", "/*", "OR", "UNION", "SELECT", '"x"', "?", ")"])


def like_pattern(op: str, literal: str) -> str:
    """The LIKE operand a text predicate needs, written apart from the compiler."""
    escaped = literal
    for character in ("\\", "%", "_"):
        escaped = escaped.replace(character, "\\" + character)
    return escaped + "%" if op == "startsWith" else "%" + escaped


def _utc_ms(text: str) -> datetime:
    instant = datetime.fromisoformat(text).astimezone(timezone.utc)
    return instant.replace(microsecond=(instant.microsecond // 1000) * 1000)


def _value_kind_and_value(value: Any, column_kind: str, cast: Optional[str] = None) -> Tuple[Any, str]:
    if cast == "BIGINT":
        return value, "int"
    if cast == "DOUBLE":
        return float(value), "double"
    if column_kind in _INT_RANGES:
        return value, "int"
    if column_kind in ("float", "double"):
        return float(value), "double"
    if column_kind == "decimal":
        return (value.value if hasattr(value, "value") else str(value)), "decimal"
    if column_kind == "string":
        return value, "string"
    if column_kind == "boolean":
        return value, "bool"
    if column_kind == "date":
        return value.value, "date"
    return _utc_ms(value.value), "timestamp"


def request_literals(request: DataCatalogQueryRequestModel, table: ResolvedTable) -> List[Tuple[Any, str]]:
    """``(value, kind)`` of each parameter in text order: the select-list ``mapKey`` values, then the ``where`` tree
    depth first (a predicate's ``mapKey`` before its literals), then the ``groupBy`` and ``orderBy`` ``mapKey``
    values. A ``startsWith`` or ``endsWith`` literal is its LIKE pattern, a value compared as a double is a float and a
    timestamp is its UTC instant."""
    out: List[Tuple[Any, str]] = []

    def key(ref):
        if ref.mapKey is not None:
            out.append((ref.mapKey, "string"))

    def hive_of(ref):
        path = ".".join([ref.column] + list(ref.field or []))
        hive = table.columns[path].hive
        return hive.children[1] if ref.mapKey is not None else hive

    def walk(node):
        kind = node.kind
        if kind in ("and", "or"):
            for child in node.args:
                walk(child)
            return
        if kind == "not":
            walk(node.arg)
            return
        hive = hive_of(node.ref)
        key(node.ref)
        if kind == "null":
            return
        if kind == "text":
            out.append((node.literal if node.op == "contains" else like_pattern(node.op, node.literal), "string"))
        elif kind == "arrayContains":
            out.append(_value_kind_and_value(node.literal, hive.children[0].kind))
        elif kind == "timeRange":
            out.append(_value_kind_and_value(node.from_, hive.kind))
            key(node.ref)
            out.append(_value_kind_and_value(node.to, hive.kind))
        else:
            literals = [node.literal] if kind == "cmp" else list(node.literals)
            cast = None
            if node.ref.mapKey is not None and hive.kind == "string" and not all(isinstance(v, str) for v in literals):
                cast = "BIGINT" if all(isinstance(v, int) and not isinstance(v, bool) for v in literals) else "DOUBLE"
            for value in literals:
                out.append(_value_kind_and_value(value, hive.kind, cast))

    for projection in request.select or []:
        if projection.ref is not None:
            key(projection.ref)
    if request.where is not None:
        walk(request.where)
    # GROUP BY writes a select position, and an aggregate query orders a map key through its select alias: no parameter
    for order in request.orderBy or []:
        if order.ref is not None and request.mode != "aggregate":
            key(order.ref)
    return out


_TYPED_RE = re.compile(r"^(DATE|TIMESTAMP|DOUBLE|DECIMAL) '(.*)'$", re.S)


def parse_rendered_literal(text: str, kind: str) -> Any:
    """The reference parser of P2 and P9, written apart from ``render_literal``. It un-doubles quotes in a string and
    reads each typed literal; any text that is not exactly one literal of ``kind`` raises ``ValueError``."""
    if kind == "string":
        if len(text) < 2 or text[0] != "'" or text[-1] != "'":
            raise ValueError("not a string literal")
        body = text[1:-1]
        index = 0
        out = []
        while index < len(body):
            if body[index] == "'":
                if body[index + 1:index + 2] != "'":
                    raise ValueError("lone quote")
                index += 1
            out.append(body[index])
            index += 1
        return "".join(out)
    if kind == "int":
        if not re.fullmatch(r"-?[0-9]+", text):
            raise ValueError("not an integer")
        return int(text)
    if kind == "bool":
        if text not in ("TRUE", "FALSE"):
            raise ValueError("not a boolean")
        return text == "TRUE"
    match = _TYPED_RE.match(text)
    if match is None or match.group(1).lower() != kind:
        raise ValueError("not a typed literal of the kind")
    payload = match.group(2)
    if kind == "double":
        return float(payload)
    if kind == "decimal":
        return payload
    if kind == "date":
        return datetime.strptime(payload, "%Y-%m-%d").date().isoformat()
    return datetime.strptime(payload, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc)
