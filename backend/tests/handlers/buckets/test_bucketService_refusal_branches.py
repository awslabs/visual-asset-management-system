# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Refusal and recovery branches of the bucket registration routes that no other test reached (#1735):
a run stuck `running` past its window can be started again; removing or changing the KMS key on update; enable
and a key change in one request; `autoCreateDatabases` on an `{assetId}` registration on update; validating a
disconnected registration; a register body that is missing or not JSON; a description with a control
character through the route; and the generic 500 of an unexpected failure (which names nothing)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.models.buckets import MSG_DESCRIPTION_CONTROL_CHARACTERS
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, event, world, DEPLOYMENT_ACCOUNT

RID = "22222222-2222-4222-8222-222222222222"
KEY = f"arn:aws:kms:us-east-1:{DEPLOYMENT_ACCOUNT}:key/0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"


def _runtime(doubles, status="pending", **attributes):
    row = bucket_row(RID, "team-data", "projects/", source="runtime", status=status, bucketRegion="us-east-1",
                     defaultSyncDatabaseId="team-db", assetLayout="{databaseId}/{assetId}", **attributes)
    doubles["s3AssetBucketsStorage"].put_item(Item=row)
    return row


def _row(doubles):
    return doubles["s3AssetBucketsStorage"].scan()["Items"][0]


@pytest.mark.unit
class TestRecoveryBranches:
    def test_a_run_stuck_running_past_the_window_can_be_started_again(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            old = (datetime.now(timezone.utc) - service.VALIDATION_RUN_WINDOW - timedelta(minutes=5)).isoformat()
            _runtime(doubles, validation={"runId": "stuck", "state": "running", "startedAt": old})
            status, body = call(event("POST", f"/buckets/{RID}/validate", RID))
            stored = _row(doubles)
        assert status == 202 and body["runId"] != "stuck"
        assert stored["validation"]["runId"] == body["runId"] and stored["validation"]["state"] == "running"

    def test_removing_the_kms_key_sets_the_registration_back_to_pending(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="active", activatedAt="2026-01-01T00:00:00Z", bucketKmsKeyArn=KEY)
            status, body = call(event("PUT", f"/buckets/{RID}", RID, body={"bucketKmsKeyArn": ""}))
            stored = _row(doubles)
        assert status == 200, body
        assert "bucketKmsKeyArn" not in stored and stored["status"] == "pending"


@pytest.mark.unit
class TestRefusalBranches:
    def test_a_new_key_of_another_account_is_refused_on_update(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles)
            answer = call(event("PUT", f"/buckets/{RID}", RID,
                                body={"bucketKmsKeyArn": KEY.replace(DEPLOYMENT_ACCOUNT, "210987654321")}))
            stored = _row(doubles)
        assert answer == (400, {"message": service.MSG_KMS}) and "bucketKmsKeyArn" not in stored

    def test_enable_and_a_key_change_in_one_request_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="disabled", activatedAt="2026-01-01T00:00:00Z")
            answer = call(event("PUT", f"/buckets/{RID}", RID, body={"status": "active", "bucketKmsKeyArn": KEY}))
            stored = _row(doubles)
        assert answer == (409, {"message": service.MSG_NOT_VALIDATED}) and stored["status"] == "disabled"
        assert "bucketKmsKeyArn" not in stored

    def test_auto_create_databases_needs_the_database_layout_on_update(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                RID, "team-data", "projects/", source="runtime", status="pending", bucketRegion="us-east-1",
                defaultSyncDatabaseId="team-db", assetLayout="{assetId}"))
            answer = call(event("PUT", f"/buckets/{RID}", RID, body={"autoCreateDatabases": True}))
            stored = _row(doubles)
        assert answer == (400, {"message": service.MSG_AUTO_CREATE_DATABASES})
        assert "autoCreateDatabases" not in stored

    def test_validating_a_disconnected_registration_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="disabled", activatedAt="2026-01-01T00:00:00Z", retired=True)
            answer = call(event("POST", f"/buckets/{RID}/validate", RID))
            stored = _row(doubles)
        assert answer == (409, {"message": service.MSG_DISCONNECTED}) and "validation" not in stored

    @pytest.mark.parametrize("body", ["{not json", None], ids=["not json", "missing"])
    def test_a_register_body_that_is_missing_or_not_json_is_a_400(self, body):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            request = event("POST", "/buckets/register")
            request["body"] = body
            status, answer = call(request)
            rows = doubles["s3AssetBucketsStorage"].scan()["Items"]
        assert status == 400, answer
        assert rows == [] and audit.call_count == 0

    @pytest.mark.parametrize("method,path", [("POST", "/buckets/register"), ("PUT", f"/buckets/{RID}")])
    def test_a_description_with_a_control_character_is_a_400_with_the_fixed_message(self, method, path):
        body = {"description": "\x1b[31mred\x1b[0m"}
        if method == "POST":
            body.update({"bucketName": "team-data", "baseAssetsPrefix": "other/", "bucketRegion": "us-east-1",
                         "defaultSyncDatabaseId": "team-db"})
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles)
            status, answer = call(event(method, path, RID if method == "PUT" else None, body=body))
            stored = _row(doubles)
        assert status == 400 and MSG_DESCRIPTION_CONTROL_CHARACTERS in answer["message"]
        assert "description" not in stored


@pytest.mark.unit
class TestAnUnexpectedFailure:
    def test_answers_the_generic_500_and_names_nothing(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _runtime(doubles)
            with patch.object(service, "_rows_of_id", side_effect=RuntimeError("team-data internal detail")):
                status, body = call(event("GET", f"/buckets/{RID}", bucket_id=RID), allow_5xx=True)
        assert status == 500
        assert "team-data" not in str(body) and "internal detail" not in str(body)
        assert audit.call_count == 0

    def test_a_5xx_fails_a_test_that_does_not_ask_for_one(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles)
            with patch.object(service, "_rows_of_id", side_effect=RuntimeError("boom")), \
                    pytest.raises(AssertionError):
                call(event("GET", f"/buckets/{RID}", bucket_id=RID))
