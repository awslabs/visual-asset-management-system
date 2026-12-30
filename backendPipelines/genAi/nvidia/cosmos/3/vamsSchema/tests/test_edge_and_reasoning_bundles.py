#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The registration bundles of the Cosmos3-Edge tier and the Cosmos 3 reasoning mode.

`edge` registers `nvidia-cosmos3-edge` with Text-to-Video (default), Text-to-Image, Image-to-Video and
Reasoning, and no video-input generation template (the Edge generator takes no video). `nano` gains a
Reasoning template. `nano-reason` and `edge-reason` register reasoning-first pipelines whose built-in
workflow takes one input file and whose default template is Reasoning, so an upload trigger on that
workflow runs reasoning on the uploaded file. Validated with the backend's own execution validator.
"""

import glob
import json
import os
import re

import pytest

from common.workflows import executionValidation as ev

_SCHEMA_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_BARE_PLACEHOLDER = re.compile(r'(?<!")\{\{\w+\}\}(?!")')
_REASONING_ALLOW = ["*.mp4", "*.mov", "*.jpg", "*.jpeg", "*.png", "*.webp"]
# The pipeline id each bundle is registered under (cosmos3-construct.ts).
_PIPELINE_IDS = {"edge": "nvidia-cosmos3-edge", "edge-reason": "nvidia-cosmos3-edge-reason",
                 "nano-reason": "nvidia-cosmos3-nano-reason", "nano": "nvidia-cosmos3-nano"}


def _load(bundle):
    root = os.path.join(_SCHEMA_ROOT, bundle)
    with open(os.path.join(root, "pipeline.json"), encoding="utf-8") as handle:
        pipeline = json.load(handle)
    with open(os.path.join(root, "workflow.json"), encoding="utf-8") as handle:
        workflow = json.load(handle)
    templates = {}
    for path in sorted(glob.glob(os.path.join(root, "templates", "*.json"))):
        with open(path, encoding="utf-8") as handle:
            template = json.load(handle)
        templates[template["templateId"]] = template
    return pipeline, workflow, templates


def _body(template):
    return json.loads(_BARE_PLACEHOLDER.sub("0", template["configBody"]))


def _validate(workflow, pipeline, template, selected):
    effective = ev.resolve_effective_pipeline_config(
        pipeline.get("systemConfig") or {}, template.get("overrides"))
    errors, _ = ev.validate_execution(
        workflow.get("systemConfig") or {},
        [{"pipelineId": "p", "pipelineDatabaseId": "GLOBAL", "systemConfig": effective}],
        selected, {"outputAssetId": "asset1", "outputDatabaseId": "db1"})
    return errors


_VIDEO = {"assetId": "asset1", "databaseId": "db1", "relativeFileKey": "/scene.mp4"}
_IMAGE = {"assetId": "asset1", "databaseId": "db1", "relativeFileKey": "/frame.png"}


@pytest.mark.unit
class TestEdgeBundle:

    def test_edge_ships_the_four_templates_and_no_video_input_generation(self):
        _p, _w, templates = _load("edge")
        modes = {_body(t)["TASK_MODE"]: tid for tid, t in templates.items()}
        assert set(modes) == {"text2video", "text2image", "image2video", "reasoner"}
        assert all(_body(t)["MODEL_VARIANT"] == "edge" for t in templates.values())

    def test_text_to_video_is_the_default_template(self):
        _p, workflow, templates = _load("edge")
        defaults = [tid for tid, t in templates.items() if t.get("isDefault")]
        assert defaults == ["cosmos3-edge-text2video"]
        assert workflow["triggers"][0]["defaultTemplateIds"] == {
            "GLOBAL:nvidia-cosmos3-edge": "cosmos3-edge-text2video"}

    def test_edge_frame_tags_default_to_121(self):
        _p, _w, templates = _load("edge")
        for tid in ("cosmos3-edge-text2video", "cosmos3-edge-image2video"):
            tag = next(x for x in templates[tid]["tagSchema"] if x["tagKey"] == "NUM_FRAMES")
            assert tag["default"] == 121, tid
        assert all(x["tagKey"] != "NUM_FRAMES" for x in templates["cosmos3-edge-text2image"]["tagSchema"])

    def test_the_built_in_edge_workflow_serves_the_text_templates(self):
        pipeline, workflow, templates = _load("edge")
        assert _validate(workflow, pipeline, templates["cosmos3-edge-text2video"], []) == []
        assert _validate(workflow, pipeline, templates["cosmos3-edge-text2image"], []) == []


@pytest.mark.unit
class TestReasoningTemplates:

    @pytest.mark.parametrize("bundle,template_id", [
        ("nano", "cosmos3-nano-reasoning"), ("edge", "cosmos3-edge-reasoning"),
        ("nano-reason", "cosmos3-nano-reason"), ("edge-reason", "cosmos3-edge-reason")])
    def test_reasoning_takes_one_video_or_image(self, bundle, template_id):
        pipeline, _w, templates = _load(bundle)
        template = templates[template_id]
        assert _body(template)["TASK_MODE"] == "reasoner"
        effective = ev.resolve_effective_pipeline_config(
            pipeline.get("systemConfig") or {}, template.get("overrides"))
        assert effective["inputFileArity"] == "one"
        assert effective["inputFileFilters"]["allow"] == _REASONING_ALLOW

    @pytest.mark.parametrize("bundle,template_id", [
        ("nano", "cosmos3-nano-reasoning"), ("edge", "cosmos3-edge-reasoning")])
    def test_the_reasoning_template_of_a_generator_runs_from_an_input_file_workflow(self, bundle, template_id):
        pipeline, workflow, templates = _load(bundle)
        input_workflow = {"systemConfig": dict(workflow["systemConfig"], inputFileArity="one")}
        for selected in ([_VIDEO], [_IMAGE]):
            assert _validate(input_workflow, pipeline, templates[template_id], selected) == []

    def test_the_reasoning_prompt_is_optional(self):
        # An upload trigger supplies no tag values, so a required prompt would make it unlaunchable.
        for bundle in ("nano", "edge", "nano-reason", "edge-reason"):
            _p, _w, templates = _load(bundle)
            for template in templates.values():
                if _body(template)["TASK_MODE"] != "reasoner":
                    continue
                prompt = next(x for x in template["tagSchema"] if x["tagKey"] == "PROMPT")
                assert prompt["required"] is False


@pytest.mark.unit
class TestReasoningFirstBundles:

    @pytest.mark.parametrize("bundle,variant", [("nano-reason", "nano-reason"), ("edge-reason", "edge-reason")])
    def test_the_built_in_workflow_takes_one_file_and_reasons_by_default(self, bundle, variant):
        pipeline, workflow, templates = _load(bundle)
        assert pipeline["systemConfig"]["inputFileArity"] == "one"
        assert workflow["systemConfig"]["inputFileArity"] == "one"
        (template_id, template), = templates.items()
        assert template.get("isDefault") is True
        assert _body(template) == {"MODEL_VARIANT": variant, "TASK_MODE": "reasoner",
                                   "DISABLE_GUARDRAILS": 0, "PROMPT": "{{PROMPT}}"}
        for selected in ([_VIDEO], [_IMAGE]):
            assert _validate(workflow, pipeline, template, selected) == []

    @pytest.mark.parametrize("bundle", ["nano-reason", "edge-reason"])
    def test_the_upload_trigger_selects_the_reasoning_template_and_ships_off(self, bundle):
        _p, workflow, templates = _load(bundle)
        (trigger,) = workflow["triggers"]
        assert trigger["triggerType"] == "fileUpload"
        assert trigger["enabled"] is False
        assert trigger["inputFileFilters"]["allow"] == _REASONING_ALLOW
        assert trigger["defaultTemplateIds"] == {f"GLOBAL:{_PIPELINE_IDS[bundle]}": next(iter(templates))}

    def test_the_reasoning_first_workflows_refuse_a_run_without_a_file(self):
        for bundle in ("nano-reason", "edge-reason"):
            pipeline, workflow, templates = _load(bundle)
            assert _validate(workflow, pipeline, next(iter(templates.values())), []), bundle
