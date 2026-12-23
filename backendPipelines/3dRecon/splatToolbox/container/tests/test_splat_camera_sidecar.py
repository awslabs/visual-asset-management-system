#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Tests for the camera file the splatToolbox container writes into the viewer data of each splat output.

The viewers open a splat at the training camera this file names, so a wrong axis map or a wrong pose
opens the viewer facing away from the scene or inside a wall, and a wrong key leaves the file where no
viewer reads it. The maps are measured against the model's gaussians, so these tests drive the
measurement with known maps rather than restating them.
"""

import builtins
import gzip
import json
import os
import struct
import sys
import tarfile
import tracemalloc
from unittest.mock import MagicMock

import numpy as np
import pytest
from scipy.spatial import cKDTree

from vams_utils import camera_sidecar

# The map the default export chain applies to .ply and .sog outputs: (x, y, z) -> (-x, -z, -y).
PLY_EXPORT_MAP = np.array([[-1, 0, 0], [0, 0, -1], [0, -1, 0]], dtype=float)
# The map it applies to .spz outputs: (x, y, z) -> (x, -z, y).
SPZ_EXPORT_MAP = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], dtype=float)


def _scene_points(count=4000, seed=1):
    """An asymmetric cloud: no signed axis permutation other than the identity maps it onto itself."""
    rng = np.random.default_rng(seed)
    points = rng.normal(size=(count, 3)) * np.array([3.0, 1.0, 0.4]) + np.array([2.0, -1.0, 0.5])
    return np.vstack([points, rng.uniform(-0.5, 0.5, size=(count // 4, 3)) + np.array([6.0, 0.0, 0.0])])


def _write_ply(path, points, extra_properties=("flag:u1", "opacity:<f4")):
    """A binary PLY with ``x``, ``y``, ``z`` and the given extra vertex properties (``name:dtype``)."""
    types = {"u1": "uchar", "<f4": "float"}
    extras = [entry.split(":", 1) for entry in extra_properties]
    header = ("ply\nformat binary_little_endian 1.0\n"
              f"element vertex {len(points)}\n"
              "property float x\nproperty float y\nproperty float z\n"
              + "".join(f"property {types[kind]} {name}\n" for name, kind in extras)
              + "end_header\n")
    rows = np.zeros(len(points), dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4")] + [
        (name, kind) for name, kind in extras])
    rows["x"], rows["y"], rows["z"] = points[:, 0], points[:, 1], points[:, 2]
    with open(path, "wb") as handle:
        handle.write(header.encode("ascii"))
        handle.write(rows.tobytes())


def _write_spz(path, points, fractional_bits=12, trailing=b""):
    fixed = np.round(points * (1 << fractional_bits)).astype(np.int64) & 0xFFFFFF
    packed = np.stack([fixed & 0xFF, (fixed >> 8) & 0xFF, (fixed >> 16) & 0xFF], axis=-1)
    header = struct.pack("<IIIBBBB", 0x5053474E, 3, len(points), 0, fractional_bits, 0, 0)
    with gzip.open(path, "wb") as handle:
        handle.write(header + packed.astype(np.uint8).tobytes() + trailing)


def _write_colmap(model_dir, points, images):
    """A COLMAP binary model: ``points`` maps a point id to its xyz; ``images`` lists
    ``(name, quaternion wxyz, translation, observed point ids)``, -1 for an untriangulated keypoint."""
    model_dir.mkdir(parents=True, exist_ok=True)
    with open(model_dir / "points3D.bin", "wb") as handle:
        handle.write(struct.pack("<Q", len(points)))
        for point_id, xyz in points.items():
            handle.write(struct.pack("<Q3d", point_id, *xyz) + bytes([200, 200, 200])
                         + struct.pack("<dQ", 0.5, 2) + struct.pack("<iiii", 1, 0, 2, 0))
    with open(model_dir / "images.bin", "wb") as handle:
        handle.write(struct.pack("<Q", len(images)))
        for image_id, (name, quaternion, translation, observed) in enumerate(images, start=1):
            handle.write(struct.pack("<i7di", image_id, *quaternion, *translation, 1))
            handle.write(name.encode() + b"\x00" + struct.pack("<Q", len(observed)))
            for index, point_id in enumerate(observed):
                handle.write(struct.pack("<ddq", float(index), 0.0, point_id))


def _look_at_pose(position, target, world_up=(0.0, 0.0, 1.0)):
    """A camera-to-world matrix with OpenGL axes (-Z forward, +Y up)."""
    position, target = np.asarray(position, float), np.asarray(target, float)
    forward = (target - position) / np.linalg.norm(target - position)
    right = np.cross(forward, world_up)
    right /= np.linalg.norm(right)
    up = np.cross(right, forward)
    pose = np.eye(4)
    pose[:3, 0], pose[:3, 1], pose[:3, 2], pose[:3, 3] = right, up, -forward, position
    return pose


def _dataparser_matrix(scale=0.25, angle=0.4, offset=(0.1, -0.2, 0.3)):
    c, s = np.cos(angle), np.sin(angle)
    matrix = np.eye(4)
    matrix[:3, :3] = scale * np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    matrix[:3, 3] = offset
    return matrix


# The COLMAP-to-nerfstudio conversion's applied_transform (swap y/z, negate the new z).
APPLIED_TRANSFORM = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, -1.0, 0.0, 0.0]]


def _transforms(world_poses, applied=APPLIED_TRANSFORM, height=720, width=1280, focal_y=1040.0):
    """A nerfstudio transforms.json whose frame poses carry ``applied`` on top of ``world_poses``."""
    applied4 = np.vstack([np.array(applied), [0.0, 0.0, 0.0, 1.0]])
    return {
        "w": width, "h": height, "fl_x": focal_y, "fl_y": focal_y,
        "applied_transform": applied,
        "frames": [{"file_path": f"images/frame-{i:05d}.png",
                    "transform_matrix": (applied4 @ pose).tolist()}
                   for i, pose in enumerate(world_poses)],
    }


def _index(model):
    """The KD-tree and scene extent ``publish`` builds once for every format's match."""
    return cKDTree(model), camera_sidecar.scene_extent(model)


