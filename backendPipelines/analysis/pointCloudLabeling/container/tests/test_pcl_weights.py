# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Weights: integrity, weights-only enforcement, unsafe globals, class metadata and the head."""

import ast
import os

import pytest
import stubs
from conftest import PACKAGE, pcl

pytestmark = pytest.mark.unit


def _tree(path):
    with open(path, encoding="utf-8") as handle:
        return ast.parse(handle.read())


def _package_files(package_dir):
    return [os.path.join(package_dir, n) for n in sorted(os.listdir(package_dir)) if n.endswith(".py")]


# -- integrity ------------------------------------------------------------------------------------

def test_weights_are_fetched_at_the_configured_version_and_the_digest_reaches_the_sidecar(job):
    assert job.run() == 0
    gets = [e for e in job.s3_log if e[0] == "get" and e[2]["Key"] == "models/model.pth"]
    assert gets and gets[0][2]["VersionId"] == "w-v1"
    sidecar = job.output("out-bucket", job.OUTPUT_DIR + "survey/north/scan.laz.detections.json")
    assert sidecar["model"]["weights"]["sha256"] == job.weights_sha
    assert sidecar["model"]["weights"]["s3VersionId"] == "w-v1"
    assert sidecar["model"]["weights"]["origin"] == "operator"
    assert sidecar["model"]["classListSource"] == "weights-meta"


def test_a_digest_mismatch_deletes_the_file_and_exits_16(job, up):
    job.params["weights"]["sha256"] = "0" * 64
    assert job.run() == 16
    assert job.sfn.failures and "[exit 16]" in job.sfn.failures[0]["cause"]
    assert not [p for p in job.tmp_path.iterdir() if p.name.startswith("pcl-")]


def test_no_weights_and_no_optin_exits_10_with_both_remedies(job):
    job.params["weights"] = None
    assert job.run() == 10
    cause = job.sfn.failures[0]["cause"]
    errors = pcl("errors")
    assert errors.NO_WEIGHTS_MESSAGE[:200] in cause
    assert "weights.models" in errors.NO_WEIGHTS_MESSAGE and "allowNonCommercial" in errors.NO_WEIGHTS_MESSAGE
    assert "acceptNonCommercialLicenseTerms" in errors.NO_WEIGHTS_MESSAGE
    assert not [e for e in job.s3_log if e[0] == "get"]


# -- weights-only ---------------------------------------------------------------------------------

def test_weights_only_is_forced_by_assignment_and_checked(job):
    job.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "0"
    job.environ["TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"] = "1"
    assert job.run() == 0
    assert job.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] == "1"
    assert "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD" not in job.environ
    assert all(k["weights_only"] is True and k["map_location"] == "cpu" for k in job.up.load_kwargs)


def test_harden_refuses_when_the_value_cannot_be_forced(up, tmp_path):
    class Stubborn(dict):
        def __setitem__(self, key, value):
            if key != "TORCH_FORCE_WEIGHTS_ONLY_LOAD":
                super().__setitem__(key, value)

    with pytest.raises(pcl("errors").WeightsNotPlainError):
        pcl("preflight").harden_environment(str(tmp_path), False, Stubborn())


def test_the_opt_in_variable_follows_the_deployer_switch(up, tmp_path):
    preflight = pcl("preflight")
    env = {"ALLOW_NONCOMMERCIAL_WEIGHTS": "1"}
    preflight.harden_environment(str(tmp_path), False, env)
    assert "ALLOW_NONCOMMERCIAL_WEIGHTS" not in env
    preflight.harden_environment(str(tmp_path), True, env)
    assert env["ALLOW_NONCOMMERCIAL_WEIGHTS"] == "1"
    for name in ("HOME", "XDG_CACHE_HOME", "TORCH_HOME"):
        assert env[name].startswith(str(tmp_path))


FORBIDDEN_TEXT = ("weights_only=False", "--trust-checkpoint", "pickle.load", "user_checkpoints",
                  "pointcloud_detect.worker")


def test_the_package_never_unpickles_freely(package_dir):
    for path in _package_files(package_dir):
        source = open(path, encoding="utf-8").read()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "weights_only":
                assert isinstance(node.value, ast.Constant) and node.value.value is True, path
            if isinstance(node, ast.Attribute) and node.attr in ("load", "loads") \
                    and isinstance(node.value, ast.Name) and node.value.id in ("pickle", "cPickle", "dill"):
                pytest.fail(f"{path} unpickles with {node.value.id}.{node.attr}")
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert not any("user_checkpoints" in n or n.endswith(".worker") or ".worker." in n
                               for n in names), path
        code_without_docs = "\n".join(
            line for line in source.splitlines() if not line.lstrip().startswith(("#", '"""')))
        for text in ("weights_only=False", "--trust-checkpoint", "pickle.load", "backends.user_checkpoints"):
            assert text not in code_without_docs, f"{path} contains {text}"


# -- unsafe globals -------------------------------------------------------------------------------

