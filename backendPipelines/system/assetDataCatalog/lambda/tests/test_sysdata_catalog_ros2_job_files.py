#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The job frame's file helpers: the bounded source download and the file writer (moto)."""

import importlib
import os
import sys

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
BUCKET = "asset-bucket"
PREFIX = "base/a1/.vams-catalog/ros2/run-1/"
KEY = "base/a1/bags/one.mcap"
ENV = {"CATALOG_ROS2_ENABLED_KINDS": "conversion", "CATALOG_ROS2_CONVERSION_MAX_BYTES": "1000",
       "CATALOG_ROS2_CONVERSION_MAX_SECONDS": "60"}


@pytest.fixture
def job(monkeypatch):
    load_handler("ros2Job", {"ASSET_AUXILIARY_BUCKET_NAME": AUX})
    monkeypatch.syspath_prepend(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
    sys.modules.pop("ros2Job", None)
    return importlib.import_module("ros2Job")


def context(job, client, version, caps=None):
    request = job.parse_request({
        "kind": "conversion", "run": "run-1", "databaseId": "d", "assetId": "a1",
        "source": {"bucket": BUCKET, "key": KEY, "versionId": version},
        "outputBucket": BUCKET, "outputPrefix": PREFIX})
    return job.JobContext(client, request, caps or {"maxBytesPerRun": 1000, "maxSecondsPerRun": 60},
                          job.Deadline(60))


@mock_aws
class TestFiles:
    def world(self, monkeypatch, body=b"0123456789"):
        aws_environment(monkeypatch)
        client = create_versioned_bucket(BUCKET)
        return client, client.put_object(Bucket=BUCKET, Key=KEY, Body=body)["VersionId"]

    def test_download_writes_a_fixed_name_inside_the_directory(self, job, monkeypatch, tmp_path):
        client, version = self.world(monkeypatch)
        path, size = context(job, client, version).download_source(str(tmp_path))
        assert path == str(tmp_path / "source") and size == 10 and open(path, "rb").read() == b"0123456789"

    def test_download_refuses_a_source_above_the_limit_before_reading(self, job, monkeypatch, tmp_path):
        client, version = self.world(monkeypatch)
        with pytest.raises(job.JobRefused) as refused:
            context(job, client, version).download_source(str(tmp_path), limit=5)
        assert refused.value.code == "sourceTooLarge" and not (tmp_path / "source").exists()

    def test_download_names_the_version_it_was_planned_on(self, job, monkeypatch, tmp_path):
        client, version = self.world(monkeypatch)
        client.put_object(Bucket=BUCKET, Key=KEY, Body=b"a different and longer body")
        path, size = context(job, client, version).download_source(str(tmp_path))
        assert size == 10 and open(path, "rb").read() == b"0123456789"

    def test_put_output_file_counts_bytes_and_stays_under_the_run_folder(self, job, monkeypatch, tmp_path):
        client, version = self.world(monkeypatch)
        ctx = context(job, client, version)
        source = tmp_path / "x.bin"
        source.write_bytes(b"y" * 600)
        assert ctx.put_output_file("a/x.bin", str(source)) == PREFIX + "a/x.bin"
        assert client.get_object(Bucket=BUCKET, Key=PREFIX + "a/x.bin")["Body"].read() == b"y" * 600
        with pytest.raises(job.CapExceeded) as capped:
            ctx.put_output_file("b.bin", str(source))
        assert capped.value.code == "maxBytesPerRun"
        for name in ("../x", "a/../b", "/abs", ""):
            with pytest.raises(job.JobRefused):
                ctx.put_output_file(name, str(source))

    def test_request_params_are_carried_to_the_handler(self, job):
        request = job.parse_request({
            "kind": "conversion", "run": "run-1", "databaseId": "d", "assetId": "a1",
            "source": {"bucket": BUCKET, "key": KEY, "versionId": "v"}, "outputBucket": BUCKET,
            "outputPrefix": PREFIX, "params": {"a": 1}})
        assert request.params == {"a": 1}
