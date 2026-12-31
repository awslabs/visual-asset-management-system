#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A capped run leaves files for a later run, the commit marks
the asset for the coverage check, and a follow-up run that is not forced advances past what the first committed."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit

SCHEMA = (b'{"schemaVersion": 1, "tables": [{"name": "d", "source": "extract", "format": "csv", "location": "d/", '
          b'"match": ["d/*.csv"], "columns": [{"name": "v", "type": "bigint"}]}]}')


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline(env={"DATA_CATALOG_RUN_ITEMS_MAX": "3"})


def catalogued(pipeline):
    return sorted(r["relativeFileKey"] for r in pipeline.rows("FILE#") if r.get("state", "current") == "current")


def test_two_runs_over_a_capped_asset_catalog_twice_the_cap(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    for number in range(7):
        pipeline.put(f"/d/{number}.csv", f"v\n{number}\n".encode())
    first = pipeline.run("exec-1")
    assert first["counts"]["leftForLaterRun"] == 4 and first["commit"]["outcome"] == "committed"
    assert len(catalogued(pipeline)) == 3
    # The left files are not catalogued, and the asset is marked for the coverage check (the sweep's relaunch).
    assert pipeline.record()["coverageCheckDue"] is True
    second = pipeline.run("exec-2")  # a run started by hand: reason direct, never forced
    assert second["run"]["reason"] == "direct"
    assert second["counts"]["skippedAlreadyCatalogued"] == 3 and second["counts"]["leftForLaterRun"] == 1
    assert len(catalogued(pipeline)) == 6
    third = pipeline.run("exec-3")
    assert len(catalogued(pipeline)) == 7 and third["counts"]["leftForLaterRun"] == 0


def queued(pipeline):
    import json
    bodies = []
    while True:
        got = pipeline.sqs_client.receive_message(QueueUrl=pipeline.queue, MaxNumberOfMessages=10).get("Messages", [])
        if not got:
            return bodies
        for message in got:
            bodies.append(json.loads(message["Body"]))
            pipeline.sqs_client.delete_message(QueueUrl=pipeline.queue, ReceiptHandle=message["ReceiptHandle"])


def test_a_capped_run_asks_for_the_next_run_and_the_last_run_does_not(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    for number in range(7):
        pipeline.put(f"/d/{number}.csv", f"v\n{number}\n".encode())
    pipeline.run("exec-1")
    kinds = [b["kind"] for b in queued(pipeline)]
    assert kinds.count("continueRun") == 1
    pipeline.run("exec-2")
    assert [b["kind"] for b in queued(pipeline)].count("continueRun") == 1
    pipeline.run("exec-3")  # nothing left: no continuation, so the chain ends
    assert "continueRun" not in [b["kind"] for b in queued(pipeline)]


def index_row_count(pipeline):
    import io
    import pyarrow.parquet as pq
    location = [r for r in pipeline.rows("TABLE#file_index")][0]["location"]
    total = 0
    for item in pipeline.latest(ROOT + location):
        body = pipeline.raw.get_object(Bucket=BUCKET, Key=item["Key"])["Body"].read()
        total += pq.read_table(io.BytesIO(body)).num_rows
    return total


def drive_chain(pipeline, bound):
    """Run the pipeline, then one more run for each ``continueRun`` message the commit queued, as the asset sync
    function and the launcher do, until no message is left. Returns the number of runs; fails at ``bound``."""
    runs = 1
    pipeline.run("chain-1")
    while any(b["kind"] == "continueRun" for b in queued(pipeline)):
        runs += 1
        assert runs <= bound, "the chain of continuation runs did not end"
        pipeline.run(f"chain-{runs}")
    return runs


def test_a_bulk_upload_converges_to_a_complete_index_through_a_bounded_chain(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    total, cap = 25, 3  # the real knob: DATA_CATALOG_RUN_ITEMS_MAX=3 from the fixture
    for number in range(total):
        pipeline.put(f"/d/{number:03d}.csv", f"v\n{number}\n".encode())
    runs = drive_chain(pipeline, bound=-(-total // cap) + 1)
    assert runs == -(-total // cap)
    assert len(catalogued(pipeline)) == total
    assert index_row_count(pipeline) == total


def test_a_run_without_progress_ends_the_chain_even_with_files_left(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    for number in range(5):
        pipeline.put(f"/d/{number}.csv", f"v\n{number}\n".encode())
    # Files whose extraction always fails (a ``a`` prefix sorts first, and a failing file is planned again by each
    # run): once only they are left, a run commits nothing and asks for no further run.
    for number in range(4):
        pipeline.put(f"/d/a{number}.csv", b"v\n1\n")
    extract = pipeline.handlers["extractFile"]
    original = extract.lambda_handler

    def failing(event, context):
        item = event["item"]
        if item["relativeFileKey"].startswith("/d/a"):
            return {"relativeFileKey": item["relativeFileKey"], "versionId": item["versionId"], "status": "failed",
                    "reason": "extractError", "mode": item.get("mode")}
        return original(event, context)

    extract.lambda_handler = failing
    try:
        runs = drive_chain(pipeline, bound=8)
    finally:
        extract.lambda_handler = original
    assert runs < 8  # a stuck file never loops the chain
    assert sorted(catalogued(pipeline)) == [f"/d/{n}.csv" for n in range(5)]
