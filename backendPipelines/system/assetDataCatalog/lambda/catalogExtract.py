# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Extraction of one plan item (spec 7.3 ``ExtractFileTask`` / ``FargateExtractJob``, 7.4, 5.4, 4.4; AD-10).

``extract_item`` reads the pinned version of one source file, decodes it against the run's table declarations and
writes ``catalog/tables/{table}/{runKey}/part-{sourceKey}-{nnnnn}.parquet`` (Snappy, row groups at most
``ROW_GROUP_MAX_BYTES``, parts at most ``PART_MAX_BYTES``) as direct stamped writes. It returns the item's
``ItemResult``: its status, its ``FILE#`` row values, its ``file_index`` row and every object it wrote.

The source file is untrusted. It is streamed to the work directory and refused above ``limits.max_file_bytes``;
every reader is bounded by the named constants below and by ``limits.seconds``; nothing in a file is evaluated;
and no text from a file becomes an S3 key, a Glue name or a log format string (part keys are built from
``dataCatalogKeys.source_key`` and the declared table names, which the schema validator checked). Parts are
written to the work directory first and uploaded only when the whole file decoded, so a file that is skipped part
way writes nothing.

Outcomes:

* ``ok``: the parts of every table the file feeds were written (none for a file with no rows).
* ``skipped`` with a reason: a condition of the data (``emptyFile``, ``csvRaggedRows``, ``csvNoHeader``,
  ``truncatedContainer``, ``unreadableFile``, ``fileTooLargeForLambda``, ``sourceVersionMissing``). The file still
  gets its ``fileRow`` and ``fileIndexRow``, so it is catalogued with no rows and listed in the report.
* ``failed`` with a reason: ``schemaIncompatible`` (an ``inPlaceCheck`` mismatch) or ``extractTimeout`` (the item
  reached ``limits.seconds``).