@pytest.mark.unit
class TestReaders:
    def test_ply_positions_come_from_the_named_columns(self, tmp_path):
        points = _scene_points(50)
        _write_ply(tmp_path / "s.ply", points)
        assert np.allclose(camera_sidecar.read_ply_positions(str(tmp_path / "s.ply")), points, atol=1e-5)

    def test_a_text_ply_is_refused(self, tmp_path):
        (tmp_path / "s.ply").write_text(
            "ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\nend_header\n0\n")
        with pytest.raises(ValueError):
            camera_sidecar.read_ply_positions(str(tmp_path / "s.ply"))

    def test_a_ply_whose_first_element_is_not_the_vertex_element_is_refused(self, tmp_path):
        """The vertex records are read from the end of the header, which holds only when they come first."""
        (tmp_path / "s.ply").write_bytes(
            b"ply\nformat binary_little_endian 1.0\nelement face 1\nproperty uchar n\n"
            b"element vertex 1\nproperty float x\nproperty float y\nproperty float z\nend_header\n"
            + bytes(13))
        with pytest.raises(ValueError):
            camera_sidecar.read_ply_positions(str(tmp_path / "s.ply"))

    def test_a_ply_that_ends_inside_its_vertices_is_refused(self, tmp_path):
        _write_ply(tmp_path / "s.ply", _scene_points(50))
        data = (tmp_path / "s.ply").read_bytes()
        (tmp_path / "s.ply").write_bytes(data[:-20])
        with pytest.raises(ValueError):
            camera_sidecar.read_ply_positions(str(tmp_path / "s.ply"))

    def test_only_the_position_columns_of_a_ply_are_held_in_memory(self, tmp_path):
        """A splat PLY has about 60 properties per gaussian; reading the whole vertex block to take three
        held about 1 GB per file for a few million gaussians. The records are read a chunk
        at a time and only x, y and z are kept, 24 bytes per gaussian."""
        count, chunk = 200_000, 4096
        extras = [f"f_rest_{i}:<f4" for i in range(45)] + ["opacity:<f4"]
        points = np.random.default_rng(3).normal(size=(count, 3))
        _write_ply(tmp_path / "big.ply", points, extra_properties=extras)
        record_bytes = 4 * (3 + len(extras))
        tracemalloc.start()
        try:
            positions = camera_sidecar.read_ply_positions(str(tmp_path / "big.ply"), chunk_records=chunk)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert np.allclose(positions, points, atol=1e-5)
        # The positions and one chunk of records, far below the whole vertex block.
        bound = count * 24 + 2 * chunk * record_bytes
        assert peak < bound < count * record_bytes / 4

    @pytest.mark.parametrize("chunk_records", [1, 7, 50, 64])
    def test_every_chunk_lands_in_its_rows(self, tmp_path, chunk_records):
        points = _scene_points(50)
        _write_ply(tmp_path / "s.ply", points)
        positions = camera_sidecar.read_ply_positions(str(tmp_path / "s.ply"), chunk_records=chunk_records)
        assert np.allclose(positions, points, atol=1e-5)

    def test_a_ply_without_vertices_has_no_positions(self, tmp_path):
        _write_ply(tmp_path / "s.ply", np.empty((0, 3)))
        assert camera_sidecar.read_ply_positions(str(tmp_path / "s.ply")).shape == (0, 3)

    def test_spz_positions_are_the_stored_fixed_point_values(self, tmp_path):
        points = _scene_points(50)
        _write_spz(tmp_path / "s.spz", points)
        decoded = camera_sidecar.read_positions(str(tmp_path / "s.spz"))
        assert np.abs(decoded - points).max() <= 0.5 / 4096 + 1e-9

    def test_only_the_spz_header_and_positions_are_decompressed(self, tmp_path, monkeypatch):
        """The rest of the record (alpha, colours, scales, rotations, harmonics) follows the positions."""
        points = _scene_points(50)
        _write_spz(tmp_path / "s.spz", points, trailing=bytes(5000))
        reads = []
        real_read = gzip.GzipFile.read

        def recording_read(self, size=-1):
            reads.append(size)
            return real_read(self, size)

        monkeypatch.setattr(gzip.GzipFile, "read", recording_read)
        camera_sidecar.read_positions(str(tmp_path / "s.spz"))
        assert reads == [16, len(points) * 9]

    def test_an_spz_file_that_ends_inside_its_positions_is_refused(self, tmp_path):
        with gzip.open(tmp_path / "s.spz", "wb") as handle:
            handle.write(struct.pack("<IIIBBBB", 0x5053474E, 3, 100, 0, 12, 0, 0) + bytes(90))
        with pytest.raises(ValueError):
            camera_sidecar.read_positions(str(tmp_path / "s.spz"))


