#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""P10a review M7: the commit merges file_index in Arrow with a bounded working set, and a part above the row bound
fails with a named error instead of running the commit out of memory."""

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
ROWS = 500_000


def test_a_large_file_index_merges_within_a_small_working_set(tmp_path):
    completed = subprocess.run([sys.executable, os.path.join(TESTS_DIR, "sysdata_catalog_file_index_child.py"),
                                str(ROWS), str(tmp_path)], capture_output=True, text=True, timeout=120)
    outcome = json.loads([line for line in completed.stdout.splitlines() if line.startswith("{")][-1])
    assert outcome["rows"] == ROWS - 1  # two keys dropped, one added
    # About 300 bytes a row in Arrow; one Python object per cell (the round 1 reader) took about 2 KB a row.
    assert outcome["maxrss_mb"] - outcome["baseline_mb"] < 400, outcome
    assert outcome["seconds"] < 30, outcome


def test_the_row_bound_is_read_from_the_footer(monkeypatch, tmp_path):
    module = load_local("fileIndex")
    path = tmp_path / "p.parquet"
    pq.write_table(module.to_table([{"relative_key": "/a"}, {"relative_key": "/b"}]), path)

    class S3:
        def get_object(self, **kwargs):
            return {"Body": io.BytesIO(path.read_bytes())}
    monkeypatch.setattr(module, "FILE_INDEX_ROWS_LIMIT", 1)
    with pytest.raises(module.FileIndexTooLarge):
        module.read_file_index_table(S3(), "b", "loc/")
    with pytest.raises(module.FileIndexTooLarge):
        module.merge_file_index_table(None, [], [], [{"relative_key": "/a"}, {"relative_key": "/b"}])


def test_the_bounds_fit_the_commit_function():
    module = load_local("fileIndex")
    assert module.FILE_INDEX_ROWS_LIMIT == 4_000_000
    assert module.FILE_INDEX_READ_BYTES_LIMIT == 1024 ** 3
