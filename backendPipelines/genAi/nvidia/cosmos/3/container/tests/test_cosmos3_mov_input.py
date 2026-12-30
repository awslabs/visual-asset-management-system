#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A video input the framework refuses by type reaches it as an .mp4.

The Video-to-Video, Control-Signal Transfer and Reasoning templates accept `.mov`, and the framework at
the pinned commit reads only `.mp4` video: a sample whose `vision_path` is a `.mov` fails on every rank
with "Invalid vision extension: .mov". `inference.mp4_vision_path` converts such an input with ffmpeg
(stream copy first, an H.264 re-encode when the copy fails) before the sample names it, and a conversion
that fails stops the run with a message naming the input's type.

The first classes replace ffmpeg with a recorder, so they hold the argument list and the fallback order
on any host. `TestWithRealFfmpeg` runs the real ffmpeg on generated fixtures when one is on PATH.
"""

import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import CONTAINER_DIR

SCHEMA_DIR = os.path.normpath(os.path.join(CONTAINER_DIR, "..", "vamsSchema"))
OPEN_PIPELINE = os.path.normpath(os.path.join(CONTAINER_DIR, "..", "lambda", "openPipeline.py"))
COSMOS3_CONSTRUCT = os.path.normpath(os.path.join(
    CONTAINER_DIR, "..", "..", "..", "..", "..", "..", "infra", "lib", "nestedStacks", "pipelines",
    "genAi", "nvidia", "cosmos", "constructs", "cosmos3-construct.ts"))
# `IMAGE_EXTENSIONS` in cosmos_framework/inference/common/args.py at the pinned commit.
FRAMEWORK_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


def load_inference():
    spec = importlib.util.spec_from_file_location(
        "cosmos3_container_inference_mov_input", os.path.join(CONTAINER_DIR, "inference.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def inference(monkeypatch, tmp_path):
    """The real inference module, with the sample and work folders under tmp_path and the framework
    subprocess replaced by a recorder of the sample it was given."""
    module = load_inference()
    monkeypatch.setattr(module, "SAMPLE_PATH", str(tmp_path / "sample.json"))
    # raising=False: on a module without the setting the tests still run, and fail on what it does.
    monkeypatch.setattr(module, "VISION_WORK_DIR", str(tmp_path / "vision"), raising=False)
    samples = []

    def run_streaming(cmd, env=None, cwd=None, tail_lines=None):
        samples.append(json.loads(Path(cmd[cmd.index("-i") + 1]).read_text()))
        return 0, "Saved outputs"

    monkeypatch.setattr(module, "_run_streaming", run_streaming)
    module.samples = samples
    return module


class Ffmpeg:
    """A stand-in for `subprocess.run` that records each ffmpeg call and plays one outcome per call:
    "ok" writes the target and exits 0, "fail" exits 1, "empty" exits 0 writing nothing, "timeout"
    raises TimeoutExpired, "missing" raises FileNotFoundError."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
        if outcome == "missing":
            raise FileNotFoundError(2, "No such file or directory", "ffmpeg")
        if outcome == "ok":
            Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x18ftypisom")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if outcome == "empty":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 1, "", "Could not find tag for codec prores")

    @property
    def codec_flags(self):
        return [cmd[cmd.index("-i") + 2:] for cmd, _ in self.calls]


@pytest.fixture
def ffmpeg(inference, monkeypatch):
    def install(*outcomes):
        fake = Ffmpeg(*outcomes)
        monkeypatch.setattr(inference.subprocess, "run", fake)
        return fake
    return install


def run(inference, tmp_path, **overrides):
    kwargs = dict(
        variant="nano", task_mode="video2video", prompt="a robot arm on a workbench", negative_prompt="",
        num_frames=93, guidance=None, seed=0, input_file_path=None,
        output_dir=str(tmp_path / "out"), hf_home=str(tmp_path / "hf"), hf_token=None, num_gpus=4)
    kwargs.update(overrides)
    inference.run_inference(**kwargs)
    assert len(inference.samples) == 1
    return inference.samples[0]


def write_input(tmp_path, name):
    path = tmp_path / "input" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"input bytes")
    return path


