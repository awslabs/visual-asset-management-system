#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Child process of the camera memory test: extract one prepared bag with the address space capped a fixed amount
above what the process holds after its imports, and print one JSON line with the outcome and the growth in peak
resident memory. Run as ``python sysdata_catalog_camera_child.py <bag> <kind> <max pixels> <headroom MiB>``."""

import json
import os
import resource
import sys

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, LAMBDA_DIR)
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

import catalogCameraExtract as camera  # noqa: E402


def status_kib(field: str) -> int:
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            if line.startswith(field + ":"):
                return int(line.split()[1])
    return 0


def main() -> None:
    path, kind, max_pixels, headroom = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    before_hwm = status_kib("VmHWM")
    limit = (status_kib("VmSize") + headroom * 1024) * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    sink = camera.MemorySink()
    outcome = {"memoryError": False}
    try:
        report = camera.extract_camera_images(path, os.path.getsize(path), kind, sink, "out",
                                              camera.CameraLimits(max_pixels=max_pixels))
        outcome.update(status=report["status"], frames=report["framesWritten"],
                       skipped={t["topic"]: t["skipped"] for t in report["topics"]})
    except MemoryError:
        outcome["memoryError"] = True
    outcome["peakGrowthMiB"] = (status_kib("VmHWM") - before_hwm) // 1024
    print(json.dumps(outcome))


main()
