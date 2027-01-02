# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The queue promoter and sweeper against moto's DynamoDB, with Step Functions and S3 stubbed.

Covers the abort race both ways (abort wins the queued row; the promoter wins it and the abort lands before
the ARN is written), the cap, release on a status-change event, the sweeper's reclaim and re-drive, and a
queued run that outlives maxQueueWaitHours."""

import os
import time

import boto3
from botocore.exceptions import ClientError
import pytest
from moto import mock_aws

from backend.backend.common.workflows import executionQueue as eq
from backend.backend.common.workflows import executionRecords as er
from backend.backend.handlers.workflows import executionQueuePromoter as p  # noqa: E402

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
SORT = "workflowDatabaseId:workflowId"
CAP_ENV = {eq.ENV_ENABLED: "true", eq.ENV_MAX_IN_FLIGHT: "2", eq.ENV_SYSTEM_MAX_IN_FLIGHT: "2",
           eq.ENV_MAX_QUEUED: "50", eq.ENV_MAX_WAIT_HOURS: "24"}


class FakeSfn:
    def __init__(self):
        self.started, self.stopped, self.ended = [], [], set()
        self.described, self.describe_error, self.start_error = [], None, None

    def start_execution(self, stateMachineArn, name, input):  # noqa: N803
        if self.start_error:
            raise self.start_error
        self.started.append(name)
        return {"executionArn": f"arn:exec:{name}"}

    def stop_execution(self, executionArn, **kwargs):  # noqa: N803
        self.stopped.append(executionArn)

    def describe_execution(self, executionArn):  # noqa: N803
        self.described.append(executionArn)
        if self.describe_error:
            raise self.describe_error
        return {"status": "SUCCEEDED" if executionArn in self.ended else "RUNNING"}


class FakeEvents:
    def __init__(self):
        self.entries = []

    def put_events(self, Entries):  # noqa: N803
        self.entries.extend(Entries)
        return {"FailedEntryCount": 0}


@pytest.fixture
def env(monkeypatch):
    for key, value in CAP_ENV.items():
        monkeypatch.setenv(key, value)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        queue = ddb.create_table(
            TableName="queue", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "lane", "KeyType": "HASH"}, {"AttributeName": "sortKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "lane", "AttributeType": "S"},
                                  {"AttributeName": "sortKey", "AttributeType": "S"}])
        main = ddb.create_table(
            TableName="main", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                       {"AttributeName": SORT, "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "workflowExecutionId", "AttributeType": "S"},
                                  {"AttributeName": SORT, "AttributeType": "S"}])
        pipelines = ddb.create_table(
            TableName="pipelines", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pipelineExecutionId", "KeyType": "HASH"},
                       {"AttributeName": "workflowExecutionId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pipelineExecutionId", "AttributeType": "S"},
                                  {"AttributeName": "workflowExecutionId", "AttributeType": "S"}],
            GlobalSecondaryIndexes=[{"IndexName": "PipelineExecByWorkflowExecGSI",
                                     "KeySchema": [{"AttributeName": "workflowExecutionId", "KeyType": "HASH"}],
                                     "Projection": {"ProjectionType": "ALL"}}])
        monkeypatch.setattr(p, "dynamodb", ddb)
        monkeypatch.setattr(p, "_tables", {"queue": "queue", "main": "main", "locks": "locks",
                                           "inputs": "inputs", "workflows": "workflows", "pipelines": "pipelines"})
        sfn = FakeSfn()
        monkeypatch.setattr(p, "sfn", sfn)
        events = FakeEvents()
        monkeypatch.setattr(p, "events_client", events)
        monkeypatch.setattr(p, "orchestration_bus_arn", "arn:bus")
        monkeypatch.setattr(p, "orchestration_event_source_prefix", "vams.test")
        released_locks = []
        monkeypatch.setattr(p, "_release_locks", lambda eid, item: released_locks.append((eid, item.get("workflowId"))))
        p.pipelines_table, p.events = pipelines, events
        yield p, queue, main, sfn, released_locks


def _launch(queue, main, execution_id, group="A", stamp="2026-12-23T00:00:00Z"):
    """What executeWorkflow writes for a run that has to wait."""
    key = eq.enqueue(queue, eq.LANE_USER, group, execution_id, 50,
                     {"stateMachineArn": "arn:sm", "sfnInput": "{}", "workflowDatabaseId": "db", "workflowId": "wf",
                      "firstPipelineExecutionId": f"P0-{execution_id}"}, stamp, 86400)
    p.pipelines_table.put_item(Item={"pipelineExecutionId": f"P0-{execution_id}", "workflowExecutionId": execution_id,
                                     "executionStatus": "NEW"})
    p.pipelines_table.put_item(Item={"pipelineExecutionId": f"P1-{execution_id}", "workflowExecutionId": execution_id,
                                     "executionStatus": "NEW"})
    main.put_item(Item={"workflowExecutionId": execution_id, SORT: "db:wf", "workflowDatabaseId": "db",
                        "workflowId": "wf", "executionStatus": "QUEUED", "workflow_execution_arn": "",
                        "queueLane": eq.LANE_USER, "queueKey": key})
    return key


def _status(main, execution_id):
    return main.get_item(Key={"workflowExecutionId": execution_id, SORT: "db:wf"})["Item"]


@pytest.mark.unit
class TestPromotion:
    def test_the_cap_holds_and_a_release_starts_the_next_run(self, env):
        p, queue, main, sfn, _ = env
        for i in range(5):
            _launch(queue, main, f"E{i}", group=f"G{i}")
        p.lambda_handler({"action": "promote"}, None)
        assert sfn.started == ["E0", "E1"]
        assert _status(main, "E0")["executionStatus"] == "RUNNING"
        assert _status(main, "E0")["workflow_execution_arn"] == "arn:exec:E0"
        assert _status(main, "E2")["executionStatus"] == "QUEUED"
        event = {"source": "aws.states", "detail-type": "Step Functions Execution Status Change",
                 "detail": {"name": "E0", "status": "SUCCEEDED", "executionArn": "arn:exec:E0"}}
        p.lambda_handler(event, None)
        assert sfn.started == ["E0", "E1", "E2"]
        counter = eq.get_counter(queue, eq.LANE_USER)
        assert (counter["inFlight"], counter["queued"]) == (2, 2)

    def test_a_throttled_start_is_tried_again_inline(self, env, monkeypatch):
        p, queue, main, sfn, _ = env
        monkeypatch.setattr(p.time, "sleep", lambda _s: None)
        real = sfn.start_execution
        calls = []

        def flaky(stateMachineArn, name, input):  # noqa: N803
            calls.append(name)
            if len(calls) < 3:
                raise ClientError({"Error": {"Code": "ThrottlingException"}}, "StartExecution")
            return real(stateMachineArn, name, input)

        monkeypatch.setattr(sfn, "start_execution", flaky)
        _launch(queue, main, "E0")
        p.lambda_handler({"action": "promote"}, None)
        assert len(calls) == 3 and sfn.started == ["E0"]
        assert _status(main, "E0")["executionStatus"] == "RUNNING"

    def test_a_run_stopped_outside_vams_releases_its_locks_with_its_slot(self, env):
        p, queue, main, sfn, released_locks = env
        _launch(queue, main, "E0")
        p.lambda_handler({"action": "promote"}, None)
        event = {"source": "aws.states", "detail-type": "Step Functions Execution Status Change",
                 "detail": {"name": "E0", "status": "ABORTED", "executionArn": "arn:exec:E0"}}
        p.lambda_handler(event, None)
        assert released_locks == [("E0", "wf")]

    def test_a_successful_run_leaves_its_locks_to_the_output_finalizer(self, env):
        p, queue, main, sfn, released_locks = env
        _launch(queue, main, "E0")
        p.lambda_handler({"action": "promote"}, None)
        event = {"source": "aws.states", "detail-type": "Step Functions Execution Status Change",
                 "detail": {"name": "E0", "status": "SUCCEEDED", "executionArn": "arn:exec:E0"}}
        p.lambda_handler(event, None)
        assert released_locks == []

    def test_a_status_change_for_a_run_with_no_slot_changes_nothing(self, env):
        p, queue, main, sfn, _ = env
        event = {"source": "aws.states", "detail-type": "Step Functions Execution Status Change",
                 "detail": {"name": "other", "status": "FAILED", "executionArn": "arn"}}
        p.lambda_handler(event, None)
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_a_queued_row_with_no_record_is_left_for_the_launch_then_dropped(self, env):
        p, queue, main, sfn, _ = env
        key = eq.enqueue(queue, eq.LANE_USER, "A", "NOREC", 50, {"workflowDatabaseId": "db", "workflowId": "wf"},
                         er.iso_now(), 86400)
        p.lambda_handler({"action": "promote"}, None)
        assert sfn.started == [] and len(eq.list_queued(queue, eq.LANE_USER)) == 1
        queue.delete_item(Key={"lane": eq.LANE_USER, "sortKey": key})
        key = eq.enqueue(queue, eq.LANE_USER, "A", "OLD", 50, {"workflowDatabaseId": "db", "workflowId": "wf"},
                         "2020-01-01T00:00:00Z", 86400)
        p.lambda_handler({"action": "promote"}, None)
        assert eq.list_queued(queue, eq.LANE_USER) == []

    def test_a_disabled_queue_does_nothing(self, env, monkeypatch):
        p, queue, main, sfn, _ = env
        _launch(queue, main, "E0")
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        assert p.lambda_handler({"action": "promote"}, None)["handled"] is False
        assert sfn.started == []


@pytest.mark.unit
class TestAbortRace:
    def test_abort_before_promotion_means_the_run_never_starts(self, env):
        p, queue, main, sfn, _ = env
        key = _launch(queue, main, "E0")
        assert eq.abort_queued(queue, eq.LANE_USER, key)
        main.update_item(Key={"workflowExecutionId": "E0", SORT: "db:wf"},
                         UpdateExpression="SET executionStatus = :a", ExpressionAttributeValues={":a": "ABORTED"})
        p.lambda_handler({"action": "promote"}, None)
        assert sfn.started == []
        assert eq.get_counter(queue, eq.LANE_USER) == {"inFlight": 0, "queued": 0, "vclock": 0}

    def test_abort_during_the_claim_stops_the_run_and_frees_the_slot(self, env, monkeypatch):
        p, queue, main, sfn, released_locks = env
        _launch(queue, main, "E0")
        real_start = p.sfn.start_execution

        def start_then_abort(**kwargs):
            # The abort lost the queued row to the promoter, then set the flag before the ARN is written.
            main.update_item(Key={"workflowExecutionId": "E0", SORT: "db:wf"},
                             UpdateExpression="SET abortRequested = :t", ExpressionAttributeValues={":t": True})
            return real_start(**kwargs)

        monkeypatch.setattr(sfn, "start_execution", start_then_abort)
        p.lambda_handler({"action": "promote"}, None)
        assert sfn.stopped == ["arn:exec:E0"]
        row = _status(main, "E0")
        assert row["executionStatus"] == "ABORTED"
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0
        assert [e for e, _ in released_locks] == ["E0"]

    def test_a_run_aborted_by_flag_before_the_claim_is_not_started(self, env):
        p, queue, main, sfn, released_locks = env
        _launch(queue, main, "E0")
        main.update_item(Key={"workflowExecutionId": "E0", SORT: "db:wf"},
                         UpdateExpression="SET abortRequested = :t", ExpressionAttributeValues={":t": True})
        p.lambda_handler({"action": "promote"}, None)
        assert sfn.started == []
        assert eq.list_queued(queue, eq.LANE_USER) == []


@pytest.mark.unit
class TestSweeper:
    def _running(self, queue, main, sfn, execution_id, age=600, status="RUNNING", arn=True):
        assert eq.try_acquire_slot(queue, eq.LANE_USER, None, execution_id, 86400,
                                   now=int(time.time()) - age)
        main.put_item(Item={"workflowExecutionId": execution_id, SORT: "db:wf", "workflowDatabaseId": "db",
                            "workflowId": "wf", "executionStatus": status,
                            "workflow_execution_arn": f"arn:exec:{execution_id}" if arn else ""})

    def test_a_run_ended_outside_vams_gives_its_slot_back(self, env):
        p, queue, main, sfn, _ = env
        self._running(queue, main, sfn, "R1")
        sfn.ended.add("arn:exec:R1")
        results = p.sweep(eq.config_from_env())
        assert results[eq.LANE_USER]["reclaimed"] == 1
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_a_running_run_keeps_its_slot_and_a_young_slot_is_not_judged(self, env):
        p, queue, main, sfn, _ = env
        self._running(queue, main, sfn, "R1")
        self._running(queue, main, sfn, "R2", age=10, status="RUNNING")
        sfn.ended.add("arn:exec:R2")
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 0
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 2

    def test_a_terminal_record_frees_a_leaked_slot_and_the_counter_is_rebuilt(self, env):
        p, queue, main, sfn, _ = env
        self._running(queue, main, sfn, "R1", status="SUCCEEDED")
        queue.update_item(Key={"lane": eq.LANE_USER, "sortKey": "COUNTER"},
                          UpdateExpression="SET inFlight = :v", ExpressionAttributeValues={":v": 7})
        p.sweep(eq.config_from_env())
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_a_slot_with_no_record_is_released_after_the_grace_period(self, env):
        p, queue, main, sfn, _ = env
        assert eq.try_acquire_slot(queue, eq.LANE_USER, None, "GHOST", 86400, now=int(time.time()) - 900)
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 1

    def test_a_claimed_run_that_never_started_is_started_again(self, env):
        p, queue, main, sfn, _ = env
        key = _launch(queue, main, "E0")
        row = eq.list_queued(queue, eq.LANE_USER)[0]
        assert eq.promote(queue, eq.LANE_USER, 5, key, "E0", 86400, now=int(time.time()) - 900,
                          extra={k: row[k] for k in p.SLOT_ROW_FIELDS if k in row}) == eq.PROMOTED
        p.sweep(eq.config_from_env())
        assert sfn.started == ["E0"]
        assert _status(main, "E0")["executionStatus"] == "RUNNING"

    def test_a_run_queued_longer_than_the_limit_ends_timed_out(self, env):
        p, queue, main, sfn, released_locks = env
        _launch(queue, main, "E0", stamp="2020-01-01T00:00:00Z")
        results = p.sweep(eq.config_from_env())
        assert results[eq.LANE_USER]["expired"] == 1
        assert _status(main, "E0")["executionStatus"] == "TIMED_OUT"
        assert [e for e, _ in released_locks] == ["E0"]
        assert eq.get_counter(queue, eq.LANE_USER)["queued"] == 0


def _pipeline_status(pid, eid):
    return p.pipelines_table.get_item(Key={"pipelineExecutionId": pid, "workflowExecutionId": eid})["Item"]


@pytest.mark.unit
class TestRunsThePromoterEnds:
    def test_a_started_run_starts_its_first_pipeline_row(self, env):
        _p, queue, main, sfn, _ = env
        _launch(queue, main, "E0")
        p.lambda_handler({"action": "promote"}, None)
        assert _pipeline_status("P0-E0", "E0")["executionStatus"] == "RUNNING"
        assert _pipeline_status("P0-E0", "E0").get("executionStartDate")
        assert _pipeline_status("P1-E0", "E0")["executionStatus"] == "NEW"

    def test_a_run_timed_out_in_the_queue_ends_its_pipeline_rows_and_is_announced(self, env):
        _p, queue, main, sfn, released = env
        _launch(queue, main, "E0", stamp="2020-01-01T00:00:00Z")
        p.sweep(eq.config_from_env())
        assert {_pipeline_status(pid, "E0")["executionStatus"] for pid in ("P0-E0", "P1-E0")} == {"TIMED_OUT"}
        assert len(p.events.entries) == 1 and "TIMED_OUT" in p.events.entries[0]["Detail"]
        assert released == [("E0", "wf")]

    def test_a_run_aborted_while_being_started_is_finished_and_announced(self, env, monkeypatch):
        _p, queue, main, sfn, _ = env
        _launch(queue, main, "E0")
        real_start = sfn.start_execution

        def start_then_abort(**kwargs):
            main.update_item(Key={"workflowExecutionId": "E0", SORT: "db:wf"},
                             UpdateExpression="SET abortRequested = :t", ExpressionAttributeValues={":t": True})
            return real_start(**kwargs)

        monkeypatch.setattr(sfn, "start_execution", start_then_abort)
        p.lambda_handler({"action": "promote"}, None)
        assert _pipeline_status("P0-E0", "E0")["executionStatus"] == "ABORTED"
        assert len(p.events.entries) == 1

    def test_a_run_with_no_stored_input_fails_and_frees_its_slot(self, env):
        _p, queue, main, sfn, released = env
        key = eq.enqueue(queue, eq.LANE_USER, "A", "E9", 50, {"stateMachineArn": "arn:sm", "workflowDatabaseId": "db",
                                                               "workflowId": "wf"}, "2026-12-23T00:00:00Z", 86400)
        main.put_item(Item={"workflowExecutionId": "E9", SORT: "db:wf", "workflowDatabaseId": "db", "workflowId": "wf",
                            "executionStatus": "QUEUED", "workflow_execution_arn": "", "queueLane": eq.LANE_USER,
                            "queueKey": key})
        p.lambda_handler({"action": "promote"}, None)
        assert _status(main, "E9")["executionStatus"] == "FAILED"
        assert sfn.started == [] and eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_an_orphan_drop_releases_the_runs_locks(self, env):
        _p, queue, main, sfn, released = env
        eq.enqueue(queue, eq.LANE_USER, "A", "ORPH", 50, {"workflowDatabaseId": "db", "workflowId": "wf"},
                   "2020-01-01T00:00:00Z", 86400)
        p.lambda_handler({"action": "promote"}, None)
        assert ("ORPH", "wf") in released


@pytest.mark.unit
class TestBounds:
    def test_only_the_lease_holder_promotes(self, env):
        _p, queue, main, sfn, _ = env
        _launch(queue, main, "E0")
        assert eq.acquire_promoter_lease(queue, eq.LANE_USER, "someone-else")
        result = p.lambda_handler({"action": "promote"}, None)
        assert sfn.started == [] and eq.LANE_USER not in result["promotedLanes"]
        eq.release_promoter_lease(queue, eq.LANE_USER, "someone-else")
        p.lambda_handler({"action": "promote"}, None)
        assert sfn.started == ["E0"]

    def test_an_expired_lease_is_taken_over(self, env):
        _p, queue, main, sfn, _ = env
        assert eq.acquire_promoter_lease(queue, eq.LANE_USER, "dead", now=int(time.time()) - 600)
        assert eq.acquire_promoter_lease(queue, eq.LANE_USER, "alive")

    def test_young_rows_with_no_record_end_the_pass(self, env, monkeypatch):
        _p, queue, main, sfn, _ = env
        for i in range(3):
            eq.enqueue(queue, eq.LANE_USER, f"G{i}", f"Y{i}", 50, {"workflowDatabaseId": "db", "workflowId": "wf"},
                       er.iso_now(), 86400)
        reads = []
        real = p._main_row
        monkeypatch.setattr(p, "_main_row", lambda *a, **k: reads.append(a[0]) or real(*a, **k))
        p.promote_lane(eq.LANE_USER, eq.config_from_env(), time.monotonic() + 30)
        assert len(reads) == 3

    def test_the_sweep_describes_a_bounded_number_of_slots(self, env, monkeypatch):
        _p, queue, main, sfn, _ = env
        monkeypatch.setattr(p, "MAX_SWEEP_DESCRIBES_PER_LANE", 2)
        for i in range(5):
            TestSweeper()._running(queue, main, sfn, f"R{i}")
        p.sweep(eq.config_from_env())
        assert len(sfn.described) == 2

    def test_the_describe_window_moves_so_no_old_row_is_starved(self, env, monkeypatch):
        _p, queue, main, sfn, _ = env
        monkeypatch.setattr(p, "MAX_SWEEP_DESCRIBES_PER_LANE", 2)
        for i in range(5):
            TestSweeper()._running(queue, main, sfn, f"R{i}", age=600 - i)
        now = int(time.time())
        for minute in range(3):
            p._reclaim_slots(eq.LANE_USER, now=now + 60 * minute)
        assert {a.rsplit(":", 1)[-1] for a in sfn.described} == {f"R{i}" for i in range(5)}


@pytest.mark.unit
class TestWake:
    """Lane L D1: a slot freed while the promoter runs is filled by that invocation; a woken promoter clears
    the lane's wake so the next release can wake it again."""

    def test_a_slot_freed_during_the_pass_is_filled_in_the_same_invocation(self, env, monkeypatch):
        _p, queue, main, sfn, _ = env
        for i in range(4):
            _launch(queue, main, f"E{i}", group=f"G{i}")
        real = p.promote_lane
        passes = []

        def pass_then_a_run_ends(lane, cfg, deadline):
            counts = real(lane, cfg, deadline)
            if lane == eq.LANE_USER and not passes:
                # The end-state step of E0 frees its slot while this pass holds the lease; its wake is
                # refused because this invocation's wake row is still there.
                eq.wake_promoter(queue, lane, invoke=lambda n, pl: pytest.fail("not coalesced"))
                assert eq.release_slot(queue, "E0", lane)
            passes.append(lane)
            return counts
        monkeypatch.setattr(p, "promote_lane", pass_then_a_run_ends)
        monkeypatch.setenv(eq.ENV_PROMOTER_FUNCTION, "promoter-fn")
        queue.put_item(Item={"lane": eq.LANE_USER, "sortKey": eq.WAKE_SORT_KEY, "at": int(time.time())})
        p.lambda_handler({"action": "promote", "source": "release", "lane": eq.LANE_USER}, None)
        assert sfn.started == ["E0", "E1", "E2"]
        assert "Item" not in queue.get_item(Key={"lane": eq.LANE_USER, "sortKey": eq.WAKE_SORT_KEY})

    def test_the_rounds_are_bounded_when_rows_stay_young(self, env, monkeypatch):
        _p, queue, main, sfn, _ = env
        eq.enqueue(queue, eq.LANE_USER, "G", "YOUNG", 50, {"workflowDatabaseId": "db", "workflowId": "wf"},
                   er.iso_now(), 86400)
        calls = []
        real = p.promote_lane
        monkeypatch.setattr(p, "promote_lane", lambda *a: calls.append(a[0]) or real(*a))
        p.lambda_handler({"action": "promote"}, None)
        assert calls.count(eq.LANE_USER) == p.MAX_PROMOTE_ROUNDS


