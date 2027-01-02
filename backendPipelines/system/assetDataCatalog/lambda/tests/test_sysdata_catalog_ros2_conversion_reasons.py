#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A conversion job names why a bag could not be read, with the catalog's reason codes, as every other kind does.

A truncated MCAP used to end ``handlerError`` (the reader's exception was not a refusal the job frame knew), while the
camera extractor answered ``truncatedContainer`` for the same file."""

import importlib
import os
import struct
import sys

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_db3_fixtures import db3_bytes, mcap_of, standard_recording
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
BUCKET = "asset-bucket"
PREFIX = "base/a1/.vams-catalog/ros2/run-1/"
CAP_ENV = {"CATALOG_ROS2_ENABLED_KINDS": "conversion", "CATALOG_ROS2_CONVERSION_MAX_BYTES": str(50 * 1024 * 1024),
           "CATALOG_ROS2_CONVERSION_MAX_SECONDS": "120"}
MAGIC = b"\x89MCAP0\r\n"


@pytest.fixture
def job(monkeypatch):
    load_handler("ros2Job", {"ASSET_AUXILIARY_BUCKET_NAME": AUX})
    monkeypatch.syspath_prepend(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
    for name in ("ros2Job", "ros2PointCloud", "ros2Conversion", "ros2BagIO"):
        sys.modules.pop(name, None)
    module = importlib.import_module("ros2Job")
    importlib.import_module("ros2Conversion")
    return module


def run(job, monkeypatch, blob, key, operation="convert"):
    aws_environment(monkeypatch)
    client = create_versioned_bucket(BUCKET)
    client.create_bucket(Bucket=AUX)
    version = client.put_object(Bucket=BUCKET, Key=key, Body=blob)["VersionId"]
    request = {"kind": "conversion", "run": "run-1", "databaseId": "db1", "assetId": "a1",
               "source": {"bucket": BUCKET, "key": key, "versionId": version}, "outputBucket": BUCKET,
               "outputPrefix": PREFIX, "params": {"operation": operation}}
    result = job.run_request(client, request, CAP_ENV)
    written = client.list_objects_v2(Bucket=BUCKET, Prefix=PREFIX).get("KeyCount", 0)
    return result, written


@mock_aws
class TestReasons:
    def test_a_truncated_mcap_is_truncated_container_not_handler_error(self, job, monkeypatch):
        blob = mcap_of(standard_recording())
        result, written = run(job, monkeypatch, blob[: len(blob) // 2], "base/a1/bags/one.mcap")
        assert (result["status"], result["reason"]) == ("failed", "truncatedContainer")
        assert "errorType" not in result and written == 0

    def test_a_truncated_db3_is_a_specific_reason(self, job, monkeypatch):
        blob = db3_bytes()
        result, written = run(job, monkeypatch, blob[: len(blob) // 2], "base/a1/bags/one.db3")
        assert result["status"] == "failed" and result["reason"] in ("truncatedContainer", "unreadableFile")
        assert result["reason"] != "handlerError" and written == 0

    def test_an_mcap_with_nothing_after_its_magic_is_truncated(self, job, monkeypatch):
        result, _ = run(job, monkeypatch, MAGIC + b"\x00" * 64, "base/a1/bags/one.mcap")
        assert result["reason"] == "truncatedContainer"

    @pytest.mark.parametrize("blob", [b"", MAGIC])
    def test_a_file_shorter_than_an_mcap_header_is_truncated(self, job, monkeypatch, blob):
        result, _ = run(job, monkeypatch, blob, "base/a1/bags/one.mcap")
        assert result["reason"] == "truncatedContainer"

    def test_random_bytes_are_unreadable(self, job, monkeypatch):
        result, written = run(job, monkeypatch, os.urandom(4096), "base/a1/bags/one.mcap")
        assert result["status"] == "failed" and result["reason"] in ("unreadableFile", "truncatedContainer")
        assert result["reason"] != "handlerError" and written == 0

    def test_a_record_that_lies_about_its_length_is_unreadable(self, job, monkeypatch):
        body = struct.pack("<BQ", 0x05, 2 ** 40) + b"\x00" * 16
        result, _ = run(job, monkeypatch, MAGIC + body + MAGIC, "base/a1/bags/one.mcap")
        assert result["reason"] in ("unreadableFile", "truncatedContainer")

    def test_a_sqlite_file_that_is_not_a_bag_is_an_unsupported_variant_or_unreadable(self, job, monkeypatch):
        import sqlite3
        import tempfile
        handle, path = tempfile.mkstemp(suffix=".db3")
        os.close(handle)
        os.unlink(path)
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY, v TEXT)")
        connection.execute("INSERT INTO unrelated(v) VALUES ('x')")
        connection.commit()
        connection.close()
        blob = open(path, "rb").read()
        os.unlink(path)
        result, _ = run(job, monkeypatch, blob, "base/a1/bags/one.db3")
        assert result["status"] == "failed" and result["reason"] in ("unsupportedVariant", "unreadableFile")

    def test_a_bag_over_a_reader_limit_is_extract_limit_exceeded(self, job, monkeypatch):
        recording = [(f"/t{i}", "std_msgs/msg/String", []) for i in range(4100)]
        result, written = run(job, monkeypatch, db3_bytes(recording, definitions={}), "base/a1/bags/one.db3")
        assert (result["status"], result["reason"]) == ("failed", "extractLimitExceeded")
        assert written == 0

    def test_the_same_codes_for_every_operation(self, job, monkeypatch):
        blob = mcap_of(standard_recording())[:100]
        for operation in ("convert", "split"):
            result, _ = run(job, monkeypatch, blob, "base/a1/bags/one.mcap", operation)
            assert result["reason"] == "truncatedContainer", operation

    def test_a_good_bag_is_unaffected(self, job, monkeypatch):
        result, _ = run(job, monkeypatch, mcap_of(standard_recording()), "base/a1/bags/one.mcap")
        assert result["status"] == "succeeded" and result["reason"] == ""
