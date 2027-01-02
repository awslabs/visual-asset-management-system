#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Child process of the ranged-read memory test: extracts a sparse multi-GiB MCAP object through the real
``extract_item`` with the whole-file bound scaled down, under a capped address space, against a fake S3 that
generates each range on demand. Prints one JSON line. Run as
``python sysdata_catalog_range_child.py <object GiB> <headroom MiB> <mode>``; mode ``control`` first asks for more
memory than the cap and must fail, proving the cap applies."""

import dataclasses
import json
import os
import resource
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ.setdefault("ASSET_AUXILIARY_BUCKET_NAME", "aux")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from sysdata_catalog_harness import stub_custom_logging  # noqa: E402

stub_custom_logging()
import catalogExtract  # noqa: E402
from catalogWrites import catalog_stamp  # noqa: E402
from sysdata_catalog_range_fixtures import GIB, FakeRangeS3, sparse_mcap  # noqa: E402

TABLE = {"name": "t", "source": "extract", "format": "mcap", "location": "bag/", "match": ["*.mcap"],
         "topics": ["/t"], "columns": [{"name": "n", "type": "int"}]}


def virtual_bytes() -> int:
    with open("/proc/self/statm") as handle:
        return int(handle.read().split()[0]) * resource.getpagesize()


def peak_resident_mb() -> int:
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) // 1024
    return 0


def main() -> int:
    gib, headroom, mode = float(sys.argv[1]), int(sys.argv[2]) * 1024 * 1024, sys.argv[3]
    obj = sparse_mcap(messages_before=100, messages_after=100, filler_bytes=int(gib * GIB))
    client = FakeRangeS3(obj, track_bodies=False)
    item = {"relativeFileKey": "/bag/big.mcap", "versionId": "v1", "mode": "extract", "tableNames": ["t"],
            "size": obj.size}
    run = {"runId": "r1", "runKey": "k" * 12, "assetRoot": "a1/", "bucketName": "b", "executionId": "e1"}
    limits = dataclasses.replace(catalogExtract.FARGATE_LIMITS, max_file_bytes=64 * 1024 * 1024,
                                 range_max_bytes=64 * GIB, range_seconds=600.0)
    workdir = tempfile.mkdtemp(prefix="range-")
    base = virtual_bytes()
    resource.setrlimit(resource.RLIMIT_AS, (base + headroom, base + headroom))
    outcome = {"memoryError": False, "objectBytes": obj.size}
    try:
        if mode == "control":
            bytearray(headroom * 2)
        result = catalogExtract.extract_item(client, item, run, catalog_stamp("db1", "a1", "u1", "e1"), workdir,
                                             limits, document={"tables": [TABLE]},
                                             context={"databaseId": "db1", "assetId": "a1", "schemaHash": "0" * 64})
        outcome.update(status=result["status"], reason=result.get("reason"),
                       rows=sum(t["rows"] for t in result["tables"]), messages=result["fileIndexRow"].get("message_count"))
    except MemoryError:
        outcome["memoryError"] = True
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    outcome.update(requests=len(client.gets), fetchedBytes=sum(
        int(g["Range"].split("-")[1]) - int(g["Range"].split("=")[1].split("-")[0]) + 1 for g in client.gets),
        maxrssMb=peak_resident_mb())
    print(json.dumps(outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main())
