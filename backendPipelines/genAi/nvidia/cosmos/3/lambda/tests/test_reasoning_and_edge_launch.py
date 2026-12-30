#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Launch-side rules of the Cosmos 3 reasoning mode and the Cosmos3-Edge tier.

The prompt of a reasoning run is read in a fixed order: the template's PROMPT tag, then COSMOS3_PROMPT
and COSMOS_REASON_PROMPT on the input file, then the same two keys on the asset. COSMOS_REASON_PROMPT is
the key the Cosmos Reason pipeline reads, so metadata written for it keeps working on Cosmos 3. A
reasoning-first registration (`nano-reason`, `edge-reason`) always reasons on its input file.

openPipeline refuses an Edge frame count outside 50-150 and a mode Edge does not offer, before the
state machine provisions a GPU; the container checks the same rules with constants this file pins to
the gate's.
"""

import ast
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CONTAINER_DIR = os.path.normpath(os.path.join(_LAMBDA_DIR, "..", "container"))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_launch_time_setting_validation as launch  # noqa: E402  (stubs, environment, helpers)
import test_manifest_refactor as refactor  # noqa: E402


def _handle(config, file_md=None, asset_md=None):
    """Run vamsExecute with the given input configuration and metadata; return the openPipeline payload."""
    base = refactor.TestVamsExecuteCosmos3Pipeline()
    mod = base._load()
    envelope = {"schemaVersion": 1, "metadata": {"VAMS": {
        "fileMetadata": file_md or {}, "assetMetadata": asset_md or {}}}}
    s3 = base._s3_reader(base._manifest(), envelope, config)
    body = base._body()
    body.pop("inputParameters", None)
    body.pop("inputMetadata", None)
    invoke = MagicMock(return_value={"StatusCode": 200})
    with patch.object(mod, "s3_client", s3), patch.object(mod.lambda_client, "invoke", invoke):
        resp = mod.lambda_handler({"body": json.dumps(body)}, MagicMock())
    assert resp["statusCode"] == 200, resp
    return json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))


REASON = {"MODEL_VARIANT": "edge-reason", "TASK_MODE": "reasoner"}


@pytest.mark.unit
class TestReasoningPromptOrder:

    def test_the_template_prompt_wins(self):
        payload = _handle({**REASON, "PROMPT": "from the template"},
                          file_md={"COSMOS3_PROMPT": "f3", "COSMOS_REASON_PROMPT": "fr"},
                          asset_md={"COSMOS3_PROMPT": "a3", "COSMOS_REASON_PROMPT": "ar"})
        assert payload["cosmosPrompt"] == "from the template"

    def test_file_cosmos3_prompt_is_next(self):
        payload = _handle({**REASON, "PROMPT": ""},
                          file_md={"COSMOS3_PROMPT": "f3", "COSMOS_REASON_PROMPT": "fr"},
                          asset_md={"COSMOS3_PROMPT": "a3", "COSMOS_REASON_PROMPT": "ar"})
        assert payload["cosmosPrompt"] == "f3"

    def test_file_cosmos_reason_prompt_beats_asset_metadata(self):
        payload = _handle(REASON, file_md={"COSMOS_REASON_PROMPT": "fr"},
                          asset_md={"COSMOS3_PROMPT": "a3", "COSMOS_REASON_PROMPT": "ar"})
        assert payload["cosmosPrompt"] == "fr"

    def test_asset_cosmos3_prompt_beats_asset_cosmos_reason_prompt(self):
        payload = _handle(REASON, asset_md={"COSMOS3_PROMPT": "a3", "COSMOS_REASON_PROMPT": "ar"})
        assert payload["cosmosPrompt"] == "a3"

    def test_asset_cosmos_reason_prompt_is_last(self):
        payload = _handle(REASON, asset_md={"COSMOS_REASON_PROMPT": "ar"})
        assert payload["cosmosPrompt"] == "ar"

    def test_no_prompt_leaves_it_to_the_container_default(self):
        assert _handle(REASON)["cosmosPrompt"] == ""

    def test_generation_runs_do_not_read_the_cosmos_reason_key(self):
        payload = _handle({"MODEL_VARIANT": "edge", "TASK_MODE": "text2video"},
                          asset_md={"COSMOS_REASON_PROMPT": "ar", "COSMOS3_PROMPT": "a3"})
        assert payload["cosmosPrompt"] == "a3"


@pytest.mark.unit
class TestReasoningVariants:

    @pytest.mark.parametrize("variant", ["nano-reason", "edge-reason"])
    def test_a_reasoning_first_variant_reasons_on_its_input_file(self, variant):
        payload = _handle({"MODEL_VARIANT": variant, "TASK_MODE": "text2video"})
        assert payload["taskMode"] == "reasoner"
        assert payload["inputS3AssetFilePath"] == "s3://abkt/xidM/clip.mp4"

    def test_a_metadata_mode_does_not_switch_a_reasoning_first_variant(self):
        payload = _handle({"MODEL_VARIANT": "nano-reason"}, asset_md={"COSMOS3_TASK_MODE": "transfer"})
        assert payload["taskMode"] == "reasoner"

    def test_the_nano_reasoning_template_runs_on_the_nano_registration(self):
        payload = _handle({"MODEL_VARIANT": "nano", "TASK_MODE": "reasoner"},
                          file_md={"COSMOS_REASON_PROMPT": "fr"})
        assert (payload["modelVariant"], payload["taskMode"], payload["cosmosPrompt"]) == (
            "nano", "reasoner", "fr")


def _open(**event):
    """Run openPipeline on an Edge text-to-video event with `event` applied; (response, start, fail)."""
    return launch._invoke(launch._event(**{"modelVariant": "edge", **event}))


@pytest.mark.unit
class TestOpenPipelineEdgeGate:

    @pytest.mark.parametrize("frames", ["200", 30, "151", 49])
    def test_an_edge_frame_count_outside_its_range_is_refused(self, frames):
        launch._assert_rejected_at_launch(
            launch._event(modelVariant="edge", cosmosNumFrames=frames),
            "between 50 and 150 on Cosmos3-Edge")

    @pytest.mark.parametrize("frames", ["", "50", 121, "150"])
    def test_an_edge_frame_count_inside_its_range_starts(self, frames):
        resp, start, _ = _open(cosmosNumFrames=frames)
        assert resp["statusCode"] == 200
        start.assert_called_once()

    def test_the_range_does_not_apply_to_nano(self):
        resp, start, _ = _open(modelVariant="nano", cosmosNumFrames="189")
        assert resp["statusCode"] == 200

    def test_edge_text_to_image_ignores_the_frame_count(self):
        resp, _, _ = _open(taskMode="text2image", cosmosNumFrames="189")
        assert resp["statusCode"] == 200

    def test_edge_video_to_video_is_refused(self):
        resp, start, _ = _open(taskMode="video2video", inputS3AssetFilePath="s3://b/a/clip.mp4")
        assert resp["statusCode"] == 400
        assert "does not offer the 'video2video' mode" in resp["body"]["message"]
        start.assert_not_called()

    def test_reasoning_needs_no_prompt_but_an_input_file(self):
        resp, start, _ = _open(modelVariant="edge-reason", taskMode="reasoner", cosmosPrompt="",
                               inputS3AssetFilePath="s3://b/a/clip.mp4")
        assert resp["statusCode"] == 200
        resp, _, _ = _open(modelVariant="edge-reason", taskMode="reasoner", cosmosPrompt="")
        assert resp["statusCode"] == 400
        assert "Input S3 URI is required" in resp["body"]["message"]


def _assigned_constants(path):
    """The module-level names assigned a literal in a source file, without importing it."""
    tree = ast.parse(open(path, encoding="utf-8").read())
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                continue
    return values


@pytest.mark.unit
class TestTheGateAgreesWithTheContainer:

    def test_edge_frame_range_and_modes_match(self):
        gate = _assigned_constants(os.path.join(_LAMBDA_DIR, "openPipeline.py"))
        inference = _assigned_constants(os.path.join(_CONTAINER_DIR, "inference.py"))
        entry = ast.parse(open(os.path.join(_CONTAINER_DIR, "__main__.py"), encoding="utf-8").read())
        edge_modes = next(
            node.value for node in entry.body if isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", "") == "EDGE_MODES")
        container_modes = tuple(
            e.value if isinstance(e, ast.Constant) else "reasoner" for e in edge_modes.elts)
        for name in ("EDGE_MIN_FRAMES", "EDGE_MAX_FRAMES", "EDGE_DEFAULT_FRAMES", "EDGE_VARIANTS"):
            assert gate[name] == inference[name], name
        assert gate["EDGE_MODES"] == container_modes
        assert inference["REASONER_MODE"] == "reasoner"
