# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ROS 2 job launcher routes: authorization order, request validation, the kind and cap gates, the job request
the batch job receives, read-time reconcile, cancel and promote, and the audit records. Tables and the auxiliary
bucket are moto; the asset bucket and Batch are fakes."""

import json
import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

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
BASE = f"/addon/data-catalog/database/{D}/assets/{A}/ros2-jobs"


def _event(method, path, parameters, body=None, query=None):
    return {"version": "2.0", "rawPath": path, "pathParameters": parameters, "queryStringParameters": query,
            "body": None if body is None else json.dumps(body),
            "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}


def start_event(body):
    return _event("POST", BASE, {"databaseId": D, "assetId": A}, body)


def list_event():
    return _event("GET", BASE, {"databaseId": D, "assetId": A})


def job_event(method, job_id, query=None):
    return _event(method, f"{BASE}/{job_id}", {"databaseId": D, "assetId": A, "jobId": job_id}, query=query)


def promote_event(job_id, body=None, query=None):
    return _event("POST", f"{BASE}/{job_id}/promote", {"databaseId": D, "assetId": A, "jobId": job_id},
                  body if body is not None else {}, query=query)


def _body(response):
    return json.loads(response["body"])


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "raw text naming vams-assets"}}, "Op")


class FakeEnforcer:
    def __init__(self):
        self.tier1, self.tier2 = True, True
        self.calls = []

    def enforceAPI(self, event):
        return self.tier1

    def enforce(self, obj, act):
        self.calls.append((obj.get("assetId"), act))
        return self.tier2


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
    return jobs.lambda_handler(event, None)


def started(world, body=None):
    response = run(start_event(body or {"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 202, response["body"]
    return _body(response)


# --------------------------------------------------------------------------------------------------------------
# Authorization
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("event", [start_event({"kind": "camera", "relativeFileKey": BAG}), list_event(),
                                   job_event("GET", "0" * 32), job_event("DELETE", "0" * 32),
                                   promote_event("0" * 32)])
def test_tier1_denied_is_the_generic_403_before_anything_else(world, event):
    world.enforcer.tier1 = False
    world.asset()
    assert run(event)["statusCode"] == 403
    assert world.enforcer.calls == [] and world.batch.submitted == []


@pytest.mark.parametrize("event,action", [
    (start_event({"kind": "camera", "relativeFileKey": BAG}), "POST"), (list_event(), "GET"),
    (job_event("GET", "0" * 32), "GET"), (job_event("DELETE", "0" * 32), "POST"), (promote_event("0" * 32), "POST")])
def test_tier2_decides_on_the_asset_with_get_for_reads_and_post_for_writes(world, event, action):
    world.asset()
    run(event)
    assert world.enforcer.calls[0] == (A, action)


@pytest.mark.parametrize("asset_exists", [True, False])
def test_tier2_denied_answers_403_whether_or_not_the_asset_exists(world, asset_exists):
    if asset_exists:
        world.asset()
    world.enforcer.tier2 = False
    for event in (start_event({"kind": "camera", "relativeFileKey": BAG}), list_event(), job_event("GET", "0" * 32)):
        assert run(event)["statusCode"] == 403
    assert world.batch.submitted == []


def test_missing_and_archived_assets_answer_404_and_no_capability_400(world):
    assert run(list_event())["statusCode"] == 404
    world.asset(status="archived")
    assert run(list_event())["statusCode"] == 404
    world.asset(caps=())
    response = run(start_event({"kind": "camera", "relativeFileKey": BAG}))
    assert response["statusCode"] == 400 and _body(response)["code"] == "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"


def test_a_job_of_another_asset_is_not_found(world):
    world.asset()
    job = started(world)
    other = _event("GET", f"/addon/data-catalog/database/{D}/assets/a2/ros2-jobs/{job['jobId']}",
                   {"databaseId": D, "assetId": "a2", "jobId": job["jobId"]})
    world.assets.put_item(Item={"databaseId": D, "assetId": "a2", "assetCapabilities": [CAP], "bucketId": "b1",
                                "assetLocation": {"Key": "a2/"}})
    assert run(other)["statusCode"] == 404


@pytest.mark.parametrize("job_id", ["../x", "0" * 31, "Z" * 32, "0" * 33, ""])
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
                       "outputBucket": BUCKET, "outputPrefix": f"{A}/catalog/ros2/{job['jobId']}/",
                       "caps": {"maxFramesPerRun": 10}, "params": {"topics": ["/cam"]}}
    assert world.row(job["jobId"])["batchJobId"] == "batch-1"
    action = world.audit.call_args_list[-1]
    assert action.args[1] == "dataCatalogRos2JobStart" and action.kwargs["details"]["kind"] == "camera"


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
    {"kind": "camera", "relativeFileKey": "/catalog/ros2/x/a.mcap"},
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
    rows = world.catalog.scan()["Items"]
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


def test_the_list_is_newest_first_and_reconciles_active_jobs(world):
    world.asset()
    first = started(world)
    second = started(world)
    world.finish(first["jobId"])
    body = _body(run(list_event()))
    ids = [j["jobId"] for j in body["jobs"]]
    assert set(ids) == {first["jobId"], second["jobId"]}
    states = {j["jobId"]: j["state"] for j in body["jobs"]}
    assert states[first["jobId"]] == "succeeded" and states[second["jobId"]] == "submitted"
    assert all("outputPrefix" not in j and "batchJobId" not in j and "resultKey" not in j for j in body["jobs"])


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
    assert world.audit.call_args_list[-1].args[1] == "dataCatalogRos2JobCancel"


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
    folder = f"/bags/run_0-camera-{job['jobId'][:8]}/"
    assert body["destinationFolder"] == folder and body["copied"] == ["cam-0011aabb/frame_1.png",
                                                                       "cam-0011aabb/thumbnail.png"]
    copy = world.s3.copies[0]
    assert copy["Key"] == f"{A}{folder}cam-0011aabb/frame_1.png" and copy["ACL"] == "bucket-owner-full-control"
    assert copy["Metadata"]["vams-changesource"] == "fileCopy" and copy["Metadata"]["vams-changeuserid"] == "u1"
    assert copy["Metadata"]["assetid"] == A and copy["Metadata"]["databaseid"] == D
    assert copy["Metadata"]["vams-changeassetfilepathfrom"].startswith(f"/catalog/ros2/{job['jobId']}/")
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


@pytest.mark.parametrize("folder", ["out/", "/out", "/../a2/", "/catalog/", "/catalog/tables/", "/a//b/", "/a/./",
                                    "/a\x01/", "/", "/CATALOG/x/"])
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
    assert jobs.default_destination("/a/b/run.db3.zstd", "conversion", "0123456789abcdef" * 2) == \
        "/a/b/run-conversion-01234567/"
    assert jobs.default_destination("/r e!.mcap", "camera", "f" * 32) == "/r_e-camera-ffffffff/"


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