SM_VERSIONED = "arn:aws:states:us-east-1:111111111111:stateMachine:vams-qw-preview7d242e9b:1"
SM_ALIAS = "arn:aws:states:us-east-1:111111111111:stateMachine:vams-qw-preview7d242e9b:live"
SM_PLAIN = "arn:aws:states:us-east-1:111111111111:stateMachine:vams-qw-preview7d242e9b"
EXEC_ARN = "arn:aws:states:us-east-1:111111111111:execution:vams-qw-preview7d242e9b:{}"


def _claimed(queue, main, execution_id, state_machine_arn, status="RUNNING", arn="", age=7200, **slot_extra):
    """A slot row as promotion writes it (state machine ARN on the row), and the run's main row."""
    assert eq.promote(queue, eq.LANE_USER, None,
                      eq.enqueue(queue, eq.LANE_USER, "G", execution_id, 50, {}, "2026-12-23T00:00:00Z", 86400),
                      execution_id, 86400, now=int(time.time()) - age,
                      extra={"stateMachineArn": state_machine_arn, "workflowDatabaseId": "db",
                             "workflowId": "wf", **slot_extra}) == eq.PROMOTED
    main.put_item(Item={"workflowExecutionId": execution_id, SORT: "db:wf", "workflowDatabaseId": "db",
                        "workflowId": "wf", "executionStatus": status, "workflow_execution_arn": arn})


