#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Fargate entry, its result object, CollectFargateResultTask and ExtractFileTask's handler (moto)."""

import json

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_extract_world import BUCKET, SH, document, table
from sysdata_catalog_fixtures import csv_bytes
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
RUN = f"s3://{AUX}/pipelines/system-asset-data-catalog/exec-1/"
FOLDER = RUN + "catalog-fargate/x-v/"
ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX}
DOC = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))


class World:
    def __init__(self, monkeypatch, tmp_path):
        aws_environment(monkeypatch)
        monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
        monkeypatch.setenv("CATALOG_WORK_ROOT", str(tmp_path))
        self.raw = create_versioned_bucket(BUCKET)
        self.aux = boto3.client("s3", region_name="us-east-1")
        self.aux.create_bucket(Bucket=AUX)
        self.aux.put_object(Bucket=AUX, Key="pipelines/system-asset-data-catalog/exec-1/catalog-plan/schema.json",
                            Body=json.dumps(DOC).encode())
        self.monkeypatch = monkeypatch

    def event(self, body=b"id\n1\n"):
        version = self.raw.put_object(Bucket=BUCKET, Key="a1/data/a.csv", Body=body)["VersionId"]
        return {"item": {"relativeFileKey": "/data/a.csv", "versionId": version, "mode": "extract",
                         "tableNames": ["runs"], "size": len(body), "plannedRoute": "fargate"},
                "run": {"runId": "r", "runKey": "k" * 12, "assetRoot": "a1/", "bucketName": BUCKET,
                        "executionId": "exec-1"},
                "databaseId": "db1", "assetId": "a1", "changeUserId": "u", "workflowExecutionId": "exec-1",
                "auxRunPrefix": RUN,
                "schema": {"schemaHash": SH, "documentS3Key": RUN + "catalog-plan/schema.json"}}

    def put_item(self, event):
        self.aux.put_object(Bucket=AUX, Key=FOLDER[len(f"s3://{AUX}/"):] + "item.json",
                            Body=json.dumps(event).encode())
        self.monkeypatch.setenv("CATALOG_ITEM_S3_URI", FOLDER + "item.json")
        self.monkeypatch.setenv("CATALOG_RESULT_S3_URI", FOLDER + "result.json")

    def result(self):
        key = FOLDER[len(f"s3://{AUX}/"):] + "result.json"
        return json.loads(self.aux.get_object(Bucket=AUX, Key=key)["Body"].read())

    def result_exists(self):
        prefix = FOLDER[len(f"s3://{AUX}/"):] + "result.json"
        return self.aux.list_objects_v2(Bucket=AUX, Prefix=prefix).get("KeyCount", 0) > 0


@pytest.fixture()
def world(monkeypatch, tmp_path):
    with mock_aws():
        yield World(monkeypatch, tmp_path)


def fargate():
    module = load_handler("fargateExtract", ENV)
    import catalogClients
    module.catalogClients = catalogClients
    return module


def test_main_writes_the_result_and_returns_zero(world):
    event = world.event()
    world.put_item(event)
    assert fargate().main() == 0
    result = world.result()
    assert result["status"] == "ok" and result["relativeFileKey"] == "/data/a.csv"
    assert result["tables"][0]["rows"] == 1


def test_main_returns_zero_for_a_skipped_item(world):
    world.put_item(world.event(body=b""))
    assert fargate().main() == 0
    assert world.result()["reason"] == "emptyFile"


def test_an_uncaught_error_returns_one_and_writes_nothing(world):
    event = world.event()
    event["schema"]["documentS3Key"] = RUN + "catalog-plan/missing.json"
    world.put_item(event)
    assert fargate().main() == 1
    assert not world.result_exists()


def test_a_uri_outside_the_auxiliary_bucket_returns_one(world, monkeypatch):
    world.put_item(world.event())
    monkeypatch.setenv("CATALOG_RESULT_S3_URI", "s3://other/pipelines/x/result.json")
    assert fargate().main() == 1


def collect():
    module = load_handler("collectFargateResult", ENV)
    module.s3 = boto3.client("s3", region_name="us-east-1")
    return module


def test_collect_returns_the_stored_result(world):
    event = world.event()
    world.put_item(event)
    fargate().main()
    out = collect().lambda_handler(dict(event, route="fargate", resultS3Uri=FOLDER + "result.json"))
    assert out == world.result()


def test_collect_without_a_result_is_fargate_result_missing(world):
    event = dict(world.event(), resultS3Uri=FOLDER + "result.json")
    out = collect().lambda_handler(event)
    assert out["status"] == "failed" and out["reason"] == "fargateResultMissing"
    assert out["relativeFileKey"] == "/data/a.csv"


def test_collect_refuses_a_result_for_another_item(world):
    event = dict(world.event(), resultS3Uri=FOLDER + "result.json")
    world.aux.put_object(Bucket=AUX, Key=FOLDER[len(f"s3://{AUX}/"):] + "result.json",
                         Body=json.dumps({"status": "ok", "relativeFileKey": "/other.csv", "versionId": "v"}))
    assert collect().lambda_handler(event)["reason"] == "mapResultUnreadable"


def test_extract_file_handler_reads_the_planning_document_once(world):
    module = load_handler("extractFile", ENV)
    module.s3 = boto3.client("s3", region_name="us-east-1")
    out = module.lambda_handler(world.event())
    assert out["status"] == "ok" and json.dumps(out)


def test_extract_file_refuses_a_document_outside_the_auxiliary_bucket(world):
    module = load_handler("extractFile", ENV)
    module.s3 = boto3.client("s3", region_name="us-east-1")
    event = world.event()
    event["schema"]["documentS3Key"] = "s3://other/pipelines/x.json"
    with pytest.raises(module.AuxiliaryKeyInvalid):
        module.lambda_handler(event)


def _limits_the_job_runs_with(world, monkeypatch, environment):
    for name in ("DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES", "DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    world.put_item(world.event())
    module = fargate()
    seen = {}
    module.extractFile.run_item = lambda client, event, limits: seen.update(limits=limits) or {"status": "ok"}
    assert module.main() == 0
    return module, seen["limits"]


def test_the_job_runs_with_the_ranged_read_limits_the_deployment_sets(world, monkeypatch):
    module, limits = _limits_the_job_runs_with(world, monkeypatch, {
        "DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES": str(256 * 1024 ** 3),
        "DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS": "6000"})
    assert limits.range_max_bytes == 256 * 1024 ** 3 and limits.range_seconds == 6000.0


def test_the_job_has_no_ranged_reads_without_the_variables(world, monkeypatch):
    module, limits = _limits_the_job_runs_with(world, monkeypatch, {})
    assert limits == module.catalogExtract.FARGATE_LIMITS and limits.range_max_bytes == 0
