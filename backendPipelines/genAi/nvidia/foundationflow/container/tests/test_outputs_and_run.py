#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The output writers, the checkpoint check, the output paths and the refusal report."""

import json
import struct
import subprocess
import types
from pathlib import Path

import numpy as np
import pytest

import model_manager
import outputs

pytestmark = pytest.mark.unit


def fake_flow(height=4, width=5, motion=(0.02, 0.0, -0.01)):
    flow3d = np.zeros((height, width, 3), dtype=np.float32)
    flow3d[1:3, 1:3] = motion
    return types.SimpleNamespace(
        flow2d=np.ones((height, width, 2), dtype=np.float32),
        inverse_depth_change=np.zeros((height, width), dtype=np.float32),
        flow3d=flow3d, depth2=np.full((height, width), 2.0, dtype=np.float32))


class TestPointCloud:
    def test_points_are_backprojected_in_opencv_camera_axes(self):
        depth = np.full((4, 5), 2.0, dtype=np.float32)
        intrinsics = np.array([[10.0, 0, 2.0], [0, 10.0, 1.0], [0, 0, 1]])
        valid = np.ones((4, 5), dtype=bool)
        xyz, flow, rgb = outputs.point_cloud(depth, intrinsics, fake_flow().flow3d, valid, 1000)
        assert xyz.shape == (20, 3)
        # Pixel (row 3, col 4): x = (4 - 2) * 2 / 10, y = (3 - 1) * 2 / 10 (y down), z = 2.
        assert xyz[-1] == pytest.approx([0.4, 0.4, 2.0])
        assert (rgb[0] == 128).all(), "a static point is grey"
        assert not (rgb[6] == 128).all(), "a moving point is coloured"

    def test_the_point_count_is_capped(self):
        depth = np.ones((100, 100), dtype=np.float32)
        xyz, _flow, _rgb = outputs.point_cloud(depth, np.eye(3) * 50 + np.diag([0, 0, -49]), np.zeros((100, 100, 3)),
                                               np.ones((100, 100), dtype=bool), 1000)
        assert len(xyz) <= 1000

    def test_the_ply_header_and_records(self, tmp_path):
        xyz = np.array([[1, 2, 3]], dtype=np.float32)
        flow = np.array([[0.1, 0.2, 0.3]], dtype=np.float32)
        rgb = np.array([[10, 20, 30]], dtype=np.uint8)
        path = tmp_path / "x.ply"
        assert outputs.write_ply(path, xyz, flow, rgb) == 1
        data = path.read_bytes()
        header, body = data.split(b"end_header\n", 1)
        text = header.decode()
        assert "format binary_little_endian 1.0" in text and "element vertex 1" in text
        for prop in ("float x", "uchar red", "float flow_dx", "float flow_dz"):
            assert f"property {prop}" in text
        assert "opencv-camera-frame1" in text
        assert struct.unpack("<fffBBBfff", body) == pytest.approx((1, 2, 3, 10, 20, 30, 0.1, 0.2, 0.3))


