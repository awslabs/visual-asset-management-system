#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The state the catalog state machine carries stays far below the 256 KiB Step Functions limit at a large plan, and
one run plans at most its item cap (the rest are left for a later run, never failed).

Only locations and counts travel in state (spec 7.2); the plan items go to the auxiliary bucket. These tests plan a
large asset (many files, many folders, so many inferred tables) and measure the gate-to-commit state and the
largest Map child input the ItemSelector builds (item, run, ids, auxRunPrefix and schema).
"""

import json

import pytest

from sysdata_catalog_fixtures import csv_bytes
from test_sysdata_catalog_resolve_schema_task import AUX, PLAN, world  # noqa: F401 (fixture)

pytestmark = pytest.mark.unit

STATE_LIMIT = 256 * 1024
CSV = csv_bytes(["a", "b", "c"], [["1", "2", "x"], ["3", "4", "y"]])
FILES = 3000
FOLDERS = 300


def _child_input(result, item):
    """The Map child input: the ItemSelector of the state machine (assetDataCatalog-construct.ts)."""
    return {"item": item, "run": result["run"], "databaseId": result["databaseId"], "assetId": result["assetId"],
            "changeUserId": result.get("changeUserId", ""), "workflowExecutionId": result["workflowExecutionId"],
            "auxRunPrefix": result["auxRunPrefix"], "schema": result["schema"]}


def _put_large_asset(world, files=FILES):  # noqa: F811
    for n in range(files):
        world.put(f"a1/folder{n % FOLDERS:03d}/sub/file{n:05d}.csv", CSV)


def test_a_large_plan_keeps_the_state_and_each_child_input_small(world):  # noqa: F811
    world.module.RUN_ITEMS_MAX = FILES
    _put_large_asset(world)
    result = world.run()
    assert "outcome" not in result, result.get("outcome")
    items = world.items()
    assert result["itemCount"] == len(items) == FILES
    assert result["leftForLaterRun"] == 0
    state_bytes = len(json.dumps(result).encode())
    assert state_bytes < STATE_LIMIT // 8, state_bytes
    largest = max(len(json.dumps(_child_input(result, item)).encode()) for item in items)
    assert largest < STATE_LIMIT // 8, largest
    # The keys the state machine reads are bucket-relative and in the auxiliary bucket.
    assert result["planBucket"] == AUX and result["planKey"] == PLAN + "items.json"
    assert result["mapResultKeyPrefix"] == PLAN + "map-results/"


def test_files_past_the_item_cap_are_left_for_a_later_run(world):  # noqa: F811
    assert world.module.RUN_ITEMS_MAX == load_default()
    _put_large_asset(world, files=FILES)
    result = world.run()
    cap = world.module.RUN_ITEMS_MAX
    items = world.items()
    assert result["itemCount"] == len(items) == cap
    assert result["leftForLaterRun"] == result["counts"]["leftForLaterRun"] == FILES - cap
    later = world.read_json(PLAN + "left-for-later-run.json")
    assert later["skippedTotal"] == FILES - cap
    assert len(later["skipped"]) == min(FILES - cap, 1000)
    assert {entry["reason"] for entry in later["skipped"]} == {"leftForLaterRun"}
    planned = {item["relativeFileKey"] for item in items}
    assert not planned & {entry["relativeFileKey"] for entry in later["skipped"]}
    assert "outcome" not in result
    assert len(json.dumps(result).encode()) < STATE_LIMIT // 8


def test_a_plan_under_the_cap_leaves_nothing(world):  # noqa: F811
    _put_large_asset(world, files=20)
    result = world.run()
    assert result["itemCount"] == 20 and result["leftForLaterRun"] == 0
    assert world.read_json(PLAN + "left-for-later-run.json") == {"skipped": [], "skippedTotal": 0}


def load_default():
    from sysdata_catalog_harness import load_local
    return load_local("catalogConstants").RUN_ITEMS_MAX_DEFAULT
