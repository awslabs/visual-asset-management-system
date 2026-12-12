# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset request that S3 refuses on the registered bucket owner is answered with one 403.

S3 answers a wrong ``ExpectedBucketOwner`` and a missing grant with the same AccessDenied. The
shipped ``common.s3`` hook therefore probes the bucket with and without the owner and counts the refusal
as an owner mismatch only when the first is refused and the second succeeds. ``audited_handler`` then replaces the route's own
error answer (400 or 404, whichever the route swallowed the S3 error into) with a fixed 403 that
names no bucket and no account. A refusal that is an ordinary AccessDenied, and a success, keep the
route's own answer.

The shipped ``common.s3`` is loaded by file path and the production audit decorator by its package
path (``tests/conftest.py`` replaces both with mocks under their short names).
"""

import importlib.util
import json
import os
import sys

import boto3
import pytest
from botocore.awsrequest import AWSResponse

from backend.backend.customLogging import auditLogging as production_audit  # noqa: E402

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
OWNER_HEADER = "x-amz-expected-bucket-owner"
OWNER = "111122223333"
REAL_OWNER = "999988887777"
BUCKET = "wrong-owner-bucket"
OTHER = "no-grant-bucket"
OBJECT_DENIED = "object-denied-bucket"


def _load(name, relative):
    if BACKEND not in sys.path:
        sys.path.insert(0, BACKEND)
    spec = importlib.util.spec_from_file_location(name, os.path.join(BACKEND, relative))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def shipped(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    module = _load("_shipped_common_s3_mismatch", "common/s3.py")
    module._owner_probe_results.clear()
    # Route the probe's client lookup to the test client rather than a real Region client.
    return module


@pytest.fixture
def mismatch():
    from common import bucketOwnerMismatch
    bucketOwnerMismatch.reset_bucket_owner_mismatch()
    yield bucketOwnerMismatch
    bucketOwnerMismatch.reset_bucket_owner_mismatch()


def _s3(shipped, monkeypatch):
    """A hooked client for a bucket owned by REAL_OWNER: a request with a different expected owner is
    refused 403, a request without one succeeds, a bucket named OTHER refuses everything."""
    client = boto3.client("s3", region_name="us-east-1")
    shipped._with_expected_owner(client)

    def respond(request, **_kw):
        sent = request.headers.get(OWNER_HEADER)
        if isinstance(sent, bytes):
            sent = sent.decode()
        object_request = request.url.rstrip("/").split("/")[-1] != request.url.split("//")[1].split("/")[0]
        denied = ((sent is not None and sent != REAL_OWNER) or OTHER in request.url
                  or (OBJECT_DENIED in request.url and object_request))

        class _Raw:
            def __init__(self, body):
                self._body = body

            def stream(self, *a, **k):
                yield self._body

            def read(self, *a, **k):
                return self._body
        if denied:
            return AWSResponse(request.url, 403, {}, _Raw(
                b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"))
        return AWSResponse(request.url, 200, {}, _Raw(b""))

    client.meta.events.register("before-send.s3", respond)
    monkeypatch.setattr(shipped, "s3_client_for_region", lambda region=None: client)
    monkeypatch.setattr(shipped, "bucket_region_for_name", lambda name: "us-east-1")
    return client


@pytest.mark.unit
class TestRefusalIsClassified:
    def test_wrong_owner_is_recorded(self, shipped, mismatch, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, OWNER)
        with pytest.raises(Exception):
            client.head_object(Bucket=BUCKET, Key="k")
        assert mismatch.bucket_owner_mismatch_seen() is True

    def test_missing_grant_is_not_an_owner_mismatch(self, shipped, mismatch, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(OTHER, OWNER)
        with pytest.raises(Exception):
            client.head_object(Bucket=OTHER, Key="k")
        assert mismatch.bucket_owner_mismatch_seen() is False

    def test_an_object_level_refusal_with_the_right_owner_is_not_a_mismatch(self, shipped, mismatch, monkeypatch):
        # A KMS or object policy refusal: the bucket answers HeadBucket with the registered owner.
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(OBJECT_DENIED, REAL_OWNER)
        with pytest.raises(Exception):
            client.head_object(Bucket=OBJECT_DENIED, Key="k")
        assert mismatch.bucket_owner_mismatch_seen() is False

    def test_correct_owner_is_not_refused(self, shipped, mismatch, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, REAL_OWNER)
        client.head_object(Bucket=BUCKET, Key="k")
        assert mismatch.bucket_owner_mismatch_seen() is False

    def test_bucket_without_an_owner_is_never_probed(self, shipped, mismatch, monkeypatch):
        client = _s3(shipped, monkeypatch)
        probed = []
        monkeypatch.setattr(shipped, "_owner_check_is_the_refusal", lambda b: probed.append(b) or True)
        client.head_object(Bucket=BUCKET, Key="k")
        assert probed == [] and mismatch.bucket_owner_mismatch_seen() is False

    def test_the_log_names_the_bucket_but_no_account(self, shipped, mismatch, monkeypatch):
        from unittest.mock import MagicMock
        warn = MagicMock()
        monkeypatch.setattr(shipped.logger, "warning", warn)
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, OWNER)
        with pytest.raises(Exception):
            client.head_object(Bucket=BUCKET, Key="k")
        message = warn.call_args[0][0]
        assert BUCKET in message and OWNER not in message and REAL_OWNER not in message

    def test_one_probe_serves_a_burst_of_refusals(self, shipped, mismatch, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, OWNER)
        heads = []
        client.meta.events.register("before-call.s3", lambda params, model, **kw: heads.append(
            (model.name, OWNER_HEADER in params["headers"])))
        for _ in range(3):
            with pytest.raises(Exception):
                client.head_object(Bucket=BUCKET, Key="k")
        assert [h for h in heads if h[0] == "HeadBucket"] == [("HeadBucket", True), ("HeadBucket", False)]


# The answers the routes gave before: each swallows the S3 error into its own status and message.
_ROUTES = {
    "create asset": (400, "Error validating S3 location"),
    "get asset": (404, "Asset not found"),
    "list files": (404, "Asset not found"),
    "file info": (404, "Asset not found"),
    "download": (404, "Asset not found"),
    "upload initialize": (400, "Asset not found"),
    "copy file": (400, "Asset not found in database"),
    "move file": (400, "Asset not found in database"),
    "version create": (400, "Asset not found in database"),
    "archive": (400, "Asset not found in database"),
    "internal": (500, "Internal Server Error"),
}


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    return production_audit


def _route(client, status, message, bucket=BUCKET):
    """A route that reads S3, swallows any error and answers (status, message), as the handlers do."""
    def handler(event, context=None):
        try:
            client.head_object(Bucket=bucket, Key="k")
        except Exception:
            return {"statusCode": status, "body": json.dumps({"message": message}), "headers": {}}
        return {"statusCode": 200, "body": "{}", "headers": {}}
    return handler


@pytest.mark.unit
class TestRoutesAnswerOneForbidden:
    @pytest.mark.parametrize("route", sorted(_ROUTES))
    def test_wrong_owner_answers_403_with_the_fixed_message(self, route, shipped, mismatch, audit, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, OWNER)
        status, message = _ROUTES[route]
        wrapped = audit.audited_handler(_route(client, status, message))
        response = wrapped({"requestContext": {"http": {"method": "GET", "path": "/x"}}}, None)
        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body == {"message": mismatch.BUCKET_OWNER_MISMATCH_MESSAGE}
        for secret in (BUCKET, OWNER, REAL_OWNER):
            assert secret not in response["body"]

    @pytest.mark.parametrize("route", sorted(_ROUTES))
    def test_missing_grant_keeps_the_route_answer(self, route, shipped, mismatch, audit, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(OTHER, OWNER)
        status, message = _ROUTES[route]
        wrapped = audit.audited_handler(_route(client, status, message, bucket=OTHER))
        response = wrapped({"requestContext": {"http": {"method": "GET", "path": "/x"}}}, None)
        assert response["statusCode"] == status
        assert json.loads(response["body"])["message"] == message

    def test_a_success_stays_a_success(self, shipped, mismatch, audit, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, REAL_OWNER)
        wrapped = audit.audited_handler(_route(client, 404, "x"))
        assert wrapped({"requestContext": {"http": {"method": "GET", "path": "/x"}}}, None)["statusCode"] == 200

    def test_the_record_does_not_leak_into_the_next_request(self, shipped, mismatch, audit, monkeypatch):
        client = _s3(shipped, monkeypatch)
        shipped.register_bucket_owner(BUCKET, OWNER)
        event = {"requestContext": {"http": {"method": "GET", "path": "/x"}}}
        assert audit.audited_handler(_route(client, 404, "x"))(event, None)["statusCode"] == 403
        plain = audit.audited_handler(lambda e, c=None: {"statusCode": 404, "body": "{}", "headers": {}})
        assert plain(event, None)["statusCode"] == 404

    @pytest.mark.parametrize("status", [401, 403, 409, 429])
    def test_other_answers_are_kept(self, status, mismatch):
        mismatch.note_bucket_owner_mismatch()
        assert mismatch.should_answer_owner_mismatch(status) is False