class TestMovInputReachesTheFrameworkAsMp4:

    def test_a_video_to_video_mov_is_converted(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("ok")
        sample = run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert sample["model_mode"] == "video2video"
        assert sample["vision_path"] == str(tmp_path / "vision" / "clip.mp4")
        assert len(fake.calls) == 1

    def test_a_transfer_mov_is_converted_and_its_control_video_is_left_alone(self, inference, ffmpeg, tmp_path):
        # The framework reads a pre-computed control video with its media reader, which takes .mov.
        fake = ffmpeg("ok")
        control = str(tmp_path / "input" / "control_edge_edge.mov")
        sample = run(inference, tmp_path, task_mode="transfer",
                     input_file_path=str(write_input(tmp_path, "source.mov")),
                     control_blocks={"edge": {"weight": 1.0, "control_path": control}},
                     control_guidance=1.5)
        assert sample["model_mode"] == "video2video"
        assert sample["vision_path"] == str(tmp_path / "vision" / "source.mp4")
        assert sample["edge"] == {"weight": 1.0, "control_path": control}
        assert len(fake.calls) == 1

    def test_the_super_variant_converts_too(self, inference, ffmpeg, tmp_path):
        ffmpeg("ok")
        sample = run(inference, tmp_path, variant="super", num_gpus=8,
                     input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert sample["vision_path"].endswith(".mp4")

    def test_the_type_is_read_without_regard_to_case(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("ok")
        sample = run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "CLIP.MOV")))
        assert sample["vision_path"] == str(tmp_path / "vision" / "CLIP.mp4")
        assert fake.calls[0][0][fake.calls[0][0].index("-f") + 1] == "mov"

    def test_the_converted_file_is_outside_the_output_directory(self, inference, ffmpeg, tmp_path):
        # Every video in the output directory is uploaded as a run artifact.
        ffmpeg("ok")
        sample = run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert not Path(sample["vision_path"]).is_relative_to(tmp_path / "out")

    def test_by_default_the_conversion_goes_to_a_new_private_temporary_folder(
            self, inference, ffmpeg, tmp_path, monkeypatch):
        ffmpeg("ok")
        system_tmp = tmp_path / "system-tmp"
        system_tmp.mkdir()
        monkeypatch.setattr(inference, "VISION_WORK_DIR", None, raising=False)
        monkeypatch.setattr(inference.tempfile, "tempdir", str(system_tmp), raising=False)
        sample = run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        folder = Path(sample["vision_path"]).parent
        assert folder.parent == system_tmp and folder.name.startswith("cosmos3-vision-")
        assert Path(sample["vision_path"]).name == "clip.mp4"
        assert folder.stat().st_mode & 0o777 == 0o700


