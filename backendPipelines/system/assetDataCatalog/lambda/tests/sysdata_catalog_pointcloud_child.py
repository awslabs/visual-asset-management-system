#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Child process of the point-cloud memory test: imports the decoder, caps its address space, then feeds it hostile
messages. Prints one JSON line. Run as ``python sysdata_catalog_pointcloud_child.py <headroom MiB> <mode>``."""

import json
import os
import resource
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ.setdefault("ASSET_AUXILIARY_BUCKET_NAME", "aux")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from sysdata_catalog_harness import stub_custom_logging  # noqa: E402

stub_custom_logging()
import ros2PointCloud as pc  # noqa: E402
from sysdata_catalog_pointcloud_fixtures import XYZ_F32, cloud_cdr, handwritten_cdr, xyz_f32  # noqa: E402


def virtual_bytes() -> int:
    with open("/proc/self/statm") as handle:
        return int(handle.read().split()[0]) * resource.getpagesize()


class Deadline:
    def check(self):
        pass

    def charge(self, size):
        pass


def hostile():
    yield handwritten_cdr(2 ** 32 - 1, 2 ** 32 - 1, XYZ_F32, 12, 12, 0)
    yield handwritten_cdr(65535, 65535, XYZ_F32, 12, 12, 0)
    yield handwritten_cdr(1, 2 ** 31, XYZ_F32, 4096, 4096, 0)
    yield handwritten_cdr(1, 1, XYZ_F32 * 100, 12, 12, 12, data=b"\x00" * 12, field_count_claim=2 ** 31)
    yield handwritten_cdr(1, 1, XYZ_F32, 12, 12, 2 ** 32 - 1, data=b"\x00" * 12)
    yield handwritten_cdr(2 ** 20, 2 ** 20, XYZ_F32, 12, 2 ** 32 - 1, 2 ** 31)
    yield os.urandom(1 << 16)


def main() -> int:
    headroom = int(sys.argv[1]) * 1024 * 1024
    mode = sys.argv[2]
    points = 200_000
    # Everything the child needs is built before the limit is set; only the decoder runs under it.
    blob = cloud_cdr(XYZ_F32, xyz_f32([(i, i, i) for i in range(points)]))
    cases = list(hostile())
    base = virtual_bytes()
    resource.setrlimit(resource.RLIMIT_AS, (base + headroom, base + headroom))
    outcome = {"hostile": [], "decoded": 0, "memoryError": False}
    try:
        if mode == "control":
            bytearray(headroom * 2)             # proves the limit bites
        for case in cases:
            try:
                message = pc.parse_message(case)
                pc.check_layout(message, 20_000_000)
                outcome["hostile"].append("accepted")
            except pc.MessageSkipped as skip:
                outcome["hostile"].append(skip.reason)
        message = pc.parse_message(blob)
        pc.check_layout(message, points)
        cloud = pc.Cloud()
        pc.decode_into(cloud, blob, message, pc.build_layout(message), Deadline())
        outcome["decoded"] = len(cloud)
    except MemoryError:
        outcome["memoryError"] = True
    print(json.dumps(outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main())
