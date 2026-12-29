# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ExpectedBucketOwner on asset-bucket requests (common.s3).

A registration that carries ``bucketAccountId`` makes every request the asset clients send for that
bucket carry ``ExpectedBucketOwner`` (and ``ExpectedSourceBucketOwner`` for a copy source), so a
bucket name later re-registered by another account answers AccessDenied. A bucket with no known
owner is called exactly as before, and a presigned URL never carries the parameter (it would be a
signed header the browser does not send).

moto does not enforce the parameter, so the tests assert what is SENT: the shipped module is loaded
by file path (``tests/conftest.py`` replaces ``common.s3`` with its mock) and a ``before-call`` hook
records the request headers.
"""

import importlib.util
import os
import sys

import boto3
import pytest
from moto import mock_aws

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
HEADER = "x-amz-expected-bucket-owner"
SOURCE_HEADER = "x-amz-source-expected-bucket-owner"
OWNER = "111122223333"


@pytest.fixture
def shipped(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    if BACKEND not in sys.path:
        sys.path.insert(0, BACKEND)
    spec = importlib.util.spec_from_file_location("_shipped_common_s3_owner", os.path.join(BACKEND, "common", "s3.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def bucket(shipped):
    with mock_aws():
        plain = boto3.client("s3", region_name="us-east-1")
        plain.create_bucket(Bucket="owned-bucket")
        plain.create_bucket(Bucket="plain-bucket")
        for name in ("owned-bucket", "plain-bucket"):
            plain.put_object(Bucket=name, Key="k", Body=b"x")
        yield "owned-bucket"


def _record(client):
    sent = []
    client.meta.events.register(
        "before-call.s3", lambda params, **_kw: sent.append(dict(params["headers"])))
    return sent


@pytest.mark.unit
class TestRegistry:
    def test_only_a_twelve_digit_account_is_registered(self, shipped):
        shipped.register_bucket_owner("b", OWNER)
        assert shipped.expected_bucket_owner("b") == OWNER
        for bad in (None, "", "123", "abcdefghijkl", "1111222233334", 111122223333):
            shipped.register_bucket_owner("b", bad)
            assert shipped.expected_bucket_owner("b") is None

    def test_a_row_without_the_field_clears_the_owner(self, shipped):
        shipped.bucket_region_fields({"bucketName": "b", "bucketRegion": "us-east-1", "bucketAccountId": OWNER})
        assert shipped.expected_bucket_owner("b") == OWNER
        shipped.bucket_region_fields({"bucketName": "b", "bucketRegion": "us-east-1"})
        assert shipped.expected_bucket_owner("b") is None

    def test_client_for_bucket_registers_the_owner(self, shipped):
        shipped.s3_client_for_bucket({"bucketName": "b2", "bucketRegion": "us-east-1", "bucketAccountId": OWNER})
        assert shipped.expected_bucket_owner("b2") == OWNER
        # a registration that no longer carries the field clears the owner (as bucket_region_fields does)
        shipped.s3_client_for_bucket({"bucketName": "b2", "bucketRegion": "us-east-1"})
        assert shipped.expected_bucket_owner("b2") is None

    def test_resource_for_bucket_registers_and_clears_the_owner(self, shipped):
        shipped.s3_resource_for_bucket({"bucketName": "b3", "bucketRegion": "us-east-1", "bucketAccountId": OWNER})
        assert shipped.expected_bucket_owner("b3") == OWNER
        shipped.s3_resource_for_bucket({"bucketName": "b3", "bucketRegion": "us-east-1"})
        assert shipped.expected_bucket_owner("b3") is None


@pytest.mark.unit
class TestRequestsCarryTheOwner:
    def test_known_owner_is_sent_on_object_calls(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        client = shipped.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.get_object(Bucket=bucket, Key="k")
        client.head_object(Bucket=bucket, Key="k")
        client.put_object(Bucket=bucket, Key="k2", Body=b"y")
        client.list_objects_v2(Bucket=bucket)
        client.delete_object(Bucket=bucket, Key="k2")
        assert [h.get(HEADER) for h in sent] == [OWNER] * 5

    def test_routing_client_paginator_and_resource_send_it(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        router = shipped.region_routing_s3_client()
        sent = _record(router._default_client)
        router.get_object(Bucket=bucket, Key="k")
        list(router.get_paginator("list_objects_v2").paginate(Bucket=bucket))
        resource = shipped.region_routing_s3_resource()
        resource_sent = _record(resource._default_resource.meta.client)
        resource.Object(bucket, "k").get()
        sent += resource_sent
        assert len(sent) == 3 and all(h.get(HEADER) == OWNER for h in sent)

    def test_unknown_owner_sends_nothing(self, shipped, bucket):
        client = shipped.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.get_object(Bucket="plain-bucket", Key="k")
        client.list_objects_v2(Bucket="plain-bucket")
        assert all(HEADER not in h for h in sent)

    def test_a_caller_supplied_owner_is_kept(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        client = shipped.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.get_object(Bucket=bucket, Key="k", ExpectedBucketOwner="999999999999")
        assert sent[0][HEADER] == "999999999999"

    def test_copy_sends_destination_and_source_owner(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        shipped.register_bucket_owner("plain-bucket", "444455556666")
        client = shipped.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.copy_object(Bucket="plain-bucket", Key="c", CopySource={"Bucket": bucket, "Key": "k"})
        client.copy_object(Bucket=bucket, Key="c2", CopySource="plain-bucket/k")
        assert sent[0][HEADER] == "444455556666" and sent[0][SOURCE_HEADER] == OWNER
        assert sent[1][HEADER] == OWNER and sent[1][SOURCE_HEADER] == "444455556666"

    def test_managed_copy_sends_owner_on_every_request(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        client = shipped.s3_client_for_region("us-east-1")
        sent = _record(client)
        shipped.copy_s3_object(bucket, "k", bucket, "managed")
        assert sent and all(h.get(HEADER) == OWNER for h in sent)

    def test_single_attempt_client_sends_it(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        client = shipped.s3_single_attempt_client_for_region("us-east-1")
        sent = _record(client)
        client.head_object(Bucket=bucket, Key="k")
        assert sent[0][HEADER] == OWNER

    def test_presigned_urls_do_not_carry_it(self, shipped, bucket):
        shipped.register_bucket_owner(bucket, OWNER)
        for client in (shipped.s3_client_for_region("us-east-1"), shipped.region_routing_s3_client()):
            url = client.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": "k"}, ExpiresIn=60)
            assert "expected" not in url.lower()
            url = client.generate_presigned_url("put_object", Params={"Bucket": bucket, "Key": "k"}, ExpiresIn=60)
            assert "expected" not in url.lower()


@pytest.mark.unit
class TestNameOnlyLookup:
    def test_the_table_lookup_by_name_registers_the_owner(self, shipped, monkeypatch):
        from unittest.mock import MagicMock
        table = MagicMock()
        table.query.return_value = {"Items": [
            {"bucketName": "by-name", "bucketRegion": "us-east-1", "bucketAccountId": OWNER}]}
        monkeypatch.setattr(shipped, "_buckets_table_resource", lambda: table)
        assert shipped.bucket_region_for_name("by-name") == "us-east-1"
        assert shipped.expected_bucket_owner("by-name") == OWNER

    def test_a_row_without_the_field_leaves_no_owner(self, shipped, monkeypatch):
        from unittest.mock import MagicMock
        table = MagicMock()
        table.query.return_value = {"Items": [{"bucketName": "no-owner", "bucketRegion": "us-east-1"}]}
        monkeypatch.setattr(shipped, "_buckets_table_resource", lambda: table)
        shipped.bucket_region_for_name("no-owner")
        assert shipped.expected_bucket_owner("no-owner") is None

    def test_a_run_time_row_behind_a_configured_row_registers_the_owner(self, shipped, monkeypatch):
        """#1735: a bucket with a configured prefix (no bucketAccountId) and a prefix registered at run time
        (always the deployment account) is called with the owner, whichever row the index answers first."""
        from unittest.mock import MagicMock
        table = MagicMock()
        table.query.return_value = {"Items": [
            {"bucketName": "mixed", "baseAssetsPrefix": "static/", "bucketRegion": "us-east-1"},
            {"bucketName": "mixed", "baseAssetsPrefix": "runtime/", "bucketRegion": "us-east-1",
             "bucketAccountId": OWNER, "source": "runtime"}]}
        monkeypatch.setattr(shipped, "_buckets_table_resource", lambda: table)
        assert shipped.bucket_region_for_name("mixed") == "us-east-1"
        assert shipped.expected_bucket_owner("mixed") == OWNER
        # Every row is read: no Limit on the index query.
        assert "Limit" not in table.query.call_args.kwargs

    def test_the_owner_on_a_later_page_is_registered(self, shipped, monkeypatch):
        from unittest.mock import MagicMock
        table = MagicMock()
        table.query.side_effect = [
            {"Items": [{"bucketName": "paged", "bucketRegion": "us-east-1"}], "LastEvaluatedKey": {"k": "1"}},
            {"Items": [{"bucketName": "paged", "bucketRegion": "us-east-1", "bucketAccountId": OWNER,
                        "source": "runtime"}]},
        ]
        monkeypatch.setattr(shipped, "_buckets_table_resource", lambda: table)
        shipped.bucket_region_for_name("paged")
        assert shipped.expected_bucket_owner("paged") == OWNER
        assert table.query.call_count == 2
        assert table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {"k": "1"}

    @pytest.mark.parametrize("runtime_first", [True, False])
    def test_a_configured_row_naming_another_account_wins_over_a_run_time_row(self, shipped, monkeypatch,
                                                                             runtime_first):
        """A configured cross-account bucket keeps its configured owner when a (pending) run-time row of
        another prefix names the deployment account, whichever row the index answers first; the
        disagreement is logged once per bucket, not on every lookup."""
        from unittest.mock import MagicMock
        other = "444455556666"  # public-text: fixture
        configured = {"bucketName": "disagree", "baseAssetsPrefix": "vams/", "bucketRegion": "us-east-1",
                      "bucketAccountId": other}
        runtime = {"bucketName": "disagree", "baseAssetsPrefix": "other/", "bucketRegion": "us-east-1",
                   "bucketAccountId": OWNER, "source": "runtime", "status": "pending"}
        table = MagicMock()
        table.query.return_value = {"Items": [runtime, configured] if runtime_first else [configured, runtime]}
        monkeypatch.setattr(shipped, "_buckets_table_resource", lambda: table)
        warnings = []
        monkeypatch.setattr(shipped.logger, "warning", lambda message, *a, **k: warnings.append(message))
        shipped.bucket_region_for_name("disagree")
        assert shipped.expected_bucket_owner("disagree") == other
        # A second lookup (the Region entry expired) does not log again.
        shipped._bucket_regions_by_name.clear()
        shipped.bucket_region_for_name("disagree")
        assert shipped.expected_bucket_owner("disagree") == other
        # One warning for the two lookups: the disagreement, naming no account.
        assert len(warnings) == 1
        assert "disagree" in warnings[0]
        assert other not in warnings[0] and OWNER not in warnings[0]

    def test_the_configured_owner_is_sent_on_a_call_for_the_configured_prefix(self, shipped, monkeypatch):
        from unittest.mock import MagicMock
        other = "444455556666"  # public-text: fixture
        table = MagicMock()
        table.query.return_value = {"Items": [
            {"bucketName": "partner-data", "baseAssetsPrefix": "vams/", "bucketRegion": "us-east-1",
             "bucketAccountId": other},
            {"bucketName": "partner-data", "baseAssetsPrefix": "other/", "bucketRegion": "us-east-1",
             "bucketAccountId": OWNER, "source": "runtime", "status": "pending"}]}
        monkeypatch.setattr(shipped, "_buckets_table_resource", lambda: table)
        with mock_aws():
            boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="partner-data")
            shipped.bucket_region_for_name("partner-data")
            client = shipped.s3_client_for_region("us-east-1")
            sent = _record(client)
            try:
                client.head_object(Bucket="partner-data", Key="vams/db/asset/file.glb")
            except Exception:
                pass
        assert sent and sent[0].get(HEADER) == other, sent


@pytest.mark.unit
class TestDenialIsExplained:
    def _client_answering_403(self, shipped, with_owner_hooks=True):
        client = boto3.client("s3", region_name="us-east-1")
        if with_owner_hooks:
            shipped._with_expected_owner(client)

        def deny(**_kw):
            from botocore.awsrequest import AWSResponse
            body = b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"

            class _Raw:
                def stream(self, *a, **k):
                    yield body
                def read(self, *a, **k):
                    return body
            return AWSResponse("https://x", 403, {}, _Raw())

        client.meta.events.register("before-send.s3", lambda **kw: deny())
        return client

    def test_access_denied_on_a_request_with_an_owner_logs_a_warning(self, shipped, monkeypatch):
        from unittest.mock import MagicMock
        warn = MagicMock()
        monkeypatch.setattr(shipped.logger, "warning", warn)
        shipped.register_bucket_owner("owned-bucket", OWNER)
        shipped.register_bucket_region("owned-bucket", "us-east-1")
        # The owner probe's HeadBucket is refused with and without the owner: the role reaches neither.
        probe = self._client_answering_403(shipped, with_owner_hooks=False)
        monkeypatch.setattr(shipped, "s3_client_for_region", lambda region=None: probe)
        client = self._client_answering_403(shipped)
        with pytest.raises(Exception):
            client.get_object(Bucket="owned-bucket", Key="k")
        message = warn.call_args[0][0]
        assert "owned-bucket" in message and "bucketAccountId" in message and OWNER not in message

    def test_access_denied_without_an_owner_logs_nothing(self, shipped, monkeypatch):
        from unittest.mock import MagicMock
        warn = MagicMock()
        monkeypatch.setattr(shipped.logger, "warning", warn)
        client = self._client_answering_403(shipped)
        with pytest.raises(Exception):
            client.get_object(Bucket="plain-bucket", Key="k")
        warn.assert_not_called()
