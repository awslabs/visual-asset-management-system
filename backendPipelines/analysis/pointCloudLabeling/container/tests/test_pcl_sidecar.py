# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The sidecar and the attribute document."""

import hashlib
import json

import pytest
import stubs
from conftest import pcl

SIDECAR_KEY = "pipelines/p/out/files/survey/north/scan.laz.detections.json"
ATTRIBUTE_KEY = "pipelines/p/out/metadata/survey/north/scan.laz.attribute.json"


def _values(job):
    return {m["metadataKey"]: m["metadataValue"] for m in job.output("out-bucket", ATTRIBUTE_KEY)["metadata"]}


def test_sidecar_schema(job):
    assert job.run() == 0
    doc = job.output("out-bucket", SIDECAR_KEY)
    assert doc["schemaVersion"] == "1.0" and doc["kind"] == "pointcloud-detections"
    assert doc["producer"]["origin"] == "pipeline" and doc["producer"]["executionId"] == "exec-1"
    assert doc["producer"]["upstream"]["commit"] == "7bb113336d5d25931524100ef669dade11f99f53"
    assert doc["source"]["path"] == "/survey/north/scan.laz"
    assert doc["source"]["format"] == "laz" and doc["source"]["size"] == 2004
    assert len(doc["source"]["sha256"]) == 64 and doc["source"]["pointCount"] == 1000
    convention = doc["model"]["boxConvention"]
    assert convention["centerOrigin"] == "gravity" and convention["sizeOrder"] == ["dx", "dy", "dz"]
    assert convention["verified"] is False and convention["verifiedFields"] == ["centerOrigin", "sizeOrder"]
    assert doc["frame"]["matrix3x3"] == [[1, 0, 0], [0, 1, 0], [0, 0, 1]] and doc["frame"]["determinant"] == 1
    assert doc["frame"]["applied"] == "none" and doc["frame"]["translation"] == [0, 0, 0]
    assert doc["sampling"]["detectionsRefer"] == "metric-coordinates" and doc["sampling"]["indexSpace"] == "none"
    assert doc["artifacts"] == {"pointLabels": None} and doc["extensions"] == {}
    first = doc["detections"][0]
    assert first["id"] == "det_0001" and first["confidence"] == 0.8732
    assert first["bbox_obb"] == {"center": [1.0, 2.0, 3.0], "size": [0.5, 0.5, 1.0], "heading": 0.25}
    assert first["bbox_aabb"] == {"min": [0.0, 1.0, 2.0], "max": [2.0, 3.0, 4.0]}
    assert first["origin"] == "model" and first["status"] == "proposed" and "labelRaw" not in first


def test_no_local_path_anywhere(job):
    assert job.run() == 0
    text = json.dumps(job.output("out-bucket", SIDECAR_KEY)) + json.dumps(job.output("out-bucket", ATTRIBUTE_KEY))
    for fragment in (str(job.tmp_path), "/tmp", "pcl-", "input.laz"):
        assert fragment not in text


@pytest.mark.parametrize("name,expected", [("scan.laz", "scan.laz.detections.json"),
                                           ("scan.LAZ", "scan.LAZ.detections.json"),
                                           ("a.b.e57", "a.b.e57.detections.json")])
def test_names_append_the_suffix_to_the_full_name(up, name, expected):
    sidecar = pcl("sidecar")
    assert sidecar.sidecar_name(name) == expected
    assert sidecar.attribute_name(name) == name + ".attribute.json"


def test_an_uppercase_extension_runs(job):
    key = "assets/asset1/survey/north/scan.LAZ"
    job.params["stages"][0]["inputFile"]["objectKey"] = key
    job.params["inputAsset"]["relativePath"] = "/survey/north/scan.LAZ"
    job.store[("asset-bucket", key)] = b"LASF" + b"\0" * 10
    assert job.run() == 0
    doc = job.output("out-bucket", "pipelines/p/out/files/survey/north/scan.LAZ.detections.json")
    assert doc["source"]["format"] == "laz"


