# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The SHIPPED catalog bundle, registered by the REAL importer (a lesson from #1125): it carries no unknown key, its
workflow saves, it launches the selection shapes the catalog launcher sends, refuses the others, and declares no
metadata input (the catalog reads none, so the run manifest must carry none)."""

import json
from pathlib import Path

import pytest

from backend.backend.common.workflows import executionValidation as ev
from backend.backend.common.workflows import vamsSchemaImport as vsi
from backend.backend.models.pipelines import CreatePipelineRequestModel
from backend.backend.models.workflows import CreateWorkflowRequestModel

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[5]
BUNDLE_DIR = REPO_ROOT / "backendPipelines" / "system" / "assetDataCatalog" / "vamsSchema"
WORKFLOW_ID = "system-asset-data-catalog"
GLOBAL = "GLOBAL"
ID_OVERRIDES = {"pipelineId": WORKFLOW_ID, "pipelineDatabaseId": GLOBAL, "workflowId": WORKFLOW_ID,
                "workflowDatabaseId": GLOBAL}
METADATA_INPUT_KEYS = ("assetMetadata", "fileMetadata", "fileAttributes", "databaseMetadata", "assetFileMetadata",
                       "metadataSchema")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _bundle():
    return {"pipeline": _read(BUNDLE_DIR / "pipeline.json"), "workflow": _read(BUNDLE_DIR / "workflow.json"),
            "templates": [_read(p) for p in sorted((BUNDLE_DIR / "templates").glob("*.json"))]}


def _records():
    requests = vsi.build_import_requests(_bundle(), {"lambdaName": "vamsExecuteAssetDataCatalogPipeline"},
                                         dict(ID_OVERRIDES))
    by_kind = {request["kind"]: request for request in requests}
    pipeline = CreatePipelineRequestModel(**by_kind["pipeline"]["createBody"])
    workflow = CreateWorkflowRequestModel(**by_kind["workflow"]["createBody"])
    record = {"databaseId": GLOBAL, "pipelineId": WORKFLOW_ID, "pipelineDatabaseId": GLOBAL,
              "pipelineName": pipeline.pipelineName, "enabled": True, "archived": False, "isSystem": True,
              "executionConfig": dict(pipeline.executionConfig), "systemConfig": dict(pipeline.systemConfig)}
    return record, dict(workflow.systemConfig)


PIPELINE, WORKFLOW_CONFIG = _records()


def _launch(paths):
    inputs = [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": path} for path in paths]
    errors, _grouping = ev.validate_execution(WORKFLOW_CONFIG, [PIPELINE], inputs)
    return errors


def test_the_bundle_has_no_unknown_key_and_the_workflow_saves():
    assert vsi.unknown_bundle_keys(_bundle()) == []
    errors, warnings = ev.validate_workflow_save(WORKFLOW_CONFIG, [PIPELINE])
    assert errors == [] and warnings == []


@pytest.mark.parametrize("paths", [["/"], ["/data/x.csv"], ["/bag/a.mcap"]])
def test_the_launcher_selection_shapes_launch(paths):
    assert not _launch(paths)


@pytest.mark.parametrize("paths", [["/data/"], ["/a.csv", "/b.csv"], ["/x.previewFile.csv"]])
def test_other_selection_shapes_are_refused(paths):
    assert _launch(paths)


def test_no_metadata_input_is_requested():
    for config in (PIPELINE["systemConfig"], WORKFLOW_CONFIG):
        inputs = config.get("metadataInputs") or {}
        assert inputs, "metadataInputs must be declared, or the importer stores every input as requested"
        for key in METADATA_INPUT_KEYS:
            assert inputs.get(key) is False, key
