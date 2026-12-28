# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset bucket registration routes (#1735): register, read, change, validate and delete a run-time
registration, on tables built from the CDK definitions.

What each class pins:
- registration writes a pending run-time row with the fallback database authorized at save, and refuses
  what the allowlists refuse before anything is written;
- every write route leaves a row of the deployment configuration alone with one fixed answer, and a
  location that equals, contains or sits inside another registration cannot be registered;
- a registration the caller may not read answers exactly as one that does not exist;
- enabling needs a passed validation of the current settings; deleting removes a registration that was
  never active and disconnects one that was, keeping its row for the databases and assets that name it;
- a removed configuration registration of the exact location comes back with its bucketId.
"""

import copy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.common.bucketRegistrations import validation_settings_hash
from backend.tests.handlers.buckets._world import (
    RuleEnforcer, allow_all, bucket_row, event, probe_denial_writes, probe_summary, world, DEPLOYMENT_ACCOUNT,
    USER_ID)

STATIC_ID = "11111111-1111-4111-8111-111111111111"
RUNTIME_ID = "22222222-2222-4222-8222-222222222222"
OTHER_ID = "33333333-3333-4333-8333-333333333333"
MISSING_ID = "44444444-4444-4444-8444-444444444444"
KMS_KEY = f"arn:aws:kms:us-east-1:{DEPLOYMENT_ACCOUNT}:key/0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"

REGISTER = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
            "defaultSyncDatabaseId": "team-db"}


def _seed_database(doubles, database_id="team-db"):
    doubles["databaseStorage"].put_item(Item={"databaseId": database_id, "description": "db"})


def _register(call, **overrides):
    body = {**REGISTER, **overrides}
    return call(event("POST", "/buckets/register", body=body))


def _rows(doubles):
    return doubles["s3AssetBucketsStorage"].scan()["Items"]


def _passed_validation(row):
    return {"runId": "run-1", "state": "passed", "settingsHash": validation_settings_hash(row),
            "startedAt": datetime.now(timezone.utc).isoformat(),
            "finishedAt": datetime.now(timezone.utc).isoformat(), "checks": []}


@pytest.mark.unit
class TestRegister:
    def test_a_new_location_is_stored_as_a_pending_runtime_registration(self):
        enforcer = RuleEnforcer(allow_all())
        with world(service, enforcer) as (call, doubles, audit):
            status, body = _register(call, description="Team data")
            rows = _rows(doubles)
        assert status == 201
        assert body["revived"] is False
        assert len(rows) == 1
        row = rows[0]
        assert row["source"] == "runtime" and row["status"] == "pending"
        assert row["baseAssetsPrefix"] == "projects/"
        assert row["bucketName:baseAssetsPrefix"] == "team-data:projects/"
        assert row["assetLayout"] == "{databaseId}/{assetId}" and row["layoutExplicit"] is False
        assert row["bucketAccountId"] == DEPLOYMENT_ACCOUNT and row["isDefault"] is False
        assert row["defaultSyncDatabaseId"] == "team-db"
        assert row["createdBy"] == USER_ID
        assert row["transitions"][0]["from"] == "none" and row["transitions"][0]["to"] == "runtime:pending"
        assert body["bucket"]["status"] == "pending" and body["bucket"]["source"] == "runtime"
        assert body["nextSteps"]
        assert audit.call_args.args[1] == "bucketRegister"

    def test_the_prefix_is_stored_in_one_canonical_form(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            status, _ = _register(call, baseAssetsPrefix="/projects//")
            row = _rows(doubles)[0]
        assert status == 201
        assert row["baseAssetsPrefix"] == "projects/" and row["bucketName:baseAssetsPrefix"] == "team-data:projects/"

    @pytest.mark.parametrize("overrides, message", [
        ({"bucketName": "team.data"}, "bucketName must be 3-63"),
        ({"bucketName": "Team-Data"}, "bucketName must be 3-63"),
        ({"bucketName": "data-s3alias"}, "reserves"),
        ({"baseAssetsPrefix": "projects/*"}, "baseAssetsPrefix may contain only"),
        ({"baseAssetsPrefix": "projects/../x/"}, "'.' or '..'"),
        ({"baseAssetsPrefix": "pipelines/"}, "reserves"),
        ({"bucketRegion": "us-east-1a"}, None),
    ])
    def test_a_value_outside_the_allowlist_is_refused_before_anything_is_written(self, overrides, message):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            status, body = _register(call, **overrides)
            rows = _rows(doubles)
        assert status == 400
        if message:
            assert message in body["message"]
        assert rows == []

    def test_a_region_the_deployment_does_not_allow_is_refused(self):
        with world(service, RuleEnforcer(allow_all()), regions=("us-west-2",)) as (call, doubles, _audit):
            refused = _register(call, bucketRegion="eu-west-1")
            allowed = _register(call, bucketRegion="us-west-2")
        assert refused == (400, {"message": service.MSG_REGION})
        assert allowed[0] == 201

    def test_a_kms_key_of_another_account_or_region_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            other_account = _register(call, bucketKmsKeyArn=KMS_KEY.replace(DEPLOYMENT_ACCOUNT, "210987654321"))
            other_region = _register(call, bucketKmsKeyArn=KMS_KEY.replace("us-east-1", "us-west-2"))
            same = _register(call, bucketKmsKeyArn=KMS_KEY)
        assert other_account == (400, {"message": service.MSG_KMS})
        assert other_region == (400, {"message": service.MSG_KMS})
        assert same[0] == 201

    def test_a_bucket_vams_keeps_other_data_in_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            auxiliary = _register(call, bucketName="vams-auxiliary-bucket")
            cdk_assets = _register(call, bucketName="cdk-hnb659fds-assets-x")
        assert auxiliary == (400, {"message": service.MSG_VAMS_BUCKET})
        assert cdk_assets == (400, {"message": service.MSG_VAMS_BUCKET})

    def test_auto_create_databases_needs_the_database_layout(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            status, body = _register(call, assetLayout="{assetId}", autoCreateDatabases=True)
        assert (status, body) == (400, {"message": service.MSG_AUTO_CREATE_DATABASES})

    def test_the_most_runtime_registrations_is_enforced(self):
        with world(service, RuleEnforcer(allow_all()), max_count=1) as (call, doubles, _audit):
            first = _register(call)
            second = _register(call, baseAssetsPrefix="other/")
        assert first[0] == 201
        assert second == (400, {"message": service.MSG_LIMIT})


@pytest.mark.unit
class TestRegisterAuthorization:
    def test_tier_one_refusal_answers_403_and_writes_nothing(self):
        enforcer = RuleEnforcer(allow_all(), api=False)
        with world(service, enforcer) as (call, doubles, audit):
            status, _ = _register(call)
            rows = _rows(doubles)
        assert status == 403 and rows == []
        assert enforcer.denials() == [("api", "route", {}, False)]
        audit.assert_not_called()

    def test_tier_two_bucket_post_refusal_answers_403(self):
        rules = allow_all()
        rules[("bucket", "POST")] = lambda obj: obj["bucketName"] != "team-data"
        enforcer = RuleEnforcer(rules)
        with world(service, enforcer) as (call, doubles, _audit):
            status, _ = _register(call)
            rows = _rows(doubles)
        assert status == 403 and rows == []
        denied = enforcer.denials()
        assert [(d[0], d[1]) for d in denied] == [("bucket", "POST")]
        assert denied[0][2]["source"] == "runtime"

    def test_a_fallback_database_the_caller_may_not_use_answers_as_a_missing_one(self):
        """An id that names no database the caller may read is the name of the database bucket sync creates:
        it needs the right to create any database, and an unreadable database and a missing one get the
        same answers, refused and allowed."""
        answers = {}
        for may_create in (False, True):
            rules = allow_all()
            rules[("database", "GET")] = lambda obj: obj["databaseId"] != "team-db"
            rules[("database", "POST")] = lambda obj, may_create=may_create: may_create
            with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
                _seed_database(doubles)
                unreadable = _register(call)
            with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
                missing = _register(call)
                rows = _rows(doubles)
            answers[may_create] = (unreadable[0], missing[0], len(rows))
            if not may_create:
                assert unreadable == missing == (400, {"message": service.MSG_DATABASE})
        assert answers == {False: (400, 400, 0), True: (201, 201, 1)}


@pytest.mark.unit
class TestRegisterOverlap:
    @pytest.mark.parametrize("prefix", ["projects/", "projects/a/", "/", "proj/"])
    def test_a_location_of_a_configured_registration_is_read_only(self, prefix):
        # equal, nested inside it, the bucket root over it; "proj/" does not overlap "projects/" and
        # is registered.
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(STATIC_ID, "team-data", "projects/"))
            status, body = _register(call, baseAssetsPrefix=prefix)
            rows = _rows(doubles)
        if prefix == "proj/":
            assert status == 201 and len(rows) == 2
        else:
            assert (status, body) == (400, {"message": service.MSG_STATIC})
            assert len(rows) == 1

    def test_an_overlap_the_caller_may_not_read_gets_the_generic_answer(self):
        rules = allow_all()
        rules[("bucket", "GET")] = lambda obj: obj["bucketId"] != STATIC_ID
        with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(STATIC_ID, "team-data", "/"))
            status, body = _register(call)
        assert (status, body) == (400, {"message": service.MSG_CANNOT_REGISTER})

    def test_a_containing_prefix_over_a_runtime_registration_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                RUNTIME_ID, "team-data", "projects/a/", source="runtime", status="disabled"))
            status, body = _register(call)
        assert (status, body) == (400, {"message": service.MSG_OVERLAP})

    def test_a_retired_registration_of_an_overlapping_prefix_still_blocks(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "projects/a/", retired=True))
            status, body = _register(call)
        assert (status, body) == (400, {"message": service.MSG_OVERLAP})

    def test_the_same_location_registered_at_run_time_answers_409(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            first = _register(call)
            second = _register(call, baseAssetsPrefix="projects")
            rows = _rows(doubles)
        assert first[0] == 201
        assert second == (409, {"message": service.MSG_ALREADY_REGISTERED})
        assert len(rows) == 1


@pytest.mark.unit
class TestRegisterSameAccountOnly:
    """A run-time row names the deployment account, so a bucket configured with another owner cannot be
    registered at run time: its calls would carry the wrong ExpectedBucketOwner and its validation could
    never pass. The answer names no account."""

    OTHER_ACCOUNT = "444455556666"  # public-text: fixture

    def test_another_prefix_of_a_bucket_configured_with_another_owner_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "vams/", bucketAccountId=self.OTHER_ACCOUNT))
            status, body = _register(call)
            rows = _rows(doubles)
        assert (status, body) == (400, {"message": service.MSG_OTHER_ACCOUNT})
        assert self.OTHER_ACCOUNT not in body["message"] and DEPLOYMENT_ACCOUNT not in body["message"]
        assert len(rows) == 1

    def test_a_removed_configured_row_of_another_owner_is_not_revived(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "projects/", bucketAccountId=self.OTHER_ACCOUNT, retired=True))
            status, body = _register(call)
            rows = _rows(doubles)
        assert (status, body) == (400, {"message": service.MSG_OTHER_ACCOUNT})
        assert rows[0].get("source") is None and rows[0]["retired"] is True

    def test_a_row_of_another_owner_the_caller_may_not_read_gets_the_generic_answer(self):
        rules = allow_all()
        rules[("bucket", "GET")] = lambda obj: obj["bucketId"] != STATIC_ID
        with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "vams/", bucketAccountId=self.OTHER_ACCOUNT))
            status, body = _register(call)
        assert (status, body) == (400, {"message": service.MSG_CANNOT_REGISTER})

    def test_a_bucket_configured_with_the_deployment_account_or_none_is_registered(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "vams/", bucketAccountId=DEPLOYMENT_ACCOUNT))
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(OTHER_ID, "team-data", "other/"))
            status, _ = _register(call)
        assert status == 201


@pytest.mark.unit
class TestRevive:
    def test_a_removed_configuration_registration_comes_back_with_its_bucket_id(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "/projects/", retired=True, retiredAt="2026-01-01T00:00:00+00:00",
                assetLayout="{assetId}", bucketRegion="us-east-1", syncCreatedQueueUrl="https://queue",
                isAccelerated=True))
            status, body = _register(call)
            rows = _rows(doubles)
        assert status == 200 and body["revived"] is True
        assert len(rows) == 1
        row = rows[0]
        assert row["bucketId"] == STATIC_ID
        assert row["source"] == "runtime" and row["status"] == "pending"
        assert "retired" not in row and "retiredAt" not in row
        assert "syncCreatedQueueUrl" not in row and "isAccelerated" not in row
        assert row["assetLayout"] == "{assetId}" and row["revivedFrom"] == "static"
        assert row["transitions"][0]["from"] == "static:disconnected"
        assert audit.call_args.kwargs["changes"]["revived"] is True

    def test_a_revive_keeps_the_stored_layout(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                STATIC_ID, "team-data", "projects/", retired=True, assetLayout="{assetId}"))
            status, body = _register(call, assetLayout="{databaseId}/{assetId}")
        assert status == 400 and "{assetId}" in body["message"]

    def test_a_deleted_runtime_registration_comes_back(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                RUNTIME_ID, "team-data", "projects/", source="runtime", status="disabled", retired=True,
                activatedAt="2026-01-01T00:00:00+00:00", syncCreatedQueueUrl="https://runtime-queue"))
            status, body = _register(call)
            row = _rows(doubles)[0]
        assert status == 200 and body["bucket"]["bucketId"] == RUNTIME_ID
        assert row["status"] == "pending" and "retired" not in row
        assert row["syncCreatedQueueUrl"] == "https://runtime-queue"
        assert row["activatedAt"] == "2026-01-01T00:00:00+00:00"


@pytest.mark.unit
class TestGet:
    def test_a_registration_and_its_latest_validation(self):
        row = bucket_row(RUNTIME_ID, "team-data", "projects/", source="runtime", status="pending",
                         bucketRegion="us-east-1")
        row["validation"] = _passed_validation(row)
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=row)
            status, body = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert status == 200
        assert body["bucketId"] == RUNTIME_ID and body["validation"]["current"] is True
        assert body["permissions"] == {"update": True, "validate": True, "accessPolicy": True, "delete": True}
        assert body["deleteAction"] == "remove"

    def test_the_answer_carries_the_callers_allowed_actions_on_the_registration(self):
        # A role that may read and delete the registration but not change it.
        rules = allow_all()
        rules[("bucket", "PUT")] = lambda obj: False
        with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                RUNTIME_ID, "team-data", "projects/", source="runtime", status="disabled",
                activatedAt="2026-02-02T00:00:00+00:00"))
            status, body = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
            refused = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"description": "x"}))
        assert status == 200
        assert body["permissions"] == {"update": False, "validate": False, "accessPolicy": False, "delete": True}
        assert body["deleteAction"] == "disconnect"
        # Advisory: the route still decides the call the same way.
        assert refused[0] == 403

    def test_unreadable_and_missing_answer_the_same(self):
        rules = allow_all()
        rules[("bucket", "GET")] = lambda obj: obj["bucketId"] != RUNTIME_ID
        enforcer = RuleEnforcer(rules)
        with world(service, enforcer) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
                RUNTIME_ID, "team-data", "projects/", source="runtime", status="pending"))
            unreadable = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
            missing = call(event("GET", f"/buckets/{MISSING_ID}", MISSING_ID))
            malformed = call(event("GET", "/buckets/not-a-uuid", "not-a-uuid"))
        assert unreadable == missing == malformed == (404, {"message": service.MSG_NOT_FOUND})
        assert [(d[0], d[1]) for d in enforcer.denials()] == [("bucket", "GET")]


def _runtime(doubles, status="pending", **attributes):
    row = bucket_row(RUNTIME_ID, "team-data", "projects/", source="runtime", status=status,
                     bucketRegion="us-east-1", defaultSyncDatabaseId="team-db",
                     assetLayout="{databaseId}/{assetId}", **attributes)
    doubles["s3AssetBucketsStorage"].put_item(Item=row)
    return row


@pytest.mark.unit
class TestUpdate:
    def test_a_configuration_registration_is_read_only_to_every_write_route(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(STATIC_ID, "team-data", "/"))
            answers = [
                call(event("PUT", f"/buckets/{STATIC_ID}", STATIC_ID, body={"status": "disabled"})),
                call(event("DELETE", f"/buckets/{STATIC_ID}", STATIC_ID)),
                call(event("POST", f"/buckets/{STATIC_ID}/validate", STATIC_ID)),
            ]
            row = _rows(doubles)[0]
        assert answers == [(400, {"message": service.MSG_STATIC})] * 3
        assert row == bucket_row(STATIC_ID, "team-data", "/")
        audit.assert_not_called()

    def test_readable_but_not_writable_answers_403(self):
        rules = allow_all()
        rules[("bucket", "PUT")] = lambda obj: False
        enforcer = RuleEnforcer(rules)
        with world(service, enforcer) as (call, doubles, _audit):
            _runtime(doubles)
            status, _ = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"description": "x"}))
        assert status == 403
        assert [(d[0], d[1]) for d in enforcer.denials()] == [("bucket", "PUT")]

    def test_enabling_needs_a_passed_validation_of_the_current_settings(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            row = _runtime(doubles)
            refused = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
            stale = dict(_passed_validation(row), settingsHash="other")
            doubles["s3AssetBucketsStorage"].update_item(
                Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": stale})
            stale_refused = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
            old = dict(_passed_validation(row),
                       finishedAt=(datetime.now(timezone.utc) - timedelta(hours=25)).isoformat())
            doubles["s3AssetBucketsStorage"].update_item(
                Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": old})
            old_refused = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
            doubles["s3AssetBucketsStorage"].update_item(
                Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": _passed_validation(row)})
            enabled = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
            stored = _rows(doubles)[0]
        assert refused == stale_refused == old_refused == (409, {"message": service.MSG_NOT_VALIDATED})
        assert enabled[0] == 200 and enabled[1]["bucket"]["status"] == "active"
        assert stored["status"] == "active" and stored["activatedAt"]
        assert stored["transitions"][0]["to"] == "runtime:active"

    def test_enable_does_not_use_a_passed_run_that_a_newer_run_has_replaced(self):
        # The enable reads the rows eventually consistently. A validation started just after that read
        # replaces the passed run (`running`); the write's condition sees the newer run and refuses.
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            row = _runtime(doubles)
            doubles["s3AssetBucketsStorage"].update_item(
                Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": _passed_validation(row)})
            read_before_the_run = _rows(doubles)[0]
            assert call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))[0] == 202
            assert _rows(doubles)[0]["validation"]["state"] == "running"
            with patch.object(service, "_rows_of_id", lambda _bucket_id: [copy.deepcopy(read_before_the_run)]), \
                    patch.object(service, "_group_of", lambda _row: [copy.deepcopy(read_before_the_run)]):
                status, body = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
            stored = _rows(doubles)[0]
        assert status == 409, (status, body)
        assert stored["status"] == "pending" and stored["validation"]["state"] == "running"
        assert "activatedAt" not in stored
        # The validation request was recorded (the audit double saw calls) and the refused enable was not.
        recorded = [c.args[1] for c in audit.call_args_list]
        assert "bucketValidate" in recorded
        assert "bucketUpdate" not in recorded

    def test_the_enable_condition_names_the_run_it_relies_on(self):
        # Control for the case above: with the run still the latest, the same enable succeeds, and its
        # write carries the run id it read.
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            row = _runtime(doubles)
            doubles["s3AssetBucketsStorage"].update_item(
                Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": _passed_validation(row)})
            member = _rows(doubles)[0]
            entry = service._update_entry(member, {"status": "active"}, [], True, "active", USER_ID, "t")
            status, _ = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
        assert "#cValidation.#cRunId = :cRunId" in entry["ConditionExpression"]
        assert entry["ExpressionAttributeValues"][":cRunId"] == "run-1"
        assert status == 200

    def test_disable_and_the_transitions_that_are_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles)
            pending_to_disabled = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                                             body={"status": "disabled"}))
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _runtime(doubles, status="active", activatedAt="2026-01-01T00:00:00+00:00")
            disabled = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "disabled"}))
            stored = _rows(doubles)[0]
        assert pending_to_disabled[0] == 409
        assert disabled[0] == 200 and stored["status"] == "disabled"
        assert audit.call_args.args[1] == "bucketUpdate"
        assert audit.call_args.kwargs["previous"]["status"] == "active"

    def test_the_location_and_layout_never_change(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles)
            moved = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                               body={"baseAssetsPrefix": "elsewhere/", "description": "x"}))
            relayout = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                                  body={"assetLayout": "{assetId}", "description": "x"}))
            same = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                              body={"baseAssetsPrefix": "projects", "description": "x"}))
        assert moved == relayout == (400, {"message": service.MSG_IMMUTABLE})
        assert same[0] == 200

    def test_a_new_kms_key_sets_the_registration_back_to_pending(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="active", activatedAt="2026-01-01T00:00:00+00:00")
            status, body = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                                      body={"bucketKmsKeyArn": KMS_KEY}))
            stored = _rows(doubles)[0]
        assert status == 200 and stored["status"] == "pending" and stored["bucketKmsKeyArn"] == KMS_KEY

    def test_a_new_fallback_database_is_authorized_when_saved(self):
        rules = allow_all()
        rules[("database", "GET")] = lambda obj: obj["databaseId"] != "other-db"
        rules[("database", "POST")] = lambda obj: False
        with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
            _runtime(doubles)
            _seed_database(doubles, "other-db")
            status, body = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                                      body={"defaultSyncDatabaseId": "other-db"}))
            stored = _rows(doubles)[0]
        assert (status, body) == (400, {"message": service.MSG_DATABASE})
        assert stored["defaultSyncDatabaseId"] == "team-db"

    def test_a_fallback_database_on_the_registration_needs_an_asset_create_there(self):
        rules = allow_all()
        rules[("asset", "PUT")] = lambda obj: False
        with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
            _runtime(doubles)
            doubles["databaseStorage"].put_item(Item={"databaseId": "other-db", "defaultBucketId": RUNTIME_ID})
            status, body = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID,
                                      body={"defaultSyncDatabaseId": "other-db"}))
        assert (status, body) == (400, {"message": service.MSG_DATABASE})


@pytest.mark.unit
class TestDelete:
    def test_an_active_registration_is_disabled_first(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="active", activatedAt="2026-01-01T00:00:00+00:00")
            answer = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert answer == (409, {"message": service.MSG_DELETE_ACTIVE})

    def test_a_registration_that_was_never_active_is_removed(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _runtime(doubles)
            status, body = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
            rows = _rows(doubles)
        assert status == 200 and body["action"] == "removed" and rows == []
        assert audit.call_args.args[1] == "bucketDelete"

    def test_a_registration_that_was_active_is_disconnected_and_kept(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="disabled", activatedAt="2026-01-01T00:00:00+00:00")
            status, body = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
            rows = _rows(doubles)
            again = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert status == 200 and body["action"] == "disconnected"
        assert len(rows) == 1 and rows[0]["retired"] is True and rows[0]["retiredBy"] == USER_ID
        assert rows[0]["status"] == "disabled"
        assert again == (409, {"message": service.MSG_DISCONNECTED})

    def test_a_revived_configuration_registration_is_never_removed(self):
        # It was active as a configuration registration, so its databases and assets name it.
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, revivedFrom="static")
            status, body = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
            rows = _rows(doubles)
        assert body["action"] == "disconnected" and len(rows) == 1


@pytest.mark.unit
class TestValidate:
    def test_a_run_is_requested_and_recorded_once(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            row = _runtime(doubles)
            status, body = call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))
            stored = _rows(doubles)[0]
            again = call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))
        assert status == 202 and body["runId"]
        assert stored["validation"]["runId"] == body["runId"]
        assert stored["validation"]["state"] == "running"
        assert stored["validation"]["settingsHash"] == validation_settings_hash(row)
        assert again == (409, {"message": service.MSG_VALIDATION_RUNNING})
        assert audit.call_args.args[1] == "bucketValidate"

    def test_validation_needs_bucket_put(self):
        rules = allow_all()
        rules[("bucket", "PUT")] = lambda obj: False
        with world(service, RuleEnforcer(rules)) as (call, doubles, _audit):
            _runtime(doubles)
            status, _ = call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))
            stored = _rows(doubles)[0]
        assert status == 403 and "validation" not in stored


@pytest.mark.unit
class TestAdvisoryRefusalsAreProbeDenials:
    """The `permissions` of a registration answer are advisory: the caller did not attempt the PUT or
    DELETE they decide, so a refusal is decided without the enforcer's own audit write and summarized, with the
    answer's other refusals, in one record marked with the answering endpoint. The route's own decisions, and a
    PUT or DELETE the caller sends, stay ordinary denials."""

    @staticmethod
    def _read_only():
        rules = allow_all()
        rules[("bucket", "PUT")] = lambda obj: False
        rules[("bucket", "DELETE")] = lambda obj: False
        return RuleEnforcer(rules)

    @staticmethod
    def _seed(doubles):
        doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(
            RUNTIME_ID, "team-data", "projects/", source="runtime", status="pending"))

    def test_a_read_only_role_writes_the_answers_refusals_once_with_the_probe_marker(self):
        enforcer = self._read_only()
        with world(service, enforcer) as (call, doubles, _audit), probe_denial_writes() as writes:
            self._seed(doubles)
            status, body = call(event("GET", f"/buckets/{RUNTIME_ID}", bucket_id=RUNTIME_ID))
        assert status == 200
        assert body["permissions"] == {"update": False, "validate": False, "accessPolicy": False,
                                       "delete": False}
        # Not an ordinary refusal: the route's own decisions (Tier 1, GET on the row) were allowed.
        assert enforcer.denials() == []
        assert [(c[0], c[1], c[3]) for c in enforcer.unaudited] == [("api", "PUT", True), ("bucket", "PUT", False),
                                                                    ("api", "DELETE", True),
                                                                    ("bucket", "DELETE", False)]
        endpoint, summary = probe_summary(writes)
        assert endpoint == "GET /buckets/{bucketId}"
        assert summary["refused"] == {"bucket DELETE": {"count": 1, "ids": [RUNTIME_ID]},
                                      "bucket PUT": {"count": 1, "ids": [RUNTIME_ID]}}

    def test_an_allowed_check_writes_nothing(self):
        enforcer = RuleEnforcer(allow_all())
        with world(service, enforcer) as (call, doubles, _audit), probe_denial_writes() as writes:
            self._seed(doubles)
            status, body = call(event("GET", f"/buckets/{RUNTIME_ID}", bucket_id=RUNTIME_ID))
        assert status == 200 and body["permissions"]["delete"] is True
        assert enforcer.denials() == [] and writes == []

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_change_the_caller_sends_and_is_refused_is_an_ordinary_denial(self, method):
        enforcer = self._read_only()
        body = {"description": "new"} if method == "PUT" else None
        with world(service, enforcer) as (call, doubles, _audit), probe_denial_writes() as writes:
            self._seed(doubles)
            status, _ = call(event(method, f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body=body))
        assert status == 403
        assert [(d[0], d[1]) for d in enforcer.denials()] == [("bucket", method)]
        assert writes == []

    def test_an_update_answer_marks_its_refusals_with_the_update_endpoint(self):
        rules = allow_all()
        rules[("bucket", "DELETE")] = lambda obj: False
        enforcer = RuleEnforcer(rules)
        with world(service, enforcer) as (call, doubles, _audit), probe_denial_writes() as writes:
            self._seed(doubles)
            status, body = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"description": "new"}))
        assert status == 200 and body["bucket"]["permissions"]["update"] is True
        assert enforcer.denials() == []
        endpoint, summary = probe_summary(writes)
        assert endpoint == "PUT /buckets/{bucketId}"
        assert summary["refused"] == {"bucket DELETE": {"count": 1, "ids": [RUNTIME_ID]}}
