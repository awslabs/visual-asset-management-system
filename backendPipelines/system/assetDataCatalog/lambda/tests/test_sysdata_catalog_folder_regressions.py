#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Regression tests for catalog folder handling, driven through the real handlers on moto: a JSON Lines
folder whose files have different key sets, an unreadable file in an inPlace Parquet folder, a failed first
commit that leaves no inPlace table behind, and a failed run that clears its reprocess marker. The Glue grant
cases are in test_sysdata_catalog_glue_grants.py."""

import io
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import client_error
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline()


def jsonl(*objects):
    return ("\n".join(json.dumps(o) for o in objects) + "\n").encode()


def parquet(rows=3):
    sink = io.BytesIO()
    pq.write_table(pa.table({"v": pa.array(list(range(rows)), pa.int64())}), sink)
    return sink.getvalue()


def table_rows(pipeline):
    return {r["recordKey"][len("TABLE#"):]: r for r in pipeline.rows("TABLE#")}


def current(pipeline):
    return {r["relativeFileKey"] for r in pipeline.rows("FILE#") if r.get("state", "current") == "current"}


def glue_name(pipeline, table):
    return f"a_{pipeline.keys.asset_key('db1', 'a1')}_{table}"


def schema_of(pipeline):
    return json.loads(pipeline.raw.get_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json")["Body"].read())


# -- JSON Lines folders with different key sets ----------------------------------------------------------------------

def test_a_json_lines_folder_with_different_key_sets_checks_every_file(pipeline):
    pipeline.put("/events/events.jsonl", jsonl({"event": "a", "kind": "x", "ok": True, "score": 1},
                                               {"event": "b", "kind": "y", "ok": False, "score": 2}))
    pipeline.put("/events/odd.jsonl", jsonl({"zzz": 1, "qqq": "w"}))
    state = pipeline.run("exec-1")
    events = [t for t in schema_of(pipeline)["tables"] if t["location"] == "events/"]
    assert events and events[0]["source"] == "inPlace"
    assert state["commit"]["outcome"] == "committed" and state["commit"]["counts"]["failed"] == 0
    assert {"/events/events.jsonl", "/events/odd.jsonl"} <= current(pipeline)
    assert pipeline.rows("FAILED#") == []


def test_an_object_without_an_optional_key_fits(pipeline):
    pipeline.put("/e/one.jsonl", jsonl({"a": 1}, {"a": 2, "b": "x"}))
    state = pipeline.run("exec-1")
    assert state["commit"]["counts"]["failed"] == 0 and "/e/one.jsonl" in current(pipeline)


def test_a_json_lines_table_no_file_fits_is_deregistered(pipeline):
    schema = {"schemaVersion": 1, "tables": [{"name": "ev", "source": "inPlace", "format": "jsonl",
                                              "location": "ev/", "match": ["ev/*.jsonl"],
                                              "columns": [{"name": "a", "type": "bigint"}]}]}
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=json.dumps(schema).encode())
    pipeline.put("/ev/x.jsonl", jsonl({"other": 1}))
    state = pipeline.run("exec-1")
    entry = {t["table"]: t for t in state["commit"]["tables"]}["ev"]
    assert entry["action"] == "deregistered" and entry["reason"] == "schemaIncompatible"
    assert glue_name(pipeline, "ev") not in pipeline.glue.tables and "ev" not in table_rows(pipeline)


# -- an unreadable file in an inferred Parquet folder ----------------------------------------------------------------

def test_an_unreadable_file_makes_an_inferred_parquet_folder_extract(pipeline):
    pipeline.put("/metrics/metrics.parquet", parquet())
    pipeline.put("/metrics/bad.parquet", b"PAR1 this is not a parquet file PAR1")
    state = pipeline.run("exec-1")
    metrics = [t for t in schema_of(pipeline)["tables"] if t["location"] == "metrics/"][0]
    assert metrics["source"] == "extract"
    location = pipeline.glue.tables[glue_name(pipeline, metrics["name"])]["StorageDescriptor"]["Location"]
    assert "/.vams-catalog/tables/" in location  # never the raw folder holding the bad file
    assert state["commit"]["outcome"] == "committed" and "/metrics/metrics.parquet" in current(pipeline)


def test_an_unreadable_file_keeps_a_user_inplace_parquet_table_unregistered(pipeline):
    schema = {"schemaVersion": 1, "tables": [{"name": "m", "source": "inPlace", "format": "parquet",
                                              "location": "m/", "match": ["m/*.parquet"],
                                              "columns": [{"name": "v", "type": "bigint"}]}]}
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=json.dumps(schema).encode())
    pipeline.put("/m/good.parquet", parquet())
    pipeline.put("/m/bad.parquet", b"PAR1 corrupt PAR1")
    first = pipeline.run("exec-1")
    entry = {t["table"]: t for t in first["commit"]["tables"]}["m"]
    assert entry["action"] == "deregistered" and entry["reason"] == "inPlaceFileUnreadable"
    assert glue_name(pipeline, "m") not in pipeline.glue.tables
    assert pipeline.record()["failureReason"] == "DataCatalogTableRegistrationFailed"
    # The bad file is left out of later plans (its marker), and the table still stays unregistered.
    second = pipeline.run("exec-2")
    assert glue_name(pipeline, "m") not in pipeline.glue.tables
    assert json.dumps(second["commit"]["tables"])
    # Fixing the file registers the table.
    pipeline.put("/m/bad.parquet", parquet(2))
    pipeline.run("exec-3")
    assert glue_name(pipeline, "m") in pipeline.glue.tables


# -- a failed first commit leaves no inPlace table -------------------------------------------------------------------

def test_a_failed_first_commit_leaves_no_inplace_table(pipeline):
    pipeline.put("/sales/s.csv", b"a,b\n1,2\n")
    pipeline.put("/bag/x.jsonl", jsonl({"k": 1}))
    pipeline.glue.file_index_location = None  # the partition swap fails after the tables were registered
    state = pipeline.run("exec-1")
    assert state["outcome"]["error"] == "DataCatalogCommitFailed"
    assert pipeline.glue.tables == {}
    pipeline.glue.file_index_location = "s3://results/file_index/"
    assert pipeline.run("exec-2")["commit"]["outcome"] == "committed" and pipeline.glue.tables


# -- a failed run clears its reprocess marker ------------------------------------------------------------------------

@pytest.mark.parametrize("marker, cleared", [("rp1", True), ("other-run", False)])
def test_a_failed_run_clears_its_reprocess_marker(pipeline, marker, cleared):
    pipeline.put("/sales/s.csv", b"a,b\n1,2\n")
    pipeline.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1",
                                   "assetId": "a1", "state": "enabled", "generation": 0,
                                   "pendingReprocessRunId": marker, "pendingReprocessSince": "2026-12-14T00:00:00Z"})
    context = {"v": 1, "reason": "reprocess", "runId": "rp1", "chunk": 0}
    pipeline.glue.fail["create_table"] = [client_error("AccessDeniedException")]
    state = pipeline.run("exec-1", context=context)
    assert state["outcome"]["status"] == "failed"
    pipeline.handlers["pipelineEnd"].lambda_handler(state, None)
    record = pipeline.record()
    assert ("pendingReprocessRunId" not in record) is cleared
