#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""P10b review H2: a table Glue refuses (its table quota, or its input) leaves no current FILE# row for the files of
that table and no file_index row naming it, so a later run catalogs those files once Glue accepts the table."""

import io
import json

import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import client_error
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit

SCHEMA = json.dumps({"schemaVersion": 1, "tables": [
    {"name": "imu", "source": "extract", "format": "csv", "location": "imu/", "match": ["imu/*.csv"],
     "columns": [{"name": "v", "type": "bigint"}]},
    {"name": "logs", "source": "extract", "format": "csv", "location": "logs/", "match": ["logs/*.csv"],
     "columns": [{"name": "v", "type": "bigint"}]}]}).encode()


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        p = Pipeline()
        p.raw.put_object(Bucket=BUCKET, Key=ROOT + "catalog/schema.json", Body=SCHEMA)
        p.put("/imu/a.csv", b"v\n1\n")
        p.put("/logs/l.csv", b"v\n2\n")
        yield p


def logs_name(pipeline):
    return f"a_{pipeline.keys.asset_key('db1', 'a1')}_logs"


def refuse_logs(pipeline, code):
    real = pipeline.glue.create_table

    def create(**kwargs):
        if kwargs["TableInput"]["Name"] == logs_name(pipeline):
            pipeline.glue.calls.append(("create_table", kwargs))
            raise client_error(code)
        return real(**kwargs)
    pipeline.glue.create_table = create
    return real


def index_rows(pipeline):
    row = pipeline.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#file_index"},
                                   ConsistentRead=True)["Item"]
    key = ROOT + row["location"] + "part-all-00000.parquet"
    return pq.read_table(io.BytesIO(pipeline.raw.get_object(Bucket=BUCKET, Key=key)["Body"].read())).to_pylist()


@pytest.mark.parametrize("code, reason", [("ResourceNumberLimitExceededException", "glueTableQuotaExceeded"),
                                          ("InvalidInputException", "glueTableInputRejected")])
def test_a_refused_table_leaves_no_current_row_and_a_later_run_catalogs_it(pipeline, code, reason):
    real = refuse_logs(pipeline, code)
    first = pipeline.run("exec-1")
    assert first["commit"]["outcome"] == "committed" and "outcome" not in first
    entries = {t["table"]: t for t in first["commit"]["tables"]}
    assert entries["logs"]["action"] == "failed" and entries["logs"]["reason"] == reason
    current = {r["relativeFileKey"] for r in pipeline.rows("FILE#") if r.get("state", "current") == "current"}
    assert current == {"/imu/a.csv"}
    assert logs_name(pipeline) not in pipeline.glue.tables
    assert all("logs" not in (row["table_names"] or []) for row in index_rows(pipeline))
    assert pipeline.record()["failureReason"] == "DataCatalogTableRegistrationFailed"
    # The write list names no object of the refused table's run folder.
    writes = pipeline.aux_json(first["commit"]["writesS3Key"])
    assert not any("/catalog/tables/logs/" in w["key"] for w in writes)
    # Glue accepts the table again: a later run that is not forced catalogs the file.
    pipeline.glue.create_table = real
    second = pipeline.run("exec-2")
    assert second["commit"]["outcome"] == "committed"
    current = {r["relativeFileKey"] for r in pipeline.rows("FILE#") if r.get("state", "current") == "current"}
    assert current == {"/imu/a.csv", "/logs/l.csv"} and logs_name(pipeline) in pipeline.glue.tables
    assert any("logs" in (row["table_names"] or []) for row in index_rows(pipeline))
    assert "failureReason" not in pipeline.record()
