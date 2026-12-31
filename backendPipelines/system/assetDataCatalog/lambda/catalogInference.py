# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Schema inference for the catalog pipeline.

``infer_schema`` turns the listing of an asset into a ``schema.json`` v1 document. It reads files only through
the two readers its caller passes, never calls AWS, never executes or evaluates file content (no ``eval``, no
pickle, no generated code: message definitions are parsed as text, protobuf descriptors with the protobuf wire
parser, JSON with ``json``), and bounds every read in bytes, rows, columns, files and seconds with the named
constants below. A file that breaks a bound or cannot be read is skipped with a reason from ``SKIP_REASONS`` and
never stops the others.

Readers (the caller's ``s3`` adapters):

* ``read_range(file, start, end) -> bytes``: the bytes ``[start, end)`` of the listed file version, clipped to its
  size.
* ``read_object(file, max_bytes) -> bytes``: at most the first ``max_bytes`` bytes of the listed file version.

Decisions the format rules leave open (also in the catalog pipeline page):

* A file at the asset root forms no table: a table ``location`` is a non-empty folder inside the asset and the
  schema cannot name the root. Such a file is in ``unmatched_files`` (``file_index`` only).
* Message payloads of MCAP and bag files are never decoded. Columns come from the message definitions, so a
  ``uint8[]`` field cannot be sampled; every unbounded ``uint8``/``byte``/``char`` sequence and every fixed one over
  65,536 elements is declared as ``<field>__bytes bigint`` (OI-A05).
* Column and field names are lower-cased and every character outside ``[a-z0-9_]`` becomes ``_`` (no
  transliteration of non-ASCII text); a leading digit gets ``c_``, an empty name ``col_<position>``, a name
  already taken or reserved gets ``_2``, ``_3``. A table whose name resolution is by name (Parquet, JSON Lines) is
  ``inPlace`` only when no name changed beyond lower-casing (Parquet) or at all (JSON Lines).
"""

import bisect
import copy
import csv
import fnmatch
import hashlib
import io
import json
import re
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import catalogTransforms
from catalogSchema import EXTRACTOR_COLUMNS, CatalogSchemaInvalid, parse_catalog_schema
from dataCatalogGlueTypes import MAX_NESTING_DEPTH, MAX_STRUCT_FIELDS, HiveTypeError, parse_hive_type
from dataCatalogKeys import EMPTY_SEGMENT_REASON, has_empty_segment
from folderExclusivity import check_exclusive
from schemaEvolution import widen

# ---------------------------------------------------------------------------------------------------------------
# Bounds. Every one is a named constant with a boundary test.
# ---------------------------------------------------------------------------------------------------------------
PARQUET_FOOTER_LIMIT = 1000            # footers read per folder; a deterministic sample beyond this
PARQUET_FOOTER_BYTES_LIMIT = 16 * 1024 * 1024   # the footer length a file may declare
PARQUET_READ_BYTES_LIMIT = PARQUET_FOOTER_BYTES_LIMIT + 262144   # bytes read from one Parquet file
PARQUET_THRIFT_STRING_LIMIT = 1024 * 1024
PARQUET_THRIFT_CONTAINER_LIMIT = 100000
TEXT_SAMPLE_FILES = 20                 # CSV and JSON Lines files read per folder
CSV_SAMPLE_ROWS = 10000                # data rows read per CSV file
CSV_SAMPLE_BYTES = 8388608             # bytes read per CSV file
CSV_FIELD_BYTES_LIMIT = 131072         # one CSV field (the csv module's own default)
JSONL_SAMPLE_LINES = 10000             # lines read per JSON Lines file
JSONL_SAMPLE_BYTES = 8388608           # bytes read per JSON Lines file
JSONL_LINE_BYTES_LIMIT = 1048576       # one JSON Lines line
MCAP_FILE_LIMIT = 100                  # MCAP and bag files read per folder
MCAP_CHANNEL_LIMIT = 4096              # channels (bag: connections) in one file
MCAP_SCHEMA_BYTES_LIMIT = 1048576      # one message definition or descriptor
MCAP_RECORD_LIMIT = 64 * 1024 * 1024   # one MCAP record
MCAP_CHUNK_BYTES_LIMIT = 64 * 1024 * 1024       # one chunk after decompression (and before)
MCAP_SUMMARY_BYTES_LIMIT = 16 * 1024 * 1024     # bytes read to get a file's summary
MCAP_SCAN_BYTES_LIMIT = 256 * 1024 * 1024       # bytes read to scan a file that has no summary
BAG_INDEX_BYTES_LIMIT = 16 * 1024 * 1024        # bytes of connection records read from a bag
MAX_TABLES = 64                        # the schema's table limit
MAX_COLUMNS = 512                      # the schema's column limit per table
TYPE_NODE_LIMIT = 20000                # nodes of one inferred type tree
FILE_SECONDS_LIMIT = 30.0              # wall time spent on one file
TOTAL_SECONDS_LIMIT = 600.0            # wall time spent on one inference
BYTES_FIELD_LIMIT = 65536              # a byte sequence above this is declared as <field>__bytes
NAME_LIMIT = 128                       # a column or field name
TABLE_NAME_LIMIT = 63
LOCATION_LIMIT = 1024
GLOB_LIMIT = 1024
MATCH_LIMIT = 32
MAX_SKIPPED_ENTRIES = 1000             # entries kept in the skipped list; the rest are counted per reason
MAX_UNMATCHED_ENTRIES = 10000          # entries kept in the unmatched list
DOCUMENT_BYTES_BUDGET = 240000         # serialised bytes of the document (the schema limit is 262,144; the rest is margin)
FOLDER_DEPTH_LIMIT = 64                # folder levels of a file that can be catalogued
MAX_TOPIC_CHARS = 512                  # the schema's longest topic
MCAP_SCHEMA_TOTAL_LIMIT = 8 * 1024 * 1024       # distinct message-definition bytes parsed from one file

TIMESTAMP_RANGE_MS = (946684800000, 4102444800000)   # [lo, hi) UNIX milliseconds, 2000-01-01 to 2100-01-01
DATE_RANGE_DAYS = (10957, 47482)                     # [lo, hi) days since the epoch
INT64_MIN, INT64_MAX = -(2 ** 63), 2 ** 63 - 1

ENVELOPE_COLUMNS = (("payload_bytes", "bigint"),)
CONTAINER_TIME_COLUMN = "log_time_ns"

REASON_EMPTY_FILE = "emptyFile"
REASON_CSV_RAGGED = "csvRaggedRows"
REASON_CSV_NO_HEADER = "csvNoHeader"
REASON_TRUNCATED = "truncatedContainer"
REASON_UNREADABLE = "unreadableFile"
# A valid file of a variant the reader refuses: a ROS 2 bag database in UTF-16 or with an unexpected table shape.
REASON_UNSUPPORTED_VARIANT = "unsupportedVariant"
REASON_EMPTY_SEGMENT = EMPTY_SEGMENT_REASON
# Beyond the plan's list: raised only when a listing yields more candidate tables than a schema may hold.
REASON_TABLE_LIMIT = "tableLimit"
# Also beyond the plan's list: the document would pass ``DOCUMENT_BYTES_BUDGET`` (a schema file holds 262,144 bytes).
REASON_DOCUMENT_TOO_LARGE = "documentTooLarge"
SKIP_REASONS = (REASON_EMPTY_FILE, REASON_CSV_RAGGED, REASON_CSV_NO_HEADER, REASON_TRUNCATED, REASON_UNREADABLE,
                REASON_UNSUPPORTED_VARIANT, REASON_EMPTY_SEGMENT, REASON_TABLE_LIMIT, REASON_DOCUMENT_TOO_LARGE)

_TIME_SUFFIXES = ("time", "timestamp", "_ts", "_at")
_DATE_SUFFIXES = ("date", "day")
_BOOLEAN_VALUES = frozenset(("true", "false"))
_INTEGER = re.compile(r"^-?(0|[1-9][0-9]*)$")
_FLOAT = re.compile(r"^-?((0|[1-9][0-9]*)(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$")
_CONTROL = re.compile(r"[\x00-\x1f]")
_EXTENSION_KINDS = {".parquet": "parquet", ".csv": "csv", ".jsonl": "jsonl", ".ndjson": "jsonl", ".mcap": "mcap",
                    ".bag": "bag", ".db3": "db3", ".db3.zstd": "db3"}

_clock: Callable[[], float] = time.monotonic


class InferenceLimitExceeded(Exception):
    """The whole inference ran out of its time budget (``TOTAL_SECONDS_LIMIT``). The run fails closed."""


class InferenceReadError(Exception):
    """A read of the asset failed: an error raised by the caller's ``read_range`` or ``read_object`` (throttling,
    a timeout, a 5xx answer, a reset connection). It is not a data condition: the run fails and may be retried,
    and the file is never reported as ``unreadableFile``. ``infer_schema`` wraps whatever the readers raise, so a
    caller need not; the message holds no file content and the original error is the ``__cause__``."""


class InferenceDocumentInvalid(Exception):
    """The document inference built does not validate (a defect, never a data condition). ``rule`` names the
    validator rule; the message holds no file content."""

    def __init__(self, rule: str):
        super().__init__(f"inferred schema is invalid: {rule}")
        self.rule = rule


class _Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ListedFile:
    """One object version under the asset root. ``relative_key`` is ``canonical_relative_key`` of its S3 key."""

    relative_key: str
    version_id: str
    size: int
    last_modified: Any = None


@dataclass
class InferenceResult:
    """``skipped`` holds at most ``MAX_SKIPPED_ENTRIES`` file entries followed by one
    ``{"moreSkipped": n, "reason": r}`` per reason for the rest; ``skipped_total`` counts them all.
    ``unmatched_files`` is cut at ``MAX_UNMATCHED_ENTRIES``; ``unmatched_total`` counts them all."""

    document: Dict[str, Any]
    unmatched_files: List[str] = field(default_factory=list)
    skipped: List[Dict[str, Any]] = field(default_factory=list)
    skipped_total: int = 0
    unmatched_total: int = 0


# ---------------------------------------------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------------------------------------------

def serialise_schema(document: Dict[str, Any]) -> bytes:
    """The bytes of a ``schema.json``: the one serialisation both the size budget and the writer use
    (``catalogResolve.schema_file_bytes`` is this function)."""
    return json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8")


def validated_schema_bytes(document: Dict[str, Any], execution_id: Optional[str] = None,
                           generated_at: Optional[str] = None) -> bytes:
    """The exact bytes to write to ``.vams-catalog/schema.json`` for an inferred document, validated by
    ``parse_catalog_schema`` in the form they are written (with the ``writtenBy`` stamp when ``execution_id`` and
    ``generated_at`` are given). The schema writer must put these bytes, and no others, in the file: a document
    this module returns is within ``DOCUMENT_BYTES_BUDGET`` unstamped, so the stamped bytes always fit the
    262,144-byte limit. Raises ``InferenceDocumentInvalid`` (a defect, never a data condition)."""
    stamped = document
    if execution_id is not None:
        stamped = dict(document, writtenBy={"kind": "inferred", "workflowId": "system-asset-data-catalog",
                                            "executionId": execution_id, "generatedAt": generated_at or ""})
    raw = serialise_schema(stamped)
    try:
        parse_catalog_schema(raw)
    except CatalogSchemaInvalid as invalid:
        raise InferenceDocumentInvalid(invalid.rule) from None
    return raw


def widen_type(first: str, second: str) -> Optional[str]:
    """Lossless widening of two column types: ``int`` and ``bigint`` give ``bigint``, ``float`` and ``double``
    give ``double``, equal types give themselves, anything else ``None``."""
    return widen(first, second)


def _suffixed(base: str, taken: Iterable[str], limit: int) -> str:
    taken = set(taken)
    if base not in taken:
        return base
    number = 2
    while True:
        suffix = f"_{number}"
        candidate = base[:limit - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
        number += 1


def sanitise_table_name(raw: str, taken: Iterable[str]) -> str:
    """A table name matching ``^[a-z][a-z0-9_]{0,62}$`` from a topic or a folder name. Lower-cased; runs of
    other characters become one ``_``; ``_`` at either end is dropped; a leading digit (or an empty result) gets
    ``t_``; ``file_index`` and every name in ``taken`` get ``_2``, ``_3`` and so on. ``taken`` is not changed."""
    text = re.sub(r"[^a-z0-9_]+", "_", str(raw).lower())
    text = re.sub(r"_+", "_", text).strip("_")
    if not text or not text[0].isalpha():
        text = "t_" + text if text else "t"
    base = text[:TABLE_NAME_LIMIT]
    return _suffixed(base, set(taken) | {"file_index"}, TABLE_NAME_LIMIT)


def sanitise_column_name(raw: str, taken: Iterable[str], position: int) -> str:
    """A column or struct field name matching ``^[a-z_][a-z0-9_]{0,127}$``. See the module text for the rules.
    ``position`` (from 1) names an empty one ``col_<position>``."""
    text = re.sub(r"[^a-z0-9_]", "_", str(raw).lower())
    if not text:
        text = f"col_{position}"
    elif text[0].isdigit():
        text = "c_" + text
    return _suffixed(text[:NAME_LIMIT], taken, NAME_LIMIT)


def _plain_name(raw: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", str(raw).lower())


# ---------------------------------------------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------------------------------------------

def match_table(document: Dict[str, Any], relative_key: str) -> Optional[Dict[str, Any]]:
    """The first table of ``document`` (declaration order) whose ``match`` globs fit ``relative_key``. The glob
    is applied with ``fnmatchcase`` to the key without its first ``/`` (one character removed, never
    ``lstrip``), so ``//x.csv`` is tested as ``/x.csv``; and a key with an empty segment matches no table."""
    if not relative_key.startswith("/") or has_empty_segment(relative_key):
        return None
    candidate = relative_key[1:]
    for table in document.get("tables", []):
        for pattern in table.get("match") or []:
            if fnmatch.fnmatchcase(candidate, pattern):
                return table
    return None


