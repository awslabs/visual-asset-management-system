#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Batch entry of the camera extractor against a moto bucket: the contract, reruns, and no payload in logs."""

import importlib
import json
import logging

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_camera_fixtures import COMPRESSED, IMAGE, SECOND, compressed_message, image_message, mcap_bag, \
    png_bytes, gradient_rgb

pytestmark = pytest.mark.unit

BUCKET = "vams-asset-bucket-test"
AUX = "vams-aux-test"


@pytest.fixture()
def entry(monkeypatch):
    aws_environment(monkeypatch)
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
    with mock_aws():
        s3 = create_versioned_bucket(BUCKET)
        s3.create_bucket(Bucket=AUX)
        import catalogCameraEntry
        yield importlib.reload(catalogCameraEntry), s3


def bag_with_marker():
    marker = b"PIXELMARKER" * 4
    frames = [(SECOND * (i + 1), image_message(len(marker), 1, "mono8", marker, step=len(marker),
                                             frame_id="FRAMEIDMARKER")) for i in range(3)]
    png = compressed_message("png", png_bytes(gradient_rgb(6, 6)))
    return mcap_bag([("/cam/secret_topic", IMAGE, frames), ("/png", COMPRESSED, [(SECOND, png)])]), marker


def request(key="a1/rec/a.mcap", relative="/rec/a.mcap", version="v"):
    return {"bucketName": BUCKET, "objectKey": key, "versionId": version, "relativeFileKey": relative,
            "outputPrefix": "a1/"}


def test_a_run_writes_the_image_set_into_the_asset_and_a_rerun_adds_no_version(entry):
    module, s3 = entry
    data, _ = bag_with_marker()
    version = s3.put_object(Bucket=BUCKET, Key="a1/rec/a.mcap", Body=data)["VersionId"]
    limits = module.limits_from_environment({})
    report = module.run_request(s3, request(version=version), limits, 10 ** 9, str(__import__("tempfile").mkdtemp()))
    assert report["status"] == "complete" and report["framesWritten"] == 4
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix="a1/ros2-camera/rec/a/")["Contents"]]
    assert any(k.endswith("thumbnail.png") for k in keys) and any(k.endswith("camera-extraction-report.json") for k in keys)
    frame = next(k for k in keys if "frame_" in k and k.endswith(".png"))
    head = s3.head_object(Bucket=BUCKET, Key=frame)
    assert head["ContentType"] == "image/png" and len(head["Metadata"]["vams-sha256"]) == 64
    before = len(s3.list_object_versions(Bucket=BUCKET, Prefix="a1/ros2-camera/")["Versions"])
    module.run_request(s3, request(version=version), limits, 10 ** 9, str(__import__("tempfile").mkdtemp()))
    assert len(s3.list_object_versions(Bucket=BUCKET, Prefix="a1/ros2-camera/")["Versions"]) == before
    assert s3.get_object(Bucket=BUCKET, Key="a1/rec/a.mcap", VersionId=version)["Body"].read() == data


def test_a_bag_over_the_size_bound_fails_with_the_catalog_reason(entry, tmp_path):
    module, s3 = entry
    data, _ = bag_with_marker()
    version = s3.put_object(Bucket=BUCKET, Key="a1/rec/a.mcap", Body=data)["VersionId"]
    report = module.run_request(s3, request(version=version), module.limits_from_environment({}), 100, str(tmp_path))
    assert report["status"] == "failed" and report["failureReason"] == "fileTooLargeForExtractor"
    assert s3.list_objects_v2(Bucket=BUCKET, Prefix="a1/ros2-camera/").get("KeyCount", 0) == 0


@pytest.mark.parametrize("change", [{"outputPrefix": "a1"}, {"outputPrefix": "../x/"}, {"objectKey": ""},
                                    {"relativeFileKey": "/rec/a.bag"}, {"versionId": 5}])
def test_a_bad_request_is_refused_before_anything_is_read(entry, tmp_path, change):
    module, s3 = entry
    with pytest.raises(module.RequestInvalid):
        module.run_request(s3, dict(request(), **change), module.limits_from_environment({}), 10, str(tmp_path))


def test_caps_come_from_the_environment_and_a_bad_one_is_refused():
    module = importlib.import_module("catalogCameraEntry") if False else None
    import catalogCameraEntry as m
    limits = m.limits_from_environment({"CATALOG_CAMERA_MAX_FRAMES": "7", "CATALOG_CAMERA_MAX_PIXELS": "99",
                                        "CATALOG_CAMERA_MAX_BYTES": "1000", "CATALOG_CAMERA_MAX_SECONDS": "30"})
    assert (limits.max_frames, limits.max_pixels, limits.max_bytes, limits.max_seconds) == (7, 99, 1000, 30.0)
    assert m.limits_from_environment({}).max_frames == 10_000
    for bad in ("0", "-3", "many", "1e3"):
        with pytest.raises(m.RequestInvalid):
            m.limits_from_environment({"CATALOG_CAMERA_MAX_FRAMES": bad})


def test_main_writes_the_report_and_logs_counts_and_codes_only(entry, monkeypatch, caplog, capsys):
    module, s3 = entry
    data, marker = bag_with_marker()
    version = s3.put_object(Bucket=BUCKET, Key="a1/rec/a.mcap", Body=data)["VersionId"]
    s3.put_object(Bucket=AUX, Key="pipelines/req.json", Body=json.dumps(request(version=version)).encode())
    monkeypatch.setenv("CATALOG_CAMERA_REQUEST_S3_URI", "s3://%s/pipelines/req.json" % AUX)
    monkeypatch.setenv("CATALOG_CAMERA_RESULT_S3_URI", "s3://%s/pipelines/result.json" % AUX)
    monkeypatch.setattr(module.catalogClients, "client", lambda name: s3)
    with caplog.at_level(logging.INFO):
        assert module.main() == 0
    result = json.loads(s3.get_object(Bucket=AUX, Key="pipelines/result.json")["Body"].read())
    assert result["status"] == "complete" and result["framesWritten"] == 4
    everything = caplog.text + capsys.readouterr().out + capsys.readouterr().err
    assert marker.decode() not in everything and "FRAMEIDMARKER" not in everything


def test_main_exits_1_on_a_request_outside_the_auxiliary_bucket(entry, monkeypatch):
    module, s3 = entry
    monkeypatch.setenv("CATALOG_CAMERA_REQUEST_S3_URI", "s3://other-bucket/pipelines/req.json")
    monkeypatch.setenv("CATALOG_CAMERA_RESULT_S3_URI", "s3://%s/pipelines/result.json" % AUX)
    monkeypatch.setattr(module.catalogClients, "client", lambda name: s3)
    assert module.main() == 1
