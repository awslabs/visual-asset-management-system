# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pipeline's validator for ``.vams-catalog/schema.json`` v1.

It validates the same document as the backend's Pydantic model (``DataCatalogSchemaModel``), in the same rule
order and with the same rule ids: the byte rules, then the JSON Schema (``schema/catalog-schema-v1.json``, with a
pattern read as ``re.search`` reads it), then the full-match re-check of each pattern (``$`` also matches before a
final newline), then the code rules JSON Schema cannot express. A parity test runs one fixture corpus through both
validators, case by case.
"""

import copy
import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from jsonschema import Draft202012Validator

from dataCatalogGlueTypes import HiveTypeError, parse_hive_type

MAX_SCHEMA_BYTES = 262144
EXTRACTOR_COLUMNS = ("relative_key", "version_id", "log_time_ns", "publish_time_ns", "sequence")
EXTRACTOR_TIME_COLUMNS = ("log_time_ns", "publish_time_ns")
INTEGER_TYPES = ("tinyint", "smallint", "int", "bigint")
INTEGER_TIME_UNITS = ("ns", "us", "ms", "s")

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema", "catalog-schema-v1.json")

RULES = ("notUtf8", "tooLarge", "notJson", "nonFiniteNumber", "jsonSchema", "patternFullMatch", "catalogLocation",
         "duplicateTable", "duplicateColumn", "reservedColumn", "hiveType", "locationOutsideRoot",
         "locationOverlap", "inPlaceLocation", "timeColumn")


class CatalogSchemaInvalid(ValueError):
    """``schema.json`` is invalid. ``rule`` is one of ``RULES``. The message never echoes a value."""

    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule
        self.message = message


with open(SCHEMA_PATH, "r", encoding="utf-8") as _handle:
    CATALOG_SCHEMA: Dict[str, Any] = json.load(_handle)

_VALIDATOR = Draft202012Validator(CATALOG_SCHEMA)
_DEFS = CATALOG_SCHEMA["$defs"]
_TABLE_PROPS = _DEFS["table"]["properties"]
_COLUMN_PROPS = _DEFS["column"]["properties"]

# The patterns of the schema document, keyed by where the code re-checks them with ``re.fullmatch``.
_FULL_MATCH = {
    "tableName": re.compile(_TABLE_PROPS["name"]["pattern"]),
    "location": re.compile(_DEFS["relativeFolder"]["pattern"]),
    "glob": re.compile(_DEFS["glob"]["pattern"]),
    "ident": re.compile(_DEFS["ident"]["pattern"]),
    "type": re.compile(_COLUMN_PROPS["type"]["pattern"]),
    "role": re.compile(_COLUMN_PROPS["role"]["pattern"]),
}
_CATALOG_LOCATION = re.compile(_DEFS["table"]["allOf"][2]["then"]["properties"]["location"]["pattern"])


def _refuse_constant(_name: str):
    raise ValueError("non-finite number")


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


def _holds_unencodable_text(node: Any) -> bool:
    """A lone surrogate (JSON ``"\\ud800"``) in a key or a value loads and matches the glob pattern but is not
    UTF-8 text, and would crash the hash."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            try:
                current.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(current, dict):
            stack.extend(current.keys())
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return False


def _fails_full_match(table: Dict[str, Any]) -> bool:
    checks: List[Tuple[str, Optional[str]]] = [("tableName", table.get("name")), ("location", table.get("location")),
                                                ("ident", table.get("timeColumn"))]
    checks.extend(("glob", value) for value in table.get("match", []))
    for column in table.get("columns", []):
        checks.extend((("ident", column.get("name")), ("type", column.get("type")), ("role", column.get("role"))))
    return any(value is not None and _FULL_MATCH[kind].fullmatch(value) is None for kind, value in checks)


def _segments(location: str) -> List[str]:
    return location[:-1].split("/") if location.endswith("/") else location.split("/")


