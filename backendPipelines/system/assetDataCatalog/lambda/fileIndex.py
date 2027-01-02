#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ``file_index`` table's single part: previous rows minus replaced and removed files,
plus this run's rows, written as ``.vams-catalog/tables/file_index/{runKey}/part-all-00000.parquet``.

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

from catalogConstants import REASON_FILE_INDEX_TOO_LARGE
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
    ("cataloged_at", "timestamp"), ("topic_stats", "string"),
)
FILE_INDEX_PART = "part-all-00000.parquet"
# The most bytes and rows of a previous file_index part the commit reads. The commit merges it as a stream
# (``merge_file_index_streaming``: one batch of STREAM_BATCH_ROWS rows at a time), so its memory does not grow with
# the row count; the row bound is the time bound instead. Measured (realistic row width, see
# ``tests/test_sysdata_catalog_file_index_scale.py``) with the peak resident memory well under 70 % of the 4,096
# MB commit function and the merge well inside its 900 s timeout; above either bound the commit fails with
# ``FileIndexTooLarge``, named, never by running out of memory or time.
FILE_INDEX_READ_BYTES_LIMIT = 1024 * 1024 * 1024
FILE_INDEX_ROWS_LIMIT = 4_000_000
DOWNLOAD_CHUNK_BYTES = 8 * 1024 * 1024

SCHEMA = pa.schema([pa.field(name, arrow_type(parse_hive_type(kind))) for name, kind in FILE_INDEX_COLUMNS])
_CONVERT = [converter(parse_hive_type(kind)) for _, kind in FILE_INDEX_COLUMNS]


class FileIndexTooLarge(Exception):
    """The previous or merged ``file_index`` passes ``FILE_INDEX_READ_BYTES_LIMIT`` or ``FILE_INDEX_ROWS_LIMIT``.
    ``reason`` is ``fileIndexTooLarge``; ``bound`` names the limit (``rows`` or ``bytes``) and ``limit`` its value,
    so the run's outcome can name the documented ceiling. The commit step records it as the run's
    ``DataCatalogCommitFailed`` with this reason; it is never an out-of-memory end."""

    reason = REASON_FILE_INDEX_TOO_LARGE

    def __init__(self, key: str, bound: str = "rows"):
        self.key, self.bound = key, bound
        self.limit = FILE_INDEX_ROWS_LIMIT if bound == "rows" else FILE_INDEX_READ_BYTES_LIMIT
        super().__init__(f"{key}: file_index passes the {bound} limit ({self.limit})")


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
                    raise FileIndexTooLarge(key, "bytes")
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
                           metadata: Dict[str, str], *, root: str) -> WriteRecord:
    handle, path = tempfile.mkstemp(suffix=".parquet")
    os.close(handle)
    try:
        pq.write_table(table, path, compression="snappy")
        with open(path, "rb") as body:
            return put_stamped_object(s3, bucket, location + FILE_INDEX_PART, body, metadata,
                                      size=os.path.getsize(path), root=root)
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
                          metadata: Dict[str, str], *, root: str) -> WriteRecord:
    """Write the one part (zero rows still write it) and return its record."""
    return write_file_index_table(s3, bucket, location, to_table(rows), metadata, root=root)


# The streaming merge reads the previous part this many rows at a time and writes each slice as its own row group, so
# the working set is one batch plus the run's new rows, whatever the part holds.
STREAM_BATCH_ROWS = 65536


def _download(s3: Any, bucket: str, key: str, path: str) -> bool:
    """Stream the object to ``path``; ``False`` when it does not exist. Above ``FILE_INDEX_READ_BYTES_LIMIT`` bytes
    it raises ``FileIndexTooLarge``."""
    try:
        response = s3.get_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            return False
        raise
    total = 0
    with open(path, "wb") as sink:
        body = response["Body"]
        while True:
            chunk = body.read(DOWNLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > FILE_INDEX_READ_BYTES_LIMIT:
                raise FileIndexTooLarge(key, "bytes")
            sink.write(chunk)
    return True


def merge_file_index_streaming(s3: Any, bucket: str, previous_location: Optional[str], location: str,
                               removed_keys: Iterable[str], replaced_keys: Iterable[str],
                               new_rows: Iterable[Dict[str, Any]], metadata: Dict[str, str], *, root: str
                               ) -> Tuple[WriteRecord, int]:
    """The commit's ``file_index`` step without holding the table: the previous part is streamed to a temporary
    file, read ``STREAM_BATCH_ROWS`` rows at a time, filtered (removed, replaced and newly written keys dropped) and
    written slice by slice to the new part, with the run's new rows merged in key order (the parts the commit writes
    are sorted, so each slice takes the new rows that sort before its last key). The row count is read from the
    footer first: above ``FILE_INDEX_ROWS_LIMIT`` it raises ``FileIndexTooLarge`` before any row is read. Returns
    the new part's record and its row count."""
    new_table = to_table(list(new_rows)).sort_by("relative_key")
    new_keys = new_table.column("relative_key").to_pylist()
    dropped = pa.array(sorted(set(removed_keys) | set(replaced_keys) | set(new_keys)), pa.string())
    workdir = tempfile.mkdtemp(prefix="catalog-file-index-")
    previous_path = os.path.join(workdir, "previous.parquet")
    out_path = os.path.join(workdir, "merged.parquet")
    rows = 0
    try:
        writer = pq.ParquetWriter(out_path, SCHEMA, compression="snappy")
        pending, cursor = new_table, 0
        try:
            if previous_location and _download(s3, bucket, previous_location + FILE_INDEX_PART, previous_path):
                parquet_file = pq.ParquetFile(previous_path, thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                                              thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT,
                                              pre_buffer=False)
                if parquet_file.metadata.num_rows + new_table.num_rows > FILE_INDEX_ROWS_LIMIT:
                    raise FileIndexTooLarge(previous_location + FILE_INDEX_PART)
                names = [name for name, _ in FILE_INDEX_COLUMNS]
                present = [n for n in names if n in parquet_file.schema_arrow.names]
                for batch in parquet_file.iter_batches(batch_size=STREAM_BATCH_ROWS, columns=present,
                                                       use_threads=False):
                    table = pa.Table.from_batches([batch])
                    for name, field in zip(names, SCHEMA):
                        if name not in table.column_names:
                            table = table.append_column(field, pa.nulls(table.num_rows, field.type))
                    table = table.select(names).cast(SCHEMA)
                    if len(dropped):
                        keep = pc.invert(pc.fill_null(pc.is_in(table.column("relative_key"), value_set=dropped),
                                                      False))
                        table = table.filter(keep)
                    if table.num_rows == 0:
                        continue
                    last = table.column("relative_key")[-1].as_py() or ""
                    take = cursor
                    while take < len(new_keys) and new_keys[take] <= last:
                        take += 1
                    if take > cursor:
                        table = pa.concat_tables([table, pending.slice(cursor, take - cursor)]).sort_by(
                            "relative_key")
                        cursor = take
                    writer.write_table(table)
                    rows += table.num_rows
            if cursor < new_table.num_rows:
                rest = pending.slice(cursor)
                writer.write_table(rest)
                rows += rest.num_rows
        finally:
            writer.close()
        with open(out_path, "rb") as body:
            record = put_stamped_object(s3, bucket, location + FILE_INDEX_PART, body, metadata,
                                        size=os.path.getsize(out_path), root=root)
        return record, rows
    finally:
        for name in os.listdir(workdir):
            os.unlink(os.path.join(workdir, name))
        os.rmdir(workdir)
