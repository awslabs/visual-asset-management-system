#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Review Focus 3: an asset with no catalogable file (three .glb files, and an empty asset) commits a file_index
partition, an empty schema, and no failure; the next run passes the gate."""

import json

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline()


@pytest.mark.parametrize("files", [["/m/a.glb", "/m/b.glb", "/m/c.glb"], []])
def test_an_asset_with_no_catalogable_file_commits(pipeline, files):
    for key in files:
        pipeline.put(key, b"glTF")
    state = pipeline.run("exec-1")
    assert "outcome" not in state and state["commit"]["outcome"] == "committed"
    tables = pipeline.rows("TABLE#")
    assert [row["recordKey"] for row in tables] == ["TABLE#file_index"]
    created = pipeline.glue.named("batch_create_partition")
    assert len(created) == 1
    partition = created[0]["PartitionInputList"][0]
    assert partition["Values"] == [pipeline.keys.db_key("db1"), pipeline.keys.asset_key("db1", "a1")]
    location = partition["StorageDescriptor"]["Location"][len(f"s3://{BUCKET}/"):]
    parts = [o["Key"] for o in pipeline.latest(location)]
    assert parts == [location + "part-all-00000.parquet"]
    import io
    import pyarrow.parquet as pq
    body = pipeline.raw.get_object(Bucket=BUCKET, Key=parts[0])["Body"].read()
    assert pq.read_table(io.BytesIO(body)).num_rows == len(files)
    schema = json.loads(pipeline.raw.get_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json")["Body"].read())
    assert schema["schemaVersion"] == 1 and schema["tables"] == []
    record = pipeline.record()
    assert record["state"] == "enabled" and "failureReason" not in record and record.get("openRuns") == []


@pytest.mark.parametrize("files", [["/m/a.glb", "/m/b.glb", "/m/c.glb"], []])
def test_second_run_on_an_asset_with_no_catalogable_file_passes_the_gate(pipeline, files):
    for key in files:
        pipeline.put(key, b"glTF")
    pipeline.run("exec-1")
    gate = pipeline.handlers["catalogGate"].lambda_handler(pipeline.initial_state("exec-2"), None)
    assert "outcome" not in gate and "run" in gate


def test_control_a_catalog_folder_without_a_schema_is_refused(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/tables/x/a.parquet", Body=b"x")
    gate = pipeline.handlers["catalogGate"].lambda_handler(pipeline.initial_state("exec-1"), None)
    assert gate["outcome"]["error"] == "DataCatalogFolderConflict"
