#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Child process of the file_index scale test: write a previous part of N rows, then read, merge and write it the
way prepare_commit does, and print the merge's wall time and the process's peak resident memory as JSON.
Run as ``python sysdata_catalog_file_index_child.py <rows> <work directory>``."""

import json
import os
import resource
import sys
import time

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, LAMBDA_DIR)

import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

import fileIndex  # noqa: E402


class _S3:
    def __init__(self, path):
        self.path, self.puts = path, []

    def get_object(self, **kwargs):
        return {"Body": open(self.path, "rb")}

    def put_object(self, **kwargs):
        kwargs["Body"].read()
        self.puts.append(kwargs["Key"])
        return {"VersionId": "v"}


def main():
    rows, workdir = int(sys.argv[1]), sys.argv[2]
    path = os.path.join(workdir, "previous.parquet")
    keys = pa.array(["/folder/sub/file-%08d.csv" % i for i in range(rows)])
    columns = {name: pa.nulls(rows, field.type) for name, field in zip([n for n, _ in fileIndex.FILE_INDEX_COLUMNS],
                                                                     fileIndex.SCHEMA)}
    columns["relative_key"] = keys
    columns["database_id"] = pa.array(["db1"] * rows)
    columns["version_id"] = pa.array(["Abcdefghijklmnopqrstuvwxyz012345"] * rows)
    columns["schema_hash"] = pa.array(["a" * 64] * rows)
    pq.write_table(pa.table(columns, schema=fileIndex.SCHEMA), path, compression="snappy")
    del keys, columns
    baseline = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    s3 = _S3(path)
    start = time.monotonic()
    previous = fileIndex.read_file_index_table(s3, "b", "loc/")
    merged = fileIndex.merge_file_index_table(previous, ["/folder/sub/file-00000001.csv"],
                                              ["/folder/sub/file-00000002.csv"],
                                              [{"relative_key": "/new.csv", "database_id": "db1"}])
    fileIndex.write_file_index_table(s3, "b", "a1/catalog/tables/file_index/kkkkkkkkkkkk/", merged, {})
    print(json.dumps({"rows": merged.num_rows, "seconds": round(time.monotonic() - start, 2),
                      "baseline_mb": baseline,
                      "maxrss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}))


if __name__ == "__main__":
    main()
