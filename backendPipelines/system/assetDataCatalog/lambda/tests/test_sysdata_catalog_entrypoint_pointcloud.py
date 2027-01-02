#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The real entry script runs the real ``pointCloud`` handler on a tiny bag (a subprocess, as the container starts it)."""

import pytest

from sysdata_catalog_db3_fixtures import mcap_of
from sysdata_catalog_entrypoint_world import BUCKET, run_entrypoint
from sysdata_catalog_pointcloud_fixtures import XYZ_F32, cloud_cdr, xyz_f32

pytestmark = pytest.mark.unit

PREFIX = "base/a1/.vams-catalog/ros2/run-1/"
KEY = "base/a1/bags/one.mcap"
ENV = {
    "CATALOG_ROS2_ENABLED_KINDS": "pointCloud",
    "CATALOG_ROS2_POINTCLOUD_MAX_POINTS": "1000", "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS": "10",
    "CATALOG_ROS2_POINTCLOUD_MAX_BYTES": str(10 * 1024 * 1024), "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS": "60",
}


def test_the_point_cloud_handler_runs_through_the_entry_script(tmp_path):
    bag = mcap_of([("/lidar", "sensor_msgs/msg/PointCloud2",
                    [(1_000_000_000, cloud_cdr(XYZ_F32, xyz_f32([(1, 2, 3), (4, 5, 6)])))])])
    request = {"kind": "pointCloud", "run": "run-1", "databaseId": "db1", "assetId": "a1",
               "source": {"bucket": BUCKET, "key": KEY, "versionId": "filled-in"},
               "outputBucket": BUCKET, "outputPrefix": PREFIX}
    code, produced, stderr = run_entrypoint(tmp_path, request, {KEY: bag}, ENV)
    assert code == 0, stderr[-2000:]
    result = produced["result"]
    assert result is not None, stderr[-2000:]
    assert (result["status"], result["reason"]) == ("succeeded", ""), result
    assert result["stats"]["clouds"] == 1 and result["stats"]["points"] == 2
    assert sorted(produced["outputs"]) == [PREFIX + "index.json", PREFIX + "t001-lidar/000001-1000000000.las"]