def test_an_epoch_checkpoint_is_refused_with_the_export_message(job):
    stubs.write_checkpoint(job.weights_file, unsafe=["mmengine.logging.history_buffer.HistoryBuffer",
                                                    "numpy.core.multiarray._reconstruct"])
    data = job.weights_file.read_bytes()
    import hashlib
    job.store[("weights-bucket", "models/model.pth")] = data
    job.params["weights"]["sha256"] = hashlib.sha256(data).hexdigest()
    assert job.run() == 11
    cause = job.sfn.failures[0]["cause"]
    assert "model.pth" in cause and "epoch_*.pth" in cause and "HistoryBuffer" in cause
    assert job.up.load_kwargs == []


# -- class metadata and the head ------------------------------------------------------------------

def test_a_nine_class_file_builds_a_nine_class_head_and_loads_strictly(job, up):
    assert job.run() == 0
    model = up.backend._model
    assert model.num_classes == 9
    assert model.loaded[1] is True
    assert up.backend.class_names == stubs.CRAS9
    assert not up.parent_load_called
    assert ("init_model", "SimpleNamespace", None) in up.calls


def test_the_loader_falls_back_to_a_config_file_when_it_needs_a_path(job, up):
    up.init_model_raises_type_error = True
    assert job.run() == 0
    assert any(c[0] == "init_model" and c[1] == "str" for c in up.calls)


@pytest.mark.parametrize("kwargs", [{"extra_key": True}, {"drop_key": True}, {"wrong_shape": True}])
def test_key_or_shape_mismatch_exits_17_and_never_loads(job, up, kwargs):
    stubs.write_checkpoint(job.weights_file, **kwargs)
    import hashlib
    data = job.weights_file.read_bytes()
    job.store[("weights-bucket", "models/model.pth")] = data
    job.params["weights"]["sha256"] = hashlib.sha256(data).hexdigest()
    assert job.run() == 17
    assert not up.stub_backend_used


def test_a_head_that_does_not_match_the_class_count_exits_17(job, up):
    # The file lists nine classes but its head tensors were written for eighteen.
    stubs.write_checkpoint(job.weights_file, num_classes=18, classes=stubs.CRAS9)
    import hashlib
    data = job.weights_file.read_bytes()
    job.store[("weights-bucket", "models/model.pth")] = data
    job.params["weights"]["sha256"] = hashlib.sha256(data).hexdigest()
    assert job.run() == 17
    assert "shape mismatch" in job.sfn.failures[0]["cause"]


@pytest.mark.parametrize("classes", [None, [], ["a", "a"], ["", "b"], [1, 2]])
def test_missing_or_malformed_class_meta_exits_17(job, classes):
    stubs.write_checkpoint(job.weights_file, meta=classes is not None, classes=classes or [])
    import hashlib
    data = job.weights_file.read_bytes()
    job.store[("weights-bucket", "models/model.pth")] = data
    job.params["weights"]["sha256"] = hashlib.sha256(data).hexdigest()
    assert job.run() == 17