A transient read error (throttling, a timeout, a 5xx answer) is never a skip: ``ExtractReadError`` is raised, the
step's retrier and then its Catch take it (``extractError``), and the file is planned again by the next run.
"""

import base64
import bz2
import csv
import datetime as dt
import decimal
import hashlib
import io
import json
import os
import re
import struct
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pyarrow as pa
import pyarrow.parquet as pq
from botocore.exceptions import ClientError

import catalogLayout
import dataCatalogKeys
from catalogConstants import (ITEM_STATUS_FAILED, ITEM_STATUS_OK, ITEM_STATUS_SKIPPED, REASON_EXTRACT_TIMEOUT,
                              REASON_FILE_TOO_LARGE_FOR_LAMBDA, REASON_SCHEMA_INCOMPATIBLE,
                              REASON_SOURCE_VERSION_MISSING)
from catalogInference import (MCAP_CHANNEL_LIMIT, MCAP_CHUNK_BYTES_LIMIT, MCAP_MAGIC, MCAP_RECORD_LIMIT,
                              BAG_MAGIC, PARQUET_THRIFT_CONTAINER_LIMIT, PARQUET_THRIFT_STRING_LIMIT,
                              REASON_CSV_NO_HEADER, REASON_CSV_RAGGED, REASON_EMPTY_FILE, REASON_TRUNCATED,
                              REASON_UNREADABLE, sanitise_column_name)
from catalogMessages import ChannelDecoder, MessageDecodeError
from catalogSchema import EXTRACTOR_COLUMNS
from catalogWrites import WriteRecord, copy_stamped_object, put_stamped_object  # noqa: F401 - copy for reuse
from dataCatalogGlueTypes import HiveType, parse_hive_type

# ---------------------------------------------------------------------------------------------------------------
# Bounds. Every one is a named constant with a boundary test.
# ---------------------------------------------------------------------------------------------------------------
ROW_GROUP_MAX_BYTES = 33554432          # 32 MiB, AD-10
PART_MAX_BYTES = 134217728              # 128 MiB, AD-10
ROWS_PER_BATCH = 65536                  # rows held in memory before they are converted to Arrow
DOWNLOAD_CHUNK_BYTES = 8 * 1024 * 1024  # one read of the source body
LAMBDA_MAX_FILE_BYTES = 8192 * 1024 * 1024   # the most a Lambda item downloads (spec 7.3; 10,240 MB of storage)
# The Lambda extractor's own deadline, below its 900 s function timeout so the item ends with its own result.
LAMBDA_ITEM_SECONDS = 840.0
# The Fargate extractor's deadline: the job attempt is 6,300 s; 300 s are left for the start and the uploads.
FARGATE_ITEM_SECONDS = 6000.0
FARGATE_MAX_FILE_BYTES = 64 * 1024 * 1024 * 1024
CSV_FIELD_BYTES_LIMIT = 1048576         # one CSV field
JSONL_LINE_BYTES_LIMIT = 8 * 1024 * 1024    # one JSON Lines line
MESSAGE_BYTES_LIMIT = MCAP_RECORD_LIMIT     # one MCAP or bag message
BAG_RECORD_HEADER_LIMIT = 1024 * 1024       # one bag record header
BAG_CHUNK_BYTES_LIMIT = MCAP_CHUNK_BYTES_LIMIT
STRING_VALUE_BYTES_LIMIT = 16 * 1024 * 1024    # one string cell; a longer value is stored null
REUSE_PART_ROWS = ROWS_PER_BATCH
CHECK_EVERY_ROWS = 1024                 # the deadline is checked this often
NESTED_BYTES_LIMIT = 65536              # a nested byte sequence stored as numbers (OI-A05's 64 KiB)
# Buffered source bytes (message payloads) that flush a batch, so large messages cannot fill memory.
BUFFER_BYTES_LIMIT = ROW_GROUP_MAX_BYTES

FILE_FORMATS = {".parquet": "parquet", ".csv": "csv", ".jsonl": "jsonl", ".ndjson": "jsonl", ".mcap": "mcap",
                ".bag": "bag"}
CONTAINER_FORMATS = ("mcap", "bag")
EXTRACTOR_COLUMN_TYPES = (("relative_key", "string"), ("version_id", "string"), ("log_time_ns", "bigint"),
                          ("publish_time_ns", "bigint"), ("sequence", "bigint"))
assert tuple(name for name, _ in EXTRACTOR_COLUMN_TYPES) == EXTRACTOR_COLUMNS
TIME_UNIT_NS = {"ns": 1, "us": 1000, "ms": 1000000, "s": 1000000000}
_INTEGER = re.compile(r"^[+-]?[0-9]{1,20}$")
_RANGES = {"tinyint": (-2 ** 7, 2 ** 7 - 1), "smallint": (-2 ** 15, 2 ** 15 - 1), "int": (-2 ** 31, 2 ** 31 - 1),
           "bigint": (-2 ** 63, 2 ** 63 - 1)}
_EPOCH = dt.datetime(1970, 1, 1)


class ExtractReadError(Exception):
    """A read of the source or of a reuse part failed for a reason that is not the data (throttling, a timeout, a
    5xx answer). The step fails and may be retried; the file is never reported as unreadable."""


class _Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _Timeout(Exception):
    pass


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int = LAMBDA_MAX_FILE_BYTES
    row_group_bytes: int = ROW_GROUP_MAX_BYTES
    part_bytes: int = PART_MAX_BYTES
    seconds: float = LAMBDA_ITEM_SECONDS
    rows_per_batch: int = ROWS_PER_BATCH


LAMBDA_LIMITS = Limits()
FARGATE_LIMITS = Limits(max_file_bytes=FARGATE_MAX_FILE_BYTES, seconds=FARGATE_ITEM_SECONDS)

_clock: Callable[[], float] = time.monotonic


class _Deadline:
    def __init__(self, seconds: float):
        self.end = _clock() + seconds

    def check(self):
        if _clock() > self.end:
            raise _Timeout()


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


_MISSING = ("NoSuchKey", "NoSuchVersion", "404", "NotFound")


# ---------------------------------------------------------------------------------------------------------------
# Types: a declared Hive type to an Arrow type and a value converter. A value that does not convert is null.
# ---------------------------------------------------------------------------------------------------------------

def arrow_type(hive: HiveType) -> pa.DataType:
    kind = hive.kind
    simple = {"boolean": pa.bool_(), "tinyint": pa.int8(), "smallint": pa.int16(), "int": pa.int32(),
              "bigint": pa.int64(), "float": pa.float32(), "double": pa.float64(), "string": pa.string(),
              "binary": pa.binary(), "date": pa.date32(), "timestamp": pa.timestamp("ms")}
    if kind in simple:
        return simple[kind]
    if kind == "decimal":
        return pa.decimal128(hive.params[0], hive.params[1])
    if kind == "array":
        return pa.list_(arrow_type(hive.children[0]))
    if kind == "map":
        return pa.map_(arrow_type(hive.children[0]), arrow_type(hive.children[1]))
    return pa.struct([pa.field(name, arrow_type(child)) for name, child in zip(hive.field_names, hive.children)])


def _to_int(value: Any, kind: str) -> Optional[int]:
    if isinstance(value, bool):
        number = int(value)
    elif isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or not value.is_integer():
            return None
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not _INTEGER.match(text):
            return None
        number = int(text)
    else:
        return None
    low, high = _RANGES[kind]
    return number if low <= number <= high else None


def _to_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except OverflowError:
            return None
    if isinstance(value, str) and len(value) <= 64:
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _to_string(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (bytes, bytearray)):
        text = base64.b64encode(bytes(value)).decode("ascii")
    elif isinstance(value, (dict, list, tuple)):
        try:
            text = json.dumps(value, default=_json_default, separators=(",", ":"))
        except (ValueError, TypeError, RecursionError):
            return None
    else:
        text = str(value)
    return text if len(text) <= STRING_VALUE_BYTES_LIMIT else None


def _json_default(value: Any):
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    raise TypeError("not serialisable")


def _to_timestamp(value: Any) -> Optional[dt.datetime]:
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else value.astimezone(dt.timezone.utc).replace(
            tzinfo=None)
    number = _to_int(value, "bigint") if not isinstance(value, str) or _INTEGER.match(value.strip()) else None
    if number is not None:
        try:
            return _EPOCH + dt.timedelta(milliseconds=number)
        except OverflowError:
            return None
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return _to_timestamp(parsed)
    return None


def _to_date(value: Any) -> Optional[dt.date]:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    number = _to_int(value, "int") if not isinstance(value, str) or _INTEGER.match(value.strip()) else None
    if number is not None:
        try:
            return dt.date(1970, 1, 1) + dt.timedelta(days=number)
        except OverflowError:
            return None
    if isinstance(value, str) and len(value) <= 32:
        try:
            return dt.date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _to_decimal(value: Any, precision: int, scale: int) -> Optional[decimal.Decimal]:
    if isinstance(value, bool) or value is None:
        return None
    text = value if isinstance(value, str) else repr(value) if isinstance(value, float) else str(value)
    if len(text) > 80:
        return None
    try:
        number = decimal.Decimal(text.strip()).quantize(decimal.Decimal(1).scaleb(-scale))
    except (decimal.InvalidOperation, ValueError):
        return None
    if not number.is_finite() or len(number.as_tuple().digits) > precision:
        return None
    return number


def converter(hive: HiveType) -> Callable[[Any], Any]:
    """A function from a decoded value to a value of the Arrow type of ``hive``, or ``None``."""
    kind = hive.kind
    if kind in _RANGES:
        return lambda value: _to_int(value, kind)
    if kind in ("float", "double"):
        return _to_float
    if kind == "boolean":
        def to_bool(value):
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.strip().lower() in ("true", "false"):
                return value.strip().lower() == "true"
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            return None
        return to_bool
    if kind == "string":
        return _to_string
    if kind == "binary":
        def to_binary(value):
            if isinstance(value, (bytes, bytearray)):
                return bytes(value)
            if isinstance(value, str):
                return value.encode("utf-8")
            return None
        return to_binary
    if kind == "date":
        return _to_date
    if kind == "timestamp":
        return _to_timestamp
    if kind == "decimal":
        precision, scale = hive.params
        return lambda value: _to_decimal(value, precision, scale)
    if kind == "array":
        element = converter(hive.children[0])

        def to_list(value):
            if isinstance(value, (bytes, bytearray)):
                # A byte sequence nested in a message is stored as numbers only up to the bytes-field bound;
                # a longer one (an image, a point cloud) is null, as a top-level one is stored as its length.
                if len(value) > NESTED_BYTES_LIMIT:
                    return None
                value = list(value)
            if not isinstance(value, (list, tuple)):
                return None
            return [element(item) for item in value]
        return to_list
    if kind == "map":
        key_of, value_of = converter(hive.children[0]), converter(hive.children[1])

        def to_map(value):
            if not isinstance(value, dict):
                return None
            pairs = [(key_of(k), value_of(v)) for k, v in value.items()]
            return [(k, v) for k, v in pairs if k is not None]
        return to_map
    names = hive.field_names
    children = [converter(child) for child in hive.children]

    def to_struct(value):
        if isinstance(value, (list, tuple)) and len(value) == len(names):
            return {name: child(item) for name, child, item in zip(names, children, value)}
        if not isinstance(value, dict):
            return None
        renamed = _sanitised(value)
        return {name: child(renamed.get(name)) for name, child in zip(names, children)}
    return to_struct


def _sanitised(value: Dict[Any, Any]) -> Dict[str, Any]:
    """A decoded struct's keys renamed as inference names a struct's fields (in order, collisions suffixed)."""
    taken: set = set()
    out: Dict[str, Any] = {}
    for position, (key, item) in enumerate(value.items(), start=1):
        name = sanitise_column_name(str(key), taken, position)
        taken.add(name)
        out[name] = item
    return out


def table_columns(table: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The ``(name, Hive type)`` columns of an extract table's parts: the declared columns, then the extractor
    columns. Task 39 registers the same list."""
    declared = [(column["name"], column["type"]) for column in table.get("columns") or []]
    names = {name for name, _ in declared}
    return declared + [(name, kind) for name, kind in EXTRACTOR_COLUMN_TYPES if name not in names]