class TestAReasoningMovGoesThroughTheSameConversion:
    """The reasoning mode (video or image in, text out) reads its input through `mp4_vision_path` as
    generation does, so a `.mov` reasoned on gets the named demuxer, local files only, no stdin, the time
    limit and the private work folder too."""

    @pytest.mark.parametrize("variant, task_mode, num_gpus", [
        ("edge-reason", "", 1), ("nano-reason", "", 4), ("edge", "reasoner", 1), ("nano", "reasoner", 4)])
    def test_a_reasoning_mov_is_converted_with_the_same_command_line(
            self, inference, ffmpeg, tmp_path, variant, task_mode, num_gpus):
        fake = ffmpeg("ok")
        source = write_input(tmp_path, "clip.mov")
        sample = run(inference, tmp_path, variant=variant, task_mode=task_mode, num_gpus=num_gpus,
                     prompt="What happens?", input_file_path=str(source))
        assert sample["model_mode"] == "reasoner"
        assert sample["vision_path"] == str(tmp_path / "vision" / "clip.mp4")
        assert len(fake.calls) == 1
        cmd, kwargs = fake.calls[0]
        assert cmd == [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
            "-an", "-sn", "-dn", "-c", "copy", "-movflags", "+faststart",
            "-f", "mp4", str(tmp_path / "vision" / "clip.mp4"),
        ]
        assert kwargs["timeout"] == inference.CONVERT_TIMEOUT_SECONDS
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert not kwargs.get("shell")

    def test_a_reasoning_copy_that_times_out_falls_back_to_the_re_encode(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("timeout", "ok")
        sample = run(inference, tmp_path, variant="edge-reason", task_mode="", num_gpus=1,
                     input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert [flags[3:5] for flags in fake.codec_flags] == [["-c", "copy"], ["-c:v", "libx264"]]
        assert sample["vision_path"] == str(tmp_path / "vision" / "clip.mp4")

    def test_a_converted_reasoning_video_is_still_reasoned_on_as_a_video(self, inference, ffmpeg, tmp_path):
        # The frame rate and the default prompt follow the uploaded file's type.
        ffmpeg("ok")
        sample = run(inference, tmp_path, variant="edge-reason", task_mode="", prompt="", num_gpus=1,
                     input_file_path=str(write_input(tmp_path, "clip.MOV")))
        assert sample["video_fps"] == inference.REASONER_VIDEO_FPS
        assert sample["prompt"] == "Caption the video in detail."

    def test_a_reasoning_mov_that_cannot_be_converted_fails_naming_the_type_not_the_path(
            self, inference, ffmpeg, tmp_path):
        ffmpeg("fail", "fail")
        source = write_input(tmp_path, "private-site-walkthrough.mov")
        with pytest.raises(RuntimeError, match=r"The \.mov input video could not be converted to MP4") as caught:
            run(inference, tmp_path, variant="nano-reason", task_mode="", num_gpus=4,
                input_file_path=str(source))
        assert "private-site-walkthrough" not in str(caught.value)
        assert str(tmp_path) not in str(caught.value)
        assert inference.samples == []


class TestFfmpegArgumentList:

    def test_the_stream_copy_command_line(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("ok")
        source = write_input(tmp_path, "clip.mov")
        run(inference, tmp_path, input_file_path=str(source))
        cmd, kwargs = fake.calls[0]
        assert cmd == [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
            "-an", "-sn", "-dn", "-c", "copy", "-movflags", "+faststart",
            "-f", "mp4", str(tmp_path / "vision" / "clip.mp4"),
        ]
        assert kwargs["timeout"] == inference.CONVERT_TIMEOUT_SECONDS
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["check"] is False
        assert not kwargs.get("shell")

    def test_both_paths_are_absolute(self, inference, ffmpeg, tmp_path, monkeypatch):
        fake = ffmpeg("ok")
        write_input(tmp_path, "clip.mov")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(inference, "VISION_WORK_DIR", "vision", raising=False)
        run(inference, tmp_path, input_file_path=os.path.join("input", "clip.mov"))
        cmd = fake.calls[0][0]
        assert cmd[cmd.index("-i") + 1] == str(tmp_path / "input" / "clip.mov")
        assert cmd[-1] == str(tmp_path / "vision" / "clip.mp4")

    def test_a_file_name_that_looks_like_an_option_stays_a_path(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("ok")
        source = write_input(tmp_path, "-i.mov")
        run(inference, tmp_path, input_file_path=str(source))
        cmd = fake.calls[0][0]
        assert cmd[cmd.index("-protocol_whitelist") + 4] == "-i"
        assert cmd[cmd.index("-protocol_whitelist") + 5] == str(source)
        assert cmd[-1] == str(tmp_path / "vision" / "-i.mp4")


class TestFallbackAndFailure:

    def test_a_failed_copy_falls_back_to_an_h264_re_encode(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("fail", "ok")
        sample = run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert sample["vision_path"] == str(tmp_path / "vision" / "clip.mp4")
        assert [flags[3:5] for flags in fake.codec_flags] == [["-c", "copy"], ["-c:v", "libx264"]]
        encode = fake.calls[1][0]
        assert encode[encode.index("-pix_fmt") + 1] == "yuv420p"
        assert encode[encode.index("-vf") + 1] == "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        assert encode[encode.index("-f", encode.index("-i")) + 1] == "mp4"

    def test_a_copy_that_writes_nothing_falls_back(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("empty", "ok")
        run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert len(fake.calls) == 2

    def test_a_copy_that_times_out_falls_back(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("timeout", "ok")
        sample = run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert len(fake.calls) == 2 and sample["vision_path"].endswith("clip.mp4")

    @pytest.mark.parametrize("outcomes", [("fail", "fail"), ("fail", "timeout"), ("empty", "empty")])
    def test_a_failed_re_encode_fails_the_run_naming_the_type_not_the_path(
            self, inference, ffmpeg, tmp_path, outcomes):
        ffmpeg(*outcomes)
        source = write_input(tmp_path, "private-site-walkthrough.mov")
        with pytest.raises(RuntimeError, match=r"The \.mov input video could not be converted to MP4") as caught:
            run(inference, tmp_path, input_file_path=str(source))
        assert "private-site-walkthrough" not in str(caught.value)
        assert str(tmp_path) not in str(caught.value)
        # The framework never starts on a sample it would refuse.
        assert inference.samples == []

    def test_an_ffmpeg_that_cannot_start_fails_naming_the_type(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg("missing")
        with pytest.raises(RuntimeError, match=r"The \.mov input video could not be converted.*could not be started"):
            run(inference, tmp_path, input_file_path=str(write_input(tmp_path, "clip.mov")))
        assert len(fake.calls) == 1 and inference.samples == []


class TestInputsThatPassUntouched:

    @pytest.mark.parametrize("name", ["clip.mp4", "CLIP.MP4"])
    def test_an_mp4_reaches_the_framework_as_it_is(self, inference, ffmpeg, tmp_path, name):
        fake = ffmpeg()
        source = str(write_input(tmp_path, name))
        assert run(inference, tmp_path, input_file_path=source)["vision_path"] == source
        assert fake.calls == []

    def test_an_mp4_transfer_input_reaches_the_framework_as_it_is(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg()
        source = str(write_input(tmp_path, "source.mp4"))
        sample = run(inference, tmp_path, task_mode="transfer", input_file_path=source,
                     control_blocks={"edge": {"weight": 1.0}}, control_guidance=1.5)
        assert sample["vision_path"] == source and fake.calls == []

    @pytest.mark.parametrize("name", ["frame.png", "frame.jpg", "frame.jpeg", "frame.webp"])
    def test_an_image_reaches_the_framework_as_it_is(self, inference, ffmpeg, tmp_path, name):
        fake = ffmpeg()
        source = str(write_input(tmp_path, name))
        sample = run(inference, tmp_path, task_mode="image2video", input_file_path=source)
        assert sample["vision_path"] == source and fake.calls == []

    @pytest.mark.parametrize("name", ["clip.mp4", "frame.png"])
    def test_a_reasoning_mp4_or_image_reaches_the_reasoner_as_it_is(self, inference, ffmpeg, tmp_path, name):
        fake = ffmpeg()
        source = str(write_input(tmp_path, name))
        sample = run(inference, tmp_path, variant="edge-reason", task_mode="", num_gpus=1,
                     input_file_path=source)
        assert sample["vision_path"] == source and fake.calls == []

    def test_a_text_mode_runs_no_conversion(self, inference, ffmpeg, tmp_path):
        fake = ffmpeg()
        sample = run(inference, tmp_path, task_mode="text2video")
        assert "vision_path" not in sample and fake.calls == []


def _filter_patterns():
    """Every `allow` pattern of every file filter in the shipped Cosmos 3 bundles."""
    patterns = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "allow" and isinstance(value, list):
                    patterns.extend(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    files = glob.glob(os.path.join(SCHEMA_DIR, "**", "*.json"), recursive=True)
    assert files, f"no bundle files under {SCHEMA_DIR}"
    for path in files:
        with open(path, encoding="utf-8") as handle:
            walk(json.load(handle))
    return patterns


def _accepted_extensions():
    """The extensions any filter, the launch Lambda's default and the CDK construct accept."""
    found = {pattern[1:].lower() for pattern in _filter_patterns() if pattern.startswith("*.")}
    with open(OPEN_PIPELINE, encoding="utf-8") as handle:
        lambda_default = re.search(r'"ALLOWED_INPUT_FILEEXTENSIONS",\s*"([^"]+)"', handle.read()).group(1)
    with open(COSMOS3_CONSTRUCT, encoding="utf-8") as handle:
        construct = re.search(r'allowedInputFileExtensions\s*=\s*"([^"]+)"', handle.read()).group(1)
    for listed in (lambda_default, construct):
        found |= {ext.strip().lower() for ext in listed.split(",") if ext.strip()}
    return found


class TestTheListsAgree:

    def test_every_accepted_type_is_one_the_framework_reads_or_one_that_is_converted(self, inference):
        readable = (set(FRAMEWORK_IMAGE_EXTENSIONS) | set(inference.FRAMEWORK_VIDEO_EXTENSIONS)
                    | set(inference.CONVERTIBLE_VIDEO_DEMUXERS))
        unhandled = sorted(_accepted_extensions() - readable)
        assert not unhandled, (
            f"{unhandled} reach the framework, which refuses them: add each to "
            f"CONVERTIBLE_VIDEO_DEMUXERS with its ffmpeg demuxer, or take it out of the filters")

    def test_the_input_video_types_are_the_accepted_video_types(self, inference):
        accepted_video = _accepted_extensions() - set(FRAMEWORK_IMAGE_EXTENSIONS)
        assert set(inference.INPUT_VIDEO_EXTENSIONS) == accepted_video
        assert set(inference.INPUT_VIDEO_EXTENSIONS) == (
            set(inference.FRAMEWORK_VIDEO_EXTENSIONS) | set(inference.CONVERTIBLE_VIDEO_DEMUXERS))

    def test_mov_is_accepted_and_converted(self, inference):
        # The discovery above is not vacuous: the shipped filters do list .mov.
        assert ".mov" in _accepted_extensions()
        assert inference.CONVERTIBLE_VIDEO_DEMUXERS[".mov"] == "mov"


def _ffmpeg_has(encoder):
    if shutil.which("ffmpeg") is None:
        return False
    listing = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=False)
    return re.search(rf"^\s*\S+\s+{re.escape(encoder)}\s", listing.stdout, re.MULTILINE) is not None


def _make_mov(path, codec, size="64x48"):
    subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"testsrc=size={size}:rate=8", "-frames:v", "8", "-c:v", codec, str(path)],
        check=True, capture_output=True)


def _is_mp4(path):
    head = Path(path).read_bytes()[:12]
    return len(head) == 12 and head[4:8] == b"ftyp"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")
class TestWithRealFfmpeg:

    def test_a_mov_is_copied_into_an_mp4(self, tmp_path):
        inference = load_inference()
        if not _ffmpeg_has("mpeg4"):
            pytest.skip("this ffmpeg has no mpeg4 encoder")
        source = tmp_path / "clip.mov"
        _make_mov(source, "mpeg4")
        target = inference.mp4_vision_path(str(source), work_dir=str(tmp_path / "vision"))
        assert target == str(tmp_path / "vision" / "clip.mp4") and _is_mp4(target)

    def test_a_stream_mp4_cannot_hold_is_re_encoded(self, tmp_path):
        inference = load_inference()
        if not (_ffmpeg_has("prores_ks") and _ffmpeg_has("libx264")):
            pytest.skip("this ffmpeg has no prores_ks or libx264 encoder")
        source = tmp_path / "clip.mov"
        _make_mov(source, "prores_ks", size="65x49")
        target = inference.mp4_vision_path(str(source), work_dir=str(tmp_path / "vision"))
        assert _is_mp4(target)

    @pytest.mark.parametrize("content", [
        b"\x00" * 64 + os.urandom(2048),
        # A playlist under a .mov name: the named demuxer refuses it instead of fetching its entries.
        b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/segment.ts\n",
    ])
    def test_a_file_that_is_not_a_movie_fails_with_the_message(self, tmp_path, content):
        inference = load_inference()
        source = tmp_path / "broken.mov"
        source.write_bytes(content)
        with pytest.raises(RuntimeError, match=r"The \.mov input video could not be converted to MP4") as caught:
            inference.mp4_vision_path(str(source), work_dir=str(tmp_path / "vision"))
        assert "broken" not in str(caught.value)
