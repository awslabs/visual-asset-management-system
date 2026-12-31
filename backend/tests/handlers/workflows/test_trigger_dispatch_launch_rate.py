# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch rate limits in the fileUpload dispatcher, with an in-memory queue and a moto counter table.

The harness replays the four load shapes of the throughput plan against `lambda_handler` on a simulated
clock: deferred launches are re-sent to a fake queue with their delay and delivered when it is due. It
asserts what the limits promise: launches per minute stay within the caps, the backlog drains, and no
launch is lost (every upload ends launched, or in the dead-letter queue from which a redrive launches it).
Without `launchRate` the dispatcher touches no counter and sends nothing."""

import json
import os
import random
import sys
import types
from collections import Counter, defaultdict
from unittest.mock import MagicMock, patch

import boto3
import pytest
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from moto import mock_aws

os.environ.setdefault("WORKFLOW_TRIGGERS_STORAGE_TABLE_NAME", "t-triggers")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "t-buckets")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")
os.environ.setdefault("WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME", "locks")

if "common.workflows.stepfunctions_builder" not in sys.modules:
    _stub = types.ModuleType("common.workflows.stepfunctions_builder")
    _stub.get_task_builder = lambda *a, **k: None
    sys.modules["common.workflows.stepfunctions_builder"] = _stub

from backend.backend.common.workflows import dispatchMetrics as dm  # noqa: E402
from backend.backend.common.workflows import launchThrottle as lt  # noqa: E402
from backend.backend.handlers.workflows.sfn import workflowTriggerDispatch as wd  # noqa: E402

QUEUE = "https://sqs.example/dispatch"
DLQ = "https://sqs.example/dispatch-dlq"
START = 1_800_000_040.0  # 40 s into a UTC minute

TRIGGER = {"triggerType": "fileUpload", "triggerBaseType": "fileUpload", "workflowDatabaseId": "GLOBAL",
           "workflowId": "wfRate", "enabled": True,
           "triggerConfig": {"inputFileFilters": {"allow": []}, "defaultTemplateIds": {}}}


def as_stored(item):
    """An item as the boto3 DynamoDB resource returns it: serialised, then deserialised, so every number
    is a `Decimal` (also inside nested maps). The dispatcher reads the workflow row this way."""
    serializer, deserializer = TypeSerializer(), TypeDeserializer()
    return {key: deserializer.deserialize(serializer.serialize(value)) for key, value in item.items()}


class Harness:
    """A simulated dispatcher: a clock, a delayed queue, a dead-letter queue and the launches made."""

    def __init__(self, table, system_config, seed=7):
        self.t = START
        self.queue = []  # (due, message body string)
        self.dlq = []
        self.launches = []  # (time, asset)
        self.system_config = system_config
        self.triggers = [TRIGGER]
        self.asset_capabilities = {}  # asset id -> the capability ids its row holds now
        self.rng = random.Random(seed)
        self.sends = 0
        self.limiter = lt.LaunchRateLimiter(table, lambda: self.t)

    # -- fakes ------------------------------------------------------------------------------------------
    def send_message(self, **kwargs):
        self.sends += 1
        if kwargs["QueueUrl"] == DLQ:
            self.dlq.append(kwargs["MessageBody"])
        else:
            self.queue.append((self.t + kwargs.get("DelaySeconds", 0), kwargs["MessageBody"]))

    def invoke_execute(self, workflow_database_id, workflow_id, body, defer_count=0):
        self.launches.append((self.t, body["outputAssetId"]))
        wd._counters.add(dm.LAUNCHES_STARTED)
        return True

    def resolve(self, bucket, key, version_id="", binding=None, registration_bucket_id=""):
        asset = key.split("/")[1]
        return ("db1", asset, "/" + key.split("/", 2)[2], "", "", self.asset_capabilities.get(asset))

    def read_asset_row(self, table, database_id, asset_id, include_archived):
        capabilities = self.asset_capabilities.get(asset_id)
        row = {"databaseId": database_id, "assetId": asset_id}
        if capabilities is not None:
            row["assetCapabilities"] = capabilities
        return row, False

    # -- driving ------------------------------------------------------------------------------------------
    def upload_message(self, asset, name):
        body = {"detail": {"Records": [{"s3": {"bucket": {"name": "b1"},
                                               "object": {"key": f"p/{asset}/{name}"}}}]}}
        return json.dumps(body)

    def deliver(self, bodies):
        records = [{"messageId": f"m{i}", "body": body} for i, body in enumerate(bodies)]
        wd._workflow_row_cache.clear()
        with patch.object(wd, "_event_source_prefix", ""), \
             patch.object(wd, "_list_fileupload_triggers", return_value=self.triggers), \
             patch.object(wd, "read_asset_row", side_effect=lambda *a, **k: self.read_asset_row(*a, **k)), \
             patch.object(wd, "_resolve_asset_relative_key", side_effect=self.resolve), \
             patch.object(wd, "_invoke_execute", side_effect=self.invoke_execute), \
             patch.object(wd, "_launch_rate_limiter", self.limiter), \
             patch.object(wd, "_dispatch_queue_url", QUEUE), \
             patch.object(wd, "_dispatch_dlq_url", DLQ), \
             patch.object(wd.sqs_client, "send_message", side_effect=self.send_message), \
             patch.object(wd.workflow_storage_table_v2, "get_item", return_value={"Item": as_stored({
                 "enabled": True, "systemConfig": {"inputFileArity": "one", **self.system_config}})}), \
             patch.object(wd.random, "random", self.rng.random), \
             patch.object(wd.logger, "info"), patch.object(wd.logger, "warning"):
            response = wd.lambda_handler({"Records": records}, MagicMock())
        assert response["batchItemFailures"] == []

    def step(self, new_bodies=()):
        """One simulated second: deliver the due queue messages and the new uploads, 10 at a time."""
        due = [m for d, m in self.queue if d <= self.t]
        self.queue = [(d, m) for d, m in self.queue if d > self.t]
        bodies = list(new_bodies) + due
        for i in range(0, len(bodies), 10):
            self.deliver(bodies[i:i + 10])
        self.t += 1

    def run_until_idle(self, limit_seconds=4 * 3600):
        end = self.t + limit_seconds
        while self.queue and self.t < end:
            self.step()
        return not self.queue

    def redrive(self):
        """Move the dead-letter queue's messages back to the queue (an operator's redrive)."""
        for body in self.dlq:
            self.queue.append((self.t, body))
        self.dlq = []

    def per_minute(self, asset=None):
        counts = Counter(int(t // 60) for t, a in self.launches if asset is None or a == asset)
        return counts


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="locks", KeySchema=[{"AttributeName": "lockKey", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "lockKey", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        yield ddb.Table("locks")


@pytest.fixture(autouse=True)
def _fresh_counters():
    wd._counters.reset()
    yield


def _rate(**fields):
    return {"launchRate": fields}


def _drain_and_account(h, total, redrives=1):
    """Run to idle, redrive the dead-letter queue (once by default), and check nothing was lost: after the
    redrive the queue and the dead-letter queue are empty and every upload launched exactly once."""
    assert h.run_until_idle()
    for _ in range(redrives):
        if not h.dlq:
            break
        h.redrive()
        assert h.run_until_idle()
    assert not h.dlq and not h.queue
    assert len(h.launches) == total  # every upload launched exactly once


@pytest.mark.unit
class TestLoadShapes:
    def test_s0_normal_rate_is_never_deferred(self, table):
        h = Harness(table, _rate(perAssetPerMinute=10, perWorkflowPerMinute=100))
        for n in range(10):  # one file a minute
            h.step([h.upload_message("a1", f"f{n}.glb")])
            h.t += 59
        assert len(h.launches) == 10 and h.sends == 0

    def test_s1_one_asset_just_under_a_threshold(self, table):
        """19 files in a minute into one asset with perAssetPerMinute 10."""
        h = Harness(table, _rate(perAssetPerMinute=10))
        for n in range(19):
            h.step([h.upload_message("a1", f"f{n}.glb")])
        assert max(h.per_minute("a1").values()) <= 10
        _drain_and_account(h, 19)
        assert max(h.per_minute("a1").values()) <= 10
        assert h.sends > 0

    def test_s2_one_asset_far_over_the_cap(self, table):
        """500 files in a minute into one asset, perAssetPerMinute 30: some launches reach the dead-letter
        queue after their last deferral, a redrive launches them, and no minute passes the cap."""
        h = Harness(table, _rate(perAssetPerMinute=30), seed=3)
        sent = 0
        for second in range(60):
            batch = [h.upload_message("a1", f"f{sent + i}.glb") for i in range(8 if second < 20 else 9)]
            sent += len(batch)
            h.step(batch)
        total = sent
        assert total >= 480
        _drain_and_account(h, total)
        assert max(h.per_minute("a1").values()) <= 30
        assert h.sends >= total - 30

    def test_every_started_launch_is_counted_once_in_the_minute_it_started(self, table):
        """The counting rule: a launch is counted when it starts (a first attempt or a replay of a deferred
        one), in the UTC minute of that start; a deferral counts nothing. A burst of 45 against a cap of 30
        is therefore spread over later minutes by the replays, and the counter rows of ALL minutes add up to
        the launches started. Rows read only for the first minutes of the burst sum to less."""
        h = Harness(table, _rate(perWorkflowPerMinute=30, perAssetPerMinute=40), seed=11)
        burst = [h.upload_message("a1", f"f{n}.png") for n in range(45)]
        for i in range(0, 45, 5):
            h.step(burst[i:i + 5])
        _drain_and_account(h, 45)
        rows = table.scan()["Items"]
        workflow_rows = {int(r["lockKey"].rsplit("|", 1)[1]): int(r["launchCount"])
                         for r in rows if "|workflow|" in r["lockKey"]}
        asset_rows = {int(r["lockKey"].rsplit("|", 1)[1]): int(r["launchCount"])
                      for r in rows if "|asset|" in r["lockKey"]}
        started = h.per_minute()
        assert workflow_rows == dict(started)
        assert asset_rows == dict(started)  # a give-back after a refusal leaves no stray count
        assert sum(workflow_rows.values()) == 45
        assert max(workflow_rows.values()) <= 30
        first_minute = int(START // 60)
        # Replays of deferred launches start in later minutes; rows read only up to the minute the burst
        # ended in miss them.
        assert len(workflow_rows) >= 2
        assert sum(c for m, c in workflow_rows.items() if m == first_minute) < 45

    def test_s3_fifty_assets_at_a_moderate_rate(self, table):
        """50 assets, one file per 10 s each, for 2 minutes, perAssetPerMinute 4 and perWorkflowPerMinute 150."""
        h = Harness(table, _rate(perAssetPerMinute=4, perWorkflowPerMinute=150), seed=5)
        total = 0
        for second in range(120):
            batch = []
            if second % 10 == 0:
                batch = [h.upload_message(f"a{i}", f"f{second}.glb") for i in range(50)]
                total += len(batch)
            h.step(batch)
        _drain_and_account(h, total)
        for minute, count in h.per_minute().items():
            assert count <= 150
        for asset in {a for _, a in h.launches}:
            assert max(h.per_minute(asset).values()) <= 4
        by_asset = defaultdict(int)
        for _, a in h.launches:
            by_asset[a] += 1
        assert set(by_asset.values()) == {12}

    def test_s4_recovery_one_redrive_launches_the_dead_lettered_backlog_within_the_cap(self, table):
        """Writes stop; the launches that ran out of deferrals sit in the dead-letter queue. One redrive
        gives each a fresh budget, and the backlog launches subject only to the cap."""
        h = Harness(table, _rate(perWorkflowPerMinute=5), seed=11)
        total = 0
        for second in range(30):
            batch = [h.upload_message("a1", f"f{total + i}.glb") for i in range(10)]
            total += 10
            h.step(batch)
        assert h.run_until_idle()
        parked = len(h.dlq)
        assert parked > 0, "the overload must reach the dead-letter queue for this shape to prove the redrive"
        before = len(h.launches)
        h.redrive()
        assert h.run_until_idle()
        assert not h.queue and not h.dlq
        assert len(h.launches) == total and len(h.launches) - before == parked
        assert max(h.per_minute().values()) <= 5

    def test_a_redriven_launch_has_a_fresh_defer_budget(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1), seed=1)
        descriptor = {"version": 1, "workflowDatabaseId": "GLOBAL", "workflowId": "wfRate", "deferCount": 10,
                      "reason": lt.RATE_DEFER_LIMIT_REASON,
                      "body": {"triggerType": "fileUpload", "outputDatabaseId": "d", "outputAssetId": "a"}}
        # the minute's single slot is taken, so the redriven launch defers again rather than dead-lettering
        h.limiter.acquire("GLOBAL:wfRate", "d:a", lt.LaunchRate(None, 1))
        h.deliver([json.dumps({wd.DEFERRED_LAUNCH_KEY: descriptor})])
        assert not h.dlq and len(h.queue) == 1
        assert json.loads(h.queue[0][1])[wd.DEFERRED_LAUNCH_KEY]["deferCount"] == 1
        assert "reason" not in json.loads(h.queue[0][1])[wd.DEFERRED_LAUNCH_KEY]

    def test_a_launch_that_was_not_dead_lettered_keeps_its_count(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1), seed=1)
        descriptor = {"version": 1, "workflowDatabaseId": "GLOBAL", "workflowId": "wfRate", "deferCount": 10,
                      "body": {"triggerType": "fileUpload", "outputDatabaseId": "d", "outputAssetId": "a"}}
        h.limiter.acquire("GLOBAL:wfRate", "d:a", lt.LaunchRate(None, 1))
        h.deliver([json.dumps({wd.DEFERRED_LAUNCH_KEY: descriptor})])
        assert len(h.dlq) == 1 and not h.queue

    def test_a_dead_lettered_launch_names_its_reason(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1), seed=1)
        for start in range(0, 120, 10):
            h.step([h.upload_message("a1", f"f{i}.glb") for i in range(start, start + 10)])
        for _ in range(3 * 3600):
            h.step()
            if h.dlq:
                break
        assert h.dlq, "a sustained overload ends in the dead-letter queue"
        descriptor = json.loads(h.dlq[0])[wd.DEFERRED_LAUNCH_KEY]
        assert descriptor["reason"] == lt.RATE_DEFER_LIMIT_REASON
        assert descriptor["deferCount"] == lt.MAX_RATE_DEFERS


@pytest.mark.unit
class TestBehaviour:
    def test_no_launch_rate_touches_no_counter_and_sends_nothing(self, table):
        h = Harness(table, {})
        for n in range(40):
            h.step([h.upload_message("a1", f"f{n}.glb")])
        assert len(h.launches) == 40
        assert h.sends == 0
        assert table.scan()["Items"] == []
        assert wd._counters.snapshot()[dm.LAUNCHES_RATE_DEFERRED] == 0

    def test_a_deferred_launch_runs_only_its_own_workflow(self, table):
        """The descriptor carries the body of one trigger, so a replay never relaunches the others."""
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.step([h.upload_message("a1", "f0.glb"), h.upload_message("a1", "f1.glb")])
        assert len(h.launches) == 1 and len(h.queue) == 1
        descriptor = json.loads(h.queue[0][1])[wd.DEFERRED_LAUNCH_KEY]
        assert descriptor["workflowId"] == "wfRate" and descriptor["body"]["triggerType"] == "fileUpload"
        assert descriptor["deferCount"] == 1
        # the one invocation that deferred reported it in its metrics
        assert wd._counters.snapshot()[dm.LAUNCHES_RATE_DEFERRED] == 1

    def test_the_delay_grows_with_each_deferral(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1), seed=2)
        h.step([h.upload_message("a1", f"f{i}.glb") for i in range(2)])
        delays = []
        for _ in range(6):
            due, body = h.queue[0]
            delays.append(due - h.t + 1)
            h.t = due
            h.queue = []
            h.deliver([body])
            # the minute counter is full again within the same minute, so it defers again
            if not h.queue:
                break
        assert delays == sorted(delays) or delays[0] <= delays[-1]

    def test_a_limit_removed_before_the_replay_lets_the_launch_go(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.step([h.upload_message("a1", f"f{i}.glb") for i in range(3)])
        assert len(h.launches) == 1 and len(h.queue) == 2
        h.system_config = {}
        h.t += 1000
        h.run_until_idle()
        assert len(h.launches) == 3

    def test_an_unreadable_counter_table_launches_instead_of_dropping(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))

        class Broken:
            def acquire(self, *a, **k):
                raise RuntimeError("throttled")
        h.limiter = Broken()
        h.step([h.upload_message("a1", f"f{i}.glb") for i in range(4)])
        assert len(h.launches) == 4 and h.sends == 0

    def test_a_failed_defer_launches_instead_of_dropping(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.send_message = MagicMock(side_effect=RuntimeError("queue gone"))
        wd._counters.reset()
        records = [{"messageId": "m0", "body": h.upload_message("a1", f"f{i}.glb")} for i in range(3)]
        wd._workflow_row_cache.clear()
        with patch.object(wd, "_event_source_prefix", ""), \
             patch.object(wd, "_list_fileupload_triggers", return_value=[TRIGGER]), \
             patch.object(wd, "_resolve_asset_relative_key", side_effect=h.resolve), \
             patch.object(wd, "_invoke_execute", side_effect=h.invoke_execute), \
             patch.object(wd, "_launch_rate_limiter", h.limiter), \
             patch.object(wd, "_dispatch_queue_url", QUEUE), \
             patch.object(wd.sqs_client, "send_message", h.send_message), \
             patch.object(wd.workflow_storage_table_v2, "get_item", return_value={"Item": {
                 "enabled": True, "systemConfig": {"inputFileArity": "one", **h.system_config}}}):
            wd.lambda_handler({"Records": records}, MagicMock())
        assert len(h.launches) == 3

    def test_without_queue_urls_a_limited_launch_is_launched(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        body_a = {"outputDatabaseId": "d", "outputAssetId": "a"}
        body_b = {"outputDatabaseId": "d", "outputAssetId": "b"}
        wd._workflow_row_cache.clear()
        with patch.object(wd, "_dispatch_queue_url", ""), patch.object(wd, "_launch_rate_limiter", h.limiter), \
             patch.object(wd.workflow_storage_table_v2, "get_item", return_value={"Item": {
                 "systemConfig": h.system_config}}):
            assert wd._admit_launch("GLOBAL", "wfRate", body_a) is True   # within the limit
            assert wd._admit_launch("GLOBAL", "wfRate", body_b) is True   # over it, but nowhere to defer


@pytest.mark.unit
class TestReplayChecks:
    ROWS = [TRIGGER]

    def _descriptor(self, **over):
        descriptor = {"version": 1, "workflowDatabaseId": "GLOBAL", "workflowId": "wfRate", "deferCount": 1,
                      "body": {"triggerType": "fileUpload", "outputDatabaseId": "d", "outputAssetId": "a"}}
        descriptor.update(over)
        return descriptor

    def _replay(self, descriptor, rows=None, workflow_row=None):
        wd._workflow_row_cache.clear()
        with patch.object(wd, "_invoke_execute", return_value=True) as invoke, \
             patch.object(wd.workflow_storage_table_v2, "get_item", return_value={
                 "Item": workflow_row if workflow_row is not None else {"enabled": True, "systemConfig": {}}}):
            launched = wd._replay_deferred_launch(descriptor, self.ROWS if rows is None else rows)
        return launched, invoke

    def test_a_good_descriptor_launches(self):
        launched, invoke = self._replay(self._descriptor())
        assert launched == 1 and invoke.call_count == 1

    @pytest.mark.parametrize("over", [
        {"version": 2}, {"workflowId": 5}, {"body": []}, {"body": {"triggerType": "other"}},
        {"deferCount": -1}, {"deferCount": True}, {"deferCount": "1"}])
    def test_a_malformed_descriptor_launches_nothing(self, over):
        launched, invoke = self._replay(self._descriptor(**over))
        assert launched == 0 and not invoke.called

    def test_a_non_dict_descriptor_launches_nothing(self):
        assert self._replay("launch everything")[0] == 0

    def test_a_workflow_without_an_enabled_trigger_launches_nothing(self):
        disabled = dict(TRIGGER, enabled=False)
        for rows in ([], [disabled], [dict(TRIGGER, workflowId="other")]):
            launched, invoke = self._replay(self._descriptor(), rows=rows)
            assert launched == 0 and not invoke.called

    def test_an_archived_workflow_launches_nothing(self):
        launched, invoke = self._replay(self._descriptor(), workflow_row={"archived": True})
        assert launched == 0 and not invoke.called

    def test_the_descriptor_finder_ignores_upload_messages(self):
        assert wd._deferred_descriptor({"body": json.dumps({"detail": {}})}) is None
        assert wd._deferred_descriptor({"body": "not json but mentions vamsDeferredLaunch"}) is None
        assert wd._deferred_descriptor({"body": json.dumps({wd.DEFERRED_LAUNCH_KEY: {"a": 1}})}) == {"a": 1}
        assert wd._deferred_descriptor("junk") is None


EXCLUDING_TRIGGER = {**TRIGGER, "triggerConfig": {**TRIGGER["triggerConfig"],
                                                   "excludeAssetCapabilities": ["exampleCapability"]}}


OTHER_EXCLUDING_TRIGGER = {**TRIGGER, "triggerConfig": {**TRIGGER["triggerConfig"],
                                                         "excludeAssetCapabilities": ["otherCapability"]}}


def _replay(h, minutes_later=1000):
    """Deliver every queued deferred launch once, `minutes_later` seconds on, as one invocation."""
    h.t += minutes_later
    due = [m for _, m in h.queue]
    h.queue = []
    h.deliver(due)


@pytest.mark.unit
class TestExclusionAndRateLimit:
    def test_an_excluded_asset_never_counts_against_the_rate_and_a_plain_one_is_deferred(self, table):
        """One upload batch: an excluded asset, then two plain assets, with one launch a minute. The excluded
        file takes no slot (the first plain asset launches), the second plain asset is deferred, and each
        outcome is counted once."""
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.triggers = [EXCLUDING_TRIGGER]
        h.asset_capabilities = {"a1": ["exampleCapability"]}
        h.deliver([h.upload_message("a1", "f0.glb"), h.upload_message("a2", "f1.glb"),
                   h.upload_message("a3", "f2.glb")])
        assert [asset for _, asset in h.launches] == ["a2"]
        assert len(h.queue) == 1
        assert json.loads(h.queue[0][1])[wd.DEFERRED_LAUNCH_KEY]["body"]["outputAssetId"] == "a3"
        counts = wd._counters.snapshot()
        assert counts[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 1
        assert counts[dm.LAUNCHES_RATE_DEFERRED] == 1
        assert counts[dm.LAUNCHES_STARTED] == 1
        assert counts[dm.LAUNCHES_RATE_DEAD_LETTERED] == 0
        # the one workflow counter row was raised once, by the launch that went ahead
        rows = [r for r in table.scan()["Items"] if "|workflow|" in r["lockKey"]]
        assert len(rows) == 1 and rows[0]["launchCount"] == 1

    def test_a_deferred_launch_is_checked_against_the_exclusion_when_it_is_replayed(self, table):
        """The asset gained the capability while its launch waited: the replay launches nothing, counts the
        exclusion as a first attempt would, and does not defer again."""
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.triggers = [EXCLUDING_TRIGGER]
        h.deliver([h.upload_message("a1", "f0.glb"), h.upload_message("a2", "f1.glb")])
        assert [asset for _, asset in h.launches] == ["a1"] and len(h.queue) == 1
        h.asset_capabilities = {"a2": ["exampleCapability"]}
        _replay(h)
        assert [asset for _, asset in h.launches] == ["a1"]
        assert not h.queue and not h.dlq
        counts = wd._counters.snapshot()
        assert counts[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 1
        assert counts[dm.LAUNCHES_RATE_DEFERRED] == 0 and counts[dm.LAUNCHES_STARTED] == 0
        assert counts[dm.LAUNCHES_NOT_DISPATCHABLE] == 0

    def test_a_replay_launches_when_only_one_of_two_excluding_triggers_matches_the_asset(self, table):
        """The descriptor does not say which trigger sent it, so a trigger that does not exclude the asset
        keeps the launch: both triggers name an exclusion, only one matches the asset, and the replay goes ahead."""
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.triggers = [EXCLUDING_TRIGGER, OTHER_EXCLUDING_TRIGGER]
        h.deliver([h.upload_message("a1", "f0.glb"), h.upload_message("a2", "f1.glb")])
        assert [asset for _, asset in h.launches] == ["a1"] and h.queue
        h.asset_capabilities = {"a2": ["exampleCapability"]}
        _replay(h)
        assert h.run_until_idle()
        assert "a2" in [asset for _, asset in h.launches]
        assert wd._counters.snapshot()[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 0

    def test_a_deferred_launch_for_an_asset_that_stays_plain_still_launches(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.triggers = [EXCLUDING_TRIGGER]
        h.deliver([h.upload_message("a1", "f0.glb"), h.upload_message("a2", "f1.glb")])
        _replay(h)
        assert sorted(asset for _, asset in h.launches) == ["a1", "a2"]
        assert wd._counters.snapshot()[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 0

    def test_a_replay_without_any_exclusion_reads_no_asset_row(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.deliver([h.upload_message("a1", "f0.glb"), h.upload_message("a2", "f1.glb")])
        h.read_asset_row = MagicMock(side_effect=AssertionError("no asset read"))
        _replay(h)
        assert h.read_asset_row.call_count == 0
        assert len(h.launches) == 2

    def test_an_unreadable_asset_row_on_replay_launches(self, table):
        h = Harness(table, _rate(perWorkflowPerMinute=1))
        h.triggers = [EXCLUDING_TRIGGER]
        h.deliver([h.upload_message("a1", "f0.glb"), h.upload_message("a2", "f1.glb")])
        h.read_asset_row = MagicMock(side_effect=RuntimeError("read failed"))
        _replay(h)
        assert sorted(asset for _, asset in h.launches) == ["a1", "a2"]