def test_label_pattern(up):
    sidecar = pcl("sidecar")
    assert sidecar.apply_label_pattern("shower curtain", 13) == ("shower curtain", None)
    assert sidecar.apply_label_pattern("a" * 64, 1)[1] is None
    for bad in ("a" * 65, "<script>", "", "\u00e9", "x\ny"):
        label, raw = sidecar.apply_label_pattern(bad, 7)
        assert label == "class_7" and raw == bad[:256]


def test_label_raw_appears_only_when_the_pattern_replaced_the_label(job, up):
    stubs.write_checkpoint(job.weights_file, classes=["<img src=x>"] + stubs.CRAS9[1:])
    data = job.weights_file.read_bytes()
    job.store[("weights-bucket", "models/model.pth")] = data
    job.params["weights"]["sha256"] = hashlib.sha256(data).hexdigest()
    up.detections = [up.models.Detection("<img src=x>", 0.9, [0] * 3, [1] * 3, 0),
                     up.models.Detection("window", 0.9, [0] * 3, [1] * 3, 0)]
    assert job.run() == 0
    first, second = job.output("out-bucket", SIDECAR_KEY)["detections"]
    assert first["label"] == "class_0" and first["labelRaw"] == "<img src=x>"
    assert second["label"] == "window" and "labelRaw" not in second
    assert _values(job)["pcl_classes"] == "class_0,window"


def test_a_non_default_frame_is_recorded(job, up):
    job.params["options"] = {"coordFrame": "y-up"}
    assert job.run() == 0
    frame = job.output("out-bucket", SIDECAR_KEY)["frame"]
    assert frame["sourceFrame"] == "y-up" and frame["applied"] == "rotation" and frame["determinant"] == 1
    sidecar = pcl("sidecar")
    for name, matrix in sidecar.FRAME_MATRICES.items():
        assert sidecar.determinant(matrix) == 1, name


def test_unknown_fields_survive_a_round_trip(job):
    assert job.run() == 0
    doc = job.output("out-bucket", SIDECAR_KEY)
    doc["x-vendor"] = {"a": 1}
    doc["extensions"]["edits"] = [{"by": "tool"}]
    doc["detections"][0]["x-note"] = "kept"
    assert json.loads(json.dumps(doc)) == doc


def test_attributes(job):
    assert job.run() == 0
    doc = job.output("out-bucket", ATTRIBUTE_KEY)
    assert doc["type"] == "attribute" and doc["updateType"] == "update"
    values = _values(job)
    assert set(values) == {"pcl_detectionCount", "pcl_classes", "pcl_classCounts", "pcl_minConfidence",
                           "pcl_architecture", "pcl_weightsSha256", "pcl_sourceVersionId", "pcl_runAt",
                           "pcl_status"}
    assert all(isinstance(v, str) for v in values.values())
    assert values["pcl_classes"] == "chair,door"
    assert json.loads(values["pcl_classCounts"]) == {"chair": 1, "door": 1}
    assert values["pcl_sourceVersionId"] == "in-v1" and values["pcl_architecture"] == "fcaf3d_scannet"
    assert values["pcl_minConfidence"] == "0.5" and values["pcl_weightsSha256"] == job.weights_sha


def test_zero_detections_gives_status_empty_and_still_writes_attributes(job, up):
    up.detections = []
    assert job.run() == 0
    values = _values(job)
    assert values["pcl_status"] == "empty" and values["pcl_detectionCount"] == "0" and values["pcl_classes"] == ""
    assert job.output("out-bucket", SIDECAR_KEY)["detections"] == []


def test_the_backend_registry_names_one_backend(up):
    backend = pcl("backend")
    assert list(backend.BACKENDS) == ["mmdetection3d"]
    spec = backend.BACKENDS["mmdetection3d"]
    assert callable(spec.load) and callable(spec.detect_to_common)
