# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog pipeline's shipped template against core's tag-schema validator and renderer. The rendered bodies
are validated against the pipeline's own template schema in the pipeline's test suite (jsonschema is not a
backend dependency)."""

import json
from pathlib import Path

import pytest

from backend.backend.common.workflows import templateResolution as tres
from backend.backend.common.workflows import templateTagSchema as tts
from backend.backend.common.workflows import templateTags

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[5]
PIPELINE_ROOT = REPO_ROOT / "backendPipelines" / "system" / "assetDataCatalog"
BUNDLE = PIPELINE_ROOT / "vamsSchema"
TEMPLATE = json.loads((BUNDLE / "templates" / "system-asset-data-catalog-default.json").read_text())
PIPELINE = json.loads((BUNDLE / "pipeline.json").read_text())
TEMPLATE_ID = "system-asset-data-catalog-default"
ROW = {"templateId": TEMPLATE_ID, "configBody": TEMPLATE["configBody"], "configFormat": TEMPLATE["configFormat"],
       "allowCustomEdit": TEMPLATE["allowCustomEdit"]}


def resolve(tags):
    params = {"templateId": TEMPLATE_ID, "templateTags": tags}
    return tres.resolve_pipeline_config(PIPELINE["systemConfig"], ROW, TEMPLATE["tagSchema"], params)


def test_the_tag_schema_is_valid_and_its_keys_are_not_reserved():
    assert tts.validate_tag_schema(TEMPLATE["tagSchema"]) == []
    for entry in TEMPLATE["tagSchema"]:
        assert entry["tagKey"] not in templateTags.SYSTEM_TAG_NAMES


def test_a_launcher_run_renders_its_reason_and_run_id():
    errors, result = resolve([{"key": "reason", "value": "upload"}, {"key": "runId", "value": "r-1"}])
    assert errors == []
    assert result["renderedConfig"] == '{"schemaVersion":1,"reason":"upload","runId":"r-1"}'


def test_a_direct_run_renders_the_defaults():
    errors, result = resolve([])
    assert errors == []
    assert result["renderedConfig"] == '{"schemaVersion":1,"reason":"direct","runId":""}'


def test_an_unknown_reason_is_refused():
    errors, result = resolve([{"key": "reason", "value": "bogus"}])
    assert errors and result is None


def test_a_custom_template_override_is_refused():
    params = {"templateId": TEMPLATE_ID, "templateTags": [], "customTemplateOverride": "{}"}
    errors, result = tres.resolve_pipeline_config(PIPELINE["systemConfig"], ROW, TEMPLATE["tagSchema"], params)
    assert errors == ["this pipeline does not allow a custom template override"] and result is None