def _code_rule(document: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    tables = document["tables"]
    for table in tables:
        if table["source"] == "catalog" and table["location"] != f".vams-catalog/tables/{table['name']}/":
            return "catalogLocation", "a catalog table's location must be .vams-catalog/tables/<its own name>/"
    names = [table["name"] for table in tables]
    if len(set(names)) != len(names):
        return "duplicateTable", "table names must be unique"
    for table in tables:
        column_names = [column["name"].lower() for column in table.get("columns", [])]
        if len(set(column_names)) != len(column_names):
            return "duplicateColumn", "column names must be unique within a table"
    for table in tables:
        if table["source"] == "extract" and any(column["name"] in EXTRACTOR_COLUMNS
                                                for column in table.get("columns", [])):
            return "reservedColumn", "an extract table must not declare a column the extractor adds"
    for table in tables:
        for column in table.get("columns", []):
            try:
                parse_hive_type(column["type"])
            except HiveTypeError:
                return "hiveType", "a column type is not a supported Hive type"
    for table in tables:
        if any(segment in (".", "..") for segment in _segments(table["location"])):
            return "locationOutsideRoot", "a table location must stay inside the asset root"
    # A table whose source is inPlace or catalog registers its location as an Athena Location (read recursively),
    # so it overlaps no other table's location. Two extract tables only name the folder their source files are
    # read from and may share one (MCAP inference writes one extract table per topic over the same files).
    for index, first in enumerate(tables):
        for second in tables[index + 1:]:
            if first["source"] == "extract" and second["source"] == "extract":
                continue
            if first["location"].startswith(second["location"]) or second["location"].startswith(first["location"]):
                return "locationOverlap", "table locations must not overlap"
    for table in tables:
        if table["source"] == "inPlace" and ".vams-catalog" in _segments(table["location"]):
            return "inPlaceLocation", "an inPlace location must not contain a .vams-catalog/ folder"
    for table in tables:
        time_column = table.get("timeColumn")
        if time_column is None:
            continue
        declared = {column["name"]: column["type"] for column in table.get("columns", [])}
        unit = table.get("timeUnit")
        if time_column in declared:
            column_type = declared[time_column]
            valid = (unit in INTEGER_TIME_UNITS) if column_type in INTEGER_TYPES else (
                column_type == "timestamp" and unit == "timestamp")
        else:
            valid = (table["source"] == "extract" and time_column in EXTRACTOR_TIME_COLUMNS
                     and unit in INTEGER_TIME_UNITS)
        if not valid:
            return "timeColumn", "timeColumn must name an integer or timestamp column with a matching timeUnit"
    return None


def _fill_defaults(document: Dict[str, Any]) -> Dict[str, Any]:
    filled = copy.deepcopy(document)
    filled["schemaVersion"] = 1
    for table in filled["tables"]:
        for column in table.get("columns", []):
            column.setdefault("nullable", True)
        if "csv" in table:
            table["csv"].setdefault("header", True)
    return filled


def parse_catalog_schema(raw: bytes) -> Dict[str, Any]:
    """Validate the bytes of a ``schema.json`` and return the parsed document with defaults filled
    (``nullable`` true, ``csv.header`` true where ``csv`` is given). Raises ``CatalogSchemaInvalid``."""
    if not isinstance(raw, (bytes, bytearray)):
        raise CatalogSchemaInvalid("notUtf8", "schema.json must be UTF-8 text")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise CatalogSchemaInvalid("notUtf8", "schema.json must be UTF-8 text") from None
    if len(raw) > MAX_SCHEMA_BYTES:
        raise CatalogSchemaInvalid("tooLarge", f"schema.json must be at most {MAX_SCHEMA_BYTES} bytes")
    try:
        document = json.loads(text, parse_constant=_refuse_constant)
    except ValueError as exc:
        if "non-finite" in str(exc):
            raise CatalogSchemaInvalid("nonFiniteNumber", "schema.json must not hold NaN or Infinity") from None
        raise CatalogSchemaInvalid("notJson", "schema.json is not valid JSON") from None
    except RecursionError:
        raise CatalogSchemaInvalid("notJson", "schema.json is not valid JSON") from None
    if _holds_non_finite_float(document):
        raise CatalogSchemaInvalid("nonFiniteNumber", "schema.json must not hold NaN or Infinity")
    if _holds_unencodable_text(document):
        raise CatalogSchemaInvalid("notUtf8", "schema.json must be UTF-8 text")
    if next(iter(_VALIDATOR.iter_errors(document)), None) is not None:
        raise CatalogSchemaInvalid("jsonSchema", "schema.json does not match the catalog schema")
    if any(_fails_full_match(table) for table in document["tables"]):
        raise CatalogSchemaInvalid("patternFullMatch", "a value does not fully match its pattern")
    failure = _code_rule(document)
    if failure is not None:
        raise CatalogSchemaInvalid(*failure)
    return _fill_defaults(document)
