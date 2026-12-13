#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ``file_index`` table's single part (spec 4.4, 7.5 step 5): previous rows minus replaced and removed files,
plus this run's rows, written as ``catalog/tables/file_index/{runKey}/part-all-00000.parquet``.

``FILE_INDEX_COLUMNS`` is the pipeline's copy of the infra list (``fileIndexColumns.ts``, which a parity test reads),
without the partition keys.
"""

import io
import os
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from botocore.exceptions import ClientError

from catalogExtract import arrow_type, converter
from catalogInference import PARQUET_THRIFT_CONTAINER_LIMIT, PARQUET_THRIFT_STRING_LIMIT
from catalogWrites import WriteRecord, put_stamped_object
from dataCatalogGlueTypes import parse_hive_type

FILE_INDEX_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("database_id", "string"), ("asset_id", "string"), ("relative_key", "string"), ("version_id", "string"),
    ("file_name", "string"), ("extension", "string"), ("format", "string"), ("size_bytes", "bigint"),
    ("last_modified", "timestamp"), ("content_identity", "string"), ("table_names", "array<string>"),
    ("record_count", "bigint"), ("start_time_ns", "bigint"), ("end_time_ns", "bigint"),
    ("topics", "array<string>"), ("message_count", "bigint"), ("schema_hash", "string"),
    ("cataloged_at", "timestamp"),
)
FILE_INDEX_PART = "part-all-00000.parquet"
# The most bytes and rows of a previous file_index part the commit reads. The merge runs in Arrow, never one Python
# object per cell (2 million rows measured at about 1 GB), so four million rows fit the 4,096 MB commit function;
# above either bound the commit fails with FileIndexTooLarge, named, instead of running out of memory.
FILE_INDEX_READ_BYTES_LIMIT = 1024 * 1024 * 1024
FILE_INDEX_ROWS_LIMIT = 4_000_000
DOWNLOAD_CHUNK_BYTES = 8 * 1024 * 1024

SCHEMA = pa.schema([pa.field(name, arrow_type(parse_hive_type(kind))) for name, kind in FILE_INDEX_COLUMNS])
_CONVERT = [converter(parse_hive_type(kind)) for _, kind in FILE_INDEX_COLUMNS]


class FileIndexTooLarge(Exception):
    """The previous or merged ``file_index`` passes ``FILE_INDEX_READ_BYTES_LIMIT`` or ``FILE_INDEX_ROWS_LIMIT``.
    Task 39 records it as the run's ``DataCatalogCommitFailed`` with this cause; it is never an out-of-memory end."""


def read_file_index_table(s3: Any, bucket: str, location: Optional[str]) -> Optional[pa.Table]:
    """The previous ``{location}part-all-00000.parquet`` as an Arrow table with ``SCHEMA``, or ``None`` when there
    is none. The object is streamed to a temporary file; above ``FILE_INDEX_READ_BYTES_LIMIT`` bytes or
    ``FILE_INDEX_ROWS_LIMIT`` rows (read from the footer before any row) it raises ``FileIndexTooLarge``."""
    if not location:
        return None
    key = location + FILE_INDEX_PART
    try:
        response = s3.get_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            return None
        raise
    handle, path = tempfile.mkstemp(suffix=".parquet")
    os.close(handle)
    try:
        total = 0
        with open(path, "wb") as sink:
            body = response["Body"]
            while True:
                chunk = body.read(DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > FILE_INDEX_READ_BYTES_LIMIT:
                    raise FileIndexTooLarge(key)
                sink.write(chunk)
        parquet_file = pq.ParquetFile(path, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                      thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT)
        if parquet_file.metadata.num_rows > FILE_INDEX_ROWS_LIMIT:
            raise FileIndexTooLarge(key)
        names = [name for name, _ in FILE_INDEX_COLUMNS]
        table = parquet_file.read(columns=[n for n in names if n in parquet_file.schema_arrow.names],
                                  use_threads=False)
        for name, field in zip(names, SCHEMA):
            if name not in table.column_names:
                table = table.append_column(field, pa.nulls(table.num_rows, field.type))
        return table.select(names).cast(SCHEMA)
    finally:
        os.unlink(path)


def read_file_index_rows(s3: Any, bucket: str, location: Optional[str]) -> List[Dict[str, Any]]:
    """The rows of the previous part as Python rows (small tables and tests; the commit merges in Arrow)."""
    table = read_file_index_table(s3, bucket, location)
    return [] if table is None else table.to_pylist()


def merge_file_index_table(previous: Optional[pa.Table], removed_keys: Iterable[str], replaced_keys: Iterable[str],
                           new_rows: Iterable[Dict[str, Any]]) -> pa.Table:
    """``merge_file_index_rows`` in Arrow: the previous table without the removed, replaced and newly written keys,
    plus the new rows, sorted by ``relative_key``. The working set is the tables' Arrow buffers."""
    new_table = to_table(list(new_rows))
    dropped = set(removed_keys) | set(replaced_keys) | set(new_table.column("relative_key").to_pylist())
    parts = []
    if previous is not None and previous.num_rows:
        if dropped:
            keep = pc.invert(pc.fill_null(pc.is_in(previous.column("relative_key"),
                                                   value_set=pa.array(sorted(dropped), pa.string())), False))
            previous = previous.filter(keep)
        parts.append(previous)
    parts.append(new_table)
    merged = pa.concat_tables(parts)
    if merged.num_rows > FILE_INDEX_ROWS_LIMIT:
        raise FileIndexTooLarge("file_index")
    return merged.sort_by("relative_key")


def write_file_index_table(s3: Any, bucket: str, location: str, table: pa.Table,
                           metadata: Dict[str, str]) -> WriteRecord:
    handle, path = tempfile.mkstemp(suffix=".parquet")
    os.close(handle)
    try:
        pq.write_table(table, path, compression="snappy")
        with open(path, "rb") as body:
            return put_stamped_object(s3, bucket, location + FILE_INDEX_PART, body, metadata,
                                      size=os.path.getsize(path))
    finally:
        os.unlink(path)


def merge_file_index_rows(previous: Iterable[Dict[str, Any]], removed_keys: Iterable[str],
                          replaced_keys: Iterable[str], new_rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Previous rows without the removed and replaced keys (and without any key a new row names), plus the new
    rows, ordered by ``relative_key``."""
    new = list(new_rows)
    dropped = set(removed_keys) | set(replaced_keys) | {row["relative_key"] for row in new}
    kept = [row for row in previous if row.get("relative_key") not in dropped]
    return sorted(kept + new, key=lambda row: row.get("relative_key") or "")


def to_table(rows: List[Dict[str, Any]]) -> pa.Table:
    arrays = [pa.array([convert(row.get(name)) for row in rows], type=field.type)
              for (name, _), convert, field in zip(FILE_INDEX_COLUMNS, _CONVERT, SCHEMA)]
    return pa.Table.from_arrays(arrays, schema=SCHEMA)


def write_file_index_part(s3: Any, bucket: str, location: str, rows: List[Dict[str, Any]],
                          metadata: Dict[str, str]) -> WriteRecord:
    """Write the one part (zero rows still write it) and return its record."""
    return write_file_index_table(s3, bucket, location, to_table(rows), metadata)
