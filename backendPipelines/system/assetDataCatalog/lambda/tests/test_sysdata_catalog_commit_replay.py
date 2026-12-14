#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""P10b round 3 (live smoke E and the round-2 review): the commit's steps after the guard are replayed, a commit that
cannot finish is taken back, add-on off and on restores the Glue tables, and the Mediums and Lows of the round-2
static review. Each test fails on the round-2 code."""

import json

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import DATA, IMU, RunWorld, client_error
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline()


def committed_world(make):
    """An asset with one committed generation of ``imu`` and a staged second file."""
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.item("/imu/a.csv")
    return world


def fail_rows(world, times):
    """``write_committed_rows`` raises ``times`` times (an AccessDenied on BatchWriteItem), then works."""
    real = world.module.guardedCommit.write_committed_rows
    calls = {"n": 0}

    def write(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= times:
            raise client_error("AccessDeniedException", "BatchWriteItem")
        return real(*args, **kwargs)
    world.module.guardedCommit.write_committed_rows = write
    return calls


# -- D5 ----------------------------------------------------------------------------------------------------------

def test_a_failed_row_write_after_the_guard_is_replayed_to_completion(make):
    world = committed_world(make)
    fail_rows(world, 1)
    state = world.state()
    with pytest.raises(world.module.CommitReplayPending):
        world.commit(state)
    # The guard is applied and the lease is kept for the replay, so no other commit can take the asset in between.
    record = world.record()
    assert record["lastCatalogExecutionId"] == world.execution and record.get("commitLeaseOwner") == world.execution
    result = world.commit(state, retry=1)
    assert result["commit"]["outcome"] == "committed"
    new_folder = world.row("TABLE#imu")["location"]
    assert new_folder != "catalog/tables/imu/aaaaaaaaaaaa/" and world.row("TABLE#file_index")["partCount"] == 1
    assert {r["relativeFileKey"] for r in world.rows("FILE#")} == {"/o1.csv", "/imu/a.csv"}
    assert "commitLeaseOwner" not in world.record() and world.rows("CLAIM#") == []
    assert len(world.sqs.named("send_message")) == 1, "the delayed cleanup message is queued by the replay"


def test_a_commit_that_cannot_finish_is_taken_back(make):
    world = committed_world(make)
    old_location = world.glue.locations()
    old_row = world.row("TABLE#imu")
    generation = int(world.record()["generation"])
    fail_rows(world, 99)
    state = world.state()
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    result = world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    record = world.record()
    # The asset does not claim the run, its generation is never lowered, and the run is listed as ended.
    assert "lastCatalogExecutionId" not in record and "lastCatalogGeneration" not in record
    assert int(record["generation"]) == generation + 1 and record["coverageCheckDue"] is True
    entry = [r for r in record["openRuns"] if r["executionId"] == world.execution]
    assert len(entry) == 1 and entry[0].get("endedAt") is not None
    # Readers see the committed folders again; the rows are the committed ones.
    assert world.glue.locations() == old_location
    assert {k: v for k, v in world.row("TABLE#imu").items()} == dict(old_row)
    assert {r["relativeFileKey"] for r in world.rows("FILE#")} == {"/o1.csv"}
    assert "commitLeaseOwner" not in record and world.rows("CLAIM#") == []


def test_a_new_table_of_a_commit_taken_back_is_deleted(make):
    world = make()
    world.item("/imu/a.csv")
    fail_rows(world, 99)
    state = world.state()
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    result = world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    assert world.glue.tables == {} and world.rows("TABLE#") == [] and world.rows("FILE#") == []


def test_a_lost_cleanup_message_does_not_fail_a_committed_run(make):
    world = committed_world(make)

    def refuse(**kwargs):
        raise client_error("AccessDenied", "SendMessage")
    world.module.sqs = type("S", (), {"send_message": staticmethod(refuse)})()
    result = world.commit()
    assert result["commit"]["outcome"] == "committed" and result["commit"]["cleanupQueued"] is False
    assert world.record()["lastCatalogExecutionId"] == world.execution


def test_a_failure_after_the_rows_are_not_taken_back(make):
    """Past the rows the run is landed: the last replay raises the error instead of undoing a landed commit."""
    world = committed_world(make)
    real = world.module._put_json  # noqa: SLF001
    state = world.state()

    def put(bucket, key, value):
        if key.endswith("writes.json"):
            raise client_error("InternalError", "PutObject")
        return real(bucket, key, value)
    world.module._put_json = put  # noqa: SLF001
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    with pytest.raises(Exception) as raised:
        world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    assert not isinstance(raised.value, world.module.CommitReplayPending)
    assert world.record()["lastCatalogExecutionId"] == world.execution  # still claimed: the rows landed


def test_the_state_machine_retries_the_replay_name():
    """The retrier's error name and attempts equal the handler's (the real definition is in the jest test)."""
    import os
    import re
    from sysdata_catalog_harness import REPO_ROOT
    text = open(os.path.join(REPO_ROOT, "infra/lib/nestedStacks/addon/assetDataCatalog/catalogPipeline/"
                             "assetDataCatalog-construct.ts"), encoding="utf-8").read()
    assert 'errors: ["CommitReplayPending"]' in text
    attempts = int(re.search(r"CATALOG_COMMIT_REPLAY_ATTEMPTS = (\d+);", text).group(1))
    source = open(os.path.join(os.path.dirname(__file__), "..", "commitCatalog.py"), encoding="utf-8").read()
    assert int(re.search(r"^REPLAY_MAX_RETRIES = (\d+)$", source, re.M).group(1)) == attempts


# -- D6 ----------------------------------------------------------------------------------------------------------

IN_PLACE_SCHEMA = {"schemaVersion": 1, "tables": [
    {"name": "d", "source": "inPlace", "format": "csv", "location": "d/", "match": ["d/*.csv"],
     "csv": {"header": True}, "columns": [{"name": "a", "type": "string"}]},
    {"name": "e", "source": "extract", "format": "csv", "location": "e/", "match": ["e/*.csv"],
     "columns": [{"name": "v", "type": "bigint"}]}]}


def lose_glue(pipeline):
    """The add-on switched off deleted the Glue database: tables and partitions are gone, the rows stay."""
    pipeline.glue.tables.clear()
    pipeline.glue.partitions.clear()


def seeded(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + "catalog/schema.json", Body=json.dumps(IN_PLACE_SCHEMA).encode())
    pipeline.put("/d/a.csv", b"a\n1\n")
    pipeline.put("/e/v.csv", b"v\n1\n")
    assert pipeline.run("exec-1")["commit"]["outcome"] == "committed"
    return {name: table["StorageDescriptor"]["Location"] for name, table in pipeline.glue.tables.items()}


def test_a_run_that_changes_nothing_registers_the_tables_glue_lost(pipeline):
    before = seeded(pipeline)
    assert len(before) == 2 and pipeline.glue.partitions
    lose_glue(pipeline)
    state = pipeline.run("exec-2")
    assert state["commit"]["outcome"] == "noChange"
    assert {n: t["StorageDescriptor"]["Location"] for n, t in pipeline.glue.tables.items()} == before
    assert len(pipeline.glue.partitions) == 1  # the file_index partition is written again


def test_an_inplace_table_glue_lost_is_registered_when_the_run_has_changes(pipeline):
    before = seeded(pipeline)
    lose_glue(pipeline)
    pipeline.put("/e/w.csv", b"v\n2\n")
    state = pipeline.run("exec-2")
    assert state["commit"]["outcome"] == "committed"
    assert set(pipeline.glue.tables) == set(before)
    entries = {t["table"]: t for t in state["commit"]["tables"]}
    assert all(entries[name]["action"] == "updated" for name in entries)


def test_a_table_still_in_glue_is_not_written_again(pipeline):
    seeded(pipeline)
    pipeline.glue.calls.clear()
    pipeline.run("exec-2")
    assert pipeline.glue.named("create_table") == [] and pipeline.glue.named("update_table") == []


# -- M2 ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("reason, status, unreadable", [
    ("schemaIncompatible", "failed", True), ("emptyFile", "skipped", True), ("unreadableFile", "skipped", True),
    ("fileTooLargeForLambda", "skipped", False), ("fileTooLargeForExtractor", "skipped", False),
    ("extractLimitExceeded", "skipped", False), ("extractTimeout", "failed", False)])
def test_only_a_reason_that_proves_a_corrupt_file_takes_a_parquet_table_offline(make, reason, status, unreadable):
    world = make()
    kept = [{"status": status, "reason": reason, "mode": "inPlaceCheck", "tableNames": ["m"], "tables": []},
            {"status": "ok", "mode": "inPlaceCheck", "tableNames": ["m"], "tables": []}]
    checked = world.module._Commit._rows_by_table(None, kept)["check:m"]  # noqa: SLF001
    assert checked["anyFailed"] is unreadable


# -- L2, L9, L10 -------------------------------------------------------------------------------------------------

def test_an_inplace_table_a_killed_invocation_registered_is_deleted_when_the_asset_is_gone(make):
    class Killed(BaseException):
        pass

    world = make(tables=(IMU, DATA))
    world.item("/imu/a.csv")
    world.glue.fail["batch_create_partition"] = [Killed()]
    state = world.state()
    with pytest.raises(Killed):
        world.commit(state)
    assert any(name.endswith("_data") for name in world.glue.tables)  # the in-place table is registered
    world.asset_record(state="deregistering", openRuns=world.record()["openRuns"])
    result = world.commit(state, retry=1)
    assert result["commit"]["outcome"] == "superseded"
    assert world.glue.tables == {}


def test_a_missing_plan_object_fails_the_run_instead_of_committing_nothing(make):
    world = make()
    world.item("/imu/a.csv")
    state = world.state()
    world.raw.delete_object(Bucket="aux-bucket", Key=state["planS3Key"].split("s3://aux-bucket/", 1)[1])
    with pytest.raises(world.module.PlanObjectMissing):
        world.commit(state)
    assert world.rows("FILE#") == []


def test_the_intent_names_to_delete_are_validated(make):
    world = committed_world(make)
    fail_rows(world, 1)
    state = world.state()
    with pytest.raises(world.module.CommitReplayPending):
        world.commit(state)
    key = "pipelines/system-asset-data-catalog/exec-2/catalog-commit/intent.json"
    intent = world.aux_json(key)
    intent["deleteTables"] = ["../../x"]
    world.raw.put_object(Bucket="aux-bucket", Key=key, Body=json.dumps(intent))
    with pytest.raises(world.module.itemValidation.ResultInvalid):
        world.commit(state, retry=1)
    assert world.glue.named("delete_table") == []


# -- L4 (the Glue fake as strict as the service) -----------------------------------------------------------------

@pytest.mark.parametrize("call, kwargs", [
    ("update_partition", {"PartitionValueList": ["a", "b"]}),
    ("create_partition", {"PartitionInput": {"Values": ["a", "b"]}}),
    ("batch_update_partition", {"Entries": [{"PartitionValueList": ["a", "b"], "PartitionInput": {}}]}),
    ("batch_create_partition", {"PartitionInputList": [{"Values": ["a", "b"]}]})])
def test_the_fake_refuses_a_partition_call_on_a_table_without_a_location(make, call, kwargs):
    world = make()
    world.glue.file_index_location = None
    with pytest.raises(Exception) as raised:
        getattr(world.glue, call)(**kwargs)
    assert "InvalidInputException" in str(raised.value)


def test_the_fake_refuses_a_partition_with_the_wrong_number_of_values(make):
    world = make()
    with pytest.raises(Exception) as raised:
        world.glue.batch_create_partition(PartitionInputList=[{"Values": ["only-one"]}])
    assert "InvalidInputException" in str(raised.value)


def test_a_tampered_undo_record_cannot_write_another_attribute(make):
    world = committed_world(make)
    guarded = world.module.guardedCommit
    entry = {"executionId": world.execution, "runId": "direct", "runKey": "x", "startedAt": 2}
    with pytest.raises(ValueError):
        guarded.undo_asset_record(world.states, "db1", "a1", world.execution,
                                  {"set": {"generation": 0}, "absent": [], "openRun": entry})
    with pytest.raises(ValueError):
        guarded.undo_asset_record(world.states, "db1", "a1", world.execution,
                                  {"set": {}, "absent": ["state"], "openRun": dict(entry, executionId="other")})


# -- Round 4: D7, the undo's own failures, F15 -------------------------------------------------------------------

def run_to_undo(world, state):
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    return world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)


def deny_row_deletes(world):
    """Every DynamoDB batch write is denied from now on (the live fault of smoke F)."""
    real = world.states

    class Denied:
        def __getattr__(self, name):
            if name == "batch_writer":
                def refuse(*a, **k):
                    raise client_error("AccessDeniedException", "BatchWriteItem")
                return refuse
            return getattr(real, name)
    world.module.state_table = Denied()


def test_an_undo_whose_row_delete_is_denied_still_undoes_the_guard_and_ends_recorded(make):
    world = committed_world(make)
    fail_rows(world, 99)
    state = world.state()
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    deny_row_deletes(world)
    result = world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    record = world.record()
    assert "lastCatalogExecutionId" not in record and record["coverageCheckDue"] is True
    assert record["undoRowsIntent"].endswith("catalog-commit/intent.json")
    assert "commitLeaseOwner" not in record


def test_the_next_commit_takes_back_the_rows_an_undo_left(make):
    world = committed_world(make)
    old_row = dict(world.row("TABLE#imu"))
    real_write = world.module.guardedCommit.write_committed_rows
    fail_rows(world, 99)
    state = world.state()
    # rows partly written: a FILE# row of the run exists when the undo starts and its delete is denied
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#imu",
                                "glueTableName": old_row["glueTableName"], "source": "extract",
                                "location": "catalog/tables/imu/bbbbbbbbbbbb/", "columnsHash": "x", "partCount": 1})
    deny_row_deletes(world)
    world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    world.module.state_table = world.states
    world.module.guardedCommit.write_committed_rows = real_write
    assert "undoRowsIntent" in world.record() and world.row("TABLE#imu")["location"].endswith("bbbbbbbbbbbb/")
    # A later run (another execution) heals first: the committed TABLE# row is back and the marker is gone.
    world.module._Commit(world.state(), 0)._heal_undone_rows(world.record())  # noqa: SLF001
    assert "undoRowsIntent" not in world.record()
    assert dict(world.row("TABLE#imu"))["location"] == old_row["location"]


def test_an_undo_that_cannot_be_trusted_finishes_forward_as_a_recorded_exit(make):
    """Appended parts no longer tracked (the old CommitUndoRefused): the run is finished forward, never raised."""
    world = committed_world(make)
    fail_rows(world, 3)  # the run and its two replays fail; the finish-forward row write then works
    state = world.state()
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    key = "pipelines/system-asset-data-catalog/exec-2/catalog-commit/intent.json"
    intent = world.aux_json(key)
    intent["appendTables"] = ["imu"]  # the run is not in appendPendingRunIds
    world.raw.put_object(Bucket="aux-bucket", Key=key, Body=json.dumps(intent))
    result = world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    assert result["commit"]["outcome"] == "committed"
    assert world.record()["lastCatalogExecutionId"] == world.execution


def test_an_undo_refused_that_cannot_finish_forward_is_a_recorded_failure(make):
    world = committed_world(make)
    fail_rows(world, 99)
    state = world.state()
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    key = "pipelines/system-asset-data-catalog/exec-2/catalog-commit/intent.json"
    intent = world.aux_json(key)
    intent["appendTables"] = ["imu"]
    world.raw.put_object(Bucket="aux-bucket", Key=key, Body=json.dumps(intent))
    result = world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    assert world.record()["coverageCheckDue"] is True


@pytest.mark.parametrize("mutate", [
    lambda b: b["set"].update(state="deregistered"),
    lambda b: b["set"].update(schemaHash=["x"]),
    lambda b: b["set"].update(lastCatalogGeneration=True),
    lambda b: b["set"].update(failureReason="NotACode"),
    lambda b: b["set"].update(generation=0),
    lambda b: b["absent"].append("openRuns"),
    lambda b: b["openRun"].update(executionId="other"),
    lambda b: b["tables"]["imu"].update(location="../../x/"),
    lambda b: b["tables"]["imu"].update(extra="x"),
    lambda b: b["tables"]["imu"].update(recordKey="TABLE#logs"),
    lambda b: b["tables"]["imu"].update(glueTableName="a_x_imu"),
    lambda b: b["tables"]["imu"]["glueTableInput"]["StorageDescriptor"].update(Location="s3://other/x/")])
def test_a_tampered_undo_snapshot_is_refused_and_writes_nothing(make, mutate):
    world = committed_world(make)
    fail_rows(world, 3)
    state = world.state()
    for retry in range(world.module.REPLAY_MAX_RETRIES):
        with pytest.raises(world.module.CommitReplayPending):
            world.commit(state, retry=retry)
    key = "pipelines/system-asset-data-catalog/exec-2/catalog-commit/intent.json"
    intent = world.aux_json(key)
    mutate(intent["before"])
    world.raw.put_object(Bucket="aux-bucket", Key=key, Body=json.dumps(intent))
    result = world.commit(state, retry=world.module.REPLAY_MAX_RETRIES)
    # Not undone with the tampered values: finished forward from the validated rows, the claim stays the run's.
    assert result["commit"]["outcome"] == "committed"
    assert world.record()["lastCatalogExecutionId"] == world.execution and world.record()["state"] == "enabled"
    assert "undoRowsIntent" not in world.record()


def test_the_report_names_the_tables_a_healing_run_registered_again(pipeline):
    seeded(pipeline)
    lose_glue(pipeline)
    state = pipeline.run("exec-2")
    assert state["commit"]["outcome"] == "noChange"
    entries = {t["table"]: t for t in state["commit"]["tables"]}
    assert set(entries) == {"d", "e"} and all(t["action"] == "updated" for t in entries.values())
