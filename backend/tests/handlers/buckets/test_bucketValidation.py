# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The validation run of a run-time bucket registration (#1735), on the S3 asset buckets table
built from the CDK definition (moto).

Amazon S3 is a recording fake (`FakeS3`), not moto: moto evaluates no bucket policy (the prefix scope and
canary checks are refusals by policy), ignores `ExpectedBucketOwner`, and answers no
`EventBridgeConfiguration` or policy status as the service does. The fake keeps versions and delete
markers like a versioned bucket and records every call with its arguments. The probe removal is also run
against moto's versioned bucket, which models versions and delete markers.

What each class pins:
- every check passes on a ready bucket, each check fails alone with its fixed reason, the report keeps
  the documented check order, and every S3 call (the canary's included) names the deployment account as owner;
- nothing is written before the layout check, and a bucket of the wrong layout, the wrong location or
  owner gets no test object at all; a registration that was brought back, or that was enabled before (its
  prefix holds the files VAMS wrote with the stored layout), skips the layout check and can be enabled again;
- the test object and every version and marker of it are removed on every way out of the run;
- the canary role is refused (pass) or allowed (fail); the event wait passes when the ingest records the
  event and fails after 90 seconds when it does not;
- the result goes to every run-time row of the location, only while the run is the current one, and a
  passed result enables the registration;
- the buckets VAMS keeps other data in fail the location check (and the register route refuses them);
- a call the bucket policy refused names the statement of the registration's access policy that allows it.
"""

import contextlib
import io
import json
import re
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.handlers.buckets import bucketValidation as validation
from backend.backend.common import runtimeBucketEvents as events
from backend.backend.common import bucketAccessPolicy as bap
from backend.backend.common.bucketRegistrations import validation_settings_hash
from backend.tests.handlers.buckets._world import (
    DEPLOYMENT_ACCOUNT, DEPLOYMENT_REGION, USER_ID, RuleEnforcer, allow_all, bucket_row, event, world)
from backend.tests.handlers.compliance import _cdkTables
from backend.tests.handlers.buckets._validationHarness import (
    _client_error, ACCESS_DEPLOYMENT, BUCKET, CORS_RULE, DENIED, FakeS3, generated_policy_text,
    generated_statements, PREFIX, WEB_ORIGIN)

BUCKET_ID = "22222222-2222-4222-8222-222222222222"
DUPLICATE_ID = "55555555-5555-4555-8555-555555555555"
OTHER_ID = "33333333-3333-4333-8333-333333333333"
RUN_ID = "0b6c8f8e-3f7a-4d2b-9c1e-5a4b3c2d1e0f"
NEWER_RUN = "1c7d9f9f-4a8b-4e3c-8d2f-6b5c4d3e2f10"
PROBE_KEY = f"{PREFIX}.vams-validation/{RUN_ID}"
# A made-up key id (not a credential): the tests name the key in its three forms from this one constant.
KMS_KEY_ID = "0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"
KMS_KEY = f"arn:aws:kms:us-east-1:{DEPLOYMENT_ACCOUNT}:key/{KMS_KEY_ID}"
CANARY_ROLE = f"arn:aws:iam::{DEPLOYMENT_ACCOUNT}:role/vams-validation-canary"
OWNED = ["vams-auxiliary", "vams-access-logs", "vams-web", "vams-web-access-logs"]


class FakeCanary:
    """The canary role's client: refused unless `allowed` (read) or `write_allowed` (write); an allowed write
    lands in `bucket` (the FakeS3) so the run's cleanup can be checked."""

    def __init__(self, allowed=False, write_allowed=False, bucket=None):
        self.allowed = allowed
        self.write_allowed = write_allowed
        self.bucket = bucket
        self.calls = []

    def get_object(self, **kw):
        self.calls.append(("get_object", dict(kw)))
        if not self.allowed:
            raise DENIED
        return {"Body": io.BytesIO(b"x")}

    def put_object(self, **kw):
        self.calls.append(("put_object", dict(kw)))
        if not self.write_allowed:
            raise DENIED
        if self.bucket is not None:
            self.bucket._add(kw["Key"], kw["Body"])
        return {"VersionId": "canary"}


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _runtime_row(bucket_id=BUCKET_ID, run_id=RUN_ID, **attributes):
    row = bucket_row(bucket_id, BUCKET, PREFIX, source="runtime", status="pending", bucketRegion="us-east-1",
                     bucketAccountId=DEPLOYMENT_ACCOUNT, defaultSyncDatabaseId="team-db",
                     assetLayout="{databaseId}/{assetId}", layoutExplicit=False)
    row.update(attributes)
    row["validation"] = {"runId": run_id, "state": "running", "startedAt": datetime.now(timezone.utc).isoformat(),
                         "requestedBy": USER_ID, "settingsHash": validation_settings_hash(row), "checks": []}
    return row


@contextlib.contextmanager
def run_world(s3=None, canary=None, owned=None, owned_complete=True, web_origin=WEB_ORIGIN, record_event=True):
    """Yields (run, table, s3, canary, audit, clock). `run(payload=None)` invokes the handler for RUN_ID on
    BUCKET_ID. With `record_event`, a write of the test object records its event on the row as the run-time
    ingest does (common.runtimeBucketEvents.probe_update)."""
    s3 = s3 or FakeS3()
    canary = canary or FakeCanary()
    clock = Clock()
    audit = MagicMock(name="log_action")
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=DEPLOYMENT_REGION)
        patches, doubles = _cdkTables.table_doubles(resource, [validation])
        table = doubles["s3AssetBucketsStorage"]

        def ingest(key):
            if s3.on_put_original:
                s3.on_put_original(key)
            if not record_event or "/.vams-validation/" not in "/" + key:
                return
            run_id = key.rsplit("/", 1)[-1]
            row = _stored(table)
            try:
                table.update_item(**events.probe_update(row, "bucketName:baseAssetsPrefix", run_id, "probeCreated",
                                                        {"at": "now", "eventName": "Object Created"}))
            except ClientError:
                pass

        s3.on_put_original = s3.on_put
        s3.on_put = ingest
        patches += [
            patch.object(validation, "_s3_client", lambda region: s3),
            patch.object(validation, "_canary_s3_client", lambda region, run_id: canary),
            patch.object(validation, "_web_origin", lambda: web_origin),
            patch.object(validation, "vams_owned_bucket_names",
                         lambda logger=None: (list(owned if owned is not None else OWNED), owned_complete)),
            patch.object(validation, "log_action", audit),
            patch.object(validation, "_sleep", clock.sleep),
            patch.object(validation, "_monotonic", clock.monotonic),
            patch.object(validation, "DEPLOYMENT_ACCOUNT_ID", DEPLOYMENT_ACCOUNT),
            patch.object(validation, "DEPLOYMENT_REGION", DEPLOYMENT_REGION),
            patch.object(validation, "CANARY_ROLE_ARN", CANARY_ROLE),
            patch.object(validation, "_access_policy_deployment", lambda: ACCESS_DEPLOYMENT),
        ]
        for active in patches:
            active.start()
        try:
            def run(payload=None):
                return validation.lambda_handler(payload or {"bucketId": BUCKET_ID, "runId": RUN_ID}, MagicMock())

            yield run, table, s3, canary, audit, clock
        finally:
            for active in reversed(patches):
                active.stop()


def _idle_row():
    """A registration whose last run ended (so a new one may be requested)."""
    row = _runtime_row()
    row["validation"] = {**row["validation"], "state": "failed"}
    return row


def _stored(table, bucket_id=BUCKET_ID):
    rows = table.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("bucketId").eq(bucket_id))["Items"]
    return rows[0]


def _checks(row):
    return {check["check"]: check for check in row["validation"]["checks"]}


def _ready(table, **attributes):
    row = _runtime_row(**attributes)
    table.put_item(Item=row)
    return row