@pytest.mark.unit
class TestSignedAxisMap:
    @pytest.mark.parametrize("matrix", [PLY_EXPORT_MAP, SPZ_EXPORT_MAP, np.eye(3)])
    def test_it_measures_the_map_the_export_applied(self, matrix):
        model = _scene_points()
        stored = np.random.default_rng(2).permutation(model @ matrix.T)
        assert np.array_equal(camera_sidecar.signed_axis_map(*_index(model), stored), matrix)

    def test_a_file_holding_part_of_the_model_still_matches(self):
        """An output crop keeps a subset; distances run from the file to the model, so it matches."""
        model = _scene_points()
        stored = (model @ PLY_EXPORT_MAP.T)[model[:, 0] > 2.5]
        assert np.array_equal(camera_sidecar.signed_axis_map(*_index(model), stored), PLY_EXPORT_MAP)

    def test_fixed_point_quantization_still_matches(self):
        model = _scene_points()
        stored = np.round((model @ SPZ_EXPORT_MAP.T) * 4096) / 4096
        assert np.array_equal(camera_sidecar.signed_axis_map(*_index(model), stored), SPZ_EXPORT_MAP)

    def test_unrelated_gaussians_have_no_map(self):
        model = _scene_points(seed=1)
        assert camera_sidecar.signed_axis_map(*_index(model), _scene_points(seed=7) * 1.7) is None

    def test_an_empty_file_has_no_map(self):
        assert camera_sidecar.signed_axis_map(*_index(_scene_points()), np.empty((0, 3))) is None


@pytest.mark.unit
class TestDataparserTransforms:
    def test_the_scale_is_folded_into_the_matrix(self):
        transform = _dataparser_matrix(scale=1.0)[:3]
        matrix = camera_sidecar.dataparser_matrix({"transform": transform.tolist(), "scale": 0.5})
        assert np.allclose(matrix[:3], 0.5 * transform)
        assert np.allclose(matrix[3], [0, 0, 0, 1])

    def test_the_newest_training_run_is_read(self, tmp_path):
        """A resumed training run writes a second file, and the export reads that run."""
        first = _write_dataparser_transforms(tmp_path, "train-stage-1")
        second = _write_dataparser_transforms(tmp_path, "train-stage-2")
        os.utime(first, (1000, 1000))
        os.utime(second, (2000, 2000))
        assert camera_sidecar.find_dataparser_transforms(str(tmp_path)) == str(second)

    def test_no_training_run_has_no_file(self, tmp_path):
        assert camera_sidecar.find_dataparser_transforms(str(tmp_path)) is None


