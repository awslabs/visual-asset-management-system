#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The vamsSchema bundle of the catalog pipeline and the template schema its rendered bodies validate against."""

import ast
import json
import os

import jsonschema
import pytest

from sysdata_catalog_harness import LAMBDA_DIR, PIPELINE_ROOT, REPO_ROOT, load_local

pytestmark = pytest.mark.unit

BUNDLE_DIR = os.path.join(PIPELINE_ROOT, "vamsSchema")
TEMPLATE_PATH = os.path.join(BUNDLE_DIR, "templates", "system-asset-data-catalog-default.json")
SCHEMA_PATH = os.path.join(LAMBDA_DIR, "schema", "catalog-template-v1.json")


METADATA_INPUTS_OFF = {"assetMetadata": False, "fileMetadata": False, "fileAttributes": False,
                       "databaseMetadata": False, "assetFileMetadata": False, "metadataSchema": False}


def bundle(name):
    with open(os.path.join(BUNDLE_DIR, name), encoding="utf-8") as handle:
        return json.load(handle)


def template():
    with open(TEMPLATE_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def test_pipeline_bundle():
    p = bundle("pipeline.json")
    assert p["isSystem"] is True and p["category"] == "SYSTEM - Data Catalog"
    assert p["pipelineName"] == "SYSTEM - Asset Data Catalog Catalog"
    assert p["executionConfig"] == {"executionType": "Lambda", "waitForCallback": "Enabled",
                                    "taskTimeout": "21600", "taskHeartbeatTimeout": "", "lambda": {}}
    sc = p["systemConfig"]
    assert sc["inputFileArity"] == "one" and sc["assetScope"] == {"wholeAsset": True}
    assert sc["requireTemplate"] is True and sc["allowCustomTemplateOverride"] is False
    assert sc["inputFileFilters"] == {"allow": ["*"], "exclude": ["*.previewFile.*"]}
    assert "pipelineId" not in p  # ids come from VamsSchemaRegistration idOverrides
    assert sc["metadataInputs"] == METADATA_INPUTS_OFF


def test_workflow_bundle():
    w = bundle("workflow.json")
    assert w["isSystem"] is True and w["category"] == "SYSTEM - Data Catalog"
    sc = w["systemConfig"]
    assert sc["concurrencyRestriction"] == "perInputFileVersion"
    assert sc["outputTarget"] == {"locationType": "asset", "allowOverride": False}
    assert sc["assetScope"] == {"crossAssetAllowed": False, "singleAssetOnly": True, "wholeAssetAllowed": True,
                                "folderAllowed": False}
    assert w.get("triggers", []) == []
    assert sc["metadataInputs"] == METADATA_INPUTS_OFF  # the catalog reads no metadata, so the manifest carries none
    assert "allowWorkflowTriggerChaining" not in sc and "allowWorkflowTriggerChaining" not in w


def test_template():
    constants = load_local("catalogConstants")
    t = template()
    assert os.path.basename(TEMPLATE_PATH) == t["templateId"] + ".json"
    assert t["templateId"] == constants.CATALOG_TEMPLATE_ID
    assert t["isDefault"] is True and t["allowCustomEdit"] is False and t["configFormat"] == "json"
    assert t["configBody"] == '{"schemaVersion":1,"reason":"{{reason}}","runId":"{{runId}}"}'
    reason, run_id = t["tagSchema"]
    assert len(t["tagSchema"]) == 2
    assert reason["tagKey"] == "reason" and reason["type"] == "enum"
    assert reason["enumValues"] == list(constants.TEMPLATE_LAUNCH_REASONS)
    assert reason["required"] is False and reason["default"] == "direct"
    assert run_id["tagKey"] == "runId" and run_id["type"] == "string" and run_id["required"] is False
    assert run_id.get("default", "") == ""
    for entry in t["tagSchema"]:
        assert entry["label"] and entry["description"]


def test_tag_names_are_not_reserved():
    """Neither tag key is the value of a reserved name in core's templateTags (the SYSTEM_TAG_NAMES members are
    module constants holding the tag names)."""
    path = os.path.join(REPO_ROOT, "backend", "backend", "common", "workflows", "templateTags.py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    reserved = {node.value.value for node in tree.body
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and all(isinstance(t, ast.Name) and t.id.isupper() for t in node.targets)}
    assert "executionId" in reserved or len(reserved) > 20  # control: the constants were found
    for entry in template()["tagSchema"]:
        assert entry["tagKey"] not in reserved
        assert not entry["tagKey"].startswith("metadata_")


def _schema():
    with open(SCHEMA_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def _valid(body):
    jsonschema.validate(body, _schema())


def test_rendered_bodies_validate_against_the_template_schema():
    _valid({"schemaVersion": 1, "reason": "upload", "runId": "r-1"})
    _valid({"schemaVersion": 1, "reason": "direct", "runId": ""})
    for bad in ({"schemaVersion": 1, "reason": "bogus", "runId": ""},
                {"schemaVersion": 1, "reason": "direct", "runId": "", "extra": 1},
                {"schemaVersion": 1, "reason": "direct", "runId": "a b"},
                {"schemaVersion": 1, "reason": "direct", "runId": "x" * 65},
                {"schemaVersion": 2, "reason": "direct", "runId": ""}):
        with pytest.raises(jsonschema.ValidationError):
            _valid(bad)