class TestDocuments:
    def test_the_npz_keys(self, tmp_path):
        path = tmp_path / "x.sceneflow.npz"
        outputs.write_npz(path, fake_flow(), np.eye(3), np.ones((4, 5), dtype=bool), 2.0)
        with np.load(path) as data:
            assert sorted(data.files) == ["depth2", "depth_scale", "flow2d", "flow3d", "intrinsics",
                                          "inverse_depth_change", "valid_mask"]
            assert data["flow3d"].dtype == np.float32 and data["valid_mask"].dtype == bool

    def test_attribute_documents_are_string_rows(self):
        doc = json.loads(outputs.attribute_document({"sceneflow_model": "nvidia/FoundationFlow", "n": 3}))
        assert doc["type"] == "attribute" and doc["updateType"] == "update"
        assert {r["metadataKey"]: r["metadataValue"] for r in doc["metadata"]} == {
            "sceneflow_model": "nvidia/FoundationFlow", "n": "3"}
        assert all(r["metadataValueType"] == "string" for r in doc["metadata"])

    def test_the_report_stays_small_text(self):
        report = {"pairs": [{"pair": f"pair_{i:06d}", "note": "x" * 400} for i in range(500)]}
        text = outputs.report_text(report)
        assert len(text.encode()) <= outputs.REPORT_MAX_BYTES
        assert json.loads(text)["pairsTruncated"] is True

    def test_flow_statistics_over_valid_pixels(self):
        valid = np.zeros((4, 5), dtype=bool)
        valid[1:3, 1:3] = True
        stats = outputs.flow_statistics(fake_flow(), valid)
        assert stats["mean_flow3d_mm"] == pytest.approx(np.hypot(20, 10), rel=1e-4)

    def test_the_video_is_h264_with_even_dimensions(self, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(outputs.subprocess, "run",
                            lambda command, **_k: calls.append(command) or subprocess.CompletedProcess(command, 0))
        frame = tmp_path / "frame_000000.png"
        frame.write_bytes(b"x")
        outputs.encode_video([frame], tmp_path / "x.mp4")
        command = calls[0]
        assert "libx264" in command and "yuv420p" in command and "pad=ceil(iw/2)*2:ceil(ih/2)*2" in command


class TestCheckpoint:
    def test_a_file_of_another_size_is_refused_before_hashing(self, tmp_path):
        path = tmp_path / model_manager.CHECKPOINT_FILENAME
        path.write_bytes(b"abc")
        with pytest.raises(model_manager.CheckpointError, match="not the 1268619147"):
            model_manager.verify_checkpoint(path, expected_sha256="0" * 64)

    def test_a_file_whose_hash_differs_is_refused(self, tmp_path, monkeypatch):
        path = tmp_path / model_manager.CHECKPOINT_FILENAME
        path.write_bytes(b"abc")
        monkeypatch.setattr(model_manager, "CHECKPOINT_SIZE_BYTES", 3)
        with pytest.raises(model_manager.CheckpointError, match="refusing to load an unknown checkpoint"):
            model_manager.verify_checkpoint(path, expected_sha256="0" * 64)
        digest = model_manager.file_sha256(path)
        assert model_manager.verify_checkpoint(path, expected_sha256=digest) == digest

    def test_the_pin_is_set(self):
        assert len(model_manager.PINNED_REVISION) == 40
        assert len(model_manager.PINNED_CHECKPOINT_SHA256) == 64, "pin the checkpoint's SHA-256"

    def test_a_verified_cache_needs_no_hugging_face_call(self, tmp_path, monkeypatch):
        monkeypatch.setattr(model_manager, "CHECKPOINT_SIZE_BYTES", 3)
        path = model_manager.pinned_checkpoint_path(str(tmp_path))
        path.parent.mkdir(parents=True)
        path.write_bytes(b"abc")
        monkeypatch.setattr(model_manager, "PINNED_CHECKPOINT_SHA256", model_manager.file_sha256(path))
        monkeypatch.setattr(model_manager, "warn_if_cache_is_not_shared", lambda _p: True)
        monkeypatch.setattr(model_manager, "_download", lambda *_a: pytest.fail("Hugging Face was called"))
        found, source = model_manager.fetch_checkpoint(str(tmp_path), "cache-bucket")
        assert found == path and source == "efs"

    def test_a_corrupt_cached_copy_is_replaced_by_a_download(self, tmp_path, monkeypatch):
        monkeypatch.setattr(model_manager, "CHECKPOINT_SIZE_BYTES", 3)
        monkeypatch.setattr(model_manager, "PINNED_CHECKPOINT_SHA256", model_manager.hashlib.sha256(b"abc").hexdigest())
        monkeypatch.setattr(model_manager, "warn_if_cache_is_not_shared", lambda _p: True)
        path = model_manager.pinned_checkpoint_path(str(tmp_path))
        path.parent.mkdir(parents=True)
        path.write_bytes(b"xyz")

        def download(hf_home, _token):
            fresh = Path(hf_home) / "fresh.pth"
            fresh.write_bytes(b"abc")
            return fresh
        monkeypatch.setattr(model_manager, "_download", download)
        found, source = model_manager.fetch_checkpoint(str(tmp_path), "cache-bucket")
        assert source == "huggingface" and found.read_bytes() == b"abc"

    def test_the_backup_uploads_the_snapshot_once_and_leaves_out_blobs(self, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(model_manager.subprocess, "run",
                            lambda command, **_k: calls.append(command) or subprocess.CompletedProcess(command, 0))
        path = model_manager.pinned_checkpoint_path(str(tmp_path))
        path.parent.mkdir(parents=True)
        path.write_bytes(b"w")
        model_manager.backup_cache_to_s3(str(tmp_path), "cache-bucket")
        (command,) = calls
        assert command[:3] == ["aws", "s3", "sync"] and "s3://cache-bucket/foundationflow/hf_cache/" in command
        assert command[command.index("--exclude") + 1] == "*/blobs/*"


class TestMain:
    @pytest.fixture
    def main(self):
        import importlib.util
        import os
        spec = importlib.util.spec_from_file_location(
            "foundationflow_main", os.path.join(os.path.dirname(os.path.dirname(__file__)), "__main__.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @pytest.mark.parametrize("relative,subdir", [
        ("/pair.zip", ""), ("//pair.zip", "/"), ("///pair.zip", "//"), ("/a//pair.zip", "a//"),
        ("/scans/cell-a/pair.zip", "scans/cell-a/"),
    ])
    def test_the_relative_subfolder_keeps_every_segment(self, main, relative, subdir):
        assert main.compute_relative_subdir("s3://b/root/x/pair.zip", "xid", relative) == subdir

    def test_the_output_prefix_keeps_empty_segments(self, main):
        assert main.prefix_uri("s3://run/out/files", "a//") == "s3://run/out/files/a//"

    def test_a_refusal_is_recorded_as_the_executions_failure(self, main, monkeypatch):
        written = {}
        monkeypatch.setattr(main, "upload_text", lambda text, uri: written.update({uri: json.loads(text)}))
        error = main.sceneflow_rules.RuleError("depth1.png is a L image; a depth PNG must be 16-bit")
        assert main.report_refusal({"outputS3AssetResultsPath": "s3://run/out/results/"}, error)
        body = written["s3://run/out/results/execution.status.json"]
        assert body == {"status": "FAILED", "error": "FoundationFlowInputRefused",
                        "cause": "depth1.png is a L image; a depth PNG must be 16-bit"}
        assert not main.report_refusal({}, error)

    def test_a_version_download_reads_that_version(self, main, tmp_path):
        command = main.input_download_command("s3://b/k/pair.zip", tmp_path / "p.zip", "v7")
        assert command[:3] == ["aws", "s3api", "get-object"] and command[command.index("--version-id") + 1] == "v7"