@pytest.mark.unit
class TestTrainingCameras:
    def test_poses_land_in_the_model_frame(self):
        world = _look_at_pose([4.0, -3.0, 1.5], [0.0, 0.0, 0.5])
        model = _dataparser_matrix()
        camera, = camera_sidecar.training_cameras(_transforms([world]), model)
        expected_forward = model[:3, :3] @ -world[:3, 2]
        assert np.allclose(camera["position"], model[:3, :3] @ world[:3, 3] + model[:3, 3])
        assert np.allclose(camera["forward"], expected_forward / np.linalg.norm(expected_forward))
        assert camera["image"] == "frame-00000.png"
        assert camera["fovY"] == pytest.approx(np.degrees(2 * np.arctan(720 / (2 * 1040.0))))
        assert camera["aspect"] == pytest.approx(1280 / 720)

    def test_without_an_applied_transform_the_poses_are_used_as_they_are(self):
        world = _look_at_pose([4.0, -3.0, 1.5], [0.0, 0.0, 0.5])
        transforms = _transforms([world], applied=np.eye(4)[:3].tolist())
        del transforms["applied_transform"]
        camera, = camera_sidecar.training_cameras(transforms, np.eye(4))
        assert np.allclose(camera["position"], world[:3, 3])
        assert np.allclose(camera["up"], world[:3, 1])


@pytest.mark.unit
class TestColmapViewScores:
    def test_points_seen_and_their_median_depth_come_from_the_model(self, tmp_path):
        """An untriangulated keypoint (-1) and a point behind the camera are not seen."""
        points = {1: (0.0, 0.0, 2.0), 2: (0.0, 0.0, 4.0), 3: (0.0, 0.0, 9.0), 4: (0.0, 0.0, -3.0)}
        identity = (1.0, 0.0, 0.0, 0.0)
        _write_colmap(tmp_path, points, [
            ("images/a.png", identity, (0.0, 0.0, 0.0), [1, 2, 3, 4, -1]),
            ("b.png", identity, (0.0, 0.0, 1.0), [2]),
        ])
        scores = camera_sidecar.colmap_view_scores(str(tmp_path))
        assert scores["a.png"] == (3, pytest.approx(4.0))
        assert scores["b.png"] == (1, pytest.approx(5.0))


@pytest.mark.unit
class TestInitialView:
    def _cameras(self, count=3):
        poses = [_look_at_pose([float(i), -5.0, 0.0], [float(i), 0.0, 0.0]) for i in range(count)]
        return camera_sidecar.training_cameras(_transforms(poses, applied=np.eye(4)[:3].tolist()), np.eye(4))

    def test_the_image_seeing_the_most_points_furthest_away_is_chosen(self):
        """A blurred frame sees few points and a close-up sees them near; neither is chosen."""
        cameras = self._cameras()
        scores = {"frame-00000.png": (10, 2.0), "frame-00001.png": (800, 1.7),
                  "frame-00002.png": (900, 0.5)}
        index, target = camera_sidecar.pick_initial_view(cameras, scores, 0.5, 1.0)
        assert index == 1
        assert np.allclose(target, cameras[1]["position"] + cameras[1]["forward"] * 1.7 * 0.5)

    def test_without_scores_the_middle_camera_is_chosen(self):
        cameras = self._cameras(5)
        index, target = camera_sidecar.pick_initial_view(cameras, {}, 0.5, 2.0)
        assert cameras[index]["image"] == "frame-00002.png"
        assert np.allclose(target, cameras[index]["position"] + cameras[index]["forward"] * 2.0)


def _write_dataparser_transforms(code, stage="train-stage-1", scale=1.0):
    run = code / "outputs" / "unnamed" / "splatfacto" / stage
    run.mkdir(parents=True, exist_ok=True)
    path = run / "dataparser_transforms.json"
    path.write_text(json.dumps({"transform": np.eye(4)[:3].tolist(), "scale": scale}))
    return path


def _write_run(dataset, code, model_points, formats=(".ply", ".sog", ".spz")):
    """A finished run's local files: the model, its dataparser transform, the poses and the exports."""
    exports = dataset / "exports"
    exports.mkdir(parents=True)
    _write_ply(exports / "splat.ply", model_points)
    _write_dataparser_transforms(code)
    centre = model_points.mean(axis=0)
    poses = [_look_at_pose(centre + [3.0 * np.cos(a), -12.0, 3.0 * np.sin(a)], centre)
             for a in np.linspace(0, 1, 5)]
    (dataset / "transforms.json").write_text(json.dumps(_transforms(poses, applied=np.eye(4)[:3].tolist())))
    if ".ply" in formats:
        _write_ply(exports / "orig.ply", model_points @ PLY_EXPORT_MAP.T)
    if ".sog" in formats:
        _write_ply(exports / "sog.ply", model_points @ PLY_EXPORT_MAP.T)
    if ".spz" in formats:
        _write_spz(exports / "spz.spz", model_points @ SPZ_EXPORT_MAP.T)


