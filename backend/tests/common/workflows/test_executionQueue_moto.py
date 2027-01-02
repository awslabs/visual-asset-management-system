# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workflow execution queue against moto's DynamoDB: the cap holds, fair order, abort and promote race on one
row, release is idempotent, and the counter is rebuilt from the rows."""

import os
import threading
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

from backend.backend.common.workflows import executionQueue as eq

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
NOW = 1_800_000_000
TTL = 86400


@pytest.fixture
def table():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        yield resource.create_table(
            TableName="queue",
            KeySchema=[{"AttributeName": "lane", "KeyType": "HASH"},
                       {"AttributeName": "sortKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "lane", "AttributeType": "S"},
                                  {"AttributeName": "sortKey", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")


def _enqueue(table, execution_id, group="A", lane=eq.LANE_USER, max_queued=1000, stamp="2026-12-23T00:00:00Z"):
    return eq.enqueue(table, lane, group, execution_id, max_queued, {"stateMachineArn": "arn"}, stamp, TTL,
                      now=NOW)


def _drain(table, cap, lane=eq.LANE_USER):
    """Promote queued runs in order until the cap; return their ids."""
    order = []
    for row in eq.list_queued(table, lane):
        if eq.promote(table, lane, cap, row["sortKey"], row["executionId"], TTL, now=NOW) == eq.PROMOTED:
            order.append(row["executionId"])
    return order


@pytest.mark.unit
class TestFastPathAndCap:
    def test_cap_five_admits_five_and_refuses_the_rest(self, table):
        admitted = [eq.try_acquire_slot(table, eq.LANE_USER, 5, f"E{i}", TTL, now=NOW) for i in range(12)]
        assert admitted == [True] * 5 + [False] * 7
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 5

    def test_unlimited_cap_admits_every_run(self, table):
        assert all(eq.try_acquire_slot(table, eq.LANE_USER, None, f"E{i}", TTL, now=NOW) for i in range(20))
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 20

    def test_a_waiting_queue_blocks_the_fast_path_even_with_a_free_slot(self, table):
        _enqueue(table, "Q1")
        assert eq.try_acquire_slot(table, eq.LANE_USER, 5, "E1", TTL, now=NOW) is False

    def test_lanes_have_separate_counters(self, table):
        assert eq.try_acquire_slot(table, eq.LANE_USER, 1, "U1", TTL, now=NOW)
        assert eq.try_acquire_slot(table, eq.LANE_SYSTEM, 1, "S1", TTL, now=NOW)
        assert not eq.try_acquire_slot(table, eq.LANE_USER, 1, "U2", TTL, now=NOW)

    def test_the_same_run_cannot_take_two_slots(self, table):
        assert eq.try_acquire_slot(table, eq.LANE_USER, 5, "E1", TTL, now=NOW)
        assert not eq.try_acquire_slot(table, eq.LANE_USER, 5, "E1", TTL, now=NOW)
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 1


@pytest.mark.unit
class TestEnqueueAndFairOrder:
    def test_queue_full_raises_and_leaves_the_counter(self, table):
        _enqueue(table, "Q1", max_queued=2)
        _enqueue(table, "Q2", max_queued=2)
        with pytest.raises(eq.QueueFull):
            _enqueue(table, "Q3", max_queued=2)
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 2
        assert [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)] == ["Q1", "Q2"]

    def test_one_group_is_first_in_first_out(self, table):
        for i in range(5):
            _enqueue(table, f"A{i}", group="A")
        assert [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)] == [f"A{i}" for i in range(5)]

    def test_a_single_run_on_another_asset_does_not_wait_behind_a_burst(self, table):
        for i in range(100):
            _enqueue(table, f"A{i:03d}", group="A")
        _enqueue(table, "B0", group="B")
        order = [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)]
        # B's vtime is 1, the same as the burst's first run; it starts within the first two slots.
        assert order.index("B0") <= 1

    def test_two_bursts_alternate(self, table):
        for i in range(3):
            _enqueue(table, f"A{i}", group="A")
        for i in range(3):
            _enqueue(table, f"B{i}", group="B")
        ids = [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)]
        assert [i[0] for i in ids] == ["A", "B", "A", "B", "A", "B"]

    def test_a_group_arriving_after_promotions_starts_at_the_clock(self, table):
        for i in range(4):
            _enqueue(table, f"A{i}", group="A")
        rows = eq.list_queued(table, eq.LANE_USER)
        for row in rows[:3]:
            assert eq.promote(table, eq.LANE_USER, None, row["sortKey"], row["executionId"], TTL) == eq.PROMOTED
        _enqueue(table, "B0", group="B")
        remaining = [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)]
        assert remaining == ["B0", "A3"] or remaining == ["A3", "B0"]
        assert eq.get_counter(table, eq.LANE_USER)["vclock"] == 3

    def test_no_fairness_group_is_plain_fifo_by_time(self, table):
        _enqueue(table, "X1", group="all", stamp="2026-12-23T00:00:01Z")
        _enqueue(table, "X2", group="all", stamp="2026-12-23T00:00:02Z")
        assert [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)] == ["X1", "X2"]


@pytest.mark.unit
class TestPromoteAbortRelease:
    def test_promote_respects_the_cap_and_counts(self, table):
        for i in range(4):
            _enqueue(table, f"Q{i}", group=f"G{i}")
        assert _drain(table, 2) == ["Q0", "Q1"]
        counter = eq.get_counter(table, eq.LANE_USER)
        assert (counter["inFlight"], counter["queued"]) == (2, 2)

    def test_release_frees_a_slot_for_the_next_promotion(self, table):
        for i in range(3):
            _enqueue(table, f"Q{i}", group=f"G{i}")
        _drain(table, 1)
        assert eq.release_slot(table, "Q0", eq.LANE_USER) is True
        assert _drain(table, 1) == ["Q1"]

    def test_release_twice_cannot_make_the_counter_negative(self, table):
        assert eq.try_acquire_slot(table, eq.LANE_USER, 5, "E1", TTL, now=NOW)
        assert eq.release_slot(table, "E1") is True
        assert eq.release_slot(table, "E1") is False
        assert eq.release_slot(table, "never-ran") is False
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 0

    def test_release_finds_the_lane_when_none_is_given(self, table):
        assert eq.try_acquire_slot(table, eq.LANE_SYSTEM, 5, "S1", TTL, now=NOW)
        assert eq.release_slot(table, "S1") is True
        assert eq.get_counter(table, eq.LANE_SYSTEM)["inFlight"] == 0

    def test_abort_removes_the_row_once(self, table):
        key = _enqueue(table, "Q1")
        assert eq.abort_queued(table, eq.LANE_USER, key) is True
        assert eq.abort_queued(table, eq.LANE_USER, key) is False
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 0

    def test_abort_wins_so_promote_finds_the_row_gone(self, table):
        key = _enqueue(table, "Q1")
        assert eq.abort_queued(table, eq.LANE_USER, key)
        assert eq.promote(table, eq.LANE_USER, 5, key, "Q1", TTL) == eq.GONE
        assert eq.get_counter(table, eq.LANE_USER) == {"inFlight": 0, "queued": 0, "vclock": 0}

    def test_promote_wins_so_abort_finds_the_row_gone(self, table):
        key = _enqueue(table, "Q1")
        assert eq.promote(table, eq.LANE_USER, 5, key, "Q1", TTL) == eq.PROMOTED
        assert eq.abort_queued(table, eq.LANE_USER, key) is False
        assert eq.get_run_row(table, eq.LANE_USER, "Q1") is not None

    def test_two_promoters_cannot_both_claim_one_row(self, table):
        key = _enqueue(table, "Q1")
        outcomes = [eq.promote(table, eq.LANE_USER, 5, key, "Q1", TTL) for _ in range(2)]
        assert sorted(outcomes) == [eq.GONE, eq.PROMOTED]
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 1

    def test_a_full_lane_leaves_the_queued_row_in_place(self, table):
        assert eq.try_acquire_slot(table, eq.LANE_USER, 1, "R1", TTL, now=NOW)
        key = _enqueue(table, "Q1")
        assert eq.promote(table, eq.LANE_USER, 1, key, "Q1", TTL) == eq.LANE_FULL
        assert [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)] == ["Q1"]
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 1


@pytest.mark.unit
class TestReconcileAndSummary:
    def test_the_counter_is_rebuilt_from_the_rows(self, table):
        for i in range(3):
            assert eq.try_acquire_slot(table, eq.LANE_USER, None, f"R{i}", TTL, now=NOW)
        table.update_item(Key={"lane": eq.LANE_USER, "sortKey": "COUNTER"},
                          UpdateExpression="SET inFlight = :v", ExpressionAttributeValues={":v": 9})
        assert eq.reconcile_counter(table, eq.LANE_USER) == (3, 0)
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 3

    def test_status_summary_reports_depth_and_age(self, table):
        _enqueue(table, "Q1", stamp="2026-12-23T00:00:00Z")
        one_minute_in = int(datetime(2026, 12, 23, 0, 1, tzinfo=timezone.utc).timestamp())
        summary = eq.status_summary(table, eq.LANE_USER, now=one_minute_in)
        assert summary["queued"] == 1 and summary["oldestQueuedAgeSeconds"] == 60


@pytest.mark.unit
class TestSweeperReadsStaySmall:
    """W5: the sweeper reads a projection, the reconcile counts rows, and a slot row drops the run input."""

    def test_the_sweeper_projection_leaves_the_run_input_out(self, table):
        _enqueue(table, "Q1")
        full = eq.list_queued(table, eq.LANE_USER)[0]
        assert "sfnInput" in full or "stateMachineArn" in full
        projected = eq.list_queued(table, eq.LANE_USER, attributes=eq.SWEEP_QUEUED_ATTRIBUTES)[0]
        assert projected["executionId"] == "Q1" and "stateMachineArn" not in projected and "sfnInput" not in projected

    def test_count_queued_returns_a_number_without_items(self, table):
        for i in range(3):
            _enqueue(table, f"Q{i}")
        assert eq.count_queued(table, eq.LANE_USER) == 3 and eq.count_queued(table, eq.LANE_SYSTEM) == 0

    def test_recording_the_execution_arn_drops_the_input_and_state_machine_arn(self, table):
        _enqueue(table, "E1")
        row = eq.list_queued(table, eq.LANE_USER)[0]
        assert eq.promote(table, eq.LANE_USER, 5, row["sortKey"], "E1", TTL, now=NOW,
                          extra={"sfnInput": "{}", "stateMachineArn": "arn:sm"}) == eq.PROMOTED
        eq.record_execution_arn(table, eq.LANE_USER, "E1", "arn:exec")
        row = eq.get_run_row(table, eq.LANE_USER, "E1")
        assert row["executionArn"] == "arn:exec" and "sfnInput" not in row and "stateMachineArn" not in row


@pytest.mark.unit
class TestReviewFixes:
    def test_an_abort_of_the_groups_newest_run_rewinds_the_group(self, table):
        _enqueue(table, "A0", group="A")
        key = _enqueue(table, "A1", group="A")
        assert eq.abort_queued(table, eq.LANE_USER, key)
        group = table.get_item(Key={"lane": eq.LANE_USER, "sortKey": "GROUP#A"})["Item"]
        assert int(group["lastVtime"]) == 1

    def test_an_abort_of_an_older_run_leaves_the_group(self, table):
        key = _enqueue(table, "A0", group="A")
        _enqueue(table, "A1", group="A")
        assert eq.abort_queued(table, eq.LANE_USER, key)
        assert int(table.get_item(Key={"lane": eq.LANE_USER, "sortKey": "GROUP#A"})["Item"]["lastVtime"]) == 2

    def test_the_reconcile_skips_its_write_when_the_counter_moved(self, table, monkeypatch):
        assert eq.try_acquire_slot(table, eq.LANE_USER, None, "R1", TTL, now=NOW)
        table.update_item(Key={"lane": eq.LANE_USER, "sortKey": "COUNTER"},
                          UpdateExpression="SET inFlight = :v", ExpressionAttributeValues={":v": 9})
        real = eq.list_running

        def a_release_lands_between_the_reads(t, lane, attributes=None):
            rows = real(t, lane, attributes=attributes)
            t.update_item(Key={"lane": lane, "sortKey": "COUNTER"},
                          UpdateExpression="SET inFlight = :v", ExpressionAttributeValues={":v": 8})
            return rows
        monkeypatch.setattr(eq, "list_running", a_release_lands_between_the_reads)
        eq.reconcile_counter(table, eq.LANE_USER)
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 8

    def test_a_release_for_a_run_the_table_never_held_writes_nothing(self, table):
        assert eq.release_slot(table, "foreign-run") is False
        assert eq.get_counter(table, eq.LANE_USER)["inFlight"] == 0


@pytest.mark.unit
class TestPromoterWake:
    """Lane L D1: a release that frees a slot while runs wait wakes the promoter at once, coalesced."""

    @pytest.fixture(autouse=True)
    def _promoter_name(self, monkeypatch):
        monkeypatch.setenv(eq.ENV_PROMOTER_FUNCTION, "promoter-fn")

    def _running_with_backlog(self, table):
        assert eq.try_acquire_slot(table, eq.LANE_USER, 1, "R1", TTL, now=NOW)
        _enqueue(table, "Q1")

    def test_a_release_with_queued_runs_invokes_the_promoter_once(self, table):
        self._running_with_backlog(table)
        calls = []
        assert eq.wake_promoter(table, eq.LANE_USER, now=NOW, invoke=lambda n, p: calls.append((n, p)))
        assert calls == [("promoter-fn", {"action": "promote", "source": "release", "lane": eq.LANE_USER})]

    def test_a_burst_of_releases_is_coalesced_until_the_promoter_clears_the_wake(self, table):
        self._running_with_backlog(table)
        calls = []
        invoke = lambda n, p: calls.append(p)  # noqa: E731
        results = [eq.wake_promoter(table, eq.LANE_USER, now=NOW + i, invoke=invoke) for i in range(5)]
        assert results == [True, False, False, False, False] and len(calls) == 1
        eq.clear_wake(table, eq.LANE_USER)
        assert eq.wake_promoter(table, eq.LANE_USER, now=NOW + 6, invoke=invoke) and len(calls) == 2

    def test_a_wake_left_by_a_promoter_that_died_goes_stale(self, table):
        self._running_with_backlog(table)
        calls = []
        assert eq.wake_promoter(table, eq.LANE_USER, now=NOW, invoke=lambda n, p: calls.append(p))
        later = NOW + eq.WAKE_STALE_SECONDS + 1
        assert eq.wake_promoter(table, eq.LANE_USER, now=later, invoke=lambda n, p: calls.append(p))
        assert len(calls) == 2

    def test_no_wake_without_queued_runs_or_without_the_promoter_name(self, table, monkeypatch):
        assert eq.try_acquire_slot(table, eq.LANE_USER, 1, "R1", TTL, now=NOW)
        assert not eq.wake_promoter(table, eq.LANE_USER, now=NOW, invoke=lambda n, p: pytest.fail("invoked"))
        _enqueue(table, "Q1")
        monkeypatch.delenv(eq.ENV_PROMOTER_FUNCTION)
        assert not eq.wake_promoter(table, eq.LANE_USER, now=NOW, invoke=lambda n, p: pytest.fail("invoked"))

    def test_a_failed_invoke_clears_the_wake_so_the_next_release_tries_again(self, table):
        self._running_with_backlog(table)

        def broken(n, p):
            raise RuntimeError("throttled")
        assert not eq.wake_promoter(table, eq.LANE_USER, now=NOW, invoke=broken)
        calls = []
        assert eq.wake_promoter(table, eq.LANE_USER, now=NOW + 1, invoke=lambda n, p: calls.append(p))

    def test_release_slot_if_enabled_wakes_the_promoter_for_the_freed_lane(self, table, monkeypatch):
        monkeypatch.setenv(eq.ENV_ENABLED, "true")
        self._running_with_backlog(table)
        import common.resourceNames as rn
        monkeypatch.setattr(rn, "get_table_name", lambda key: "queue", raising=False)
        calls = []
        monkeypatch.setattr(eq, "_invoke_promoter", lambda n, p: calls.append(p))
        dynamo = boto3.resource("dynamodb", region_name=REGION)
        assert eq.release_slot_if_enabled(dynamo, "R1") is True
        assert calls == [{"action": "promote", "source": "release", "lane": eq.LANE_USER}]
        assert eq.release_slot_if_enabled(dynamo, "R1") is False and len(calls) == 1

    def test_the_wake_row_is_not_counted_as_a_queued_or_running_row(self, table):
        self._running_with_backlog(table)
        eq.wake_promoter(table, eq.LANE_USER, now=NOW, invoke=lambda n, p: None)
        assert eq.reconcile_counter(table, eq.LANE_USER) == (1, 1)
        assert [r["executionId"] for r in eq.list_queued(table, eq.LANE_USER)] == ["Q1"]


# moto's in-memory DynamoDB is not thread-safe: every real call of the contention tests goes through this lock.
MOTO_LOCK = threading.RLock()


class _LockedTable:
    """The table with each read under MOTO_LOCK (the races are injected, so the lock hides nothing)."""

    def __init__(self, table):
        self._table = table
        self.name = table.name
        self.meta = table.meta

    def get_item(self, **kwargs):
        with MOTO_LOCK:
            return self._table.get_item(**kwargs)


@pytest.mark.unit
class TestEnqueueContention:
    """D1: lost transaction races are not a full queue."""

    @staticmethod
    def _conflicting(table, monkeypatch, losses):
        """Make the next ``losses`` transactions of each caller lose a race (a hot-row conflict)."""
        real = eq._transact
        local = threading.local()

        def flaky(tbl, items):
            count = getattr(local, "count", 0)
            if count < losses:
                local.count = count + 1
                return ["TransactionConflict", "None", "TransactionConflict"]
            with MOTO_LOCK:
                return real(tbl, items)
        monkeypatch.setattr(eq, "_transact", flaky)
        monkeypatch.setattr(eq, "ENQUEUE_BACKOFF_BASE_SECONDS", 0.001)

    def test_more_lost_races_than_the_old_retry_count_still_enqueue(self, table, monkeypatch):
        self._conflicting(table, monkeypatch, losses=eq.MAX_TRANSACTION_RETRIES + 4)
        _enqueue(table, "Q1", max_queued=1000)
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 1

    def test_fifty_parallel_enqueues_far_below_the_cap_all_succeed(self, table, monkeypatch):
        self._conflicting(table, monkeypatch, losses=8)
        errors, keys = [], []

        def launch(i):
            try:
                keys.append(eq.enqueue(_LockedTable(table), eq.LANE_USER, "A" if i % 2 else "B", f"E{i:03d}", 5000,
                                       {"stateMachineArn": "arn"}, "2026-12-23T00:00:00Z", TTL, now=NOW))
            except Exception as error:  # noqa: BLE001
                errors.append(error)
        threads = [threading.Thread(target=launch, args=(i,)) for i in range(60)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert errors == []
        assert len(set(keys)) == 60
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 60

    def test_a_really_full_queue_still_raises_queue_full_despite_earlier_conflicts(self, table, monkeypatch):
        _enqueue(table, "Q1", max_queued=1)
        self._conflicting(table, monkeypatch, losses=3)
        with pytest.raises(eq.QueueFull):
            _enqueue(table, "Q2", max_queued=1)
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 1

    def test_contention_past_the_budget_is_busy_not_full(self, table, monkeypatch):
        monkeypatch.setattr(eq, "_transact", lambda tbl, items: ["TransactionConflict", "None", "TransactionConflict"])
        monkeypatch.setattr(eq, "ENQUEUE_RETRY_BUDGET_SECONDS", 0.2)
        monkeypatch.setattr(eq, "ENQUEUE_BACKOFF_BASE_SECONDS", 0.001)
        with pytest.raises(eq.QueueBusy):
            _enqueue(table, "Q1", max_queued=1000)
        assert eq.get_counter(table, eq.LANE_USER)["queued"] == 0
