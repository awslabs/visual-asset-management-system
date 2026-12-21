# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ExpectedBucketOwner on the pipelines' S3 requests (the vendored ``manifestHelper``).

An input file whose registration carries ``bucketAccountId`` has that account in the manifest. After
``resolve_inputs`` every request the helper's clients send for the bucket carries
``ExpectedBucketOwner`` (``ExpectedSourceBucketOwner`` for a copy source); a bucket without an owner,
and every presigned URL, is called exactly as before. The copies are byte-identical (their own
test), so the canonical copy is exercised. moto does not enforce the parameter, so the tests assert
what is sent: a ``before-send`` hook answers every request with an empty 200, so no
network and no mock library is needed (the pipelines' CI environment has neither).
"""

import importlib.util
import os

import pytest
from botocore.awsrequest import AWSResponse

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CANONICAL = os.path.join(_ROOT, "preview", "3dThumbnail", "lambda", "manifestHelper.py")
HEADER = "x-amz-expected-bucket-owner"
SOURCE_HEADER = "x-amz-source-expected-bucket-owner"
OWNER = "111122223333"


@pytest.fixture
def helper(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    spec = importlib.util.spec_from_file_location("_manifest_helper_owner", CANONICAL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Raw:
    def __init__(self, body):
        self._body = body

    def stream(self, *_a, **_k):
        yield self._body

    def read(self, *_a, **_k):
        return self._body





@pytest.fixture
def buckets():
    yield


def _record(client):
    sent = []

    def answer(request, **_kw):
        sent.append({k: v.decode() if isinstance(v, bytes) else v for k, v in request.headers.items()})
        return AWSResponse(request.url, 200, {}, _Raw(b""))

    client.meta.events.register("before-send.s3", answer)
    return sent


def _manifest(**entry):
    base = {"bucket": "owned-bucket", "key": "k", "relativePath": "/k", "assetId": "a", "databaseId": "d"}
    base.update(entry)
    return {"inputFiles": [base], "outputs": {"bucket": "plain-bucket", "files": "o/"}}


@pytest.mark.unit
class TestOwnerFromManifest:
    def test_a_twelve_digit_account_is_the_owner(self, helper):
        assert helper.input_file_owner({"bucketAccountId": OWNER}) == OWNER
        assert helper.input_file_owner({"bucketAccountId": f" {OWNER} "}) == OWNER

    @pytest.mark.parametrize("value", [None, "", "123", "abcdefghijkl", 111122223333, "1111222233334"])
    def test_anything_else_is_unknown(self, helper, value):
        assert helper.input_file_owner({"bucketAccountId": value}) == ""
        assert helper.input_file_owner({}) == ""
        assert helper.input_file_owner(None) == ""

    def test_resolve_inputs_registers_the_owner(self, helper):
        helper.resolve_inputs({}, _manifest(bucketAccountId=OWNER))
        assert helper._bucket_owners == {"owned-bucket": OWNER}

    def test_an_entry_without_an_owner_registers_nothing(self, helper):
        helper.resolve_inputs({}, _manifest(bucketAccountId=""))
        assert helper._bucket_owners == {}


@pytest.mark.unit
class TestRequestsCarryTheOwner:
    def test_owned_bucket_requests_carry_it_after_resolve_inputs(self, helper, buckets):
        helper.resolve_inputs({}, _manifest(bucketAccountId=OWNER))
        client = helper.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.head_object(Bucket="owned-bucket", Key="k")
        client.head_object(Bucket="owned-bucket", Key="k")
        client.delete_object(Bucket="owned-bucket", Key="k")
        client.put_object(Bucket="owned-bucket", Key="n", Body=b"y")
        assert [h.get(HEADER) for h in sent] == [OWNER] * 4

    def test_other_buckets_and_unregistered_runs_send_nothing(self, helper, buckets):
        client = helper.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.head_object(Bucket="owned-bucket", Key="k")  # nothing registered yet
        helper.resolve_inputs({}, _manifest(bucketAccountId=OWNER))
        client.head_object(Bucket="plain-bucket", Key="k")
        assert all(HEADER not in h for h in sent)

    def test_copy_carries_destination_and_source_owner(self, helper, buckets):
        helper.resolve_inputs({}, _manifest(bucketAccountId=OWNER))
        client = helper.s3_client_for_region("us-east-1")
        sent = _record(client)
        client.copy_object(Bucket="plain-bucket", Key="c", CopySource={"Bucket": "owned-bucket", "Key": "k"})
        assert HEADER not in sent[0] and sent[0][SOURCE_HEADER] == OWNER

    def test_presigned_urls_do_not_carry_it(self, helper, buckets):
        helper.resolve_inputs({}, _manifest(bucketAccountId=OWNER))
        client = helper.s3_client_for_region("us-east-1")
        url = client.generate_presigned_url("get_object", Params={"Bucket": "owned-bucket", "Key": "k"})
        assert "expected" not in url.lower()
