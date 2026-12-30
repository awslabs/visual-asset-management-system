# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The reconcile tool's `index-backfill` step and the usage metrics index sync agree (#3103, L9-D2).

The tool (infra/deploymentDataMigration/v2.7_to_v2.8/upgrade/usage_metrics_reconcile.py) sends counter rows to the
sync function as DynamoDB stream records. This test feeds the records the tool builds into the sync's own
planner, so a change to either side that breaks the hand-off fails here (the tool's tests use a fake function;
the sync's tests build their own records).
"""

import importlib.util
import os
import pathlib
import sys
from unittest.mock import patch

import pytest

from backend.tests.handlers.usageMetrics.test_usageMetricsIndexSync import _load as load_sync

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.7_to_v2.8" / "upgrade"
TOOLS_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "tools"


def _load_tool():
    sys.path.insert(0, str(UPGRADE_DIR))
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        with patch.dict(sys.modules):
            for name in ("usage_metrics_common", "usage_metrics_reconcile"):
                spec = importlib.util.spec_from_file_location(name, UPGRADE_DIR / f"{name}.py")
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
            return sys.modules["usage_metrics_reconcile"]
    finally:
        sys.path.remove(str(UPGRADE_DIR))
        sys.path.remove(str(TOOLS_DIR))


@pytest.fixture(scope="module")
def tool():
    return _load_tool()


@pytest.fixture(scope="module")
def sync():
    return load_sync()


ROWS = [
    {"pk": "A#db1#a1", "sk": "#A", "dlCount": 3, "favCount": 1, "lastDlAt": "2026-12-01T10:00:00.000Z"},
    {"pk": "A#db1#a1", "sk": "F#/x.glb", "dlCount": 2},
]


def test_the_sync_plans_one_document_update_per_row_the_tool_sends(tool, sync):
    records = [tool.stream_record(row, f"backfill-{n}") for n, row in enumerate(ROWS)]
    updates = sync.plan_updates(records, "assets", "files")
    by_index = {u.index: u for u in updates}
    assert set(by_index) == {"assets", "files"}
    asset, file = by_index["assets"], by_index["files"]
    assert asset.sequence_numbers == ["backfill-0"] and file.sequence_numbers == ["backfill-1"]
    assert asset.fields["num_um_dl_count"] == 3 and asset.fields["num_um_fav_count"] == 1
    assert file.fields["num_um_dl_count"] == 2
    assert len(asset.ids) == 2  # the live document, then the archived one


def test_the_tool_sends_only_rows_the_sync_would_plan(tool, sync):
    rows = ROWS + [
        {"pk": "A#db1#a1", "sk": "F#sha256:" + "ab" * 32, "dlCount": 1},
        {"pk": "A#db1#a1", "sk": "F#/moved.glb", "movedTo": "F#/x.glb"},
        {"pk": "D#db1", "sk": "#D", "favCount": 1},
    ]
    sent = [row for row in rows if tool.indexable(row)]
    assert [(r["pk"], r["sk"]) for r in sent] == [(r["pk"], r["sk"]) for r in ROWS]
    planned = sync.plan_updates([tool.stream_record(r, f"s{n}") for n, r in enumerate(rows)], "assets", "files")
    assert len(planned) == len(sent)
