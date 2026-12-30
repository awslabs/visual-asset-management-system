#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Cosmos3-Edge tier and the Cosmos 3 reasoning mode in the container.

Edge (`edge`) runs the Cosmos3-Edge checkpoint on the one GPU its job reserves. The reasoning mode
(`model_mode=reasoner`, video or image in, text out) runs on the Nano and Edge checkpoints, through the
Reasoning template of `nano` and `edge` or the reasoning-first registrations `nano-reason` and
`edge-reason`, and writes the JSON the Cosmos Reason pipeline writes, so a workflow or a reader of
that file keeps working when it moves to Cosmos 3.

The command-line assertions stub only the subprocess: the launch mode, the checkpoint and the sample
the framework reads are built by the real `run_inference`.
"""

import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

from conftest import ASSET_BUCKET, ASSET_ID, CONTAINER_DIR, base_definition

FILES_PREFIX = f"s3://{ASSET_BUCKET}/pipelines/cosmos3/JOB/output/E1/files/"
# The keys the Cosmos Reason pipeline writes (reason/container/__main__.py), `reasoning` optional.
REASON_KEYS = {"model", "modelSize", "inputFile", "timestamp", "systemPrompt", "userPrompt",
               "result", "jobLogs"}
REASON_FILE_NAME = re.compile(r"^(?P<stem>.+)_CosmosReason_\d{8}-\d{6}\.json$")


def load_inference():
    spec = importlib.util.spec_from_file_location(
        "cosmos3_container_inference_under_test", os.path.join(CONTAINER_DIR, "inference.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def inference(monkeypatch, tmp_path):
    """The real inference module with the framework subprocess replaced by a recorder.

    The recorder writes what the framework writes for the mode it was given: `reasoner_text.txt` for
    the reasoner, a video otherwise, under a per-sample folder as the framework does.
    """
    module = load_inference()
    monkeypatch.setattr(module, "SAMPLE_PATH", str(tmp_path / "sample.json"))
    calls = []

    def run_streaming(cmd, env=None, cwd=None, tail_lines=None):
        sample = json.loads(Path(cmd[cmd.index("-i") + 1]).read_text())
        output_dir = Path(cmd[cmd.index("-o") + 1]) / "sample"
        output_dir.mkdir(parents=True, exist_ok=True)
        if sample["model_mode"] == "reasoner":
            (output_dir / "reasoner_text.txt").write_text("A robot arm pours water into a cup.")
        else:
            (output_dir / "vision.mp4").write_bytes(b"video")
        calls.append({"cmd": cmd, "env": env, "sample": sample})
        return 0, "progress 100%\nSaved outputs"

    monkeypatch.setattr(module, "_run_streaming", run_streaming)
    module.calls = calls
    return module


def run(inference, tmp_path, **overrides):
    kwargs = dict(
        variant="edge", task_mode="", prompt="a robot arm on a workbench", negative_prompt="",
        num_frames=121, guidance=None, seed=0, input_file_path=None,
        output_dir=str(tmp_path / "out"), hf_home=str(tmp_path / "hf"), hf_token=None, num_gpus=1)
    kwargs.update(overrides)
    inference.run_inference(**kwargs)
    assert len(inference.calls) == 1
    return inference.calls[0]


# ============================ variants ============================

class TestVariants:

    def test_edge_variants_map_to_the_edge_checkpoint(self, inference):
        assert inference.VARIANT_CHECKPOINT["edge"] == "Cosmos3-Edge"
        assert inference.VARIANT_CHECKPOINT["edge-reason"] == "Cosmos3-Edge"
        assert inference.VARIANT_CHECKPOINT["nano-reason"] == "Cosmos3-Nano"

    def test_the_reasoning_first_variants_default_to_the_reasoner(self, inference):
        assert inference.VARIANT_DEFAULT_MODE["nano-reason"] == "reasoner"
        assert inference.VARIANT_DEFAULT_MODE["edge-reason"] == "reasoner"
        assert inference.VARIANT_DEFAULT_MODE["edge"] == "text2video"

    def test_edge_is_not_transfer_capable(self, inference, container):
        # The Edge generator has no video input (model card), so transfer stays on Nano and Super.
        assert inference.TRANSFER_CAPABLE_VARIANTS == {"nano", "super"}
        assert set(container.TRANSFER_CAPABLE_VARIANTS) == {"nano", "super"}


# ============================ Edge generation ============================

class TestEdgeGeneration:

    def test_edge_runs_single_gpu_without_torchrun(self, inference, tmp_path):
        call = run(inference, tmp_path)
        cmd = call["cmd"]
        assert cmd[:4] == ["python", "-u", "-m", "cosmos_framework.scripts.inference"]
        assert "--parallelism-preset=latency" in cmd
        assert cmd[cmd.index("--checkpoint-path") + 1] == "Cosmos3-Edge"
        assert "torchrun" not in cmd

    def test_edge_never_requests_a_resolution_tier(self, inference, tmp_path):
        # Without one the checkpoint's own 480 tier applies; a 720p request is never made.
        sample = run(inference, tmp_path)["sample"]
        assert "resolution" not in sample
        assert sample["model_mode"] == "text2video" and sample["num_frames"] == 121

    def test_edge_text_to_image_asks_for_one_frame(self, inference, tmp_path):
        sample = run(inference, tmp_path, task_mode="text2image", num_frames=189)["sample"]
        assert sample["model_mode"] == "text2image"
        assert sample["num_frames"] == 1

    @pytest.mark.parametrize("frames", [49, 151, 200, 30])
    def test_edge_refuses_a_frame_count_outside_its_range(self, inference, tmp_path, frames):
        with pytest.raises(ValueError, match=r"between 50 and 150 on Cosmos3-Edge"):
            run(inference, tmp_path, num_frames=frames)
        assert inference.calls == []

    @pytest.mark.parametrize("frames", [50, 121, 150])
    def test_edge_accepts_the_frame_counts_its_card_lists(self, inference, tmp_path, frames):
        assert run(inference, tmp_path, num_frames=frames)["sample"]["num_frames"] == frames

    def test_the_frame_range_is_edge_only(self, inference, tmp_path):
        # Nano keeps the frame counts it accepted before Edge existed.
        call = run(inference, tmp_path, variant="nano", num_frames=189, num_gpus=4)
        assert call["sample"]["num_frames"] == 189


# ============================ unchanged launch for the existing variants ============================

class TestExistingVariantsLaunchAsBefore:

    def test_nano_text_to_video_command_line(self, inference, tmp_path):
        call = run(inference, tmp_path, variant="nano", num_frames=93, num_gpus=4)
        out = str(tmp_path / "out")
        assert call["cmd"] == [
            "torchrun", "--nproc-per-node=4",
            "-m", "cosmos_framework.scripts.inference",
            "--parallelism-preset=throughput",
            "--dp-shard-size=4", "--dp-replicate-size=1", "--cp-size=1", "--cfgp-size=1",
            "-i", inference.SAMPLE_PATH, "-o", out,
            "--checkpoint-path", "Cosmos3-Nano", "--seed", "0", "--no-guardrails",
        ]
        assert call["sample"] == {"model_mode": "text2video", "prompt": "a robot arm on a workbench",
                                  "num_frames": 93, "seed": 0}

    def test_super_text_to_image_keeps_its_frame_value(self, inference, tmp_path):
        # Only Edge is given one frame for text2image; the Super checkpoint's sample is unchanged.
        call = run(inference, tmp_path, variant="super-text2image", task_mode="text2image",
                   num_frames=189, num_gpus=8)
        assert call["sample"]["num_frames"] == 189
        assert call["cmd"][call["cmd"].index("--checkpoint-path") + 1] == "Cosmos3-Super-Text2Image"


# ============================ the reasoner sample ============================

class TestReasonerSample:

    def test_nano_reasoning_shards_over_the_reserved_gpus(self, inference, tmp_path):
        call = run(inference, tmp_path, variant="nano-reason", num_gpus=4,
                   input_file_path=str(tmp_path / "clip.mp4"), prompt="")
        assert call["cmd"][:2] == ["torchrun", "--nproc-per-node=4"]
        assert "--dp-shard-size=4" in call["cmd"]
        assert call["cmd"][call["cmd"].index("--checkpoint-path") + 1] == "Cosmos3-Nano"

    def test_a_video_is_sampled_at_two_frames_a_second(self, inference, tmp_path):
        sample = run(inference, tmp_path, variant="edge-reason", prompt="What happens?",
                     input_file_path=str(tmp_path / "clip.mp4"))["sample"]
        assert sample == {"model_mode": "reasoner", "prompt": "What happens?", "seed": 0,
                          "vision_path": str(tmp_path / "clip.mp4"), "video_fps": 2.0}

    def test_a_mov_is_converted_to_mp4_because_the_framework_takes_only_mp4_video(self, inference, tmp_path, monkeypatch):
        # At the pinned framework a .mov sample fails with "Invalid vision extension: .mov". The reasoner
        # reads the same `mp4_vision_path` conversion as generation (`tests/test_cosmos3_mov_input.py`).
        ffmpeg = []

        def fake_run(cmd, **kwargs):
            ffmpeg.append(cmd)
            Path(cmd[-1]).write_bytes(b"mp4")
            return inference.subprocess.CompletedProcess(cmd, 0, "", "")
        monkeypatch.setattr(inference.subprocess, "run", fake_run)
        monkeypatch.setattr(inference, "VISION_WORK_DIR", str(tmp_path / "vision"))
        sample = run(inference, tmp_path, variant="edge-reason", prompt="What happens?",
                     input_file_path=str(tmp_path / "clip.MOV"))["sample"]
        assert sample["vision_path"] == str(tmp_path / "vision" / "clip.mp4")
        assert sample["video_fps"] == 2.0
        assert len(ffmpeg) == 1 and ffmpeg[0][ffmpeg[0].index("-c") + 1] == "copy"

    def test_a_mov_whose_streams_cannot_be_copied_is_transcoded(self, inference, tmp_path, monkeypatch):
        ffmpeg = []

        def fake_run(cmd, **kwargs):
            ffmpeg.append(cmd)
            if "copy" in cmd:
                return inference.subprocess.CompletedProcess(cmd, 1, "", "codec not supported in mp4")
            Path(cmd[-1]).write_bytes(b"mp4")
            return inference.subprocess.CompletedProcess(cmd, 0, "", "")
        monkeypatch.setattr(inference.subprocess, "run", fake_run)
        monkeypatch.setattr(inference, "VISION_WORK_DIR", str(tmp_path / "vision"))
        sample = run(inference, tmp_path, variant="nano-reason", prompt="",
                     input_file_path=str(tmp_path / "clip.mov"), num_gpus=4)["sample"]
        assert sample["vision_path"] == str(tmp_path / "vision" / "clip.mp4")
        assert ["copy" in c for c in ffmpeg] == [True, False]
        assert "libx264" in ffmpeg[1]

    def test_a_mov_that_cannot_be_converted_fails_naming_its_type(self, inference, tmp_path, monkeypatch):
        monkeypatch.setattr(inference.subprocess, "run",
                            lambda cmd, **kw: inference.subprocess.CompletedProcess(cmd, 1, "", "invalid data"))
        monkeypatch.setattr(inference, "VISION_WORK_DIR", str(tmp_path / "vision"))
        with pytest.raises(RuntimeError, match=r"The \.mov input video could not be converted to MP4"):
            inference.run_inference(
                variant="edge-reason", task_mode="", prompt="", negative_prompt="", num_frames=121,
                guidance=None, seed=0, input_file_path=str(tmp_path / "clip.mov"),
                output_dir=str(tmp_path / "out"), hf_home=str(tmp_path / "hf"), hf_token=None, num_gpus=1)

    def test_an_image_carries_no_frame_rate(self, inference, tmp_path):
        sample = run(inference, tmp_path, variant="edge-reason", prompt="",
                     input_file_path=str(tmp_path / "frame.png"))["sample"]
        assert "video_fps" not in sample
        assert sample["prompt"] == "Describe the image in detail."

    def test_a_blank_prompt_on_a_video_uses_the_reason_default(self, inference, tmp_path):
        sample = run(inference, tmp_path, variant="edge-reason", prompt="  ",
                     input_file_path=str(tmp_path / "clip.mp4"))["sample"]
        assert sample["prompt"] == "Caption the video in detail."

    def test_generation_fields_are_not_reasoner_inputs(self, inference, tmp_path):
        sample = run(inference, tmp_path, variant="nano", task_mode="reasoner", num_gpus=4,
                     negative_prompt="blurry", guidance=6.0, num_frames=300,
                     input_file_path=str(tmp_path / "clip.mp4"))["sample"]
        for key in ("num_frames", "negative_prompt", "guidance"):
            assert key not in sample

    def test_reasoning_needs_an_input_file(self, inference, tmp_path):
        with pytest.raises(ValueError, match="reasoner requires an input file"):
            run(inference, tmp_path, variant="edge-reason")

    def test_the_log_tail_is_kept_for_job_logs(self, inference, tmp_path):
        run(inference, tmp_path, variant="edge-reason", input_file_path=str(tmp_path / "c.mp4"))
        assert inference.read_job_log_tail(str(tmp_path / "out")) == "progress 100%\nSaved outputs"


class TestReasonerTextParsing:

    def test_plain_text_is_the_result(self, inference):
        assert inference.parse_reasoner_text("  The arm lifts a cup.\n") == {"result": "The arm lifts a cup."}

    def test_terminal_escapes_are_removed(self, inference):
        assert inference.parse_reasoner_text("\x1b[32mA cup.\x1b[0m") == {"result": "A cup."}

    def test_a_think_block_becomes_the_reasoning(self, inference):
        fields = inference.parse_reasoner_text("<think>It is a lab bench.</think>\nAn arm pours water.")
        assert fields == {"result": "An arm pours water.", "reasoning": "It is a lab bench."}

    def test_a_think_block_with_no_answer_is_the_result(self, inference):
        assert inference.parse_reasoner_text("<think>Only reasoning.</think>") == {"result": "Only reasoning."}

    def test_a_closing_tag_without_an_opening_one_splits_the_text(self, inference):
        # The shape Cosmos3-Edge returned for an image: reasoning, then `</think>`, then the answer.
        text = "Got it, the image shows two robot arms.</think>\nThe image depicts a lab with two robot arms."
        assert inference.parse_reasoner_text(text) == {
            "result": "The image depicts a lab with two robot arms.",
            "reasoning": "Got it, the image shows two robot arms.",
        }


# ============================ the container run ============================

def reasoning_definition(**overrides):
    definition = base_definition(
        modelVariant="edge-reason", taskMode="",
        inputS3AssetFilePath=f"s3://{ASSET_BUCKET}/{ASSET_ID}/scenes/clip.mp4",
        inputRelativePath="/scenes/clip.mp4",
        cosmosPrompt="",
    )
    definition.update(overrides)
    return definition


class TestReasoningRun:

    ARTIFACTS = ("sample/reasoner_text.txt",)

    def test_the_output_is_one_cosmos_reason_json_beside_the_input(self, run_container):
        record = run_container(reasoning_definition(), artifacts=self.ARTIFACTS)
        assert len(record.uploads) == 1
        uri = record.upload_uris[0]
        assert uri.startswith(FILES_PREFIX + "scenes/")
        match = REASON_FILE_NAME.match(uri.rsplit("/", 1)[1])
        assert match and match.group("stem") == "clip"

    def test_the_json_carries_exactly_the_cosmos_reason_keys(self, run_container):
        record = run_container(reasoning_definition(), artifacts=self.ARTIFACTS)
        data = json.loads(Path(record.uploads[0][0]).read_text())
        assert set(data) == REASON_KEYS
        assert data["model"] == "nvidia/Cosmos3-Edge"
        assert data["modelSize"] == "4B"
        assert data["inputFile"] == "clip.mp4"
        assert data["systemPrompt"] == ""
        assert data["userPrompt"] == "Caption the video in detail."
        # The stub writes its bytes into the artifact; the result is the reasoner text itself.
        assert data["result"] == "generated bytes"
        assert re.fullmatch(r"\d{8}-\d{6}", data["timestamp"])

    def test_nano_reasoning_names_the_nano_checkpoint(self, run_container):
        record = run_container(reasoning_definition(modelVariant="nano-reason",
                                                    cosmosPrompt="What is on the bench?"),
                               artifacts=self.ARTIFACTS)
        data = json.loads(Path(record.uploads[0][0]).read_text())
        assert (data["model"], data["modelSize"], data["userPrompt"]) == (
            "nvidia/Cosmos3-Nano", "16B", "What is on the bench?")

    def test_the_input_file_is_downloaded_and_reasoned_on(self, run_container):
        record = run_container(reasoning_definition(), artifacts=self.ARTIFACTS)
        assert record.downloads == [f"s3://{ASSET_BUCKET}/{ASSET_ID}/scenes/clip.mp4"]
        kwargs = record.inference_kwargs
        assert kwargs["task_mode"] == "reasoner"
        assert Path(kwargs["input_file_path"]).name == "clip.mp4"

    def test_the_model_cache_names_the_edge_repository(self, run_container):
        record = run_container(reasoning_definition(), artifacts=self.ARTIFACTS)
        assert record.model_restores[0]["repos"] == ("nvidia/Cosmos3-Edge",)
        assert record.cache_backups[0]["repos"] == ("nvidia/Cosmos3-Edge",)

    def test_the_reasoning_template_on_nano_reasons(self, run_container):
        record = run_container(reasoning_definition(modelVariant="nano", taskMode="reasoner"),
                               artifacts=self.ARTIFACTS)
        assert len(record.uploads) == 1
        assert "_CosmosReason_" in record.upload_uris[0]

    def test_a_reasoning_first_variant_reasons_whatever_mode_it_is_handed(self, run_container):
        record = run_container(reasoning_definition(taskMode="text2video"), artifacts=self.ARTIFACTS)
        assert record.inference_kwargs["task_mode"] == "reasoner"

    def test_no_video_or_preview_is_produced(self, run_container):
        record = run_container(reasoning_definition(), artifacts=self.ARTIFACTS + ("stray.mp4",))
        assert all(uri.endswith(".json") for uri in record.upload_uris)

    def test_a_run_without_reasoner_text_fails(self, run_container):
        with pytest.raises(RuntimeError, match="reasoner_text.txt"):
            run_container(reasoning_definition(), artifacts=("sample/vision.mp4",))
        assert run_container.last.uploads == []

    def test_reasoning_without_an_input_file_fails_before_the_model_restore(self, run_container):
        definition = reasoning_definition()
        del definition["inputS3AssetFilePath"]
        with pytest.raises(ValueError, match="requires inputS3AssetFilePath"):
            run_container(definition, artifacts=self.ARTIFACTS)


class TestEdgeRun:

    def test_edge_defaults_to_121_frames(self, run_container):
        record = run_container(base_definition(modelVariant="edge"))
        assert record.inference_kwargs["num_frames"] == 121

    def test_other_variants_keep_their_default(self, run_container):
        record = run_container(base_definition())
        assert record.inference_kwargs["num_frames"] == 189

    def test_an_out_of_range_frame_count_fails_before_the_model_restore(self, run_container):
        with pytest.raises(ValueError, match="between 50 and 150"):
            run_container(base_definition(modelVariant="edge", cosmosNumFrames=200))
        assert run_container.last.model_restores == []

    def test_edge_output_is_named_after_the_variant(self, run_container):
        record = run_container(base_definition(modelVariant="edge"))
        assert record.upload_uris[0].rsplit("/", 1)[1].startswith("cosmos3-edge-")

    @pytest.mark.parametrize("mode", ["video2video", "transfer"])
    def test_edge_does_not_offer_video_input_modes(self, run_container, mode):
        definition = base_definition(modelVariant="edge", taskMode=mode,
                                     inputS3AssetFilePath=f"s3://{ASSET_BUCKET}/{ASSET_ID}/a.mp4")
        if mode == "transfer":
            # Transfer is dropped for a variant that cannot do it (as for the Super specializations),
            # so the run falls back to Edge's text-to-video.
            record = run_container(definition)
            assert record.inference_kwargs["task_mode"] == ""
        else:
            with pytest.raises(ValueError, match="does not offer the 'video2video' mode"):
                run_container(definition)
