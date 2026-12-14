#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Review Focus 2 (C10), the whole run: degenerate files beside a good one go through every step on moto; the run
commits, writes no status file, and the report lists each degenerate file with its reason."""

import json

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_extract_world import real_mcap
from sysdata_catalog_fixtures import csv_bytes
from sysdata_catalog_pipeline_driver import AUX, BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit

SCHEMA = json.dumps({"schemaVersion": 1, "tables": [
    {"name": "runs", "source": "extract", "format": "csv", "location": "data/", "match": ["data/*.csv"],
     "columns": [{"name": "id", "type": "bigint"}, {"name": "value", "type": "bigint"}]},
    {"name": "m", "source": "extract", "format": "mcap", "location": "data/", "match": ["data/*.mcap"],
     "topics": ["/imu"]}]}).encode()


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline()


def test_degenerate_files_run_commits_and_reports_skips(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + "catalog/schema.json", Body=SCHEMA)
    pipeline.put("/data/good.csv", csv_bytes(["id", "value"], [["1", "2"]]))
    pipeline.put("/data/empty.csv", b"")
    pipeline.put("/data/ragged.csv", b"id,value\n1,2\n3\n")
    mcap = real_mcap([("/imu", "Blob", "", b"", [(1, b"\x01")])])
    pipeline.put("/data/truncated.mcap", mcap[:-20])
    state = pipeline.run("exec-1", report=True)
    assert state["commit"]["outcome"] == "committed" and "outcome" not in state
    results = state["outputS3AssetResultsPath"].split(f"s3://{AUX}/", 1)[1]
    names = [o["Key"][len(results):] for o in
             pipeline.raw.list_objects_v2(Bucket=AUX, Prefix=results).get("Contents") or []]
    assert "execution.status.json" not in names and "data-catalog-catalog-report.json" in names
    report = json.loads(pipeline.raw.get_object(Bucket=AUX, Key=results + "data-catalog-catalog-report.json")
                        ["Body"].read())
    pairs = {(e["relativeFileKey"], e["reason"]) for e in report["skipped"]}
    assert {("/data/empty.csv", "emptyFile"), ("/data/ragged.csv", "csvRaggedRows"),
            ("/data/truncated.mcap", "truncatedContainer")} <= pairs
    assert report["files"]["failed"] == 0
    runs = next(t for t in report["tables"] if t["table"] == "runs")
    assert runs["action"] == "updated" and runs["rows"] == 1
    assert pipeline.record().get("failureReason") is None
