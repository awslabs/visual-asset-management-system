#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""P10b review H3 (supervisor ruling) and M2, end to end on moto: every recorded exit stamps endedAt on the run's
openRuns entry, which stays for the sweep; failed runs never lock the asset, running ones do; and rows are never
written, or are removed again, when a deregistration starts after the guard."""

import time
from unittest import mock

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import EXECUTION, RunWorld, client_error
from sysdata_catalog_pipeline_driver import Pipeline

pytestmark = pytest.mark.unit


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        p = Pipeline()
        p.put("/d/a.csv", b"v\n1\n")
        yield p


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def test_twenty_five_failed_runs_do_not_lock_the_asset(pipeline):
    for number in range(25):
        pipeline.glue.fail["batch_create_partition"] = [client_error("AccessDeniedException")]
        pipeline.glue.fail["create_table"] = [client_error("AccessDeniedException")]
        state = pipeline.run(f"exec-{number:02d}")
        assert state["outcome"]["status"] == "failed", number
    runs = pipeline.record()["openRuns"]
    assert len(runs) == 25 and all(run.get("endedAt") for run in runs)
    pipeline.glue.fail.clear()
    assert pipeline.run("exec-ok")["commit"]["outcome"] == "committed"


def test_twenty_running_runs_do_lock_the_asset(pipeline):
    gate = pipeline.handlers["catalogGate"]
    for number in range(20):
        assert "run" in gate.lambda_handler(pipeline.initial_state(f"exec-{number:02d}"), None)
    with pytest.raises(gate.catalogState.OpenRunsFull):
        gate.lambda_handler(pipeline.initial_state("exec-21"), None)


def test_a_run_older_than_the_claim_ttl_counts_as_ended(pipeline):
    gate = pipeline.handlers["catalogGate"]
    for number in range(20):
        gate.lambda_handler(pipeline.initial_state(f"exec-{number:02d}"), None)
    record = pipeline.record()
    runs = record["openRuns"]
    runs[0]["startedAt"] = int(time.time()) - gate.catalogState.CLAIM_TTL_SECONDS - 5  # an aborted or timed-out run
    pipeline.states.put_item(Item=record)
    assert "run" in gate.lambda_handler(pipeline.initial_state("exec-21"), None)


def test_pipeline_end_stamps_the_entry_on_every_end(pipeline):
    state = pipeline.gate_and_resolve("exec-1")
    end = pipeline.handlers["pipelineEnd"]
    end.lambda_handler(dict(state, error={"Error": "States.TaskFailed", "Cause": "x"}), None)
    assert pipeline.record()["openRuns"][0].get("endedAt")
    end.sfn.send_task_failure.assert_called_once()


def test_a_recorded_commit_failure_stamps_the_entry(make):
    world = make()
    world.item("/imu/a.csv")
    world.glue.fail["create_table"] = [client_error("AccessDeniedException")]
    world.commit()
    entry = [r for r in world.record()["openRuns"] if r["executionId"] == EXECUTION][0]
    assert entry.get("endedAt")


def test_a_deregistration_after_the_guard_keeps_the_rows_out(make):
    world = make()
    world.item("/imu/a.csv")
    real = world.module.guardedCommit.commit_asset_record

    def applied_then_deregistered(*args, **kwargs):
        assert real(*args, **kwargs) is True
        world.states.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                 UpdateExpression="SET #s = :d", ExpressionAttributeNames={"#s": "state"},
                                 ExpressionAttributeValues={":d": "deregistering"})
        return True
    world.module.guardedCommit.commit_asset_record = applied_then_deregistered
    result = world.commit()
    assert result["commit"]["outcome"] == "superseded"
    assert world.rows("FILE#") == [] and world.rows("TABLE#") == []


def test_a_deregistration_during_the_row_writes_removes_them(make):
    world = make()
    world.item("/imu/a.csv")
    real = world.module.guardedCommit.write_committed_rows

    def write_then_deregistered(*args, **kwargs):
        real(*args, **kwargs)
        world.states.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                 UpdateExpression="SET #s = :d", ExpressionAttributeNames={"#s": "state"},
                                 ExpressionAttributeValues={":d": "deregistering"})
    world.module.guardedCommit.write_committed_rows = write_then_deregistered
    result = world.commit()
    assert result["commit"]["outcome"] == "superseded"
    assert world.rows("FILE#") == [] and world.rows("TABLE#") == []
    assert mock is not None
