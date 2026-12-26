# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Zip downloads count at URL issuance only (#3103): the archive URL is one download action, every
member a file delivery. Job creation, a refused URL and a job that is not ready count nothing."""

from unittest.mock import MagicMock

import pytest

from backend.tests.handlers.zipDownloads import zipHarness as h
from backend.tests.handlers.zipDownloads.test_zipDownloadService import (
    FILE_SELECTION,
    _create,
    _job_route,
    env,  # noqa: F401  (fixture)
)

pytestmark = pytest.mark.unit


@pytest.fixture
def counter(env):  # noqa: F811
    counter = MagicMock()
    env.svc.count_download = counter
    return counter


def _succeeded(env):
    request_id = h.body_of(_create(env, FILE_SELECTION))["requestId"]
    row = next(iter(env.zip.items.values()))
    row["status"] = "SUCCEEDED"
    env.s3.add(row["archiveKey"], size=4242, bucket=h.AUX)
    h.write_resolved_manifest(env, row)
    return request_id, row


class TestZipCounting:
    def test_creating_a_job_counts_nothing(self, env, counter):
        _create(env, FILE_SELECTION)
        counter.assert_not_called()

    def test_the_url_counts_one_action_with_the_members_as_deliveries(self, env, counter):
        request_id, _row = _succeeded(env)
        response = _job_route(env, "POST", request_id, suffix="/url")
        assert response["statusCode"] == 200
        counter.assert_called_once()
        args, kwargs = counter.call_args
        assert args[:3] == ("db1", "asset1", "alice")
        assert kwargs["file_paths"] == ["/a.glb"] and kwargs["file_count"] == 1
        assert kwargs["is_resume"] is False

    def test_each_url_issue_is_its_own_action(self, env, counter):
        request_id, _row = _succeeded(env)
        _job_route(env, "POST", request_id, suffix="/url")
        _job_route(env, "POST", request_id, suffix="/url")
        assert counter.call_count == 2

    def test_a_resumed_url_request_is_flagged(self, env, counter):
        request_id, _row = _succeeded(env)
        h.AUTH.user = "alice"
        event = h.api_event("POST", h.asset_path("db1", "asset1", f"/{request_id}/url"),
                            {"databaseId": "db1", "assetId": "asset1", "requestId": request_id},
                            query={"isResume": "true"})
        assert env.svc.lambda_handler(event, None)["statusCode"] == 200
        assert counter.call_args.kwargs["is_resume"] is True

    def test_a_url_refused_until_succeeded_counts_nothing(self, env, counter):
        request_id = h.body_of(_create(env, FILE_SELECTION))["requestId"]
        assert _job_route(env, "POST", request_id, suffix="/url")["statusCode"] == 409
        counter.assert_not_called()

    def test_a_url_refused_for_a_gone_archive_counts_nothing(self, env, counter):
        request_id, row = _succeeded(env)
        env.s3.objects.pop((h.AUX, row["archiveKey"]))
        assert _job_route(env, "POST", request_id, suffix="/url")["statusCode"] == 410
        counter.assert_not_called()

    def test_another_users_download_of_a_shared_archive_counts_for_that_user(self, env, counter):
        request_id, _row = _succeeded(env)
        response = _job_route(env, "POST", request_id, user="bob", suffix="/url")
        assert response["statusCode"] == 200
        assert counter.call_args.args[2] == "bob"

    def test_members_are_recorded_with_exactly_one_leading_slash(self, env, counter):
        request_id = h.body_of(_create(env, FILE_SELECTION))["requestId"]
        row = next(iter(env.zip.items.values()))
        row["status"] = "SUCCEEDED"
        env.s3.add(row["archiveKey"], size=4242, bucket=h.AUX)
        env.s3.add("xasset1/b.glb", size=10, version="vb")
        h.write_resolved_manifest(env, row, members=("/a.glb", "b.glb"))
        response = _job_route(env, "POST", request_id, suffix="/url")
        assert response["statusCode"] == 200
        assert counter.call_args.kwargs["file_paths"] == ["/a.glb", "/b.glb"]

    def test_listing_and_get_count_nothing(self, env, counter):
        request_id, _row = _succeeded(env)
        _job_route(env, "GET", request_id)
        counter.assert_not_called()