def _escape_glob(text: str) -> str:
    return re.sub(r"[*?\[]", lambda match: "[" + match.group(0) + "]", text)


# ---------------------------------------------------------------------------------------------------------------
# Type trees: a scalar is its Hive name, None is "nothing seen yet", and containers are tuples.
#   ("array", node) | ("struct", ((name, node), ...)) | ("map", key_node, value_node)
# ---------------------------------------------------------------------------------------------------------------

class _Expired(_Skip):
    """A per-file time budget ran out: the file is skipped, and nothing inside it may swallow this."""


class _Deadline:
    def __init__(self, seconds: float):
        self._end = _clock() + seconds

    def check(self):
        if _clock() > self._end:
            raise _Expired(REASON_UNREADABLE)


class _Counter:
    """Counts type-tree nodes so a hostile schema cannot grow one without limit."""

    def __init__(self):
        self.nodes = 0

    def reset(self):
        self.nodes = 0

    def add(self, amount: int = 1):
        self.nodes += amount
        if self.nodes > TYPE_NODE_LIMIT:
            raise _Skip(REASON_UNREADABLE)


class _Merger:
    def __init__(self):
        self.conflict = False
        self.counter = _Counter()

    def merge(self, first, second):
        if first is None:
            return second
        if second is None:
            return first
        if first == second:
            return first
        self.counter.add()
        if isinstance(first, str) and isinstance(second, str):
            widened = widen_type(first, second)
            if widened is not None:
                return widened
            self.conflict = True
            return "string"
        if isinstance(first, tuple) and isinstance(second, tuple) and first[0] == second[0]:
            if first[0] == "array":
                return ("array", self.merge(first[1], second[1]))
            if first[0] == "map":
                return ("map", self.merge(first[1], second[1]), self.merge(first[2], second[2]))
            fields = dict(first[1])
            order = [name for name, _ in first[1]]
            for name, node in second[1]:
                if name in fields:
                    fields[name] = self.merge(fields[name], node)
                else:
                    fields[name] = node
                    order.append(name)
            if len(order) > MAX_STRUCT_FIELDS:
                raise _Skip(REASON_UNREADABLE)
            return ("struct", tuple((name, fields[name]) for name in order))
        self.conflict = True
        return "string"


def render_type(node) -> str:
    """The Hive type text of a type tree; an unseen type is ``string``."""
    if node is None:
        return "string"
    if isinstance(node, str):
        return node
    if node[0] == "array":
        return f"array<{render_type(node[1])}>"
    if node[0] == "map":
        return f"map<{render_type(node[1])},{render_type(node[2])}>"
    return "struct<" + ",".join(f"{name}:{render_type(child)}" for name, child in node[1]) + ">"


def _valid_type_text(text: str) -> str:
    """``text`` when the Hive parser accepts it (depth at most 4), else ``string``."""
    try:
        parse_hive_type(text)
        return text
    except HiveTypeError:
        return "string"


# ---------------------------------------------------------------------------------------------------------------
# Range file: a seekable view of a listed file that reads through the caller's ``read_range`` with a byte budget.
# ---------------------------------------------------------------------------------------------------------------

class _RangeFile(io.RawIOBase):
    def __init__(self, listed: ListedFile, read_range: Callable[..., bytes], budget: int):
        super().__init__()
        self._file = listed
        self._read_range = read_range
        self._position = 0
        self._budget = budget

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._position

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._position + offset
        else:
            target = self._file.size + offset
        if target < 0:
            raise OSError("negative seek")
        self._position = target
        return target

    def readinto(self, buffer):
        count = min(len(buffer), max(0, self._file.size - self._position))
        if count <= 0:
            return 0
        if count > self._budget:
            raise _Skip(REASON_UNREADABLE)
        self._budget -= count
        data = self._read_range(self._file, self._position, self._position + count)
        if len(data) > count:
            raise _Skip(REASON_UNREADABLE)
        buffer[:len(data)] = data
        self._position += len(data)
        return len(data)


# ---------------------------------------------------------------------------------------------------------------
# Per-format results. A column is (name, type text); ``exact`` is False when a name or type is not what the
# format's own reader sees, so the table cannot be an ``inPlace`` table.
# ---------------------------------------------------------------------------------------------------------------

@dataclass
class _Columns:
    names: List[str]
    nodes: List[Any]                    # type trees, same order
    exact: bool = True                  # names and types are what an Athena reader sees
    line_breaks: bool = False           # CSV only
    csv_stats: Optional[List["_CsvStats"]] = None


@dataclass
class _CsvStats:
    non_empty: int = 0
    empty: int = 0
    all_bool: bool = True
    all_int: bool = True
    all_float: bool = True
    low: int = INT64_MAX
    high: int = INT64_MIN

    def add(self, value: str):
        if value == "":
            self.empty += 1
            return
        self.non_empty += 1
        if self.all_bool and value.lower() not in _BOOLEAN_VALUES:
            self.all_bool = False
        if self.all_int:
            # 20 characters hold every int64 (19 digits and a sign); a longer value is never converted, because
            # int() refuses more than 4,300 digits with a ValueError.
            if len(value) <= 20 and _INTEGER.match(value) and INT64_MIN <= int(value) <= INT64_MAX:
                number = int(value)
                self.low, self.high = min(self.low, number), max(self.high, number)
            else:
                self.all_int = False
        if self.all_float and not self.all_int:
            if not (_FLOAT.match(value) and _finite(value)):
                self.all_float = False

    def merge(self, other: "_CsvStats"):
        self.non_empty += other.non_empty
        self.empty += other.empty
        self.all_bool = self.all_bool and other.all_bool
        self.all_int = self.all_int and other.all_int
        self.all_float = self.all_float and other.all_float
        self.low, self.high = min(self.low, other.low), max(self.high, other.high)


def _finite(text: str) -> bool:
    try:
        number = float(text)
    except ValueError:
        return False
    return number == number and number not in (float("inf"), float("-inf"))


def _csv_type(name: str, stats: _CsvStats) -> str:
    if stats.empty or stats.non_empty == 0:
        return "string"
    if stats.all_bool:
        return "boolean"
    if stats.all_int:
        if name.endswith(_TIME_SUFFIXES) or name == "ts":
            if TIMESTAMP_RANGE_MS[0] <= stats.low and stats.high < TIMESTAMP_RANGE_MS[1]:
                return "timestamp"
        if name.endswith(_DATE_SUFFIXES):
            if DATE_RANGE_DAYS[0] <= stats.low and stats.high < DATE_RANGE_DAYS[1]:
                return "date"
        return "bigint"
    if stats.all_float:
        return "double"
    return "string"


