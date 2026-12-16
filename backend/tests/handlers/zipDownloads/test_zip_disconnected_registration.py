# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Download as Zip of an asset whose registration left the configuration answers 409 and starts no job
(#1769, #1907); a connected registration is unchanged."""

import json

import pytest

from backend.tests.handlers.zipDownloads import zipHarness as h

pytestmark = pytest.mark.unit

FILE_SELECTION = {"selection": [{"type": "file", "relativePath": "/a.glb"}]}


@pytest.fixture
def env():
    h.AUTH.__init__()
    e = h.load_handlers()
    h.put_asset(e)
    e.s3.add("xasset1/a.glb", size=100, version="va1")
    return e


def _create(e):
    h.AUTH.user = "alice"
    return e.svc.lambda_handler(h.api_event(
        "POST", h.asset_path(), {"databaseId": "db1", "assetId": "asset1"}, body=FILE_SELECTION), None)


def test_create_answers_409_for_a_disconnected_registration_and_starts_no_job(env):
    env.buckets.query = lambda **kw: {"Items": [{"bucketId": "b1", "bucketName": h.ASSET_BUCKET, "retired": True}]}
    response = _create(env)
    assert response["statusCode"] == 409, response
    assert "not connected" in json.loads(response["body"])["message"]
    assert env.zip.items == {}
    assert env.lam.calls == []


def test_create_still_works_on_a_connected_registration(env):
    assert _create(env)["statusCode"] == 200


def _url(e, request_id):
    h.AUTH.user = "alice"
    path = h.asset_path("db1", "asset1", f"/{request_id}/url")
    return e.svc.lambda_handler(h.api_event(
        "POST", path, {"databaseId": "db1", "assetId": "asset1", "requestId": request_id}), None)


def test_the_url_of_a_finished_archive_answers_409_once_the_bucket_is_disconnected(env):
    """The archive was built while the bucket was connected. Its URL re-checks the members in the asset's
    bucket; with the registration disconnected it answers the 409, not "a file is no longer available"."""
    response = _create(env)
    assert response["statusCode"] == 200, response
    row = next(iter(env.zip.items.values()))
    row["status"] = "SUCCEEDED"
    env.s3.add(row["archiveKey"], size=4242, bucket=h.AUX)
    h.write_resolved_manifest(env, row)
    env.buckets.query = lambda **kw: {"Items": [{"bucketId": "b1", "bucketName": h.ASSET_BUCKET, "retired": True}]}

    response = _url(env, row["requestId"])

    assert response["statusCode"] == 409, response
    assert "not connected" in json.loads(response["body"])["message"]
    assert env.s3.presigned == []