class RecordingS3:
    """Lists the given keys and records each ``put_object``. Not a ``MagicMock``: a mock's listing
    ``.get('Contents')`` is truthy, so every check would pass whatever the code did."""

    def __init__(self, keys=(), put_error=None):
        self._keys = list(keys)
        self._put_error = put_error
        self.puts = []

    def list_objects_v2(self, **kwargs):
        keys = [key for key in self._keys if key.startswith(kwargs["Prefix"])]
        return {"KeyCount": len(keys), "Contents": [{"Key": key} for key in keys]}

    def put_object(self, **kwargs):
        if self._put_error is not None:
            raise self._put_error
        self.puts.append(kwargs)


# The run's output files folder in the run bucket, and the output asset the output step lands them in:
# asset-1, stored at asset-1/ in database db1, with the workflow's default /{{executionId}}/ extension.
_PREFIX = "pipelines/3dRecon-splat-toolbox/job/output/exec-1/files/"
_TARGET = camera_sidecar.ViewerDataTarget(bucket="aux-bucket", database_id="db1", asset_id="asset-1",
                                          location="asset-1/", path_extension="/exec-1/", pipeline_suffix="",
                                          execution_id="exec-1")


def _publish(tmp_path, outputs, viewer_data, prefix=_PREFIX, target=_TARGET, log=lambda message: None):
    """``publish`` for a run written by ``_write_run`` under ``tmp_path``."""
    return camera_sidecar.publish(str(tmp_path / "train"), str(tmp_path / "code"), "run-bucket", prefix,
                                  outputs, target, viewer_data, log=log)


def _staged(*names):
    return RecordingS3(keys=[f"{_PREFIX}{name}" for name in names])