def _name_columns(raw_names: Sequence[str], reserved: Iterable[str], case_insensitive_match: bool
                  ) -> Tuple[List[str], bool]:
    """Names for a column list and whether every name is what its reader sees: unchanged, or only lower-cased
    when ``case_insensitive_match``."""
    taken = set(reserved)
    names, exact = [], True
    for position, raw in enumerate(raw_names, start=1):
        name = sanitise_column_name(raw, taken, position)
        taken.add(name)
        names.append(name)
        if name != (raw.lower() if case_insensitive_match else raw):
            exact = False
    return names, exact


# ---------------------------------------------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------------------------------------------

def _read_csv(file: ListedFile, read_object) -> _Columns:
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    deadline = _Deadline(FILE_SECONDS_LIMIT)
    data = read_object(file, CSV_SAMPLE_BYTES)
    if not data:
        raise _Skip(REASON_EMPTY_FILE)
    if len(data) >= CSV_SAMPLE_BYTES and file.size > len(data):
        cut = data.rfind(b"\n")
        if cut < 0:
            raise _Skip(REASON_UNREADABLE)
        data = data[:cut + 1]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _Skip(REASON_UNREADABLE) from None
    if text.startswith("\ufeff"):
        text = text[1:]
    csv.field_size_limit(CSV_FIELD_BYTES_LIMIT)
    reader = csv.reader(io.StringIO(text, newline=""), strict=False)
    try:
        header = next(reader, None)
        while header is not None and header == []:
            header = next(reader, None)
        if header is None:
            raise _Skip(REASON_CSV_NO_HEADER)
        if len(header) > MAX_COLUMNS:
            raise _Skip(REASON_UNREADABLE)
        stats = [_CsvStats() for _ in header]
        line_breaks = False
        rows = 0
        for row in reader:
            if row == []:
                continue
            if len(row) != len(header):
                raise _Skip(REASON_CSV_RAGGED)
            for index, value in enumerate(row):
                if "\n" in value or "\r" in value:
                    line_breaks = True
                stats[index].add(value)
            rows += 1
            if rows % 1000 == 0:
                deadline.check()
            if rows >= CSV_SAMPLE_ROWS:
                break
    except csv.Error:
        raise _Skip(REASON_UNREADABLE) from None
    names, _exact = _name_columns(header, EXTRACTOR_COLUMNS, case_insensitive_match=False)
    # CSV columns are positional, so a changed name never stops a table being read in place.
    return _Columns(names=names, nodes=[None] * len(names), exact=True, line_breaks=line_breaks, csv_stats=stats)


# ---------------------------------------------------------------------------------------------------------------
# JSON Lines
# ---------------------------------------------------------------------------------------------------------------

def _refuse_constant(_name):
    raise ValueError("non-finite number")


def _refuse_non_finite_float(text: str) -> float:
    """``parse_float`` hook: ``1e999`` parses to infinity without going through ``parse_constant``."""
    number = float(text)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError("non-finite number")
    return number


def _tree_size(roots, limit: int) -> int:
    """Nodes of a set of type trees, counting stops past ``limit``."""
    count, stack = 0, list(roots)
    while stack:
        node = stack.pop()
        count += 1
        if count > limit:
            return count
        if isinstance(node, tuple):
            if node[0] == "array":
                stack.append(node[1])
            elif node[0] == "map":
                stack.extend(node[1:])
            else:
                stack.extend(child for _, child in node[1])
    return count


class _JsonBuilder:
    def __init__(self, merger: _Merger, reserved: Iterable[str] = ()):
        self.merger = merger
        self.reserved = tuple(reserved)
        self.exact = True
        self.duplicate_keys = False

    def pairs(self, pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            self.duplicate_keys = True
        return result

    def node(self, value, level: int):
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, int):
            return "bigint" if INT64_MIN <= value <= INT64_MAX else "string"
        if isinstance(value, float):
            return "double"
        if isinstance(value, str):
            return "string"
        if value is None:
            return None
        if level > MAX_NESTING_DEPTH:
            return "string"
        if isinstance(value, list):
            element = None
            for item in value:
                element = self.merger.merge(element, self.node(item, level + 1))
            return ("array", element)
        if isinstance(value, dict):
            if not value:
                return "string"
            if len(value) > MAX_STRUCT_FIELDS:
                raise _Skip(REASON_UNREADABLE)
            # A top-level name the extractor adds (``sequence``, ``log_time_ns``...) is renamed like a CSV or Parquet
            # column, so an extract table never carries a reserved name.
            taken, fields = (set(self.reserved) if level == 0 else set()), []
            for position, (key, item) in enumerate(value.items(), start=1):
                name = sanitise_column_name(key, taken, position)
                taken.add(name)
                if name != key:
                    self.exact = False
                fields.append((name, self.node(item, level + 1)))
            return ("struct", tuple(fields))
        raise _Skip(REASON_UNREADABLE)


def _read_jsonl(file: ListedFile, read_object) -> _Columns:
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    deadline = _Deadline(FILE_SECONDS_LIMIT)
    data = read_object(file, JSONL_SAMPLE_BYTES)
    if not data:
        raise _Skip(REASON_EMPTY_FILE)
    truncated = len(data) >= JSONL_SAMPLE_BYTES and file.size > len(data)
    lines = data.split(b"\n")
    if truncated:
        if len(lines) == 1:      # no line break in the whole sample: one line longer than the sample
            raise _Skip(REASON_UNREADABLE)
        lines = lines[:-1]
    if data.startswith(b"\xef\xbb\xbf") and lines:
        lines[0] = lines[0][3:]
    merger = _Merger()
    builder = _JsonBuilder(merger, EXTRACTOR_COLUMNS)
    row_nodes: Dict[str, Any] = {}
    order: List[str] = []
    seen = 0
    for line in lines:
        line = line.rstrip(b"\r")
        if not line.strip():
            continue
        if len(line) > JSONL_LINE_BYTES_LIMIT:
            raise _Skip(REASON_UNREADABLE)
        try:
            value = json.loads(line.decode("utf-8"), parse_constant=_refuse_constant,
                               parse_float=_refuse_non_finite_float, object_pairs_hook=builder.pairs)
        except (ValueError, RecursionError):
            raise _Skip(REASON_UNREADABLE) from None
        if not isinstance(value, dict) or not value:
            raise _Skip(REASON_UNREADABLE)
        merger.counter.reset()
        node = builder.node(value, 0)
        for name, child in node[1]:
            if name not in row_nodes:
                order.append(name)
                row_nodes[name] = child
            else:
                row_nodes[name] = merger.merge(row_nodes[name], child)
        if len(order) > MAX_COLUMNS:
            raise _Skip(REASON_UNREADABLE)
        seen += 1
        if seen % 500 == 0:
            deadline.check()
        if seen % 256 == 0 and _tree_size(row_nodes.values(), TYPE_NODE_LIMIT) > TYPE_NODE_LIMIT:
            raise _Skip(REASON_UNREADABLE)
        if seen >= JSONL_SAMPLE_LINES:
            break
    if not order:
        raise _Skip(REASON_EMPTY_FILE)
    if _tree_size(row_nodes.values(), TYPE_NODE_LIMIT) > TYPE_NODE_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    # Any conflict (1 with "a", 1 with 1.5, mixed array elements) keeps the table out of place, in one file as
    # across files: a string column over non-string JSON values has no live evidence.
    exact = builder.exact and not builder.duplicate_keys and not merger.conflict
    return _Columns(names=order, nodes=[row_nodes[name] for name in order], exact=exact)


# ---------------------------------------------------------------------------------------------------------------
# Parquet
# ---------------------------------------------------------------------------------------------------------------

def _arrow_node(arrow_type, level: int, state: Dict[str, Any], counter: _Counter):
    """A type tree for an Arrow type. ``state["exact"]`` turns False for a type whose Athena reading differs."""
    import pyarrow as pa
    types = pa.types
    counter.add()
    if types.is_dictionary(arrow_type):
        return _arrow_node(arrow_type.value_type, level, state, counter)
    simple = (
        (types.is_boolean, "boolean", True), (types.is_int8, "tinyint", True), (types.is_int16, "smallint", True),
        (types.is_int32, "int", True), (types.is_int64, "bigint", True), (types.is_uint8, "smallint", False),
        (types.is_uint16, "int", False), (types.is_uint32, "bigint", False),
        (types.is_uint64, "decimal(20,0)", False), (types.is_float16, "float", False),
        (types.is_float32, "float", True), (types.is_float64, "double", True),
        (types.is_string, "string", True), (types.is_large_string, "string", True),
        (types.is_binary, "binary", True), (types.is_large_binary, "binary", True),
        (types.is_fixed_size_binary, "binary", True), (types.is_date32, "date", True),
        (types.is_date64, "date", False), (types.is_timestamp, "timestamp", True),
        (types.is_null, "string", False), (types.is_time, "string", False), (types.is_duration, "bigint", False),
    )
    for test, name, exact in simple:
        if test(arrow_type):
            if not exact:
                state["exact"] = False
            return name
    if types.is_decimal(arrow_type):
        if arrow_type.precision > 38 or not 0 <= arrow_type.scale <= arrow_type.precision:
            state["exact"] = False
            return "string"
        return f"decimal({arrow_type.precision},{arrow_type.scale})"
    if level > MAX_NESTING_DEPTH:
        state["exact"] = False
        return "string"
    if types.is_list(arrow_type) or types.is_large_list(arrow_type) or types.is_fixed_size_list(arrow_type):
        return ("array", _arrow_node(arrow_type.value_type, level + 1, state, counter))
    if types.is_map(arrow_type):
        key = _arrow_node(arrow_type.key_type, level + 1, state, counter)
        if not isinstance(key, str):
            state["exact"] = False
            return "string"
        return ("map", key, _arrow_node(arrow_type.item_type, level + 1, state, counter))
    if types.is_struct(arrow_type):
        if arrow_type.num_fields == 0 or arrow_type.num_fields > MAX_STRUCT_FIELDS:
            state["exact"] = False
            return "string"
        taken, fields = set(), []
        for position in range(arrow_type.num_fields):
            child = arrow_type.field(position)
            name = sanitise_column_name(child.name, taken, position + 1)
            taken.add(name)
            if name != child.name.lower():
                state["exact"] = False
            fields.append((name, _arrow_node(child.type, level + 1, state, counter)))
        return ("struct", tuple(fields))
    state["exact"] = False
    return "string"


