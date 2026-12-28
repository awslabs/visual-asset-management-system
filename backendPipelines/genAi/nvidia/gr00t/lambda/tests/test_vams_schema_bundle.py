#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Consistency checks on the GR00T N1.7 fine-tune vamsSchema bundle (vamsSchemaN1.7).

Execute-time validation reads the WORKFLOW record's assetScope, so this asset-level pipeline only
runs when its workflow bundle declares the matching whole-asset scope."""

import os
import json

import pytest

_SCHEMA_ROOT = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "vamsSchemaN1.7"))


def _load(name):
    with open(os.path.join(_SCHEMA_ROOT, name), encoding="utf-8") as handle:
        return json.load(handle)


@pytest.mark.unit
class TestGr00tBundle:
    def test_whole_asset_pipeline_has_whole_asset_workflow_scope(self):
        pipeline_scope = _load("pipeline.json")["systemConfig"]["assetScope"]
        workflow_scope = _load("workflow.json")["systemConfig"]["assetScope"]
        assert pipeline_scope.get("wholeAsset") is True
        assert workflow_scope["wholeAssetAllowed"] is True

    def test_workflow_arity_and_metadata_match_the_pipeline(self):
        pipeline_config = _load("pipeline.json")["systemConfig"]
        workflow_config = _load("workflow.json")["systemConfig"]
        assert workflow_config["inputFileArity"] == pipeline_config["inputFileArity"]
        assert workflow_config["metadataInputs"] == pipeline_config["metadataInputs"]


_N1_7_ROOT = _SCHEMA_ROOT


def _load_from(root, name):
    with open(os.path.join(root, name), encoding="utf-8") as handle:
        return json.load(handle)


def _templates(root):
    folder = os.path.join(root, "templates")
    return {name: _load_from(folder, name) for name in sorted(os.listdir(folder)) if name.endswith(".json")}


@pytest.mark.unit
class TestGr00tN17Bundle:
    """The GR00T N1.7 bundle (vamsSchemaN1.7), the only GR00T bundle since v2.8.0 removed GR00T N1.5."""

    def test_ids_and_names(self):
        assert _load("pipeline.json")["pipelineName"] == "NVIDIA Gr00t N1.7 3B Fine-Tuning"
        assert _load("workflow.json")["workflowName"] == "NVIDIA Gr00t N1.7 3B Fine-Tuning"
        assert {t["templateId"] for t in _templates(_N1_7_ROOT).values()} == {
            "gr00t-n1-7-finetune-default", "gr00t-n1-7-evaluate-default"}

    def test_no_text_offers_the_removed_n1_5_pipeline(self):
        texts = [_load(name)["description"] for name in ("pipeline.json", "workflow.json")]
        texts += [t["inputInstructions"] for t in _templates(_N1_7_ROOT).values()]
        for text in texts:
            assert "nvidia-gr00t-finetune-n1-5-3b" not in text and "Deprecated" not in text
    def test_the_default_fine_tune_is_upstreams_single_gpu_example(self):
        template = _templates(_N1_7_ROOT)["gr00t-n1-7-finetune-default.json"]
        body = json.loads(template["configBody"])
        assert template["isDefault"] is True
        assert (body["mode"], body["maxSteps"], body["batchSize"], body["saveSteps"]) == ("finetune", "2000", "32", "1000")
        assert (body["modalityConfig"], body["embodimentTag"]) == ("so100", "new_embodiment")
        assert body["baseModelPath"] == "nvidia/GR00T-N1.7-3B"
        assert not {"dataConfig", "videoBackend", "loraRank"} & set(body)

    def test_instructions_name_every_groot_key_the_n1_7_run_reads(self):
        import test_base_model_allowlist  # noqa: F401  (sets the environment the lambda module reads at import)
        import vamsExecuteGr00tFinetunePipeline as lam

        text = _templates(_N1_7_ROOT)["gr00t-n1-7-finetune-default.json"]["inputInstructions"]
        for key in lam.N1_7_METADATA_MAPPINGS:
            assert key in text
        assert len(text) <= 4096
