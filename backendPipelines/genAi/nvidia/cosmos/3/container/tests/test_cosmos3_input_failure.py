#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A run its input file failed leaves the reason for the workflow execution's error (#3178).

AWS Batch reports only the exit code of a failed job. When the framework fails, the container asks ffmpeg
for one frame of the input file. A file with none raises `InputFileError`, and `main()` writes its message
to the run's auxiliary folder, where `pipelineEnd` reads it. Every other failure is reported as before.

`TestWithRealFfmpeg` runs the real ffmpeg when one is on PATH.
"""

import json
import os
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest

from conftest import ASSET_BUCKET, ASSET_ID, AUXILIARY_BUCKET, base_definition
from test_cosmos3_mov_input import load_inference

ONE_FRAME = "#format: frame checksums\n0, 0, 0, 1, 57600, 0f343b0931126a20f133d67c2b018a3b\n"
NO_FRAME = "#format: frame checksums\n#version: 2\n"
MESSAGE = ("The .png input image could not be read: the file is damaged or is not a valid .png file. "
           "Check that it opens, and upload it again.")
FAILURE_URI = f"s3://{AUXILIARY_BUCKET}/tmp/E1/cosmos3-nano-1234-failure.json"


@pytest.fixture
def failed_run(monkeypatch, tmp_path):
    """Run inference on `name` with a framework that exits 1 and an ffmpeg that answers `probe`; the
    returned function gives the error raised and records the ffmpeg command on `.command`."""
    inference = load_inference()
    monkeypatch.setattr(inference, "SAMPLE_PATH", str(tmp_path / "sample.json"))
    monkeypatch.setattr(inference, "_run_streaming", lambda *a, **k: (1, "Traceback: /tmp/input/x failed"))

    def _run(name, probe):
        source = tmp_path / name
        source.write_bytes(b"input bytes")

        def run(cmd, **kwargs):
            _run.command = cmd
            if isinstance(probe, Exception):
                raise probe
            return subprocess.CompletedProcess(cmd, 0, probe, "")

        monkeypatch.setattr(inference.subprocess, "run", run)
        with pytest.raises(RuntimeError) as raised:
            inference.run_inference(
                variant="nano", task_mode="image2video" if name.endswith("g") else "video2video",
                prompt="p", negative_prompt="", num_frames=93, guidance=None, seed=0,
                input_file_path=str(source), output_dir=str(tmp_path / "out"), hf_home=str(tmp_path),
                hf_token="", num_gpus=4)
        return inference, raised.value

    return _run


class TestAFailedInferenceNamesADamagedInput:

    @pytest.mark.parametrize("name,kind", [("a.png", "image"), ("a.mp4", "video")])
    def test_an_input_with_no_readable_frame(self, failed_run, tmp_path, name, kind):
        inference, error = failed_run(name, NO_FRAME)
        extension = Path(name).suffix
        assert isinstance(error, inference.InputFileError)
        assert str(error) == MESSAGE.replace(".png", extension).replace("image", kind)
        assert str(tmp_path) not in str(error) and len(str(error)) <= 256

    def test_a_readable_input_reports_the_inference_failure(self, failed_run):
        inference, error = failed_run("a.png", ONE_FRAME)
        assert not isinstance(error, inference.InputFileError)
        assert "Inference failed with exit code 1" in str(error)

    @pytest.mark.parametrize("problem", [OSError("no ffmpeg"), subprocess.TimeoutExpired("ffmpeg", 60)])
    def test_a_probe_that_cannot_run_does_not_blame_the_input(self, failed_run, problem):
        inference, error = failed_run("a.png", problem)
        assert not isinstance(error, inference.InputFileError)

    def test_an_image_is_read_from_stdin_so_its_name_is_not_a_pattern(self, failed_run):
        failed_run("shot_%03d.png", ONE_FRAME)
        assert failed_run.command[failed_run.command.index("-i") + 1] == "pipe:0"


class TestMainRecordsTheReason:

    def _definition(self, **overrides):
        return base_definition(jobName="cosmos3-nano-1234", taskMode="image2video",
                               inputS3AssetFilePath=f"s3://{ASSET_BUCKET}/{ASSET_ID}/a.png", **overrides)

    def _fail(self, run_container, error, **overrides):
        """Run `main()` with an inference step that raises `error`; return the uploaded documents."""
        def failing_artifacts():
            raise error
            yield  # the inference stub iterates this, so the error comes from inside run_inference

        with pytest.raises(type(error)) as raised:
            run_container(self._definition(**overrides), artifacts=failing_artifacts())
        assert raised.value is error
        return {uri: json.loads(Path(local).read_text(encoding="utf-8"))
                for local, uri in run_container.last.uploads}

    def test_an_input_failure_is_written_to_the_auxiliary_folder(self, run_container, container):
        documents = self._fail(run_container, container.InputFileError(MESSAGE))
        assert documents == {FAILURE_URI: {"failed": True, "message": MESSAGE}}

    def test_another_failure_writes_nothing(self, run_container):
        assert self._fail(run_container, RuntimeError("Inference failed with exit code 1")) == {}

    def test_a_definition_without_the_folder_is_left_alone(self, run_container, container):
        assert self._fail(run_container, container.InputFileError(MESSAGE),
                          inputOutputS3AssetAuxiliaryFilesPath="") == {}

    def test_a_failed_upload_is_not_raised(self, container, monkeypatch, tmp_path):
        attempts = []

        def upload(local_path, s3_uri):
            attempts.append(s3_uri)
            raise RuntimeError("S3 upload failed")

        monkeypatch.setattr(container, "OUTPUT_DIR", tmp_path / "output")
        monkeypatch.setattr(container, "upload_to_s3", upload)
        container.report_input_failure(self._definition(), container.InputFileError(MESSAGE))
        assert attempts == [FAILURE_URI]


def _png():
    """A valid 2x2 RGB PNG."""
    def chunk(kind, data):
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    header = (2).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x40" * 6) * 2)) + chunk(b"IEND", b""))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not on PATH")
class TestWithRealFfmpeg:

    @pytest.mark.parametrize("name", ["good.png", "shot_%03d.png", "png_saved_as.jpg"])
    def test_a_valid_image_is_not_blamed(self, tmp_path, name):
        source = tmp_path / name
        source.write_bytes(_png())
        assert load_inference().unreadable_input_message(str(source)) is None

    def test_a_valid_video_is_not_blamed(self, tmp_path):
        source = tmp_path / "clip.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=64x48:rate=8:duration=1",
                        "-c:v", "mpeg4", str(source)], check=True)
        assert load_inference().unreadable_input_message(str(source)) is None

    @pytest.mark.parametrize("name", ["a.png", "a.jpg", "a.webp", "a.mp4"])
    @pytest.mark.parametrize("content", [b"", b"\x00" * 64 + os.urandom(2048),
                                         b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/segment.ts\n"])
    def test_a_file_that_is_not_an_image_or_video_is(self, tmp_path, name, content):
        source = tmp_path / name
        source.write_bytes(content)
        assert load_inference().unreadable_input_message(str(source)).startswith(f"The .{name[2:]} input ")
