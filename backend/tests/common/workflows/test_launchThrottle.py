# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch rate limits: parsing, validation, delay arithmetic and the per-minute counters (common/workflows/
launchThrottle.py), the counters against a moto DynamoDB table."""

import threading
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from backend.backend.common.workflows import launchThrottle as lt

WORKFLOW = "GLOBAL:wf1"


@pytest.mark.unit
class TestParse:
    def test_no_block_is_unlimited(self):
        assert lt.parse_launch_rate(None) == lt.UNLIMITED
        assert lt.parse_launch_rate({}) == lt.UNLIMITED
        assert not lt.parse_launch_rate({"launchRate": {}}).limited

    def test_each_field_alone_or_both(self):
        assert lt.parse_launch_rate({"launchRate": {"perAssetPerMinute": 5}}) == lt.LaunchRate(5, None)
        assert lt.parse_launch_rate({"launchRate": {"perWorkflowPerMinute": 9}}) == lt.LaunchRate(None, 9)
        assert lt.parse_launch_rate(
            {"launchRate": {"perAssetPerMinute": 5, "perWorkflowPerMinute": 9}}).limited

    @pytest.mark.parametrize("bad", [0, -1, None, True, "5", 2.5])
    def test_a_stored_value_that_is_not_a_positive_whole_number_reads_as_unlimited(self, bad):
        assert lt.parse_launch_rate({"launchRate": {"perAssetPerMinute": bad}}) == lt.UNLIMITED

    def test_a_malformed_block_reads_as_unlimited(self):
        assert lt.parse_launch_rate({"launchRate": "fast"}) == lt.UNLIMITED

    def test_values_as_the_dynamodb_resource_returns_them_are_read(self):
        """A stored number comes back from the boto3 resource as a Decimal, also inside a nested map."""
        stored = {"launchRate": {"perAssetPerMinute": Decimal("5"), "perWorkflowPerMinute": Decimal("120")}}
        assert lt.parse_launch_rate(stored) == lt.LaunchRate(5, 120)
        assert all(type(v) is int for v in lt.parse_launch_rate(stored))

    def test_a_round_trip_through_the_dynamodb_resource_keeps_the_limits(self):
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            table = ddb.create_table(
                TableName="wf", KeySchema=[{"AttributeName": "k", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "k", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
            table.put_item(Item={"k": "a", "systemConfig": {"launchRate": {
                "perAssetPerMinute": 7, "perWorkflowPerMinute": 90}}})
            item = table.get_item(Key={"k": "a"})["Item"]
        assert isinstance(item["systemConfig"]["launchRate"]["perAssetPerMinute"], Decimal)
        assert lt.parse_launch_rate(item["systemConfig"]) == lt.LaunchRate(7, 90)

    @pytest.mark.parametrize("bad", [Decimal("0"), Decimal("-3"), Decimal("2.5"), Decimal("0.1"), Decimal("NaN"),
                                     Decimal("Infinity")])
    def test_a_stored_decimal_that_is_not_a_positive_whole_number_reads_as_unlimited(self, bad):
        assert lt.parse_launch_rate({"launchRate": {"perAssetPerMinute": bad}}) == lt.UNLIMITED

    def test_a_whole_decimal_written_with_a_fraction_of_zero_is_whole(self):
        assert lt.parse_launch_rate({"launchRate": {"perAssetPerMinute": Decimal("5.0")}}).per_asset == 5


@pytest.mark.unit
class TestValidate:
    def test_absent_null_and_empty_are_valid(self):
        lt.validate_launch_rate({})
        lt.validate_launch_rate({"launchRate": None})
        lt.validate_launch_rate({"launchRate": {}})
        lt.validate_launch_rate("not a dict")

    def test_a_whole_decimal_is_valid_and_a_fractional_one_is_refused(self):
        lt.validate_launch_rate({"launchRate": {"perAssetPerMinute": Decimal("5"), "perWorkflowPerMinute": Decimal("0")}})
        with pytest.raises(ValueError):
            lt.validate_launch_rate({"launchRate": {"perAssetPerMinute": Decimal("2.5")}})
        with pytest.raises(ValueError):
            lt.validate_launch_rate({"launchRate": {"perAssetPerMinute": Decimal("6001")}})

    def test_valid_values(self):
        lt.validate_launch_rate({"launchRate": {"perAssetPerMinute": 1, "perWorkflowPerMinute": lt.MAX_LAUNCH_RATE}})
        lt.validate_launch_rate({"launchRate": {"perAssetPerMinute": 0, "perWorkflowPerMinute": None}})

    @pytest.mark.parametrize("block", [
        "x", [], {"perAssetPerMinute": "5"}, {"perAssetPerMinute": 2.5}, {"perAssetPerMinute": True},
        {"perAssetPerMinute": -1}, {"perWorkflowPerMinute": lt.MAX_LAUNCH_RATE + 1},
        {"perMinute": 3}, {"perAssetPerMinute": 1, "burst": 2}])
    def test_invalid_values_are_refused(self, block):
        with pytest.raises(ValueError):
            lt.validate_launch_rate({"launchRate": block})


@pytest.mark.unit
class TestDeferDelay:
    def test_grows_with_the_defer_count_at_full_jitter_floor(self):
        delays = [lt.defer_delay_seconds(n, rng=lambda: 1.0) for n in range(0, 9)]
        assert delays == [15, 30, 60, 120, 240, 480, 900, 900, 900]

    def test_jitter_cuts_a_delay_by_up_to_half(self):
        assert lt.defer_delay_seconds(3, rng=lambda: 0.0) == 60
        assert lt.defer_delay_seconds(3, rng=lambda: 1.0) == 120
        assert 60 <= lt.defer_delay_seconds(3) <= 120

    def test_always_within_the_sqs_delay_range(self):
        for n in (0, 1, 5, 50, 10**9):
            for r in (0.0, 0.5, 1.0):
                assert 1 <= lt.defer_delay_seconds(n, rng=lambda r=r: r) <= 900

    def test_a_negative_count_is_the_first_delay(self):
        assert lt.defer_delay_seconds(-3, rng=lambda: 1.0) == 15


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="locks", KeySchema=[{"AttributeName": "lockKey", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "lockKey", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        yield ddb.Table("locks")


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.mark.unit
class TestLimiter:
    def test_unlimited_touches_nothing(self, table):
        limiter = lt.LaunchRateLimiter(table, Clock())
        for _ in range(50):
            assert limiter.acquire(WORKFLOW, "db:a1", lt.UNLIMITED) == lt.ALLOWED
        assert table.scan()["Items"] == []

    def test_a_workflow_cap_is_exact_within_a_minute_and_resets_in_the_next(self, table):
        clock = Clock()
        limiter = lt.LaunchRateLimiter(table, clock)
        rate = lt.LaunchRate(None, 5)
        decisions = [limiter.acquire(WORKFLOW, f"db:a{i}", rate) for i in range(8)]
        assert [d.allowed for d in decisions] == [True] * 5 + [False] * 3
        assert {d.scope for d in decisions[5:]} == {"workflow"}
        clock.t += 60
        assert limiter.acquire(WORKFLOW, "db:a1", rate).allowed

    def test_an_asset_cap_is_per_asset(self, table):
        limiter = lt.LaunchRateLimiter(table, Clock())
        rate = lt.LaunchRate(2, None)
        assert [limiter.acquire(WORKFLOW, "db:a1", rate).allowed for _ in range(3)] == [True, True, False]
        assert limiter.acquire(WORKFLOW, "db:a2", rate).allowed
        assert limiter.acquire("GLOBAL:other", "db:a1", rate).allowed

    def test_the_refusing_scope_is_named(self, table):
        limiter = lt.LaunchRateLimiter(table, Clock())
        rate = lt.LaunchRate(1, 100)
        limiter.acquire(WORKFLOW, "db:a1", rate)
        assert limiter.acquire(WORKFLOW, "db:a1", rate) == lt.RateDecision(False, "asset")

    def test_a_workflow_refusal_gives_the_asset_count_back(self, table):
        limiter = lt.LaunchRateLimiter(table, Clock())
        rate = lt.LaunchRate(3, 1)
        assert limiter.acquire(WORKFLOW, "db:a1", rate).allowed
        for _ in range(5):
            assert limiter.acquire(WORKFLOW, "db:a1", rate) == lt.RateDecision(False, "workflow")
        counts = {i["lockKey"]: int(i["launchCount"]) for i in table.scan()["Items"]}
        asset_key = [k for k in counts if "|asset|" in k][0]
        assert counts[asset_key] == 1  # only the launch that happened

    def test_rows_carry_a_scope_and_a_ttl_and_no_holder(self, table):
        clock = Clock()
        lt.LaunchRateLimiter(table, clock).acquire(WORKFLOW, "db:a1", lt.LaunchRate(5, 5))
        items = table.scan()["Items"]
        assert len(items) == 2
        for item in items:
            assert item["lockScope"] == "launchRate"
            assert "workflowExecutionId" not in item
            assert int(item["expiresAt"]) > clock.t
            assert int(item["expiresAt"]) <= clock.t + 60 + lt.COUNTER_TTL_SECONDS

    def test_concurrent_launches_never_pass_the_cap(self, table):
        # DynamoDB evaluates the condition and writes atomically; moto does not, so serialize each call.
        limiter = lt.LaunchRateLimiter(_SerializedTable(table), Clock())
        rate = lt.LaunchRate(None, 20)
        results = []

        def worker():
            for _ in range(10):
                results.append(limiter.acquire(WORKFLOW, "db:a1", rate).allowed)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(results) == 80
        assert sum(results) == 20

    def test_a_dynamodb_error_other_than_the_cap_is_raised(self):
        class Broken:
            def update_item(self, **kwargs):
                raise RuntimeError("throttled")
        with pytest.raises(RuntimeError):
            lt.LaunchRateLimiter(Broken(), Clock()).acquire(WORKFLOW, "db:a1", lt.LaunchRate(1, None))


class _SerializedTable:
    """DynamoDB applies an UpdateItem to one item atomically, condition included. moto does not lock
    around its check and write, so this wrapper gives the fake the same per-call atomicity; what is under
    test is the limiter's logic across interleaved callers (two scopes, give-backs)."""

    def __init__(self, table):
        self._table = table
        self._lock = threading.Lock()
        self.calls = []

    def update_item(self, **kwargs):
        with self._lock:
            self.calls.append(kwargs)
            return self._table.update_item(**kwargs)