@pytest.mark.unit
class TestPublish:
    def test_each_splat_output_gets_a_camera_file_in_its_viewer_data(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        outputs = _staged("scene.ply", "scene.sog", "scene.spz", "scene.usdz", "render_thumbnail.png",
                          "output/model.tar.gz")
        viewer_data = RecordingS3()
        written = _publish(tmp_path, outputs, viewer_data)
        # The output step lands files/scene.ply at asset-1/exec-1/scene.ply; its viewer data is
        # db1/asset-1/exec-1/scene.ply/preview/.
        assert written == [f"db1/asset-1/exec-1/scene.{ext}/preview/cameras.json"
                           for ext in ("ply", "sog", "spz")]
        assert [put["Key"] for put in viewer_data.puts] == written
        assert all(put["Bucket"] == "aux-bucket" and put["ContentType"] == "application/json"
                   for put in viewer_data.puts)
        # Nothing is written beside the outputs, so the output step ingests no camera file into the asset.
        assert outputs.puts == []

    def test_each_camera_file_describes_its_own_file(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        viewer_data = RecordingS3()
        _publish(tmp_path, _staged("scene.ply", "scene.sog", "scene.spz"), viewer_data)
        documents = [json.loads(put["Body"]) for put in viewer_data.puts]
        assert [document["files"] for document in documents] == [
            {".ply": {"matrix": PLY_EXPORT_MAP.astype(int).tolist()}},
            {".sog": {"matrix": PLY_EXPORT_MAP.astype(int).tolist()}},
            {".spz": {"matrix": SPZ_EXPORT_MAP.astype(int).tolist()}},
        ]
        for document in documents:
            assert document["schema"] == "vams.splat.cameras" and document["version"] == 1
            assert len(document["cameras"]) == 5
            assert 0 <= document["initialView"]["camera"] < 5

    def test_each_camera_file_names_the_output_asset_and_the_execution(self, tmp_path):
        """The file is written before the output step decides whether it lands each output, so a viewer
        uses it only for a file of this asset whose viewed version this execution wrote."""
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        viewer_data = RecordingS3()
        _publish(tmp_path, _staged("scene.ply", "scene.sog"), viewer_data)
        assert [json.loads(put["Body"])["output"] for put in viewer_data.puts] == [
            {"databaseId": "db1", "assetId": "asset-1", "executionId": "exec-1"}] * 2

    def test_the_pipelines_viewer_subfolder_holds_the_file(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        viewer_data = RecordingS3()
        target = _TARGET._replace(pipeline_suffix="/SplatViewer")
        assert _publish(tmp_path, _staged("scene.sog"), viewer_data, target=target) == [
            "db1/asset-1/exec-1/scene.sog/preview/SplatViewer/cameras.json"]

    def test_without_an_output_path_extension_the_file_sits_at_the_asset_root(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        target = _TARGET._replace(path_extension="/")
        assert _publish(tmp_path, _staged("scene.sog"), RecordingS3(), target=target) == [
            "db1/asset-1/scene.sog/preview/cameras.json"]

    def test_a_single_file_assets_outputs_land_in_its_companion_folder(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        target = _TARGET._replace(location="uploads/capture.mp4")
        assert _publish(tmp_path, _staged("scene.sog"), RecordingS3(), target=target) == [
            "db1/uploads/capture.mp4/exec-1/scene.sog/preview/cameras.json"]

    def test_only_formats_the_run_uploaded_get_a_file(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        viewer_data = RecordingS3()
        _publish(tmp_path, _staged("scene.sog"), viewer_data, prefix=_PREFIX.rstrip("/"))
        assert [put["Key"] for put in viewer_data.puts] == [
            "db1/asset-1/exec-1/scene.sog/preview/cameras.json"]

    def test_a_format_whose_gaussians_do_not_match_gets_no_file(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points(), formats=(".ply", ".sog"))
        _write_spz(tmp_path / "train" / "exports" / "spz.spz", _scene_points(seed=7) * 1.7)
        viewer_data = RecordingS3()
        messages = []
        _publish(tmp_path, _staged("scene.ply", "scene.spz"), viewer_data, log=messages.append)
        assert [put["Key"] for put in viewer_data.puts] == [
            "db1/asset-1/exec-1/scene.ply/preview/cameras.json"]
        assert any("scene.spz" in message for message in messages)

    def test_the_model_tree_is_built_once_for_every_format(self, tmp_path, monkeypatch):
        """Building it once per format repeated the most expensive step for each file."""
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        built = []

        def counting_tree(points):
            built.append(len(points))
            return cKDTree(points)

        monkeypatch.setattr(camera_sidecar, "cKDTree", counting_tree)
        assert len(_publish(tmp_path, _staged("scene.ply", "scene.sog", "scene.spz"), RecordingS3())) == 3
        assert built == [len(_scene_points())]

    def test_a_definition_without_an_output_asset_writes_nothing(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        messages = []
        assert _publish(tmp_path, _staged("scene.sog"), None, target=None, log=messages.append) == []
        assert any("no output asset or execution" in message for message in messages)

    def test_a_run_without_its_model_writes_nothing(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        for path in (tmp_path / "code").rglob("dataparser_transforms.json"):
            os.remove(path)
        viewer_data = RecordingS3()
        assert _publish(tmp_path, _staged("scene.sog"), viewer_data) == []
        assert viewer_data.puts == []

    def test_a_transforms_file_without_an_applied_transform_beside_colmap_gets_nerfstudios(self, tmp_path):
        """nerfstudio assumes the legacy COLMAP applied_transform there, so the poses must too."""
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        transforms = json.loads((tmp_path / "train" / "transforms.json").read_text())
        del transforms["applied_transform"]
        (tmp_path / "train" / "transforms.json").write_text(json.dumps(transforms))
        (tmp_path / "train" / "colmap" / "sparse" / "0").mkdir(parents=True)
        viewer_data = RecordingS3()
        _publish(tmp_path, _staged("scene.ply"), viewer_data)
        legacy = np.vstack([camera_sidecar.LEGACY_COLMAP_APPLIED_TRANSFORM, [0, 0, 0, 1]])
        saved = np.array(transforms["frames"][0]["transform_matrix"])
        camera = json.loads(viewer_data.puts[0]["Body"])["cameras"][0]
        assert np.allclose(camera["position"], (np.linalg.inv(legacy) @ saved)[:3, 3], atol=1e-5)

    def test_a_transforms_file_with_an_applied_scale_writes_nothing(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        transforms = json.loads((tmp_path / "train" / "transforms.json").read_text())
        transforms["applied_scale"] = 2.0
        (tmp_path / "train" / "transforms.json").write_text(json.dumps(transforms))
        viewer_data = RecordingS3()
        assert _publish(tmp_path, _staged("scene.ply"), viewer_data) == []
        assert viewer_data.puts == []

    def test_the_colmap_model_chooses_the_initial_view_and_the_near_plane_is_recorded(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        # Five frames; COLMAP saw the most in frame 3 (identity poses: depth is each point's z).
        points = {i: (0.0, 0.0, 1.0 + i) for i in range(1, 40)}
        identity = (1.0, 0.0, 0.0, 0.0)
        _write_colmap(tmp_path / "train" / "colmap" / "sparse" / "0", points, [
            (f"frame-{i:05d}.png", identity, (0.0, 0.0, 0.0), list(range(1, 4 + 10 * (i == 3))))
            for i in range(5)])
        viewer_data = RecordingS3()
        _publish(tmp_path, _staged("scene.ply"), viewer_data)
        document = json.loads(viewer_data.puts[0]["Body"])
        assert document["cameras"][document["initialView"]["camera"]]["image"] == "frame-00003.png"
        assert document["nearPlane"] == 0.01

    def test_a_failed_write_leaves_the_other_outputs_camera_files_written(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        failing_key = "db1/asset-1/exec-1/scene.sog/preview/cameras.json"

        class FailingOnce(RecordingS3):
            def put_object(self, **kwargs):
                if kwargs["Key"] == failing_key:
                    raise RuntimeError("throttled")
                super().put_object(**kwargs)

        messages = []
        viewer_data = FailingOnce()
        written = _publish(tmp_path, _staged("scene.ply", "scene.sog", "scene.spz"), viewer_data,
                           log=messages.append)
        assert written == ["db1/asset-1/exec-1/scene.ply/preview/cameras.json",
                           "db1/asset-1/exec-1/scene.spz/preview/cameras.json"]
        assert [put["Key"] for put in viewer_data.puts] == written
        assert any("scene.sog" in message and "throttled" in message for message in messages)

    def test_a_failed_write_does_not_raise(self, tmp_path):
        """The camera file is an aid to viewing: the run's outputs are already uploaded."""
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        messages = []
        viewer_data = RecordingS3(put_error=RuntimeError("denied"))
        assert _publish(tmp_path, _staged("scene.sog"), viewer_data, log=messages.append) == []
        assert any("denied" in message for message in messages)


@pytest.mark.unit
class TestViewerDataTarget:
    _BLOCK = {"bucketName": "aux-bucket", "databaseId": "db1", "assetId": "asset-1",
              "assetRootS3Key": "asset-1/", "fileBaseExecutionPathExtension": "/exec-1/", "pipelineSuffix": "",
              "executionId": "exec-1"}

    def test_the_block_constructpipeline_writes_names_the_target(self):
        assert camera_sidecar.viewer_data_target(self._BLOCK) == _TARGET

    @pytest.mark.parametrize("missing",
                             ["bucketName", "databaseId", "assetId", "assetRootS3Key", "executionId"])
    def test_a_block_without_a_bucket_asset_or_execution_names_none(self, missing):
        assert camera_sidecar.viewer_data_target(dict(self._BLOCK, **{missing: ""})) is None

    @pytest.mark.parametrize("block", [None, {}, "x"])
    def test_a_definition_without_the_block_names_none(self, block):
        assert camera_sidecar.viewer_data_target(block) is None

    def test_a_block_without_an_extension_lands_outputs_at_the_asset_root(self):
        target = camera_sidecar.viewer_data_target(dict(self._BLOCK, fileBaseExecutionPathExtension=""))
        assert target.camera_file_key("scene.ply") == "db1/asset-1/scene.ply/preview/cameras.json"


# ---------------------------------------------------------------------------------------------------------
# The entry point
# ---------------------------------------------------------------------------------------------------------

@pytest.mark.unit
def test_the_entry_point_publishes_after_the_output_check_and_before_the_success_callback(container_dir):
    """A camera file written before the output check would be written for a run that produced nothing; one
    written after the success callback would race the output step, which runs once the task succeeds."""
    with open(os.path.join(container_dir, "__main__.py"), "r", encoding="utf-8") as handle:
        source = handle.read()
    main = source[source.index("def main():"):]
    check = main.index("no_output_cause = missing_output_cause(")
    publish = main.index("publish_camera_files(")
    success = main.index("send_task_success(")
    assert check < publish < success
    # The import and the S3 clients live inside publish_camera_files' guard, not in main().
    assert "camera_sidecar" not in main


def _definition(viewer_data=True):
    stage = {
        "type": "SPLAT",
        "inputFile": {"bucketName": "asset-bucket", "objectKey": "asset-1/capture.zip",
                      "fileExtension": ".zip"},
        "outputFiles": {"bucketName": "run-bucket", "objectDir": _PREFIX},
    }
    if viewer_data:
        stage["outputViewerData"] = dict(TestViewerDataTarget._BLOCK)
    return {
        "jobName": "splat-job",
        "stages": [stage],
        "bucketRegions": {},
        "inputMetadataS3Location": "s3://run-bucket/run/metadata.json",
        "inputConfigurationS3Location": "s3://run-bucket/run/configuration.json",
        "externalSfnTaskToken": "task-token-placeholder",
    }


@pytest.mark.unit
class TestTheCameraFileCannotFailAFinishedRun:
    """``__main__.publish_camera_files`` imports the module (which needs numpy and scipy) and builds its S3
    clients inside its own guard: an error there is logged and the run still reports success."""

    _EXPORTED = ("S3_INPUT", "FILENAME", "S3_OUTPUT", "UUID", "AWS_BATCH_JOB_ID", "DATASET_PATH",
                 "MODEL_PATH", "VAMS_INPUT_METADATA", "VAMS_INPUT_PARAMETERS", "MODEL", "NUM_GAUSSIANS")

    def _run_main(self, container_main, monkeypatch, tmp_path, vams_s3):
        (tmp_path / "config.json").write_text("{}")
        monkeypatch.chdir(tmp_path)
        # Registered with monkeypatch first, so whatever main() exports is removed after the test.
        for key in self._EXPORTED + (container_main.BUCKET_REGIONS_ENV, container_main.INPUT_VERSION_ENV):
            monkeypatch.setenv(key, "")
            os.environ.pop(key)
        monkeypatch.setattr(container_main.sys, "argv", ["__main__.py", json.dumps(_definition())])
        manifest_io = MagicMock()
        manifest_io.fetch_metadata.return_value = {}
        manifest_io.fetch_input_configuration.return_value = {}
        boto3 = MagicMock()
        monkeypatch.setattr(container_main, "manifest_io", manifest_io)
        monkeypatch.setattr(container_main, "vams_s3", vams_s3)
        monkeypatch.setattr(container_main, "boto3", boto3)
        # The run itself: main.py succeeds and wrote its outputs; nothing touches /tmp.
        monkeypatch.setattr(container_main, "stage_baked_models", lambda *args, **kwargs: [])
        monkeypatch.setattr(container_main.os, "makedirs", lambda *args, **kwargs: None)
        monkeypatch.setattr(tarfile, "open", MagicMock())
        monkeypatch.setattr(container_main, "_run_streaming", lambda *args, **kwargs: (0, "", False))
        monkeypatch.setattr(container_main, "missing_output_cause", lambda *args, **kwargs: None)
        with pytest.raises(SystemExit) as exit_info:
            container_main.main()
        return exit_info.value.code, boto3.client.return_value

    @staticmethod
    def _vams_s3():
        vams_s3 = MagicMock()
        vams_s3.input_version_missing_cause.return_value = ""
        return vams_s3

    def test_a_failing_import_still_sends_the_success_callback(self, container_main, monkeypatch, tmp_path,
                                                                capsys):
        real_import = builtins.__import__

        def import_without_numpy(name, globals=None, locals=None, fromlist=(), level=0):
            if name.startswith("vams_utils") and "camera_sidecar" in (name + str(fromlist or ())):
                raise ImportError("No module named 'numpy'")
            return real_import(name, globals, locals, fromlist, level)

        monkeypatch.setattr(builtins, "__import__", import_without_numpy)
        code, sfn = self._run_main(container_main, monkeypatch, tmp_path, self._vams_s3())
        assert code == 0
        sfn.send_task_success.assert_called_once()
        assert sfn.send_task_success.call_args.kwargs["taskToken"] == "task-token-placeholder"
        sfn.send_task_failure.assert_not_called()
        assert "Camera file skipped: ImportError: No module named 'numpy'" in capsys.readouterr().out

    def test_a_failing_s3_client_still_sends_the_success_callback(self, container_main, monkeypatch, tmp_path,
                                                                   capsys):
        vams_s3 = self._vams_s3()

        def client_for_bucket(bucket):
            if bucket == "aux-bucket":
                raise RuntimeError("no client for the auxiliary bucket")
            return MagicMock()

        vams_s3.client_for_bucket.side_effect = client_for_bucket
        code, sfn = self._run_main(container_main, monkeypatch, tmp_path, vams_s3)
        assert code == 0
        sfn.send_task_success.assert_called_once()
        sfn.send_task_failure.assert_not_called()
        logged = capsys.readouterr().out
        assert "Camera file skipped: RuntimeError: no client for the auxiliary bucket" in logged

    def test_the_run_publishes_with_the_stage_target_and_both_clients(self, container_main, monkeypatch,
                                                                     tmp_path):
        published = []
        sidecar = MagicMock()
        sidecar.viewer_data_target.side_effect = camera_sidecar.viewer_data_target
        sidecar.publish.side_effect = lambda *args, **kwargs: published.append(args) or []
        monkeypatch.setitem(sys.modules, "vams_utils.camera_sidecar", sidecar)
        monkeypatch.setattr(sys.modules["vams_utils"], "camera_sidecar", sidecar, raising=False)
        vams_s3 = self._vams_s3()
        vams_s3.client_for_bucket.side_effect = lambda bucket: f"client:{bucket}"
        code, sfn = self._run_main(container_main, monkeypatch, tmp_path, vams_s3)
        assert code == 0
        (args,) = published
        assert args[2:] == ("run-bucket", _PREFIX, "client:run-bucket", _TARGET, "client:aux-bucket")
        sfn.send_task_success.assert_called_once()
