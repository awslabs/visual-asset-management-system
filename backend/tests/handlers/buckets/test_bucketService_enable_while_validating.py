# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Enabling a run-time registration while its requested validation run is still going (#1735).

`PUT /buckets/{bucketId}` with `status: active` answers 409 `MSG_ENABLE_VALIDATION_RUNNING` (wait for the run)
while a run of any row of the location is `running` and started less than `VALIDATION_RUN_WINDOW` ago, instead
of `MSG_NOT_VALIDATED` (which tells the caller to validate, so the caller would start another run that the
validate route refuses). A run older than the window counts as stopped, so the usual answer applies. The
validate route's own refusal of a second run reads the same rule."""

from datetime import datetime, timedelta, timezone

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, event, world

RUNTIME_ID = "22222222-2222-4222-8222-222222222222"
KEY = {"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"}


def _seed(doubles, validation=None):
    row = bucket_row(RUNTIME_ID, "team-data", "projects/", source="runtime", status="pending",
                     bucketRegion="us-east-1", assetLayout="{databaseId}/{assetId}")
    if validation is not None:
        row["validation"] = validation
    doubles["s3AssetBucketsStorage"].put_item(Item=row)
    return row


def _running(started_ago):
    return {"runId": "0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab", "state": "running",
            "startedAt": (datetime.now(timezone.utc) - started_ago).isoformat()}


def _enable(call):
    return call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))


@pytest.mark.unit
class TestEnableWhileAValidationRuns:
    def test_a_running_validation_answers_wait_for_it_not_validate_again(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _seed(doubles, _running(timedelta(minutes=1)))
            status, body = _enable(call)
            stored = doubles["s3AssetBucketsStorage"].get_item(Key=KEY)["Item"]
        assert (status, body) == (409, {"message": service.MSG_ENABLE_VALIDATION_RUNNING})
        assert body["message"] != service.MSG_NOT_VALIDATED
        assert "wait for it to finish" in body["message"]
        assert stored["status"] == "pending" and "activatedAt" not in stored
        assert "bucketUpdate" not in [c.args[1] for c in audit.call_args_list]

    def test_the_run_the_validate_route_starts_is_the_run_the_enable_waits_for(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _seed(doubles)
            started = call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))
            status, body = _enable(call)
        assert started[0] == 202
        assert (status, body["message"]) == (409, service.MSG_ENABLE_VALIDATION_RUNNING)

    def test_a_run_older_than_the_window_counts_as_stopped(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _seed(doubles, _running(service.VALIDATION_RUN_WINDOW + timedelta(minutes=1)))
            status, body = _enable(call)
            again = call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))
        assert (status, body["message"]) == (409, service.MSG_NOT_VALIDATED)
        assert again[0] == 202

    def test_a_run_without_a_readable_start_counts_as_stopped(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _seed(doubles, {"runId": "x", "state": "running", "startedAt": "not a time"})
            status, body = _enable(call)
        assert (status, body["message"]) == (409, service.MSG_NOT_VALIDATED)

    def test_disabling_is_not_held_by_a_running_validation(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            row = _seed(doubles, _running(timedelta(minutes=1)))
            doubles["s3AssetBucketsStorage"].update_item(
                Key=KEY, UpdateExpression="SET #s = :s, activatedAt = :a",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "active", ":a": "2026-01-01T00:00:00+00:00"})
            status, body = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "disabled"}))
        assert row["validation"]["state"] == "running"
        assert status == 200 and body["bucket"]["status"] == "disabled"
