# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A later step's manifest carries `inputAssets` too, read by the interim step when the step starts, as step
1's is at launch: the live asset record by key and the quarantine block's answer for each input asset. An entry
an earlier step's output shadows keeps its asset, so it keeps its record. A read that fails leaves the values
None and the step goes ahead.
"""

import json
import sys
from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.workflows.test_interimPipelineTracking import ipt  # noqa: E402
from tests.common.fileAttributionFakes import AttributionAssetTable, asset_row  # noqa: E402

al = sys.modules['common.assetLocations']
fa = sys.modules['common.fileAttribution']
pytestmark = pytest.mark.unit

BODY = {
    "workflowExecutionId": "EXEC1",
    "workflowExecutionS3InputOutputBucket": "runbkt",
    "outputFilesPrefix": "pipelines/p1/EXEC1/files/",
    "nextPipelineManifestS3Key": "in/EXEC1/pipeline2/manifest.json",
    "nextPipelineInputFileFilters": {"allow": ["*.usd"]},
    "nextPipelineInputFileArity": "multi",
}
ROW = {"inputAssetFileKey": "/a1/scene.usd", "databaseId": "db", "assetId": "a1", "s3Bucket": "abkt",
       "assetRootS3Key": "a1/", "versionId": "iv1"}
LISTING = [{"key": "pipelines/p1/EXEC1/files/scene.usd", "relativePath": "/scene.usd", "versionId": "ov1",
            "fileSize": 1, "contentType": ""}]


def _asset(**fields):
    return {**asset_row("db", "a1", "reg-1", "a1/", "abkt"), "assetName": "Pump", **fields}


def _prepare(asset_table, quarantine):
    inputs_table = MagicMock(query=MagicMock(return_value={"Items": [ROW]}))
    captured = {}
    put_object = MagicMock(side_effect=lambda **kw: captured.update({kw["Key"]: kw["Body"]}))
    asset_name = ipt.asset_storage_table_name
    with patch.object(ipt.dynamodb, "Table",
                      side_effect=lambda name: asset_table if name == asset_name else inputs_table), \
            patch.object(ipt.s3c, "put_object", put_object), \
            patch.object(ipt.eo, "list_current_output_files", return_value=LISTING), \
            patch.object(ipt, "quarantine_blocks_asset", side_effect=quarantine):
        ipt.prepare_next_pipeline(BODY)
    return json.loads(captured[BODY["nextPipelineManifestS3Key"]].decode("utf-8"))


@pytest.fixture(autouse=True)
def _ready(monkeypatch):
    al.clear_nested_locations_cache()
    monkeypatch.setattr(fa, "index_ready", lambda name: True)
    yield
    al.clear_nested_locations_cache()


def test_a_shadowed_entry_keeps_its_assets_record():
    table = AttributionAssetTable([_asset(isDistributable=True)])
    asked = []

    def quarantine(database_id, asset_id):
        asked.append((database_id, asset_id))
        return False

    envelope = _prepare(table, quarantine)

    assert envelope["inputFiles"][0]["bucket"] == "runbkt"
    assert envelope["inputAssets"] == [{"databaseId": "db", "assetId": "a1", "assetName": "Pump",
                                        "isDistributable": True, "quarantineBlocked": False}]
    assert asked == [("db", "a1")]
    # One read by key of the live record.
    assert ("get_item", {"databaseId": "db", "assetId": "a1"}, {}) in table.reads


def test_the_state_is_read_again_for_the_step():
    envelope = _prepare(AttributionAssetTable([_asset(isDistributable=False)]), lambda d, a: True)
    assert envelope["inputAssets"][0]["isDistributable"] is False
    assert envelope["inputAssets"][0]["quarantineBlocked"] is True


def test_an_asset_no_longer_in_the_live_table_has_no_record():
    assert _prepare(AttributionAssetTable([]), lambda d, a: False)["inputAssets"] == []


def test_a_read_that_fails_does_not_fail_the_step():
    table = AttributionAssetTable([_asset(isDistributable=True)])

    def quarantine(database_id, asset_id):
        raise RuntimeError("throttled")

    envelope = _prepare(table, quarantine)
    assert envelope["inputAssets"] == [{"databaseId": "db", "assetId": "a1", "assetName": "Pump",
                                        "isDistributable": True, "quarantineBlocked": None}]