@pytest.mark.unit
class TestConditionalCounterUnderConcurrency:
    """The cap holds because each counter is raised with one conditional UpdateItem: the request carries
    the condition, and callers on separate limiters sharing one table and minute never pass either cap."""

    def test_every_raise_carries_the_cap_condition(self, table):
        wrapped = _SerializedTable(table)
        lt.LaunchRateLimiter(wrapped, Clock()).acquire(WORKFLOW, "db:a1", lt.LaunchRate(3, 9))
        raises = [c for c in wrapped.calls if ":cap" in c.get("ExpressionAttributeValues", {})]
        assert len(raises) == 2
        for call in raises:
            condition = call["ConditionExpression"]
            assert "launchCount" in condition and ":cap" in condition and "<" in condition
        assert {c["ExpressionAttributeValues"][":cap"] for c in raises} == {3, 9}

    def test_both_scopes_hold_their_caps_with_give_backs_under_contention(self, table):
        wrapped = _SerializedTable(table)
        clock = Clock()
        rate = lt.LaunchRate(per_asset=7, per_workflow=40)
        allowed = []
        lock = threading.Lock()

        def worker(index):
            limiter = lt.LaunchRateLimiter(wrapped, clock)
            for n in range(25):
                asset = f"db:a{(index + n) % 9}"
                decision = limiter.acquire(WORKFLOW, asset, rate)
                with lock:
                    allowed.append((asset, decision.allowed))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(allowed) == 250
        taken = [asset for asset, ok in allowed if ok]
        assert len(taken) == 40  # the workflow cap is reached and never passed
        assert all(taken.count(asset) <= 7 for asset in set(taken))
        # the stored counters equal what was allowed: every refused attempt gave its count back
        counts = {i["lockKey"]: int(i["launchCount"]) for i in table.scan()["Items"]}
        workflow_count = next(v for k, v in counts.items() if "|workflow|" in k)
        assert workflow_count == len(taken)
        for key, count in counts.items():
            if "|asset|" in key:
                asset = key.split("|asset|")[1].rsplit("|", 1)[0]
                assert count == taken.count(asset)
