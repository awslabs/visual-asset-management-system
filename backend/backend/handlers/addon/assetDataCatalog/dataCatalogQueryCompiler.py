# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog query compiler: a validated DSL request becomes Athena SQL text plus
``ExecutionParameters``.

Pure apart from ``resolve_table``'s one Glue call. This module is the main injection defence of the add-on, so the
rules below are the contract and each has a test:

* The SQL text is built only from fixed keywords, identifiers taken from the allow-list read from Glue (or
  generated: ``c0``..``c63`` and ``h0``..``h2``), numbers the compiler computes (``LIMIT``) and the scope keys,
  which are checked against ``^[0-9a-f]{32}$`` first. No request text is ever put in the SQL text.
* Every value the caller typed (a literal, a ``mapKey``) becomes one positional ``?`` whose ``ExecutionParameters``
  entry is one rendered SQL literal. A probe (2026-12-11) showed that Athena parses
  a parameter as an expression, so the compiler never relies on binding: each rendered literal is quoted and
  escaped here, and ``verify_compiled`` re-reads each one as exactly one literal token whose kind and value the
  request and the column type explain (not the renderer).
* ``verify_compiled`` re-reads the compiled text with a hand-written tokenizer and compares it with the
  token sequence ``expected_chunk_tokens`` derives from the request and the scope alone, which calls no renderer.
  Any difference fails closed with ``DataCatalogCompilerSelfCheckError`` (500, logged by ``sqlSha256``).
"""

import hashlib
import math
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from models.addon.assetDataCatalog import (
    BUCKET_UNITS, DataCatalogAggregateProjectionModel, DataCatalogArrayContainsPredicateModel,
    DataCatalogBetweenPredicateModel, DataCatalogBucketProjectionModel,
    DataCatalogBoolPredicateModel, DataCatalogCmpPredicateModel, DataCatalogColumnProjectionModel,
    DataCatalogColumnRefModel, DataCatalogDateLiteralModel, DataCatalogDecimalLiteralModel,
    DataCatalogInPredicateModel, DataCatalogNotPredicateModel, DataCatalogNullPredicateModel,
    DataCatalogQueryBodyError, DataCatalogQueryRequestModel, DataCatalogTextPredicateModel,
    DataCatalogTimeRangePredicateModel, DataCatalogTimestampLiteralModel)

from .dataCatalogGlueTypes import HiveType, HiveTypeError, parse_hive_type

# --------------------------------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------------------------------

DATA_CATALOG_MAX_KEYS_PER_STATEMENT = 5000
MAX_CHUNKS_PER_QUERY = 5
MAX_STATEMENT_BYTES = 250_000
MAX_PARAMETER_CHARS = 1024
MAX_CELL_CHARS = 2048
# The SQL projects one character more than a cell may hold, so the result layer can tell a cell that was cut (it
# holds MAX_CELL_CHARS + 1 characters) from one that fits exactly, and warn (``truncated:cells``).
SQL_CELL_CHARS = MAX_CELL_CHARS + 1
MAX_WIDE_PROJECTIONS = 16
# The logical-table union (database scope, a table other than ``file_index``): one SELECT per asset, glued with
# UNION ALL inside a derived table. The count per statement is provisional until the planning-cost measurement
# (spike S1) sets it; a statement is also cut by bytes, so the byte limit above always holds.
MAX_UNION_BRANCHES_PER_STATEMENT = 250
UNION_STATEMENT_OVERHEAD_BYTES = 30_000
UNION_ASSET_COLUMN = "asset_id"
UNION_DATABASE_COLUMN = "database_id"
UNION_LITERAL_COLUMNS = (UNION_DATABASE_COLUMN, UNION_ASSET_COLUMN)
# The output name of the asset-name column the results route adds to the rows of a union (never in the SQL).
UNION_ASSET_NAME_COLUMN = "asset_name"
CMP_OPS = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
# ``$`` also matches before a final newline, so both patterns are only ever applied with ``fullmatch``.
HEX32 = re.compile(r"^[0-9a-f]{32}\Z")
IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,127}\Z")
FILE_INDEX_TABLE = "file_index"
ATHENA_CATALOG = "AwsDataCatalog"
TABLE_CACHE_SECONDS = 60
# The cache holds at most this many tables; an insert that passes it first drops the expired entries, then the oldest.
TABLE_CACHE_MAX_ENTRIES = 256

# Function allow-list and the fixed keywords a compiled statement may hold.
ALLOWED_FUNCTIONS = ("count", "sum", "min", "max", "avg", "approx_distinct", "contains", "element_at", "strpos",
                     "substr", "length", "json_format", "CAST", "TRY_CAST", "to_iso8601", "from_utf8", "from_hex",
                     "date_trunc")
ALLOWED_KEYWORDS = frozenset((
    "SELECT", "DISTINCT", "FROM", "WHERE", "AND", "OR", "NOT", "IN", "IS", "NULL", "BETWEEN", "LIKE", "ESCAPE",
    "GROUP", "BY", "ORDER", "ASC", "DESC", "NULLS", "FIRST", "LAST", "LIMIT", "AS", "TRUE", "CAST", "TRY_CAST",
    "JSON", "BIGINT", "DOUBLE", "UNION", "ALL",
    # The SQL type names of a union branch's casts (``_sql_type``): Hive type names become Athena DML ones.
    "TINYINT", "SMALLINT", "INTEGER", "REAL", "DECIMAL", "VARCHAR", "BOOLEAN", "VARBINARY", "DATE", "TIMESTAMP",
    "ARRAY", "MAP", "ROW"))
_ALLOWED_WORDS = ALLOWED_KEYWORDS | frozenset(ALLOWED_FUNCTIONS)

_INTEGER_RANGES = {
    "tinyint": (-(2 ** 7), 2 ** 7 - 1),
    "smallint": (-(2 ** 15), 2 ** 15 - 1),
    "int": (-(2 ** 31), 2 ** 31 - 1),
    "bigint": (-(2 ** 63), 2 ** 63 - 1),
}
_NUMERIC_KINDS = tuple(_INTEGER_RANGES) + ("float", "double", "decimal")
_ORDERED_KINDS = _NUMERIC_KINDS + ("string", "date", "timestamp")
_WIDE_KINDS = ("array", "map", "struct", "binary")


# --------------------------------------------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------------------------------------------

class DataCatalogQueryInvalid(DataCatalogQueryBodyError):
    """The request cannot be compiled (400 ``DATA_CATALOG_QUERY_INVALID``). The text never echoes a caller value
    or a column name outside the allow-list."""


class DataCatalogScopeTooLarge(Exception):
    """The statement or the key set is above the compiler's limits (400 ``DATA_CATALOG_SCOPE_TOO_LARGE``)."""


class DataCatalogUnionAggregateTooLarge(DataCatalogScopeTooLarge):
    """A summary (``aggregate``) across assets that does not fit one statement: its groups would come back once per
    statement and cannot be combined into one answer here, so it is refused with the limit and the number of readable
    assets in the query's range (counts only), for a message that tells the caller how to narrow it."""

    def __init__(self, max_assets: int, assets_in_scope: int):
        super().__init__("a summary across assets is above the one-statement limit")
        self.max_assets = max_assets
        self.assets_in_scope = assets_in_scope


class DataCatalogCompilerError(Exception):
    """A defect, not a bad request (500). Logged by ``sqlSha256``."""


class DataCatalogCompilerSelfCheckError(DataCatalogCompilerError):
    """The self-check re-read of the compiled text found a token the request does not explain."""


# --------------------------------------------------------------------------------------------------------------
# Data classes
# --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ColumnInfo:
    path: str
    hive: HiveType
    wide: bool


@dataclass(frozen=True)
class UnionBranch:
    """One asset of a logical-table union. ``asset_id`` and ``database_id`` reach the SQL only as the hex of their
    UTF-8 bytes, so no id text is ever put in the statement. ``present`` is the set of top-level union columns
    this asset's table holds; the others are ``NULL`` in its branch."""

    asset_key: str
    asset_id: str
    glue_table: str
    present: FrozenSet[str]
    # The present columns whose own type differs from the union's (a narrower integer or float): cast in the branch.
    widened: FrozenSet[str] = frozenset()


@dataclass(frozen=True)
class ResolvedTable:
    logical_name: str
    glue_database: str
    glue_table: str
    source: str
    columns: Mapping[str, ColumnInfo]
    time_columns: FrozenSet[str]
    has_identity: bool
    # Set only for a logical-table union (database scope): the included assets in key order, the top-level
    # columns the derived table carries (the ones the request references) and the database id.
    union: Optional[Tuple[UnionBranch, ...]] = None
    union_columns: Tuple[str, ...] = ()
    union_database_id: str = ""
    # The table's Glue ``StorageDescriptor.Location`` (the session policy of the query start reads an inPlace
    # table's folder from it). Never part of the SQL.
    location: str = ""


@dataclass(frozen=True)
class CompileScope:
    """The scope of one query. It fails closed: an asset scope names one asset, and a database scope names the
    assets it may read (``asset_keys``, a non-empty tuple). The one scope that reads every asset of a database
    must be asked for by name with ``all_assets_in_database=True`` (and no ``asset_keys``), so a caller that
    forgets or loses the authorised key list gets an error and never a wider query."""

    kind: str
    db_key: str
    asset_key: Optional[str] = None
    asset_keys: Optional[Tuple[str, ...]] = None
    generation: Optional[int] = None
    all_assets_in_database: bool = False

    def __post_init__(self):
        if self.kind not in ("asset", "database"):
            raise ValueError("scope kind must be asset or database")
        if not isinstance(self.all_assets_in_database, bool):
            raise ValueError("all_assets_in_database must be a boolean")
        keys = [self.db_key]
        if self.kind == "asset":
            if self.asset_key is None or self.asset_keys is not None or self.all_assets_in_database:
                raise ValueError("an asset scope needs asset_key, no asset_keys and no all_assets_in_database")
            keys.append(self.asset_key)
        else:
            if self.asset_key is not None:
                raise ValueError("a database scope takes asset_keys, not asset_key")
            if self.all_assets_in_database:
                if self.asset_keys is not None:
                    raise ValueError("all_assets_in_database takes no asset_keys")
            else:
                if not isinstance(self.asset_keys, tuple) or not self.asset_keys:
                    raise ValueError("a database scope needs a non-empty tuple of asset_keys")
                keys.extend(self.asset_keys)
        for key in keys:
            if not isinstance(key, str) or HEX32.fullmatch(key) is None:
                raise ValueError("scope keys must be 32 lower-case hex characters")
        if self.generation is not None and (isinstance(self.generation, bool) or not isinstance(self.generation, int)
                                             or self.generation < 0):
            raise ValueError("generation must be a non-negative integer")


