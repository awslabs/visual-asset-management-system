#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Reading the Distributed Map's ResultWriter output (moto S3)."""

import json

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
PREFIX = "pipelines/x/exec-1/catalog-plan/map-results/"


@pytest.fixture()
def s3(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=AUX)
        yield client


def entry(output=None, item=None, status="SUCCEEDED"):
    value = {"Input": json.dumps({"item": item or {"relativeFileKey": "/f.csv", "versionId": "v1"}}),
             "Status": status}
    if output is not None:
        value["Output"] = output if isinstance(output, str) else json.dumps(output)
    return value


def write(s3, succeeded, failed=None):
    run = PREFIX + "run-uuid/"
    s3.put_object(Bucket=AUX, Key=run + "SUCCEEDED_0.json", Body=json.dumps(succeeded))
    files = {"SUCCEEDED": [{"Key": run + "SUCCEEDED_0.json", "Size": 1}], "FAILED": [], "PENDING": []}
    if failed is not None:
        s3.put_object(Bucket=AUX, Key=run + "FAILED_0.json", Body=json.dumps(failed))
        files["FAILED"] = [{"Key": run + "FAILED_0.json", "Size": 1}]
    s3.put_object(Bucket=AUX, Key=run + "manifest.json",
                  Body=json.dumps({"DestinationBucket": AUX, "ResultFiles": files}))


def ok(key):
    return {"status": "ok", "relativeFileKey": key, "versionId": "v1", "tables": []}


def test_succeeded_and_failed_files(s3):
    write(s3, [entry(ok("/a.csv")), entry(ok("/b.csv"))], [entry(item={"relativeFileKey": "/c.csv",
                                                                        "versionId": "v3"}, status="FAILED")])
    results = load_local("mapResults").read_map_results(s3, AUX, PREFIX)
    assert [r["status"] for r in results] == ["ok", "ok", "failed"]
    assert results[2]["relativeFileKey"] == "/c.csv" and results[2]["reason"] == "extractError"


def test_skip_pass_outputs_keep_their_reasons(s3):
    passes = [{"status": "skipped", "reason": "fileTooLargeForLambda", "relativeFileKey": "/big.mcap",
               "versionId": "v1"},
              {"status": "skipped", "reason": "skippedClaimed", "relativeFileKey": "/a.csv", "versionId": "v1"}]
    write(s3, [entry(p) for p in passes])
    results = load_local("mapResults").read_map_results(s3, AUX, PREFIX)
    assert [(r["status"], r["reason"], r["relativeFileKey"], r["versionId"]) for r in results] == \
        [(p["status"], p["reason"], p["relativeFileKey"], p["versionId"]) for p in passes]


@pytest.mark.parametrize("output", ["not json", json.dumps([1]), json.dumps({"status": "weird"})])
def test_an_unreadable_output_is_a_failed_item(s3, output):
    write(s3, [entry(output)])
    result = load_local("mapResults").read_map_results(s3, AUX, PREFIX)[0]
    assert result["status"] == "failed" and result["reason"] == "mapResultUnreadable"
    assert result["relativeFileKey"] == "/f.csv"


def test_no_manifest_is_no_results(s3):
    assert load_local("mapResults").read_map_results(s3, AUX, PREFIX) == []


def test_an_oversized_result_file_raises(s3, monkeypatch):
    module = load_local("mapResults")
    write(s3, [entry(ok("/a.csv"))])
    monkeypatch.setattr(module, "RESULT_FILE_BYTES_LIMIT", 10)
    with pytest.raises(module.MapResultsInvalid):
        module.read_map_results(s3, AUX, PREFIX)
