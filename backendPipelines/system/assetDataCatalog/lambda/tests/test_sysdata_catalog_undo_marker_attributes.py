#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The undo lists name every waiting-run marker attribute the backend writes on the ASSET record (per-asset micro-batching): the send stamps and the next-run attributes of per-asset micro-batching."""

import ast
import pathlib

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

STATE = (pathlib.Path(__file__).resolve().parents[5] / "backend" / "backend" / "handlers" / "addon"
         / "assetDataCatalog" / "dataCatalogState.py")


def _backend_marker_attributes():
    tree = ast.parse(STATE.read_text())
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("NEXT_WHOLE_ASSET_ATTRIBUTES", "PENDING_LAUNCH_SENT_AT"):
                values[node.targets[0].id] = ast.literal_eval(node.value)
    return {values["PENDING_LAUNCH_SENT_AT"], *values["NEXT_WHOLE_ASSET_ATTRIBUTES"]}


def test_every_marker_attribute_is_undoable_with_its_type():
    attributes = _backend_marker_attributes()
    assert attributes == {"pendingLaunchSentAt", "nextWholeAssetRunId", "nextWholeAssetReason", "nextSince",
                          "nextLaunchSentAt"}
    guarded = load_local("guardedCommit")
    validation = load_local("itemValidation")
    assert attributes <= set(guarded.UNDO_ATTRIBUTES)
    assert all(validation.UNDO_VALUE_TYPES.get(name) is str for name in attributes)
