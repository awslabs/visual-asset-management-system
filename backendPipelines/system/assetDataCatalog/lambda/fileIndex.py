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
# The most bytes of a previous file_index part read (about a million files).
FILE_INDEX_READ_BYTES_LIMIT = 512 * 1024 * 1024

SCHEMA = pa.schema([pa.field(name, arrow_type(parse_hive_type(kind))) for name, kind in FILE_INDEX_COLUMNS])
_CONVERT = [converter(parse_hive_type(kind)) for _, kind in FILE_INDEX_COLUMNS]


class FileIndexTooLarge(Exception):
    """The previous ``file_index`` part is larger than ``FILE_INDEX_READ_BYTES_LIMIT``."""


def read_file_index_rows(s3: Any, bucket: str, location: Optional[str]) -> List[Dict[str, Any]]:
    """The rows of ``{location}part-all-00000.parquet``, or ``[]`` when there is no previous part."""
    if not location:
        return []
    key = location + FILE_INDEX_PART
    try:
        response = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{FILE_INDEX_READ_BYTES_LIMIT}")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            return []
        raise
    body = response["Body"].read()
    if len(body) > FILE_INDEX_READ_BYTES_LIMIT:
        raise FileIndexTooLarge(key)
    table = pq.ParquetFile(io.BytesIO(body), thrift_string_size_limit=PARQUET_THRIFT_STRING_LIMIT,
                           thrift_container_size_limit=PARQUET_THRIFT_CONTAINER_LIMIT).read()
    return table.to_pylist()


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
    handle, path = tempfile.mkstemp(suffix=".parquet")
    os.close(handle)
    try:
        pq.write_table(to_table(rows), path, compression="snappy")
        with open(path, "rb") as body:
            return put_stamped_object(s3, bucket, location + FILE_INDEX_PART, body, metadata,
                                      size=os.path.getsize(path))
    finally:
        os.unlink(path)
