#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Memory of a ranged read of a sparse 2.5 GiB MCAP object under a capped address space. The cap is smaller than the
object, so any reader that held the object, or grew with it, would fail; a control run asks for more than the cap and
must fail, which proves the cap applies."""

import json
import os
import subprocess
import sys

import pytest

pytestmark = [
    pytest.mark.unit,
    # The child reads /proc/self/statm and sets RLIMIT_AS, which exist on Linux only.
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc and RLIMIT_AS (Linux)"),
]

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sysdata_catalog_range_child.py")
GIB = 1024 ** 3


def run_child(object_gib, headroom_mib, mode):
    done = subprocess.run([sys.executable, CHILD, str(object_gib), str(headroom_mib), mode], capture_output=True,
                          text=True, timeout=900)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_multi_gib_object_is_read_in_a_flat_window_under_an_address_space_cap_below_its_size():
    outcome = run_child(2.5, 400, "run")
    assert outcome["memoryError"] is False and outcome["status"] == "ok", outcome
    assert outcome["messages"] == 200 and outcome["rows"] == 200
    assert outcome["objectBytes"] > 2.5 * GIB
    # Every byte was fetched about once (never more than the budget factor) and in ranges, in bounded requests.
    assert 0.9 * outcome["objectBytes"] <= outcome["fetchedBytes"] <= 1.05 * outcome["objectBytes"]
    assert outcome["requests"] >= outcome["objectBytes"] // (16 * 1024 * 1024)
    assert outcome["maxrssMb"] < 300
    # Flat: an object eight times larger peaks within 40 MiB of a small one.
    small = run_child(0.3, 400, "run")
    assert outcome["maxrssMb"] - small["maxrssMb"] < 40, (small, outcome)


def test_control_the_limit_bites():
    assert run_child(0.1, 300, "control")["memoryError"] is True