@dataclass(frozen=True)
class CompiledChunk:
    index: int
    query_string: str
    parameters: Tuple[str, ...]


@dataclass(frozen=True)
class CompiledQuery:
    chunks: Tuple[CompiledChunk, ...]
    columns: Tuple[Dict[str, str], ...]
    hidden: Mapping[str, str]
    aliases: Tuple[str, ...]
    warnings: Tuple[str, ...]
    reuse_eligible: bool
    sql_sha256: str
    limit: int
    mode: str


# --------------------------------------------------------------------------------------------------------------
# Glue table resolution
# --------------------------------------------------------------------------------------------------------------

def _is_wide(hive: HiveType) -> bool:
    return hive.kind in _WIDE_KINDS


def _add_paths(path: str, hive: HiveType, allow_list: Dict[str, ColumnInfo]) -> None:
    allow_list[path] = ColumnInfo(path, hive, _is_wide(hive))
    if hive.kind == "struct":
        for name, child in zip(hive.field_names, hive.children):
            _add_paths(f"{path}.{name}", child, allow_list)


def allow_list_from_glue_table(glue_table: Dict[str, Any]) -> Dict[str, ColumnInfo]:
    """The column allow-list of a Glue table. It reads ``StorageDescriptor.Columns`` only, so partition keys never
    enter it, and drops ``db_key``, ``asset_key``, any name that starts with ``$`` or fails the identifier
    pattern, and any column whose type does not parse or nests deeper than the limit. A struct's fields join as
    dotted paths."""
    allow_list: Dict[str, ColumnInfo] = {}
    for column in (glue_table.get("StorageDescriptor") or {}).get("Columns") or []:
        name = column.get("Name")
        if not isinstance(name, str) or name in ("db_key", "asset_key") or name.startswith("$") \
                or IDENT.fullmatch(name) is None:
            continue
        try:
            hive = parse_hive_type(column.get("Type"))
        except HiveTypeError:
            continue
        _add_paths(name, hive, allow_list)
    return allow_list


_TABLE_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}


def _evict(store: Dict[Tuple[str, str], Dict[str, Any]], current: float) -> None:
    """Bound the table cache: drop entries past their age, then the oldest until the bound holds."""
    for key in [k for k, v in store.items() if current - v["fetchedAt"] >= TABLE_CACHE_SECONDS]:
        del store[key]
    while len(store) > TABLE_CACHE_MAX_ENTRIES:
        del store[min(store, key=lambda k: store[k]["fetchedAt"])]


def resolve_table(glue_client, glue_database: str, logical_name: str, glue_table_name: str, source: str, *,
                  time_columns: FrozenSet[str] = frozenset(), expected_glue_table: Optional[str] = None,
                  cache: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
                  now=time.monotonic) -> ResolvedTable:
    """Read the table from Glue and build its allow-list. The read is cached for 60 seconds per database and
    table, and a re-read that finds the same ``VersionId`` keeps the parsed allow-list."""
    if expected_glue_table is not None and expected_glue_table != glue_table_name:
        raise DataCatalogCompilerError("the Glue table is not the expected one")
    store = _TABLE_CACHE if cache is None else cache
    key = (glue_database, glue_table_name)
    entry = store.get(key)
    current = now()
    if entry is None or current - entry["fetchedAt"] >= TABLE_CACHE_SECONDS:
        table = glue_client.get_table(DatabaseName=glue_database, Name=glue_table_name)["Table"]
        version_id = table.get("VersionId")
        if entry is not None and version_id is not None and entry["versionId"] == version_id:
            entry = {**entry, "fetchedAt": current}
        else:
            entry = {"fetchedAt": current, "versionId": version_id, "columns": allow_list_from_glue_table(table),
                     "location": str((table.get("StorageDescriptor") or {}).get("Location") or "")}
        store[key] = entry
        if len(store) > TABLE_CACHE_MAX_ENTRIES:
            _evict(store, current)
    columns = entry["columns"]
    return ResolvedTable(logical_name, glue_database, glue_table_name, source, columns, frozenset(time_columns),
                         "relative_key" in columns and "version_id" in columns,
                         location=str(entry.get("location") or ""))


# --------------------------------------------------------------------------------------------------------------
# Literal renderers
# --------------------------------------------------------------------------------------------------------------

def _invalid(message: str) -> DataCatalogQueryInvalid:
    return DataCatalogQueryInvalid(message)


def _require_encodable(text: str) -> None:
    """A lone surrogate cannot be encoded as UTF-8, so it could not travel in a request to Athena."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid("text must be valid Unicode") from None


def _render_string(value: str) -> str:
    """``'...'`` with each single quote doubled. No backslash handling: Athena reads a backslash literally."""
    _require_encodable(value)
    return "'" + value.replace("'", "''") + "'"


def _escape_like(value: str) -> str:
    """``\\`` first, then ``%`` and ``_``, each with a backslash, so the value matches only itself."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _render_like(op: str, value: str) -> str:
    escaped = _escape_like(value)
    pattern = {"startsWith": escaped + "%", "endsWith": "%" + escaped}[op]
    return _render_string(pattern)


def _render_int(value: int, kind: str) -> str:
    low, high = _INTEGER_RANGES[kind]
    if not low <= value <= high:
        raise _invalid("integer literal is out of range for the column type")
    return str(value)


def _render_double(value: Any) -> str:
    try:
        number = float(value)
    except OverflowError:
        raise _invalid("number literal is out of range") from None
    if not math.isfinite(number):
        raise _invalid("number literal is out of range")
    return f"DOUBLE '{number!r}'"


def _decimal_digits(text: str) -> Tuple[int, int]:
    """``(integer digits, fractional digits)`` of a plain decimal text such as ``-12.50``. Leading zeros do not
    count (the model strips them), and a fraction keeps every digit it was written with."""
    unsigned = text[1:] if text.startswith("-") else text
    whole, _point, fraction = unsigned.partition(".")
    integer = whole.lstrip("0")
    if not integer and not fraction:
        return 1, 0  # Trino types DECIMAL '0' as decimal(1,0)
    return len(integer), len(fraction)


def _render_decimal(value: Any, hive: HiveType) -> str:
    """``DECIMAL '<value>'``, bounded by the column's ``decimal(p,s)``. Athena compares the column with the literal
    in their common type, ``decimal(max(p-s, li) + max(s, lf), max(s, lf))``, and refuses a comparison whose
    common type needs more than 38 digits (a probe: a 38-digit literal against ``decimal(10,2)`` failed with
    INVALID_CAST_ARGUMENT). The compiler refuses at least that case before any query: it is stricter for fraction digits
    (a probe accepted more), and it counts ``0`` as one integer digit because Trino types ``DECIMAL '0'`` as
    ``decimal(1,0)``. A literal with more
    fractional digits than ``s`` is allowed while the common type fits: it compares exactly, so ``n = 1.234`` on
    ``decimal(10,2)`` matches no row."""
    text = value.value if isinstance(value, DataCatalogDecimalLiteralModel) else str(int(value))
    whole, fraction = _decimal_digits(text)
    if whole + fraction > 38:
        raise _invalid("a decimal literal has at most 38 digits")
    precision, scale = hive.params
    if max(precision - scale, whole) + max(scale, fraction) > 38:
        raise _invalid("the decimal literal is too wide to compare with the column")
    return f"DECIMAL '{text}'"


def _render_bool(value: bool) -> str:
    return "TRUE" if value else "FALSE"


def _render_date(value: DataCatalogDateLiteralModel) -> str:
    return f"DATE '{date.fromisoformat(value.value).isoformat()}'"


def _render_timestamp(value: DataCatalogTimestampLiteralModel) -> str:
    instant = datetime.fromisoformat(value.value)
    if instant.tzinfo is None:  # the model refuses a timestamp without an offset
        raise _invalid("timestamp literal needs an offset")
    try:
        utc = instant.astimezone(timezone.utc)
    except (OverflowError, ValueError):  # 0001-01-01T00:00:00+05:00 and 9999-12-31T23:59:59-05:00 leave the calendar
        raise _invalid("timestamp literal is out of range") from None
    # strftime("%Y") gives "1" for year 1 on Linux, so every field is padded here
    return (f"TIMESTAMP '{utc.year:04d}-{utc.month:02d}-{utc.day:02d} {utc.hour:02d}:{utc.minute:02d}:"
            f"{utc.second:02d}.{utc.microsecond // 1000:03d}'")


def _render_cmp(value_sql: str, op: str) -> str:
    """The one seam of the comparison text. The wiring test of the self-check replaces it."""
    return f"{value_sql} {CMP_OPS[op]} ?"


def _is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def render_literal(value: Any, hive: HiveType) -> str:
    """One literal as one SQL literal for a column of type ``hive``. Raises ``DataCatalogQueryInvalid`` when the
    literal kind does not fit the type, or the rendering is over ``MAX_PARAMETER_CHARS``. Every other failure of a
    renderer on a value the model let through (a calendar overflow, a number that does not convert, text that does
    not encode) is also a ``DataCatalogQueryInvalid``, never an unhandled exception."""
    try:
        return _render_literal(value, hive)
    except DataCatalogQueryInvalid:
        raise
    except (ArithmeticError, ValueError, TypeError, UnicodeError, AttributeError, KeyError, IndexError):
        raise _invalid("literal cannot be rendered for the column type") from None


