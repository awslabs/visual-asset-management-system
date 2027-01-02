# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pydantic v1 models of the Asset Data Catalog add-on: the catalog schema (``.vams-catalog/schema.json`` v1),
the query DSL and request models, the paging token and the fixed error texts.

Pydantic is 1.10.13 and the module follows the add-on model lane (``physnaViewer.py``): ``BaseModel`` comes from
``aws_lambda_powertools.utilities.parser``, every class declares ``extra='ignore'``, every list is bounded and
patterns use ``constr(regex=...)``. A recursive model dispatches on its ``kind`` tag in a validator: 1.10.13 cannot
evaluate a string forward reference on Python 3.13 (``update_forward_refs``) and a ``discriminator=`` union adds the
member class name to the error location, so neither is used.

Two rules run through the whole module:

* An error message never echoes a value the caller sent. The text is the dotted location plus Pydantic's message,
  which names a constraint and not the offending value (``format_validation_error``).
* A pattern that ends in ``$`` also matches before a final newline. Patterns here end in ``\\Z``, and the schema
  document's JSON Schema patterns keep the documented text and are re-checked with ``re.fullmatch`` (rule
  ``patternFullMatch``).
"""

import base64
import binascii
import importlib.util
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple, Type, Union

from aws_lambda_powertools.utilities.parser import BaseModel
from pydantic import Field, StrictBool, StrictInt, StrictStr, ValidationError, conint, conlist, constr
from pydantic.errors import PydanticValueError
from pydantic.validators import strict_float_validator

try:  # pragma: no cover - runtime dependent: powertools 2.36 re-exports it, 3.x does not
    from aws_lambda_powertools.utilities.parser import root_validator, validator
except ImportError:  # pragma: no cover
    from pydantic import root_validator, validator  # type: ignore[assignment]

from models.assetsV3 import validate_asset_file_path
from models.pipelines import validate_no_control_characters

try:  # Literal is in typing on every supported Python
    from typing import Literal
except ImportError:  # pragma: no cover
    from typing_extensions import Literal  # type: ignore[assignment]

# The Hive type parser is the canonical ``dataCatalogGlueTypes.py`` of the add-on's handler folder (standard
# library only, vendored byte for byte into the pipeline). A model module does not import a handler package, so
# the file is loaded by path, once.
_GLUE_TYPES_NAME = "vams_data_catalog_glue_types"
_GLUE_TYPES_PATH = (Path(__file__).resolve().parents[2] / "handlers" / "addon" / "assetDataCatalog"
                    / "dataCatalogGlueTypes.py")


def _load_glue_types():
    module = sys.modules.get(_GLUE_TYPES_NAME)
    if module is None:
        spec = importlib.util.spec_from_file_location(_GLUE_TYPES_NAME, _GLUE_TYPES_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[_GLUE_TYPES_NAME] = module
        spec.loader.exec_module(module)
    return module


_glue_types = _load_glue_types()
HiveTypeError = _glue_types.HiveTypeError
parse_hive_type = _glue_types.parse_hive_type

# --------------------------------------------------------------------------------------------------------------
# Limits
# --------------------------------------------------------------------------------------------------------------

MAX_QUERY_BODY_BYTES = 65536
MAX_PREDICATE_NODES = 200
MAX_PREDICATE_DEPTH = 8
MAX_LITERALS = 200
DEFAULT_QUERY_LIMIT = 1000
MAX_QUERY_LIMIT = 10000
MAX_FILES_MODE_LIMIT = 1500
MAX_WARNINGS = 20
DEFAULT_RESULTS_PAGE_SIZE = 200
MAX_RESULTS_PAGE_SIZE = 1000
MAX_ATHENA_TOKEN_CHARS = 1024
MAX_TOKEN_SKIP = 1000
MAX_STARTING_TOKEN_CHARS = 2048

MAX_SCHEMA_BYTES = 262144
MAX_SCHEMA_TABLES = 64
MAX_TABLE_COLUMNS = 512
EXTRACTOR_COLUMNS = ("relative_key", "version_id", "log_time_ns", "publish_time_ns", "sequence")
EXTRACTOR_TIME_COLUMNS = ("log_time_ns", "publish_time_ns")
FILE_INDEX_TABLE = "file_index"

# --------------------------------------------------------------------------------------------------------------
# Error codes and fixed texts
# --------------------------------------------------------------------------------------------------------------

ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET = "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"
ERROR_CODE_DATA_CATALOG_CATALOG_FOLDER_CONFLICT = "DATA_CATALOG_CATALOG_FOLDER_CONFLICT"
ERROR_CODE_DATA_CATALOG_TABLES_NOT_REGISTERED = "DATA_CATALOG_TABLES_NOT_REGISTERED"
ERROR_CODE_DATA_CATALOG_QUERY_INVALID = "DATA_CATALOG_QUERY_INVALID"
ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE = "DATA_CATALOG_SCOPE_TOO_LARGE"
ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND = "DATA_CATALOG_QUERY_NOT_FOUND"
ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT = "DATA_CATALOG_CONCURRENCY_LIMIT"
ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED = "DATA_CATALOG_BYTES_BUDGET_EXCEEDED"
ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED = "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED"

# The fixed message of each code that has one. ``DATA_CATALOG_QUERY_INVALID`` has none: its message is the
# caller-safe validation text.
DATA_CATALOG_ERROR_MESSAGES: Dict[str, str] = {
    ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET: "Asset is not set for Data Catalog",
    ERROR_CODE_DATA_CATALOG_CATALOG_FOLDER_CONFLICT:
        "The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json.",
    ERROR_CODE_DATA_CATALOG_TABLES_NOT_REGISTERED:
        "The asset's tables are not registered yet. Restore the asset's files so that the catalog is rebuilt.",
    ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE: "The query scope exceeds the maximum number of assets.",
    ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND: "Query not found",
    ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT: "Too many concurrent queries. Retry later.",
    ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED: "The hourly query scan budget is used up. Retry after the next hour.",
    ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED: "The query exceeded the bytes-scanned limit.",
}
DATA_CATALOG_RUNTIME_CAP_MESSAGE = "The query exceeded the maximum runtime."
DATA_CATALOG_QUERY_FAILED_MESSAGE = "The query failed."
NESTED_ASSET_LOCATION_MESSAGE = (
    "This table reads a folder that another asset also holds, so it cannot be queried.")
# A database query over one table across assets (``DATA_CATALOG_QUERY_INVALID``) where every readable asset that
# holds the table holds it as a table that reads files in place: only extract tables join. ``reason`` tells it
# apart from an unknown table; it names nothing the caller cannot read (the holders are the caller's own).
TABLE_NOT_JOINABLE_REASON = "tableNotJoinable"
TABLE_NOT_JOINABLE_MESSAGE = (
    "This table reads files in place and cannot be queried across assets. Query it from its asset.")
RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE = "path has an empty folder name (emptySegment)"
RELATIVE_FILE_KEY_NOT_IN_ASSET_MESSAGE = "relativeFileKey names no file in this asset"

# --------------------------------------------------------------------------------------------------------------
# Catalog schema: rule ids, errors and the code rules
# --------------------------------------------------------------------------------------------------------------

RULE_NOT_UTF8 = "notUtf8"
RULE_TOO_LARGE = "tooLarge"
RULE_NOT_JSON = "notJson"
RULE_NON_FINITE_NUMBER = "nonFiniteNumber"
RULE_JSON_SCHEMA = "jsonSchema"
RULE_PATTERN_FULL_MATCH = "patternFullMatch"
RULE_CATALOG_LOCATION = "catalogLocation"
RULE_DUPLICATE_TABLE = "duplicateTable"
RULE_DUPLICATE_COLUMN = "duplicateColumn"
RULE_RESERVED_COLUMN = "reservedColumn"
RULE_HIVE_TYPE = "hiveType"
RULE_LOCATION_OUTSIDE_ROOT = "locationOutsideRoot"
RULE_LOCATION_OVERLAP = "locationOverlap"
RULE_IN_PLACE_LOCATION = "inPlaceLocation"
RULE_TIME_COLUMN = "timeColumn"

CATALOG_SCHEMA_RULES = (
    RULE_NOT_UTF8, RULE_TOO_LARGE, RULE_NOT_JSON, RULE_NON_FINITE_NUMBER, RULE_JSON_SCHEMA,
    RULE_PATTERN_FULL_MATCH, RULE_CATALOG_LOCATION, RULE_DUPLICATE_TABLE, RULE_DUPLICATE_COLUMN,
    RULE_RESERVED_COLUMN, RULE_HIVE_TYPE, RULE_LOCATION_OUTSIDE_ROOT, RULE_LOCATION_OVERLAP,
    RULE_IN_PLACE_LOCATION, RULE_TIME_COLUMN,
)


class DataCatalogSchemaError(ValueError):
    """``schema.json`` is invalid. ``rule`` is one of ``CATALOG_SCHEMA_RULES``. The message never echoes a
    value of the document."""

    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule
        self.message = message


class _PatternFullMatchError(PydanticValueError):
    code = "pattern_full_match"
    msg_template = "string does not fully match its pattern"


class _CodeRuleError(PydanticValueError):
    """A code rule failed. ``rule`` and ``message`` travel in the error context."""

    code = "catalog_code_rule"
    msg_template = "{rule}: {message}"

    def __init__(self, rule: str, message: str):
        super().__init__(rule=rule, message=message)


_IDENT_PATTERN = r"^[a-z_][a-z0-9_]{0,127}$"
_TABLE_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"
_FOLDER_PATTERN = r"^(?!/)(?!.*(^|/)\.\.(/|$))(?!.*//)[^\u0000-\u001f]*/$"
_GLOB_PATTERN = r"^(?!/)(?!.*(^|/)\.\.(/|$))[^\u0000-\u001f]+$"
_TYPE_PATTERN = (r"^(boolean|tinyint|smallint|int|bigint|float|double|string|binary|date|timestamp|"
                 r"decimal\([1-9][0-9]?,[0-9]{1,2}\)|(array|map|struct)<.+>)$")
_ROLE_PATTERN = r"^[a-z][a-zA-Z0-9]{0,31}$"
_CATALOG_LOCATION_PATTERN = r"^\.vams-catalog/tables/[a-z][a-z0-9_]{0,62}/$"

_COMPILED = {pattern: re.compile(pattern) for pattern in (
    _IDENT_PATTERN, _TABLE_NAME_PATTERN, _FOLDER_PATTERN, _GLOB_PATTERN, _TYPE_PATTERN, _ROLE_PATTERN,
    _CATALOG_LOCATION_PATTERN)}

_INTEGER_TYPES = ("tinyint", "smallint", "int", "bigint")
_INTEGER_TIME_UNITS = ("ns", "us", "ms", "s")


def _full_match(pattern: str):
    """A validator body: the value already passed ``re.search`` (the schema's own semantics), so a failure here
    is the ``$``-before-a-final-newline case."""
    compiled = _COMPILED[pattern]

    def check(value):
        if value is not None and compiled.fullmatch(value) is None:
            raise _PatternFullMatchError()
        return value

    return check


def _closed_object(allowed: Tuple[str, ...]):
    """The pre root validator of a schema object: ``additionalProperties: false``, and no explicit ``null``
    (every JSON Schema property here has a non-null type, while an Optional field would accept ``None``)."""
    def check(cls, values):
        if isinstance(values, dict):
            if any(key not in allowed for key in values):
                raise ValueError("unknown property")
            if any(value is None for value in values.values()):
                raise ValueError("null is not allowed")
        return values

    return check


class DataCatalogColumnModel(BaseModel, extra="ignore"):
    """A column of a catalog table. The same class is the schema column and the response column of the asset and database schema routes."""

    name: constr(strict=True, regex=_IDENT_PATTERN)
    type: constr(strict=True, min_length=1, max_length=2048, regex=_TYPE_PATTERN)
    nullable: StrictBool = True
    description: Optional[constr(strict=True, max_length=1024)] = None
    role: Optional[constr(strict=True, regex=_ROLE_PATTERN)] = None

    _closed = root_validator(pre=True, allow_reuse=True)(_closed_object(
        ("name", "type", "nullable", "description", "role")))
    _name_full = validator("name", allow_reuse=True)(_full_match(_IDENT_PATTERN))
    _type_full = validator("type", allow_reuse=True)(_full_match(_TYPE_PATTERN))
    _role_full = validator("role", allow_reuse=True)(_full_match(_ROLE_PATTERN))


class DataCatalogCsvModel(BaseModel, extra="ignore"):
    separatorChar: Optional[constr(strict=True, min_length=1, max_length=1)] = None
    quoteChar: Optional[constr(strict=True, min_length=1, max_length=1)] = None
    escapeChar: Optional[constr(strict=True, min_length=1, max_length=1)] = None
    header: StrictBool = True

    _closed = root_validator(pre=True, allow_reuse=True)(_closed_object(
        ("separatorChar", "quoteChar", "escapeChar", "header")))


class DataCatalogWrittenByModel(BaseModel, extra="ignore"):
    kind: Literal["inferred", "user"]
    workflowId: Optional[constr(strict=True, max_length=128)] = None
    executionId: Optional[constr(strict=True, max_length=128)] = None
    generatedAt: Optional[StrictStr] = None

    _closed = root_validator(pre=True, allow_reuse=True)(_closed_object(
        ("kind", "workflowId", "executionId", "generatedAt")))


_TABLE_KEYS = ("name", "source", "format", "location", "match", "columns", "timeColumn", "timeUnit", "topics",
               "derive", "csv", "description", "definitionsSha256")


class DataCatalogTableModel(BaseModel, extra="ignore"):
    name: constr(strict=True, regex=_TABLE_NAME_PATTERN)
    source: Literal["extract", "inPlace", "catalog"]
    format: Literal["parquet", "csv", "jsonl", "mcap", "bag", "db3"]
    location: constr(strict=True, min_length=1, max_length=1024, regex=_FOLDER_PATTERN)
    match: Optional[conlist(constr(strict=True, min_length=1, max_length=1024, regex=_GLOB_PATTERN),
                            min_items=1, max_items=32)] = None
    columns: Optional[conlist(DataCatalogColumnModel, min_items=1, max_items=MAX_TABLE_COLUMNS)] = None
    timeColumn: Optional[constr(strict=True, regex=_IDENT_PATTERN)] = None
    timeUnit: Optional[Literal["ns", "us", "ms", "s", "timestamp"]] = None
    topics: Optional[conlist(constr(strict=True, min_length=1, max_length=512), min_items=1, max_items=256)] = None
    # A table derived from one ROS transform topic: one row per transform (the pipeline's catalogTransforms).
    derive: Optional[Literal["tfTransforms"]] = None
    csv: Optional[DataCatalogCsvModel] = None
    description: Optional[constr(strict=True, max_length=1024)] = None
    definitionsSha256: Optional[constr(strict=True, regex=r"^[0-9a-f]{64}$")] = None

    _closed = root_validator(pre=True, allow_reuse=True)(_closed_object(_TABLE_KEYS))
    _name_full = validator("name", allow_reuse=True)(_full_match(_TABLE_NAME_PATTERN))
    _location_full = validator("location", allow_reuse=True)(_full_match(_FOLDER_PATTERN))
    _time_column_full = validator("timeColumn", allow_reuse=True)(_full_match(_IDENT_PATTERN))
    _match_full = validator("match", each_item=True, allow_reuse=True)(_full_match(_GLOB_PATTERN))

    @validator("name")
    def _name_is_not_reserved(cls, value):
        if value == FILE_INDEX_TABLE:
            raise ValueError("table name is reserved")
        return value

    @validator("match")
    def _match_is_unique(cls, value):
        if value is not None and len(set(value)) != len(value):
            raise ValueError("match entries must be unique")
        return value

    @root_validator(skip_on_failure=True, allow_reuse=True)
    def _conditionals(cls, values):
        """The ``allOf`` rules of the JSON Schema. A field that failed its own check refuses the table with
        that error alone, so the rules run only on a table whose fields all passed."""
        source = values.get("source")
        fmt = values.get("format")
        location = values.get("location")
        if source == "extract" and values.get("match") is None:
            raise ValueError("an extract table requires match")
        if source == "inPlace":
            if values.get("match") is None:
                raise ValueError("an inPlace table requires match")
            if fmt is not None and fmt not in ("parquet", "csv", "jsonl"):
                raise ValueError("an inPlace table must be parquet, csv or jsonl")
            if location is not None and location.startswith(".vams-catalog/"):
                raise ValueError("an inPlace location must not start with .vams-catalog/")
        if source == "catalog":
            if fmt is not None and fmt != "parquet":
                raise ValueError("a catalog table must be parquet")
            if location is not None and _COMPILED[_CATALOG_LOCATION_PATTERN].search(location) is None:
                raise ValueError("a catalog table location must be .vams-catalog/tables/<name>/")
        if values.get("definitionsSha256") is not None and fmt is not None and fmt != "db3":
            raise ValueError("definitionsSha256 is only for a db3 table")
        if fmt in ("mcap", "bag", "db3") and source is not None and source != "extract":
            raise ValueError("an mcap, bag or db3 table must be an extract table")
        if values.get("timeColumn") is not None and values.get("timeUnit") is None:
            raise ValueError("timeColumn requires timeUnit")
        if values.get("derive") is not None:
            if fmt is not None and fmt not in ("mcap", "bag", "db3"):
                raise ValueError("a derived table must be mcap, bag or db3")
            topics = values.get("topics")
            if not topics or len(topics) != 1:
                raise ValueError("a derived table names exactly one topic")
        return values


class DataCatalogSchemaModel(BaseModel, extra="ignore"):
    """``.vams-catalog/schema.json`` v1."""

    schemaVersion: Any = Field(...)
    description: Optional[constr(strict=True, max_length=1024)] = None
    tables: conlist(DataCatalogTableModel, min_items=0, max_items=MAX_SCHEMA_TABLES)
    writtenBy: Optional[DataCatalogWrittenByModel] = None

    _closed = root_validator(pre=True, allow_reuse=True)(_closed_object(
        ("schemaVersion", "description", "tables", "writtenBy")))

    @validator("schemaVersion", pre=True)
    def _schema_version_is_one(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != 1:
            raise ValueError("schemaVersion must be 1")
        return 1

    @root_validator(skip_on_failure=True, allow_reuse=True)
    def _code_rules(cls, values):
        failure = check_code_rules(_values_as_document(values))
        if failure is not None:
            raise _CodeRuleError(*failure)
        return values


def _values_as_document(values: Mapping[str, Any]) -> Dict[str, Any]:
    tables = []
    for table in values.get("tables", []):
        entry = {key: value for key, value in table.dict().items() if value is not None}
        if "columns" in entry:
            entry["columns"] = [{key: value for key, value in column.items() if value is not None}
                                for column in entry["columns"]]
        tables.append(entry)
    return {"schemaVersion": 1, "tables": tables}


def _segments(location: str) -> List[str]:
    return location[:-1].split("/") if location.endswith("/") else location.split("/")


def check_code_rules(document: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """The checks JSON Schema cannot express, over a document that already passed it. Returns
    ``(rule, message)`` of the first failure, rule by rule in the documented order, or ``None``."""
    tables = document.get("tables", [])
    # catalogLocation
    for table in tables:
        if table.get("source") == "catalog" and table.get("location") != f".vams-catalog/tables/{table['name']}/":
            return RULE_CATALOG_LOCATION, "a catalog table's location must be .vams-catalog/tables/<its own name>/"
    # duplicateTable
    names = [table["name"] for table in tables]
    if len(set(names)) != len(names):
        return RULE_DUPLICATE_TABLE, "table names must be unique"
    # duplicateColumn
    for table in tables:
        column_names = [column["name"].lower() for column in table.get("columns", [])]
        if len(set(column_names)) != len(column_names):
            return RULE_DUPLICATE_COLUMN, "column names must be unique within a table"
    # reservedColumn
    for table in tables:
        if table.get("source") == "extract":
            if any(column["name"] in EXTRACTOR_COLUMNS for column in table.get("columns", [])):
                return RULE_RESERVED_COLUMN, "an extract table must not declare a column the extractor adds"
    # hiveType
    for table in tables:
        for column in table.get("columns", []):
            try:
                parse_hive_type(column["type"])
            except HiveTypeError:
                return RULE_HIVE_TYPE, "a column type is not a supported Hive type"
    # locationOutsideRoot
    for table in tables:
        if any(segment in (".", "..") for segment in _segments(table["location"])):
            return RULE_LOCATION_OUTSIDE_ROOT, "a table location must stay inside the asset root"
    # locationOverlap ("no two tables' Locations overlap"): a table whose source is inPlace or catalog
    # registers its location as an Athena Location, which Athena reads recursively, so that folder holds no
    # object of another table: it overlaps no other table's location, whatever that table's source. Two extract
    # tables only name the folder their source files are read from (the Location Athena reads is a run folder
    # under .vams-catalog/tables/), so extract tables may share a folder. MCAP inference writes one extract table per
    # topic over the same files, and that inferred schema.json must stay valid.
    for index, first in enumerate(tables):
        for second in tables[index + 1:]:
            if first.get("source") == "extract" and second.get("source") == "extract":
                continue
            if first["location"].startswith(second["location"]) or second["location"].startswith(first["location"]):
                return RULE_LOCATION_OVERLAP, "table locations must not overlap"
    # inPlaceLocation
    for table in tables:
        if table.get("source") == "inPlace" and ".vams-catalog" in _segments(table["location"]):
            return RULE_IN_PLACE_LOCATION, "an inPlace location must not contain a .vams-catalog/ folder"
    # timeColumn
    for table in tables:
        time_column = table.get("timeColumn")
        if time_column is None:
            continue
        declared = {column["name"]: column["type"] for column in table.get("columns", [])}
        unit = table.get("timeUnit")
        if time_column in declared:
            column_type = declared[time_column]
            if column_type in _INTEGER_TYPES:
                valid = unit in _INTEGER_TIME_UNITS
            else:
                valid = column_type == "timestamp" and unit == "timestamp"
        else:
            valid = (table.get("source") == "extract" and time_column in EXTRACTOR_TIME_COLUMNS
                     and unit in _INTEGER_TIME_UNITS)
        if not valid:
            return RULE_TIME_COLUMN, "timeColumn must name an integer or timestamp column with a matching timeUnit"
    return None


def _refuse_constant(_name: str):
    raise ValueError("non-finite number")


def parse_catalog_schema_bytes(raw: bytes) -> DataCatalogSchemaModel:
    """Validate the bytes of a ``schema.json``. Raises ``DataCatalogSchemaError`` with the first failing rule:
    the byte rules, then the JSON Schema keywords, then the pattern full-match re-check, then the code rules."""
    if not isinstance(raw, (bytes, bytearray)):
        raise DataCatalogSchemaError(RULE_NOT_UTF8, "schema.json must be UTF-8 text")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise DataCatalogSchemaError(RULE_NOT_UTF8, "schema.json must be UTF-8 text") from None
    if len(raw) > MAX_SCHEMA_BYTES:
        raise DataCatalogSchemaError(RULE_TOO_LARGE, f"schema.json must be at most {MAX_SCHEMA_BYTES} bytes")
    try:
        document = json.loads(text, parse_constant=_refuse_constant)
    except ValueError as exc:
        if "non-finite" in str(exc):
            raise DataCatalogSchemaError(RULE_NON_FINITE_NUMBER, "schema.json must not hold NaN or Infinity") from None
        raise DataCatalogSchemaError(RULE_NOT_JSON, "schema.json is not valid JSON") from None
    except RecursionError:
        raise DataCatalogSchemaError(RULE_NOT_JSON, "schema.json is not valid JSON") from None
    if _holds_non_finite_float(document):
        raise DataCatalogSchemaError(RULE_NON_FINITE_NUMBER, "schema.json must not hold NaN or Infinity")
    if _holds_unencodable_text(document):
        raise DataCatalogSchemaError(RULE_NOT_UTF8, "schema.json must be UTF-8 text")
    if not isinstance(document, dict):
        raise DataCatalogSchemaError(RULE_JSON_SCHEMA, "schema.json must be a JSON object")
    try:
        return DataCatalogSchemaModel.parse_obj(document)
    except ValidationError as exc:
        raise _schema_error(exc) from None


def _holds_unencodable_text(node: Any) -> bool:
    """A lone surrogate (JSON ``"\\ud800"``) in a key or a value: it loads, matches the glob pattern and would
    crash the hash. It is text that is not UTF-8."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if not _is_encodable(current):
                return True
        elif isinstance(current, dict):
            stack.extend(current.keys())
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return False


def _holds_non_finite_float(node: Any) -> bool:
    """``1e999`` parses to infinity without going through ``parse_constant``."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, float) and not math.isfinite(current):
            return True
        if isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return False


def _schema_error(exc: ValidationError) -> DataCatalogSchemaError:
    """Order the failures: a JSON Schema keyword first, then a pattern that only ``re.search`` accepts, then
    the code rules (which run only on a document with no field error)."""
    errors = exc.errors()
    special = ("value_error.pattern_full_match", "value_error.catalog_code_rule")
    if any(error["type"] not in special for error in errors):
        return DataCatalogSchemaError(RULE_JSON_SCHEMA, "schema.json does not match the catalog schema")
    if any(error["type"] == "value_error.pattern_full_match" for error in errors):
        return DataCatalogSchemaError(RULE_PATTERN_FULL_MATCH, "a value does not fully match its pattern")
    context = next(error["ctx"] for error in errors if error["type"] == "value_error.catalog_code_rule")
    return DataCatalogSchemaError(context["rule"], context["message"])


# --------------------------------------------------------------------------------------------------------------
# Query DSL
# --------------------------------------------------------------------------------------------------------------

_DSL_IDENT = r"^[a-z_][a-z0-9_]{0,127}\Z"
_DSL_TABLE = r"^[a-z][a-z0-9_]{0,62}\Z"
_DSL_ALIAS = r"^[a-z][a-z0-9_]{0,62}\Z"
_DSL_TIMESTAMP = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?(Z|[+-]\d{2}:\d{2})\Z"
_DSL_DATE = r"^\d{4}-\d{2}-\d{2}\Z"
_DSL_DECIMAL = r"^-?[0-9]{1,38}(\.[0-9]{1,38})?\Z"

Ident = constr(strict=True, regex=_DSL_IDENT)
LogicalTable = constr(strict=True, regex=_DSL_TABLE)
Alias = constr(strict=True, regex=_DSL_ALIAS)


class FiniteStrictFloat(float):
    """A float that is neither coerced from another type nor ``NaN`` or infinite (``1e400`` parses to infinity)."""

    @classmethod
    def __get_validators__(cls):
        yield strict_float_validator
        yield cls._finite

    @classmethod
    def _finite(cls, value):
        if not math.isfinite(value):
            raise ValueError("number must be finite")
        return value


class DataCatalogDateLiteralModel(BaseModel, extra="ignore"):
    kind: Literal["date"]
    value: constr(strict=True, regex=_DSL_DATE)

    @validator("value")
    def _calendar_date(cls, value):
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError("invalid date") from None
        return value


class DataCatalogTimestampLiteralModel(BaseModel, extra="ignore"):
    kind: Literal["timestamp"]
    value: constr(strict=True, regex=_DSL_TIMESTAMP)

    @validator("value")
    def _rfc3339(cls, value):
        try:
            instant = datetime.fromisoformat(value)
            instant.astimezone(timezone.utc)
        except ValueError:
            raise ValueError("invalid timestamp") from None
        except OverflowError:  # 0001-01-01T00:00:00+05:00 and 9999-12-31T23:59:59-05:00 leave the calendar in UTC
            raise ValueError("timestamp out of range") from None
        return value


def _normalise_decimal(text: str) -> str:
    """Strip the leading zeros of the integer part (``007.5`` is ``7.5``) and the sign of a zero (``-0.00`` is
    ``0.00``). The fraction keeps every digit it was written with: it fixes the literal's scale."""
    sign = "-" if text.startswith("-") else ""
    whole, point, fraction = text.lstrip("-").partition(".")
    whole = whole.lstrip("0") or "0"
    if sign and whole == "0" and not fraction.strip("0"):
        sign = ""
    return f"{sign}{whole}{point}{fraction}"


_DECIMAL_TEXT = re.compile(r"-?[0-9]+(\.[0-9]+)?")


class DataCatalogDecimalLiteralModel(BaseModel, extra="ignore"):
    kind: Literal["decimal"]
    value: StrictStr

    @validator("value")
    def _a_decimal_of_at_most_38_digits(cls, value, values):
        if values.get("kind") != "decimal":  # a date or timestamp object is tried against this member too
            return value
        if _DECIMAL_TEXT.fullmatch(value) is None:
            raise ValueError("invalid decimal")
        normal = _normalise_decimal(value)
        whole, _point, fraction = normal.lstrip("-").partition(".")
        if len(whole.lstrip("0")) + len(fraction) > 38:
            raise ValueError("a decimal has at most 38 digits")
        return normal


DataCatalogScalarModel = Union[StrictBool, StrictInt, FiniteStrictFloat, StrictStr, DataCatalogDateLiteralModel,
                               DataCatalogTimestampLiteralModel, DataCatalogDecimalLiteralModel]


class DataCatalogColumnRefModel(BaseModel, extra="ignore"):
    column: Ident
    field: Optional[conlist(Ident, min_items=1, max_items=3)] = None
    mapKey: Optional[constr(strict=True, min_length=1, max_length=256)] = None

    def path(self) -> str:
        """The logical column path: ``column`` and each struct ``field`` joined by dots."""
        return ".".join([self.column] + list(self.field or []))


class DataCatalogColumnProjectionModel(BaseModel, extra="ignore"):
    kind: Literal["column"]
    ref: DataCatalogColumnRefModel
    as_: Optional[Alias] = Field(None, alias="as")


class DataCatalogAggregateProjectionModel(BaseModel, extra="ignore"):
    kind: Literal["aggregate"]
    fn: Literal["count", "countDistinct", "sum", "min", "max", "avg"]
    ref: Optional[DataCatalogColumnRefModel] = None
    as_: Alias = Field(..., alias="as")

    @root_validator(skip_on_failure=True, allow_reuse=True)
    def _only_count_omits_ref(cls, values):
        if values.get("ref") is None and values.get("fn") not in (None, "count"):
            raise ValueError("only count may omit ref")
        return values


# The time-bucket projection (aggregate mode): the start of each row's bucket. For an integer time column ``width``
# is in the column's own unit (for ``log_time_ns``, nanoseconds) and buckets start at multiples of it (values below
# zero round down). For a timestamp column ``unit`` names a calendar unit and ``width`` must be 1. Every bucket
# projection is grouped by its select position, so it needs no ``groupBy`` entry.
MAX_BUCKET_WIDTH = 2 ** 53
BUCKET_UNITS = ("second", "minute", "hour", "day")
MAX_BUCKET_PROJECTIONS = 1


class DataCatalogBucketProjectionModel(BaseModel, extra="ignore"):
    kind: Literal["bucket"]
    ref: DataCatalogColumnRefModel
    width: conint(strict=True, ge=1, le=MAX_BUCKET_WIDTH) = 1
    unit: Optional[Literal["second", "minute", "hour", "day"]] = None
    as_: Alias = Field(..., alias="as")

    @root_validator(skip_on_failure=True, allow_reuse=True)
    def _a_unit_takes_width_one(cls, values):
        if values.get("unit") is not None and values.get("width") != 1:
            raise ValueError("a calendar unit takes width 1")
        if values.get("ref") is not None and values["ref"].mapKey is not None:
            raise ValueError("a bucket needs a column, not a map key")
        return values


DataCatalogProjectionModel = Union[DataCatalogColumnProjectionModel, DataCatalogAggregateProjectionModel,
                                   DataCatalogBucketProjectionModel]


class DataCatalogBoolPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["and", "or"]
    args: List[Any] = Field(..., min_items=2, max_items=20)

    @validator("args", each_item=True)
    def _args_are_predicates(cls, value):
        return _parse_predicate(value)


class DataCatalogNotPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["not"]
    arg: Any

    @validator("arg")
    def _arg_is_a_predicate(cls, value):
        return _parse_predicate(value)


class DataCatalogCmpPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["cmp"]
    ref: DataCatalogColumnRefModel
    op: Literal["eq", "ne", "lt", "le", "gt", "ge"]
    literal: DataCatalogScalarModel


class DataCatalogInPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["in"]
    ref: DataCatalogColumnRefModel
    literals: conlist(DataCatalogScalarModel, min_items=1, max_items=100)
    negate: StrictBool = False


class DataCatalogBetweenPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["between"]
    ref: DataCatalogColumnRefModel
    literals: conlist(DataCatalogScalarModel, min_items=2, max_items=2)


class DataCatalogNullPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["null"]
    ref: DataCatalogColumnRefModel
    negate: StrictBool = False


class DataCatalogTextPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["text"]
    ref: DataCatalogColumnRefModel
    op: Literal["startsWith", "contains", "endsWith"]
    literal: constr(strict=True, min_length=1, max_length=1000)


class DataCatalogArrayContainsPredicateModel(BaseModel, extra="ignore"):
    kind: Literal["arrayContains"]
    ref: DataCatalogColumnRefModel
    literal: DataCatalogScalarModel


class DataCatalogTimeRangePredicateModel(BaseModel, extra="ignore"):
    kind: Literal["timeRange"]
    ref: DataCatalogColumnRefModel
    from_: DataCatalogScalarModel = Field(..., alias="from")
    to: DataCatalogScalarModel


PREDICATE_CLASSES: Dict[str, Type[BaseModel]] = {
    "and": DataCatalogBoolPredicateModel,
    "or": DataCatalogBoolPredicateModel,
    "not": DataCatalogNotPredicateModel,
    "cmp": DataCatalogCmpPredicateModel,
    "in": DataCatalogInPredicateModel,
    "between": DataCatalogBetweenPredicateModel,
    "null": DataCatalogNullPredicateModel,
    "text": DataCatalogTextPredicateModel,
    "arrayContains": DataCatalogArrayContainsPredicateModel,
    "timeRange": DataCatalogTimeRangePredicateModel,
}

DataCatalogPredicateModel = Union[
    DataCatalogBoolPredicateModel, DataCatalogNotPredicateModel, DataCatalogCmpPredicateModel,
    DataCatalogInPredicateModel, DataCatalogBetweenPredicateModel, DataCatalogNullPredicateModel,
    DataCatalogTextPredicateModel, DataCatalogArrayContainsPredicateModel, DataCatalogTimeRangePredicateModel]

PROJECTION_CLASSES: Dict[str, Type[BaseModel]] = {
    "column": DataCatalogColumnProjectionModel,
    "aggregate": DataCatalogAggregateProjectionModel,
    "bucket": DataCatalogBucketProjectionModel,
}


def _parse_predicate(value):
    """Dispatch a predicate on its ``kind``. A model passes unchanged. The error of a nested node keeps its full
    location, because the failing node is parsed by its own class and no member class name enters the path."""
    if isinstance(value, BaseModel):
        return value
    if not isinstance(value, dict):
        raise ValueError("predicate must be an object")
    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in PREDICATE_CLASSES:
        raise ValueError("unknown predicate kind")
    return PREDICATE_CLASSES[kind].parse_obj(value)


def _parse_projection(value):
    if isinstance(value, BaseModel):
        return value
    if not isinstance(value, dict):
        raise ValueError("projection must be an object")
    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in PROJECTION_CLASSES:
        raise ValueError("unknown projection kind")
    return PROJECTION_CLASSES[kind].parse_obj(value)


def _raw_predicate_limits(root: Any) -> None:
    """Refuse a predicate tree deeper or larger than the limits before it is parsed into models, so a body that
    nests thousands of levels never recurses through the parser. Iterative; reads only ``args`` and ``arg``."""
    stack = [(root, 1)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        if not isinstance(node, dict):
            continue
        nodes += 1
        if depth > MAX_PREDICATE_DEPTH:
            raise ValueError(f"predicate depth must be at most {MAX_PREDICATE_DEPTH}")
        if nodes > MAX_PREDICATE_NODES:
            raise ValueError(f"predicate must have at most {MAX_PREDICATE_NODES} nodes")
        children = node.get("args")
        if isinstance(children, list):
            stack.extend((child, depth + 1) for child in children)
        child = node.get("arg")
        if child is not None:
            stack.append((child, depth + 1))


class DataCatalogOrderKeyModel(BaseModel, extra="ignore"):
    ref: Optional[DataCatalogColumnRefModel] = None
    alias: Optional[Alias] = None
    direction: Literal["asc", "desc"]
    nulls: Optional[Literal["first", "last"]] = None

    @root_validator(skip_on_failure=True, allow_reuse=True)
    def _exactly_one_of_ref_and_alias(cls, values):
        if (values.get("ref") is None) == (values.get("alias") is None):
            raise ValueError("exactly one of ref and alias is required")
        return values


@dataclass(frozen=True)
class QueryShape:
    """What one walk over a request finds: the predicate node count, the literal count, the greatest predicate
    depth and the typed text, in request order."""

    nodes: int
    literals: int
    depth: int
    texts: Tuple[str, ...]


def _scalar_text(value: Any) -> str:
    if isinstance(value, (DataCatalogDateLiteralModel, DataCatalogTimestampLiteralModel,
                          DataCatalogDecimalLiteralModel)):
        return value.value
    return str(value)


def _ref_texts(ref: Optional[DataCatalogColumnRefModel]) -> List[str]:
    return [ref.mapKey] if ref is not None and ref.mapKey is not None else []


def _walk_predicate(node: Any, depth: int, shape: Dict[str, Any]) -> None:
    shape["nodes"] += 1
    shape["depth"] = max(shape["depth"], depth)
    if isinstance(node, DataCatalogBoolPredicateModel):
        for child in node.args:
            _walk_predicate(child, depth + 1, shape)
        return
    if isinstance(node, DataCatalogNotPredicateModel):
        _walk_predicate(node.arg, depth + 1, shape)
        return
    shape["texts"].extend(_ref_texts(node.ref))
    if isinstance(node, (DataCatalogCmpPredicateModel, DataCatalogTextPredicateModel,
                         DataCatalogArrayContainsPredicateModel)):
        values = [node.literal]
    elif isinstance(node, (DataCatalogInPredicateModel, DataCatalogBetweenPredicateModel)):
        values = list(node.literals)
    elif isinstance(node, DataCatalogTimeRangePredicateModel):
        values = [node.from_, node.to]
    else:
        values = []
    shape["literals"] += len(values)
    shape["texts"].extend(_scalar_text(value) for value in values)


def request_shape(model: "DataCatalogQueryRequestModel") -> QueryShape:
    """The one walk the bounds check, the audit shape and the literal texts all read, so they cannot disagree."""
    shape: Dict[str, Any] = {"nodes": 0, "literals": 0, "depth": 0, "texts": []}
    texts: List[str] = []
    for projection in model.select or []:
        texts.extend(_ref_texts(projection.ref))
    shape["texts"] = texts
    if model.where is not None:
        _walk_predicate(model.where, 1, shape)
    for ref in model.groupBy or []:
        texts.extend(_ref_texts(ref))
    for key in model.orderBy or []:
        texts.extend(_ref_texts(key.ref))
    return QueryShape(shape["nodes"], shape["literals"], shape["depth"], tuple(texts))


class DataCatalogQueryRequestModel(BaseModel, extra="ignore"):
    table: LogicalTable
    select: Optional[List[Any]] = Field(None, min_items=1, max_items=64)
    where: Optional[Any] = None
    groupBy: Optional[conlist(DataCatalogColumnRefModel, min_items=1, max_items=8)] = None
    orderBy: Optional[conlist(DataCatalogOrderKeyModel, min_items=1, max_items=4)] = None
    limit: conint(strict=True, ge=1, le=MAX_QUERY_LIMIT) = DEFAULT_QUERY_LIMIT
    mode: Literal["rows", "aggregate", "files"] = "rows"

    @root_validator(pre=True, allow_reuse=True)
    def _files_mode_ignores_select(cls, values):
        if isinstance(values, dict) and values.get("mode") == "files" and "select" in values:
            values = {key: value for key, value in values.items() if key != "select"}
        return values

    @validator("select", each_item=True)
    def _select_items_are_projections(cls, value):
        return _parse_projection(value)

    @validator("where", pre=True)
    def _where_is_bounded_before_parsing(cls, value):
        if value is not None:
            _raw_predicate_limits(value)
        return value

    @validator("where")
    def _where_is_a_predicate(cls, value):
        return None if value is None else _parse_predicate(value)

    @root_validator(skip_on_failure=True, allow_reuse=True)
    def _bounds_and_mode_rules(cls, values):
        shape = request_shape(_ShapeView(values))
        if shape.nodes > MAX_PREDICATE_NODES:
            raise ValueError(f"predicate must have at most {MAX_PREDICATE_NODES} nodes")
        if shape.depth > MAX_PREDICATE_DEPTH:
            raise ValueError(f"predicate depth must be at most {MAX_PREDICATE_DEPTH}")
        if shape.literals > MAX_LITERALS:
            raise ValueError(f"request must have at most {MAX_LITERALS} literals")
        mode = values.get("mode")
        select = values.get("select")
        group_by = values.get("groupBy")
        limit = values.get("limit")
        if mode == "files":
            if limit is not None and limit > MAX_FILES_MODE_LIMIT:
                raise ValueError(f"limit must be at most {MAX_FILES_MODE_LIMIT} in files mode")
            if group_by:
                raise ValueError("groupBy is only allowed in aggregate mode")
            return values
        if not select:
            raise ValueError("select is required")
        aggregates = [item for item in select if isinstance(item, DataCatalogAggregateProjectionModel)]
        columns = [item for item in select if isinstance(item, DataCatalogColumnProjectionModel)]
        buckets = [item for item in select if isinstance(item, DataCatalogBucketProjectionModel)]
        if buckets and mode != "aggregate":
            raise ValueError("a bucket projection needs aggregate mode")
        if len(buckets) > MAX_BUCKET_PROJECTIONS:
            raise ValueError(f"at most {MAX_BUCKET_PROJECTIONS} bucket projection is allowed")
        if mode == "rows":
            if aggregates:
                raise ValueError("aggregate projections need aggregate mode")
            if group_by:
                raise ValueError("groupBy is only allowed in aggregate mode")
        if mode == "aggregate":
            if not aggregates:
                raise ValueError("aggregate mode needs an aggregate projection")
            grouped = {_ref_key(ref) for ref in group_by or []}
            if any(_ref_key(item.ref) not in grouped for item in columns):
                raise ValueError("every column projection must appear in groupBy")
        return values


def _ref_key(ref: DataCatalogColumnRefModel) -> Tuple[Any, ...]:
    return ref.column, tuple(ref.field or ()), ref.mapKey


class _ShapeView:
    """The fields ``request_shape`` reads, taken from a root validator's ``values`` dict."""

    def __init__(self, values: Mapping[str, Any]):
        self.select = values.get("select")
        self.where = values.get("where")
        self.groupBy = values.get("groupBy")
        self.orderBy = values.get("orderBy")


def request_audit_shape(model: DataCatalogQueryRequestModel) -> Dict[str, Any]:
    """The audit record of the asset and database query start routes: the table, mode, limit and the two counts the bounds walk takes. It holds
    no literal, ``mapKey``, column name or body text."""
    shape = request_shape(model)
    return {"table": model.table, "mode": model.mode, "limit": model.limit, "predicateNodes": shape.nodes,
            "literalCount": shape.literals}


def request_literal_texts(model: DataCatalogQueryRequestModel) -> List[str]:
    """Every ``mapKey``, literal and ``timeRange`` bound the caller typed, as text and in request order."""
    return list(request_shape(model).texts)


# --------------------------------------------------------------------------------------------------------------
# Parsing a request body
# --------------------------------------------------------------------------------------------------------------

class DataCatalogQueryBodyError(ValueError):
    """The body or the token is invalid (400 ``DATA_CATALOG_QUERY_INVALID``). The message is caller-safe."""


_LITERAL_KEYS = ("literal", "literals", "from", "to")
SCALAR_LITERAL_MESSAGE = "not a valid literal (a string, a number, a boolean, or a date, timestamp or decimal object)"


def format_validation_error(exc: ValidationError) -> str:
    """The caller-safe text of a Pydantic error: each dotted location with Pydantic's message, never the value.

    A scalar literal is a union, and Pydantic reports the failure of every member. Those are collapsed into one
    message at the literal's own location. When one of our own validators gave the reason (a calendar date that does
    not exist, a decimal with more than 38 digits, a timestamp out of range), that reason is the message instead."""
    entries: List[Tuple[Tuple[Any, ...], str, bool]] = []  # (location, message, is a specific reason)
    for error in exc.errors():
        location = tuple(item for item in error["loc"] if item != "__root__")
        cut = next((index for index, item in enumerate(location) if item in _LITERAL_KEYS), None)
        if cut is None:
            entries.append((location, error["msg"], True))
            continue
        end = cut + 1
        if location[cut] == "literals":
            if len(location) <= end or not isinstance(location[end], int):
                entries.append((location, error["msg"], True))  # the list itself (too short, too long)
                continue
            end += 1
        if error["type"] == "value_error":
            entries.append((location, error["msg"], True))
        else:
            entries.append((location[:end], SCALAR_LITERAL_MESSAGE, False))
    specific = [location for location, _message, is_specific in entries if is_specific]
    lines: List[str] = []
    for location, message, is_specific in entries:
        if not is_specific and any(other[:len(location)] == location for other in specific):
            continue
        line = ".".join(str(item) for item in location) + ": " + message if location else message
        if line not in lines:
            lines.append(line)
    return "; ".join(lines)


def _is_encodable(text: str) -> bool:
    """False for a lone surrogate (JSON ``"\\ud800"``), which no UTF-8 request or hash input can carry."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _walk_strings(node: Any):
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            yield current
        elif isinstance(current, dict):
            for key, value in current.items():
                yield key
                stack.append(value)
        elif isinstance(current, list):
            stack.extend(current)


_WARNING_NAME = re.compile(r"^[A-Za-z]{1,32}$")


def parse_query_body(raw_body: Optional[str], is_base64_encoded: bool = False
                     ) -> Tuple[DataCatalogQueryRequestModel, List[str]]:
    """Parse and validate the body of the asset and database query start routes. Returns the model and its warnings. Every refusal is a
    ``DataCatalogQueryBodyError`` with caller-safe text."""
    body = raw_body if raw_body is not None else ""
    if is_base64_encoded:
        try:
            body = base64.b64decode(body, validate=True).decode("utf-8")
        except (binascii.Error, ValueError):
            raise DataCatalogQueryBodyError("Request body is not valid base64") from None
    if not isinstance(body, str):
        raise DataCatalogQueryBodyError("Request body must be a JSON object")
    if len(body.encode("utf-8", errors="surrogatepass")) > MAX_QUERY_BODY_BYTES:
        raise DataCatalogQueryBodyError(f"Request body exceeds {MAX_QUERY_BODY_BYTES} bytes")
    if "\x00" in body:
        raise DataCatalogQueryBodyError("Request body contains a NUL character")
    try:
        document = json.loads(body, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise DataCatalogQueryBodyError("Request body is not valid JSON") from None
    if not isinstance(document, dict):
        raise DataCatalogQueryBodyError("Request body must be a JSON object")
    for text in _walk_strings(document):
        try:
            validate_no_control_characters(text, "body")
        except ValueError as exc:
            raise DataCatalogQueryBodyError(str(exc)) from None
        if not _is_encodable(text):
            raise DataCatalogQueryBodyError("body must be valid Unicode text")
    warnings: List[str] = []
    for key in document:
        if key not in DataCatalogQueryRequestModel.__fields__:
            warning = f"ignoredField:{key}" if _WARNING_NAME.fullmatch(key) else "ignoredField"
            if warning not in warnings and len(warnings) < MAX_WARNINGS:
                warnings.append(warning)
    try:
        model = DataCatalogQueryRequestModel.parse_obj(document)
    except ValidationError as exc:
        raise DataCatalogQueryBodyError(format_validation_error(exc)) from None
    return model, warnings


# --------------------------------------------------------------------------------------------------------------
# Paging token
# --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PagingToken:
    v: int
    q: str
    c: int
    t: Optional[str]
    s: int


INVALID_PAGING_TOKEN_MESSAGE = "Invalid paging token"


def encode_paging_token(token: PagingToken) -> str:
    body = json.dumps({"v": token.v, "q": token.q, "c": token.c, "t": token.t, "s": token.s},
                      separators=(",", ":"))
    return base64.urlsafe_b64encode(body.encode("utf-8")).decode("ascii").rstrip("=")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def decode_paging_token(raw: str, query_id: str, chunk_count: int) -> PagingToken:
    """Decode and check a token. Any failure raises ``DataCatalogQueryBodyError`` with the same
    fixed text, so the response tells a caller nothing about which check failed."""
    invalid = DataCatalogQueryBodyError(INVALID_PAGING_TOKEN_MESSAGE)
    if not isinstance(raw, str) or not raw or len(raw) > MAX_STARTING_TOKEN_CHARS:
        raise invalid
    try:
        text = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
        document = json.loads(text, parse_constant=_refuse_constant)
    except (binascii.Error, ValueError, RecursionError):
        raise invalid from None
    if not isinstance(document, dict) or set(document) != {"v", "q", "c", "t", "s"}:
        raise invalid
    version, query, chunk, athena_token, skip = (document[key] for key in ("v", "q", "c", "t", "s"))
    if not _is_int(version) or version != 1:
        raise invalid
    if not isinstance(query, str) or query != query_id:
        raise invalid
    if not _is_int(chunk) or not 0 <= chunk < chunk_count:
        raise invalid
    if not _is_int(skip) or not 0 <= skip < MAX_TOKEN_SKIP:
        raise invalid
    if athena_token is not None and (not isinstance(athena_token, str)
                                     or len(athena_token) > MAX_ATHENA_TOKEN_CHARS):
        raise invalid
    return PagingToken(version, query, chunk, athena_token, skip)


# --------------------------------------------------------------------------------------------------------------
# The other models
# --------------------------------------------------------------------------------------------------------------

class DataCatalogReprocessRequestModel(BaseModel, extra="ignore"):
    relativeFileKey: Optional[StrictStr] = "/"

    @validator("relativeFileKey")
    def _path_is_valid(cls, value):
        if value is None or value == "/":
            return "/" if value is None else value
        validate_asset_file_path("relativeFileKey", value, file_only=True)
        if value.startswith("/") and "//" in value:
            raise ValueError(RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE)
        return value


class DataCatalogReprocessResponseModel(BaseModel, extra="ignore"):
    runId: StrictStr
    executionGroupId: Optional[StrictStr] = None
    status: Literal["queued", "alreadyQueued"]


class DataCatalogTableSummaryModel(BaseModel, extra="ignore"):
    table: StrictStr
    source: StrictStr


class DataCatalogAssetStatusResponseModel(BaseModel, extra="ignore"):
    databaseId: StrictStr
    assetId: StrictStr
    capabilityEnabled: StrictBool
    catalogStatus: Literal["notEnabled", "building", "ready", "deregistered", "failed"]
    generation: Optional[StrictInt] = None
    schemaHash: Optional[StrictStr] = None
    schemaSource: Optional[StrictStr] = None
    lastCatalogExecutionId: Optional[StrictStr] = None
    lastCatalogCompletedAt: Optional[StrictStr] = None
    tables: conlist(DataCatalogTableSummaryModel, max_items=65) = Field(default_factory=list)
    failureReason: Optional[StrictStr] = None
    # The text of the failure, as plain text, when the pipeline recorded one (a ``DataCatalogFolderConflict`` names the
    # foreign items it found in the asset's .vams-catalog/ folder, up to five and a count of the rest). Only with a
    # ``failureReason``; at most 1,000 characters.
    failureDetail: Optional[StrictStr] = None
    # Set only when the catalog is ready and no table beyond file_index formed: data files sit directly at the asset
    # root (a root file never forms a table), data files in its folders were skipped by the last run (its catalog
    # report says why), or the asset has no live file outside .vams-catalog/ (every file archived or deleted). The counts
    # come from the first ROOT_DATA_FILE_COUNT_CAP objects of the asset's folder.
    noTableReason: Optional[Literal["dataFilesAtAssetRoot", "dataFilesSkipped", "noLiveFiles"]] = None
    rootDataFileCount: Optional[StrictInt] = None
    folderDataFileCount: Optional[StrictInt] = None


class DataCatalogAssetSchemaTableModel(BaseModel, extra="ignore"):
    table: StrictStr
    source: StrictStr
    columns: conlist(DataCatalogColumnModel, max_items=517)


class DataCatalogAssetSchemaResponseModel(BaseModel, extra="ignore"):
    databaseId: StrictStr
    assetId: StrictStr
    schemaHash: Optional[StrictStr] = None
    tables: conlist(DataCatalogAssetSchemaTableModel, max_items=65)


class DataCatalogDatabaseSchemaTableModel(BaseModel, extra="ignore"):
    table: StrictStr
    columns: conlist(DataCatalogColumnModel, max_items=517)
    # A logical table only (every entry after file_index): readable catalogued assets holding a table of the name,
    # and True when the time budget made that count a lower bound. Absent on file_index.
    assetCount: Optional[StrictInt] = None
    assetCountTruncated: Optional[StrictBool] = None


class DataCatalogDatabaseSchemaResponseModel(BaseModel, extra="ignore"):
    databaseId: StrictStr
    tables: conlist(DataCatalogDatabaseSchemaTableModel, max_items=65)
    catalogedAssetCount: StrictInt
    # True only when the cap or the time budget stopped the count (it is then a lower bound); absent otherwise.
    catalogedAssetCountTruncated: Optional[StrictBool] = None
    # True when table discovery stopped early (time budget, the cap on readable assets, or more than 64 tables):
    # a table held only by assets not read can be missing. Absent otherwise.
    logicalTablesTruncated: Optional[StrictBool] = None


class DataCatalogQueryStartResponseModel(BaseModel, extra="ignore"):
    queryId: StrictStr
    status: StrictStr
    catalogStatus: Optional[StrictStr] = None
    warnings: conlist(StrictStr, max_items=MAX_WARNINGS) = Field(default_factory=list)
    # A database query over a logical table only: how many readable assets the statement includes and how many it
    # leaves out by reason (counts, never identities). Absent for every other query.
    assetsIncluded: Optional[StrictInt] = None
    # The readable assets that hold a table of the name; assetsIncluded of assetsReadable are read.
    assetsReadable: Optional[StrictInt] = None
    assetsExcluded: Optional[Dict[StrictStr, StrictInt]] = None


class DataCatalogQueryScopeModel(BaseModel, extra="ignore"):
    databaseId: StrictStr
    assetId: Optional[StrictStr] = None
    assetCount: StrictInt


class DataCatalogQueryStatusResponseModel(BaseModel, extra="ignore"):
    queryId: StrictStr
    status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
    scope: DataCatalogQueryScopeModel
    mode: Literal["rows", "aggregate", "files"]
    dataScannedInBytes: Optional[StrictInt] = None
    code: Optional[StrictStr] = None
    message: Optional[StrictStr] = None
    createdAt: Optional[StrictStr] = None
    completedAt: Optional[StrictStr] = None


class DataCatalogQueryCancelResponseModel(BaseModel, extra="ignore"):
    queryId: StrictStr
    status: StrictStr


def _strict_page_size(cls, value):
    """An integer, or a digit string (a query-string value). ``true``, ``5.9`` and ``" 5"`` are refused."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("pageSize must be an integer")
    if isinstance(value, str):
        if re.fullmatch(r"[0-9]{1,6}", value) is None:
            raise ValueError("pageSize must be an integer")
        return int(value)
    return value


class DataCatalogQueryResultsRequestModel(BaseModel, extra="ignore"):
    startingToken: Optional[constr(strict=True, max_length=MAX_STARTING_TOKEN_CHARS)] = None
    pageSize: conint(ge=1, le=MAX_RESULTS_PAGE_SIZE) = DEFAULT_RESULTS_PAGE_SIZE

    _page_size = validator("pageSize", pre=True, allow_reuse=True)(_strict_page_size)


class DataCatalogResultColumnModel(BaseModel, extra="ignore"):
    name: StrictStr
    type: StrictStr


class DataCatalogQueryResultsResponseModel(BaseModel, extra="ignore"):
    columns: conlist(DataCatalogResultColumnModel, max_items=64)
    rows: conlist(List[Any], max_items=MAX_RESULTS_PAGE_SIZE)
    NextToken: Optional[StrictStr] = None
    truncated: StrictBool = False
    warnings: conlist(StrictStr, max_items=MAX_WARNINGS) = Field(default_factory=list)


class DataCatalogResolveRequestModel(BaseModel, extra="ignore"):
    startingToken: Optional[constr(strict=True, max_length=MAX_STARTING_TOKEN_CHARS)] = None
    pageSize: conint(ge=1, le=MAX_RESULTS_PAGE_SIZE) = DEFAULT_RESULTS_PAGE_SIZE

    _page_size = validator("pageSize", pre=True, allow_reuse=True)(_strict_page_size)


class DataCatalogResolvedFileModel(BaseModel, extra="ignore"):
    databaseId: StrictStr
    assetId: StrictStr
    relativeFileKey: StrictStr
    versionId: Optional[StrictStr] = None


class DataCatalogResolveResponseModel(BaseModel, extra="ignore"):
    files: conlist(DataCatalogResolvedFileModel, max_items=MAX_RESULTS_PAGE_SIZE)
    NextToken: Optional[StrictStr] = None


# --------------------------------------------------------------------------------------------------------------
# The reconcile sweep's request
# --------------------------------------------------------------------------------------------------------------

SWEEP_PHASES = ("assetScan", "catalogedAssets", "deregisteredRecords", "orphans")
_SWEEP_POSITION = re.compile(r"^[A-Za-z0-9_-]+\Z")


def encode_start_after(phase: str, last_key: Optional[dict]) -> str:
    """The resume position of a sweep pass: the base64url form, without padding, of ``{"phase", "lastKey"}``.
    ``lastKey`` is the key of the last item the phase finished, ``None`` at a phase start. Raises ``ValueError``
    for a phase outside ``SWEEP_PHASES``."""
    if phase not in SWEEP_PHASES:
        raise ValueError("unknown sweep phase")
    raw = json.dumps({"phase": phase, "lastKey": last_key}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_start_after(position: str) -> Tuple[str, Optional[dict]]:
    """``(phase, last key)`` of a resume position. Raises ``ValueError`` for text outside ``^[A-Za-z0-9_-]+$``, a
    body that is not that JSON object and an unknown phase."""
    if not isinstance(position, str) or not _SWEEP_POSITION.match(position):
        raise ValueError("the start-after value is not base64url text")
    try:
        document = json.loads(base64.urlsafe_b64decode(position + "=" * (-len(position) % 4)).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError, RecursionError):
        raise ValueError("the start-after value is not readable") from None
    if (not isinstance(document, dict) or set(document) != {"phase", "lastKey"}
            or document["phase"] not in SWEEP_PHASES
            or not (document["lastKey"] is None or isinstance(document["lastKey"], dict))):
        raise ValueError("the start-after value is not a sweep position")
    return document["phase"], document["lastKey"]


class ReconcileSweepRequestModel(BaseModel, extra="ignore"):
    """The sweep's event: the schedule's ``{"operation": "both"}``, an operator's invoke, or the sweep's own
    continuation (``startAfter`` and ``invocation``). An event without ``operation`` runs ``both``."""
    operation: Literal["enqueue", "purgeOrphans", "both"] = "both"
    databaseId: Optional[StrictStr] = None
    dryRun: StrictBool = False
    limit: Optional[StrictInt] = None
    startAfter: Optional[StrictStr] = None
    invocation: StrictInt = 1
    backfillDeregistered: StrictBool = False

    @validator("limit")
    def _limit_in_range(cls, value):
        if value is not None and not 1 <= value <= 1000:
            raise ValueError("limit must be from 1 to 1000")
        return value

    @validator("startAfter")
    def _start_after_is_a_position(cls, value):
        if value is not None:
            decode_start_after(value)
        return value

    @validator("invocation")
    def _invocation_at_least_one(cls, value):
        if value < 1:
            raise ValueError("invocation must be at least 1")
        return value
