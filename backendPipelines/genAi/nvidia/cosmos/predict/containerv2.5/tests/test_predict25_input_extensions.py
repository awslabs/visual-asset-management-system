#  Copyright 2027 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Regression coverage for the framework's case-sensitive input suffix checks."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import video2world_definition


@pytest.mark.parametrize("suffix", [".MP4", ".JPG", ".JPEG", ".PNG", ".WEBP", ".MOV"])
def test_main_normalizes_only_the_local_filename(run_container, suffix):
    uri = f"s3://vams-assets-bucket/xASSET1/clips/MyClip{suffix}"
    record = run_container(video2world_definition(inputS3AssetFilePath=uri))
    assert record.downloads == [uri]
    assert Path(record.inference[0]["input_file_path"]).name == f"MyClip{suffix.lower()}"
    assert all("MyClip" in key for key in record.output_keys)


@pytest.fixture
def capture_inference(inference_module, monkeypatch, tmp_path):
    """Capture the framework's JSON input immediately before its process would run."""
    config_path = tmp_path / "inference.json"
    monkeypatch.setattr(inference_module, "CONFIG_PATH", str(config_path))
    monkeypatch.setattr(inference_module.tempfile, "tempdir", str(tmp_path))
    calls = []

    def run_streaming(cmd, **kwargs):
        calls.append((cmd, json.loads(config_path.read_text())))
        return 0, ""

    monkeypatch.setattr(inference_module, "_run_streaming", run_streaming)

    def run(path, model_size="2B"):
        return inference_module.run_inference(
            model_type="video2world",
            model_size=model_size,
            model_subpath=f"{model_size}/post-trained",
            prompt="Continue",
            input_file_path=str(path),
            output_dir=str(tmp_path / "output"),
            hf_home=str(tmp_path / "cache"),
        )

    return run, calls


@pytest.mark.parametrize("suffix", [".mp4", ".jpg"])
def test_framework_keeps_accepted_input(capture_inference, tmp_path, suffix):
    source = tmp_path / f"input{suffix}"
    source.write_bytes(b"stub")
    run, calls = capture_inference
    run(source)
    assert calls[0][1]["input_path"] == str(source)


@pytest.mark.parametrize("codec,model_size", [("mpeg4", "2B"), ("prores", "14B")])
def test_mov_reaches_framework_as_mp4(capture_inference, tmp_path, codec, model_size):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are required for the generated MOV fixture")
    source = tmp_path / "input.mov"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "color=c=blue:s=64x48:r=10:d=1", "-c:v", codec, "-threads", "1", str(source)],
        check=True,
    )
    run, calls = capture_inference
    run(source, model_size)
    command, config = calls[0]
    assert command[0] == ("torchrun" if model_size == "14B" else "python")
    target = Path(config["input_path"])
    assert target.suffix == ".mp4"
    assert source.is_file()
    assert target.parent != tmp_path / "output"
    # Decode the converted media and count its video frames without a GPU.
    output = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=codec_name,nb_read_frames", "-of", "json", str(target)],
        text=True,
    )
    stream = json.loads(output)["streams"][0]
    assert int(stream["nb_read_frames"]) == 10
    assert stream["codec_name"] == ("h264" if codec == "prores" else codec)


def test_invalid_mov_is_rejected_before_framework(capture_inference, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is required for the invalid MOV regression")
    source = tmp_path / "invalid.mov"
    source.write_bytes(b"not a movie")
    run, calls = capture_inference
    with pytest.raises(RuntimeError, match=r"\.mov.*MP4.*upload"):
        run(source)
    assert calls == []


def test_conversion_is_bounded_local_only_and_retries(
    capture_inference, inference_module, monkeypatch, tmp_path
):
    source = tmp_path / "input.MOV"
    source.write_bytes(b"stub")
    attempts = []

    def ffmpeg(cmd, **kwargs):
        attempts.append(cmd)
        assert kwargs["timeout"] == inference_module.CONVERT_TIMEOUT_SECONDS
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert cmd[0] == "ffmpeg"
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
        assert cmd[cmd.index("-f") + 1] == "mov"
        assert cmd[cmd.index("-i") + 1] == str(source)
        if len(attempts) == 1:
            assert cmd[cmd.index("-c") + 1] == "copy"
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        assert cmd[cmd.index("-c:v") + 1] == "libx264"
        Path(cmd[-1]).write_bytes(b"converted")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(inference_module.subprocess, "run", ffmpeg)
    run, calls = capture_inference
    run(source)
    assert len(attempts) == 2
    assert calls[0][1]["input_path"] == attempts[1][-1]
    assert Path(calls[0][1]["input_path"]).suffix == ".mp4"


def test_missing_ffmpeg_explains_accepted_format(
    capture_inference, inference_module, monkeypatch, tmp_path
):
    source = tmp_path / "input.mov"
    source.write_bytes(b"stub")

    def missing_ffmpeg(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(inference_module.subprocess, "run", missing_ffmpeg)
    run, calls = capture_inference
    with pytest.raises(RuntimeError, match=r"\.mov.*MP4.*ffmpeg.*\.mp4"):
        run(source)
    assert calls == []