@pytest.mark.unit
class TestChecks:
    def test_a_ready_bucket_passes_every_check_in_the_spec_order(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            row = _ready(table)
            answer = run()
            stored = _stored(table)
        validation_result = stored["validation"]
        assert answer == {"state": "passed", "runId": RUN_ID}
        assert [check["check"] for check in validation_result["checks"]] == list(validation.CHECK_ORDER)
        assert all(check["result"] == "pass" for check in validation_result["checks"])
        assert validation_result["state"] == "passed" and validation_result["runId"] == RUN_ID
        assert validation_result["settingsHash"] == validation_settings_hash(row)
        assert validation_result["startedAt"] and validation_result["finishedAt"]
        assert validation_result["requestedBy"] == USER_ID
        assert stored["isVersioningEnabled"] is True
        assert audit.call_args.args[1] == "bucketValidationRun"
        assert audit.call_args.kwargs["on_behalf_of"] == USER_ID
        assert audit.call_args.kwargs["details"]["failedChecks"] == []

    def test_every_s3_call_names_the_deployment_account_as_the_bucket_owner(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
        calls = s3.calls + canary.calls
        assert len(s3.calls) >= 14
        assert canary.calls
        assert calls
        assert all(kwargs.get("ExpectedBucketOwner") == DEPLOYMENT_ACCOUNT for _op, kwargs in calls), calls

    @pytest.mark.parametrize("check, settings, reason", [
        ("ownerAndRegion", {"location": "eu-west-1"}, validation.OWNER_REGION),
        ("ownerAndRegion", {"errors": {"get_bucket_location": DENIED}}, validation.OWNER_DENIED),
        ("versioning", {"versioning": "Suspended"}, validation.VERSIONING_OFF),
        ("versioning", {"errors": {"get_bucket_versioning": DENIED}}, validation.VERSIONING_DENIED),
        ("encryption", {"encryption": None}, validation.ENCRYPTION_NONE),
        ("notPublic", {"public": True}, validation.PUBLIC_FAIL),
        ("probeReadWrite", {"errors": {"put_object": DENIED}}, validation.PROBE_WRITE),
        ("probeReadWrite", {"errors": {"get_object": DENIED}}, validation.PROBE_READ),
        ("prefixScope", {"errors": {"list_objects_v2": None}}, validation.SCOPE_FAIL),
        ("events", {"notification": {}}, validation.EVENTS_OFF),
        ("cors", {"cors": None}, validation.CORS_FAIL),
        ("cors", {"cors": [{**CORS_RULE, "ExposeHeaders": ["Content-Range"]}]}, validation.CORS_FAIL),
        ("cors", {"cors": [{**CORS_RULE, "AllowedMethods": ["GET", "HEAD"]}]}, validation.CORS_FAIL),
        ("cors", {"cors": [{**CORS_RULE, "AllowedOrigins": ["https://other.example.com"]}]}, validation.CORS_FAIL),
    ])
    def test_each_check_fails_alone_with_its_fixed_reason(self, check, settings, reason):
        with run_world(FakeS3(**settings)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            stored = _stored(table)
        checks = _checks(stored)
        assert answer["state"] == "failed" and stored["validation"]["state"] == "failed"
        assert checks[check] == {"check": check, "result": "fail", "reason": reason}
        assert audit.call_args.kwargs["details"]["failedChecks"][0] == check
        assert not any(key.startswith(PREFIX + ".vams-validation/") for key in s3.versions)

    def test_a_kms_key_the_registration_names_must_be_the_default_key(self):
        other_key = [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": "other"}}]
        same_key = [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms",
                                                            "KMSMasterKeyID": KMS_KEY.split("/")[-1]}}]
        with run_world(FakeS3(encryption=other_key)) as (run, table, s3, canary, audit, clock):
            _ready(table, bucketKmsKeyArn=KMS_KEY)
            run()
            refused = _checks(_stored(table))["encryption"]
        with run_world(FakeS3(encryption=same_key)) as (run, table, s3, canary, audit, clock):
            _ready(table, bucketKmsKeyArn=KMS_KEY)
            run()
            accepted = _checks(_stored(table))["encryption"]
        assert refused["result"] == "fail" and refused["reason"] == validation.ENCRYPTION_KEY
        assert accepted["result"] == "pass"

    def test_server_access_logging_off_is_a_warning_that_does_not_fail_the_run(self):
        with run_world(FakeS3(logging={})) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "passed"
        assert checks["accessLogging"] == {"check": "accessLogging", "result": "warn", "reason": validation.LOGGING_OFF}

    def test_a_deployment_with_no_web_app_needs_no_cors_rule(self):
        with run_world(FakeS3(cors=None), web_origin=None) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "passed"
        assert checks["cors"]["reason"] == validation.CORS_NO_WEB
        assert "get_bucket_cors" not in s3.ops()

    @pytest.mark.parametrize("origins", [["*"], ["https://*"], ["HTTPS://*"], ["http://*", "https://*"]])
    def test_a_rule_that_allows_every_origin_is_a_warning_that_does_not_fail_the_run(self, origins):
        rule = {**CORS_RULE, "AllowedOrigins": origins}
        with run_world(FakeS3(cors=[rule])) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            stored = _stored(table)
        assert _checks(stored)["cors"] == {"check": "cors", "result": "warn", "reason": validation.CORS_EVERY_ORIGIN}
        assert stored["validation"]["state"] == "passed"

    def test_a_rule_that_names_the_web_origin_passes_beside_one_that_allows_every_origin(self):
        rules = [{**CORS_RULE, "AllowedOrigins": ["*"]}, CORS_RULE]
        with run_world(FakeS3(cors=rules)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            assert _checks(_stored(table))["cors"]["result"] == "pass"

    def test_the_web_origin_beside_every_origin_in_one_rule_passes(self):
        rule = {**CORS_RULE, "AllowedOrigins": ["*", WEB_ORIGIN]}
        with run_world(FakeS3(cors=[rule])) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            assert _checks(_stored(table))["cors"]["result"] == "pass"

    def test_a_wildcard_origin_rule_allows_the_web_app(self):
        rule = {**CORS_RULE, "AllowedOrigins": ["https://*.example.com"]}
        with run_world(FakeS3(cors=[rule])) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            assert _checks(_stored(table))["cors"]["result"] == "pass"

    def test_a_root_registration_has_no_prefix_to_leave(self):
        # The whole bucket is the registration: the bucket policy allows a list anywhere.
        with run_world(FakeS3(errors={"list_objects_v2": None})) as (run, table, s3, canary, audit, clock):
            row = bucket_row(BUCKET_ID, BUCKET, "/", source="runtime", status="pending", bucketRegion="us-east-1",
                             assetLayout="{databaseId}/{assetId}", layoutExplicit=True)
            row["validation"] = {"runId": RUN_ID, "state": "running", "requestedBy": USER_ID}
            table.put_item(Item=row)
            run()
            checks = _checks(_stored(table))
        assert checks["prefixScope"] == {"check": "prefixScope", "result": "pass", "reason": validation.SCOPE_ROOT}
        assert checks["probeReadWrite"]["result"] == "pass"


@pytest.mark.unit
class TestLayoutAndOrder:
    def test_no_object_is_written_before_the_layout_check(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
        ops = s3.ops()
        assert ops.index("list_object_versions") < ops.index("put_object")
        layout_call = s3.calls[ops.index("list_object_versions")][1]
        assert layout_call["Prefix"] == PREFIX and layout_call["MaxKeys"] == 1

    @pytest.mark.parametrize("marker", [False, True], ids=["object", "delete-marker-only"])
    def test_a_prefix_that_holds_versions_fails_the_layout_and_gets_no_test_object(self, marker):
        s3 = FakeS3()
        s3.seed(PREFIX + "asset-1/model.glb", marker=marker)
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["layout"] == {"check": "layout", "result": "fail", "reason": validation.LAYOUT_NOT_EMPTY}
        assert "put_object" not in s3.ops()
        assert checks["probeReadWrite"]["reason"] == validation.NOT_RUN
        assert checks["canaryDenied"]["reason"] == validation.NOT_RUN and canary.calls == []

    def test_an_explicit_layout_skips_the_empty_prefix_rule(self):
        s3 = FakeS3()
        s3.seed(PREFIX + "asset-1/model.glb")
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, layoutExplicit=True)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "passed" and checks["layout"]["reason"] == validation.LAYOUT_EXPLICIT

    def test_a_registration_brought_back_keeps_its_stored_layout_and_skips_the_check(self):
        s3 = FakeS3()
        s3.seed(PREFIX + "asset-1/model.glb")
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, revivedFrom="static:disconnected")
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "passed"
        assert checks["layout"] == {"check": "layout", "result": "pass", "reason": validation.LAYOUT_REVIVED}
        # The only version listings are the test object's and the canary key's own (their removal), never the
        # prefix.
        listings = [kwargs for op, kwargs in s3.calls if op == "list_object_versions"]
        assert listings
        assert all(kwargs["Prefix"] in (PROBE_KEY, CANARY_KEY) for kwargs in listings)

    def test_a_registration_enabled_before_keeps_its_stored_layout_and_runs_the_later_checks(self):
        # Registered without a layout, enabled, then filled by VAMS with its own layout; disabled since.
        s3 = FakeS3()
        s3.seed(PREFIX + "team-db/asset-1/model.glb")
        s3.seed(PREFIX + "team-db/asset-1/model.glb", marker=True)
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, status="disabled", activatedAt="2026-12-01T00:00:00+00:00")
            answer = run()
            checks = _checks(_stored(table))
        assert checks["layout"] == {"check": "layout", "result": "pass", "reason": validation.LAYOUT_IN_USE}
        assert answer["state"] == "passed"
        for later in ("probeReadWrite", "prefixScope", "canaryDenied", "events", "cors"):
            assert checks[later]["result"] == "pass", later
        assert "put_object" in s3.ops() and canary.calls
        # The prefix itself is not listed: the stored layout applies to the files VAMS wrote.
        listings = [kwargs for op, kwargs in s3.calls if op == "list_object_versions"]
        # The test object's and the canary key's own listings (their removal) ran, and nothing else.
        assert listings
        assert all(kwargs["Prefix"] in (PROBE_KEY, CANARY_KEY) for kwargs in listings)

    @pytest.mark.parametrize("attributes", [{"status": "pending"}, {"status": "disabled"},
                                            {"status": "pending", "activatedAt": ""}],
                             ids=["pending", "disabled-never-enabled", "empty-activation-time"])
    def test_a_registration_never_enabled_still_needs_an_empty_prefix(self, attributes):
        s3 = FakeS3()
        s3.seed(PREFIX + "asset-1/model.glb")
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, **attributes)
            answer = run()
            checks = _checks(_stored(table))
        assert checks["layout"] == {"check": "layout", "result": "fail", "reason": validation.LAYOUT_NOT_EMPTY}
        assert answer["state"] == "failed" and "put_object" not in s3.ops()
        assert checks["probeReadWrite"]["reason"] == validation.NOT_RUN

    def test_a_test_object_an_earlier_run_left_behind_does_not_count_as_data(self):
        s3 = FakeS3()
        s3.seed(PREFIX + ".vams-validation/" + NEWER_RUN)
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            assert _checks(_stored(table))["layout"]["result"] == "pass"
        s3.seed(PREFIX + "zzz/after-the-folder.glb")
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            assert _checks(_stored(table))["layout"]["reason"] == validation.LAYOUT_NOT_EMPTY

    def test_a_wrong_owner_gets_no_test_object(self):
        with run_world(FakeS3(errors={"get_bucket_location": DENIED})) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert "put_object" not in s3.ops()
        assert checks["prefixScope"]["reason"] == validation.NOT_RUN

    @pytest.mark.parametrize("settings, owner_reason", [
        ({"errors": {"get_bucket_location": _client_error("NoSuchBucket", 404)}}, validation.OWNER_MISSING),
        ({"errors": {"get_bucket_location": DENIED}}, validation.OWNER_DENIED),
        ({"location": "eu-west-1"}, validation.OWNER_REGION),
    ])
    def test_every_check_that_needs_the_bucket_is_not_run_after_the_owner_check_fails(self, settings,
                                                                                       owner_reason):
        """A missing bucket, another owner or another Region: no check tells the user to try again
        something that cannot pass; each answers notRun (the advisory checks too, never counted as a
        failure), and the bucket is not called again."""
        with run_world(FakeS3(**settings)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "failed"
        assert checks["ownerAndRegion"] == {"check": "ownerAndRegion", "result": "fail", "reason": owner_reason}
        assert checks["location"]["result"] == "pass"
        for check in validation.CHECK_ORDER:
            if check in ("ownerAndRegion", "location"):
                continue
            assert checks[check] == {"check": check, "result": "notRun", "reason": validation.NOT_RUN}, check
        assert s3.ops() == ["get_bucket_location"] and canary.calls == []
        # Only the real failure counts, in the stored result and in the audit record.
        assert [c["check"] for c in checks.values() if c["result"] == "fail"] == ["ownerAndRegion"]
        assert audit.call_args.kwargs["details"]["failedChecks"] == ["ownerAndRegion"]


@pytest.mark.unit
class TestProbeCleanup:
    def test_the_test_object_and_every_version_and_marker_are_removed_after_a_pass(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
        assert PROBE_KEY not in s3.versions
        deleted = [kwargs for op, kwargs in s3.calls if op == "delete_object"]
        assert deleted
        assert all(kwargs.get("VersionId") for kwargs in deleted)

    def test_the_test_object_is_removed_when_a_later_check_fails(self):
        with run_world(canary=FakeCanary(allowed=True)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
        assert answer["state"] == "failed" and PROBE_KEY not in s3.versions

    def test_the_test_object_is_removed_when_the_run_stops_on_an_error(self):
        class Broken(FakeCanary):
            def get_object(self, **kw):
                raise RuntimeError("boom")

        with run_world(canary=Broken()) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            stored = _stored(table)
        assert answer["state"] == "failed" and PROBE_KEY not in s3.versions
        assert stored["validation"]["checks"] == [{"check": "run", "result": "fail", "reason": validation.RUN_ERROR}]
        assert audit.call_args.kwargs["outcome"] == "failed"

    def test_a_test_object_that_cannot_be_removed_fails_the_probe_check(self):
        s3 = FakeS3(errors={"delete_object": DENIED})
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "fail", "reason": validation.PROBE_REMOVE}

    def test_removal_on_a_versioned_moto_bucket_leaves_no_version_and_no_marker(self):
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=BUCKET)
            s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
            s3.put_object(Bucket=BUCKET, Key=PROBE_KEY, Body=b"1")
            s3.put_object(Bucket=BUCKET, Key=PROBE_KEY, Body=b"2")
            s3.delete_object(Bucket=BUCKET, Key=PROBE_KEY)
            s3.put_object(Bucket=BUCKET, Key=PREFIX + "keep.glb", Body=b"k")
            before = s3.list_object_versions(Bucket=BUCKET, Prefix=PROBE_KEY)
            with patch.object(validation, "DEPLOYMENT_ACCOUNT_ID", DEPLOYMENT_ACCOUNT):
                removed = validation.remove_probe(s3, BUCKET, PROBE_KEY)
            after = s3.list_object_versions(Bucket=BUCKET, Prefix=PREFIX)
        assert len(before.get("Versions", [])) == 2 and len(before.get("DeleteMarkers", [])) == 1
        assert removed == validation.REMOVAL_DONE
        assert [v["Key"] for v in after.get("Versions", [])] == [PREFIX + "keep.glb"]
        assert not after.get("DeleteMarkers")


def _refuse_probe_versions(kwargs):
    """A version listing refused under the test folder only (the layout check lists the prefix itself)."""
    return DENIED if kwargs.get("Prefix", "").startswith(PREFIX + ".vams-validation/") else None


@pytest.mark.unit
class TestProbeFirstFailure:
    """The probe check names the first step that failed. The removal in the run's finally reports a failure of
    its own only for a test object that exists and could not be removed: a refused write whose cleanup listing
    is refused too (the bucket policy holds no statement for the prefix) is a refused write, not a removal."""

    def _run(self, s3, **attributes):
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, **attributes)
            answer = run()
            checks = _checks(_stored(table))
        return answer, checks, s3

    def test_a_refused_write_whose_cleanup_listing_is_refused_too_is_reported_as_the_write(self):
        """A registration brought back (its layout check lists nothing) whose bucket policy holds no statement
        for the prefix: the write and every listing are refused."""
        answer, checks, s3 = self._run(FakeS3(errors={"put_object": DENIED, "list_object_versions": DENIED,
                                                      "list_objects_v2": DENIED}),
                                       revivedFrom="static:disconnected")
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "fail",
                                            "reason": validation.PROBE_WRITE}
        assert checks["layout"]["reason"] == validation.LAYOUT_REVIVED
        assert "list_object_versions" in s3.ops() and "delete_object" not in s3.ops()
        assert PROBE_KEY not in s3.versions
        for check in ("canaryDenied", "events"):
            assert checks[check]["reason"] == validation.NOT_RUN

    def test_a_refused_write_whose_cleanup_finds_nothing_is_reported_as_the_write(self):
        _answer, checks, _s3 = self._run(FakeS3(errors={"put_object": DENIED}))
        assert checks["probeReadWrite"]["reason"] == validation.PROBE_WRITE

    def test_the_refused_write_names_the_statements_of_the_access_policy_it_needs(self):
        reason = validation.PROBE_WRITE
        assert reason.startswith("This deployment could not write a test object under the prefix")
        for name in ("VamsWriteObjects", "VamsList", "VamsKeyWrite", "Access policy in Bucket Management",
                     "vamscli bucket access-policy"):
            assert name in reason, name
        assert "delete" not in reason

    def test_the_statement_names_are_the_ones_the_access_policy_generates(self):
        sids = [statement["Sid"] for statement in generated_statements()]
        for name in ("VamsList", "VamsReadObjects", "VamsWriteObjects"):
            assert any(sid.startswith(name) for sid in sids), name
        key_row = {"bucketName": BUCKET, "baseAssetsPrefix": PREFIX, "bucketRegion": "us-east-1",
                   "bucketKmsKeyArn": KMS_KEY}
        key_sids = [statement["Sid"] for statement in bap.key_policy_statements(key_row, ACCESS_DEPLOYMENT)]
        for name in ("VamsKeyRead", "VamsKeyWrite"):
            assert any(sid.startswith(name) for sid in key_sids), name
        assert "VamsReadObjects" in validation.PROBE_READ and "VamsKeyRead" in validation.PROBE_READ
        assert "VamsList" in validation.PROBE_LIST
        assert "VamsList" in validation.PROBE_REMOVE and "VamsWriteObjects" in validation.PROBE_REMOVE

    def test_a_refused_read_after_an_accepted_write_leads_with_the_read_and_names_the_object_left(self):
        """The write was accepted, so the object exists; the cleanup cannot list it (no list statement)."""
        answer, checks, s3 = self._run(FakeS3(errors={"get_object": DENIED, "list_object_versions": _refuse_probe_versions}))
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"]["reason"].startswith(validation.PROBE_READ)
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "fail",
                                            "reason": f"{validation.PROBE_READ}. {validation.PROBE_LEFT}"}
        assert PROBE_KEY in s3.versions

    def test_a_refused_read_whose_object_is_removed_is_reported_as_the_read(self):
        _answer, checks, s3 = self._run(FakeS3(errors={"get_object": DENIED}))
        assert checks["probeReadWrite"]["reason"] == validation.PROBE_READ
        assert PROBE_KEY not in s3.versions

    def test_a_written_object_that_cannot_be_removed_after_a_refused_read_keeps_the_read_first(self):
        """The cleanup lists the object and its delete is refused: the read stays the reason, the object left
        is named after it."""
        answer, checks, s3 = self._run(FakeS3(errors={"get_object": DENIED, "delete_object": DENIED}))
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"]["reason"].startswith(validation.PROBE_READ)
        assert checks["probeReadWrite"]["reason"] == f"{validation.PROBE_READ}. {validation.PROBE_LEFT}"
        assert PROBE_KEY in s3.versions

    def test_a_written_object_that_cannot_be_removed_after_every_step_passed_is_the_removal(self):
        _answer, checks, s3 = self._run(FakeS3(errors={"delete_object": DENIED}))
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "fail",
                                            "reason": validation.PROBE_REMOVE}
        assert PROBE_KEY in s3.versions

    def test_a_written_object_whose_listing_is_refused_after_every_step_passed_is_the_removal(self):
        """list_objects_v2 is allowed (the probe's list passes) and list_object_versions is refused."""
        _answer, checks, s3 = self._run(FakeS3(errors={"list_object_versions": _refuse_probe_versions}))
        assert checks["probeReadWrite"]["reason"] == validation.PROBE_REMOVE

    def test_the_removal_reports_what_it_found(self):
        listed = FakeS3(errors={"delete_object": DENIED})
        listed.seed(PROBE_KEY)
        unlisted = FakeS3(errors={"list_object_versions": DENIED})
        unlisted.seed(PROBE_KEY)
        with patch.object(validation, "DEPLOYMENT_ACCOUNT_ID", DEPLOYMENT_ACCOUNT):
            assert validation.remove_probe(FakeS3(), BUCKET, PROBE_KEY) == validation.REMOVAL_DONE
            assert validation.remove_probe(listed, BUCKET, PROBE_KEY) == validation.REMOVAL_LEFT
            assert validation.remove_probe(unlisted, BUCKET, PROBE_KEY) == validation.REMOVAL_UNLISTED

    @pytest.mark.parametrize("written, removal, expected", [
        (False, "unlisted", "first"),
        (False, "removed", "first"),
        (False, "left", "left"),
        (True, "removed", "first"),
        (True, "unlisted", "left"),
        (True, "left", "left"),
    ])
    def test_probe_after_removal_keeps_the_first_failure_unless_an_object_is_left(self, written, removal, expected):
        first = validation._entry("probeReadWrite", "fail", validation.PROBE_READ)
        passed = validation._entry("probeReadWrite", "pass", validation.PROBE_PASS)
        removal = {"unlisted": validation.REMOVAL_UNLISTED, "removed": validation.REMOVAL_DONE,
                   "left": validation.REMOVAL_LEFT}[removal]
        after_failure = validation.probe_after_removal(first, written, removal)
        after_pass = validation.probe_after_removal(passed, written, removal)
        if expected == "first":
            assert after_failure == first and after_pass == passed
        else:
            assert after_failure["reason"] == f"{validation.PROBE_READ}. {validation.PROBE_LEFT}"
            assert after_pass == {"check": "probeReadWrite", "result": "fail", "reason": validation.PROBE_REMOVE}
            assert validation.probe_after_removal(after_failure, written, removal) == after_failure


