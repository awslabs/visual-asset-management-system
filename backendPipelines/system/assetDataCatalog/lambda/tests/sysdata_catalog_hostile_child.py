#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Child process of the hostile-file tests: extract one prepared file against a fake S3 and print one JSON line
with the outcome, the wall time and the process's peak resident memory. Run as
``python sysdata_catalog_hostile_child.py <file> <relativeFileKey> <table JSON> [seconds] [mode]``."""

import json
import os
import resource
import shutil
import sys
import tempfile
import time

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, LAMBDA_DIR)
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

import catalogExtract  # noqa: E402
from catalogWrites import catalog_stamp  # noqa: E402



def peak_resident_mb() -> int:
    """The process's peak resident memory since its exec (``VmHWM``; ``ru_maxrss`` would carry the forking
    parent's peak into the child)."""
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) // 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024

class _Body:
    def __init__(self, path):
        self.handle = open(path, "rb")

    def read(self, count=-1):
        return self.handle.read(count)

    def close(self):
        self.handle.close()


class FakeS3:
    def __init__(self, path):
        self.path = path

    def head_object(self, **kwargs):
        return {"ContentLength": os.path.getsize(self.path), "ETag": '"e"', "VersionId": "v1"}

    def get_object(self, **kwargs):
        return {"Body": _Body(self.path)}

    def put_object(self, **kwargs):
        body = kwargs["Body"]
        if not isinstance(body, (bytes, bytearray)):
            body.read()
        return {"VersionId": "pv"}


def main():
    path, relative_key, table_json = sys.argv[1], sys.argv[2], sys.argv[3]
    seconds = float(sys.argv[4]) if len(sys.argv) > 4 else 60.0
    mode = sys.argv[5] if len(sys.argv) > 5 else "extract"
    table = json.loads(table_json)
    item = {"relativeFileKey": relative_key, "versionId": "v1", "mode": mode, "tableNames": [table["name"]],
            "size": os.path.getsize(path)}
    run = {"runId": "r1", "runKey": "k" * 12, "assetRoot": "a1/", "bucketName": "b", "executionId": "e1"}
    workdir = tempfile.mkdtemp(prefix="hostile-")
    limits = catalogExtract.Limits(seconds=seconds)
    start = time.monotonic()
    try:
        result = catalogExtract.extract_item(FakeS3(path), item, run, catalog_stamp("db1", "a1", "u1", "e1"), workdir,
                                             limits, document={"tables": [table]},
                                             context={"databaseId": "db1", "assetId": "a1", "schemaHash": "0" * 64})
        outcome = {"status": result["status"], "reason": result.get("reason"),
                   "rows": sum(t["rows"] for t in result["tables"])}
    except BaseException as error:  # noqa: BLE001 - the test asserts no error escapes
        outcome = {"status": "RAISED", "reason": type(error).__name__}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    outcome["seconds"] = round(time.monotonic() - start, 2)
    outcome["maxrss_mb"] = peak_resident_mb()
    print(json.dumps(outcome))


if __name__ == "__main__":
    main()
