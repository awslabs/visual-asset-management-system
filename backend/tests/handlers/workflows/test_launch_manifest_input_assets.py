# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Step 1's manifest carries `inputAssets`: each input asset's name and whether VAMS would hand out its
content (the asset record's `isDistributable` and the quarantine block's answer), so a pipeline reads neither
the asset table nor the compliance state table. A quarantine state that cannot be read leaves the answer None
and the launch goes ahead: only a pipeline that needs the answer refuses. Runs the handler through the launch
harness of `test_envelope_combination_matrix`.
"""

from unittest.mock import patch

import pytest

from backend.tests import envelopeMatrixFixtures as fx
from backend.tests.handlers.workflows import test_envelope_combination_matrix as matrix

MOD = fx.MOD
pytestmark = pytest.mark.unit


def _launch(selection, quarantine):
    pipelines = [matrix._pipeline("p1", {}, "multi", "lambda-sync")]
    launch = matrix._Launch(matrix._workflow({}, pipelines), pipelines, fx.LAUNCH_SELECTIONS[selection])
    real_record = fx.asset_record

    def record(database_id, asset_id):
        return {**real_record(database_id, asset_id), "isDistributable": asset_id == "a1"}

    with patch.object(fx, "asset_record", side_effect=record), \
            patch(f"{MOD}.quarantine_blocks_asset", side_effect=quarantine):
        launch.run()
    return launch


def test_the_first_manifest_names_each_input_asset_and_whether_vams_serves_it():
    asked = []

    def quarantine(database_id, asset_id):
        asked.append((database_id, asset_id))
        return asset_id == "a2"

    launch = _launch("twoAssets", quarantine)

    assert launch.status == 200, launch.body
    assert launch.first_manifest()["inputAssets"] == [
        {"databaseId": "db1", "assetId": "a1", "assetName": "a1", "isDistributable": True,
         "quarantineBlocked": False},
        {"databaseId": "db1", "assetId": "a2", "assetName": "a2", "isDistributable": False,
         "quarantineBlocked": True},
    ]
    assert asked == [("db1", "a1"), ("db1", "a2")]


def test_a_quarantine_state_that_cannot_be_read_does_not_fail_the_launch():
    def quarantine(database_id, asset_id):
        raise RuntimeError("throttled")

    launch = _launch("oneFile", quarantine)

    assert launch.status == 200, launch.body
    assert launch.first_manifest()["inputAssets"] == [
        {"databaseId": "db1", "assetId": "a1", "assetName": "a1", "isDistributable": True,
         "quarantineBlocked": None}]
