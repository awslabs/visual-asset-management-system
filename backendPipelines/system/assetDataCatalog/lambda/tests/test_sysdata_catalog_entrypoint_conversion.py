#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The real entry script runs the real ``conversion`` handler on a tiny bag (a subprocess, as the container starts it)."""

import pytest

from sysdata_catalog_db3_fixtures import db3_bytes, standard_recording
from sysdata_catalog_entrypoint_world import BUCKET, run_entrypoint

pytestmark = pytest.mark.unit

PREFIX = "base/a1/.vams-catalog/ros2/run-1/"
KEY = "base/a1/bags/one.db3"
ENV = {
    "CATALOG_ROS2_ENABLED_KINDS": "conversion",
    "CATALOG_ROS2_CONVERSION_MAX_BYTES": str(10 * 1024 * 1024), "CATALOG_ROS2_CONVERSION_MAX_SECONDS": "60",
}


def test_the_conversion_handler_runs_through_the_entry_script(tmp_path):
    request = {"kind": "conversion", "run": "run-1", "databaseId": "db1", "assetId": "a1",
               "source": {"bucket": BUCKET, "key": KEY, "versionId": "filled-in"},
               "outputBucket": BUCKET, "outputPrefix": PREFIX, "params": {"operation": "convert"}}
    code, produced, stderr = run_entrypoint(tmp_path, request, {KEY: db3_bytes(standard_recording())}, ENV)
    assert code == 0, stderr[-2000:]
    result = produced["result"]
    assert result is not None, stderr[-2000:]
    assert (result["status"], result["reason"]) == ("succeeded", ""), result
    assert result["stats"]["messages"] == 9 and result["stats"]["verified"] is True
    assert sorted(produced["outputs"]) == [PREFIX + "converted/one.mcap", PREFIX + "index.json"]