@pytest.mark.unit
class TestCanaryAndEvents:
    def test_the_canary_role_refused_passes(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["canaryDenied"] == {"check": "canaryDenied", "result": "pass", "reason": validation.CANARY_PASS}
        assert canary.calls == [("get_object", {"Bucket": BUCKET, "Key": PROBE_KEY,
                                                "ExpectedBucketOwner": DEPLOYMENT_ACCOUNT}),
                                ("put_object", {"Bucket": BUCKET, "Key": CANARY_KEY, "Body": b"",
                                                "ExpectedBucketOwner": DEPLOYMENT_ACCOUNT})]

    def test_the_canary_role_allowed_fails(self):
        with run_world(canary=FakeCanary(allowed=True)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["canaryDenied"] == {"check": "canaryDenied", "result": "fail", "reason": validation.CANARY_FAIL}

    def test_a_canary_that_cannot_be_assumed_fails_with_a_retry_reason(self):
        def refuse(region, run_id):
            raise _client_error("AccessDenied", 403)

        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            with patch.object(validation, "_canary_s3_client", refuse):
                run()
            checks = _checks(_stored(table))
        assert checks["canaryDenied"] == {"check": "canaryDenied", "result": "fail", "reason": validation.RETRY}

    def test_the_event_recorded_by_the_ingest_passes_without_waiting_the_full_time(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["events"]["result"] == "pass" and clock.now < 90

    def test_an_event_that_does_not_arrive_fails_after_90_seconds(self):
        with run_world(record_event=False) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "failed"
        assert checks["events"] == {"check": "events", "result": "fail", "reason": validation.EVENTS_TIMEOUT}
        assert 90 <= clock.now <= 93 and set(clock.sleeps) == {validation.EVENT_POLL_SECONDS}

    def test_an_event_that_arrives_late_in_the_window_passes(self):
        s3 = FakeS3()
        with run_world(s3, record_event=False) as (run, table, s3, canary, audit, clock):
            _ready(table)
            real_sleep = clock.sleep

            def sleep_then_deliver(seconds):
                real_sleep(seconds)
                if clock.now >= 60:
                    row = table.get_item(Key={"bucketId": BUCKET_ID,
                                              "bucketName:baseAssetsPrefix": f"{BUCKET}:{PREFIX}"})["Item"]
                    table.update_item(**events.probe_update(row, "bucketName:baseAssetsPrefix", RUN_ID,
                                                            "probeCreated", {"at": "now"}))

            with patch.object(validation, "_sleep", sleep_then_deliver):
                run()
            checks = _checks(_stored(table))
        assert checks["events"]["result"] == "pass" and 60 <= clock.now < 90

    def test_eventbridge_off_fails_without_waiting(self):
        with run_world(FakeS3(notification={"TopicConfigurations": []})) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["events"]["reason"] == validation.EVENTS_OFF and clock.sleeps == []


@pytest.mark.unit
class TestResultWrite:
    def test_the_result_goes_to_every_runtime_row_of_the_location(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            table.put_item(Item=_runtime_row(bucket_id=DUPLICATE_ID, duplicateOfBucketId=BUCKET_ID))
            run()
            rows = [_stored(table), _stored(table, DUPLICATE_ID)]
        assert [row["validation"]["state"] for row in rows] == ["passed", "passed"]

    @pytest.mark.parametrize("stored_versioning", [None, True], ids=["unset", "true"])
    def test_a_run_whose_versioning_check_did_not_run_keeps_the_stored_versioning_value(self, stored_versioning):
        """A run that stops at the owner and Region check (the bucket does not exist) answers `notRun` for
        versioning: every row of the location keeps the versioning value it had, and an absent one stays absent."""
        attributes = {} if stored_versioning is None else {"isVersioningEnabled": stored_versioning}
        s3 = FakeS3(errors={"get_bucket_location": _client_error("NoSuchBucket", 404)})
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, **attributes)
            table.put_item(Item=_runtime_row(bucket_id=DUPLICATE_ID, duplicateOfBucketId=BUCKET_ID, **attributes))
            answer = run()
            rows = [_stored(table), _stored(table, DUPLICATE_ID)]
        assert answer["state"] == "failed"
        for row in rows:
            checks = _checks(row)
            assert checks["ownerAndRegion"]["reason"] == validation.OWNER_MISSING
            assert checks["versioning"] == {"check": "versioning", "result": "notRun", "reason": validation.NOT_RUN}
            assert ("isVersioningEnabled" in row) is (stored_versioning is not None)
            assert row.get("isVersioningEnabled") == stored_versioning

    def test_a_run_that_stopped_on_an_error_keeps_the_stored_versioning_value(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table, isVersioningEnabled=True)
            with patch.object(validation, "run_checks", side_effect=RuntimeError("stopped")):
                answer = run()
            stored = _stored(table)
        assert answer["state"] == "failed"
        assert [check["check"] for check in stored["validation"]["checks"]] == ["run"]
        assert stored["isVersioningEnabled"] is True

    @pytest.mark.parametrize("error, reason", [
        (DENIED, validation.VERSIONING_DENIED),
        (_client_error("SlowDown", 503), validation.RETRY),
        (_client_error("InternalError", 500), validation.RETRY),
    ], ids=["refused", "throttled", "service-error"])
    def test_a_versioning_read_that_gave_no_answer_keeps_the_stored_versioning_value(self, error, reason):
        """An active registration validated again while its bucket policy refuses the versioning read, or the read
        is throttled: the check fails, but it says nothing about versioning, so every row of the location keeps
        `true` (bucket sync reads the value on active registrations)."""
        s3 = FakeS3(errors={"get_bucket_versioning": error})
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, status="active", activatedAt="2026-12-01T00:00:00+00:00", isVersioningEnabled=True)
            table.put_item(Item=_runtime_row(bucket_id=DUPLICATE_ID, duplicateOfBucketId=BUCKET_ID, status="active",
                                             activatedAt="2026-12-01T00:00:00+00:00", isVersioningEnabled=True))
            answer = run()
            rows = [_stored(table), _stored(table, DUPLICATE_ID)]
        assert answer["state"] == "failed"
        for row in rows:
            assert _checks(row)["versioning"] == {"check": "versioning", "result": "fail", "reason": reason}
            assert row["isVersioningEnabled"] is True

    @pytest.mark.parametrize("checks, expected", [
        ([{"check": "versioning", "result": "pass", "reason": validation.VERSIONING_PASS}], True),
        ([{"check": "versioning", "result": "fail", "reason": validation.VERSIONING_OFF}], False),
        ([{"check": "versioning", "result": "fail", "reason": validation.VERSIONING_DENIED}], None),
        ([{"check": "versioning", "result": "fail", "reason": validation.RETRY}], None),
        ([{"check": "versioning", "result": "notRun", "reason": validation.NOT_RUN}], None),
        ([{"check": "run", "result": "fail", "reason": validation.RUN_ERROR}], None),
        ([], None),
    ], ids=["pass", "off", "refused", "retry", "not-run", "run-error", "no-checks"])
    def test_only_a_definite_answer_sets_the_stored_versioning_value(self, checks, expected):
        assert validation.stored_versioning_value(checks) is expected

    @pytest.mark.parametrize("settings, reason, stored_value", [
        ({"versioning": "Suspended"}, validation.VERSIONING_OFF, False),
        ({"versioning": None}, validation.VERSIONING_OFF, False),
        ({}, validation.VERSIONING_PASS, True),
    ], ids=["suspended", "never-enabled", "pass"])
    def test_control_a_versioning_check_that_answered_sets_the_stored_value(self, settings, reason, stored_value):
        with run_world(FakeS3(**settings)) as (run, table, s3, canary, audit, clock):
            _ready(table, isVersioningEnabled=not stored_value)
            run()
            stored = _stored(table)
        assert _checks(stored)["versioning"]["reason"] == reason
        assert stored["isVersioningEnabled"] is stored_value

    def test_a_run_superseded_before_it_starts_does_nothing(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table, run_id=NEWER_RUN)
            answer = run()
            stored = _stored(table)
        assert answer == {"state": "superseded"}
        assert s3.calls == [] and stored["validation"]["runId"] == NEWER_RUN
        assert stored["validation"]["state"] == "running"

    def test_a_newer_run_requested_during_the_run_keeps_its_place(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            row = _ready(table)

            def newer_run(key):
                table.update_item(Key={"bucketId": BUCKET_ID, "bucketName:baseAssetsPrefix": f"{BUCKET}:{PREFIX}"},
                                  UpdateExpression="SET validation = :v",
                                  ExpressionAttributeValues={":v": {"runId": NEWER_RUN, "state": "running"}})

            s3.on_put_original = newer_run
            answer = run()
            stored = _stored(table)
        assert answer["state"] == "superseded"
        assert stored["validation"] == {"runId": NEWER_RUN, "state": "running"}
        assert audit.call_args.kwargs["details"]["superseded"] is True
        assert PROBE_KEY not in s3.versions

    @pytest.mark.parametrize("payload", [{}, {"bucketId": "x", "runId": RUN_ID}, {"bucketId": BUCKET_ID, "runId": "1"},
                                         {"bucketId": BUCKET_ID}, "text"])
    def test_a_payload_that_names_no_registration_and_run_is_ignored(self, payload):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = validation.lambda_handler(payload, MagicMock())
            stored = _stored(table)
        assert answer == {"state": "ignored"} and s3.calls == [] and stored["validation"]["state"] == "running"

    def test_a_configuration_registration_is_never_validated(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            row = _runtime_row(source="static")
            table.put_item(Item=row)
            answer = run()
        assert answer == {"state": "ignored"} and s3.calls == []

    def test_a_passed_run_enables_the_registration(self):
        enforcer = RuleEnforcer(allow_all())
        with world(service, enforcer) as (call, doubles, _audit):
            table = doubles["s3AssetBucketsStorage"]
            table.put_item(Item=_runtime_row())
            with patch.object(validation, "buckets_table", table), \
                    patch.object(validation, "_s3_client", lambda region: FakeS3()), \
                    patch.object(validation, "_canary_s3_client", lambda region, run_id: FakeCanary()), \
                    patch.object(validation, "_web_origin", lambda: None), \
                    patch.object(validation, "vams_owned_bucket_names", lambda logger=None: ([], True)), \
                    patch.object(validation, "log_action", MagicMock()), \
                    patch.object(validation, "wait_for_probe_event", lambda members, run_id: True), \
                    patch.object(validation, "DEPLOYMENT_ACCOUNT_ID", DEPLOYMENT_ACCOUNT), \
                    patch.object(validation, "CANARY_ROLE_ARN", CANARY_ROLE):
                validation.lambda_handler({"bucketId": BUCKET_ID, "runId": RUN_ID}, MagicMock())
            status, body = call(event("PUT", f"/buckets/{BUCKET_ID}", BUCKET_ID, body={"status": "active"}))
        assert status == 200 and body["bucket"]["status"] == "active"

    def test_a_registration_enabled_before_and_holding_its_files_passes_again_and_can_be_enabled(self):
        # Registered without a layout, enabled and filled by VAMS, then disabled: a new run must pass so
        # the registration can be enabled again.
        s3 = FakeS3()
        s3.seed(PREFIX + "team-db/asset-1/model.glb")
        enforcer = RuleEnforcer(allow_all())
        with world(service, enforcer) as (call, doubles, _audit):
            table = doubles["s3AssetBucketsStorage"]
            table.put_item(Item=_runtime_row(status="disabled", activatedAt="2026-12-01T00:00:00+00:00"))
            with patch.object(validation, "buckets_table", table), \
                    patch.object(validation, "_s3_client", lambda region: s3), \
                    patch.object(validation, "_canary_s3_client", lambda region, run_id: FakeCanary()), \
                    patch.object(validation, "_web_origin", lambda: None), \
                    patch.object(validation, "vams_owned_bucket_names", lambda logger=None: ([], True)), \
                    patch.object(validation, "log_action", MagicMock()), \
                    patch.object(validation, "wait_for_probe_event", lambda members, run_id: True), \
                    patch.object(validation, "DEPLOYMENT_ACCOUNT_ID", DEPLOYMENT_ACCOUNT), \
                    patch.object(validation, "CANARY_ROLE_ARN", CANARY_ROLE):
                answer = validation.lambda_handler({"bucketId": BUCKET_ID, "runId": RUN_ID}, MagicMock())
            stored = _stored(table)
            status, body = call(event("PUT", f"/buckets/{BUCKET_ID}", BUCKET_ID, body={"status": "active"}))
        assert answer["state"] == "passed"
        assert _checks(stored)["layout"]["reason"] == validation.LAYOUT_IN_USE
        assert status == 200 and body["bucket"]["status"] == "active"


@pytest.mark.unit
class TestLocation:
    @pytest.mark.parametrize("name", OWNED + ["cdk-hnb659fds-assets-123456789012-us-east-1"])
    def test_a_bucket_vams_keeps_other_data_in_fails_and_gets_no_test_object(self, name):
        with run_world() as (run, table, s3, canary, audit, clock):
            row = _runtime_row()
            row.update({"bucketName": name, "bucketName:baseAssetsPrefix": f"{name}:{PREFIX}"})
            table.put_item(Item=row)
            run()
            checks = _checks(_stored(table))
        assert checks["location"] == {"check": "location", "result": "fail", "reason": validation.LOCATION_VAMS}
        assert "put_object" not in s3.ops()

    def test_an_overlapping_registration_stored_since_fails(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            table.put_item(Item=bucket_row(OTHER_ID, BUCKET, "projects/nested/", source="runtime", status="pending"))
            run()
            checks = _checks(_stored(table))
        assert checks["location"]["reason"] == validation.LOCATION_OVERLAP and "put_object" not in s3.ops()

    def test_an_unresolved_vams_bucket_name_fails_with_a_retry_reason(self):
        with run_world(owned_complete=False) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["location"]["reason"] == validation.RETRY


@pytest.mark.unit
class TestVamsOwnedBuckets:
    def test_the_access_log_and_web_buckets_are_among_the_names(self, monkeypatch):
        from backend.backend.common import deployTimeValues
        monkeypatch.setenv(events.ENV_ACCESS_LOGS_BUCKET_NAME, "vams-access-logs")
        web = {deployTimeValues.DeployTimeKeys.WEB_BUCKET_NAME.param_key: "vams-web",
               deployTimeValues.DeployTimeKeys.WEB_ACCESS_LOGS_BUCKET_NAME.param_key: "vams-web-access-logs"}
        with patch("common.resourceNames.get_resource_name", lambda key: f"name-{key.param_key.split('/')[-1]}"), \
                patch("common.deployTimeValues.resolve", lambda key: web[key.param_key]):
            names, complete = events.vams_owned_bucket_names()
        assert complete is True
        assert names == ["name-assetAuxiliary", "name-artefacts", "vams-access-logs", "vams-web", "vams-web-access-logs"]

    def test_a_deployment_with_no_web_app_has_no_web_bucket_and_is_complete(self, monkeypatch):
        monkeypatch.setenv(events.ENV_ACCESS_LOGS_BUCKET_NAME, "vams-access-logs")

        def unpublished(key):
            raise KeyError(key.param_key)

        with patch("common.resourceNames.get_resource_name", lambda key: "aux"), \
                patch("common.deployTimeValues.resolve", unpublished):
            names, complete = events.vams_owned_bucket_names()
        assert names == ["aux", "aux", "vams-access-logs"] and complete is True

    def test_a_failed_lookup_leaves_the_list_incomplete(self, monkeypatch):
        monkeypatch.delenv(events.ENV_ACCESS_LOGS_BUCKET_NAME, raising=False)
        with patch("common.resourceNames.get_resource_name", lambda key: "aux"), \
                patch("common.deployTimeValues.resolve", lambda key: "web"):
            assert events.vams_owned_bucket_names()[1] is False

    @pytest.mark.parametrize("name", ["vams-access-logs", "vams-web", "vams-web-access-logs"])
    def test_the_register_route_refuses_them(self, name):
        reserved = service.__dict__["_reserved_bucket_names"]
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            doubles["databaseStorage"].put_item(Item={"databaseId": "team-db"})
            with patch.object(service, "_reserved_bucket_names", reserved), \
                    patch.object(service, "vams_owned_bucket_names", lambda logger=None: (OWNED, True), create=True):
                status, body = call(event("POST", "/buckets/register", body={
                    "bucketName": name, "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
                    "defaultSyncDatabaseId": "team-db"}))
            rows = doubles["s3AssetBucketsStorage"].scan()["Items"]
        assert status == 400 and body == {"message": service.MSG_VAMS_BUCKET} and rows == []


@pytest.mark.unit
class TestRunStart:
    def _validate(self, call):
        return call(event("POST", f"/buckets/{BUCKET_ID}/validate", BUCKET_ID))

    def test_the_route_starts_the_function_asynchronously_with_the_registration_and_run(self, monkeypatch):
        client = MagicMock()
        monkeypatch.setenv(events.ENV_VALIDATION_FUNCTION_NAME, "vams-bucket-validation")
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=_idle_row())
            with patch.object(service, "request_validation", events.request_validation), \
                    patch.object(service, "lambda_client", client):
                status, body = self._validate(call)
            stored = doubles["s3AssetBucketsStorage"].scan()["Items"][0]
        invoke = client.invoke.call_args.kwargs
        assert status == 202 and stored["validation"]["state"] == "running"
        assert invoke["FunctionName"] == "vams-bucket-validation" and invoke["InvocationType"] == "Event"
        assert invoke["Payload"] == f'{{"bucketId": "{BUCKET_ID}", "runId": "{body["runId"]}"}}'.encode()
        assert audit.call_args.kwargs["details"] == {"runId": body["runId"], "started": True}

    def test_a_failed_start_marks_the_run_failed_and_is_audited(self, monkeypatch):
        client = MagicMock()
        client.invoke.side_effect = _client_error("TooManyRequestsException", 429)
        monkeypatch.setenv(events.ENV_VALIDATION_FUNCTION_NAME, "vams-bucket-validation")
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=_idle_row())
            with patch.object(service, "request_validation", events.request_validation), \
                    patch.object(service, "lambda_client", client):
                status, body = self._validate(call)
                stored = doubles["s3AssetBucketsStorage"].scan()["Items"][0]
                again, _ = self._validate(call)
        assert status == 202 and body["runId"]
        assert stored["validation"]["runId"] == body["runId"] and stored["validation"]["state"] == "failed"
        assert stored["validation"]["checks"] == [service.VALIDATION_NOT_STARTED_CHECK]
        assert stored["validation"]["finishedAt"]
        assert audit.call_args_list[0].kwargs["details"] == {"runId": body["runId"], "started": False}
        # A run that did not start does not block the next request.
        assert again == 202

    def test_an_unresolved_function_name_does_not_start_the_run(self, monkeypatch):
        client = MagicMock()
        monkeypatch.delenv(events.ENV_VALIDATION_FUNCTION_NAME, raising=False)
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=_idle_row())
            with patch.object(service, "request_validation", events.request_validation), \
                    patch.object(service, "lambda_client", client), \
                    patch.object(service, "_validation_function_name", lambda: "", create=True):
                status, _ = self._validate(call)
            stored = doubles["s3AssetBucketsStorage"].scan()["Items"][0]
        assert status == 202 and client.invoke.call_count == 0 and stored["validation"]["state"] == "failed"


CANARY_KEY = PROBE_KEY + "-canary"


@pytest.mark.unit
class TestCanaryWrite:
    """The canary role is refused a write of a second key beside the test object too (removed with it)."""

    def test_a_refused_write_passes_and_names_the_canary_key_and_the_owner(self):
        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "passed" and checks["canaryDenied"]["result"] == "pass"
        writes = [kwargs for op, kwargs in canary.calls if op == "put_object"]
        assert [(w["Key"], w["ExpectedBucketOwner"]) for w in writes] == [(CANARY_KEY, DEPLOYMENT_ACCOUNT)]

    def test_an_allowed_write_fails_and_the_canary_key_is_removed(self):
        s3 = FakeS3()
        with run_world(s3, canary=FakeCanary(write_allowed=True, bucket=s3)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "failed"
        assert checks["canaryDenied"] == {"check": "canaryDenied", "result": "fail",
                                          "reason": validation.CANARY_WRITE_FAIL}
        assert CANARY_KEY not in s3.versions and PROBE_KEY not in s3.versions
        assert checks["probeReadWrite"]["result"] == "pass"

    def test_an_allowed_read_fails_without_a_write(self):
        with run_world(canary=FakeCanary(allowed=True)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["canaryDenied"]["reason"] == validation.CANARY_FAIL
        assert [op for op, _ in canary.calls] == ["get_object"]

    def test_a_canary_key_left_behind_fails_the_probe_check(self):
        s3 = FakeS3(errors={"delete_object": lambda kw: DENIED if kw["Key"] == CANARY_KEY else None})
        with run_world(s3, canary=FakeCanary(write_allowed=True, bucket=s3)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            run()
            checks = _checks(_stored(table))
        assert checks["probeReadWrite"]["reason"] == validation.PROBE_REMOVE


@pytest.mark.unit
class TestReasonsNameNoRoute:
    """The reasons are shown to people in the web report and the CLI: none names an internal API route; a
    reason that points somewhere names the Access policy panel and the vamscli command."""

    def test_no_fixed_reason_names_an_api_route(self):
        reasons = {name: value for name, value in vars(validation).items()
                   if name.isupper() and isinstance(value, str) and " " in value}
        assert "POLICY_MISSING" in reasons and "POLICY_DENIED" in reasons
        for name, reason in reasons.items():
            for marker in ("GET /", "PUT /", "POST /", "DELETE /", "/buckets/", "{bucketId}"):
                assert marker not in reason, (name, reason)

    def test_the_bucket_policy_reasons_point_to_the_access_policy(self):
        for reason in (validation.POLICY_MISSING, validation.POLICY_DENIED):
            assert "Access policy in Bucket Management" in reason and "vamscli bucket access-policy" in reason


# The access policy as the web app and the CLI name it, and the statement name a reason gives.
POINTERS = ("apply the registration's access policy", "Access policy in Bucket Management",
            "vamscli bucket access-policy")
_NAMED_STATEMENT = re.compile(r"its (Vams[A-Za-z]+) statement")


def _named_statements(reason):
    """The statement names (Sid prefixes) a reason tells the administrator to apply."""
    return re.findall(r"\b(Vams[A-Za-z]+)\b", reason)


def _granted_by_named_statement(reason, action):
    """Whether a statement the reason names (`its <name> statement`) is generated with `action`."""
    named = _NAMED_STATEMENT.findall(reason)
    for statement in generated_statements():
        actions = statement.get("Action")
        actions = [actions] if isinstance(actions, str) else list(actions or [])
        if any(statement["Sid"].startswith(name) for name in named) and action in actions:
            return True
    return False


# A refused call of each check: (check, refused operation, the S3 action that allows it, result, its reason).
REFUSED_CALLS = [
    ("ownerAndRegion", "get_bucket_location", "s3:GetBucketLocation", "fail", "OWNER_DENIED"),
    ("versioning", "get_bucket_versioning", "s3:GetBucketVersioning", "fail", "VERSIONING_DENIED"),
    ("encryption", "get_bucket_encryption", "s3:GetEncryptionConfiguration", "fail", "ENCRYPTION_DENIED"),
    ("notPublic", "get_bucket_policy_status", "s3:GetBucketPolicyStatus", "fail", "PUBLIC_DENIED"),
    ("layout", "list_object_versions", "s3:ListBucketVersions", "fail", "LAYOUT_DENIED"),
    ("probeReadWrite", "get_object_lock_configuration", "s3:GetBucketObjectLockConfiguration", "fail",
     "PROBE_OBJECT_LOCK_DENIED"),
    ("events", "get_bucket_notification_configuration", "s3:GetBucketNotification", "fail", "EVENTS_DENIED"),
    ("cors", "get_bucket_cors", "s3:GetBucketCORS", "fail", "CORS_DENIED"),
    ("accessLogging", "get_bucket_logging", "s3:GetBucketLogging", "warn", "LOGGING_DENIED"),
    ("bucketPolicy", "get_bucket_policy", "s3:GetBucketPolicy", "warn", "POLICY_DENIED"),
]


@pytest.mark.unit
class TestARefusedCallNamesTheStatementItNeeds:
    """A check whose call the bucket policy refused says what was refused and what to do: apply the
    registration's access policy, with the statement of that policy that allows the call (#1735)."""

    def _run(self, s3, **attributes):
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table, **attributes)
            answer = run()
            checks = _checks(_stored(table))
        return answer, checks, s3

    def test_a_layout_refused_on_a_bucket_without_the_registrations_statements_names_the_list_statement(self):
        """Registered without a layout on a bucket whose policy holds the settings statement but none of the
        registration's own: the layout listing is refused, and the reason tells how to allow it."""
        refused = {op: DENIED for op in ("list_object_versions", "list_objects_v2", "put_object", "get_object",
                                         "delete_object")}
        answer, checks, s3 = self._run(FakeS3(errors=refused))
        layout = checks["layout"]
        assert answer["state"] == "failed"
        assert layout == {"check": "layout", "result": "fail", "reason": validation.LAYOUT_DENIED}
        assert layout["reason"].startswith(
            "The bucket policy does not let this deployment list object versions under the prefix; ")
        for pointer in POINTERS:
            assert pointer in layout["reason"], pointer
        assert _NAMED_STATEMENT.findall(layout["reason"]) == ["VamsList"]
        assert _granted_by_named_statement(layout["reason"], "s3:ListBucketVersions")
        # [control] Nothing is written, and the checks after it are not run.
        assert "put_object" not in s3.ops()
        for later in ("probeReadWrite", "canaryDenied", "events"):
            assert checks[later]["reason"] == validation.NOT_RUN, later

    @pytest.mark.parametrize("check, operation, action, result, reason_name", REFUSED_CALLS,
                             ids=[case[0] for case in REFUSED_CALLS])
    def test_each_refused_call_names_the_statement_that_allows_it(self, check, operation, action, result,
                                                                  reason_name):
        _answer, checks, _s3 = self._run(FakeS3(errors={operation: DENIED}))
        reason = getattr(validation, reason_name)
        assert checks[check] == {"check": check, "result": result, "reason": reason}
        for pointer in POINTERS:
            assert pointer in reason, (reason_name, pointer)
        assert _NAMED_STATEMENT.findall(reason), reason_name
        assert _granted_by_named_statement(reason, action), (reason_name, action)

    @pytest.mark.parametrize("reason_name, refusal", [
        ("OWNER_DENIED", "The bucket does not belong to this account, or its bucket policy does not let this "
                         "deployment read the bucket's Region"),
        ("VERSIONING_DENIED", "The bucket policy does not let this deployment read the versioning setting"),
        ("ENCRYPTION_DENIED", "The bucket policy does not let this deployment read the encryption setting"),
        ("PUBLIC_DENIED", "The bucket policy does not let this deployment read the policy status"),
        ("LAYOUT_DENIED", "The bucket policy does not let this deployment list object versions under the prefix"),
        ("EVENTS_DENIED", "The bucket policy does not let this deployment read the notification setting"),
        ("CORS_DENIED", "The bucket policy does not let this deployment read the CORS rules"),
        ("PROBE_OBJECT_LOCK_DENIED", "The bucket policy does not let this deployment read the Object Lock "
                                     "configuration"),
    ])
    def test_control_each_reason_still_opens_with_what_was_refused(self, reason_name, refusal):
        reason = getattr(validation, reason_name)
        assert reason.startswith(refusal), reason_name
        assert "try again" not in reason

    def test_every_refusal_reason_of_the_module_points_to_the_access_policy(self):
        """A reason named *_DENIED is a call the bucket policy refused; each carries the guidance."""
        names = sorted(name for name in vars(validation) if name.endswith("_DENIED")
                       and isinstance(getattr(validation, name), str))
        assert names == sorted(case[4] for case in REFUSED_CALLS)
        for name in names:
            reason = getattr(validation, name)
            assert all(pointer in reason for pointer in POINTERS), name
            assert set(_named_statements(reason)) <= {"VamsList", "VamsValidationInspect"}, name

    def test_the_settings_statement_is_one_the_access_policy_generates_for_the_validation_role(self):
        inspect = [statement for statement in generated_statements()
                   if statement["Sid"].startswith("VamsValidationInspect")]
        assert len(inspect) == 1
        assert inspect[0]["Condition"]["StringEquals"]["aws:PrincipalArn"] == ACCESS_DEPLOYMENT.validation_role_arn

    @pytest.mark.parametrize("operation, check", [("get_bucket_logging", "accessLogging"),
                                                  ("get_bucket_policy", "bucketPolicy")])
    @pytest.mark.parametrize("error", [_client_error("SlowDown", 503), _client_error("InternalError", 500)],
                             ids=["throttled", "service-error"])
    def test_an_advisory_read_that_failed_for_another_reason_says_try_again(self, operation, check, error):
        """Only a refusal is answered with the access policy; a throttled or failed read is retried, as every
        other check's is. Still a warning, so the run passes."""
        answer, checks, _s3 = self._run(FakeS3(errors={operation: error}))
        assert answer["state"] == "passed"
        assert checks[check] == {"check": check, "result": "warn", "reason": validation.RETRY}

    def test_control_a_throttled_settings_read_says_try_again(self):
        _answer, checks, _s3 = self._run(FakeS3(errors={"get_bucket_versioning": _client_error("SlowDown", 503)}))
        assert checks["versioning"] == {"check": "versioning", "result": "fail", "reason": validation.RETRY}

    def test_a_test_object_that_cannot_be_removed_points_to_the_access_policy(self):
        _answer, checks, _s3 = self._run(FakeS3(errors={"delete_object": DENIED}))
        reason = checks["probeReadWrite"]["reason"]
        assert reason == validation.PROBE_REMOVE
        assert reason.startswith("The test object could not be removed; ")
        for pointer in POINTERS:
            assert pointer in reason, pointer
        assert _named_statements(reason) == ["VamsList", "VamsWriteObjects"]
        assert "list and delete object versions under the prefix" in reason

    def test_control_the_write_read_and_list_reasons_keep_their_text(self):
        assert validation.PROBE_WRITE == (
            "This deployment could not write a test object under the prefix; apply the registration's access "
            "policy (Access policy in Bucket Management, or vamscli bucket access-policy): its VamsWriteObjects "
            "and VamsList statements in the bucket policy and, when the bucket's default encryption is a customer "
            "managed key, its VamsKeyWrite statement in that key's policy (the access policy has it when the "
            "registration names the key)")
        assert validation.PROBE_READ == (
            "This deployment could not read the test object back; apply the registration's access policy "
            "(Access policy in Bucket Management, or vamscli bucket access-policy): its VamsReadObjects statement "
            "in the bucket policy and, when the bucket's default encryption is a customer managed key, its "
            "VamsKeyRead statement in that key's policy (the access policy has it when the registration names "
            "the key)")
        assert validation.PROBE_LIST == (
            "This deployment could not list the test object under the prefix; apply the registration's access "
            "policy (Access policy in Bucket Management, or vamscli bucket access-policy): its VamsList statement "
            "in the bucket policy")


@pytest.mark.unit
class TestBucketPolicyAdvisory:
    """Check 12: a warning when the bucket policy does not hold the generated statements, never a failure."""

    def _run(self, **settings):
        with run_world(FakeS3(**settings)) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        return answer, checks["bucketPolicy"], s3

    def test_a_policy_holding_the_statements_and_more_passes(self):
        owner = {"Sid": "OwnersOwn", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{DEPLOYMENT_ACCOUNT}:root"},
                 "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{BUCKET}/other/*"}
        answer, check, s3 = self._run(policy=generated_policy_text([owner]))
        assert answer["state"] == "passed" and check["result"] == "pass" and check["reason"] == validation.POLICY_PASS
        calls = [kwargs for op, kwargs in s3.calls if op == "get_bucket_policy"]
        assert calls == [{"Bucket": BUCKET, "ExpectedBucketOwner": DEPLOYMENT_ACCOUNT}]

    def test_a_policy_missing_a_statement_warns_without_failing_the_run(self):
        statements = [st for st in generated_statements() if not st["Sid"].startswith("VamsWriteObjects")]
        answer, check, _s3 = self._run(policy=json.dumps({"Statement": statements}))
        assert answer["state"] == "passed"
        assert (check["result"], check["reason"]) == ("warn", validation.POLICY_MISSING)

    def test_no_policy_and_a_refused_read_warn(self):
        assert self._run(policy=None)[1]["reason"] == validation.POLICY_MISSING
        answer, check, _s3 = self._run(errors={"get_bucket_policy": DENIED})
        assert answer["state"] == "passed" and (check["result"], check["reason"]) == ("warn", validation.POLICY_DENIED)

    def test_unknown_deployment_values_warn(self):
        def refuse():
            raise validation.AccessPolicyError("the access policy context is missing")

        with run_world() as (run, table, s3, canary, audit, clock):
            _ready(table)
            with patch.object(validation, "_access_policy_deployment", refuse):
                answer = run()
            check = _checks(_stored(table))["bucketPolicy"]
        assert answer["state"] == "passed" and (check["result"], check["reason"]) == ("warn", validation.POLICY_UNKNOWN)
        assert "get_bucket_policy" not in s3.ops()

    def test_the_reason_never_carries_the_policy(self):
        _answer, check, _s3 = self._run(policy=json.dumps({"Statement": [{"Sid": "SecretSid", "Effect": "Deny"}]}))
        assert "SecretSid" not in json.dumps(check)


@pytest.mark.unit
class TestNotRunIsNotAFailure:
    """A check that did not run because an earlier check failed answers `notRun` with the NOT_RUN reason; only
    `fail` counts as a failure (the run's state, `failedChecks` in the audit record)."""

    def test_a_refused_write_leaves_the_checks_that_need_the_test_object_not_run(self):
        with run_world(FakeS3(errors={"put_object": DENIED})) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"]["result"] == "fail"
        for check in ("canaryDenied", "events"):
            assert checks[check] == {"check": check, "result": "notRun", "reason": validation.NOT_RUN}
        assert [c["check"] for c in checks.values() if c["result"] == "fail"] == ["probeReadWrite"]
        assert audit.call_args.kwargs["details"]["failedChecks"] == ["probeReadWrite"]

    def test_a_failed_layout_leaves_the_test_object_not_run(self):
        s3 = FakeS3()
        s3.seed(PREFIX + "asset-1/model.glb")
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        assert answer["state"] == "failed" and checks["layout"]["result"] == "fail"
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "notRun",
                                            "reason": validation.NOT_RUN}
        assert "put_object" not in s3.ops()
        assert audit.call_args.kwargs["details"]["failedChecks"] == ["layout"]

    def test_not_run_is_never_written_without_a_failure_before_it(self):
        """The run's outcome does not change: every notRun follows a fail."""
        for settings in ({}, {"errors": {"put_object": DENIED}}, {"location": "eu-west-1"}):
            with run_world(FakeS3(**settings)) as (run, table, s3, canary, audit, clock):
                _ready(table)
                answer = run()
                checks = list(_checks(_stored(table)).values())
            if any(c["result"] == "notRun" for c in checks):
                assert answer["state"] == "failed"
                first_not_run = next(i for i, c in enumerate(checks) if c["result"] == "notRun")
                assert any(c["result"] == "fail" for c in checks[:first_not_run]) or \
                    checks[0]["result"] == "fail"
            assert {c["result"] for c in checks} <= {"pass", "fail", "warn", "notRun"}


def _kms_default(key_id=None, algorithm="aws:kms"):
    default = {"SSEAlgorithm": algorithm}
    if key_id is not None:
        default["KMSMasterKeyID"] = key_id
    return [{"ApplyServerSideEncryptionByDefault": default}]


@pytest.mark.unit
class TestACustomerManagedKeyTheRegistrationDoesNotName:
    KEY_ID = KMS_KEY_ID

    def _encryption(self, encryption, **attributes):
        with run_world(FakeS3(encryption=encryption)) as (run, table, s3, canary, audit, clock):
            _ready(table, **attributes)
            answer = run()
            checks = _checks(_stored(table))
        return answer, checks["encryption"]

    @pytest.mark.parametrize("configured", [KMS_KEY, KMS_KEY_ID, f"key/{KMS_KEY_ID}"])
    @pytest.mark.parametrize("algorithm", ["aws:kms", "aws:kms:dsse"])
    def test_fails_encryption_and_names_the_key_id_only(self, configured, algorithm):
        answer, check = self._encryption(_kms_default(configured, algorithm))
        assert answer["state"] == "failed"
        assert check == {"check": "encryption", "result": "fail",
                         "reason": validation.ENCRYPTION_UNNAMED_KEY.format(key=self.KEY_ID)}
        assert DEPLOYMENT_ACCOUNT not in check["reason"] and "arn:" not in check["reason"]
        assert check["reason"] == (
            f"The bucket encrypts with KMS key {self.KEY_ID}. Add it as the registration's KMS key (Edit settings) "
            "so the access policy includes the key-policy statements.")

    def test_an_alias_is_named_without_its_arn(self):
        _answer, check = self._encryption(_kms_default(f"arn:aws:kms:us-east-1:{DEPLOYMENT_ACCOUNT}:alias/team"))
        assert check["reason"] == validation.ENCRYPTION_UNNAMED_KEY.format(key="alias/team")

    def test_a_key_text_that_is_not_a_key_id_is_not_shown(self):
        _answer, check = self._encryption(_kms_default("key with spaces <b>"))
        assert check["reason"] == validation.ENCRYPTION_UNNAMED_KEY.format(key="(not shown)")

    @pytest.mark.parametrize("encryption", [
        _kms_default(None), _kms_default("alias/aws/s3"),
        _kms_default(f"arn:aws:kms:us-east-1:{DEPLOYMENT_ACCOUNT}:alias/aws/s3"),
        [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]])
    def test_the_aws_managed_key_and_sse_s3_pass(self, encryption):
        _answer, check = self._encryption(encryption)
        assert check == {"check": "encryption", "result": "pass", "reason": validation.ENCRYPTION_PASS}

    def test_the_named_key_passes_as_before(self):
        _answer, check = self._encryption(_kms_default(KMS_KEY), bucketKmsKeyArn=KMS_KEY)
        assert check["result"] == "pass"


@pytest.mark.unit
class TestObjectLockDefaultRetention:
    LOCKED = {"ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 1}}}

    def _run(self, s3):
        with run_world(s3) as (run, table, s3, canary, audit, clock):
            _ready(table)
            answer = run()
            checks = _checks(_stored(table))
        return answer, checks, s3

    @pytest.mark.parametrize("mode", ["GOVERNANCE", "COMPLIANCE"])
    def test_a_default_retention_fails_the_probe_and_writes_nothing(self, mode):
        lock = {"ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": mode, "Years": 1}}}
        answer, checks, s3 = self._run(FakeS3(object_lock=lock))
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "fail",
                                            "reason": validation.PROBE_OBJECT_LOCK}
        assert validation.PROBE_OBJECT_LOCK == ("Object Lock default retention is on; VAMS cannot remove its test "
                                                "object, so this bucket cannot be validated")
        assert not {"put_object", "delete_object"} & set(s3.ops())
        assert checks["canaryDenied"]["result"] == checks["events"]["result"] == "notRun"
        # The read names the bucket owner, as every call does.
        [(_op, kwargs)] = [c for c in s3.calls if c[0] == "get_object_lock_configuration"]
        assert kwargs == {"Bucket": BUCKET, "ExpectedBucketOwner": DEPLOYMENT_ACCOUNT}

    @pytest.mark.parametrize("object_lock", [
        {"ObjectLockEnabled": "Enabled"},
        {"ObjectLockEnabled": "Enabled", "Rule": {}},
        None,
    ], ids=["enabled-without-a-rule", "enabled-with-an-empty-rule", "no-configuration"])
    def test_a_read_without_a_default_retention_or_no_configuration_lets_the_probe_write(self, object_lock):
        answer, checks, s3 = self._run(FakeS3(object_lock=object_lock))
        assert answer["state"] == "passed"
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "pass", "reason": validation.PROBE_PASS}
        assert "put_object" in s3.ops()
        # [control] The read comes before the write.
        assert s3.ops().index("get_object_lock_configuration") < s3.ops().index("put_object")

    def _assert_nothing_written(self, answer, checks, s3, reason):
        assert answer["state"] == "failed"
        assert checks["probeReadWrite"] == {"check": "probeReadWrite", "result": "fail", "reason": reason}
        assert not {"put_object", "delete_object"} & set(s3.ops())
        assert not any(".vams-validation/" in key for key in s3.versions)
        assert checks["canaryDenied"]["result"] == checks["events"]["result"] == "notRun"

    @pytest.mark.parametrize("object_lock", [None, LOCKED], ids=["no-configuration", "default-retention"])
    def test_a_refused_read_writes_nothing_and_names_the_inspect_statement(self, object_lock):
        """A bucket policy that refuses s3:GetBucketObjectLockConfiguration (one applied from an access policy
        made before the action was added, or merged without it) fails closed: no test object, whatever the
        bucket's configuration, and the reason says which statement to apply again."""
        answer, checks, s3 = self._run(FakeS3(object_lock=object_lock,
                                              errors={"get_object_lock_configuration": DENIED}))
        self._assert_nothing_written(answer, checks, s3, validation.PROBE_OBJECT_LOCK_DENIED)

    @pytest.mark.parametrize("error", [_client_error("SlowDown", 503), _client_error("InternalError", 500),
                                       _client_error("ServiceUnavailable", 503)],
                             ids=["throttled", "service-error", "unavailable"])
    def test_a_throttled_or_failed_read_writes_nothing_and_says_to_run_again(self, error):
        answer, checks, s3 = self._run(FakeS3(object_lock=self.LOCKED,
                                              errors={"get_object_lock_configuration": error}))
        self._assert_nothing_written(answer, checks, s3, validation.PROBE_OBJECT_LOCK_RETRY)

    def test_a_refused_read_on_a_locked_bucket_leaves_no_test_object(self):
        """The live case: default retention on, the read refused, and Amazon S3 refusing a versioned delete of a
        retained version (the validation role has no s3:BypassGovernanceRetention). Before, the run wrote its
        test object, could not remove it and failed on the list and write statements."""
        s3 = FakeS3(object_lock=self.LOCKED,
                    errors={"get_object_lock_configuration": DENIED,
                            "delete_object": lambda kw: DENIED if kw.get("VersionId") else None})
        answer, checks, s3 = self._run(s3)
        self._assert_nothing_written(answer, checks, s3, validation.PROBE_OBJECT_LOCK_DENIED)
        assert checks["probeReadWrite"]["reason"] not in (validation.PROBE_REMOVE, validation.PROBE_OBJECT_LOCK)

    def test_the_two_reasons_say_what_to_do(self):
        denied = validation.PROBE_OBJECT_LOCK_DENIED
        assert denied.startswith("The bucket policy does not let this deployment read the Object Lock "
                                 "configuration, so no test object was written; ")
        assert "s3:GetBucketObjectLockConfiguration" in denied and "access policy" in denied and " again" in denied
        assert _named_statements(denied) == ["VamsValidationInspect"]
        assert validation.PROBE_OBJECT_LOCK_RETRY == ("The bucket's Object Lock configuration could not be read, "
                                                      "so no test object was written; run the validation again")

    def test_the_read_is_allowed_by_the_inspect_statement(self):
        assert "s3:GetBucketObjectLockConfiguration" in bap.VALIDATION_INSPECT_ACTIONS
        inspect = [st for st in generated_statements() if st["Sid"].startswith("VamsValidationInspect")]
        assert inspect and all("s3:GetBucketObjectLockConfiguration" in st["Action"] for st in inspect)