# ---------------------------------------------------------------------------------------------------------------
# Part writer: rows in, row groups and parts out, in the work directory.
# ---------------------------------------------------------------------------------------------------------------

class PartWriter:
    """Buffers rows of one table and writes them as Parquet parts named ``part-{sourceKey}-{nnnnn}.parquet`` from
    ``first_number``. A row group holds at most ``limits.row_group_bytes`` of Arrow data and a part closes before
    another row group could take it past ``limits.part_bytes``."""

    def __init__(self, table: Dict[str, Any], source_key: str, workdir: str, limits: Limits, first_number: int = 0):
        self.columns = table_columns(table)
        self.schema = pa.schema([pa.field(name, arrow_type(parse_hive_type(kind))) for name, kind in self.columns])
        self.convert = [converter(parse_hive_type(kind)) for _, kind in self.columns]
        self.table_name = table["name"]
        self.source_key, self.workdir, self.limits = source_key, workdir, limits
        self.number = first_number
        self.rows: List[Dict[str, Any]] = []
        self.row_count = 0
        self.buffered_bytes = 0
        self.parts: List[Tuple[str, str]] = []   # (part name, local path)
        self._writer: Optional[pq.ParquetWriter] = None
        self._sink = None
        self._path = ""
        self.time_column, self.time_unit = table.get("timeColumn"), table.get("timeUnit")
        self.time_min: Optional[int] = None
        self.time_max: Optional[int] = None

    def add(self, row: Dict[str, Any], weight: int = 0):
        """Buffer one row; ``weight`` is the source bytes behind it (a message payload), so a batch of large
        messages flushes at ``BUFFER_BYTES_LIMIT`` (or the row-group bound, when smaller) rather than at the row
        count."""
        self.rows.append(row)
        self.row_count += 1
        self.buffered_bytes += weight
        if (len(self.rows) >= self.limits.rows_per_batch
                or self.buffered_bytes >= min(BUFFER_BYTES_LIMIT, self.limits.row_group_bytes)):
            self.flush()

    def _observe_time(self, value: Any):
        nanos = _time_ns(value, self.time_unit)
        if nanos is None:
            return
        self.time_min = nanos if self.time_min is None else min(self.time_min, nanos)
        self.time_max = nanos if self.time_max is None else max(self.time_max, nanos)

    def _batch(self, rows: List[Dict[str, Any]]) -> pa.Table:
        arrays = []
        for (name, _), convert, field in zip(self.columns, self.convert, self.schema):
            values = [convert(row.get(name)) for row in rows]
            if name == self.time_column:
                for value in values:
                    self._observe_time(value)
            arrays.append(pa.array(values, type=field.type))
        return pa.Table.from_arrays(arrays, schema=self.schema)

    def _open(self):
        name = catalogLayout.part_name(self.source_key, self.number)
        self.number += 1
        self._path = os.path.join(self.workdir, f"{self.table_name}-{name}")
        self._sink = open(self._path, "wb")
        self._writer = pq.ParquetWriter(self._sink, self.schema, compression="snappy")
        self.parts.append((name, self._path))

    def _close(self):
        if self._writer is not None:
            self._writer.close()
            self._sink.close()
            self._writer, self._sink = None, None

    def _write_group(self, table: pa.Table):
        reserve = min(65536, self.limits.part_bytes // 4)
        if self._writer is not None and self._sink.tell() + table.nbytes + reserve > self.limits.part_bytes:
            self._close()
        if self._writer is None:
            self._open()
        self._writer.write_table(table, row_group_size=max(1, table.num_rows))

    def flush(self):
        if not self.rows:
            return
        table = self._batch(self.rows)
        self.rows = []
        self.buffered_bytes = 0
        # Split the batch so each row group stays within the row-group bound (Arrow bytes; Parquet's encoded size
        # is at most that for the column types used here before Snappy compresses it).
        start = 0
        while start < table.num_rows:
            count = table.num_rows - start
            piece = table.slice(start, count)
            while count > 1 and piece.nbytes > self.limits.row_group_bytes:
                count = max(1, count // 2)
                piece = table.slice(start, count)
            self._write_group(piece)
            start += count

    def finish(self) -> List[Tuple[str, str]]:
        self.flush()
        self._close()
        return self.parts


def _time_ns(value: Any, unit: Optional[str]) -> Optional[int]:
    if value is None or unit is None:
        return None
    if isinstance(value, dt.datetime):
        delta = value - _EPOCH
        return (delta.days * 86400 + delta.seconds) * 1000000000 + delta.microseconds * 1000
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value * TIME_UNIT_NS.get(unit, 0) if unit in TIME_UNIT_NS else None


# ---------------------------------------------------------------------------------------------------------------
# Source reads
# ---------------------------------------------------------------------------------------------------------------

def source_object_key(run: Dict[str, Any], item: Dict[str, Any]) -> str:
    """The one place an item's source key is built: the run's asset root plus the path without its first ``/``."""
    return dataCatalogKeys.object_key(run["assetRoot"], item["relativeFileKey"])


def _head(s3: Any, bucket: str, key: str, version_id: str) -> Dict[str, Any]:
    try:
        return s3.head_object(Bucket=bucket, Key=key, VersionId=version_id, ChecksumMode="ENABLED")
    except ClientError as error:
        if _code(error) in _MISSING:
            raise _Skip(REASON_SOURCE_VERSION_MISSING) from None
        raise ExtractReadError("the source head failed") from error


def _download(s3: Any, bucket: str, key: str, version_id: str, path: str, limit: int,
              deadline: _Deadline) -> Tuple[int, str]:
    """Stream the pinned version to ``path``: ``(bytes, sha256 hex)``. Above ``limit`` the file is skipped."""
    try:
        response = s3.get_object(Bucket=bucket, Key=key, VersionId=version_id)
    except ClientError as error:
        if _code(error) in _MISSING:
            raise _Skip(REASON_SOURCE_VERSION_MISSING) from None
        raise ExtractReadError("the source read failed") from error
    digest, total = hashlib.sha256(), 0
    body = response["Body"]
    try:
        with open(path, "wb") as handle:
            while True:
                deadline.check()
                chunk = body.read(DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise _Skip(REASON_FILE_TOO_LARGE_FOR_LAMBDA)
                digest.update(chunk)
                handle.write(chunk)
    except (_Skip, _Timeout):
        raise
    except Exception as error:  # noqa: BLE001 - a broken stream (reset, read timeout) is a read error
        raise ExtractReadError("the source stream failed") from error
    finally:
        close = getattr(body, "close", None)
        if close:
            close()
    return total, digest.hexdigest()


# The checksum fields the plan step reads, in its order (resolveSchema.CHECKSUM_FIELDS; a test compares them).
PLAN_CHECKSUM_FIELDS = (("ChecksumSHA256", "SHA256"), ("ChecksumSHA1", "SHA1"), ("ChecksumCRC32C", "CRC32C"),
                        ("ChecksumCRC64NVME", "CRC64NVME"), ("ChecksumCRC32", "CRC32"))


def plan_identity(head: Dict[str, Any]) -> Optional[str]:
    """The ``FILE#`` row's ``contentIdentity``: the same full-object ``ALGORITHM:value`` the plan step computes
    (``resolveSchema.content_identity``), so its skip and reuse checks match the rows the commit writes."""
    if head.get("ChecksumType") == "COMPOSITE":
        return None
    for field_name, algorithm in PLAN_CHECKSUM_FIELDS:
        value = head.get(field_name)
        if value and "-" not in value:
            return f"{algorithm}:{value}"
    return None


def content_identity(head: Dict[str, Any], sha256_hex: Optional[str]) -> Optional[str]:
    """``crc64nvme:<base64>`` for a full-object CRC64NVME checksum, else ``sha256:<hex>`` of the bytes read, else
    ``None`` (spec 4.4)."""
    value = head.get("ChecksumCRC64NVME")
    if value and head.get("ChecksumType", "FULL_OBJECT") == "FULL_OBJECT":
        return f"crc64nvme:{value}"
    return f"sha256:{sha256_hex}" if sha256_hex else None


# ---------------------------------------------------------------------------------------------------------------
# Readers: each yields (table name or None for every table of the file, row dict).
# ---------------------------------------------------------------------------------------------------------------

def _column_lookup(table: Dict[str, Any]) -> Dict[str, str]:
    """Declared column names by their lower-cased name."""
    return {column["name"].lower(): column["name"] for column in table.get("columns") or []}


def _read_csv(path: str, table: Dict[str, Any], deadline: _Deadline) -> Iterator[Dict[str, Any]]:
    options = table.get("csv") or {}
    header = options.get("header", True)
    declared = [column["name"] for column in table.get("columns") or []]
    lookup = _column_lookup(table)
    previous_limit = csv.field_size_limit()
    csv.field_size_limit(CSV_FIELD_BYTES_LIMIT)
    try:
        with open(path, "r", encoding="utf-8-sig", errors="strict", newline="") as handle:
            reader = csv.reader(handle, delimiter=options.get("separatorChar", ","),
                                quotechar=options.get("quoteChar", '"'), escapechar=options.get("escapeChar"),
                                strict=False)
            try:
                first = next(reader, None)
                if first is None:
                    return
                if header:
                    taken: set = set(EXTRACTOR_COLUMNS)
                    names: List[Optional[str]] = []
                    for position, cell in enumerate(first, start=1):
                        exact = lookup.get(cell.strip().lower())
                        name = exact or sanitise_column_name(cell.strip(), taken, position)
                        taken.add(name)
                        names.append(name if name in declared else None)
                    if not any(names):
                        raise _Skip(REASON_CSV_NO_HEADER)
                    width = len(first)
                    pending: List[List[str]] = []
                else:
                    names = list(declared)
                    width = len(first)
                    pending = [first]
                for number, row in enumerate(_chain(pending, reader)):
                    if number % CHECK_EVERY_ROWS == 0:
                        deadline.check()
                    if not row:
                        continue
                    if len(row) != width:
                        raise _Skip(REASON_CSV_RAGGED)
                    yield {name: (cell if cell != "" else None) for name, cell in zip(names, row) if name}
            except csv.Error as exc:
                raise _Skip(REASON_UNREADABLE) from exc
    except UnicodeDecodeError as exc:
        raise _Skip(REASON_UNREADABLE) from exc
    finally:
        csv.field_size_limit(previous_limit)


def _chain(first: List[List[str]], rest: Iterator[List[str]]) -> Iterator[List[str]]:
    yield from first
    yield from rest


def _refuse_constant(_name):
    raise ValueError("non-finite number")


def _read_jsonl(path: str, table: Dict[str, Any], deadline: _Deadline) -> Iterator[Dict[str, Any]]:
    lookup = _column_lookup(table)
    with open(path, "rb") as handle:
        number = 0
        while True:
            line = handle.readline(JSONL_LINE_BYTES_LIMIT + 1)
            if not line:
                return
            if len(line) > JSONL_LINE_BYTES_LIMIT:
                raise _Skip(REASON_UNREADABLE)
            number += 1
            if number % CHECK_EVERY_ROWS == 0:
                deadline.check()
            if number == 1 and line.startswith(b"\xef\xbb\xbf"):
                line = line[3:]
            if not line.strip():
                continue
            try:
                value = json.loads(line.decode("utf-8"), parse_constant=_refuse_constant)
            except (ValueError, UnicodeError, RecursionError) as exc:
                raise _Skip(REASON_UNREADABLE) from exc
            if not isinstance(value, dict):
                raise _Skip(REASON_UNREADABLE)
            row = {}
            for key, item in value.items():
                name = lookup.get(str(key).lower())
                if name is not None:
                    row[name] = item
            yield row


def _read_parquet(path: str, table: Dict[str, Any], deadline: _Deadline, limits: Limits
                  ) -> Iterator[Dict[str, Any]]:
    lookup = _column_lookup(table)
    try:
        parquet_file = pq.ParquetFile(path, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                      thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT)
        selected = [name for name in parquet_file.schema_arrow.names if name.lower() in lookup]
        for batch in parquet_file.iter_batches(batch_size=max(1, min(limits.rows_per_batch, 8192)),
                                               columns=selected or None, use_threads=False):
            deadline.check()
            for record in batch.to_pylist():
                yield {lookup[name.lower()]: value for name, value in record.items() if name.lower() in lookup}
    except (_Timeout, _Skip):
        raise
    except (pa.ArrowException, OSError, ValueError, TypeError, MemoryError, OverflowError, KeyError,
            IndexError, RecursionError) as exc:
        raise _Skip(REASON_UNREADABLE) from exc


@dataclass
class _ContainerStats:
    topics: Dict[str, int]
    start: Optional[int] = None
    end: Optional[int] = None
    messages: int = 0
    undecoded: int = 0

    def observe(self, topic: str, log_time: int):
        self.topics[topic] = self.topics.get(topic, 0) + 1
        self.messages += 1
        self.start = log_time if self.start is None else min(self.start, log_time)
        self.end = log_time if self.end is None else max(self.end, log_time)


def _tables_by_topic(tables: List[Dict[str, Any]]) -> Callable[[str], List[Dict[str, Any]]]:
    with_topics = [t for t in tables if t.get("topics")]
    catch_all = [t for t in tables if not t.get("topics")]

    def lookup(topic: str) -> List[Dict[str, Any]]:
        return [t for t in with_topics if topic in t["topics"]] + catch_all
    return lookup


def _message_row(decoder: Optional[ChannelDecoder], data: bytes, log_time: int, publish_time: int,
                 sequence: int, stats: _ContainerStats) -> Dict[str, Any]:
    row: Dict[str, Any] = {}
    if decoder is not None:
        try:
            row = decoder.decode(data)
        except MessageDecodeError:
            stats.undecoded += 1
            row = {}
    row.update(payload_bytes=len(data), log_time_ns=log_time, publish_time_ns=publish_time, sequence=sequence)
    return row


def _decompress(compression: str, data: bytes, uncompressed: int) -> bytes:
    if uncompressed > BAG_CHUNK_BYTES_LIMIT or len(data) > BAG_CHUNK_BYTES_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    try:
        if compression in ("", "none"):
            out = data
        elif compression == "zstd":
            import zstandard
            out = zstandard.ZstdDecompressor().decompress(data, max_output_size=BAG_CHUNK_BYTES_LIMIT + 1)
        elif compression == "lz4":
            import lz4.frame
            out = lz4.frame.LZ4FrameDecompressor().decompress(data, max_length=BAG_CHUNK_BYTES_LIMIT + 1)
        elif compression == "bz2":
            out = bz2.BZ2Decompressor().decompress(data, max_length=BAG_CHUNK_BYTES_LIMIT + 1)
        else:
            raise _Skip(REASON_UNREADABLE)
    except _Skip:
        raise
    except Exception as exc:  # noqa: BLE001 - zstandard, lz4 and bz2 raise their own classes
        raise _Skip(REASON_UNREADABLE) from exc
    if len(out) > BAG_CHUNK_BYTES_LIMIT:
        raise _Skip(REASON_UNREADABLE)
    return out


_MCAP_SCHEMA, _MCAP_CHANNEL, _MCAP_MESSAGE, _MCAP_CHUNK, _MCAP_FOOTER, _MCAP_DATA_END = 0x03, 0x04, 0x05, 0x06, \
    0x02, 0x0F


def _mcap_string(body: bytes, position: int) -> Tuple[str, int]:
    if position + 4 > len(body):
        raise _Skip(REASON_TRUNCATED)
    (length,) = struct.unpack_from("<I", body, position)
    end = position + 4 + length
    if end > len(body):
        raise _Skip(REASON_TRUNCATED)
    return body[position + 4:end].decode("utf-8", "replace"), end


def _mcap_records(data: bytes, start: int, end: int) -> Iterator[Tuple[int, bytes]]:
    position = start
    while position < end:
        if position + 9 > end:
            raise _Skip(REASON_TRUNCATED)
        opcode, length = struct.unpack_from("<BQ", data, position)
        if length > MCAP_RECORD_LIMIT:
            raise _Skip(REASON_UNREADABLE)
        body_end = position + 9 + length
        if body_end > end:
            raise _Skip(REASON_TRUNCATED)
        yield opcode, data[position + 9:body_end]
        position = body_end


class _McapFile:
    """A bounded sequential reader of an MCAP file in the work directory (records, chunks decompressed with the
    chunk bound). It does not use the summary: every message is read in file order."""

    def __init__(self, path: str, size: int):
        self.path, self.size = path, size

    def records(self, deadline: _Deadline) -> Iterator[Tuple[int, bytes]]:
        with open(self.path, "rb") as handle:
            if handle.read(len(MCAP_MAGIC)) != MCAP_MAGIC:
                raise _Skip(REASON_UNREADABLE)
            handle.seek(self.size - len(MCAP_MAGIC))
            if handle.read(len(MCAP_MAGIC)) != MCAP_MAGIC:
                raise _Skip(REASON_TRUNCATED)
            handle.seek(len(MCAP_MAGIC))
            limit = self.size - len(MCAP_MAGIC)
            while handle.tell() < limit:
                deadline.check()
                head = handle.read(9)
                if len(head) < 9:
                    raise _Skip(REASON_TRUNCATED)
                opcode, length = struct.unpack("<BQ", head)
                if length > MCAP_RECORD_LIMIT:
                    raise _Skip(REASON_UNREADABLE)
                if handle.tell() + length > limit:
                    raise _Skip(REASON_TRUNCATED)
                if opcode == _MCAP_FOOTER:
                    return
                body = handle.read(length)
                if opcode == _MCAP_CHUNK:
                    yield from self._chunk(body)
                elif opcode in (_MCAP_SCHEMA, _MCAP_CHANNEL, _MCAP_MESSAGE):
                    yield opcode, body

    @staticmethod
    def _chunk(body: bytes) -> Iterator[Tuple[int, bytes]]:
        if len(body) < 8 * 3 + 4:
            raise _Skip(REASON_TRUNCATED)
        uncompressed_size = struct.unpack_from("<Q", body, 16)[0]
        compression, position = _mcap_string(body, 28)
        if position + 8 > len(body):
            raise _Skip(REASON_TRUNCATED)
        (records_length,) = struct.unpack_from("<Q", body, position)
        data = body[position + 8:position + 8 + records_length]
        if len(data) != records_length:
            raise _Skip(REASON_TRUNCATED)
        records = _decompress(compression, data, uncompressed_size)
        yield from ((op, rec) for op, rec in _mcap_records(records, 0, len(records))
                    if op in (_MCAP_SCHEMA, _MCAP_CHANNEL, _MCAP_MESSAGE))


def _read_mcap(path: str, size: int, tables: List[Dict[str, Any]], deadline: _Deadline,
               stats: _ContainerStats) -> Iterator[Tuple[Dict[str, Any], Dict[str, Any]]]:
    if size < 2 * len(MCAP_MAGIC):
        raise _Skip(REASON_TRUNCATED)
    tables_for = _tables_by_topic(tables)
    schemas: Dict[int, Tuple[str, str, bytes]] = {}
    channels: Dict[int, Tuple[str, Optional[ChannelDecoder], List[Dict[str, Any]]]] = {}
    try:
        for count, (opcode, body) in enumerate(_McapFile(path, size).records(deadline)):
            if count % CHECK_EVERY_ROWS == 0:
                deadline.check()
            if opcode == _MCAP_SCHEMA:
                if len(body) < 2:
                    raise _Skip(REASON_TRUNCATED)
                (schema_id,) = struct.unpack_from("<H", body, 0)
                name, position = _mcap_string(body, 2)
                encoding, position = _mcap_string(body, position)
                if position + 4 > len(body):
                    raise _Skip(REASON_TRUNCATED)
                (data_length,) = struct.unpack_from("<I", body, position)
                schemas[schema_id] = (name, encoding, body[position + 4:position + 4 + data_length])
            elif opcode == _MCAP_CHANNEL:
                if len(body) < 4:
                    raise _Skip(REASON_TRUNCATED)
                channel_id, schema_id = struct.unpack_from("<HH", body, 0)
                topic, _ = _mcap_string(body, 4)
                if channel_id not in channels:
                    if len(channels) >= MCAP_CHANNEL_LIMIT:
                        raise _Skip(REASON_UNREADABLE)
                    schema = schemas.get(schema_id)
                    decoder = ChannelDecoder(*schema) if schema else None
                    channels[channel_id] = (topic, decoder, tables_for(topic))
            elif opcode == _MCAP_MESSAGE:
                if len(body) < 22:
                    raise _Skip(REASON_TRUNCATED)
                channel_id, sequence, log_time, publish_time = struct.unpack_from("<HIQQ", body, 0)
                channel = channels.get(channel_id)
                if channel is None:
                    raise _Skip(REASON_UNREADABLE)
                topic, decoder, targets = channel
                stats.observe(topic, log_time)
                if not targets:
                    continue
                row = _message_row(decoder, body[22:], log_time, publish_time, sequence, stats)
                for table in targets:
                    yield table, row
    except (_Skip, _Timeout):
        raise
    except (struct.error, ValueError, MemoryError, OverflowError) as exc:
        raise _Skip(REASON_UNREADABLE) from exc


def _bag_fields(buffer: bytes) -> Dict[str, bytes]:
    fields, position = {}, 0
    while position < len(buffer):
        if position + 4 > len(buffer):
            raise _Skip(REASON_TRUNCATED)
        (length,) = struct.unpack_from("<I", buffer, position)
        position += 4
        item = buffer[position:position + length]
        if len(item) != length or b"=" not in item:
            raise _Skip(REASON_UNREADABLE)
        name, value = item.split(b"=", 1)
        fields[name.decode("latin-1")] = value
        position += length
    return fields


def _bag_records(read: Callable[[int], bytes], end: Optional[int], tell: Callable[[], int],
                 deadline: _Deadline) -> Iterator[Tuple[Dict[str, bytes], bytes]]:
    while end is None or tell() < end:
        deadline.check()
        head = read(4)
        if not head:
            return
        if len(head) < 4:
            raise _Skip(REASON_TRUNCATED)
        (header_length,) = struct.unpack("<I", head)
        if header_length > BAG_RECORD_HEADER_LIMIT:
            raise _Skip(REASON_UNREADABLE)
        header = read(header_length)
        size = read(4)
        if len(header) != header_length or len(size) != 4:
            raise _Skip(REASON_TRUNCATED)
        (data_length,) = struct.unpack("<I", size)
        if data_length > max(BAG_CHUNK_BYTES_LIMIT, MESSAGE_BYTES_LIMIT):
            raise _Skip(REASON_UNREADABLE)
        data = read(data_length)
        if len(data) != data_length:
            raise _Skip(REASON_TRUNCATED)
        yield _bag_fields(header), data


def _read_bag(path: str, size: int, tables: List[Dict[str, Any]], deadline: _Deadline,
              stats: _ContainerStats) -> Iterator[Tuple[Dict[str, Any], Dict[str, Any]]]:
    tables_for = _tables_by_topic(tables)
    connections: Dict[int, Tuple[str, Optional[ChannelDecoder], List[Dict[str, Any]]]] = {}

    def connect(header: Dict[str, bytes], data: bytes):
        if "conn" not in header or len(header["conn"]) != 4:
            raise _Skip(REASON_UNREADABLE)
        (conn,) = struct.unpack("<I", header["conn"])
        if conn in connections:
            return
        if len(connections) >= MCAP_CHANNEL_LIMIT:
            raise _Skip(REASON_UNREADABLE)
        topic = header.get("topic", b"").decode("utf-8", "replace")
        fields = _bag_fields(data)
        decoder = ChannelDecoder(fields.get("type", b"").decode("utf-8", "replace"), "ros1msg",
                                 fields.get("message_definition", b""))
        connections[conn] = (topic, decoder, tables_for(topic))

    def message(header: Dict[str, bytes], data: bytes):
        if len(header.get("conn", b"")) != 4 or len(header.get("time", b"")) != 8:
            raise _Skip(REASON_UNREADABLE)
        (conn,) = struct.unpack("<I", header["conn"])
        seconds, nanos = struct.unpack("<II", header["time"])
        channel = connections.get(conn)
        if channel is None:
            raise _Skip(REASON_UNREADABLE)
        topic, decoder, targets = channel
        log_time = seconds * 1000000000 + nanos
        stats.observe(topic, log_time)
        if not targets:
            return []
        row = _message_row(decoder, data, log_time, log_time, stats.topics[topic] - 1, stats)
        return [(table, row) for table in targets]

    try:
        with open(path, "rb") as handle:
            if handle.read(len(BAG_MAGIC)) != BAG_MAGIC:
                raise _Skip(REASON_UNREADABLE)
            first = list(_bag_records(handle.read, len(BAG_MAGIC) + 1, handle.tell, deadline))
            if not first:
                raise _Skip(REASON_TRUNCATED)
            header, _ = first[0]
            if header.get("op") != b"\x03" or len(header.get("index_pos", b"")) != 8:
                raise _Skip(REASON_UNREADABLE)
            (index_pos,) = struct.unpack("<Q", header["index_pos"])
            if index_pos == 0 or index_pos >= size:
                raise _Skip(REASON_TRUNCATED)
            data_start = handle.tell()
            # The connection records after index_pos name every connection before any message is read.
            handle.seek(index_pos)
            for header, data in _bag_records(handle.read, size, handle.tell, deadline):
                if header.get("op") == b"\x07":
                    connect(header, data)
            handle.seek(data_start)
            for header, data in _bag_records(handle.read, index_pos, handle.tell, deadline):
                op = header.get("op")
                if op == b"\x05":
                    size_field = header.get("size", b"\x00\x00\x00\x00")
                    uncompressed = struct.unpack("<I", size_field)[0] if len(size_field) == 4 else 0
                    chunk = _decompress(header.get("compression", b"none").decode("latin-1"), data, uncompressed)
                    stream = io.BytesIO(chunk)
                    for inner_header, inner_data in _bag_records(stream.read, len(chunk), stream.tell, deadline):
                        inner_op = inner_header.get("op")
                        if inner_op == b"\x07":
                            connect(inner_header, inner_data)
                        elif inner_op == b"\x02":
                            yield from message(inner_header, inner_data)
                elif op == b"\x07":
                    connect(header, data)
                elif op == b"\x02":
                    yield from message(header, data)
    except (_Skip, _Timeout):
        raise
    except (struct.error, ValueError, MemoryError, OverflowError) as exc:
        raise _Skip(REASON_UNREADABLE) from exc


# ---------------------------------------------------------------------------------------------------------------
# The item
# ---------------------------------------------------------------------------------------------------------------

def file_format(relative_key: str) -> Tuple[str, str]:
    """``(extension, format)``: the lower-cased extension with its dot and its format, ``other`` when unknown."""
    name = relative_key.rsplit("/", 1)[-1]
    extension = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    return extension, FILE_FORMATS.get(extension, "other")


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return value if isinstance(value, str) else None


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _document_tables(document: Dict[str, Any], names: List[str]) -> List[Dict[str, Any]]:
    by_name = {table["name"]: table for table in document.get("tables") or []}
    return [by_name[name] for name in names if name in by_name]


def _index_row(run: Dict[str, Any], item: Dict[str, Any], context: Dict[str, Any], head: Dict[str, Any],
               identity: Optional[str], table_names: List[str], record_count: Optional[int],
               times: Tuple[Optional[int], Optional[int]], topics: Optional[List[str]],
               message_count: Optional[int]) -> Dict[str, Any]:
    relative_key = item["relativeFileKey"]
    extension, kind = file_format(relative_key)
    return {
        "database_id": context["databaseId"], "asset_id": context["assetId"], "relative_key": relative_key,
        "version_id": item["versionId"], "file_name": relative_key.rsplit("/", 1)[-1], "extension": extension,
        "format": kind, "size_bytes": int(head.get("ContentLength", item.get("size") or 0)),
        "last_modified": _iso(head.get("LastModified")) or item.get("lastModified"),
        "content_identity": identity, "table_names": list(table_names), "record_count": record_count,
        "start_time_ns": times[0], "end_time_ns": times[1], "topics": topics, "message_count": message_count,
        "schema_hash": context["schemaHash"], "cataloged_at": _now_iso(),
    }


def _file_row(item: Dict[str, Any], context: Dict[str, Any], identity: Optional[str], table_names: List[str],
              head: Dict[str, Any], tables: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"recordKey": dataCatalogKeys.file_record_key(item["relativeFileKey"], item["versionId"]),
            "relativeFileKey": item["relativeFileKey"], "versionId": item["versionId"],
            "sourceKey": dataCatalogKeys.source_key(item["relativeFileKey"]), "schemaHash": context["schemaHash"],
            "contentIdentity": plan_identity(head), "tableNames": list(table_names),
            "rowCounts": {entry["table"]: entry["rows"] for entry in tables},
            "sourceSize": int(head.get("ContentLength", item.get("size") or 0)),
            "sourceLastModified": _iso(head.get("LastModified")) or item.get("lastModified"),
            "sourceETag": str(head.get("ETag", "")).strip('"')}


def _result(status: str, item: Dict[str, Any], reason: Optional[str] = None, **values) -> Dict[str, Any]:
    result = {"status": status, "relativeFileKey": item["relativeFileKey"], "versionId": item["versionId"],
              "mode": item.get("mode"), "fileRow": None, "fileIndexRow": None, "tables": []}
    result.update(values)
    if reason:
        result["reason"] = reason
    return result


def _upload(s3: Any, bucket: str, run: Dict[str, Any], table_name: str, parts: List[Tuple[str, str]],
            stamp: Dict[str, str]) -> List[WriteRecord]:
    folder = run["assetRoot"] + catalogLayout.run_folder(table_name, run["runKey"])
    records = []
    for name, path in parts:
        with open(path, "rb") as handle:
            records.append(put_stamped_object(s3, bucket, folder + name, handle, stamp, size=os.path.getsize(path)))
    return records


def _in_place_check(path: str, kind: str, table: Dict[str, Any], deadline: _Deadline) -> bool:
    """True when the file holds every declared column (Parquet footer, CSV header, first JSON Lines object)."""
    declared = {column["name"].lower() for column in table.get("columns") or []}
    if kind == "parquet":
        schema = pq.ParquetFile(path, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT).schema_arrow
        return declared <= {name.lower() for name in schema.names}
    if kind == "csv":
        if not (table.get("csv") or {}).get("header", True):
            return True
        with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            header = next(csv.reader(handle, delimiter=(table.get("csv") or {}).get("separatorChar", ",")), [])
        return declared <= {cell.strip().lower() for cell in header}
    if kind == "jsonl":
        for row in _read_jsonl(path, {"columns": [{"name": n} for n in declared]}, deadline):
            return declared <= set(row)
        return True
    return True


def extract_item(s3: Any, item: Dict[str, Any], run: Dict[str, Any], stamp: Dict[str, str], workdir: str,
                 limits: Limits, document: Optional[Dict[str, Any]] = None,
                 context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Extract one plan item. ``document`` is the run's planning schema (its table declarations) and ``context``
    holds ``databaseId``, ``assetId`` and ``schemaHash``. Raises ``ExtractReadError`` for a transient read error."""
    document = document or {"tables": []}
    context = context or {"databaseId": stamp.get("databaseid", ""), "assetId": stamp.get("assetid", ""),
                          "schemaHash": ""}
    deadline = _Deadline(limits.seconds)
    bucket = run["bucketName"]
    key = source_object_key(run, item)
    mode = item.get("mode")
    table_names = list(item.get("tableNames") or [])
    tables = _document_tables(document, table_names)
    _, kind = file_format(item["relativeFileKey"])
    head: Dict[str, Any] = {}
    identity: Optional[str] = None

    def finished(status, reason=None, written=None, record_count=None, times=(None, None), topics=None,
                 message_count=None):
        written = written or []
        file_row = _file_row(item, context, identity, table_names, head, written)
        index_row = _index_row(run, item, context, head, identity, table_names, record_count, times, topics,
                               message_count)
        return _result(status, item, reason, fileRow=file_row, fileIndexRow=index_row, tables=written)

    try:
        head = _head(s3, bucket, key, item["versionId"])
        size = int(head.get("ContentLength", item.get("size") or 0))
        if mode == "indexOnly":
            identity = content_identity(head, None)
            return finished(ITEM_STATUS_OK)
        if mode == "reuse":
            reused = _reuse(s3, bucket, item, run, stamp, workdir, limits, tables, deadline)
            if reused is not None:
                identity = content_identity(head, None)
                rows = sum(entry["rows"] for entry in reused)
                return finished(ITEM_STATUS_OK, written=reused, record_count=rows)
        if size == 0:
            identity = content_identity(head, hashlib.sha256(b"").hexdigest())
            return finished(ITEM_STATUS_SKIPPED, REASON_EMPTY_FILE)
        if size > limits.max_file_bytes:
            identity = content_identity(head, None)
            return finished(ITEM_STATUS_SKIPPED, REASON_FILE_TOO_LARGE_FOR_LAMBDA)
        path = os.path.join(workdir, "source")
        _, sha256_hex = _download(s3, bucket, key, item["versionId"], path, limits.max_file_bytes, deadline)
        identity = content_identity(head, sha256_hex)
        if mode == "inPlaceCheck":
            try:
                compatible = all(_in_place_check(path, kind, table, deadline) for table in tables)
            except (_Skip, _Timeout):
                raise
            except Exception:  # noqa: BLE001 - an unreadable footer or header is an incompatible file
                compatible = False
            if compatible:
                return finished(ITEM_STATUS_OK)
            return finished(ITEM_STATUS_FAILED, REASON_SCHEMA_INCOMPATIBLE)
        source_key = dataCatalogKeys.source_key(item["relativeFileKey"])
        writers = {table["name"]: PartWriter(table, source_key, workdir, limits) for table in tables}
        stats = _ContainerStats(topics={})
        base = {"relative_key": item["relativeFileKey"], "version_id": item["versionId"]}
        record_count = 0
        if kind in CONTAINER_FORMATS:
            reader = (_read_mcap if kind == "mcap" else _read_bag)(path, size, tables, deadline, stats)
            for table, row in reader:
                writers[table["name"]].add(dict(row, **base), weight=int(row.get("payload_bytes") or 0))
            record_count = stats.messages
        else:
            for table in tables:
                writer = writers[table["name"]]
                if kind == "csv":
                    rows = _read_csv(path, table, deadline)
                elif kind == "jsonl":
                    rows = _read_jsonl(path, table, deadline)
                elif kind == "parquet":
                    rows = _read_parquet(path, table, deadline, limits)
                else:
                    raise _Skip(REASON_UNREADABLE)
                for row in rows:
                    row.update(base)
                    writer.add(row)
            record_count = max((w.row_count for w in writers.values()), default=0)
        finished_parts = {name: writer.finish() for name, writer in writers.items()}
        written = [{"table": name, "rows": writers[name].row_count,
                    "parts": _upload(s3, bucket, run, name, parts, stamp)}
                   for name, parts in finished_parts.items()]
        if kind in CONTAINER_FORMATS:
            times = (stats.start, stats.end)
            topics = sorted(stats.topics)
            message_count = stats.messages
        else:
            lows = [w.time_min for w in writers.values() if w.time_min is not None]
            highs = [w.time_max for w in writers.values() if w.time_max is not None]
            times = (min(lows) if lows else None, max(highs) if highs else None)
            topics, message_count = None, None
        return finished(ITEM_STATUS_OK, written=written, record_count=record_count, times=times, topics=topics,
                        message_count=message_count)
    except _Skip as skip:
        return finished(ITEM_STATUS_SKIPPED, skip.reason)
    except _Timeout:
        return finished(ITEM_STATUS_FAILED, REASON_EXTRACT_TIMEOUT)


# ---------------------------------------------------------------------------------------------------------------
# Reuse: copy the rows of a catalogued source version, rewriting relative_key and version_id, without decoding.
# ---------------------------------------------------------------------------------------------------------------

def _reuse(s3: Any, bucket: str, item: Dict[str, Any], run: Dict[str, Any], stamp: Dict[str, str], workdir: str,
           limits: Limits, tables: List[Dict[str, Any]], deadline: _Deadline) -> Optional[List[Dict[str, Any]]]:
    """The written tables, or ``None`` when a source part is gone (the caller extracts the pinned version)."""
    source = item.get("reuseFrom") or {}
    locations = source.get("locations") or {}
    try:
        part_prefix = "part-" + dataCatalogKeys.source_key(source["relativeFileKey"]) + "-"
    except (KeyError, ValueError):
        return None
    source_key = dataCatalogKeys.source_key(item["relativeFileKey"])
    finished: List[Tuple[str, int, List[Tuple[str, str]]]] = []
    for table in tables:
        folder = locations.get(table["name"])
        if not folder:
            return None
        writer = PartWriter(table, source_key, workdir, limits)
        keys = _list_parts(s3, bucket, folder + part_prefix)
        if not keys:
            return None
        for key in keys:
            path = os.path.join(workdir, "reuse-part")
            try:
                response = s3.get_object(Bucket=bucket, Key=key)
            except ClientError as error:
                if _code(error) in _MISSING:
                    return None
                raise ExtractReadError("a reuse part read failed") from error
            with open(path, "wb") as handle:
                while True:
                    chunk = response["Body"].read(DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    handle.write(chunk)
            try:
                parquet_file = pq.ParquetFile(path, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                              thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT)
                batches = parquet_file.iter_batches(batch_size=min(limits.rows_per_batch, 8192), use_threads=False)
                for batch in batches:
                    deadline.check()
                    for row in batch.to_pylist():
                        row["relative_key"] = item["relativeFileKey"]
                        row["version_id"] = item["versionId"]
                        writer.add(row)
            except _Timeout:
                raise
            except (pa.ArrowException, OSError, ValueError):
                return None  # a part that cannot be read is re-extracted from the pinned source
        finished.append((table["name"], writer.row_count, writer.finish()))
    # Nothing is uploaded until every table's source parts were read, so a fallback writes over nothing.
    return [{"table": name, "rows": rows, "parts": _upload(s3, bucket, run, name, parts, stamp)}
            for name, rows, parts in finished]


def _list_parts(s3: Any, bucket: str, prefix: str) -> List[str]:
    keys: List[str] = []
    arguments: Dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
    while True:
        try:
            page = s3.list_objects_v2(**arguments)
        except ClientError as error:
            raise ExtractReadError("a reuse listing failed") from error
        keys.extend(entry["Key"] for entry in page.get("Contents") or [] if entry["Key"].endswith(".parquet"))
        if not page.get("IsTruncated"):
            return sorted(keys)
        arguments["ContinuationToken"] = page["NextContinuationToken"]