class _LogCapture:
    def __init__(self):
        self.lines = []

    def _add(self, message, *args, **kwargs):
        self.lines.append(str(message))

    info = warning = error = exception = debug = _add

    @property
    def text(self):
        return "\n".join(self.lines)


@pytest.fixture
def caplog(monkeypatch):
    """The module loggers are not propagating loggers: record their calls instead."""
    capture = _LogCapture()
    monkeypatch.setattr(p, "logger", capture)
    monkeypatch.setattr(eq, "logger", capture)
    return capture


@pytest.mark.unit
class TestSlotLeakD7:
    """In-dev D7: slots of ended runs stayed for hours, their state machine ARN carrying a version."""

    @pytest.mark.parametrize("state_machine_arn", [SM_VERSIONED, SM_ALIAS, SM_PLAIN])
    def test_the_execution_arn_drops_a_version_or_alias(self, state_machine_arn):
        assert eq.execution_arn_for(state_machine_arn, "E1") == EXEC_ARN.format("E1")
        assert eq.execution_id_from_arn(EXEC_ARN.format("E1")) == "E1"
        assert eq.execution_arn_for("", "E1") == "" and eq.execution_arn_for("arn:sm", "E1") == ""

    @pytest.mark.parametrize("state_machine_arn", [SM_VERSIONED, SM_ALIAS])
    def test_a_running_main_row_with_no_arn_is_judged_by_the_derived_execution_arn(self, env, state_machine_arn):
        _p, queue, main, sfn, _ = env
        _claimed(queue, main, "R1", state_machine_arn)
        sfn.ended.add(EXEC_ARN.format("R1"))
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 1
        assert sfn.described == [EXEC_ARN.format("R1")]
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_the_execution_arn_kept_on_the_slot_row_is_used(self, env):
        _p, queue, main, sfn, _ = env
        _claimed(queue, main, "R1", SM_VERSIONED, executionArn="arn:exec:R1")
        sfn.ended.add("arn:exec:R1")
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 1

    def test_a_terminal_main_row_frees_the_slot_even_when_describe_fails(self, env, caplog):
        _p, queue, main, sfn, _ = env
        sfn.describe_error = RuntimeError("AccessDenied")
        _claimed(queue, main, "R1", SM_VERSIONED, status="SUCCEEDED")
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 1
        assert sfn.described == []
        assert "SlotReclaimed lane=user executionId=R1 reason=main-record-SUCCEEDED" in caplog.text

    def test_a_failing_describe_keeps_a_slot_whose_run_has_not_ended_and_says_why(self, env, caplog):
        _p, queue, main, sfn, _ = env
        sfn.describe_error = RuntimeError("Throttled")
        _claimed(queue, main, "R1", SM_VERSIONED)
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 0
        assert "SlotDescribeFailed lane=user executionId=R1 error=RuntimeError" in caplog.text

    def test_an_execution_step_functions_no_longer_has_frees_the_slot(self, env):
        from botocore.exceptions import ClientError
        _p, queue, main, sfn, _ = env
        sfn.describe_error = ClientError({"Error": {"Code": "ExecutionDoesNotExist"}}, "DescribeExecution")
        _claimed(queue, main, "R1", SM_VERSIONED)
        assert p.sweep(eq.config_from_env())[eq.LANE_USER]["reclaimed"] == 1

    def test_the_status_change_of_a_versioned_run_frees_its_slot_by_the_name_or_the_arn(self, env):
        _p, queue, main, sfn, _ = env
        _claimed(queue, main, "R1", SM_VERSIONED)
        _claimed(queue, main, "R2", SM_VERSIONED)
        base = {"source": "aws.states", "detail-type": "Step Functions Execution Status Change"}
        p.lambda_handler({**base, "detail": {"name": "R1", "status": "SUCCEEDED", "stateMachineArn": SM_VERSIONED,
                                             "executionArn": EXEC_ARN.format("R1")}}, None)
        p.lambda_handler({**base, "detail": {"status": "FAILED", "executionArn": EXEC_ARN.format("R2")}}, None)
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_the_upgrade_window_a_run_ended_by_old_end_state_code_is_reclaimed(self, env):
        """Old end-state code wrote SUCCEEDED and released nothing: the main row is terminal, the slot stays,
        and no status event was seen. The next sweep gives the slot back and the counter follows."""
        _p, queue, main, sfn, _ = env
        for i in range(2):
            _claimed(queue, main, f"R{i}", SM_VERSIONED, status="SUCCEEDED", arn=EXEC_ARN.format(f"R{i}"))
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 2
        p.lambda_handler({}, None)
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0

    def test_a_start_that_finds_the_execution_already_there_records_it_instead_of_retrying(self, env):
        from botocore.exceptions import ClientError
        _p, queue, main, sfn, _ = env
        sfn.start_error = ClientError({"Error": {"Code": "ExecutionAlreadyExists"}}, "StartExecution")
        _launch(queue, main, "E0")
        # the launch stored the versioned ARN on the queued row
        row = eq.list_queued(queue, eq.LANE_USER)[0]
        queue.update_item(Key={"lane": row["lane"], "sortKey": row["sortKey"]},
                          UpdateExpression="SET stateMachineArn = :a", ExpressionAttributeValues={":a": SM_VERSIONED})
        p.lambda_handler({"action": "promote"}, None)
        item = _status(main, "E0")
        assert item["executionStatus"] == "RUNNING" and item["workflow_execution_arn"] == EXEC_ARN.format("E0")
        slot = eq.get_run_row(queue, eq.LANE_USER, "E0")
        assert slot["executionArn"] == EXEC_ARN.format("E0")

    def test_a_started_run_keeps_its_execution_arn_on_the_slot(self, env):
        _p, queue, main, sfn, _ = env
        _launch(queue, main, "E0")
        p.lambda_handler({"action": "promote"}, None)
        assert eq.get_run_row(queue, eq.LANE_USER, "E0")["executionArn"] == "arn:exec:E0"

    def test_the_wake_outcome_is_logged(self, env, caplog, monkeypatch):
        _p, queue, main, sfn, _ = env
        monkeypatch.setenv(eq.ENV_PROMOTER_FUNCTION, "fn")
        _launch(queue, main, "E0")
        assert eq.wake_promoter(queue, eq.LANE_USER, invoke=lambda *a: None)
        assert not eq.wake_promoter(queue, eq.LANE_USER, invoke=lambda *a: None)
        assert "PromoterWake lane=user outcome=invoked" in caplog.text
        assert "PromoterWake lane=user outcome=coalesced" in caplog.text
