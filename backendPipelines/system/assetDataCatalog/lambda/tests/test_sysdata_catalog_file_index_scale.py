#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The commit merges file_index as a stream whose memory does not grow
with the row count, and a part above the row bound is refused with a named error before any row is read.

Measured on the developer host (realistic width: a 60-character key, every string column filled, three
topics per row), merge alone: 1,000,000 rows 306 MB peak in 1.5 s; 4,000,000 rows 304 MB in 5.4 s; 8,000,000 rows
304 MB in 10.7 s. The earlier whole-table merge peaked at 3,983 MB at 2,500,000 rows."""

import io
import json
import os
import subprocess
import sys

import pyarrow.parquet as pq
import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CHILD = os.path.join(TESTS_DIR, "sysdata_catalog_file_index_child.py")
ROWS = 1_000_000
# 70 % of the commit function's 4,096 MB is the memory ceiling; the streaming merge stays far below it.
PEAK_RSS_MB = 1024


def test_a_large_file_index_merges_in_a_constant_working_set(tmp_path):
    path = str(tmp_path / "previous.parquet")
    subprocess.run([sys.executable, CHILD, "build", str(ROWS), path], check=True, timeout=300)
    completed = subprocess.run([sys.executable, CHILD, "merge", path], capture_output=True, text=True, timeout=300)
    lines = [line for line in completed.stdout.splitlines() if line.startswith("{")]
    assert lines, completed.stderr[-2000:]
    outcome = json.loads(lines[-1])
    assert outcome["rows"] == ROWS - 1 + 500  # one key removed, 500 new rows
    assert outcome["maxrss_mb"] < PEAK_RSS_MB, outcome
    # The merge's own growth over the imported runtime, which is what grows with the row count.
    assert outcome["maxrss_mb"] - outcome["baseline_mb"] < 300, outcome
    assert outcome["seconds"] < 60, outcome


class _S3:
    def __init__(self, data=None):
        self.data, self.puts = data, []

    def get_object(self, **kwargs):
        if self.data is None:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "GetObject")
        return {"Body": io.BytesIO(self.data)}

    def put_object(self, **kwargs):
        self.puts.append((kwargs["Key"], kwargs["Body"].read()))
        return {"VersionId": "v-new"}


LOC = "a1/.vams-catalog/tables/file_index/kkkkkkkkkkkk/"


def _previous(module, keys):
    sink = io.BytesIO()
    pq.write_table(module.to_table([{"relative_key": k} for k in keys]), sink)
    return sink.getvalue()


def test_the_streaming_merge_drops_replaces_and_keeps_order(monkeypatch):
    module = load_local("fileIndex")
    monkeypatch.setattr(module, "STREAM_BATCH_ROWS", 2)
    s3 = _S3(_previous(module, ["/a", "/b", "/c", "/d", "/e"]))
    record, rows = module.merge_file_index_streaming(
        s3, "b", "old/", LOC, ["/b"], ["/d"], [{"relative_key": "/c"}, {"relative_key": "/bb"},
                                               {"relative_key": "/z"}], {}, root="a1/")
    written = pq.read_table(io.BytesIO(s3.puts[0][1]))
    assert written.column("relative_key").to_pylist() == ["/a", "/bb", "/c", "/e", "/z"]
    assert rows == 5 and record["key"] == LOC + "part-all-00000.parquet"
    assert written.schema.names == [n for n, _ in module.FILE_INDEX_COLUMNS]


def test_no_previous_part_writes_the_new_rows():
    module = load_local("fileIndex")
    s3 = _S3()
    _, rows = module.merge_file_index_streaming(s3, "b", "old/", LOC, [], [], [{"relative_key": "/x"}], {}, root="a1/")
    assert rows == 1
    _, rows = module.merge_file_index_streaming(s3, "b", None, LOC, [], [], [], {}, root="a1/")
    assert rows == 0 and len(s3.puts) == 2


def test_the_row_bound_is_read_from_the_footer_before_any_row(monkeypatch):
    module = load_local("fileIndex")
    monkeypatch.setattr(module, "FILE_INDEX_ROWS_LIMIT", 2)
    s3 = _S3(_previous(module, ["/a", "/b"]))
    with pytest.raises(module.FileIndexTooLarge) as raised:
        module.merge_file_index_streaming(s3, "b", "old/", LOC, [], [], [{"relative_key": "/c"}], {}, root="a1/")
    assert s3.puts == []
    assert (raised.value.reason, raised.value.bound, raised.value.limit) == ("fileIndexTooLarge", "rows", 2)


def test_the_byte_bound_stops_the_download(monkeypatch):
    module = load_local("fileIndex")
    monkeypatch.setattr(module, "FILE_INDEX_READ_BYTES_LIMIT", 10)
    with pytest.raises(module.FileIndexTooLarge) as raised:
        module.merge_file_index_streaming(_S3(_previous(module, ["/a"])), "b", "old/", LOC, [], [], [], {}, root="a1/")
    assert (raised.value.reason, raised.value.bound, raised.value.limit) == ("fileIndexTooLarge", "bytes", 10)


def test_the_bounds():
    module = load_local("fileIndex")
    assert module.FILE_INDEX_ROWS_LIMIT == 4_000_000
    assert module.FILE_INDEX_READ_BYTES_LIMIT == 1024 ** 3
    assert module.FileIndexTooLarge.reason == load_local("catalogConstants").REASON_FILE_INDEX_TOO_LARGE
    assert module.STREAM_BATCH_ROWS == 65536
