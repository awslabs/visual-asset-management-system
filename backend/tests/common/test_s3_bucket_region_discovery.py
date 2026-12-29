# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A registration row without ``bucketRegion`` takes the Region S3 reports for the bucket.

Such a row used to sign presigned URLs for the deployment Region. For a bucket in another Region S3
rejects those URLs, while the API calls of the same bucket keep working through the SDK's redirect, so
nothing in the API showed the mistake. ``common.s3`` now asks S3 once (HeadBucket, the
``x-amz-bucket-region`` header), remembers the answer for the cache window and falls back to the
deployment Region when S3 reports none. A stored Region is never second-guessed.

``tests/conftest.py`` replaces ``common.s3`` with a mock, so the shipped module is loaded by path.
"""

import importlib.util
import os
import sys
import threading
import time
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))


@pytest.fixture
def shipped(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("VAMS_LAMBDAS_IN_VPC", raising=False)
    if BACKEND not in sys.path:
        sys.path.insert(0, BACKEND)
    spec = importlib.util.spec_from_file_location("_shipped_common_s3_discovery", os.path.join(BACKEND, "common", "s3.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._buckets_table = MagicMock(**{"query.return_value": {"Items": []}})
    return module


def _head_reports(region):
    return {"ResponseMetadata": {"HTTPHeaders": {"x-amz-bucket-region": region}}}


def _client(shipped, monkeypatch, **head):
    client = MagicMock()
    client.head_bucket.configure_mock(**head)
    monkeypatch.setattr(shipped, "s3_client_for_region", lambda region=None: client)
    return client


@pytest.mark.unit
class TestRowWithoutRegion:
    def test_the_region_s3_reports_is_used(self, shipped, monkeypatch):
        client = _client(shipped, monkeypatch, return_value=_head_reports("us-west-2"))
        assert shipped.bucket_region({"bucketName": "ext-b"}) == "us-west-2"
        assert shipped.bucket_region_fields({"bucketName": "ext-b"})["bucketRegion"] == "us-west-2"
        client.head_bucket.assert_called_once_with(Bucket="ext-b")  # the second call used the cache

    def test_the_header_of_a_refused_head_is_read_too(self, shipped, monkeypatch):
        error = ClientError({"Error": {"Code": "403"},
                             "ResponseMetadata": {"HTTPHeaders": {"x-amz-bucket-region": "eu-west-1"}}},
                            "HeadBucket")
        _client(shipped, monkeypatch, side_effect=error)
        assert shipped.bucket_region({"bucketName": "ext-b"}) == "eu-west-1"

    def test_without_a_reported_region_the_deployment_region_is_used_and_not_asked_again(
            self, shipped, monkeypatch):
        client = _client(shipped, monkeypatch, side_effect=RuntimeError("no network"))
        assert shipped.bucket_region({"bucketName": "ext-b"}) == "us-east-1"
        assert shipped.bucket_region({"bucketName": "ext-b"}) == "us-east-1"
        assert client.head_bucket.call_count == 1

    def test_a_name_only_lookup_of_a_row_without_region_asks_s3(self, shipped, monkeypatch):
        shipped._buckets_table = MagicMock(**{"query.return_value": {"Items": [{"bucketName": "ext-b"}]}})
        _client(shipped, monkeypatch, return_value=_head_reports("ap-south-1"))
        assert shipped.bucket_region_for_name("ext-b") == "ap-south-1"

    def test_a_stored_region_is_never_second_guessed(self, shipped, monkeypatch):
        client = _client(shipped, monkeypatch, return_value=_head_reports("eu-west-1"))
        assert shipped.bucket_region({"bucketName": "ext-b", "bucketRegion": "us-west-2"}) == "us-west-2"
        shipped._buckets_table = MagicMock(**{"query.return_value": {
            "Items": [{"bucketName": "ext-b", "bucketRegion": "us-west-2"}]}})
        assert shipped.bucket_region_for_name("ext-b") == "us-west-2"
        client.head_bucket.assert_not_called()

    def test_a_row_without_a_name_has_nothing_to_ask(self, shipped, monkeypatch):
        client = _client(shipped, monkeypatch, return_value=_head_reports("eu-west-1"))
        assert shipped.bucket_region({}) == "us-east-1"
        assert shipped.bucket_region(None) == "us-east-1"
        client.head_bucket.assert_not_called()

    def test_the_request_carries_no_expected_owner(self, shipped, monkeypatch):
        seen = []

        def head(**kwargs):
            seen.append(shipped._owner_probe.active)
            return _head_reports("us-west-2")

        _client(shipped, monkeypatch, side_effect=head)
        shipped.bucket_region({"bucketName": "ext-b"})
        assert seen == [True]  # the owner hook skips a request made while this is set
        assert shipped._owner_probe.active is False


@pytest.mark.unit
class TestFailedOrConcurrentDiscovery:
    def test_a_failed_read_registers_no_region_and_is_read_again_after_its_window(self, shipped, monkeypatch):
        calls = []

        def head(**kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("throttled")
            return _head_reports("us-west-2")

        _client(shipped, monkeypatch, side_effect=head)
        row = {"bucketName": "ext-b"}
        assert shipped.bucket_region_fields(row)["bucketRegion"] == "us-east-1"
        assert "ext-b" not in shipped._bucket_regions_by_name  # the fallback is not remembered
        shipped.s3_client_for_bucket(row)
        assert "ext-b" not in shipped._bucket_regions_by_name
        assert len(calls) == 1  # inside the failure window nothing is asked again

        monkeypatch.setattr(shipped, "BUCKET_REGION_FAILURE_TTL_SECONDS", 0)
        assert shipped.bucket_region_fields(row)["bucketRegion"] == "us-west-2"
        assert shipped.bucket_region_for_name("ext-b") == "us-west-2"

    def test_a_name_only_lookup_after_a_failed_read_does_not_pin_the_fallback(self, shipped, monkeypatch):
        shipped._buckets_table = MagicMock(**{"query.return_value": {"Items": [{"bucketName": "ext-b"}]}})
        outcome = [RuntimeError("down"), _head_reports("ap-south-1")]

        def head(**kwargs):
            result = outcome.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        _client(shipped, monkeypatch, side_effect=head)
        assert shipped.bucket_region_for_name("ext-b") == "us-east-1"
        assert "ext-b" not in shipped._bucket_regions_by_name
        monkeypatch.setattr(shipped, "BUCKET_REGION_FAILURE_TTL_SECONDS", 0)
        assert shipped.bucket_region_for_name("ext-b") == "ap-south-1"

    def test_concurrent_first_lookups_wait_for_the_read_in_flight(self, shipped, monkeypatch):
        def slow_head(**kwargs):
            time.sleep(0.2)
            return _head_reports("us-west-2")

        client = _client(shipped, monkeypatch, side_effect=slow_head)
        start = threading.Barrier(4)
        regions = []

        def lookup():
            start.wait()
            regions.append(shipped.bucket_region({"bucketName": "ext-b"}))

        threads = [threading.Thread(target=lookup) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert regions == ["us-west-2"] * 4
        client.head_bucket.assert_called_once_with(Bucket="ext-b")
