# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ROS 2 job function: the core jobs service's calls (authorize, launch, reconcile, cancel) and the two add-on
routes (outputs, promote): authorization order, request validation, the kind and cap gates, the job request the batch
job receives, read-time reconcile, cancel and promote. Tables and the auxiliary bucket are moto; the asset bucket and
Batch are fakes. A launch and a cancel are driven through the internal call the core jobs service sends."""

import json
import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.common.jobs.store import new_job_id
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogRos2Jobs as jobs
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as st
from backend.backend.models.addon import assetDataCatalogRos2 as models

pytestmark = pytest.mark.unit

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
D, A, BUCKET, AUX = "db1", "a1", "vams-assets", "vams-aux"
CLAIMS = {"tokens": ["u1"], "roles": ["r"], "username": "u1"}
CAP = "dataCatalogued"
BAG = "/bags/run_0.mcap"
ENV = {
    "ASSET_AUXILIARY_BUCKET_NAME": AUX,
    "ASSET_DATA_CATALOG_ROS2_JOB_QUEUE_ARN": "arn:aws:batch:us-east-1:111111111111:job-queue/q",
    "ASSET_DATA_CATALOG_ROS2_JOB_DEFINITION_ARN": "arn:aws:batch:us-east-1:111111111111:job-definition/d",
    "ASSET_DATA_CATALOG_ROS2_JOB_TAGS": json.dumps({"vams:pipeline": "assetDataCatalog", "vams:stackname": "s"}),
    "CATALOG_ROS2_ENABLED_KINDS": "camera,conversion",
    "CATALOG_ROS2_CAMERA_MAX_FRAMES": "100",
    "CATALOG_ROS2_CAMERA_MAX_PIXELS": "1000000",
    "CATALOG_ROS2_CAMERA_MAX_BYTES": "1000000",
    "CATALOG_ROS2_CAMERA_MAX_SECONDS": "600",
    "CATALOG_ROS2_CONVERSION_MAX_BYTES": "1000000",
    "CATALOG_ROS2_CONVERSION_MAX_SECONDS": "600",
}
BASE = f"/addon/data-catalog/database/{D}/assets/{A}/jobs"
# A well-formed framework job id that names no job.
NO_JOB = "0" * 26


def _event(method, path, parameters, body=None, query=None):
    return {"version": "2.0", "rawPath": path, "pathParameters": parameters, "queryStringParameters": query,
            "body": None if body is None else json.dumps(body),
            "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}


def start_event(body):
    """A start as the core jobs service sends it: a launch call (the framework validated the params and decided
    Tier 2 before it)."""
    return {"_call": "launch", "body": body}


def job_event(method, job_id, query=None):
    if method == "DELETE":
        return {"_call": "cancel", "jobId": job_id}
    return _event("GET", f"{BASE}/{job_id}/outputs", {"databaseId": D, "assetId": A, "jobId": job_id}, query=query)


def promote_event(job_id, body=None, query=None):
    return _event("POST", f"{BASE}/{job_id}/promote", {"databaseId": D, "assetId": A, "jobId": job_id},
                  body if body is not None else {}, query=query)


def internal(op, **fields):
    return jobs.lambda_handler({"jobKindCall": {"op": op, **fields}}, None)


def _job_row(job_id):
    return jobs.catalog_state_table.get_item(Key=jobs._job_key(D, A, job_id)).get("Item")


def _as_response(status, body):
    return {"statusCode": status, "body": json.dumps(body)}


def _run_call(event):
    """A launch or a cancel call, answered like the old routes so the assertions read the same."""
    if event["_call"] == "launch":
        body = dict(event["body"])
        kind = body.pop("kind", None)
        job_id = new_job_id()
        user = jobs.request_to_claims({})["tokens"][0]
        answer = internal("launch", kind=kind, jobId=job_id, ownerUserId=user,
                          params={"databaseId": D, "assetId": A, **body})
        if answer.get("backendRef"):
            assert answer["backendRef"]["type"] == "batch"
            return _as_response(202, jobs._public(_job_row(job_id)))
        return _as_response(answer["status"], {k: answer[k] for k in ("message", "code") if k in answer})
    answer = internal("cancel", databaseId=D, assetId=A, jobId=event["jobId"])
    if answer["outcome"] == "cancelled":
        return _as_response(200, jobs._public(_job_row(event["jobId"])))
    return _as_response(409, {"message": "The job has already ended."})


def _body(response):
    return json.loads(response["body"])


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "raw text naming vams-assets"}}, "Op")


def _access_denied(operation):
    """The error S3 returns to a role that lacks a permission: code AccessDenied, HTTP 403."""
    return ClientError({"Error": {"Code": "AccessDenied", "Message": "Access Denied"},
                        "ResponseMetadata": {"HTTPStatusCode": 403}}, operation)


class FakeEnforcer:
    def __init__(self):
        self.tier1, self.tier2 = True, True
        self.denied_actions = set()
        self.calls = []

    def enforceAPI(self, event):
        return self.tier1

    def enforce(self, obj, act):
        self.calls.append((obj.get("assetId"), act))
        return self.tier2 and act not in self.denied_actions


class FakeS3:
    """The asset bucket: current objects with one version id each, head, list, copy."""

    def __init__(self):
        self.objects = {}
        self.copies = []

    def put(self, key, data=b"x", version="v1", content_type="application/octet-stream"):
        self.objects[key] = {"data": data, "version": version, "type": content_type, "metadata": {}}

    def head_object(self, Bucket, Key, VersionId=None):
        entry = self.objects.get(Key)
        if entry is None or (VersionId and VersionId != entry["version"]):
            raise _client_error("404")
        return {"VersionId": entry["version"], "ContentLength": len(entry["data"]), "ContentType": entry["type"]}

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, **_):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))[:MaxKeys]
        return {"Contents": [{"Key": k} for k in keys]}

    def copy_object(self, **kwargs):
        # The deployed launcher role holds no object-tagging permission. CopyObject's default TaggingDirective
        # (COPY) reads the source's tags and writes them to the target, so S3 refuses it with AccessDenied; only
        # TaggingDirective REPLACE with no tag set needs no tagging permission (round 4 D3).
        if kwargs.get("TaggingDirective") != "REPLACE" or "Tagging" in kwargs:
            raise _access_denied("CopyObject")
        self.copies.append(kwargs)
        source = self.objects[kwargs["CopySource"]["Key"]]
        self.objects[kwargs["Key"]] = {"data": source["data"], "version": "v9", "type": kwargs["ContentType"],
                                       "metadata": kwargs["Metadata"]}
        return {}


class FakeBatch:
    def __init__(self):
        self.submitted, self.terminated = [], []
        self.status = {}
        self.fail_submit = False

    def submit_job(self, **kwargs):
        if self.fail_submit:
            raise _client_error("ClientException")
        self.submitted.append(kwargs)
        job_id = f"batch-{len(self.submitted)}"
        self.status[job_id] = "RUNNABLE"
        return {"jobId": job_id}

    def describe_jobs(self, jobs):
        return {"jobs": [{"jobId": j, "status": self.status[j], "statusReason": "x"} for j in jobs if j in self.status]}

    def terminate_job(self, jobId, reason):
        self.terminated.append(jobId)
        self.status[jobId] = "FAILED"


class World:
    def __init__(self):
        ddb = boto3.resource("dynamodb", region_name=REGION)
        self.ddb = ddb
        self.assets = ddb.create_table(
            TableName="t-assets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}])
        self.buckets = ddb.create_table(
            TableName="t-buckets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                       {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "bucketId", "AttributeType": "S"},
                                  {"AttributeName": "bucketName:baseAssetsPrefix", "AttributeType": "S"}])
        self.catalog = ddb.create_table(
            TableName="t-catalog", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                       {"AttributeName": "recordKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId:assetId", "AttributeType": "S"},
                                  {"AttributeName": "recordKey", "AttributeType": "S"}])
        self.buckets.put_item(Item={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/",
                                    "bucketName": BUCKET, "baseAssetsPrefix": "/"})
        self.aux = boto3.client("s3", region_name=REGION)
        self.aux.create_bucket(Bucket=AUX)
        self.enforcer = FakeEnforcer()
        self.s3 = FakeS3()
        self.s3.put(f"{A}/bags/run_0.mcap", b"bag", "v1")
        self.s3.put(f"{A}/bags/run_1.mcap", b"bag1", "v2")
        self.batch = FakeBatch()
        self.nested_holder = lambda key: None

    def asset(self, caps=(CAP,), **fields):
        row = {"databaseId": D, "assetId": A, "assetCapabilities": list(caps), "bucketId": "b1",
               "assetLocation": {"Key": f"{A}/"}, **fields}
        self.assets.put_item(Item=row)
        return row

    def row(self, job_id):
        return self.catalog.get_item(Key=st.catalog_state_key(D, A, "ROS2JOB#" + job_id)).get("Item")

    def finish(self, job_id, status="succeeded", outputs=None, reason="", batch_status="SUCCEEDED"):
        row = self.row(job_id)
        prefix = row["outputPrefix"]
        outputs = outputs if outputs is not None else ["cam-0011aabb/frame_1.png", "cam-0011aabb/thumbnail.png"]
        for name in outputs:
            self.s3.put(prefix + name, b"png", "v1", "image/png")
        result = {"status": status, "reason": reason, "kind": row["kind"], "run": job_id,
                  "outputs": [{"key": prefix + name, "bytes": 3} for name in outputs], "stats": {"framesWritten": 1}}
        self.aux.put_object(Bucket=AUX, Key=row["resultKey"], Body=json.dumps(result).encode())
        self.batch.status[row["batchJobId"]] = batch_status


@pytest.fixture
def world(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        w = World()
        nested = MagicMock()
        nested.holder.side_effect = lambda key: w.nested_holder(key)
        with patch.object(jobs, "asset_table", w.assets), patch.object(jobs, "buckets_table", w.buckets), \
                patch.object(jobs, "catalog_state_table", w.catalog), patch.object(jobs, "_ASSET_TABLE_NAME", "t-assets"), \
                patch.object(jobs, "batch_client", w.batch), patch.object(jobs, "aux_s3", w.aux), \
                patch.object(jobs, "s3_client_for_bucket", lambda details: w.s3), \
                patch.object(jobs, "request_to_claims", return_value=CLAIMS), \
                patch.object(jobs, "CasbinEnforcer", side_effect=lambda claims: w.enforcer), \
                patch.object(scope, "CasbinEnforcer", side_effect=lambda claims: w.enforcer), \
                patch.object(jobs, "nested_locations_of_asset", return_value=nested), \
                patch.object(jobs, "validateUnallowedFileExtensionAndContentType", _real_extension_check()), \
                patch.object(jobs, "log_action") as audit:
            w.audit = audit
            yield w


def _real_extension_check():
    """The real blocked-extension check (the suite's ``common.s3`` is a stub)."""
    from backend.backend.common import s3 as real_s3
    return real_s3.validateUnallowedFileExtensionAndContentType


def run(event):
    if "_call" in event:
        return _run_call(event)
    return jobs.lambda_handler(event, None)


def started(world, body=None):
    response = run(start_event(body or {"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 202, response["body"]
    return _body(response)


# --------------------------------------------------------------------------------------------------------------
# Authorization
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("event", [job_event("GET", NO_JOB), promote_event(NO_JOB)])
def test_tier1_denied_is_the_generic_403_before_anything_else(world, event):
    world.enforcer.tier1 = False
    world.asset()
    assert run(event)["statusCode"] == 403
    assert world.enforcer.calls == [] and world.batch.submitted == []


@pytest.mark.parametrize("event,action", [(job_event("GET", NO_JOB), "GET"), (promote_event(NO_JOB), "POST")])
def test_tier2_decides_on_the_asset_with_get_for_reads_and_post_for_writes(world, event, action):
    world.asset()
    run(event)
    assert world.enforcer.calls[0] == (A, action)


@pytest.mark.parametrize("asset_exists", [True, False])
def test_tier2_denied_answers_403_whether_or_not_the_asset_exists(world, asset_exists):
    if asset_exists:
        world.asset()
    world.enforcer.tier2 = False
    for event in (job_event("GET", NO_JOB), promote_event(NO_JOB)):
        assert run(event)["statusCode"] == 403
    assert world.batch.submitted == []


def test_missing_and_archived_assets_answer_404_and_no_capability_400(world):
    assert run(job_event("GET", NO_JOB))["statusCode"] == 404
    world.asset(status="archived")
    assert run(job_event("GET", NO_JOB))["statusCode"] == 404
    assert run(start_event({"kind": "camera", "relativeFileKey": BAG}))["statusCode"] == 404
    world.asset(caps=())
    response = run(start_event({"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 400 and _body(response)["code"] == "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"


def test_a_job_of_another_asset_is_not_found(world):
    world.asset()
    job = started(world)
    other = _event("GET", f"/addon/data-catalog/database/{D}/assets/a2/jobs/{job['jobId']}/outputs",
                   {"databaseId": D, "assetId": "a2", "jobId": job["jobId"]})
    world.assets.put_item(Item={"databaseId": D, "assetId": "a2", "assetCapabilities": [CAP], "bucketId": "b1",
                                "assetLocation": {"Key": "a2/"}})
    assert run(other)["statusCode"] == 404


@pytest.mark.parametrize("job_id", ["../x", "0" * 25, "U" * 26, "0" * 27, "0" * 32, ""])
def test_a_malformed_job_id_is_not_found(world, job_id):
    world.asset()
    assert run(job_event("GET", job_id))["statusCode"] == 404


# --------------------------------------------------------------------------------------------------------------
# Start
# --------------------------------------------------------------------------------------------------------------

def test_a_start_writes_the_job_request_submits_one_job_and_records_it(world):
    world.asset()
    job = started(world, {"kind": "camera", "relativeFileKey": BAG, "caps": {"maxFramesPerRun": 10},
                          "params": {"topics": ["/cam"]}})
    assert job["state"] == "submitted" and job["versionId"] == "v1" and job["createdBy"] == "u1"
    assert set(job) >= {"jobId", "kind", "relativeFileKey", "createdAt"} and "outputPrefix" not in job
    submitted = world.batch.submitted[0]
    assert submitted["jobQueue"].endswith("job-queue/q") and submitted["jobDefinition"].endswith("job-definition/d")
    assert submitted["tags"] == {"vams:pipeline": "assetDataCatalog", "vams:stackname": "s"}
    env = {e["name"]: e["value"] for e in submitted["containerOverrides"]["environment"]}
    request_key = env["CATALOG_ROS2_JOB_S3_URI"].split(AUX + "/", 1)[1]
    assert env["CATALOG_RESULT_S3_URI"].startswith(f"s3://{AUX}/pipelines/")
    request = json.loads(world.aux.get_object(Bucket=AUX, Key=request_key)["Body"].read())
    assert request == {"kind": "camera", "run": job["jobId"], "databaseId": D, "assetId": A,
                       "source": {"bucket": BUCKET, "key": f"{A}/bags/run_0.mcap", "versionId": "v1"},
                       "outputBucket": BUCKET, "outputPrefix": f"{A}/.vams-catalog/ros2/{job['jobId']}/",
                       "caps": {"maxFramesPerRun": 10}, "params": {"topics": ["/cam"]}}
    assert world.row(job["jobId"])["batchJobId"] == "batch-1"
    assert submitted["jobName"] == f"vams-ros2-camera-{job['jobId'][-12:]}"
    world.audit.assert_not_called()


def test_a_kind_that_is_off_is_refused_before_any_write(world):
    world.asset()
    response = run(start_event({"kind": "pointCloud", "relativeFileKey": BAG}))
    assert response["statusCode"] == 400 and _body(response)["code"] == "ROS2_KIND_NOT_ENABLED"
    assert world.batch.submitted == [] and world.aux.list_objects_v2(Bucket=AUX).get("KeyCount", 0) == 0


@pytest.mark.parametrize("body", [
    {"kind": "camera", "relativeFileKey": BAG, "caps": {"maxFramesPerRun": 101}},
    {"kind": "camera", "relativeFileKey": BAG, "caps": {"maxPointsPerCloud": 1}},
    {"kind": "camera", "relativeFileKey": BAG, "caps": {"maxFramesPerRun": 0}},
    {"kind": "camera", "relativeFileKey": BAG, "caps": {"maxFramesPerRun": True}},
    {"kind": "camera", "relativeFileKey": BAG, "params": {"topics": []}},
    {"kind": "camera", "relativeFileKey": BAG, "params": {"other": 1}},
    {"kind": "camera", "relativeFileKey": "/bags/notes.txt"},
    {"kind": "camera", "relativeFileKey": "bags/run_0.mcap"},
    {"kind": "camera", "relativeFileKey": "/bags//run_0.mcap"},
    {"kind": "camera", "relativeFileKey": "/../a2/bags/run_0.mcap"},
    {"kind": "camera", "relativeFileKey": "/.vams-catalog/ros2/x/a.mcap"},
    {"kind": "camera", "relativeFileKey": BAG, "versionId": "../x"},
    {"kind": "shell", "relativeFileKey": BAG},
    {"kind": "camera", "relativeFileKey": BAG, "extra": 1},
    {"kind": "conversion", "relativeFileKey": BAG},
    {"kind": "conversion", "relativeFileKey": BAG, "params": {"operation": "merge"}},
    {"kind": "conversion", "relativeFileKey": BAG, "params": {"operation": "convert", "topics": ["/a"]}},
    {"kind": "conversion", "relativeFileKey": BAG, "params": {"operation": "split", "startNs": 5, "endNs": 5}},
    {"kind": "conversion", "relativeFileKey": BAG, "params": {"operation": "merge", "mergeWith": [
        {"relativeFileKey": "/bags/run_1.mcap"}] * 16}},
])
def test_an_invalid_start_body_is_400_and_submits_nothing(world, body):
    world.asset()
    response = run(start_event(body))
    assert response["statusCode"] == 400, body
    assert world.batch.submitted == []
    assert "vams-assets" not in response["body"]


def test_a_missing_file_a_missing_version_and_a_nested_assets_file_answer_404_alike(world):
    world.asset()
    assert run(start_event({"kind": "camera", "relativeFileKey": "/bags/none.mcap"}))["statusCode"] == 404
    assert run(start_event({"kind": "camera", "relativeFileKey": BAG, "versionId": "v7"}))["statusCode"] == 404
    world.nested_holder = lambda key: "other" if key.endswith("run_0.mcap") else None
    assert run(start_event({"kind": "camera", "relativeFileKey": BAG}))["statusCode"] == 404
    assert world.batch.submitted == []


def test_a_merge_resolves_each_bag_to_its_key_and_version(world):
    world.asset()
    job = started(world, {"kind": "conversion", "relativeFileKey": BAG,
                          "params": {"operation": "merge", "mergeWith": [{"relativeFileKey": "/bags/run_1.mcap"}]}})
    env = {e["name"]: e["value"] for e in world.batch.submitted[0]["containerOverrides"]["environment"]}
    request = json.loads(world.aux.get_object(Bucket=AUX, Key=env["CATALOG_ROS2_JOB_S3_URI"].split(AUX + "/", 1)[1]
                                              )["Body"].read())
    assert request["params"] == {"operation": "merge", "mergeWith": [{"key": f"{A}/bags/run_1.mcap", "versionId": "v2"}]}
    assert job["params"]["mergeWith"] == [{"relativeFileKey": "/bags/run_1.mcap"}]
    response = run(start_event({"kind": "conversion", "relativeFileKey": BAG,
                                "params": {"operation": "merge", "mergeWith": [{"relativeFileKey": BAG}]}}))
    assert response["statusCode"] == 400


def test_the_active_job_limit_per_asset_answers_429(world):
    world.asset()
    for _ in range(jobs.MAX_ACTIVE_JOBS_PER_ASSET):
        started(world)
    response = run(start_event({"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 429 and _body(response)["code"] == "ROS2_ACTIVE_JOB_LIMIT"


def test_a_submission_failure_marks_the_job_failed_and_answers_503_without_raw_text(world):
    world.asset()
    world.batch.fail_submit = True
    response = run(start_event({"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 503 and "vams-assets" not in response["body"]
    rows = [r for r in world.catalog.scan()["Items"] if r["recordKey"].startswith(jobs.JOB_RECORD_PREFIX)]
    assert len(rows) == 1 and rows[0]["state"] == "failed" and rows[0]["reason"] == "submitFailed"


# --------------------------------------------------------------------------------------------------------------
# Read, reconcile, list
# --------------------------------------------------------------------------------------------------------------

def test_a_read_reconciles_running_then_the_result_and_pages_the_outputs(world):
    world.asset()
    job = started(world)
    world.batch.status["batch-1"] = "RUNNING"
    assert _body(run(job_event("GET", job["jobId"])))["state"] == "running"
    world.finish(job["jobId"], outputs=[f"cam/frame_{i}.png" for i in range(5)])
    body = _body(run(job_event("GET", job["jobId"], {"outputsPageSize": "2"})))
    assert body["state"] == "succeeded" and body["outputCount"] == 5 and body["outputBytes"] == 15
    assert [o["key"] for o in body["outputs"]] == ["cam/frame_0.png", "cam/frame_1.png"]
    assert body["outputsNextStart"] == 2 and body["stats"] == {"framesWritten": 1}
    assert world.row(job["jobId"])["expiresAt"] > 0
    last = _body(run(job_event("GET", job["jobId"], {"outputsStart": "4", "outputsPageSize": "2"})))
    assert [o["key"] for o in last["outputs"]] == ["cam/frame_4.png"] and "outputsNextStart" not in last


def test_a_result_naming_keys_outside_the_job_folder_is_not_listed(world):
    world.asset()
    job = started(world)
    row = world.row(job["jobId"])
    result = {"status": "succeeded", "outputs": [{"key": f"{A}/bags/run_0.mcap", "bytes": 3},
                                                 {"key": row["outputPrefix"] + "../x", "bytes": 1},
                                                 {"key": row["outputPrefix"] + "ok.png", "bytes": 1}]}
    world.aux.put_object(Bucket=AUX, Key=row["resultKey"], Body=json.dumps(result).encode())
    world.batch.status["batch-1"] = "SUCCEEDED"
    body = _body(run(job_event("GET", job["jobId"])))
    assert [o["key"] for o in body["outputs"]] == ["ok.png"]


@pytest.mark.parametrize("result_status,state", [("capped", "capped"), ("failed", "failed"), ("weird", "failed")])
def test_terminal_states_and_reasons_come_from_the_result(world, result_status, state):
    world.asset()
    job = started(world)
    world.finish(job["jobId"], status=result_status, reason="maxFramesPerRun")
    body = _body(run(job_event("GET", job["jobId"])))
    assert body["state"] == state and body["reason"] == "maxFramesPerRun"


def test_a_failed_batch_job_without_a_result_is_failed_and_a_hostile_reason_is_dropped(world):
    world.asset()
    job = started(world)
    world.batch.status["batch-1"] = "FAILED"
    assert _body(run(job_event("GET", job["jobId"])))["reason"] == "jobFailed"
    job2 = started(world)
    world.finish(job2["jobId"], status="failed", reason="<script>alert(1)</script>")
    assert "reason" not in _body(run(job_event("GET", job2["jobId"])))


# --------------------------------------------------------------------------------------------------------------
# Cancel
# --------------------------------------------------------------------------------------------------------------

def test_cancel_terminates_an_active_job_and_refuses_an_ended_one(world):
    world.asset()
    job = started(world)
    response = run(job_event("DELETE", job["jobId"]))
    assert response["statusCode"] == 200 and _body(response)["state"] == "cancelled"
    assert world.batch.terminated == ["batch-1"]
    assert run(job_event("DELETE", job["jobId"]))["statusCode"] == 409
    world.audit.assert_not_called()


def test_a_cancelled_job_stays_cancelled_when_batch_reports_failed(world):
    world.asset()
    job = started(world)
    run(job_event("DELETE", job["jobId"]))
    assert _body(run(job_event("GET", job["jobId"])))["state"] == "cancelled"


# --------------------------------------------------------------------------------------------------------------
# Promote
# --------------------------------------------------------------------------------------------------------------

def test_promote_copies_outputs_beside_the_bag_as_ordinary_file_copies(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    response = run(promote_event(job["jobId"]))
    body = _body(response)
    assert response["statusCode"] == 200
    folder = f"/bags/run_0-camera-{job['jobId'][-8:].lower()}/"
    assert body["destinationFolder"] == folder and body["copied"] == ["cam-0011aabb/frame_1.png",
                                                                       "cam-0011aabb/thumbnail.png"]
    copy = world.s3.copies[0]
    assert copy["Key"] == f"{A}{folder}cam-0011aabb/frame_1.png" and copy["ACL"] == "bucket-owner-full-control"
    assert copy["Metadata"]["vams-changesource"] == "fileCopy" and copy["Metadata"]["vams-changeuserid"] == "u1"
    assert copy["Metadata"]["assetid"] == A and copy["Metadata"]["databaseid"] == D
    assert copy["Metadata"]["vams-changeassetfilepathfrom"].startswith(f"/.vams-catalog/ros2/{job['jobId']}/")
    assert copy["ContentType"] == "image/png" and copy["CopySource"]["VersionId"] == "v1"
    assert world.row(job["jobId"])["promotions"][0]["destinationFolder"] == folder


def test_promote_refuses_an_active_or_cancelled_job(world):
    world.asset()
    job = started(world)
    assert run(promote_event(job["jobId"]))["statusCode"] == 409
    run(job_event("DELETE", job["jobId"]))
    assert run(promote_event(job["jobId"]))["statusCode"] == 409
    assert world.s3.copies == []


def test_promote_into_a_folder_that_holds_files_is_refused_and_copies_nothing(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    world.s3.put(f"{A}/out/existing.png")
    response = run(promote_event(job["jobId"], {"destinationFolder": "/out/"}))
    assert response["statusCode"] == 409 and world.s3.copies == []


@pytest.mark.parametrize("folder", ["out/", "/out", "/../a2/", "/.vams-catalog/", "/.vams-catalog/tables/", "/a//b/", "/a/./",
                                    "/a\x01/", "/", "/.VAMS-CATALOG/x/", "/data/.vams-catalog/x/",
                                    "/a/.vams-catalog/"])
def test_promote_refuses_a_destination_outside_the_asset_or_in_the_catalog_folder(world, folder):
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    response = run(promote_event(job["jobId"], {"destinationFolder": folder}))
    assert response["statusCode"] == 400, folder
    assert world.s3.copies == []


def test_promote_skips_blocked_names_nested_keys_and_existing_files_with_reasons(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"], outputs=["a.png", "b.exe", "c.previewFile.png", "d.png", "e.png"])
    world.nested_holder = lambda key: "nested" if key.endswith("/out/d.png") else None
    original = world.s3.list_objects_v2
    world.s3.list_objects_v2 = lambda **kw: {"Contents": []}  # the folder is empty when the promotion starts
    world.s3.put(f"{A}/out/e.png")  # appears between the check and the copy
    body = _body(run(promote_event(job["jobId"], {"destinationFolder": "/out/"})))
    world.s3.list_objects_v2 = original
    assert body["copied"] == ["a.png"]
    assert {s["key"]: s["reason"] for s in body["skipped"]} == {
        "b.exe": "extensionNotAllowed", "c.previewFile.png": "previewNameReserved", "d.png": "nestedAssetPath",
        "e.png": "destinationExists"}


def test_promote_skips_an_output_whose_key_has_a_system_owned_folder_at_any_depth(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"], outputs=["ok.png", "x/.vams-catalog/y.png"])
    body = _body(run(promote_event(job["jobId"], {"destinationFolder": "/out/"})))
    assert body["copied"] == ["ok.png"]
    assert {s["key"]: s["reason"] for s in body["skipped"]} == {"x/.vams-catalog/y.png": "reservedFolder"}


def test_two_promotions_of_one_job_both_keep_their_history_entry(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    assert run(promote_event(job["jobId"], {"destinationFolder": "/one/"}))["statusCode"] == 200
    assert run(promote_event(job["jobId"], {"destinationFolder": "/two/"}))["statusCode"] == 200
    folders = [p["destinationFolder"] for p in world.row(job["jobId"])["promotions"]]
    assert folders == ["/one/", "/two/"]


def test_promote_of_selected_keys_only_and_unknown_keys_refused(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    assert run(promote_event(job["jobId"], {"keys": ["nope.png"]}))["statusCode"] == 400
    body = _body(run(promote_event(job["jobId"], {"keys": ["cam-0011aabb/thumbnail.png"], "destinationFolder": "/t/"})))
    assert body["copied"] == ["cam-0011aabb/thumbnail.png"]


def test_promote_continues_in_batches_into_the_same_folder_only(world, monkeypatch):
    monkeypatch.setattr(jobs, "PROMOTE_BATCH_LIMIT", 2)
    world.asset()
    job = started(world)
    world.finish(job["jobId"], outputs=[f"f{i}.png" for i in range(5)])
    first = _body(run(promote_event(job["jobId"], {"destinationFolder": "/p/"})))
    assert first["copied"] == ["f0.png", "f1.png"] and first["nextStart"] == 2
    assert run(promote_event(job["jobId"], {"destinationFolder": "/q/"}, {"start": "2"}))["statusCode"] == 400
    second = _body(run(promote_event(job["jobId"], {"destinationFolder": "/p/"}, {"start": "2"})))
    third = _body(run(promote_event(job["jobId"], {"destinationFolder": "/p/"}, {"start": str(second["nextStart"])})))
    assert second["copied"] + third["copied"] == ["f2.png", "f3.png", "f4.png"] and "nextStart" not in third


def test_default_destination_is_beside_the_bag():
    assert jobs.default_destination("/a/b/run.db3.zstd", "conversion", "01KDA1B2C3D4E5F6G7H8J9K0MN") == \
        "/a/b/run-conversion-h8j9k0mn/"
    assert jobs.default_destination("/r e!.mcap", "camera", "Z" * 26) == "/r_e-camera-zzzzzzzz/"


def test_deployment_caps_need_every_variable_and_the_kind_listed():
    assert jobs.deployment_caps("camera", ENV)["maxFramesPerRun"] == 100
    assert jobs.deployment_caps("pointCloud", ENV) is None
    assert jobs.deployment_caps("camera", dict(ENV, CATALOG_ROS2_CAMERA_MAX_FRAMES="0")) is None
    assert jobs.deployment_caps("camera", dict(ENV, CATALOG_ROS2_CAMERA_MAX_FRAMES="1e3")) is None


def test_the_api_caps_match_the_jobs_cap_environment():
    """The launcher reads the same variables the batch job reads (ros2Job.CAP_ENVIRONMENT)."""
    import ast
    import pathlib
    source = (pathlib.Path(__file__).resolve().parents[5] / "backendPipelines" / "system" / "assetDataCatalog"
              / "lambda" / "ros2Job.py").read_text()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "CAP_ENVIRONMENT":
            job_caps = ast.literal_eval(node.value)
    for kind, caps in models.ROS2_KIND_CAPS.items():
        assert caps == job_caps[kind]


# --------------------------------------------------------------------------------------------------------------
# Fix round 2: the active-job slots (R6 b), creator binding (R6 a), copy destinations (R5)
# --------------------------------------------------------------------------------------------------------------

def _slots(world):
    return sorted((item["recordKey"], item["jobId"]) for item in world.catalog.scan()["Items"]
                  if item["recordKey"].startswith(jobs.SLOT_RECORD_PREFIX))


def _job_rows(world):
    return [item for item in world.catalog.scan()["Items"] if item["recordKey"].startswith(jobs.JOB_RECORD_PREFIX)]


def test_a_start_refused_for_the_limit_leaves_no_job_row_and_takes_no_slot(world):
    world.asset()
    held = [started(world)["jobId"] for _ in range(jobs.MAX_ACTIVE_JOBS_PER_ASSET)]
    response = run(start_event({"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 429 and _body(response)["code"] == "ROS2_ACTIVE_JOB_LIMIT"
    assert sorted(job for _, job in _slots(world)) == sorted(held)
    assert len(_job_rows(world)) == jobs.MAX_ACTIVE_JOBS_PER_ASSET
    assert len(world.batch.submitted) == jobs.MAX_ACTIVE_JOBS_PER_ASSET


def test_a_slot_whose_job_ended_is_taken_over(world):
    world.asset()
    held = [started(world)["jobId"] for _ in range(jobs.MAX_ACTIVE_JOBS_PER_ASSET)]
    world.finish(held[1])  # ended in Batch; nobody has read it yet
    new = started(world)["jobId"]
    slots = dict(_slots(world))
    assert new in slots.values() and held[1] not in slots.values()
    assert len(slots) == jobs.MAX_ACTIVE_JOBS_PER_ASSET
    assert world.row(held[1])["state"] == "succeeded"  # the takeover reconciled it


def test_a_cancelled_job_frees_its_slot_for_the_next_start(world):
    world.asset()
    held = [started(world)["jobId"] for _ in range(jobs.MAX_ACTIVE_JOBS_PER_ASSET)]
    run(job_event("DELETE", held[0]))
    assert started(world)["jobId"] in dict(_slots(world)).values()


def test_concurrent_claims_never_exceed_the_limit(world):
    """Another start takes the last free slot between this start's read and its write: the conditional write fails
    and this start is refused, so the asset still holds four active jobs, not five."""
    world.asset()
    for _ in range(jobs.MAX_ACTIVE_JOBS_PER_ASSET - 1):
        started(world)
    real_put = jobs._put_slot
    raced = {"done": False}

    def racing_put(key, job_id, held_by):
        if not raced["done"] and held_by is None and key["recordKey"].endswith("#3"):
            raced["done"] = True
            other = new_job_id()
            world.catalog.put_item(Item={**jobs._job_key(D, A, other), "databaseId": D, "assetId": A, "jobId": other,
                                         "state": "running", "batchJobId": "batch-x"})
            world.batch.status["batch-x"] = "RUNNING"
            world.catalog.put_item(Item={**key, "jobId": other})
        return real_put(key, job_id, held_by)

    with patch.object(jobs, "_put_slot", side_effect=racing_put):
        response = run(start_event({"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 429
    assert len(_slots(world)) == jobs.MAX_ACTIVE_JOBS_PER_ASSET
    active = [r for r in _job_rows(world) if r["state"] in models.ACTIVE_STATES]
    assert len(active) == jobs.MAX_ACTIVE_JOBS_PER_ASSET


def test_five_direct_claims_take_four_slots(world):
    world.asset()
    ids = [new_job_id() for _ in range(5)]
    for job_id in ids:
        world.catalog.put_item(Item={**jobs._job_key(D, A, job_id), "databaseId": D, "assetId": A, "jobId": job_id,
                                     "state": "submitted"})
    taken = [jobs.claim_active_slot(D, A, job_id) for job_id in ids]
    assert taken == [True, True, True, True, False]


OTHER = {"tokens": ["u2"], "roles": ["r"], "username": "u2"}


def _as_other():
    return patch.object(jobs, "request_to_claims", return_value=OTHER)


def test_another_user_without_update_permission_cannot_read_outputs_or_promote_and_sees_a_404(world):
    world.asset()
    job = started(world)
    missing = _body(run(job_event("GET", NO_JOB)))
    world.enforcer.denied_actions = {"PUT"}
    world.finish(job["jobId"])
    with _as_other():
        promote = run(promote_event(job["jobId"]))
        assert promote["statusCode"] == 404 and _body(promote) == missing
        outputs = run(job_event("GET", job["jobId"]))
        assert outputs["statusCode"] == 404 and _body(outputs) == missing
    assert world.s3.copies == []


def test_the_creator_or_a_caller_with_update_permission_may_read_outputs_and_promote(world):
    world.asset()
    world.enforcer.denied_actions = {"PUT"}
    mine = started(world)
    world.finish(mine["jobId"])
    assert run(job_event("GET", mine["jobId"]))["statusCode"] == 200  # the creator, without PUT
    world.enforcer.denied_actions = set()
    with _as_other():
        assert run(job_event("GET", mine["jobId"]))["statusCode"] == 200
        assert (A, "PUT") in world.enforcer.calls
        assert run(promote_event(mine["jobId"], {"destinationFolder": "/o/"}))["statusCode"] == 200


@pytest.mark.parametrize("bag,folder", [("/run_root.mcap", None), (BAG, None), (BAG, "/x/"), (BAG, "/a/b/c/")])
def test_every_copy_lands_under_the_asset_root_and_outside_catalog(world, bag, folder):
    """The launcher role may write anywhere under a registration's base prefix; the handler is the containment, so
    every CopyObject destination must start at the asset's own root and never fall under its .vams-catalog/ folder."""
    world.asset()
    world.s3.put(f"{A}{bag}", b"bag", "v1")
    job = started(world, {"kind": "camera", "relativeFileKey": bag})
    row = world.row(job["jobId"])
    prefix = row["outputPrefix"]
    names = ["ok.png", "/abs.png", "a//b.png", "deep/x.png", "%2e%2e/y.png"]
    for name in names:
        world.s3.put(prefix + name, b"png", "v1", "image/png")
    result = {"status": "succeeded", "outputs": [{"key": prefix + name, "bytes": 3} for name in names]}
    world.aux.put_object(Bucket=AUX, Key=row["resultKey"], Body=json.dumps(result).encode())
    world.batch.status[row["batchJobId"]] = "SUCCEEDED"
    body = _body(run(promote_event(job["jobId"], {"destinationFolder": folder} if folder else {})))
    assert world.s3.copies, body
    for copy in world.s3.copies:
        assert copy["Key"].startswith(f"{A}/"), copy["Key"]
        relative = copy["Key"][len(A):]
        assert not relative.lower().startswith("/.vams-catalog/"), copy["Key"]
        assert "//" not in relative and "/../" not in relative, copy["Key"]
    assert {s["key"]: s["reason"] for s in body["skipped"]}.get("/abs.png") == "destinationInvalid"
    assert {s["key"]: s["reason"] for s in body["skipped"]}.get("a//b.png") == "destinationInvalid"


# --------------------------------------------------------------------------------------------------------------
# Round 4 (deploy smoke): D3 promote copies no tags, D4 a result the role cannot read is no result
# --------------------------------------------------------------------------------------------------------------

def test_promote_replaces_tags_with_none_so_no_tagging_permission_is_needed(world):
    """D3: on the deployed stack every promote answered 500, because CopyObject copies tags by default and the role
    has no tagging permission. The copy replaces the tag set with none (a job writes its outputs without tags)."""
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    response = run(promote_event(job["jobId"]))
    assert response["statusCode"] == 200, response["body"]
    assert len(world.s3.copies) == 2
    for copy in world.s3.copies:
        assert copy["TaggingDirective"] == "REPLACE" and "Tagging" not in copy
        assert copy["MetadataDirective"] == "REPLACE"


def _deny_result_reads(world):
    real = world.aux.get_object

    def get_object(**kwargs):
        if kwargs["Key"].endswith("/result.json"):
            raise _access_denied("GetObject")
        return real(**kwargs)

    world.aux.get_object = get_object


def test_a_cancelled_job_without_a_result_reads_as_no_outputs_not_a_500(world):
    """D4: a job cancelled before it wrote its result has no object. Without s3:ListBucket, S3 answers 403 for a
    missing key; the read must still answer 200 with the job and no outputs."""
    world.asset()
    job = started(world)
    run(job_event("DELETE", job["jobId"]))
    _deny_result_reads(world)
    response = run(job_event("GET", job["jobId"]))
    assert response["statusCode"] == 200, response["body"]
    body = _body(response)
    assert body["state"] == "cancelled" and body["outputs"] == [] and "outputsNextStart" not in body


def test_a_failed_batch_job_whose_result_cannot_be_read_is_failed_not_a_500(world):
    world.asset()
    job = started(world)
    world.batch.status["batch-1"] = "FAILED"
    _deny_result_reads(world)
    response = run(job_event("GET", job["jobId"]))
    assert response["statusCode"] == 200, response["body"]
    assert _body(response)["state"] == "failed" and _body(response)["reason"] == "jobFailed"


def test_a_promote_of_a_job_whose_result_cannot_be_read_is_refused_not_a_500(world):
    """Batch says SUCCEEDED but the result cannot be read: the job reads as failed (jobFailed), so a promote is the
    409 of a job that cannot be promoted, and nothing is copied."""
    world.asset()
    job = started(world)
    world.finish(job["jobId"])
    _deny_result_reads(world)
    response = run(promote_event(job["jobId"]))
    assert response["statusCode"] == 409, response["body"]
    assert world.s3.copies == []


def test_another_s3_error_on_the_result_still_fails_loudly(world):
    """Only a missing (404) or unreadable (403) result reads as none; a throttle or a server error is not hidden."""
    world.asset()
    job = started(world)
    run(job_event("DELETE", job["jobId"]))
    real = world.aux.get_object

    def get_object(**kwargs):
        if kwargs["Key"].endswith("/result.json"):
            raise _client_error("SlowDown")
        return real(**kwargs)

    world.aux.get_object = get_object
    assert run(job_event("GET", job["jobId"]))["statusCode"] == 500


# --------------------------------------------------------------------------------------------------------------
# The core jobs service's calls
# --------------------------------------------------------------------------------------------------------------

def test_a_launch_answers_the_batch_reference_and_writes_the_job_row_under_the_framework_id(world):
    world.asset()
    job_id = new_job_id()
    answer = internal("launch", kind="camera", jobId=job_id, ownerUserId="u1",
                      params={"databaseId": D, "assetId": A, "relativeFileKey": BAG})
    assert answer == {"backendRef": {"type": "batch", "id": "batch-1"}}
    row = world.row(job_id)
    assert row["createdBy"] == "u1" and row["state"] == "submitted"
    assert row["outputPrefix"] == f"{A}/.vams-catalog/ros2/{job_id}/"


@pytest.mark.parametrize("fields", [
    {"jobId": "0" * 32, "ownerUserId": "u1"},
    {"jobId": NO_JOB, "ownerUserId": ""},
    {"jobId": NO_JOB, "ownerUserId": "u1", "extra": {"databaseId": "d b"}},
])
def test_a_launch_with_a_bad_id_or_no_owner_is_refused_and_submits_nothing(world, fields):
    world.asset()
    params = {"databaseId": D, "assetId": A, "relativeFileKey": BAG, **fields.pop("extra", {})}
    answer = internal("launch", kind="camera", params=params, **fields)
    assert answer["status"] == 400 and world.batch.submitted == []


def test_a_launch_refuses_fields_the_start_model_does_not_take(world):
    world.asset()
    answer = internal("launch", kind="camera", jobId=new_job_id(), ownerUserId="u1",
                      params={"databaseId": D, "assetId": A, "relativeFileKey": BAG, "ownerUserId": "u9"})
    assert answer["status"] == 400 and world.batch.submitted == []


@pytest.mark.parametrize("batch_status,result,expected", [
    ("RUNNABLE", None, {"state": "QUEUED"}),
    ("RUNNING", None, {"state": "RUNNING"}),
    ("SUCCEEDED", ("succeeded", ""), {"state": "SUCCEEDED"}),
    ("SUCCEEDED", ("capped", "maxFramesPerRun"), {"state": "SUCCEEDED", "stateReason": "capped"}),
    ("SUCCEEDED", ("failed", "decodeError"), {"state": "FAILED", "stateReason": "decodeError"}),
])
def test_reconcile_answers_in_framework_states(world, batch_status, result, expected):
    world.asset()
    job = started(world)
    if result:
        world.finish(job["jobId"], status=result[0], reason=result[1], batch_status=batch_status)
    else:
        world.batch.status["batch-1"] = batch_status
    answer = internal("reconcile", databaseId=D, assetId=A, jobId=job["jobId"])
    assert {k: answer[k] for k in ("state", "stateReason") if k in answer} == expected
    assert set(answer["progress"]) == {"outputCount", "outputBytes"}


def test_reconcile_and_cancel_of_a_job_with_no_row(world):
    world.asset()
    assert internal("reconcile", databaseId=D, assetId=A, jobId=NO_JOB) == {"state": "FAILED",
                                                                           "stateReason": "jobRecordGone"}
    assert internal("cancel", databaseId=D, assetId=A, jobId=NO_JOB) == {"outcome": "not_cancellable"}
    assert internal("cancel", databaseId=D, assetId=A, jobId="../x") == {"outcome": "not_cancellable"}


def test_an_unknown_call_is_refused_and_an_api_event_never_takes_the_internal_path(world):
    world.asset()
    assert internal("promote", databaseId=D, assetId=A)["status"] == 400
    # Tier 2 is the jobs service's: the function offers no authorize call.
    assert internal("authorize", claims=CLAIMS, databaseId=D, assetId=A, action="POST")["status"] == 400
    event = job_event("GET", NO_JOB)
    event["jobKindCall"] = {"op": "authorize", "claims": CLAIMS, "databaseId": D, "assetId": A, "action": "GET"}
    world.enforcer.tier1 = False
    assert run(event)["statusCode"] == 403


def test_a_failing_call_raises_a_generic_error(world):
    world.asset()
    job = started(world)
    world.batch.describe_jobs = MagicMock(side_effect=_client_error("ServerException"))
    with pytest.raises(RuntimeError) as raised:
        internal("reconcile", databaseId=D, assetId=A, jobId=job["jobId"])
    assert "vams-assets" not in str(raised.value) and "ServerException" not in str(raised.value)


# --------------------------------------------------------------------------------------------------------------
# Launch is idempotent on the framework's job id
# --------------------------------------------------------------------------------------------------------------

def _launch(job_id, user="u1", kind="camera"):
    return internal("launch", kind=kind, jobId=job_id, ownerUserId=user,
                    params={"databaseId": D, "assetId": A, "relativeFileKey": BAG})


def test_a_repeated_launch_of_the_same_job_submits_once_and_answers_the_same_reference(world):
    world.asset()
    job_id = new_job_id()
    first = _launch(job_id)
    again = _launch(job_id)
    assert first == again == {"backendRef": {"type": "batch", "id": "batch-1"}}
    assert len(world.batch.submitted) == 1 and len(_slots(world)) == 1


def test_a_launch_that_stopped_before_submitting_goes_on_with_its_row_and_slot(world):
    world.asset()
    job_id = new_job_id()
    real_submit = world.batch.submit_job
    world.batch.submit_job = MagicMock(side_effect=RuntimeError("the function timed out here"))
    with pytest.raises(RuntimeError):
        _launch(job_id)
    world.batch.submit_job = real_submit
    assert world.row(job_id)["state"] == "submitted" and "batchJobId" not in world.row(job_id)
    assert _launch(job_id) == {"backendRef": {"type": "batch", "id": "batch-1"}}
    assert len(world.batch.submitted) == 1 and [job for _, job in _slots(world)] == [job_id]


def test_a_job_id_in_use_by_another_user_or_kind_is_refused(world):
    world.asset()
    job_id = new_job_id()
    _launch(job_id)
    assert _launch(job_id, user="u2")["status"] == 409
    assert _launch(job_id, kind="conversion")["status"] == 409
    assert len(world.batch.submitted) == 1


def test_a_repeated_launch_after_a_failed_submission_is_503_and_submits_nothing(world):
    world.asset()
    world.batch.fail_submit = True
    job_id = new_job_id()
    assert _launch(job_id)["status"] == 503
    world.batch.fail_submit = False
    assert _launch(job_id)["status"] == 503 and world.batch.submitted == []



# --------------------------------------------------------------------------------------------------------------
# Output references and links (the outputs / output_url pair of the kinds)
# --------------------------------------------------------------------------------------------------------------

def _linking(world, monkeypatch, quarantined=False):
    signed = []

    def presign(operation, Params, ExpiresIn):
        signed.append((operation, Params, ExpiresIn))
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?X-Amz-Signature=s"

    monkeypatch.setattr(jobs, "presign_s3", MagicMock(generate_presigned_url=presign))
    monkeypatch.setattr(jobs, "presigned_get_object_params", lambda params, attachment=False: dict(params))

    def quarantine(database_id, asset_id):
        if quarantined:
            raise jobs.QuarantineBlockedResponse(database_id, asset_id, "Asset is quarantined and cannot be downloaded")

    monkeypatch.setattr(jobs, "check_quarantine_block", quarantine)
    return signed


def test_an_ended_reconcile_answers_the_first_output_references_by_id_and_size_only(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"], outputs=[f"cam/frame_{i}.png" for i in range(25)])
    answer = internal("reconcile", databaseId=D, assetId=A, jobId=job["jobId"])
    assert answer["outputs"] == [{"id": f"o{i}", "bytes": 3} for i in range(20)]


def test_an_active_reconcile_answers_no_output_references(world):
    world.asset()
    started(world)
    world.batch.status["batch-1"] = "RUNNING"
    job_id = _job_rows(world)[0]["jobId"]
    assert "outputs" not in internal("reconcile", databaseId=D, assetId=A, jobId=job_id)


def test_the_outputs_page_carries_the_id_each_link_takes(world):
    world.asset()
    job = started(world)
    world.finish(job["jobId"], outputs=[f"cam/frame_{i}.png" for i in range(30)])
    body = _body(run(job_event("GET", job["jobId"], {"outputsStart": "24", "outputsPageSize": "2"})))
    assert [(o["id"], o["key"]) for o in body["outputs"]] == [("o24", "cam/frame_24.png"), ("o25", "cam/frame_25.png")]


def test_an_output_link_presigns_a_get_of_that_output_for_any_index(world, monkeypatch):
    signed = _linking(world, monkeypatch)
    world.asset(isDistributable=True)
    job = started(world)
    world.finish(job["jobId"], outputs=[f"cam/frame_{i}.png" for i in range(25)])
    answer = internal("outputUrl", databaseId=D, assetId=A, jobId=job["jobId"], outputId="o22")
    assert answer["url"].startswith("https://") and answer["expiresInSeconds"] == jobs.OUTPUT_LINK_SECONDS
    operation, params, seconds = signed[0]
    prefix = world.row(job["jobId"])["outputPrefix"]
    assert operation == "get_object" and params == {"Bucket": BUCKET, "Key": prefix + "cam/frame_22.png"}
    assert seconds == jobs.OUTPUT_LINK_SECONDS <= 3600


@pytest.mark.parametrize("output_id", ["o25", "o-1", "0", "o01", "x1", "", None, "o1/../o2"])
def test_an_unknown_or_malformed_output_id_gets_no_link(world, monkeypatch, output_id):
    signed = _linking(world, monkeypatch)
    world.asset(isDistributable=True)
    job = started(world)
    world.finish(job["jobId"], outputs=[f"cam/frame_{i}.png" for i in range(25)])
    assert internal("outputUrl", databaseId=D, assetId=A, jobId=job["jobId"], outputId=output_id) == {}
    assert signed == []


def test_an_active_job_or_a_job_with_no_row_gets_no_link(world, monkeypatch):
    signed = _linking(world, monkeypatch)
    world.asset(isDistributable=True)
    job = started(world)
    assert internal("outputUrl", databaseId=D, assetId=A, jobId=job["jobId"], outputId="o0") == {}
    assert internal("outputUrl", databaseId=D, assetId=A, jobId=NO_JOB, outputId="o0") == {}
    assert signed == []


def test_a_link_follows_the_distribution_and_quarantine_rules_of_a_file_download(world, monkeypatch):
    signed = _linking(world, monkeypatch)
    world.asset(isDistributable=False)
    job = started(world)
    world.finish(job["jobId"])
    refused = internal("outputUrl", databaseId=D, assetId=A, jobId=job["jobId"], outputId="o0")
    assert refused["status"] == 400 and "distributable" in refused["message"].lower()
    signed = _linking(world, monkeypatch, quarantined=True)
    world.asset(isDistributable=True)
    refused = internal("outputUrl", databaseId=D, assetId=A, jobId=job["jobId"], outputId="o0")
    assert refused == {"status": 400, "message": "Asset is quarantined and cannot be downloaded"}
    assert signed == []


def test_an_output_with_a_blocked_extension_gets_no_link(world, monkeypatch):
    signed = _linking(world, monkeypatch)
    world.asset(isDistributable=True)
    job = started(world)
    world.finish(job["jobId"], outputs=["cam/run.exe"])
    assert internal("outputUrl", databaseId=D, assetId=A, jobId=job["jobId"], outputId="o0") == {}
    assert signed == []
