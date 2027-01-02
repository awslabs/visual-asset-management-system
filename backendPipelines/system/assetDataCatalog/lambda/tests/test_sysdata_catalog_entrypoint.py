#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The catalog image's entry script starts the ROS 2 job so that its handlers are the ones the job runs.

Regression of the live defect where every job ended ``handlerNotAvailable``: the script ran ``python -m ros2Job``, so
the module ran as ``__main__`` while the handler modules registered into a second import named ``ros2Job``. The tests
below start the real script in a subprocess (``sysdata_catalog_entrypoint_world.py``) with a handler registered by
a module that imports ``ros2Job`` by its package name, as every real handler does."""

import os
import re

import pytest

from sysdata_catalog_entrypoint_world import BUCKET, LAMBDA_DIR, SCRIPT, entry_command, run_entrypoint

pytestmark = pytest.mark.unit

PREFIX = "base/a1/.vams-catalog/ros2/run-1/"
KEY = "base/a1/bags/one.mcap"
POINT_CLOUD_ENV = {
    "CATALOG_ROS2_ENABLED_KINDS": "pointCloud",
    "CATALOG_ROS2_POINTCLOUD_MAX_POINTS": "1000", "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS": "10",
    "CATALOG_ROS2_POINTCLOUD_MAX_BYTES": str(10 * 1024 * 1024), "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS": "60",
}


def request(kind="pointCloud", key=KEY):
    return {"kind": kind, "run": "run-1", "databaseId": "db1", "assetId": "a1",
            "source": {"bucket": BUCKET, "key": key, "versionId": "filled-in"},
            "outputBucket": BUCKET, "outputPrefix": PREFIX}


def test_a_handler_registered_by_package_name_is_the_one_the_script_runs(tmp_path):
    code, produced, stderr = run_entrypoint(tmp_path, request(), {KEY: b"x"}, POINT_CLOUD_ENV,
                                            handler_modules=["fixture_ros2_handler"])
    assert code == 0, stderr[-2000:]
    result = produced["result"]
    assert result is not None, stderr[-2000:]
    assert (result["status"], result["reason"]) == ("succeeded", ""), result
    assert result["stats"] == {"ran": True}
    assert list(produced["outputs"]) == [PREFIX + "fixture.txt"]


def test_a_kind_with_no_handler_is_still_refused_not_run(tmp_path):
    """Control: with no fixture module the registry is genuinely empty on this branch, so the answer is the honest
    ``handlerNotAvailable`` and the test above proves the fixture is what ran."""
    code, produced, stderr = run_entrypoint(tmp_path, request(kind="conversion"), {KEY: b"x"},
                                            {**POINT_CLOUD_ENV, "CATALOG_ROS2_ENABLED_KINDS": "conversion",
                                             "CATALOG_ROS2_CONVERSION_MAX_BYTES": "1048576",
                                             "CATALOG_ROS2_CONVERSION_MAX_SECONDS": "60"},
                                            handler_modules=["fixture_ros2_handler"])
    assert code == 0, stderr[-2000:]
    assert produced["result"]["reason"] in ("handlerNotAvailable", "paramsInvalid")


def test_the_script_runs_no_module_that_the_pipeline_also_imports():
    """The class of mistake behind the defect: a module started with ``python -m <name>`` and also imported as
    ``<name>``. Every ``python -m`` line of the script names a module no other module imports."""
    text = open(SCRIPT, encoding="utf-8").read()
    started = set(re.findall(r"python -m (\w+)", text))
    assert {"fargateExtract"} <= started       # the batch extractor entry is checked too
    for name in sorted(started):
        importers = []
        for module in sorted(os.listdir(LAMBDA_DIR)):
            if not module.endswith(".py") or module == f"{name}.py":
                continue
            body = open(os.path.join(LAMBDA_DIR, module), encoding="utf-8").read()
            if re.search(rf"^\s*(import {name}\b|from {name} import )", body, re.MULTILINE):
                importers.append(module)
        assert importers == [], (name, importers)


def test_the_ros2_branch_of_the_script_imports_the_module_by_its_package_name():
    command = entry_command()
    assert "python -m ros2Job" not in command
    assert "import" in command and "ros2Job" in command and "main()" in command


def test_python_dash_m_ros2job_still_reaches_the_registered_handlers(tmp_path):
    """Defence in depth: the module itself hands over to the copy the handlers register into, so even the old way of
    starting it (`python -m ros2Job`) runs them."""
    code, produced, stderr = run_entrypoint(tmp_path, request(), {KEY: b"x"}, POINT_CLOUD_ENV,
                                            handler_modules=["fixture_ros2_handler"], command="python -m ros2Job")
    assert code == 0, stderr[-2000:]
    assert produced["result"]["status"] == "succeeded" and produced["result"]["stats"] == {"ran": True}