def _read_parquet(file: ListedFile, read_range) -> _Columns:
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    if file.size < 12:
        raise _Skip(REASON_UNREADABLE)
    tail = read_range(file, file.size - 8, file.size)
    if len(tail) != 8 or tail[4:] != b"PAR1":
        raise _Skip(REASON_UNREADABLE)
    footer_length = struct.unpack("<I", tail[:4])[0]
    if footer_length > PARQUET_FOOTER_BYTES_LIMIT or footer_length + 12 > file.size:
        raise _Skip(REASON_UNREADABLE)
    import pyarrow as pa
    import pyarrow.parquet as pq
    try:
        source = _RangeFile(file, read_range, PARQUET_READ_BYTES_LIMIT)
        parquet_file = pq.ParquetFile(source, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                      thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT)
        schema = parquet_file.schema_arrow
    except _Skip:
        raise
    except (pa.ArrowException, OSError, ValueError, TypeError, MemoryError, OverflowError, NotImplementedError,
            KeyError, IndexError, RecursionError) as exc:
        raise _Skip(REASON_UNREADABLE) from exc
    if len(schema) == 0 or len(schema) > MAX_COLUMNS:
        raise _Skip(REASON_UNREADABLE)
    counter, state = _Counter(), {"exact": True}
    names, names_exact = _name_columns([item.name for item in schema], EXTRACTOR_COLUMNS,
                                       case_insensitive_match=True)
    nodes = [_arrow_node(item.type, 1, state, counter) for item in schema]
    return _Columns(names=names, nodes=nodes, exact=state["exact"] and names_exact)


# ---------------------------------------------------------------------------------------------------------------
# Message definitions (MCAP schemas and bag connections): text and descriptors are parsed, never run.
# ---------------------------------------------------------------------------------------------------------------

_ROS_SCALARS = {
    "int8": "tinyint", "uint8": "smallint", "int16": "smallint", "uint16": "int", "int32": "int",
    "uint32": "bigint", "int64": "bigint", "uint64": "decimal(20,0)", "float32": "float", "float64": "double",
    "string": "string", "wstring": "string", "bool": "boolean",
}
_ROS_BYTE_TYPES = ("uint8", "byte", "char", "octet")
_ROS_TIME_STRUCT = ("struct", (("sec", "int"), ("nanosec", "int")))
_ROS_SEPARATOR = re.compile(r"^=+\s*$")
_ROS_CONSTANT = re.compile(r"^\S+\s+[A-Za-z_][A-Za-z0-9_]*\s*=")
_ROS_FIELD = re.compile(r"^([A-Za-z_][A-Za-z0-9_/]*)(<=\d+)?(\[(<=)?(\d*)\])?\s+([A-Za-z_][A-Za-z0-9_]*)(\s+.*)?$")


class _MsgDefs:
    """A parsed ROS 1 / ROS 2 message definition text: ``{type name: [(type, array spec, field name)]}``."""

    def __init__(self, text: str, root_type: str, deadline: Optional["_Deadline"] = None):
        self.sections: Dict[str, List[Tuple[str, Optional[Tuple[bool, Optional[int]]], str]]] = {}
        self.root = root_type
        current, self.root_key = None, None
        for number, line in enumerate(text.splitlines()):
            if deadline is not None and number % 1000 == 0:
                deadline.check()
            if _ROS_SEPARATOR.match(line):
                current = None
                continue
            if line.startswith("MSG:"):
                current = line[4:].strip()
                self.sections.setdefault(current, [])
                continue
            if current is None:
                if self.root_key is None:
                    self.root_key = root_type
                    self.sections.setdefault(root_type, [])
                current = self.root_key
            stripped = line.split("#", 1)[0].strip()
            if not stripped or _ROS_CONSTANT.match(stripped):
                continue  # blank, comment or constant
            match = _ROS_FIELD.match(stripped)
            if match is None:
                continue
            base, _bound, array, upto, size, name = match.groups()[:6]
            spec = None
            if array:
                spec = (size == "" and not upto, int(size) if size else None)
            self.sections[current].append((base, spec, name))
            if len(self.sections[current]) > MAX_COLUMNS:
                raise _Skip(REASON_UNREADABLE)

    def resolve(self, name: str, context: str) -> Optional[str]:
        if name in self.sections:
            return name
        package = context.split("/", 1)[0] if "/" in context else ""
        if "/" not in name:
            for candidate in (f"{package}/{name}", f"std_msgs/{name}"):
                if candidate in self.sections:
                    return candidate
        return None


def _ros_columns(text: str, root_type: str, dialect: str, taken_columns: Iterable[str],
                 deadline: Optional["_Deadline"] = None) -> Tuple[List[str], List[Any]]:
    definitions = _MsgDefs(text, root_type, deadline)
    root = definitions.root_key or root_type
    counter = _Counter()
    byte_types = _ROS_BYTE_TYPES

    def scalar(name: str) -> Optional[Any]:
        if name in ("time", "duration"):
            return _ROS_TIME_STRUCT
        if name == "byte":
            return "tinyint" if dialect == "ros1msg" else "smallint"
        if name == "char":
            return "smallint"
        if name == "octet":
            return "smallint"
        return _ROS_SCALARS.get(name)

    def struct_of(type_name: str, level: int, stack: Tuple[str, ...]):
        counter.add()
        fields = definitions.sections.get(type_name, [])
        taken, out = set(), []
        for position, (base, spec, raw_name) in enumerate(fields, start=1):
            name = sanitise_column_name(raw_name, taken, position)
            taken.add(name)
            out.append((name, field_node(base, spec, level, stack, type_name, name)))
        return ("struct", tuple(out)) if out else "string"

    def element(base: str, level: int, stack: Tuple[str, ...], context: str):
        simple = scalar(base)
        if simple is not None:
            return simple
        target = definitions.resolve(base, context)
        if target is None or target in stack or level > MAX_NESTING_DEPTH:
            return "string"
        return struct_of(target, level + 1, stack + (target,))

    def field_node(base: str, spec, level: int, stack: Tuple[str, ...], context: str, _name: str):
        counter.add()
        if spec is None:
            return element(base, level, stack, context)
        if level > MAX_NESTING_DEPTH:
            return "string"
        return ("array", element(base, level + 1, stack, context))

    columns: List[str] = []
    nodes: List[Any] = []
    taken = set(taken_columns)
    for position, (base, spec, raw_name) in enumerate(definitions.sections.get(root, []), start=1):
        if base in byte_types and spec is not None and (spec[0] or (spec[1] or 0) > BYTES_FIELD_LIMIT):
            name = sanitise_column_name(raw_name + "__bytes", taken, position)
            taken.add(name)
            columns.append(name)
            nodes.append("bigint")
            continue
        name = sanitise_column_name(raw_name, taken, position)
        taken.add(name)
        columns.append(name)
        nodes.append(field_node(base, spec, 1, (root,), root, name))
    return columns, nodes


_PROTO_SCALARS = {
    1: "double", 2: "float", 3: "bigint", 4: "decimal(20,0)", 5: "int", 6: "decimal(20,0)", 7: "bigint",
    8: "boolean", 9: "string", 13: "bigint", 14: "int", 15: "int", 16: "bigint", 17: "int", 18: "bigint",
}
_PROTO_WELL_KNOWN = {
    ".google.protobuf.Timestamp": ("struct", (("seconds", "bigint"), ("nanos", "int"))),
    ".google.protobuf.Duration": ("struct", (("seconds", "bigint"), ("nanos", "int"))),
}


def _protobuf_columns(data: bytes, full_name: str, taken_columns: Iterable[str]) -> Tuple[List[str], List[Any]]:
    from google.protobuf import descriptor_pb2
    try:
        descriptor_set = descriptor_pb2.FileDescriptorSet.FromString(data)
    except Exception as exc:  # noqa: BLE001 - google.protobuf.message.DecodeError and wire-format failures
        raise _Skip(REASON_UNREADABLE) from exc
    messages: Dict[str, Any] = {}

    def collect(prefix: str, message):
        name = f"{prefix}.{message.name}"
        messages[name] = message
        for nested in message.nested_type:
            collect(name, nested)

    for item in descriptor_set.file:
        base = f".{item.package}" if item.package else ""
        for message in item.message_type:
            collect(base, message)
    root = messages.get("." + full_name)
    if root is None:
        raise _Skip(REASON_UNREADABLE)
    counter = _Counter()

    def field_node(proto_field, level: int, stack: Tuple[str, ...]):
        counter.add()
        if proto_field.type in _PROTO_SCALARS:
            node = _PROTO_SCALARS[proto_field.type]
        elif proto_field.type == 12:
            node = "string"
        elif proto_field.type == 11:
            target = proto_field.type_name
            well_known = _PROTO_WELL_KNOWN.get(target)
            nested = messages.get(target)
            if well_known is not None:
                node = well_known
            elif nested is None or target in stack or level > MAX_NESTING_DEPTH:
                node = "string"
            elif nested.options.map_entry:
                key, value = nested.field[0], nested.field[1]
                key_node = field_node(key, level + 1, stack)
                return ("map", key_node, field_node(value, level + 1, stack)) if isinstance(key_node, str) \
                    else "string"
            else:
                node = struct_of(nested, level + 1, stack + (target,))
        else:
            node = "string"
        if proto_field.label == 3 and not (isinstance(node, tuple) and node[0] == "map"):
            return ("array", node) if level <= MAX_NESTING_DEPTH else "string"
        return node

    def struct_of(message, level: int, stack: Tuple[str, ...]):
        counter.add()
        taken, out = set(), []
        for position, proto_field in enumerate(message.field, start=1):
            name = sanitise_column_name(proto_field.name, taken, position)
            taken.add(name)
            out.append((name, field_node(proto_field, level, stack)))
        return ("struct", tuple(out)) if out else "string"

    columns, nodes, taken = [], [], set(taken_columns)
    if len(root.field) > MAX_COLUMNS:
        raise _Skip(REASON_UNREADABLE)
    for position, proto_field in enumerate(root.field, start=1):
        if proto_field.type == 12:
            name = sanitise_column_name(proto_field.name + "__bytes", taken, position)
            node = "bigint"
        else:
            name = sanitise_column_name(proto_field.name, taken, position)
            node = field_node(proto_field, 1, ("." + full_name,))
        taken.add(name)
        columns.append(name)
        nodes.append(node)
    return columns, nodes


