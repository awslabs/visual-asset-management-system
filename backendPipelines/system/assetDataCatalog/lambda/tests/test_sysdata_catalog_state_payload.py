#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The state the catalog state machine carries stays far below the 256 KiB Step Functions limit at a large plan.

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


def test_a_large_plan_keeps_the_state_and_each_child_input_small(world):  # noqa: F811
    for n in range(FILES):
        world.put(f"a1/folder{n % FOLDERS:03d}/sub/file{n:05d}.csv", CSV)
    result = world.run()
    assert "outcome" not in result, result.get("outcome")
    items = world.items()
    assert result["itemCount"] == len(items) == FILES
    state_bytes = len(json.dumps(result).encode())
    assert state_bytes < STATE_LIMIT // 8, state_bytes
    largest = max(len(json.dumps(_child_input(result, item)).encode()) for item in items)
    assert largest < STATE_LIMIT // 8, largest
    # The keys the state machine reads are bucket-relative and in the auxiliary bucket.
    assert result["planBucket"] == AUX and result["planKey"] == PLAN + "items.json"
    assert result["mapResultKeyPrefix"] == PLAN + "map-results/"
