# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A later step's manifest says whether that step's configuration is a caller-supplied override body
(`customTemplateOverrideUsed`), read by the interim step from the input-configuration row executeWorkflow
persisted for it at launch. With no row, or a row that records no answer, the key is left out, which a
pipeline reads as not known.
"""

import json
import sys
from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.workflows.test_interimPipelineTracking import ipt  # noqa: E402
from tests.common.fileAttributionFakes import AttributionAssetTable, asset_row  # noqa: E402

al = sys.modules['common.assetLocations']
fa = sys.modules['common.fileAttribution']

BODY = {
    "workflowExecutionId": "EXEC1",
    "workflowExecutionS3InputOutputBucket": "runbkt",
    "outputFilesPrefix": "pipelines/p1/EXEC1/files/",
    "nextPipelineManifestS3Key": "in/EXEC1/pipeline2/manifest.json",
    "nextPipelineExecutionId": "PEXEC2",
    "nextPipelineInputFileFilters": {"allow": ["*.mp4"]},
    "nextPipelineInputFileArity": "multi",
}
ROW = {"inputAssetFileKey": "/a1/clip.mp4", "databaseId": "db", "assetId": "a1", "s3Bucket": "abkt",
       "assetRootS3Key": "a1/", "versionId": "iv1"}
LISTING = [{"key": "pipelines/p1/EXEC1/files/clip.mp4", "relativePath": "/clip.mp4", "versionId": "ov1",
            "fileSize": 1, "contentType": ""}]


def _prepare(configuration_item, body=BODY):
    """The next step's manifest, with ``configuration_item`` as its input-configuration row (None: no row)."""
    asset_table = AttributionAssetTable([asset_row("db", "a1", "reg-1", "a1/", "abkt")])
    inputs_table = MagicMock(query=MagicMock(return_value={"Items": [ROW]}))
    configuration_table = MagicMock()
    configuration_table.get_item.return_value = {} if configuration_item is None else {"Item": configuration_item}
    tables = {ipt.asset_storage_table_name: asset_table,
              ipt.pipeline_execution_input_configuration_table: configuration_table}
    captured = {}
    put_object = MagicMock(side_effect=lambda **kw: captured.update({kw["Key"]: kw["Body"]}))
    with patch.object(ipt.dynamodb, "Table", side_effect=lambda name: tables.get(name, inputs_table)), \
            patch.object(ipt.s3c, "put_object", put_object), \
            patch.object(ipt.eo, "list_current_output_files", return_value=LISTING):
        ipt.prepare_next_pipeline(body)
    return json.loads(captured[body["nextPipelineManifestS3Key"]].decode("utf-8")), configuration_table


@pytest.fixture(autouse=True)
def _ready(monkeypatch):
    al.clear_nested_locations_cache()
    monkeypatch.setattr(fa, "index_ready", lambda name: True)
    yield
    al.clear_nested_locations_cache()


@pytest.mark.unit
@pytest.mark.parametrize("override_used", [True, False])
def test_the_recorded_answer_reaches_the_manifest(override_used):
    manifest, table = _prepare({"pipelineExecutionId": "PEXEC2", "recordType": "configuration",
                                "customTemplateOverrideUsed": override_used})
    assert manifest["customTemplateOverrideUsed"] is override_used
    table.get_item.assert_called_once_with(Key={"pipelineExecutionId": "PEXEC2", "recordType": "configuration"})


@pytest.mark.unit
@pytest.mark.parametrize("item", [None, {"pipelineExecutionId": "PEXEC2", "recordType": "configuration"},
                                  {"customTemplateOverrideUsed": "false"}])
def test_without_a_recorded_answer_the_key_is_left_out(item):
    manifest, _ = _prepare(item)
    assert "customTemplateOverrideUsed" not in manifest


@pytest.mark.unit
def test_without_a_next_pipeline_execution_id_nothing_is_read():
    body = {k: v for k, v in BODY.items() if k != "nextPipelineExecutionId"}
    manifest, table = _prepare({"customTemplateOverrideUsed": True}, body=body)
    assert "customTemplateOverrideUsed" not in manifest and not table.get_item.called
