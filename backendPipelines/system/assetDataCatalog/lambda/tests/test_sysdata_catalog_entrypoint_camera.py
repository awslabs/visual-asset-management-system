#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The real entry script runs the real ``camera`` handler on a tiny bag (a subprocess, as the container starts it)."""

import pytest

from sysdata_catalog_camera_fixtures import IMAGE, SECOND, image_message, mcap_bag
from sysdata_catalog_entrypoint_world import BUCKET, run_entrypoint

pytestmark = pytest.mark.unit

PREFIX = "base/a1/.vams-catalog/ros2/run-1/"
KEY = "base/a1/bags/one.mcap"
ENV = {"CATALOG_ROS2_ENABLED_KINDS": "camera", "CATALOG_ROS2_CAMERA_MAX_FRAMES": "100",
       "CATALOG_ROS2_CAMERA_MAX_PIXELS": "1000000", "CATALOG_ROS2_CAMERA_MAX_BYTES": "10000000",
       "CATALOG_ROS2_CAMERA_MAX_SECONDS": "60"}


def test_the_camera_handler_runs_through_the_entry_script(tmp_path):
    frames = [(SECOND * (i + 1), image_message(8, 1, "mono8", b"M" * 8, step=8)) for i in range(2)]
    request = {"kind": "camera", "run": "run-1", "databaseId": "db1", "assetId": "a1",
               "source": {"bucket": BUCKET, "key": KEY, "versionId": "filled-in"},
               "outputBucket": BUCKET, "outputPrefix": PREFIX}
    code, produced, stderr = run_entrypoint(tmp_path, request, {KEY: mcap_bag([("/cam/front", IMAGE, frames)])}, ENV)
    assert code == 0, stderr[-2000:]
    result = produced["result"]
    assert result is not None, stderr[-2000:]
    assert (result["status"], result["reason"]) == ("succeeded", ""), result
    assert result["stats"]["framesWritten"] == 2
    assert any(key.endswith(".png") for key in produced["outputs"]), sorted(produced["outputs"])