_JSON_SCHEMA_SCALARS = {"integer": "bigint", "number": "double", "string": "string", "boolean": "boolean"}


def _jsonschema_columns(data: bytes, taken_columns: Iterable[str]) -> Tuple[List[str], List[Any]]:
    try:
        document = json.loads(data.decode("utf-8"), parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise _Skip(REASON_UNREADABLE) from None
    counter = _Counter()

    def node_of(schema, level: int):
        counter.add()
        if not isinstance(schema, dict):
            return "string"
        kind = schema.get("type")
        if kind in _JSON_SCHEMA_SCALARS:
            return _JSON_SCHEMA_SCALARS[kind]
        if level > MAX_NESTING_DEPTH:
            return "string"
        if kind == "array":
            return ("array", node_of(schema.get("items"), level + 1))
        if kind == "object":
            return struct_of(schema.get("properties"), level + 1)
        return "string"

    def struct_of(properties, level: int):
        if not isinstance(properties, dict) or not properties:
            return "string"
        if len(properties) > MAX_STRUCT_FIELDS:
            raise _Skip(REASON_UNREADABLE)
        taken, out = set(), []
        for position, (key, value) in enumerate(properties.items(), start=1):
            name = sanitise_column_name(key, taken, position)
            taken.add(name)
            out.append((name, node_of(value, level)))
        return ("struct", tuple(out))

    properties = document.get("properties") if isinstance(document, dict) else None
    if not isinstance(properties, dict):
        return [], []
    if len(properties) > MAX_COLUMNS:
        raise _Skip(REASON_UNREADABLE)
    taken, columns, nodes = set(taken_columns), [], []
    for position, (key, value) in enumerate(properties.items(), start=1):
        name = sanitise_column_name(key, taken, position)
        taken.add(name)
        columns.append(name)
        nodes.append(node_of(value, 1))
    return columns, nodes


@dataclass
class _Topic:
    topic: str
    columns: List[str]
    nodes: List[Any]


def _topic_columns(schema_name: str, encoding: str, data: bytes, deadline: Optional["_Deadline"] = None
                   ) -> Tuple[List[str], List[Any]]:
    taken = set(EXTRACTOR_COLUMNS) | {name for name, _ in ENVELOPE_COLUMNS}
    if len(data) > MCAP_SCHEMA_BYTES_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    if encoding in ("ros2msg", "ros1msg"):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise _Skip(REASON_UNREADABLE) from None
        return _ros_columns(text, schema_name, encoding, taken, deadline)
    if encoding == "protobuf":
        return _protobuf_columns(data, schema_name, taken)
    if encoding == "jsonschema":
        return _jsonschema_columns(data, taken)
    return [], []


class _Topics(list):
    """The topics of one container file. ``dropped`` counts channels left out because their topic cannot be a
    schema ``topics`` entry (empty, over ``MAX_TOPIC_CHARS``, not UTF-8 text)."""

    dropped = 0


def _valid_topic(topic: Any) -> bool:
    if not isinstance(topic, str) or not 0 < len(topic) <= MAX_TOPIC_CHARS:
        return False
    try:
        topic.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _topics_from_definitions(entries: Iterable[Tuple[str, str, str, bytes]], deadline: "_Deadline") -> _Topics:
    """``(topic, schema name, schema encoding, schema data)`` to topic column lists. An entry whose definition
    does not parse keeps the envelope only. A definition shared by many channels is parsed once; the distinct
    definitions of a file are capped in bytes (``MCAP_SCHEMA_TOTAL_LIMIT``) and in time."""
    topics = _Topics()
    cache: Dict[Tuple[str, str, bytes], Tuple[List[str], List[Any]]] = {}
    parsed_bytes = 0
    for topic, schema_name, encoding, data in entries:
        deadline.check()
        if not _valid_topic(topic):
            topics.dropped += 1
            continue
        key = (schema_name, encoding, data)
        cached = cache.get(key)
        if cached is None:
            parsed_bytes += len(data)
            if parsed_bytes > MCAP_SCHEMA_TOTAL_LIMIT:
                raise _Skip(REASON_UNREADABLE)
            try:
                cached = _topic_columns(schema_name, encoding, data, deadline)
            except _Expired:
                raise
            except _Skip:
                cached = ([], [])
            if len(cached[0]) + len(ENVELOPE_COLUMNS) > MAX_COLUMNS:
                raise _Skip(REASON_UNREADABLE)
            cache[key] = cached
        topics.append(_Topic(topic, cached[0], cached[1]))
    return topics


# ---------------------------------------------------------------------------------------------------------------
# MCAP
# ---------------------------------------------------------------------------------------------------------------

MCAP_MAGIC = b"\x89MCAP0\r\n"
_OPCODE_SCHEMA, _OPCODE_CHANNEL = 0x03, 0x04


def _scan_chunk_definitions(chunk, schemas: Dict[int, Any], channels: Dict[int, Any]):
    from mcap.data_stream import ReadDataStream
    from mcap.records import Channel, Schema
    if chunk.uncompressed_size > MCAP_CHUNK_BYTES_LIMIT or len(chunk.data) > MCAP_CHUNK_BYTES_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    if chunk.compression == "":
        data = chunk.data
    elif chunk.compression == "zstd":
        import zstandard
        data = zstandard.ZstdDecompressor().decompress(chunk.data, max_output_size=MCAP_CHUNK_BYTES_LIMIT + 1)
    elif chunk.compression == "lz4":
        import lz4.frame
        decompressor = lz4.frame.LZ4FrameDecompressor()
        data = decompressor.decompress(chunk.data, max_length=MCAP_CHUNK_BYTES_LIMIT + 1)
    else:
        raise _Skip(REASON_UNREADABLE)
    if len(data) > MCAP_CHUNK_BYTES_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    position = 0
    while position + 9 <= len(data):
        opcode, length = struct.unpack_from("<BQ", data, position)
        body = data[position + 9:position + 9 + length]
        if len(body) != length:
            raise _Skip(REASON_TRUNCATED)
        position += 9 + length
        if opcode == _OPCODE_SCHEMA:
            record = Schema.read(ReadDataStream(io.BytesIO(body)))
            schemas[record.id] = record
        elif opcode == _OPCODE_CHANNEL:
            record = Channel.read(ReadDataStream(io.BytesIO(body)))
            channels[record.id] = record
        if len(channels) > MCAP_CHANNEL_LIMIT or len(schemas) > MCAP_CHANNEL_LIMIT:
            raise _Skip(REASON_UNREADABLE)


def _scan_mcap(file: ListedFile, read_range) -> Tuple[Dict[int, Any], Dict[int, Any]]:
    from mcap.records import Channel, Chunk, Schema
    from mcap.stream_reader import StreamReader
    deadline = _Deadline(FILE_SECONDS_LIMIT)
    schemas: Dict[int, Any] = {}
    channels: Dict[int, Any] = {}
    stream = io.BufferedReader(_RangeFile(file, read_range, MCAP_SCAN_BYTES_LIMIT), buffer_size=1 << 16)
    reader = StreamReader(stream, emit_chunks=True, record_size_limit=MCAP_RECORD_LIMIT)
    for record in reader.records:
        deadline.check()
        if isinstance(record, Schema):
            schemas[record.id] = record
        elif isinstance(record, Channel):
            channels[record.id] = record
        elif isinstance(record, Chunk):
            _scan_chunk_definitions(record, schemas, channels)
        if len(channels) > MCAP_CHANNEL_LIMIT or len(schemas) > MCAP_CHANNEL_LIMIT:
            raise _Skip(REASON_UNREADABLE)
    return schemas, channels


def _read_mcap(file: ListedFile, read_range) -> _Topics:
    deadline = _Deadline(FILE_SECONDS_LIMIT)
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    if file.size < 2 * len(MCAP_MAGIC):
        raise _Skip(REASON_TRUNCATED)
    if read_range(file, 0, len(MCAP_MAGIC)) != MCAP_MAGIC:
        raise _Skip(REASON_UNREADABLE)
    if read_range(file, file.size - len(MCAP_MAGIC), file.size) != MCAP_MAGIC:
        raise _Skip(REASON_TRUNCATED)
    from mcap.reader import SeekingReader
    schemas: Dict[int, Any] = {}
    channels: Dict[int, Any] = {}
    try:
        stream = io.BufferedReader(_RangeFile(file, read_range, MCAP_SUMMARY_BYTES_LIMIT), buffer_size=1 << 16)
        summary = SeekingReader(stream, record_size_limit=MCAP_RECORD_LIMIT).get_summary()
        if summary is not None:
            schemas, channels = dict(summary.schemas), dict(summary.channels)
        if len(channels) > MCAP_CHANNEL_LIMIT or len(schemas) > MCAP_CHANNEL_LIMIT:
            raise _Skip(REASON_UNREADABLE)
        if not channels:
            schemas, channels = _scan_mcap(file, read_range)
    except _Skip:
        raise
    except Exception as exc:  # noqa: BLE001 - mcap, zstandard and lz4 raise their own error classes
        raise _Skip(REASON_UNREADABLE) from exc
    entries = []
    for channel in sorted(channels.values(), key=lambda item: (item.id, item.topic)):
        schema = schemas.get(channel.schema_id)
        entries.append((channel.topic, schema.name if schema else "", schema.encoding if schema else "",
                        schema.data if schema else b""))
    return _topics_from_definitions(entries, deadline)


# ---------------------------------------------------------------------------------------------------------------
# ROS 1 bag (version 2.0): the bag header names the index; the connection records there hold the definitions.
# ---------------------------------------------------------------------------------------------------------------

BAG_MAGIC = b"#ROSBAG V2.0\n"


def _bag_fields(buffer: bytes) -> Dict[str, bytes]:
    fields, position = {}, 0
    while position < len(buffer):
        if position + 4 > len(buffer):
            raise _Skip(REASON_UNREADABLE)
        (length,) = struct.unpack_from("<I", buffer, position)
        position += 4
        item = buffer[position:position + length]
        if len(item) != length or b"=" not in item:
            raise _Skip(REASON_UNREADABLE)
        name, value = item.split(b"=", 1)
        fields[name.decode("latin-1")] = value
        position += length
    return fields


def _read_bag(file: ListedFile, read_range) -> _Topics:
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    if file.size < len(BAG_MAGIC) + 9:
        raise _Skip(REASON_TRUNCATED)
    if read_range(file, 0, len(BAG_MAGIC)) != BAG_MAGIC:
        raise _Skip(REASON_UNREADABLE)
    start = len(BAG_MAGIC)
    prefix = read_range(file, start, start + 4)
    if len(prefix) != 4:
        raise _Skip(REASON_TRUNCATED)
    (header_length,) = struct.unpack("<I", prefix)
    if header_length > 4096:
        raise _Skip(REASON_UNREADABLE)
    header = read_range(file, start + 4, start + 4 + header_length)
    fields = _bag_fields(header)
    if fields.get("op") != b"\x03" or "index_pos" not in fields or "conn_count" not in fields:
        raise _Skip(REASON_UNREADABLE)
    index_pos = struct.unpack("<Q", fields["index_pos"])[0]
    connection_count = struct.unpack("<I", fields["conn_count"])[0]
    if index_pos == 0 or index_pos >= file.size:
        raise _Skip(REASON_TRUNCATED)
    if connection_count > MCAP_CHANNEL_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    budget = BAG_INDEX_BYTES_LIMIT
    position, entries, seen = index_pos, [], set()
    deadline = _Deadline(FILE_SECONDS_LIMIT)
    for _ in range(connection_count):
        deadline.check()
        head = read_range(file, position, position + 4)
        if len(head) != 4:
            raise _Skip(REASON_TRUNCATED)
        (length,) = struct.unpack("<I", head)
        if length > budget:
            raise _Skip(REASON_UNREADABLE)
        budget -= length + 8
        record_header = _bag_fields(read_range(file, position + 4, position + 4 + length))
        data_at = position + 4 + length
        size_bytes = read_range(file, data_at, data_at + 4)
        if len(size_bytes) != 4:
            raise _Skip(REASON_TRUNCATED)
        (data_length,) = struct.unpack("<I", size_bytes)
        if data_length > MCAP_SCHEMA_BYTES_LIMIT + 65536 or data_length > budget:
            raise _Skip(REASON_UNREADABLE)
        budget -= data_length
        data = read_range(file, data_at + 4, data_at + 4 + data_length)
        if len(data) != data_length:
            raise _Skip(REASON_TRUNCATED)
        position = data_at + 4 + data_length
        if record_header.get("op") != b"\x07":
            raise _Skip(REASON_UNREADABLE)
        connection = _bag_fields(data)
        topic = record_header.get("topic", b"").decode("utf-8", "replace")
        if topic in seen:
            continue
        seen.add(topic)
        entries.append((topic, connection.get("type", b"").decode("utf-8", "replace"), "ros1msg",
                        connection.get("message_definition", b"")))
    return _topics_from_definitions(entries, deadline)


# ---------------------------------------------------------------------------------------------------------------
# ROS 2 bag stored as SQLite (``.db3``): the topics and message definitions are read from the database file by
# ``catalogRosDb3`` through ranged reads; no message is read.
# ---------------------------------------------------------------------------------------------------------------

DB3_CHUNK_BYTES = 256 * 1024                # read-ahead of the ranged page source
DB3_READ_BYTES_LIMIT = 64 * 1024 * 1024     # bytes read to get the topics and definitions of one file
DB3_ZSTD_SUFFIX = ".db3.zstd"               # a file-compressed ROS 2 bag (rosbag2 --compression-mode file)
DB3_SIDECAR_NAME = "ros2-message-definitions.txt"    # equal to catalogRosDb3.SIDECAR_NAME (a test compares them)
DB3_TEMP_PREFIX = "catalog-db3-"                 # the temporary directory of a decompressed bag
DB3_ZSTD_FILES_LIMIT = 3                    # file-compressed bags read per folder (each is decompressed to disk)
DB3_ZSTD_INPUT_LIMIT = 1024 * 1024 * 1024   # compressed bytes read of one such file
DB3_ZSTD_OUTPUT_LIMIT = 1024 * 1024 * 1024  # bytes it may decompress to (the schema step's /tmp holds 10 GiB)
DB3_ZSTD_SECONDS_LIMIT = 120.0              # wall time spent on one such file


def _db3_skip(error: Exception) -> "_Skip":
    import catalogSqlite
    reason = {catalogSqlite.KIND_EMPTY: REASON_EMPTY_FILE, catalogSqlite.KIND_TRUNCATED: REASON_TRUNCATED,
              catalogSqlite.KIND_UNSUPPORTED: REASON_UNSUPPORTED_VARIANT}.get(getattr(error, "kind", ""),
                                                                              REASON_UNREADABLE)
    return _Skip(reason)


def _read_db3(file: ListedFile, read_range, sidecar: Optional[Any] = None) -> _Topics:
    import catalogRosDb3
    import catalogSqlite
    deadline = _Deadline(FILE_SECONDS_LIMIT)
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    source = catalogSqlite.RangePageSource(lambda start, end: read_range(file, start, end), file.size,
                                           DB3_CHUNK_BYTES, DB3_READ_BYTES_LIMIT)
    try:
        bag = catalogRosDb3.Db3Bag(source, file.size, deadline.check)
        entries = catalogRosDb3.topic_entries(bag, sidecar, deadline.check)
    except catalogSqlite.SqliteError as exc:
        raise _db3_skip(exc) from exc
    return _topics_from_definitions(entries, deadline)


def _read_db3_zstd(file: ListedFile, read_range, sidecar: Optional[Any] = None) -> _Topics:
    """A file-compressed bag: the compressed bytes are streamed through ranged reads into a temporary file under
    the output bound, the table reader reads that file, and the file is removed. The output bound is checked
    before (the frame header's content size and window size) and while the stream is written."""
    import catalogRosDb3
    import catalogSqlite
    import os
    import tempfile
    deadline = _Deadline(DB3_ZSTD_SECONDS_LIMIT)
    if file.size == 0:
        raise _Skip(REASON_EMPTY_FILE)
    raw = io.BufferedReader(_RangeFile(file, read_range, DB3_ZSTD_INPUT_LIMIT), buffer_size=1 << 20)
    # A previous invocation stopped at its time limit may have left its decompressed bag in this /tmp.
    catalogRosDb3.remove_stale_directories(tempfile.gettempdir(), DB3_TEMP_PREFIX)
    with tempfile.TemporaryDirectory(prefix=catalogRosDb3.work_directory_prefix(DB3_TEMP_PREFIX)) as directory:
        path = os.path.join(directory, "bag.db3")
        try:
            written = catalogRosDb3.zstd_to_file(raw, path, DB3_ZSTD_OUTPUT_LIMIT, deadline.check)
            with catalogSqlite.FilePageSource(path) as source:
                bag = catalogRosDb3.Db3Bag(source, written, deadline.check)
                entries = catalogRosDb3.topic_entries(bag, sidecar, deadline.check)
        except catalogSqlite.SqliteError as exc:
            raise _db3_skip(exc) from exc
    return _topics_from_definitions(entries, deadline)


# ---------------------------------------------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------------------------------------------

def _sample_order(files: Sequence[ListedFile]) -> List[ListedFile]:
    """A deterministic order that does not favour the first names: the SHA-1 of key and version, then the key."""
    return sorted(files, key=lambda item: (hashlib.sha1(  # nosec B324 - an ordering key, not a secret
        (item.relative_key + "\0" + item.version_id).encode("utf-8", "replace")).hexdigest(), item.relative_key))


def _is_compressed_db3(relative_key: str) -> bool:
    return relative_key.lower().endswith(DB3_ZSTD_SUFFIX)


def _extension(relative_key: str) -> str:
    """The extension a glob names: the last one, or ``.db3.zstd`` for a file-compressed ROS 2 bag."""
    if _is_compressed_db3(relative_key):
        return relative_key[-len(DB3_ZSTD_SUFFIX):]
    return "." + relative_key.rsplit(".", 1)[-1]


def _kind(relative_key: str) -> Optional[str]:
    name = relative_key.rsplit("/", 1)[-1]
    if _is_compressed_db3(name) and len(name) > len(DB3_ZSTD_SUFFIX):
        return "db3"
    dot = name.rfind(".")
    if dot <= 0:
        return None
    return _EXTENSION_KINDS.get(name[dot:].lower())


def _folder_of(relative_key: str) -> str:
    """``a/b/`` for ``/a/b/x.csv``; ``""`` for a file at the asset root."""
    body = relative_key[1:]
    cut = body.rfind("/")
    return body[:cut + 1] if cut >= 0 else ""


def _parent_of(folder: str) -> str:
    cut = folder[:-1].rfind("/")
    return folder[:cut + 1] if cut >= 0 else ""


def _globs(folder: str, files: Sequence[ListedFile], kind: str) -> List[str]:
    extensions = sorted({_extension(f.relative_key) for f in files})
    return [_escape_glob(folder) + "*" + extension for extension in extensions]


class _SkipLog:
    """The skipped files of a run. At most ``MAX_SKIPPED_ENTRIES`` entries are kept; later ones are counted per
    reason and reported as ``{"moreSkipped": n, "reason": reason}``."""

    def __init__(self):
        self.entries: List[Dict[str, str]] = []
        self.more: Dict[str, int] = {}
        self.total = 0

    def add(self, relative_key: str, reason: str):
        self.total += 1
        if len(self.entries) < MAX_SKIPPED_ENTRIES:
            self.entries.append({"relativeFileKey": relative_key, "reason": reason})
        else:
            self.more[reason] = self.more.get(reason, 0) + 1

    def add_dropped_table(self, reason: str):
        """One count for a derived table that was left out: its files are still read through the topic's own
        table, so no file is listed as skipped."""
        self.total += 1
        self.more[reason] = self.more.get(reason, 0) + 1

    def as_list(self) -> List[Dict[str, Any]]:
        listed: List[Dict[str, Any]] = sorted(self.entries, key=lambda entry: (entry["relativeFileKey"],
                                                                                entry["reason"]))
        listed.extend({"moreSkipped": count, "reason": reason} for reason, count in sorted(self.more.items()))
        return listed


class _Readers:
    """The caller's two readers, wrapped. An exception from a reader is not file content: it is recorded and raised
    as ``InferenceReadError``, and ``guard`` raises it even when a library between the reader and the parser
    (pyarrow, mcap) turned it into its own error or a skip."""

    def __init__(self, read_range: Callable[..., bytes], read_object: Callable[..., bytes]):
        self._read_range = read_range
        self._read_object = read_object
        self.error: Optional[InferenceReadError] = None

    def _call(self, function, *arguments):
        try:
            return function(*arguments)
        except InferenceReadError as exc:
            self.error = exc
            raise
        except Exception as exc:  # noqa: BLE001 - whatever the transport raises
            error = InferenceReadError("a read of the asset failed")
            self.error = error
            raise error from exc

    def range(self, listed, start, end):
        return self._call(self._read_range, listed, start, end)

    def object(self, listed, limit):
        return self._call(self._read_object, listed, limit)

    def guard(self, read: Callable[..., Any], *arguments):
        """Run one parser step. A ``_Skip`` passes through; a failed read raises ``InferenceReadError``; any other
        error (``ValueError``, ``OverflowError``, ``RecursionError``, ``MemoryError``, a library's class) is a data
        condition and makes the file ``unreadableFile``."""
        self.error = None
        try:
            result = read(*arguments)
        except InferenceReadError:
            raise
        except _Skip:
            if self.error is not None:
                raise self.error
            raise
        except Exception as exc:  # noqa: BLE001 - untrusted bytes: no parser bug may stop the run
            if self.error is not None:
                raise self.error from exc
            raise _Skip(REASON_UNREADABLE) from exc
        if self.error is not None:
            raise self.error
        return result


@dataclass
class _Candidate:
    table: Dict[str, Any]
    in_place_ok: bool


def _csv_table(folder: str, kind_files: List[ListedFile], readers: _Readers, deadline: Callable[[], None],
               skipped: _SkipLog) -> Optional[_Candidate]:
    sample = _sample_order(kind_files)[:TEXT_SAMPLE_FILES]
    merged: Dict[str, _CsvStats] = {}
    order: List[str] = []
    headers = set()
    extract_only = False
    read_any = False
    for item in sample:
        deadline()
        try:
            result = readers.guard(_read_csv, item, readers.object)
        except _Skip as skip:
            skipped.add(item.relative_key, skip.reason)
            if skip.reason == REASON_CSV_RAGGED:
                extract_only = True
            continue
        read_any = True
        extract_only = extract_only or result.line_breaks
        headers.add(tuple(result.names))
        for name, stats in zip(result.names, result.csv_stats):
            if name in merged:
                merged[name].merge(stats)
            else:
                merged[name] = stats
                order.append(name)
    if not read_any:
        return None
    if len(order) > MAX_COLUMNS:
        for item in sample:
            skipped.add(item.relative_key, REASON_UNREADABLE)
        return None
    columns = [{"name": name, "type": _csv_type(name, merged[name])} for name in order]
    # Files outside the sample are not read: a different header there is not seen, which is the sampled-inference
    # contract. A sampled difference in column names or order makes the table extract.
    in_place = not extract_only and len(headers) == 1
    table = {"name": "", "source": "extract", "format": "csv", "location": folder, "match": [], "columns": columns}
    return _Candidate(table, in_place)


def _jsonl_table(folder: str, kind_files: List[ListedFile], readers: _Readers, deadline: Callable[[], None],
                 skipped: _SkipLog) -> Optional[_Candidate]:
    sample = _sample_order(kind_files)[:TEXT_SAMPLE_FILES]
    merger = _Merger()
    nodes: Dict[str, Any] = {}
    order: List[str] = []
    exact, read_any = True, False
    for item in sample:
        deadline()
        try:
            result = readers.guard(_read_jsonl, item, readers.object)
        except _Skip as skip:
            skipped.add(item.relative_key, skip.reason)
            exact = False  # a sampled file Athena could not read makes the folder extract (as for Parquet)
            continue
        read_any = True
        exact = exact and result.exact
        for name, node in zip(result.names, result.nodes):
            if name in nodes:
                nodes[name] = merger.merge(nodes[name], node)
            else:
                nodes[name] = node
                order.append(name)
    if not read_any:
        return None
    if len(order) > MAX_COLUMNS:
        for item in sample:
            skipped.add(item.relative_key, REASON_UNREADABLE)
        return None
    columns = [{"name": name, "type": _valid_type_text(render_type(nodes[name]))} for name in order]
    table = {"name": "", "source": "extract", "format": "jsonl", "location": folder, "match": [],
             "columns": columns}
    return _Candidate(table, exact and not merger.conflict)


def _parquet_table(folder: str, kind_files: List[ListedFile], readers: _Readers, deadline: Callable[[], None],
                   skipped: _SkipLog) -> Optional[_Candidate]:
    sample = _sample_order(kind_files)[:PARQUET_FOOTER_LIMIT]
    merger = _Merger()
    nodes: Dict[str, Any] = {}
    order: List[str] = []
    # An inPlace Parquet table is read file by file by Athena, and one file that does not read fails every query of
    # the table (HIVE_BAD_DATA). So the folder is inPlace only when every file's footer was read and
    # fits: a skipped file, or a folder above the footer bound (some files never read), makes the table extract.
    exact, read_any = len(kind_files) <= PARQUET_FOOTER_LIMIT, False
    for item in sample:
        deadline()
        try:
            result = readers.guard(_read_parquet, item, readers.range)
        except _Skip as skip:
            skipped.add(item.relative_key, skip.reason)
            exact = False
            continue
        read_any = True
        exact = exact and result.exact
        for name, node in zip(result.names, result.nodes):
            if name in nodes:
                nodes[name] = merger.merge(nodes[name], node)
            else:
                if len(order) >= MAX_COLUMNS:
                    skipped.add(item.relative_key, REASON_UNREADABLE)
                    break
                nodes[name] = node
                order.append(name)
    if not read_any:
        return None
    columns = [{"name": name, "type": _valid_type_text(render_type(nodes[name]))} for name in order]
    table = {"name": "", "source": "extract", "format": "parquet", "location": folder, "match": [],
             "columns": columns}
    return _Candidate(table, exact and not merger.conflict)


def _sidecar_for(folder: str, sidecars: Dict[str, ListedFile], readers: _Readers):
    """The parsed sidecar definitions of a folder (``ros2-message-definitions.txt``), or None when it has none. The
    text is untrusted: read within its byte bound and parsed by ``catalogRosDb3.parse_sidecar``."""
    import catalogRosDb3
    listed = sidecars.get("/" + folder + catalogRosDb3.SIDECAR_NAME)
    if listed is None or listed.size == 0 or listed.size > catalogRosDb3.SIDECAR_BYTES_LIMIT:
        return None
    return catalogRosDb3.parse_sidecar(readers.object(listed, catalogRosDb3.SIDECAR_BYTES_LIMIT + 1))


def _container_tables(kind: str, folder: str, kind_files: List[ListedFile], readers: _Readers,
                      deadline: Callable[[], None], skipped: _SkipLog, limit: int,
                      sidecars: Optional[Dict[str, ListedFile]] = None
                      ) -> Tuple[List[Tuple[str, _Candidate]], bool, List[str]]:
    """One candidate per topic, in order of first appearance across the folder's (sampled) files, at most
    ``limit`` of them. The second value is True when a topic beyond the limit was seen (it is only counted). The
    third lists the topics whose ``transforms`` column is a list of transforms (``catalogTransforms``): the
    caller adds their derived tables after every other table, so adding them never renames a table."""
    sample = sorted(kind_files, key=lambda item: item.relative_key)[:MCAP_FILE_LIMIT]
    order: List[str] = []
    merged: Dict[str, Dict[str, Any]] = {}
    merger = _Merger()
    beyond = False
    sidecar = _sidecar_for(folder, sidecars or {}, readers) if kind == "db3" else None
    compressed_read = 0
    for item in sample:
        deadline()
        try:
            if kind == "db3" and _is_compressed_db3(item.relative_key):
                if compressed_read >= DB3_ZSTD_FILES_LIMIT:
                    continue            # the folder's other compressed files are matched by the glob, not read
                compressed_read += 1
                topics = readers.guard(_read_db3_zstd, item, readers.range, sidecar)
            elif kind == "db3":
                topics = readers.guard(_read_db3, item, readers.range, sidecar)
            else:
                topics = readers.guard({"mcap": _read_mcap, "bag": _read_bag}[kind], item, readers.range)
        except _Skip as skip:
            skipped.add(item.relative_key, skip.reason)
            continue
        if topics.dropped:
            skipped.add(item.relative_key, REASON_UNREADABLE)
        for topic in topics:
            if topic.topic not in merged:
                if len(order) >= limit:
                    beyond = True
                    continue
                order.append(topic.topic)
                merged[topic.topic] = {}
            fields = merged[topic.topic]
            for name, node in zip(topic.columns, topic.nodes):
                fields[name] = merger.merge(fields[name], node) if name in fields else node
    result = []
    for topic in order:
        fields = merged[topic]
        columns = [{"name": name, "type": _valid_type_text(render_type(node))} for name, node in fields.items()]
        columns.extend({"name": name, "type": type_text} for name, type_text in ENVELOPE_COLUMNS)
        table = {"name": "", "source": "extract", "format": kind, "location": folder, "match": [],
                 "columns": columns, "topics": [topic], "timeColumn": CONTAINER_TIME_COLUMN, "timeUnit": "ns"}
        if kind == "db3" and sidecar:
            # The extractor reads the sidecar only when it is the file inference saw (it compares this digest).
            table["definitionsSha256"] = sidecar.digest
        result.append((topic, _Candidate(table, False)))
    transform_topics = [topic for topic in order
                        if catalogTransforms.is_transform_list(merged[topic].get(catalogTransforms.TRANSFORMS_COLUMN))]
    return result, beyond, transform_topics


def _overlaps(first: Dict[str, Any], second: Dict[str, Any]) -> bool:
    return first["location"].startswith(second["location"]) or second["location"].startswith(first["location"])


def _first_owner(tables: Sequence[Dict[str, Any]], relative_key: str) -> Optional[Dict[str, Any]]:
    """The first table (declaration order) whose ``match`` fits ``relative_key``, for a document this module built:
    every inferred glob starts with its table's escaped location, so a table whose location is not a prefix of the
    key cannot match. At most ``MAX_TABLES`` prefix tests per key, whatever the folder depth. Equal to
    ``match_table`` on such a document."""
    candidate = relative_key[1:]
    for table in tables:
        if candidate.startswith(table["location"]) and any(
                fnmatch.fnmatchcase(candidate, pattern) for pattern in table["match"]):
            return table
    return None


def _valid_alone(table: Dict[str, Any]) -> bool:
    try:
        parse_catalog_schema(serialise_schema({"schemaVersion": 1, "tables": [table]}))
        return True
    except CatalogSchemaInvalid:
        return False


def infer_schema(files: Sequence[ListedFile], read_range: Callable[..., bytes],
                 read_object: Callable[..., bytes], base_document: Optional[Dict[str, Any]] = None
                 ) -> InferenceResult:
    """Infer a ``schema.json`` v1 document for the files of one asset (every key under the asset root outside
    ``.vams-catalog/``, folder markers dropped). Returns the document, the files no table matches and the files
    skipped with a reason. Raises ``InferenceLimitExceeded`` when the time budget of the whole inference is spent.

    Every data condition ends as a skip with a reason, never as an exception: a parse error of a file is
    ``unreadableFile`` for that file, a table that would not validate is dropped with its files reported, names a
    schema would refuse (reserved extractor columns, over-long globs, topics) are renamed or skipped, and tables
    stop being added when the serialised document would pass ``DOCUMENT_BYTES_BUDGET`` (the files of the tables
    left out are reported with ``documentTooLarge``). A failed read is not a data condition: the error the
    caller's readers raise comes out as ``InferenceReadError`` and fails the run. A document that still fails
    validation raises ``InferenceDocumentInvalid``, which is a defect. Write ``validated_schema_bytes(document)``,
    not another serialisation.

    ``base_document`` (a single-file run) is the document in force. Its tables are carried over unchanged, count
    against ``MAX_TABLES`` and the size budget, and reserve their names, so the files given here add tables and never
    change or drop one: a caller passes only the files that no base table matches."""
    started = _clock()
    readers = _Readers(read_range, read_object)

    def total_deadline():
        if _clock() - started > TOTAL_SECONDS_LIMIT:
            raise InferenceLimitExceeded("the inference time budget is spent")

    skipped = _SkipLog()
    empty_segment_keys: List[str] = []
    usable: List[ListedFile] = []
    all_keys: List[str] = []          # every listed data key, empty-segment ones included (exclusivity input)
    glob_fits: Dict[str, bool] = {}
    listing = sorted((f for f in files if not f.relative_key.endswith("/")), key=lambda f: f.relative_key)
    for count, item in enumerate(listing):
        if count % 5000 == 0:
            total_deadline()
        key = item.relative_key
        try:
            key.encode("utf-8")
        except UnicodeEncodeError:
            skipped.add(key.encode("utf-8", "replace").decode("utf-8"), REASON_UNREADABLE)
            continue
        if key.startswith("/.vams-catalog/"):
            continue
        all_keys.append(key)
        if has_empty_segment(key):
            skipped.add(key, EMPTY_SEGMENT_REASON)
            empty_segment_keys.append(key)
            continue
        usable.append(item)

    sidecars = {item.relative_key: item for item in usable if item.relative_key.endswith("/" + DB3_SIDECAR_NAME)}
    groups: Dict[Tuple[str, str], List[ListedFile]] = {}
    for count, item in enumerate(usable):
        if count % 5000 == 0:
            total_deadline()
        kind, folder = _kind(item.relative_key), _folder_of(item.relative_key)
        if kind is None or folder == "":
            continue
        fits = glob_fits.get(folder)
        if fits is None:
            fits = glob_fits[folder] = (len(folder) <= LOCATION_LIMIT
                                        and len(_escape_glob(folder)) + 9 <= GLOB_LIMIT
                                        and not _CONTROL.search(folder)
                                        and folder.count("/") <= FOLDER_DEPTH_LIMIT
                                        and not any(part in (".", "..") for part in folder[:-1].split("/")))
        if not fits or _CONTROL.search(item.relative_key):
            skipped.add(item.relative_key, REASON_UNREADABLE)
            continue
        groups.setdefault((folder, kind), []).append(item)

    tables: List[Dict[str, Any]] = [copy.deepcopy(table) for table in (base_document or {}).get("tables", [])]
    in_place_ok: List[bool] = [False] * len(tables)
    table_files: List[List[ListedFile]] = [[] for _ in tables]
    taken: set = {table["name"] for table in tables}

    def name_for(raw: str) -> str:
        name = sanitise_table_name(raw, taken)
        taken.add(name)
        return name

    ordered = sorted(groups, key=lambda key: (-key[0].count("/"), key[0], key[1]))
    document_full = False
    transform_tables: List[Dict[str, Any]] = []
    derived_pending: List[Tuple[Dict[str, Any], List[ListedFile]]] = []
    for folder, kind in ordered:
        group = groups[(folder, kind)]
        total_deadline()
        if len(tables) >= MAX_TABLES or document_full:
            reason = REASON_TABLE_LIMIT if len(tables) >= MAX_TABLES else REASON_DOCUMENT_TOO_LARGE
            for item in group:        # the document is full: the rest are counted, not read
                skipped.add(item.relative_key, reason)
            continue
        last_segment = folder[:-1].rsplit("/", 1)[-1]
        beyond = False
        try:
            if kind in ("mcap", "bag", "db3"):
                candidates, beyond, transform_topics = _container_tables(
                    kind, folder, group, readers, total_deadline, skipped, MAX_TABLES - len(tables), sidecars)
                named = [(name_for(topic), candidate) for topic, candidate in candidates]
                for topic, candidate in candidates:
                    if topic in transform_topics:
                        transform_tables.append(candidate.table)
            else:
                build = {"parquet": _parquet_table, "csv": _csv_table, "jsonl": _jsonl_table}[kind]
                candidate = build(folder, group, readers, total_deadline, skipped)
                named = [(name_for(last_segment), candidate)] if candidate is not None else []
        except (InferenceReadError, InferenceLimitExceeded):
            raise
        except Exception:  # noqa: BLE001 - building a table from what was read is not allowed to stop the run
            for item in group:
                skipped.add(item.relative_key, REASON_UNREADABLE)
            continue
        if beyond:
            for item in group:
                skipped.add(item.relative_key, REASON_TABLE_LIMIT)
        for name, candidate in named:
            candidate.table["name"] = name
            candidate.table["match"] = _globs(folder, group, kind)[:MATCH_LIMIT]
            if len(serialise_schema({"schemaVersion": 1, "tables": tables + [candidate.table]})) > DOCUMENT_BYTES_BUDGET:
                # Over the budget. A table that fits alone means the document is full (later tables are not read);
                # one that never fits alone is left out and the next folder is tried.
                if len(serialise_schema({"schemaVersion": 1, "tables": [candidate.table]})) <= DOCUMENT_BYTES_BUDGET:
                    document_full = True
                for item in group:
                    skipped.add(item.relative_key, REASON_DOCUMENT_TOO_LARGE)
                if document_full:
                    break
                continue
            tables.append(candidate.table)
            in_place_ok.append(candidate.in_place_ok)
            table_files.append(group)
            if any(candidate.table is pending for pending in transform_tables):
                derived_pending.append((candidate.table, group))

    # The derived transforms table of each transform topic, after every other table (so a new one never takes
    # the name of a table an earlier run registered), while the table limit and the document budget allow.
    for topic_table, group in derived_pending:
        total_deadline()
        derived = catalogTransforms.derived_table(topic_table)
        reason = None
        if len(tables) >= MAX_TABLES:
            reason = REASON_TABLE_LIMIT
        else:
            derived["name"] = sanitise_table_name(
                catalogTransforms.raw_table_name(topic_table["name"], TABLE_NAME_LIMIT), taken)
            if len(serialise_schema({"schemaVersion": 1, "tables": tables + [derived]})) > DOCUMENT_BYTES_BUDGET:
                reason = REASON_DOCUMENT_TOO_LARGE
        if reason is not None:
            skipped.add_dropped_table(reason)   # the topic's files stay catalogued through its own table
            continue
        taken.add(derived["name"])
        tables.append(derived)
        in_place_ok.append(False)
        table_files.append(group)

    # A table the schema would refuse is dropped with its files reported (never an exception).
    kept = []
    for table, eligible, group in zip(tables, in_place_ok, table_files):
        if _valid_alone(table):
            kept.append((table, eligible))
        else:
            for item in group:
                skipped.add(item.relative_key, REASON_UNREADABLE)
    tables = [table for table, _ in kept]
    in_place_ok = [eligible for _, eligible in kept]

    for table, eligible in zip(tables, in_place_ok):
        if not eligible or table["format"] not in ("parquet", "csv", "jsonl"):
            continue
        prefix = "/" + table["location"]
        below = []
        position = bisect.bisect_left(all_keys, prefix)
        while position < len(all_keys) and all_keys[position].startswith(prefix):
            below.append(all_keys[position])
            position += 1
            if len(below) % 5000 == 0:
                total_deadline()
        if check_exclusive(dict(table, source="inPlace"), below) is None:
            table["source"] = "inPlace"
    # An inPlace Location is read recursively by Athena, so it overlaps no other table's Location: a
    # table that would is extracted instead.
    for table in tables:
        if table["source"] == "inPlace" and any(other is not table and _overlaps(table, other) for other in tables):
            table["source"] = "extract"
    for table in tables:
        if table["source"] == "inPlace" and ".vams-catalog" in table["location"][:-1].split("/"):
            table["source"] = "extract"

    document: Dict[str, Any] = {"schemaVersion": 1, "tables": tables}
    try:
        validated_schema_bytes(document)
    except InferenceDocumentInvalid:
        for table in tables:
            table["source"] = "extract"
        validated_schema_bytes(document)

    unmatched = []
    for count, item in enumerate(usable):
        if count % 5000 == 0:
            total_deadline()
        if _first_owner(tables, item.relative_key) is None:
            unmatched.append(item.relative_key)
    unmatched.extend(empty_segment_keys)
    unmatched = sorted(set(unmatched))
    return InferenceResult(document=document, unmatched_files=unmatched[:MAX_UNMATCHED_ENTRIES],
                           skipped=skipped.as_list(), skipped_total=skipped.total, unmatched_total=len(unmatched))