def _render_literal(value: Any, hive: HiveType) -> str:
    kind = hive.kind
    if isinstance(value, str):
        _require_encodable(value)
    if kind in _INTEGER_RANGES:
        if not _is_plain_int(value):
            raise _invalid("literal does not match the column type")
        rendered = _render_int(value, kind)
    elif kind in ("float", "double"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _invalid("literal does not match the column type")
        rendered = _render_double(value)
    elif kind == "decimal":
        if not (isinstance(value, DataCatalogDecimalLiteralModel) or _is_plain_int(value)):
            raise _invalid("literal does not match the column type")
        rendered = _render_decimal(value, hive)
    elif kind == "string":
        if not isinstance(value, str):
            raise _invalid("literal does not match the column type")
        rendered = _render_string(value)
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise _invalid("literal does not match the column type")
        rendered = _render_bool(value)
    elif kind == "date":
        if not isinstance(value, DataCatalogDateLiteralModel):
            raise _invalid("literal does not match the column type")
        rendered = _render_date(value)
    elif kind == "timestamp":
        if not isinstance(value, DataCatalogTimestampLiteralModel):
            raise _invalid("literal does not match the column type")
        rendered = _render_timestamp(value)
    else:
        raise _invalid("literal does not match the column type")
    if len(rendered) > MAX_PARAMETER_CHARS:
        raise _invalid(f"a rendered literal must be at most {MAX_PARAMETER_CHARS} characters")
    return rendered


# --------------------------------------------------------------------------------------------------------------
# Reference resolution and the operator matrix
# --------------------------------------------------------------------------------------------------------------

def _q(name: str) -> str:
    """A quoted identifier. A name holding a double quote is refused, never escaped."""
    if '"' in name:
        raise DataCatalogCompilerError("an identifier holds a double quote")
    return f'"{name}"'


@dataclass(frozen=True)
class _Ref:
    path: str                      # the allow-list path (the column and its struct fields)
    sql: str                       # the expression text, with one ``?`` when the reference has a mapKey
    key_parameter: Optional[str]   # the rendered mapKey, when there is one
    hive: HiveType                 # the effective type: the map value type for a mapKey reference
    column_hive: HiveType          # the type of the column or struct field itself
    map_value_is_string: bool      # a map<string,string> element, whose numeric comparisons use TRY_CAST


def _resolve_ref(table: ResolvedTable, ref: DataCatalogColumnRefModel, where: str) -> _Ref:
    path = ref.path()
    info = table.columns.get(path)
    if info is None:
        raise _invalid(f"{where}: unknown column")
    expression = ".".join(_q(segment) for segment in path.split("."))
    if ref.mapKey is None:
        return _Ref(path, expression, None, info.hive, info.hive, False)
    if info.hive.kind != "map" or info.hive.children[0].kind != "string":
        raise _invalid(f"{where}: mapKey needs a map with string keys")
    key = _render_string(ref.mapKey)
    if len(key) > MAX_PARAMETER_CHARS:
        raise _invalid(f"{where}: mapKey is too long")
    value_hive = info.hive.children[1]
    return _Ref(path, f"element_at({expression}, ?)", key, value_hive, info.hive, value_hive.kind == "string")


def _ref_parameters(resolved: _Ref) -> List[str]:
    return [resolved.key_parameter] if resolved.key_parameter is not None else []


def _allowed_predicates(table: ResolvedTable, resolved: _Ref) -> FrozenSet[str]:
    kind = resolved.hive.kind
    if kind in _INTEGER_RANGES:
        allowed = {"cmp", "in", "between", "null"}
        if resolved.key_parameter is None and resolved.path in table.time_columns:
            allowed.add("timeRange")
        return frozenset(allowed)
    if kind in ("float", "double", "decimal"):
        return frozenset(("cmp", "in", "between", "null"))
    if kind == "string":
        return frozenset(("cmp", "in", "between", "null", "text"))
    if kind == "boolean":
        return frozenset(("cmp", "null"))
    if kind in ("date", "timestamp"):
        return frozenset(("cmp", "in", "between", "null", "timeRange"))
    if kind == "array":
        return frozenset(("arrayContains", "null"))
    return frozenset(("null",))


# --------------------------------------------------------------------------------------------------------------
# The compiler
# --------------------------------------------------------------------------------------------------------------

class _Emitter:
    """Collects the parameters in the order their ``?`` appears in the text."""

    def __init__(self):
        self.parameters: List[str] = []

    def add(self, rendered: str) -> None:
        if len(rendered) > MAX_PARAMETER_CHARS:
            raise _invalid(f"a rendered literal must be at most {MAX_PARAMETER_CHARS} characters")
        self.parameters.append(rendered)


def _wrap_projection(sql: str, hive: HiveType) -> Tuple[str, str]:
    """The projected expression and the type name the response reports."""
    if hive.kind in ("string", "binary"):
        return f"substr({sql}, 1, {SQL_CELL_CHARS})", "string" if hive.kind == "string" else "binary"
    if hive.kind in ("array", "map", "struct"):
        return f"substr(json_format(CAST({sql} AS JSON)), 1, {SQL_CELL_CHARS})", "string"
    return sql, _type_text(hive)


def _type_text(hive: HiveType) -> str:
    if hive.kind == "decimal":
        return f"decimal({hive.params[0]},{hive.params[1]})"
    return hive.kind


def _numeric_literals_cast(literals: Sequence[Any]) -> Optional[str]:
    """For a map<string,string> element: ``None`` when every literal is a string, ``BIGINT`` or ``DOUBLE`` when
    the literals are numbers. A mix of strings and numbers, or any other literal kind, is refused."""
    if all(isinstance(value, str) for value in literals):
        return None
    if all(_is_plain_int(value) for value in literals):
        return "BIGINT"
    if all(_is_plain_int(value) or (isinstance(value, float) and not isinstance(value, bool))
           for value in literals):
        return "DOUBLE"
    raise _invalid("literals must all be strings or all be numbers for a map value")


def _hex_text(text: str) -> str:
    """The hex of the UTF-8 bytes of ``text``: the only form an id takes in a statement."""
    _require_encodable(text)
    return text.encode("utf-8").hex()


def _hex_expression(text: str) -> str:
    return f"from_utf8(from_hex('{_hex_text(text)}'))"


_SQL_SCALARS = {"tinyint": "TINYINT", "smallint": "SMALLINT", "int": "INTEGER", "bigint": "BIGINT",
                "float": "REAL", "double": "DOUBLE", "string": "VARCHAR", "boolean": "BOOLEAN", "binary": "VARBINARY",
                "date": "DATE", "timestamp": "TIMESTAMP"}


def _sql_type(hive: HiveType) -> str:
    """The Athena (Trino) SQL type of a Hive type, for a CAST in a union branch. Built from the parsed type only."""
    if hive.kind in _SQL_SCALARS:
        return _SQL_SCALARS[hive.kind]
    if hive.kind == "decimal":
        return f"DECIMAL({hive.params[0]}, {hive.params[1]})"
    if hive.kind == "array":
        return f"ARRAY({_sql_type(hive.children[0])})"
    if hive.kind == "map":
        return f"MAP({_sql_type(hive.children[0])}, {_sql_type(hive.children[1])})"
    if hive.kind == "struct":
        return "ROW(" + ", ".join(f"{_q(name)} {_sql_type(child)}"
                                  for name, child in zip(hive.field_names, hive.children)) + ")"
    raise DataCatalogCompilerError("a column type has no SQL type")


def _union_column_text(table: ResolvedTable, branch: UnionBranch, name: str) -> str:
    """A typed column of a branch: the column, the column cast to the union type when its own type is narrower, or
    a NULL of the union type when the branch lacks it, so every branch of a statement has the same types (a branch
    of bare NULLs would leave Athena an unknown type)."""
    sql_type = _sql_type(table.columns[name].hive)
    if name not in branch.present:
        return f"CAST(NULL AS {sql_type}) AS {_q(name)}"
    if name in branch.widened:
        return f"CAST({_q(name)} AS {sql_type}) AS {_q(name)}"
    return _q(name)


def _union_branch_text(table: ResolvedTable, branch: UnionBranch) -> str:
    pieces = [_union_column_text(table, branch, name) for name in table.union_columns]
    pieces.append(f"{_hex_expression(table.union_database_id)} AS {_q(UNION_DATABASE_COLUMN)}")
    pieces.append(f"{_hex_expression(branch.asset_id)} AS {_q(UNION_ASSET_COLUMN)}")
    return f"SELECT {', '.join(pieces)} FROM {_q(table.glue_database)}.{_q(branch.glue_table)}"


def _union_from_text(table: ResolvedTable, keys: Sequence[str]) -> str:
    by_key = {branch.asset_key: branch for branch in table.union or ()}
    return "(" + " UNION ALL ".join(_union_branch_text(table, by_key[key]) for key in keys) + ")"


def split_union_branches(table: ResolvedTable) -> List[Tuple[str, ...]]:
    """The keys of the union's branches cut into statements: at most ``MAX_UNION_BRANCHES_PER_STATEMENT`` branches
    and at most ``MAX_STATEMENT_BYTES`` minus a fixed overhead of text each. Deterministic, in key order."""
    budget = MAX_STATEMENT_BYTES - UNION_STATEMENT_OVERHEAD_BYTES
    chunks: List[List[str]] = []
    used = 0
    for branch in sorted(table.union or (), key=lambda item: item.asset_key):
        size = len(_union_branch_text(table, branch).encode("utf-8")) + len(" UNION ALL ")
        if not chunks or len(chunks[-1]) >= MAX_UNION_BRANCHES_PER_STATEMENT or used + size > budget:
            chunks.append([])
            used = 0
        chunks[-1].append(branch.asset_key)
        used += size
    return [tuple(chunk) for chunk in chunks]


class _Compiler:
    def __init__(self, request: DataCatalogQueryRequestModel, table: ResolvedTable, scope: CompileScope):
        self.request = request
        self.table = table
        self.scope = scope
        self.emitter = _Emitter()
        self.warnings: List[str] = []
        self.columns: List[Dict[str, str]] = []
        self.visible_aliases: List[str] = []
        self.alias_of: Dict[str, str] = {}
        self.map_key_positions: Dict[Tuple[Any, ...], List[int]] = {}  # 1-based select positions of each map-key projection
        self.hidden: Dict[str, str] = {}
        self.hidden_aliases: List[str] = []
        self.bucket_positions: List[int] = []  # 1-based select positions of the bucket projections

    # -- helpers -----------------------------------------------------------------------------------------

    def _param(self, rendered: str) -> None:
        self.emitter.add(rendered)

    def _expr(self, resolved: _Ref) -> str:
        for rendered in _ref_parameters(resolved):
            self._param(rendered)
        return resolved.sql

    # -- predicates --------------------------------------------------------------------------------------

    def _predicate(self, node: Any, top: bool, where: str) -> str:
        if isinstance(node, DataCatalogBoolPredicateModel):
            joiner = f" {node.kind.upper()} "
            text = joiner.join(self._predicate(child, False, f"{where}.args.{i}") for i, child in enumerate(node.args))
            return text if top else f"({text})"
        if isinstance(node, DataCatalogNotPredicateModel):
            return f"NOT ({self._predicate(node.arg, True, where + '.arg')})"
        resolved = _resolve_ref(self.table, node.ref, where + ".ref")
        if node.kind not in _allowed_predicates(self.table, resolved):
            raise _invalid(f"{where}: this predicate is not allowed on the column type")
        if isinstance(node, DataCatalogNullPredicateModel):
            return f"{self._expr(resolved)} IS {'NOT ' if node.negate else ''}NULL"
        if isinstance(node, DataCatalogTextPredicateModel):
            return self._text(node, resolved)
        if isinstance(node, DataCatalogArrayContainsPredicateModel):
            return self._array_contains(node, resolved, where)
        if isinstance(node, DataCatalogTimeRangePredicateModel):
            return self._time_range(node, resolved, where)
        return self._comparison(node, resolved, where)

    def _comparison(self, node: Any, resolved: _Ref, where: str) -> str:
        if isinstance(node, DataCatalogCmpPredicateModel):
            literals = [node.literal]
        else:
            literals = list(node.literals)
        value_hive = resolved.hive
        value_sql = resolved.sql
        if resolved.map_value_is_string:
            cast = _numeric_literals_cast(literals)
            if cast is not None:
                value_sql = f"TRY_CAST({value_sql} AS {cast})"
                value_hive = parse_hive_type("bigint" if cast == "BIGINT" else "double")
        if isinstance(node, DataCatalogCmpPredicateModel):
            if value_hive.kind == "boolean" and node.op not in ("eq", "ne"):
                raise _invalid(f"{where}: a boolean supports eq and ne only")
        for rendered in _ref_parameters(resolved):
            self._param(rendered)
        rendered_literals = [render_literal(value, value_hive) for value in literals]
        for rendered in rendered_literals:
            self._param(rendered)
        if isinstance(node, DataCatalogCmpPredicateModel):
            return _render_cmp(value_sql, node.op)
        if isinstance(node, DataCatalogInPredicateModel):
            marks = ", ".join("?" for _ in rendered_literals)
            return f"{value_sql} {'NOT ' if node.negate else ''}IN ({marks})"
        return f"({value_sql} BETWEEN ? AND ?)"

    def _text(self, node: DataCatalogTextPredicateModel, resolved: _Ref) -> str:
        for rendered in _ref_parameters(resolved):
            self._param(rendered)
        if node.op == "contains":
            self._param(_render_string(node.literal))
            return f"strpos({resolved.sql}, ?) > 0"
        self._param(_render_like(node.op, node.literal))
        return f"{resolved.sql} LIKE ? ESCAPE '\\'"

    def _array_contains(self, node: DataCatalogArrayContainsPredicateModel, resolved: _Ref, where: str) -> str:
        element = resolved.hive.children[0]
        if element.kind in _WIDE_KINDS:
            raise _invalid(f"{where}: arrayContains needs an array of a scalar type")
        for rendered in _ref_parameters(resolved):
            self._param(rendered)
        self._param(render_literal(node.literal, element))
        return f"contains({resolved.sql}, ?)"

    def _time_range(self, node: DataCatalogTimeRangePredicateModel, resolved: _Ref, where: str) -> str:
        for rendered in _ref_parameters(resolved):
            self._param(rendered)
        self._param(render_literal(node.from_, resolved.hive))
        for rendered in _ref_parameters(resolved):
            self._param(rendered)
        self._param(render_literal(node.to, resolved.hive))
        return f"({resolved.sql} >= ? AND {resolved.sql} < ?)"

    # -- projections -------------------------------------------------------------------------------------

    def _projections(self) -> List[str]:
        request = self.request
        if request.mode == "files":
            return self._files_projections()
        parts: List[str] = []
        wide = 0
        for index, item in enumerate(request.select or []):
            alias = f"c{index}"
            where = f"select.{index}"
            if isinstance(item, DataCatalogColumnProjectionModel):
                resolved = _resolve_ref(self.table, item.ref, where + ".ref")
                if _is_wide(resolved.hive):
                    wide += 1
                sql, type_text = _wrap_projection(self._expr(resolved), resolved.hive)
                name = item.as_ or _logical_name(item.ref)
                if item.ref.mapKey is not None:
                    self.map_key_positions.setdefault(_ref_identity(item.ref), []).append(index + 1)
            elif isinstance(item, DataCatalogBucketProjectionModel):
                sql, type_text = self._bucket(item, where)
                name = item.as_
                self.bucket_positions.append(index + 1)
            else:
                sql, type_text = self._aggregate(item, where)
                name = item.as_
            if name in self.alias_of:
                raise _invalid(f"{where}: duplicate output name")
            if self.table.union is not None and name in (UNION_ASSET_COLUMN, UNION_ASSET_NAME_COLUMN) and not (
                    isinstance(item, DataCatalogColumnProjectionModel) and item.ref.path() == UNION_ASSET_COLUMN
                    and item.ref.mapKey is None and name == UNION_ASSET_COLUMN):
                raise _invalid(f"{where}: this output name is reserved for a query across assets")
            self.alias_of[name] = alias
            self.visible_aliases.append(alias)
            self.columns.append({"name": name, "type": type_text})
            parts.append(f"{sql} AS {_q(alias)}")
        if wide and len(request.select or []) > MAX_WIDE_PROJECTIONS:
            raise _invalid(f"at most {MAX_WIDE_PROJECTIONS} projections are allowed with a wide column")
        if self.table.union is not None and request.mode == "rows" and UNION_ASSET_COLUMN not in self.alias_of:
            alias = f"c{len(request.select or [])}"
            self.alias_of[UNION_ASSET_COLUMN] = alias
            self.visible_aliases.append(alias)
            self.columns.append({"name": UNION_ASSET_COLUMN, "type": "string"})
            parts.append(f"{_q(UNION_ASSET_COLUMN)} AS {_q(alias)}")
        return parts

    def _bucket(self, item: DataCatalogBucketProjectionModel, where: str) -> Tuple[str, str]:
        """The start of each row's time bucket: a floor to a multiple of ``width`` for an integer column (exact, in
        integer arithmetic), ``date_trunc`` for a timestamp column. ``width`` is an integer the model bounded, written
        as a number as ``LIMIT`` is; the unit is one of four fixed words."""
        resolved = _resolve_ref(self.table, item.ref, where + ".ref")
        kind = resolved.hive.kind
        column = self._expr(resolved)
        if kind in _INTEGER_RANGES:
            if item.unit is not None:
                raise _invalid(f"{where}: an integer time column takes a width, not a unit")
            if item.width == 1:
                return column, "bigint"
            width = int(item.width)
            return f"({column} - ((({column} % {width}) + {width}) % {width}))", "bigint"
        if kind == "timestamp":
            if item.unit is None:
                raise _invalid(f"{where}: a timestamp column takes a unit")
            return f"date_trunc('{item.unit}', {column})", "timestamp"
        raise _invalid(f"{where}: a bucket needs an integer or timestamp column")

    def _aggregate(self, item: DataCatalogAggregateProjectionModel, where: str) -> Tuple[str, str]:
        if item.ref is None:
            return "count(*)", "bigint"
        resolved = _resolve_ref(self.table, item.ref, where + ".ref")
        kind = resolved.hive.kind
        fn = item.fn
        if fn == "count":
            return f"count({self._expr(resolved)})", "bigint"
        if fn == "countDistinct":
            if _is_wide(resolved.hive):
                raise _invalid(f"{where}: countDistinct needs a scalar column")
            self.warnings.append("approximate:countDistinct")
            return f"approx_distinct({self._expr(resolved)})", "bigint"
        if fn in ("sum", "avg"):
            if kind not in _NUMERIC_KINDS:
                raise _invalid(f"{where}: {fn} needs a numeric column")
            expression = self._expr(resolved)
            if fn == "avg":
                return f"avg({expression})", "double" if kind != "decimal" else _type_text(resolved.hive)
            if kind in _INTEGER_RANGES:
                return f"sum({expression})", "bigint"
            if kind == "decimal":
                return f"sum({expression})", f"decimal(38,{resolved.hive.params[1]})"
            return f"sum({expression})", "double"
        if kind not in _ORDERED_KINDS:
            raise _invalid(f"{where}: {fn} needs an ordered column")
        sql, type_text = _wrap_projection(f"{fn}({self._expr(resolved)})", resolved.hive)
        return sql, type_text

    def _files_projections(self) -> List[str]:
        table = self.table
        if table.union is not None:
            if table.source != "extract" or not table.has_identity:
                raise _invalid("a files query over a logical table needs extract tables with file identity columns")
            identity = [(UNION_DATABASE_COLUMN, "c0"), (UNION_ASSET_COLUMN, "c1"),
                        ("relative_key", "c2"), ("version_id", "c3")]
        elif table.source == "extract" and table.logical_name != FILE_INDEX_TABLE:
            if not table.has_identity:
                raise _invalid("this table has no file identity columns")
            identity = [("relative_key", "c2"), ("version_id", "c3")]
        elif table.logical_name == FILE_INDEX_TABLE:
            identity = [("database_id", "c0"), ("asset_id", "c1"), ("relative_key", "c2"), ("version_id", "c3")]
        else:
            self.hidden["path"] = "h2"
            self.hidden_aliases.append("h2")
            return [f'"$path" AS {_q("h2")}']
        parts = []
        for column, alias in identity:
            if column not in table.columns:
                raise _invalid("this table has no file identity columns")
            parts.append(f"{_q(column)} AS {_q(alias)}")
            self.visible_aliases.append(alias)
            self.alias_of[column] = alias
            self.columns.append({"name": column, "type": "string"})
        return parts

    def _hidden_projections(self) -> List[str]:
        scope = self.scope
        if scope.kind != "database" or self.request.mode == "aggregate":
            return []
        for column in ("database_id", "asset_id"):
            if column not in self.table.columns:
                raise _invalid("this table cannot be queried across assets")
        self.hidden["databaseId"] = "h0"
        self.hidden["assetId"] = "h1"
        self.hidden_aliases.extend(("h0", "h1"))
        return [f'{_q("database_id")} AS {_q("h0")}', f'{_q("asset_id")} AS {_q("h1")}']

    # -- the statement -----------------------------------------------------------------------------------

    def _scope_text(self, keys: Optional[Tuple[str, ...]], reuse_eligible: bool) -> str:
        scope = self.scope
        if self.table.union is not None:
            parts = ["TRUE"]
        elif self.table.logical_name == FILE_INDEX_TABLE or scope.kind == "database":
            parts = [f'{_q("db_key")} = \'{scope.db_key}\'']
            if scope.kind == "asset":
                parts.append(f'{_q("asset_key")} = \'{scope.asset_key}\'')
            elif keys is not None:
                parts.append(f'{_q("asset_key")} IN ({", ".join(chr(39) + key + chr(39) for key in keys)})')
        else:
            parts = ["TRUE"]
        if reuse_eligible:
            parts.append(f"'{scope.generation}' <> ''")
        return " AND ".join(parts)

    def _group_by(self) -> str:
        """``GROUP BY``. A plain or struct-field column is grouped by its quoted expression, so the grouping keeps the
        full value (a position would group by the 2,048-character projection and merge long strings) and an
        ``ORDER BY`` on the column stays a grouping expression. A map key is grouped by select position: a probe
        showed that ``GROUP BY element_at(m, ?)`` fails as a parameter (each ``?`` is a separate parameter, so the
        select item and the grouping expression differ), and a later probe (2026-12-11, Athena engine v3) showed ``GROUP BY 1``
        works for a parameterised map key; ``GROUP BY`` a select alias fails. The position is an integer the compiler
        counts, never caller text. A map key selected twice has a ``?`` per select item, so every position of that key
        is listed (``GROUP BY 1, 2``). A map key that is not selected would need a second parameter and is refused."""
        parts = []
        for index, ref in enumerate(self.request.groupBy or []):
            resolved = _resolve_ref(self.table, ref, f"groupBy.{index}")
            if _is_wide(resolved.hive):
                raise _invalid(f"groupBy.{index}: a grouping column must be a scalar type")
            if ref.mapKey is None:
                parts.append(self._expr(resolved))
                continue
            positions = self.map_key_positions.get(_ref_identity(ref))
            if not positions:
                raise _invalid(f"groupBy.{index}: grouping by a map key needs the same key in the select list")
            parts.extend(str(position) for position in positions)
        parts.extend(str(position) for position in self.bucket_positions)
        return ", ".join(parts)

    def _order_by(self) -> str:
        request = self.request
        if not request.orderBy:
            return ""
        parts: List[str] = []
        ordered_aliases = set()
        grouped = {(r.column, tuple(r.field or ()), r.mapKey) for r in request.groupBy or []}
        for index, key in enumerate(request.orderBy):
            where = f"orderBy.{index}"
            if key.alias is not None:
                alias = self.alias_of.get(key.alias)
                if alias is None:
                    raise _invalid(f"{where}: unknown alias")
                target = _q(alias)
                ordered_aliases.add(alias)
            else:
                resolved = _resolve_ref(self.table, key.ref, where + ".ref")
                if _is_wide(resolved.hive):
                    raise _invalid(f"{where}: an ordering column must be a scalar type")
                if request.mode == "aggregate" and (key.ref.column, tuple(key.ref.field or ()),
                                                    key.ref.mapKey) not in grouped:
                    raise _invalid(f"{where}: an aggregate query orders by a grouped column or an alias")
                if request.mode == "files":
                    alias = self.alias_of.get(resolved.path)
                    if alias is None or key.ref.mapKey is not None:
                        raise _invalid(f"{where}: a files query orders by an identity column")
                    target = _q(alias)
                    ordered_aliases.add(alias)
                elif request.mode == "aggregate" and key.ref.mapKey is not None:
                    # the key is already a parameter in the select list; a second one would not be the same expression
                    positions = self.map_key_positions.get(_ref_identity(key.ref))
                    if not positions:
                        raise _invalid(f"{where}: ordering by a map key needs the same key in the select list")
                    alias = f"c{positions[0] - 1}"
                    target = _q(alias)
                    ordered_aliases.add(alias)
                else:
                    target = self._expr(resolved)
            piece = f"{target} {key.direction.upper()}"
            if key.nulls is not None:
                piece += f" NULLS {key.nulls.upper()}"
            parts.append(piece)
        if request.mode == "rows" and self.table.has_identity:
            parts.extend((_q("relative_key"), _q("version_id")))
        else:
            parts.extend(_q(alias) for alias in self.visible_aliases + self.hidden_aliases
                         if alias not in ordered_aliases)
        return ", ".join(parts)


def _ref_identity(ref: DataCatalogColumnRefModel) -> Tuple[Any, ...]:
    """The column, struct path and map key of a reference: two references with the same identity are the same expression."""
    return ref.column, tuple(ref.field or ()), ref.mapKey


def _logical_name(ref: DataCatalogColumnRefModel) -> str:
    return ref.path() if ref.mapKey is None else f"{ref.path()}['{ref.mapKey}']"


def _chunk_keys(scope: CompileScope) -> List[Optional[Tuple[str, ...]]]:
    if scope.kind == "asset" or scope.all_assets_in_database:
        return [None]
    keys = tuple(sorted(set(scope.asset_keys)))
    if not keys:
        raise DataCatalogCompilerError("a database scope holds no assets")
    size = DATA_CATALOG_MAX_KEYS_PER_STATEMENT
    chunks = [keys[start:start + size] for start in range(0, len(keys), size)]
    if len(chunks) > MAX_CHUNKS_PER_QUERY:
        raise DataCatalogScopeTooLarge("the query scope exceeds the maximum number of assets")
    return chunks


BUCKETS_OVER_LIMIT_WARNING = "buckets:overLimit"


def _bucket_warnings(request: DataCatalogQueryRequestModel) -> List[str]:
    """``buckets:overLimit`` when an integer bucket's ``timeRange`` on the same column (in the top-level conjunction)
    spans more buckets than the limit returns, so a chart would miss its end. Advisory: the query still runs."""
    buckets = [item for item in request.select or [] if isinstance(item, DataCatalogBucketProjectionModel)
               and item.unit is None]
    if not buckets:
        return []
    pending, ranges = [request.where], []
    while pending:
        node = pending.pop()
        if isinstance(node, DataCatalogBoolPredicateModel) and node.kind == "and":
            pending.extend(node.args)
        elif isinstance(node, DataCatalogTimeRangePredicateModel):
            ranges.append(node)
    for bucket in buckets:
        for node in ranges:
            if node.ref.path() != bucket.ref.path() or not all(
                    isinstance(v, int) and not isinstance(v, bool) for v in (node.from_, node.to)):
                continue
            count = -(-(node.to - node.from_) // bucket.width) + 1
            if count > request.limit:
                return [BUCKETS_OVER_LIMIT_WARNING]
    return []


def _check_union(table: ResolvedTable, scope: CompileScope) -> None:
    """A union is compiled only for a database scope that names its assets, and only over branches that belong to
    the scope and name the asset's own Glue table. Anything else is a defect, not a bad request."""
    if table.logical_name == FILE_INDEX_TABLE or scope.kind != "database" or scope.all_assets_in_database \
            or not scope.asset_keys:
        raise DataCatalogCompilerError("a logical-table union needs a database scope with named assets")
    if not table.union_database_id or not table.union:
        raise DataCatalogCompilerError("a union holds no assets")
    allowed = set(scope.asset_keys)
    seen = set()
    for branch in table.union:
        if HEX32.fullmatch(branch.asset_key) is None or branch.asset_key not in allowed or branch.asset_key in seen:
            raise DataCatalogCompilerError("a union branch is outside the scope")
        if branch.glue_table != f"a_{branch.asset_key}_{table.logical_name}":
            raise DataCatalogCompilerError("a union branch names another Glue table than the asset's")
        if not branch.present <= set(table.union_columns) or not branch.widened <= branch.present:
            raise DataCatalogCompilerError("a union branch holds a column the union does not")
        seen.add(branch.asset_key)
    if not set(table.union_columns) <= {path for path in table.columns if "." not in path}:
        raise DataCatalogCompilerError("a union column is not on the allow-list")
    if any(name in table.union_columns for name in UNION_LITERAL_COLUMNS):
        raise DataCatalogCompilerError("a union column is reserved")


def compile_query(request: DataCatalogQueryRequestModel, table: ResolvedTable, scope: CompileScope, *,
                  reuse_max_age_minutes: int) -> CompiledQuery:
    """Compile a validated request for one resolved table and one scope. Deterministic."""
    if request.table != table.logical_name:
        raise DataCatalogCompilerError("the request names another table than the resolved one")
    if table.union is not None:
        _check_union(table, scope)
        chunk_keys = [chunk for chunk in split_union_branches(table)]
        if not chunk_keys:
            raise DataCatalogCompilerError("a union holds no assets")
        if len(chunk_keys) > MAX_CHUNKS_PER_QUERY:
            raise DataCatalogScopeTooLarge("the query scope exceeds the maximum number of assets")
    else:
        if table.logical_name == FILE_INDEX_TABLE:
            if table.glue_table != FILE_INDEX_TABLE:
                raise DataCatalogCompilerError("the file index is not the expected Glue table")
        else:
            if scope.kind != "asset":
                raise _invalid("this table can only be queried for one asset")
            if table.glue_table != f"a_{scope.asset_key}_{table.logical_name}":
                raise DataCatalogCompilerError("the Glue table is not the asset's table")
        chunk_keys = _chunk_keys(scope)
    if request.mode == "aggregate" and len(chunk_keys) > 1:
        raise DataCatalogScopeTooLarge("the query scope exceeds the maximum number of assets")

    compiler = _Compiler(request, table, scope)
    # The text is built in SQL order: the projections, then the predicate, then GROUP BY, then ORDER BY, so
    # the parameters collect in the order their markers appear.
    projections = compiler._projections()
    projections.extend(compiler._hidden_projections())
    predicate = compiler._predicate(request.where, True, "where") if request.where is not None else "TRUE"
    group_by = compiler._group_by()
    order_by = compiler._order_by()

    reuse_eligible = bool(scope.kind == "asset" and not compiler.emitter.parameters and reuse_max_age_minutes > 0
                          and scope.generation is not None)
    verb = "SELECT DISTINCT" if request.mode == "files" else "SELECT"
    tail = ""
    if group_by:
        tail += f" GROUP BY {group_by}"
    if order_by:
        tail += f" ORDER BY {order_by}"
    chunks: List[CompiledChunk] = []
    for index, keys in enumerate(chunk_keys):
        source = (_union_from_text(table, keys) if table.union is not None
                  else f"{_q(table.glue_database)}.{_q(table.glue_table)}")
        text = (f'{verb} {", ".join(projections)} FROM {source} '
                f'WHERE ({compiler._scope_text(keys, reuse_eligible)}) AND ({predicate}){tail} '
                f'LIMIT {request.limit}')
        if len(text.encode("utf-8")) > MAX_STATEMENT_BYTES:
            raise DataCatalogScopeTooLarge("the compiled statement is too large")
        chunks.append(CompiledChunk(index, text, tuple(compiler.emitter.parameters)))

    warnings = list(dict.fromkeys(compiler.warnings + _bucket_warnings(request)))
    if len(chunks) > 1 and request.orderBy:
        warnings.append("order:perChunk")
    sql_sha256 = hashlib.sha256("\n".join(chunk.query_string for chunk in chunks).encode("utf-8")).hexdigest()
    compiled = CompiledQuery(
        chunks=tuple(chunks), columns=tuple(compiler.columns), hidden=dict(compiler.hidden),
        aliases=tuple(compiler.visible_aliases + compiler.hidden_aliases), warnings=tuple(warnings),
        reuse_eligible=reuse_eligible, sql_sha256=sql_sha256, limit=request.limit, mode=request.mode)
    # The last step. The independent token walk and the re-read of the text and of each parameter must agree.
    expected = [expected_chunk_tokens(request, table, scope, keys, reuse_eligible=reuse_eligible)
                for keys in chunk_keys]
    verify_compiled(compiled, table, scope, expected, expected_parameters(request, table, scope))
    return compiled


# --------------------------------------------------------------------------------------------------------------
# The Athena call
# --------------------------------------------------------------------------------------------------------------

def start_query_execution_kwargs(compiled: CompiledQuery, chunk: CompiledChunk, *, query_id: str, workgroup: str,
                                 glue_database: str, reuse_max_age_minutes: int) -> Dict[str, Any]:
    """The ``StartQueryExecution`` arguments of one chunk. No ``ResultConfiguration`` (the workgroup enforces it),
    one ``ClientRequestToken`` per chunk and ``ResultReuseConfiguration`` only for an eligible query."""
    # A job id is 26 characters; the prefix keeps every chunk token inside Athena's 32 to 128.
    token = f"vams-dc-{query_id}-{chunk.index}"
    if not 32 <= len(token) <= 128:
        raise DataCatalogCompilerError("the client request token is outside 32 to 128 characters")
    kwargs: Dict[str, Any] = {
        "QueryString": chunk.query_string,
        "WorkGroup": workgroup,
        "QueryExecutionContext": {"Catalog": ATHENA_CATALOG, "Database": glue_database},
        "ClientRequestToken": token,
    }
    if chunk.parameters:
        kwargs["ExecutionParameters"] = list(chunk.parameters)
    if compiled.reuse_eligible:
        kwargs["ResultReuseConfiguration"] = {
            "ResultReuseByAgeConfiguration": {"Enabled": True, "MaxAgeInMinutes": reuse_max_age_minutes}}
    return kwargs


# --------------------------------------------------------------------------------------------------------------
# The tokenizer self-check
# --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SqlToken:
    """``kind`` is ``QIDENT``, ``STRING``, ``NUMBER``, ``WORD``, ``PARAM``, ``PUNCT`` or ``TYPED``."""

    kind: str
    text: str


_NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_ASCII_DIGITS = "0123456789"
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TYPED_WORDS = ("DATE", "TIMESTAMP", "DOUBLE", "DECIMAL")
_TWO_CHARACTER_PUNCTUATION = ("<>", ">=", "<=")
_ONE_CHARACTER_PUNCTUATION = "(),.=<>+-%"


class SqlTokenError(ValueError):
    """The text holds something the grammar does not allow (a comment, a terminator, an unterminated quote)."""


def _scan(text: str) -> List[Tuple[str, int, int]]:
    """The tokens of ``text`` as ``(kind, start, end)``. Whitespace is a single space between tokens. A word of
    ``_TYPED_WORDS`` followed by one space and a string folds into one ``TYPED`` token."""
    spans: List[Tuple[str, int, int]] = []
    position = 0
    length = len(text)
    while position < length:
        character = text[position]
        if character == " ":
            position += 1
            continue
        start = position
        if character == '"':
            end = text.find('"', position + 1)
            if end == -1 or end == position + 1:
                raise SqlTokenError("bad quoted identifier")
            if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text[position + 1:end]):
                raise SqlTokenError("control character in an identifier")
            spans.append(("QIDENT", start, end + 1))
            position = end + 1
        elif character == "'":
            position += 1
            while True:
                end = text.find("'", position)
                if end == -1:
                    raise SqlTokenError("unterminated string")
                if text[end + 1:end + 2] == "'":
                    position = end + 2
                    continue
                position = end + 1
                break
            spans.append(("STRING", start, position))
        elif character == "?":
            spans.append(("PARAM", start, position + 1))
            position += 1
        elif character == "-" and text[position + 1:position + 2] == "-":
            raise SqlTokenError("comment")
        elif character in _ASCII_DIGITS or (character == "-" and text[position + 1:position + 2] in _ASCII_DIGITS
                                           and text[position + 1:position + 2] != ""):
            match = _NUMBER.match(text, position)
            spans.append(("NUMBER", start, match.end()))
            position = match.end()
        elif character.isascii() and (character.isalpha() or character == "_"):
            match = _WORD.match(text, position)
            word = match.group(0)
            position = match.end()
            if word in _TYPED_WORDS and text[position:position + 2] == " '":
                end_string = _scan_string_end(text, position + 1)
                spans.append(("TYPED", start, end_string))
                position = end_string
            else:
                spans.append(("WORD", start, position))
        elif text[position:position + 2] in _TWO_CHARACTER_PUNCTUATION:
            spans.append(("PUNCT", start, position + 2))
            position += 2
        elif character == "*":
            previous = spans[-1] if spans else None
            if previous is None or text[previous[1]:previous[2]] != "(" or text[position + 1:position + 2] != ")":
                raise SqlTokenError("a star outside count(*)")
            spans.append(("PUNCT", start, position + 1))
            position += 1
        elif character in _ONE_CHARACTER_PUNCTUATION:
            spans.append(("PUNCT", start, position + 1))
            position += 1
        else:
            raise SqlTokenError("character not allowed")
    return spans


def _scan_string_end(text: str, quote_position: int) -> int:
    position = quote_position + 1
    while True:
        end = text.find("'", position)
        if end == -1:
            raise SqlTokenError("unterminated string")
        if text[end + 1:end + 2] == "'":
            position = end + 2
            continue
        return end + 1


def tokenize_sql_spans(text: str) -> List[Tuple[SqlToken, int, int]]:
    """``tokenize_sql`` with each token's character span, for the mutation tests."""
    return [(SqlToken(kind, text[start:end]), start, end) for kind, start, end in _scan(text)]


def tokenize_sql(text: str) -> List[SqlToken]:
    """The hand-written scanner of the self-check. Raises ``SqlTokenError`` for a comment (``--``, ``/*``, ``*/``), a ``;``,
    a ``*`` outside ``count(*)``, an unterminated quote or any other character."""
    return [token for token, _start, _end in tokenize_sql_spans(text)]


def _t(kind: str, text: str) -> SqlToken:
    return SqlToken(kind, text)


_PARAM = SqlToken("PARAM", "?")
_COMMA = SqlToken("PUNCT", ",")
_OPEN = SqlToken("PUNCT", "(")
_CLOSE = SqlToken("PUNCT", ")")
_DOT = SqlToken("PUNCT", ".")


def _word(text: str) -> SqlToken:
    return SqlToken("WORD", text)


def _ident(name: str) -> SqlToken:
    return SqlToken("QIDENT", f'"{name}"')


def _string(text: str) -> SqlToken:
    return SqlToken("STRING", "'" + text.replace("'", "''") + "'")


def _number(value: int) -> SqlToken:
    return SqlToken("NUMBER", str(value))


_ANY = object()


@dataclass(frozen=True)
class ParamExpectation:
    """What one ``ExecutionParameters`` entry must be, derived from the request and the column type and not from
    the renderer: the token ``kind``, for a ``TYPED`` token its leading ``word``, and the ``value`` the token must
    hold (``_ANY`` checks the kind only)."""

    kind: str
    word: Optional[str] = None
    value: Any = _ANY


def _like_operand(op: str, text: str) -> str:
    """The LIKE operand of a ``startsWith`` or ``endsWith`` literal, written apart from the renderer."""
    escaped = text
    for character in ("\\", "%", "_"):
        escaped = escaped.replace(character, "\\" + character)
    return escaped + "%" if op == "startsWith" else "%" + escaped


def _utc_milliseconds(text: str) -> datetime:
    instant = datetime.fromisoformat(text).astimezone(timezone.utc)
    return instant.replace(microsecond=(instant.microsecond // 1000) * 1000)


class _Expected:
    """The token sequence the request and the scope explain, written from the model and the allow-list alone.
    It calls no renderer, builds no SQL text and shares no helper with ``compile_query``."""

    def __init__(self, request: DataCatalogQueryRequestModel, table: ResolvedTable, scope: CompileScope,
                 chunk_keys: Optional[Tuple[str, ...]], reuse_eligible: bool):
        self.request = request
        self.table = table
        self.scope = scope
        self.chunk_keys = chunk_keys
        self.reuse_eligible = reuse_eligible
        self.names: Dict[str, str] = {}
        self.visible: List[str] = []
        self.hidden: List[str] = []
        self.params: List[ParamExpectation] = []
        self.positions: Dict[Tuple[Any, ...], List[int]] = {}
        self.bucket_positions: List[int] = []

    def _literal(self, value: Any, kind: str, cast: Optional[str] = None) -> None:
        """Record what the parameter of ``value`` must be for a column (or cast) of ``kind``."""
        if cast == "BIGINT" or kind in ("tinyint", "smallint", "int", "bigint"):
            expectation = ParamExpectation("NUMBER", None, value)
        elif cast == "DOUBLE" or kind in ("float", "double"):
            expectation = ParamExpectation("TYPED", "DOUBLE", float(value))
        elif kind == "decimal":
            expectation = ParamExpectation("TYPED", "DECIMAL", value.value if hasattr(value, "value") else str(value))
        elif kind == "string":
            expectation = ParamExpectation("STRING", None, value)
        elif kind == "boolean":
            expectation = ParamExpectation("WORD", None, value)
        elif kind == "date":
            expectation = ParamExpectation("TYPED", "DATE", value.value)
        else:
            expectation = ParamExpectation("TYPED", "TIMESTAMP", _utc_milliseconds(value.value))
        self.params.append(expectation)

    def _type(self, ref: DataCatalogColumnRefModel):
        path = ".".join([ref.column] + list(ref.field or []))
        hive = self.table.columns[path].hive
        return hive.children[1] if ref.mapKey is not None else hive

    def _column(self, ref: DataCatalogColumnRefModel) -> List[SqlToken]:
        tokens: List[SqlToken] = []
        for index, segment in enumerate([ref.column] + list(ref.field or [])):
            if index:
                tokens.append(_DOT)
            tokens.append(_ident(segment))
        if ref.mapKey is not None:
            self.params.append(ParamExpectation("STRING", None, ref.mapKey))
            tokens = [_word("element_at"), _OPEN, *tokens, _COMMA, _PARAM, _CLOSE]
        return tokens

    @staticmethod
    def _wrapped(tokens: List[SqlToken], kind: str) -> List[SqlToken]:
        tail = [_COMMA, _number(1), _COMMA, _number(MAX_CELL_CHARS + 1), _CLOSE]
        if kind in ("string", "binary"):
            return [_word("substr"), _OPEN, *tokens, *tail]
        if kind in ("array", "map", "struct"):
            return [_word("substr"), _OPEN, _word("json_format"), _OPEN, _word("CAST"), _OPEN, *tokens,
                    _word("AS"), _word("JSON"), _CLOSE, _CLOSE, *tail]
        return tokens

    def _projection(self, index: int, item: Any) -> List[SqlToken]:
        alias = f"c{index}"
        if isinstance(item, DataCatalogColumnProjectionModel):
            body = self._wrapped(self._column(item.ref), self._type(item.ref).kind)
            name = item.as_ or (".".join([item.ref.column] + list(item.ref.field or []))
                                if item.ref.mapKey is None else f"{item.ref.column}['{item.ref.mapKey}']")
        elif isinstance(item, DataCatalogBucketProjectionModel):
            name = item.as_
            column = self._column(item.ref)
            if item.unit is not None:
                body = [_word("date_trunc"), _OPEN, _string(item.unit), _COMMA, *column, _CLOSE]
            elif item.width == 1:
                body = column
            else:
                mod, width = SqlToken("PUNCT", "%"), _number(item.width)
                body = [_OPEN, *column, SqlToken("PUNCT", "-"), _OPEN, _OPEN, _OPEN, *column, mod, width, _CLOSE,
                        SqlToken("PUNCT", "+"), width, _CLOSE, mod, width, _CLOSE, _CLOSE]
            self.bucket_positions.append(index + 1)
        else:
            name = item.as_
            if item.ref is None:
                body = [_word("count"), _OPEN, SqlToken("PUNCT", "*"), _CLOSE]
            else:
                function = {"count": "count", "countDistinct": "approx_distinct", "sum": "sum", "avg": "avg",
                            "min": "min", "max": "max"}[item.fn]
                body = [_word(function), _OPEN, *self._column(item.ref), _CLOSE]
                if item.fn in ("min", "max"):
                    body = self._wrapped(body, self._type(item.ref).kind)
        self.names.setdefault(name, alias)
        self.visible.append(alias)
        if isinstance(item, DataCatalogColumnProjectionModel):
            if item.ref.mapKey is not None:
                self.positions.setdefault((item.ref.column, tuple(item.ref.field or ()), item.ref.mapKey), []).append(index + 1)
        return [*body, _word("AS"), _ident(alias)]

    def _projections(self) -> List[SqlToken]:
        request = self.request
        pieces: List[List[SqlToken]] = []
        if request.mode == "files":
            fi = self.table.logical_name == FILE_INDEX_TABLE or self.table.union is not None
            if fi or (self.table.source == "extract"):
                identity = ([("database_id", "c0"), ("asset_id", "c1")] if fi else []) + [
                    ("relative_key", "c2"), ("version_id", "c3")]
                for column, alias in identity:
                    pieces.append([_ident(column), _word("AS"), _ident(alias)])
                    self.names[column] = alias
                    self.visible.append(alias)
            else:
                pieces.append([_ident("$path"), _word("AS"), _ident("h2")])
                self.hidden.append("h2")
        else:
            for index, item in enumerate(request.select or []):
                pieces.append(self._projection(index, item))
            if self.table.union is not None and request.mode == "rows" and UNION_ASSET_COLUMN not in self.names:
                alias = f"c{len(request.select or [])}"
                self.names[UNION_ASSET_COLUMN] = alias
                self.visible.append(alias)
                pieces.append([_ident(UNION_ASSET_COLUMN), _word("AS"), _ident(alias)])
        if self.scope.kind == "database" and request.mode != "aggregate":
            pieces.append([_ident("database_id"), _word("AS"), _ident("h0")])
            pieces.append([_ident("asset_id"), _word("AS"), _ident("h1")])
            self.hidden.extend(("h0", "h1"))
        tokens: List[SqlToken] = []
        for index, piece in enumerate(pieces):
            if index:
                tokens.append(_COMMA)
            tokens.extend(piece)
        return tokens

    def _scope(self) -> List[SqlToken]:
        scope = self.scope
        tokens: List[SqlToken]
        if self.table.union is not None:
            tokens = [_word("TRUE")]
        elif self.table.logical_name == FILE_INDEX_TABLE or scope.kind == "database":
            tokens = [_ident("db_key"), SqlToken("PUNCT", "="), _string(scope.db_key)]
            if scope.kind == "asset":
                tokens += [_word("AND"), _ident("asset_key"), SqlToken("PUNCT", "="), _string(scope.asset_key)]
            elif self.chunk_keys is not None:
                tokens += [_word("AND"), _ident("asset_key"), _word("IN"), _OPEN]
                for index, key in enumerate(self.chunk_keys):
                    if index:
                        tokens.append(_COMMA)
                    tokens.append(_string(key))
                tokens.append(_CLOSE)
        else:
            tokens = [_word("TRUE")]
        if self.reuse_eligible:
            tokens += [_word("AND"), _string(str(scope.generation)), SqlToken("PUNCT", "<>"), _string("")]
        return tokens

    def _cast(self, ref: DataCatalogColumnRefModel, literals: Sequence[Any]) -> Optional[str]:
        if ref.mapKey is not None and self._type(ref).kind == "string" and not all(
                isinstance(value, str) for value in literals):
            return "BIGINT" if all(isinstance(value, int) and not isinstance(value, bool)
                                   for value in literals) else "DOUBLE"
        return None

    def _value(self, ref: DataCatalogColumnRefModel, literals: Sequence[Any]) -> List[SqlToken]:
        """The compared expression, then the expectation of each literal, in the order the markers appear."""
        cast = self._cast(ref, literals)
        tokens = self._column(ref)
        for value in literals:
            self._literal(value, self._type(ref).kind, cast)
        if cast is not None:
            return [_word("TRY_CAST"), _OPEN, *tokens, _word("AS"), _word(cast), _CLOSE]
        return tokens

    def _predicate(self, node: Any, top: bool) -> List[SqlToken]:
        if isinstance(node, DataCatalogBoolPredicateModel):
            tokens: List[SqlToken] = []
            for index, child in enumerate(node.args):
                if index:
                    tokens.append(_word(node.kind.upper()))
                tokens.extend(self._predicate(child, False))
            return tokens if top else [_OPEN, *tokens, _CLOSE]
        if isinstance(node, DataCatalogNotPredicateModel):
            return [_word("NOT"), _OPEN, *self._predicate(node.arg, True), _CLOSE]
        if isinstance(node, DataCatalogNullPredicateModel):
            return [*self._column(node.ref), _word("IS"), *([_word("NOT")] if node.negate else []), _word("NULL")]
        if isinstance(node, DataCatalogTextPredicateModel):
            column = self._column(node.ref)
            if node.op == "contains":
                self.params.append(ParamExpectation("STRING", None, node.literal))
                return [_word("strpos"), _OPEN, *column, _COMMA, _PARAM, _CLOSE, SqlToken("PUNCT", ">"), _number(0)]
            self.params.append(ParamExpectation("STRING", None, _like_operand(node.op, node.literal)))
            return [*column, _word("LIKE"), _PARAM, _word("ESCAPE"), _string("\\")]
        if isinstance(node, DataCatalogArrayContainsPredicateModel):
            column = self._column(node.ref)
            self._literal(node.literal, self._type(node.ref).children[0].kind)
            return [_word("contains"), _OPEN, *column, _COMMA, _PARAM, _CLOSE]
        if isinstance(node, DataCatalogTimeRangePredicateModel):
            kind = self._type(node.ref).kind
            first = self._column(node.ref)
            self._literal(node.from_, kind if kind not in ("tinyint", "smallint", "int", "bigint") else "bigint")
            second = self._column(node.ref)
            self._literal(node.to, kind if kind not in ("tinyint", "smallint", "int", "bigint") else "bigint")
            return [_OPEN, *first, SqlToken("PUNCT", ">="), _PARAM, _word("AND"),
                    *second, SqlToken("PUNCT", "<"), _PARAM, _CLOSE]
        if isinstance(node, DataCatalogCmpPredicateModel):
            return [*self._value(node.ref, [node.literal]), SqlToken("PUNCT", CMP_OPS[node.op]), _PARAM]
        if isinstance(node, DataCatalogInPredicateModel):
            tokens = [*self._value(node.ref, node.literals), *([_word("NOT")] if node.negate else []),
                      _word("IN"), _OPEN]
            for index in range(len(node.literals)):
                if index:
                    tokens.append(_COMMA)
                tokens.append(_PARAM)
            return [*tokens, _CLOSE]
        return [_OPEN, *self._value(node.ref, node.literals), _word("BETWEEN"), _PARAM, _word("AND"), _PARAM, _CLOSE]

    def _order(self) -> List[SqlToken]:
        request = self.request
        if not request.orderBy:
            return []
        pieces: List[List[SqlToken]] = []
        used = set()
        for key in request.orderBy:
            if key.alias is not None:
                alias = self.names[key.alias]
                target = [_ident(alias)]
                used.add(alias)
            elif request.mode == "files":
                alias = self.names[".".join([key.ref.column] + list(key.ref.field or []))]
                target = [_ident(alias)]
                used.add(alias)
            elif request.mode == "aggregate" and key.ref.mapKey is not None:
                alias = f"c{self.positions[(key.ref.column, tuple(key.ref.field or ()), key.ref.mapKey)][0] - 1}"
                target = [_ident(alias)]
                used.add(alias)
            else:
                target = self._column(key.ref)
            piece = [*target, _word(key.direction.upper())]
            if key.nulls is not None:
                piece += [_word("NULLS"), _word(key.nulls.upper())]
            pieces.append(piece)
        if request.mode == "rows" and self.table.has_identity:
            pieces += [[_ident("relative_key")], [_ident("version_id")]]
        else:
            pieces += [[_ident(alias)] for alias in self.visible + self.hidden if alias not in used]
        tokens: List[SqlToken] = [_word("ORDER"), _word("BY")]
        for index, piece in enumerate(pieces):
            if index:
                tokens.append(_COMMA)
            tokens.extend(piece)
        return tokens

    def _source(self) -> List[SqlToken]:
        table = self.table
        if table.union is None:
            return [_ident(table.glue_database), _DOT, _ident(table.glue_table)]
        by_key = {branch.asset_key: branch for branch in table.union}
        tokens: List[SqlToken] = [_OPEN]
        for index, key in enumerate(self.chunk_keys or ()):
            branch = by_key[key]
            if index:
                tokens += [_word("UNION"), _word("ALL")]
            tokens.append(_word("SELECT"))
            for name in table.union_columns:
                type_tokens = _type_tokens(table.columns[name].hive)
                if name not in branch.present:
                    tokens += [_word("CAST"), _OPEN, _word("NULL"), _word("AS"), *type_tokens, _CLOSE,
                               _word("AS"), _ident(name)]
                elif name in branch.widened:
                    tokens += [_word("CAST"), _OPEN, _ident(name), _word("AS"), *type_tokens, _CLOSE,
                               _word("AS"), _ident(name)]
                else:
                    tokens.append(_ident(name))
                tokens.append(_COMMA)
            for value, name in ((table.union_database_id, UNION_DATABASE_COLUMN), (branch.asset_id, UNION_ASSET_COLUMN)):
                tokens += [_word("from_utf8"), _OPEN, _word("from_hex"), _OPEN, _string(value.encode("utf-8").hex()),
                           _CLOSE, _CLOSE, _word("AS"), _ident(name)]
                if name == UNION_DATABASE_COLUMN:
                    tokens.append(_COMMA)
            tokens += [_word("FROM"), _ident(table.glue_database), _DOT, _ident(branch.glue_table)]
        tokens.append(_CLOSE)
        return tokens

    def tokens(self) -> Tuple[SqlToken, ...]:
        request = self.request
        out: List[SqlToken] = [_word("SELECT")]
        if request.mode == "files":
            out.append(_word("DISTINCT"))
        out += self._projections()
        out += [_word("FROM"), *self._source(), _word("WHERE"), _OPEN, *self._scope(), _CLOSE, _word("AND"), _OPEN,
                *(self._predicate(request.where, True) if request.where is not None else [_word("TRUE")]), _CLOSE]
        if request.groupBy or self.bucket_positions:
            out += [_word("GROUP"), _word("BY")]
            pieces: List[List[SqlToken]] = []
            for ref in request.groupBy or []:
                if ref.mapKey is None:
                    pieces.append(self._column(ref))
                    continue
                pieces.extend([_number(position)]
                              for position in self.positions[(ref.column, tuple(ref.field or ()), ref.mapKey)])
            pieces.extend([_number(position)] for position in self.bucket_positions)
            for index, piece in enumerate(pieces):
                if index:
                    out.append(_COMMA)
                out += piece
        out += self._order()
        out += [_word("LIMIT"), _number(request.limit)]
        return tuple(out)


_TYPE_WORDS = {"tinyint": "TINYINT", "smallint": "SMALLINT", "int": "INTEGER", "bigint": "BIGINT",
               "float": "REAL", "double": "DOUBLE", "string": "VARCHAR", "boolean": "BOOLEAN", "binary": "VARBINARY",
               "date": "DATE", "timestamp": "TIMESTAMP"}


def _type_tokens(hive: HiveType) -> List[SqlToken]:
    """The tokens of a cast type, written from the parsed type apart from ``_sql_type``."""
    if hive.kind in _TYPE_WORDS:
        return [_word(_TYPE_WORDS[hive.kind])]
    if hive.kind == "decimal":
        return [_word("DECIMAL"), _OPEN, _number(hive.params[0]), _COMMA, _number(hive.params[1]), _CLOSE]
    if hive.kind == "array":
        return [_word("ARRAY"), _OPEN, *_type_tokens(hive.children[0]), _CLOSE]
    if hive.kind == "map":
        return [_word("MAP"), _OPEN, *_type_tokens(hive.children[0]), _COMMA, *_type_tokens(hive.children[1]), _CLOSE]
    tokens: List[SqlToken] = [_word("ROW"), _OPEN]
    for index, (name, child) in enumerate(zip(hive.field_names, hive.children)):
        if index:
            tokens.append(_COMMA)
        tokens += [_ident(name), *_type_tokens(child)]
    return [*tokens, _CLOSE]


def expected_chunk_tokens(request: DataCatalogQueryRequestModel, table: ResolvedTable, scope: CompileScope,
                          chunk_keys: Optional[Tuple[str, ...]], *, reuse_eligible: bool) -> Tuple[SqlToken, ...]:
    """The tokens the request and the scope explain for one chunk. It walks the request model and emits tokens
    directly: it calls no renderer and builds no SQL text, so a defect in the renderers cannot make the check pass."""
    return _Expected(request, table, scope, chunk_keys, reuse_eligible).tokens()


def expected_parameters(request: DataCatalogQueryRequestModel, table: ResolvedTable,
                        scope: CompileScope) -> Tuple[ParamExpectation, ...]:
    """What each ``ExecutionParameters`` entry must be (kind, leading word and value), in marker order, derived from
    the request and the column types alone. A string column that receives a bare ``123`` or ``TRUE``, a dropped
    or altered value and an unescaped LIKE operand all differ from it."""
    walker = _Expected(request, table, scope, None, False)
    walker.tokens()
    return tuple(walker.params)


def _self_check_failure(message: str) -> DataCatalogCompilerSelfCheckError:
    return DataCatalogCompilerSelfCheckError(message)


def _canonical_parameter(expectation: ParamExpectation) -> Optional[str]:
    """The one text the parameter may have, built from the expected value apart from the renderers. A rendering that
    is numerically equal but written otherwise (``05``, ``-0``, ``2_5``, ``TIMESTAMP '2026-1-1 ..'``) is refused."""
    value = expectation.value
    if expectation.kind == "STRING":
        return "'" + value.replace("'", "''") + "'"
    if expectation.kind == "NUMBER":
        return str(value)
    if expectation.kind == "WORD":
        return "TRUE" if value else "FALSE"
    if expectation.word == "DOUBLE":
        return f"DOUBLE '{float(value)!r}'"
    if expectation.word == "DECIMAL":
        return f"DECIMAL '{value}'"
    if expectation.word == "DATE":
        return f"DATE '{value}'"
    return (f"TIMESTAMP '{value.year:04d}-{value.month:02d}-{value.day:02d} {value.hour:02d}:{value.minute:02d}:"
            f"{value.second:02d}.{value.microsecond // 1000:03d}'")


def _parameter_matches(token: SqlToken, expectation: ParamExpectation) -> bool:
    if token.kind != expectation.kind:
        return False
    if expectation.value is _ANY:
        return True
    try:
        return token.text == _canonical_parameter(expectation)
    except (ValueError, TypeError, OverflowError, AttributeError):
        return False


def verify_compiled(compiled: CompiledQuery, table: ResolvedTable, scope: CompileScope,
                    expected_tokens: Sequence[Tuple[SqlToken, ...]],
                    expected_parameter_list: Sequence[Any]) -> None:
    """The self-check. Re-read each chunk's text and each parameter with the tokenizer. The text must be exactly the expected
    token sequence; every identifier must be an allow-list segment, a generated alias, the Glue database or table,
    ``db_key``, ``asset_key`` or ``$path``; every word must be a fixed keyword or an allowed function; every
    string must be a scope key, the generation, ``''`` or ``'\\'``; and each parameter must be exactly one literal
    token of the kind, and holding the value, that the request and the column type give (``expected_parameters``).
    An entry that is a plain string checks the token kind only. Any difference raises
    ``DataCatalogCompilerSelfCheckError``."""
    expectations = [item if isinstance(item, ParamExpectation) else ParamExpectation(item)
                    for item in expected_parameter_list]
    allowed_identifiers = {segment for path in table.columns for segment in path.split(".")}
    allowed_identifiers.update(compiled.aliases)
    allowed_identifiers.update((table.glue_database, table.glue_table, "db_key", "asset_key", "$path"))
    allowed_strings = {"", "\\"} | set(BUCKET_UNITS)
    if table.union is not None:
        allowed_identifiers.update(branch.glue_table for branch in table.union)
        allowed_strings.add(table.union_database_id.encode("utf-8").hex())
        allowed_strings.update(branch.asset_id.encode("utf-8").hex() for branch in table.union)
    if scope.generation is not None:
        allowed_strings.add(str(scope.generation))
    if len(expected_tokens) != len(compiled.chunks):
        raise _self_check_failure("chunk count differs")
    for chunk in compiled.chunks:
        try:
            tokens = tokenize_sql(chunk.query_string)
        except SqlTokenError:
            raise _self_check_failure("the compiled text does not tokenise") from None
        if tokens != list(expected_tokens[chunk.index]):
            raise _self_check_failure("the compiled text differs from the expected tokens")
        for token in tokens:
            if token.kind == "QIDENT" and token.text[1:-1] not in allowed_identifiers:
                raise _self_check_failure("an identifier is not on the allow-list")
            if token.kind == "WORD" and token.text not in _ALLOWED_WORDS:
                raise _self_check_failure("a word is not allowed")
            if token.kind == "STRING":
                content = token.text[1:-1].replace("''", "'")
                if HEX32.fullmatch(content) is None and content not in allowed_strings:
                    raise _self_check_failure("a string is not a scope literal")
            if token.kind == "TYPED":
                raise _self_check_failure("a typed literal is not allowed in the text")
        markers = sum(1 for token in tokens if token.kind == "PARAM")
        if not markers == len(chunk.parameters) == len(expectations):
            raise _self_check_failure("the parameter count differs from the markers")
        for parameter, expectation in zip(chunk.parameters, expectations):
            if len(parameter) > MAX_PARAMETER_CHARS:
                raise _self_check_failure("a parameter is too long")
            try:
                parts = tokenize_sql(parameter)
            except SqlTokenError:
                raise _self_check_failure("a parameter does not tokenise") from None
            if len(parts) != 1 or parts[0].text != parameter:
                raise _self_check_failure("a parameter is not one literal")
            if not _parameter_matches(parts[0], expectation):
                raise _self_check_failure("a parameter is not the literal of the expected kind and value")
            if expectation.kind == "WORD" and parameter not in ("TRUE", "FALSE"):
                raise _self_check_failure("a parameter word is not a boolean")
