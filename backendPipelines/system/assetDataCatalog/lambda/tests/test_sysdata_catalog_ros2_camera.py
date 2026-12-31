#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ``camera`` handler of the ROS 2 batch job: the contract with ros2Job, caps, params and the job's writer."""

import json

import pytest
from moto import mock_aws

import ros2Camera  # noqa: F401  (registers the handler)
import ros2Job
from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_camera_fixtures import (COMPRESSED, IMAGE, SECOND, compressed_message, db3_of, gradient_rgb,
                                             image_message, mcap_bag, png_bytes)

pytestmark = pytest.mark.unit

BUCKET = "asset-bucket"
RUN = "run-1"
PREFIX = "base/a1/.vams-catalog/ros2/%s/" % RUN
ENV = {"CATALOG_ROS2_ENABLED_KINDS": "camera", "CATALOG_ROS2_CAMERA_MAX_FRAMES": "100",
       "CATALOG_ROS2_CAMERA_MAX_PIXELS": "1000000", "CATALOG_ROS2_CAMERA_MAX_BYTES": "10000000",
       "CATALOG_ROS2_CAMERA_MAX_SECONDS": "60"}


@pytest.fixture()
def s3(monkeypatch):
    aws_environment(monkeypatch)
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", "aux")
    monkeypatch.setenv("CATALOG_WORK_ROOT", "/tmp")
    with mock_aws():
        yield create_versioned_bucket(BUCKET)


def topics(marker=b"M" * 8):
    frames = [(SECOND * (i + 1), image_message(8, 1, "mono8", marker, step=8, frame_id="FRAMEIDMARKER"))
              for i in range(3)]
    png = compressed_message("png", png_bytes(gradient_rgb(6, 6)))
    return [("/cam/front", IMAGE, frames), ("/cam/png", COMPRESSED, [(SECOND, png)])]


def start(s3, key, data, params=None, caps=None, env=None):
    version = s3.put_object(Bucket=BUCKET, Key=key, Body=data)["VersionId"]
    document = {"kind": "camera", "run": RUN, "databaseId": "db", "assetId": "a1",
                "source": {"bucket": BUCKET, "key": key, "versionId": version}, "outputBucket": BUCKET,
                "outputPrefix": PREFIX}
    if params is not None:
        document["params"] = params
    if caps is not None:
        document["caps"] = caps
    return ros2Job.run_request(s3, document, dict(ENV, **(env or {})))


def keys(s3):
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=PREFIX).get("Contents", []))


@pytest.mark.parametrize("kind,key,build", [("mcap", "base/a1/bags/one.mcap", lambda: mcap_bag(topics())),
                                            ("db3", "base/a1/bags/one_0.db3", lambda: db3_of(topics()))])
def test_the_job_writes_frames_thumbnails_and_a_report_under_the_run_folder(s3, kind, key, build):
    result = start(s3, key, build())
    assert (result["status"], result["reason"], result["kind"]) == ("succeeded", "", "camera")
    assert result["stats"]["framesWritten"] == 4
    names = keys(s3)
    assert len([n for n in names if "/frame_" in n]) == 4 and len([n for n in names if n.endswith("thumbnail.png")]) == 2
    assert PREFIX + "camera-extraction-report.json" in names
    assert all(n.startswith(PREFIX) for n in names) and {o["key"] for o in result["outputs"]} == set(names)
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == build()


def test_the_topics_param_selects_topics_and_a_bad_param_is_refused(s3):
    result = start(s3, "base/a1/bags/one.mcap", mcap_bag(topics()), params={"topics": ["/cam/png"]})
    assert result["status"] == "succeeded" and result["stats"]["framesWritten"] == 1
    for bad in ({"topics": []}, {"topics": [3]}, {"topics": ["x"] * 65}, {"other": 1}, {"topics": ["a\x00"]}, [], "x"):
        refused = start(s3, "base/a1/bags/one.mcap", mcap_bag(topics()), params=bad)
        assert (refused["status"], refused["reason"]) == ("failed", "paramsInvalid"), bad


