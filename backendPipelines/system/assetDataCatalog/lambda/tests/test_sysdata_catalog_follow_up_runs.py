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
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + "catalog/schema.json", Body=SCHEMA)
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
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + "catalog/schema.json", Body=SCHEMA)
    for number in range(7):
        pipeline.put(f"/d/{number}.csv", f"v\n{number}\n".encode())
    pipeline.run("exec-1")
    kinds = [b["kind"] for b in queued(pipeline)]
    assert kinds.count("continueRun") == 1
    pipeline.run("exec-2")
    assert [b["kind"] for b in queued(pipeline)].count("continueRun") == 1
    pipeline.run("exec-3")  # nothing left: no continuation, so the chain ends
    assert "continueRun" not in [b["kind"] for b in queued(pipeline)]
