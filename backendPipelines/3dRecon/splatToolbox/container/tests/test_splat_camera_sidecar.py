#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Tests for the camera file the splatToolbox container writes beside its splat outputs.

The viewers open a splat at the training camera this file names, so a wrong axis map or a wrong pose
opens the viewer facing away from the scene or inside a wall. The maps are measured against the
model's gaussians, so these tests drive the measurement with known maps rather than restating them.
"""

import gzip
import json
import os
import struct

import numpy as np
import pytest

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


def _write_ply(path, points):
    header = ("ply\nformat binary_little_endian 1.0\n"
              f"element vertex {len(points)}\n"
              "property float x\nproperty float y\nproperty float z\n"
              "property uchar flag\nproperty float opacity\nend_header\n")
    rows = np.zeros(len(points), dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
                                         ("flag", "u1"), ("opacity", "<f4")])
    rows["x"], rows["y"], rows["z"] = points[:, 0], points[:, 1], points[:, 2]
    with open(path, "wb") as handle:
        handle.write(header.encode("ascii"))
        handle.write(rows.tobytes())


def _write_spz(path, points, fractional_bits=12):
    fixed = np.round(points * (1 << fractional_bits)).astype(np.int64) & 0xFFFFFF
    packed = np.stack([fixed & 0xFF, (fixed >> 8) & 0xFF, (fixed >> 16) & 0xFF], axis=-1)
    header = struct.pack("<IIIBBBB", 0x5053474E, 3, len(points), 0, fractional_bits, 0, 0)
    with gzip.open(path, "wb") as handle:
        handle.write(header + packed.astype(np.uint8).tobytes())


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

    def test_spz_positions_are_the_stored_fixed_point_values(self, tmp_path):
        points = _scene_points(50)
        _write_spz(tmp_path / "s.spz", points)
        decoded = camera_sidecar.read_positions(str(tmp_path / "s.spz"))
        assert np.abs(decoded - points).max() <= 0.5 / 4096 + 1e-9


@pytest.mark.unit
class TestSignedAxisMap:
    @pytest.mark.parametrize("matrix", [PLY_EXPORT_MAP, SPZ_EXPORT_MAP, np.eye(3)])
    def test_it_measures_the_map_the_export_applied(self, matrix):
        model = _scene_points()
        stored = np.random.default_rng(2).permutation(model @ matrix.T)
        assert np.array_equal(camera_sidecar.signed_axis_map(model, stored), matrix)

    def test_a_file_holding_part_of_the_model_still_matches(self):
        """An output crop keeps a subset; distances run from the file to the model, so it matches."""
        model = _scene_points()
        stored = (model @ PLY_EXPORT_MAP.T)[model[:, 0] > 2.5]
        assert np.array_equal(camera_sidecar.signed_axis_map(model, stored), PLY_EXPORT_MAP)

    def test_fixed_point_quantization_still_matches(self):
        model = _scene_points()
        stored = np.round((model @ SPZ_EXPORT_MAP.T) * 4096) / 4096
        assert np.array_equal(camera_sidecar.signed_axis_map(model, stored), SPZ_EXPORT_MAP)

    def test_unrelated_gaussians_have_no_map(self):
        model = _scene_points(seed=1)
        assert camera_sidecar.signed_axis_map(model, _scene_points(seed=7) * 1.7) is None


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


_PREFIX = "imports/asset-1/exec-1/"


def _publish(tmp_path, client, prefix=_PREFIX, log=lambda message: None):
    """``publish`` for a run written by ``_write_run`` under ``tmp_path``."""
    return camera_sidecar.publish(str(tmp_path / "train"), str(tmp_path / "code"), "run-bucket", prefix,
                                  client, log=log)


@pytest.mark.unit
class TestPublish:
    def test_it_writes_one_camera_file_beside_the_outputs(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        client = RecordingS3(keys=[f"{_PREFIX}scene.{ext}" for ext in ("ply", "sog", "spz", "usdz")]
                             + [f"{_PREFIX}render_thumbnail.png", f"{_PREFIX}output/model.tar.gz"])
        written = _publish(tmp_path, client)
        assert written == [f"{_PREFIX}scene.cameras.json"]
        put, = client.puts
        assert put["Bucket"] == "run-bucket" and put["ContentType"] == "application/json"
        document = json.loads(put["Body"])
        assert document["schema"] == "vams.splat.cameras" and document["version"] == 1
        assert document["files"] == {
            ".ply": {"matrix": PLY_EXPORT_MAP.astype(int).tolist()},
            ".sog": {"matrix": PLY_EXPORT_MAP.astype(int).tolist()},
            ".spz": {"matrix": SPZ_EXPORT_MAP.astype(int).tolist()},
        }
        assert len(document["cameras"]) == 5
        assert 0 <= document["initialView"]["camera"] < 5

    def test_only_formats_the_run_uploaded_are_mapped(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        client = RecordingS3(keys=[f"{_PREFIX}scene.sog"])
        _publish(tmp_path, client, prefix=_PREFIX.rstrip("/"))
        assert set(json.loads(client.puts[0]["Body"])["files"]) == {".sog"}

    def test_a_run_without_its_model_writes_nothing(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        for path in (tmp_path / "code").rglob("dataparser_transforms.json"):
            os.remove(path)
        client = RecordingS3(keys=[f"{_PREFIX}scene.sog"])
        assert _publish(tmp_path, client) == []
        assert client.puts == []

    def test_a_transforms_file_without_an_applied_transform_beside_colmap_gets_nerfstudios(self, tmp_path):
        """nerfstudio assumes the legacy COLMAP applied_transform there, so the poses must too."""
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        transforms = json.loads((tmp_path / "train" / "transforms.json").read_text())
        del transforms["applied_transform"]
        (tmp_path / "train" / "transforms.json").write_text(json.dumps(transforms))
        (tmp_path / "train" / "colmap" / "sparse" / "0").mkdir(parents=True)
        client = RecordingS3(keys=[f"{_PREFIX}scene.ply"])
        _publish(tmp_path, client)
        legacy = np.vstack([camera_sidecar.LEGACY_COLMAP_APPLIED_TRANSFORM, [0, 0, 0, 1]])
        saved = np.array(transforms["frames"][0]["transform_matrix"])
        camera = json.loads(client.puts[0]["Body"])["cameras"][0]
        assert np.allclose(camera["position"], (np.linalg.inv(legacy) @ saved)[:3, 3], atol=1e-5)

    def test_a_transforms_file_with_an_applied_scale_writes_nothing(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        transforms = json.loads((tmp_path / "train" / "transforms.json").read_text())
        transforms["applied_scale"] = 2.0
        (tmp_path / "train" / "transforms.json").write_text(json.dumps(transforms))
        client = RecordingS3(keys=[f"{_PREFIX}scene.ply"])
        assert _publish(tmp_path, client) == []
        assert client.puts == []

    def test_the_colmap_model_chooses_the_initial_view_and_the_near_plane_is_recorded(self, tmp_path):
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        # Five frames; COLMAP saw the most in frame 3 (identity poses: depth is each point's z).
        points = {i: (0.0, 0.0, 1.0 + i) for i in range(1, 40)}
        identity = (1.0, 0.0, 0.0, 0.0)
        _write_colmap(tmp_path / "train" / "colmap" / "sparse" / "0", points, [
            (f"frame-{i:05d}.png", identity, (0.0, 0.0, 0.0), list(range(1, 4 + 10 * (i == 3))))
            for i in range(5)])
        client = RecordingS3(keys=[f"{_PREFIX}scene.ply"])
        _publish(tmp_path, client)
        document = json.loads(client.puts[0]["Body"])
        assert document["cameras"][document["initialView"]["camera"]]["image"] == "frame-00003.png"
        assert document["nearPlane"] == 0.01

    def test_a_failed_write_does_not_raise(self, tmp_path):
        """The camera file is an aid to viewing: the run's outputs are already uploaded."""
        _write_run(tmp_path / "train", tmp_path / "code", _scene_points())
        client = RecordingS3(keys=[f"{_PREFIX}scene.sog"], put_error=RuntimeError("denied"))
        messages = []
        assert _publish(tmp_path, client, log=messages.append) == []
        assert any("denied" in message for message in messages)


@pytest.mark.unit
def test_the_entry_point_publishes_after_the_output_check_and_before_the_success_callback(container_dir):
    """The workflow lists the output prefix once the task succeeds, so a camera file written after the
    success callback could be missed; one written before the output check would make an empty run
    look like it produced output."""
    with open(os.path.join(container_dir, "__main__.py"), "r", encoding="utf-8") as handle:
        source = handle.read()
    check = source.index("no_output_cause = missing_output_cause(")
    publish = source.index("camera_sidecar.publish(")
    success = source.index("send_task_success(")
    assert check < publish < success
