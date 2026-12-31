#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Child process of the file_index scale test, in two steps so the merge is measured alone:

* ``python sysdata_catalog_file_index_child.py build <rows> <path>`` writes a previous part of realistic width
  (a 60-character key, every string column filled, three topics per row), built in Arrow.
* ``python sysdata_catalog_file_index_child.py merge <path>`` runs the commit's streaming merge on it and prints
  the merged row count, the wall time and the process's peak resident memory as JSON.
"""

import json
import os
import resource
import sys
import time

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, LAMBDA_DIR)

import pyarrow as pa  # noqa: E402
import pyarrow.compute as pc  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

import fileIndex  # noqa: E402

KEY_PREFIX = "/data/some/long/folder/name/for/an/asset/file-"


def build(rows: int, path: str) -> None:
    index = pa.array(range(rows), pa.int64()).cast(pa.string())
    index = pc.utf8_lpad(index, 9, "0")
    columns = {}
    for (name, _), field in zip(fileIndex.FILE_INDEX_COLUMNS, fileIndex.SCHEMA):
        if name == "relative_key":
            columns[name] = pc.binary_join_element_wise(pa.scalar(KEY_PREFIX), index, pa.scalar(".mcap"),
                                                        pa.scalar(""))
        elif pa.types.is_string(field.type):
            columns[name] = pc.binary_join_element_wise(pa.scalar(name + "-value-xxxxxxxx-"), index, pa.scalar(""))
        elif pa.types.is_list(field.type):
            columns[name] = pa.array([["/topic/a", "/topic/b", "/topic/c"]] * rows, field.type)
        elif pa.types.is_timestamp(field.type):
            columns[name] = pa.array([1700000000000] * rows, pa.int64()).cast(field.type)
        else:
            columns[name] = pa.array([1] * rows, field.type)
    pq.write_table(pa.table(columns, schema=fileIndex.SCHEMA), path, compression="zstd")



def peak_resident_mb() -> int:
    """The process's peak resident memory since its exec (``VmHWM``; ``ru_maxrss`` would carry the forking
    parent's peak into the child)."""
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) // 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024

class _S3:
    def __init__(self, path):
        self.path = path

    def get_object(self, **kwargs):
        return {"Body": open(self.path, "rb")}

    def put_object(self, **kwargs):
        body = kwargs["Body"]
        while body.read(8 << 20):
            pass
        return {"VersionId": "v"}


def merge(path: str) -> None:
    baseline = peak_resident_mb()
    start = time.monotonic()
    new_rows = [{"relative_key": "/new/%04d.mcap" % k, "database_id": "d", "asset_id": "a", "version_id": "v"}
                for k in range(500)]
    record, rows = fileIndex.merge_file_index_streaming(
        _S3(path), "b", "a1/.vams-catalog/tables/file_index/old/", "a1/.vams-catalog/tables/file_index/new/",
        [KEY_PREFIX + "000000005.mcap"], [], new_rows, {}, root="a1/")
    print(json.dumps({"rows": rows, "seconds": round(time.monotonic() - start, 2), "baseline_mb": baseline,
                      "maxrss_mb": peak_resident_mb()}))


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build(int(sys.argv[2]), sys.argv[3])
    else:
        merge(sys.argv[2])