def test_no_skip_and_continue_path_exists(package_dir):
    source = open(os.path.join(package_dir, "backend.py"), encoding="utf-8").read()
    assert "strict=True" in source and "strict=False" not in source
    for path in _package_files(package_dir):
        tree = _tree(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                text = ast.unparse(node.type)
                assert "ImportError" not in text and "ModuleNotFoundError" not in text, path


def test_the_opt_in_uses_the_parent_loader_and_the_builtin_classes(job, up):
    job.params["weights"] = None
    job.params["allowNonCommercial"] = True
    assert job.run() == 0
    assert up.parent_load_called
    assert job.environ["ALLOW_NONCOMMERCIAL_WEIGHTS"] == "1"
    sidecar = job.output("out-bucket", job.OUTPUT_DIR + "survey/north/scan.laz.detections.json")
    assert sidecar["model"]["weights"]["origin"] == "pretrained-optin"
    assert sidecar["model"]["classListSource"] == "builtin:scannet18"
    assert up.calls and not [c for c in up.calls if c[0] == "init_model"]
    assert not [e for e in job.s3_log if e[0] == "get" and e[2]["Key"] == "models/model.pth"]


def test_detect_moves_the_box_centre_from_the_bottom_to_the_middle(up, monkeypatch):
    from types import SimpleNamespace

    import numpy

    from vams_pointcloud_labeling import backend as vams_backend

    def bottom_centre_boxes(self, tile):
        return [SimpleNamespace(center=numpy.array([1.0, 2.0, 0.0]), size=numpy.array([1.0, 0.1, 2.1]), heading=0.0)]

    monkeypatch.setattr(vams_backend.MMDet3DDetectionBackend, "detect", bottom_centre_boxes)
    detector = vams_backend.VamsDetectionBackend(device="cpu")
    detector._model_key = "fcaf3d_scannet"
    assert [list(d.center) for d in detector.detect(None)] == [[1.0, 2.0, 1.05]]

    detector._model_key = "another_model"
    assert [list(d.center) for d in detector.detect(None)] == [[1.0, 2.0, 0.0]]


def test_detect_gives_the_model_small_coordinates_and_returns_boxes_in_the_file_frame(up, monkeypatch):
    from dataclasses import dataclass
    from types import SimpleNamespace

    import numpy

    from vams_pointcloud_labeling import backend as vams_backend

    @dataclass
    class Tile:
        xyz: object
        rgb: object = None

    seen = []

    def local_detect(self, tile):
        seen.append(tile.xyz)
        if len(tile.xyz) == 0:
            return []
        middle = (tile.xyz.min(axis=0) + tile.xyz.max(axis=0)) / 2.0
        return [SimpleNamespace(center=middle, size=numpy.array([1.0, 1.0, 1.0]), heading=0.0)]

    monkeypatch.setattr(vams_backend.MMDet3DDetectionBackend, "detect", local_detect)
    detector = vams_backend.VamsDetectionBackend(device="cpu")
    detector._model_key = "another_model"

    # A UTM-scale tile: a 32-bit float resolves 0.03 m in x and 0.25 m in y at these values.
    xyz = numpy.array([[500000.125, 4000000.375, 100.5], [500006.125, 4000004.375, 103.5]])
    before = xyz.copy()
    tile = Tile(xyz=xyz)
    boxes = detector.detect(tile)

    assert float(numpy.abs(seen[0]).max()) < 10.0
    assert numpy.array_equal(seen[0].astype(numpy.float32).astype(numpy.float64), seen[0])
    assert list(boxes[0].center) == [500003.125, 4000002.375, 102.0]
    assert numpy.array_equal(xyz, before) and tile.xyz is xyz

    assert detector.detect(Tile(xyz=numpy.zeros((0, 3)))) == [] and len(seen[-1]) == 0


def test_detect_samples_the_same_points_on_every_tile(up, monkeypatch):
    import numpy

    from vams_pointcloud_labeling import backend as vams_backend

    picks = []

    def sampling_detect(self, tile):
        picks.append(list(numpy.random.choice(1000, 5)))
        return []

    monkeypatch.setattr(vams_backend.MMDet3DDetectionBackend, "detect", sampling_detect)
    detector = vams_backend.VamsDetectionBackend(device="cpu")
    detector._model_key = "fcaf3d_scannet"
    numpy.random.seed(12345)
    detector.detect(None)
    numpy.random.seed(54321)
    detector.detect(None)
    assert picks[0] == picks[1]


def test_detect_returns_only_boxes_at_or_above_the_run_confidence(up, monkeypatch):
    from types import SimpleNamespace

    import numpy

    from vams_pointcloud_labeling import backend as vams_backend

    def scored_boxes(self, tile):
        return [SimpleNamespace(center=numpy.zeros(3), size=numpy.ones(3), heading=0.0, confidence=score)
                for score in (0.9, 0.5, 0.4999, 0.01)]

    monkeypatch.setattr(vams_backend.MMDet3DDetectionBackend, "detect", scored_boxes)
    detector = vams_backend.VamsDetectionBackend(device="cpu", min_confidence=0.5)
    detector._model_key = "another_model"
    assert [d.confidence for d in detector.detect(None)] == [0.9, 0.5]

    unfiltered = vams_backend.VamsDetectionBackend(device="cpu")
    unfiltered._model_key = "another_model"
    assert [d.confidence for d in unfiltered.detect(None)] == [0.9, 0.5, 0.4999, 0.01]


def test_the_run_confidence_reaches_the_detection_backend(job, up):
    job.params["options"]["confidence"] = 0.3
    assert job.run() == 0
    assert up.backend._min_confidence == 0.3


def _overlap_removal_then_filter(boxes, threshold):
    """The upstream order: keep the best box of each close same-class group, then drop low confidence."""
    kept = []
    for box in sorted(boxes, key=lambda b: b[1], reverse=True):
        label, _, center, size = box
        if not any(label == k[0] and sum((a - b) ** 2 for a, b in zip(center, k[2])) ** 0.5 < max(k[3])
                   for k in kept):
            kept.append(box)
    return [box for box in kept if box[1] >= threshold]


def test_filtering_before_overlap_removal_gives_the_upstream_result():
    import random

    rng = random.Random(7)
    boxes = [(rng.choice(["chair", "desk"]), rng.random(),
              (rng.uniform(0, 12), rng.uniform(0, 12), rng.uniform(0, 2)),
              (rng.uniform(0.3, 2), rng.uniform(0.3, 2), rng.uniform(0.3, 2))) for _ in range(400)]
    for threshold in (0.1, 0.5, 0.9):
        early = [box for box in boxes if box[1] >= threshold]
        assert _overlap_removal_then_filter(early, threshold) == _overlap_removal_then_filter(boxes, threshold)
        assert len(early) < len(boxes)
