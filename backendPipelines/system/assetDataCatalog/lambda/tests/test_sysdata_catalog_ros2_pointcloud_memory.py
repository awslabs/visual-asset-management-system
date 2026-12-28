#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Hostile PointCloud2 messages under a capped address space: a lying size allocates nothing, and a cloud at a modest
cap fits. A control run asks for more than the cap and must fail, which proves the limit applies."""

import json
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sysdata_catalog_pointcloud_child.py")


def run_child(mode, headroom_mib):
    done = subprocess.run([sys.executable, CHILD, str(headroom_mib), mode], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_hostile_sizes_allocate_nothing_and_a_cap_sized_cloud_fits():
    outcome = run_child("run", 600)
    assert outcome["memoryError"] is False and outcome["decoded"] == 200_000
    assert "accepted" not in outcome["hostile"] and len(outcome["hostile"]) == 7


def test_control_the_limit_bites():
    assert run_child("control", 200)["memoryError"] is True