@pytest.mark.parametrize("cap,value,stop", [("maxFramesPerRun", 2, "maxFramesPerRun"),
                                           ("maxBytesPerRun", 150, "maxBytesPerRun")])
def test_a_cap_ends_the_job_capped_with_what_was_written_listed(s3, cap, value, stop):
    result = start(s3, "base/a1/bags/one.mcap", mcap_bag(topics()), caps={cap: value})
    assert (result["status"], result["reason"]) == ("capped", stop)
    assert sorted(o["key"] for o in result["outputs"]) == keys(s3)
    assert all(o["key"].startswith(PREFIX) for o in result["outputs"])


def test_a_request_cannot_raise_a_cap_or_read_outside_the_asset(s3):
    assert start(s3, "base/a1/bags/one.mcap", mcap_bag(topics()), caps={"maxFramesPerRun": 101})["reason"] == \
        "capAboveDeployment"
    document = {"kind": "camera", "run": RUN, "databaseId": "db", "assetId": "a1",
                "source": {"bucket": BUCKET, "key": "base/a2/bags/one.mcap", "versionId": "v"},
                "outputBucket": BUCKET, "outputPrefix": PREFIX}
    assert ros2Job.run_request(s3, document, ENV)["reason"] == "sourceOutsideAsset"


def test_a_corrupt_bag_is_refused_with_the_catalogs_reason_and_writes_no_frame(s3):
    data = mcap_bag(topics())
    result = start(s3, "base/a1/bags/bad.mcap", data[:len(data) // 2])
    assert result["status"] == "failed" and result["reason"] in ("truncatedContainer", "unreadableFile")
    assert keys(s3) == [PREFIX + "camera-extraction-report.json"]  # the report says why, no frame exists


def test_a_file_that_is_not_a_bag_is_refused(s3):
    assert start(s3, "base/a1/bags/notes.txt", b"hello")["reason"] == "sourceNotABag"


def test_a_job_with_the_kind_off_is_refused(s3):
    assert start(s3, "base/a1/bags/one.mcap", mcap_bag(topics()), env={"CATALOG_ROS2_ENABLED_KINDS": ""}
                 )["reason"] == "kindNotEnabled"


def test_no_payload_byte_or_frame_id_reaches_the_result(s3):
    result = start(s3, "base/a1/bags/one.mcap", mcap_bag(topics(marker=b"PIXELMARK")))
    text = json.dumps(result)
    assert "PIXELMARK" not in text and "FRAMEIDMARKER" not in text and "/cam/front" not in text


def _zstd(data):
    import zstandard
    return zstandard.ZstdCompressor().compress(data)


def test_a_compressed_db3_is_read_within_one_disk_bound_for_both_copies(s3, monkeypatch):
    """R7: the compressed download and its decompressed copy share one bound (``SOURCE_DOWNLOAD_LIMIT``, half the
    task's 200 GiB ephemeral storage), because both are on disk at once; a bag whose two copies together exceed it
    is refused before the camera reader runs, and writes no frame."""
    plain = db3_of(topics())
    packed = _zstd(plain)
    monkeypatch.setattr(ros2Job, "SOURCE_DOWNLOAD_LIMIT", len(packed) + len(plain) + 1)
    result = start(s3, "base/a1/bags/one_0.db3.zstd", packed)
    assert (result["status"], result["stats"]["framesWritten"]) == ("succeeded", 4)

    monkeypatch.setattr(ros2Job, "SOURCE_DOWNLOAD_LIMIT", len(packed) + len(plain) - 1)
    refused = start(s3, "base/a1/bags/two_0.db3.zstd", packed)
    assert (refused["status"], refused["reason"]) == ("failed", "extractLimitExceeded")
    assert not [o for o in refused["outputs"] if "/frame_" in o["key"]]


def test_the_shared_disk_bound_leaves_room_for_the_outputs():
    # 200 GiB of Fargate ephemeral storage: at most 100 GiB for the bag and its decompressed copy together.
    assert ros2Job.SOURCE_DOWNLOAD_LIMIT * 2 <= 200 * 1024 ** 3
