# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The launcher's own checks before executeWorkflow (throughput items 2 to 5): the asset gate (a copy of a started
run, an asset with a run in flight, the next run's promotion), fair launch slots across assets, the slot read that
replaces a 5 GB synchronous call per wait, and the release of a dead-lettered launch so the reconcile sweep
catalogues what it would have."""

import json
import time
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as dcs
from backend.tests.handlers.addon.assetDataCatalog.test_catalogLauncher import (
    BODY, DLQ_URL, QUEUE_URL, _answer, _failures, _load, _record, _result, _run, _sent)
from common.workflows import executionLocks as el

pytestmark = pytest.mark.unit

WHOLE = dict(BODY, relativeFileKey="/", versionId="", runId="r2", reason="coalesced")


@pytest.fixture
def launcher(monkeypatch):
    module = _load(monkeypatch)
    module.lambda_client.invoke.return_value = _answer(200)
    return module


def _state(launcher, record):
    launcher.state_table.get_item.return_value = {"Item": dict(record, recordKey="ASSET")}


def _slot_rows(launcher, held):
    """Slot rows held (index -> acquired seconds ago) for the slot read."""
    now = int(time.time())
    rows = [{el.LOCK_KEY_ATTRIBUTE: el.system_slot_key("GLOBAL", "system-asset-data-catalog", index),
             el.EXPIRES_AT_ATTRIBUTE: now + 3600, el.ACQUIRED_AT_ATTRIBUTE: el._iso(now - age)}
            for index, age in held.items()]
    launcher.dynamodb.batch_get_item.return_value = {"Responses": {launcher.locks_table_name: rows}}


def _active(run_id, started_ago=60, ended=False):
    entry = {"runId": run_id, "executionId": f"x-{run_id}", "startedAt": int(time.time()) - started_ago}
    if ended:
        entry["endedAt"] = int(time.time())
    return entry


# ---------------------------------------------------------------------------------------------------------------
# The asset gate (items 2 and 3)
# ---------------------------------------------------------------------------------------------------------------

class TestAssetGate:
    def test_a_copy_of_a_started_whole_asset_run_is_dropped_without_an_invoke(self, launcher):
        _state(launcher, {"openRuns": [_active("r2")]})
        assert _failures(_run(launcher, _record(body=WHOLE))) == []
        launcher.lambda_client.invoke.assert_not_called()
        assert _result(launcher) == "dropped" and _sent(launcher) == []

    def test_a_single_file_repair_of_a_catalogued_version_is_never_taken_for_a_copy(self, launcher):
        # Single-file run ids come from the path and version, so an earlier run of that version shares it.
        _state(launcher, {"openRuns": [_active("run1", ended=True)]})
        _run(launcher, _record())
        launcher.lambda_client.invoke.assert_called_once()

    def test_an_asset_with_another_run_active_waits_without_an_invoke(self, launcher):
        _state(launcher, {"openRuns": [_active("r1")]})
        assert _failures(_run(launcher, _record(body=WHOLE))) == []
        launcher.lambda_client.invoke.assert_not_called()
        launcher.dynamodb.batch_get_item.assert_not_called()      # no slot read either
        [again] = _sent(launcher)
        assert again["QueueUrl"] == QUEUE_URL and json.loads(again["MessageBody"])["slotWaits"] == 1
        assert _result(launcher) == "waited"

    def test_a_run_older_than_its_claim_lifetime_does_not_hold_the_asset(self, launcher):
        _state(launcher, {"openRuns": [_active("r1", started_ago=dcs.CLAIM_TTL_SECONDS + 1)]})
        _run(launcher, _record(body=WHOLE))
        launcher.lambda_client.invoke.assert_called_once()

    def test_the_next_run_waits_while_the_pending_run_is_in_flight(self, launcher):
        _state(launcher, {"pendingWholeAssetRunId": "r1", "plannedAt": dcs.iso_at(time.time() - 30),
                          "nextWholeAssetRunId": "r2", "nextWholeAssetReason": "coalesced"})
        _run(launcher, _record(body=WHOLE))
        launcher.lambda_client.invoke.assert_not_called()
        launcher.state_table.update_item.assert_not_called()
        assert _result(launcher) == "waited"

    def test_the_next_run_is_promoted_once_the_pending_run_committed(self, launcher):
        _state(launcher, {"nextWholeAssetRunId": "r2", "nextWholeAssetReason": "coalesced",
                          "nextSince": "2026-12-17T10:00:00Z"})
        _run(launcher, _record(body=WHOLE))
        [promote] = launcher.state_table.update_item.call_args_list
        # The condition's behaviour against a real table is test_promotion_against_a_real_table; here, what it names.
        values = promote.kwargs["ExpressionAttributeValues"]
        assert values[":run"] == "r2" and ":stale" not in values
        assert values[":since"] == "2026-12-17T10:00:00Z"
        assert "REMOVE plannedAt, nextWholeAssetRunId" in promote.kwargs["UpdateExpression"]
        launcher.lambda_client.invoke.assert_called_once()
        assert _result(launcher) == "launched"

    def test_a_pending_run_that_ended_without_committing_is_replaced(self, launcher):
        _state(launcher, {"pendingWholeAssetRunId": "r1", "plannedAt": dcs.iso_at(time.time() - 30),
                          "openRuns": [_active("r1", ended=True)],
                          "nextWholeAssetRunId": "r2", "nextWholeAssetReason": "coalesced"})
        _run(launcher, _record(body=WHOLE))
        [promote] = launcher.state_table.update_item.call_args_list
        assert promote.kwargs["ExpressionAttributeValues"][":stale"] == "r1"
        launcher.lambda_client.invoke.assert_called_once()

    def test_a_promotion_that_loses_a_race_reads_again_and_waits(self, launcher):
        _state(launcher, {"nextWholeAssetRunId": "r2", "nextWholeAssetReason": "coalesced"})
        launcher.state_table.update_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "UpdateItem")
        _run(launcher, _record(body=WHOLE))
        assert launcher.state_table.update_item.call_count == 2
        launcher.lambda_client.invoke.assert_not_called()
        assert _result(launcher) == "waited"


class TestFairness:
    """At most one catalog run per asset holds a launch slot, so 50 busy assets cannot keep an ordinary asset from a
    slot (load test P3: the probe waited 3,267 s behind 50 hot assets)."""

    def test_busy_assets_hold_one_slot_each_and_an_ordinary_asset_launches_at_once(self, launcher):
        slots = {}
        records = {}

        def read_record(Key, **_kwargs):
            asset = Key["databaseId:assetId"].split(":", 1)[1]
            return {"Item": records[asset]} if asset in records else {}
        launcher.state_table.get_item.side_effect = read_record

        def read_slots(**_kwargs):
            now = int(time.time())
            rows = [{el.LOCK_KEY_ATTRIBUTE: el.system_slot_key("GLOBAL", "system-asset-data-catalog", i),
                     el.EXPIRES_AT_ATTRIBUTE: now + 3600, el.ACQUIRED_AT_ATTRIBUTE: el._iso(now)} for i in slots]
            return {"Responses": {launcher.locks_table_name: rows}}
        launcher.dynamodb.batch_get_item.side_effect = read_slots

        def execute(**kwargs):
            event = json.loads(kwargs["Payload"])
            body = json.loads(event["body"])
            asset = body["inputFiles"][0]["assetId"]
            free = event["systemExecution"]["concurrencySlots"]["candidates"]
            slots[free[0]] = asset
            records[asset] = {"recordKey": "ASSET", "openRuns": [_active(f"run-{asset}")]}
            return _answer(200)
        launcher.lambda_client.invoke.side_effect = execute

        # Three launches for each of 50 hot assets arrive before the probe.
        for copy in range(3):
            for n in range(50):
                _run(launcher, _record(f"h{n}-{copy}", dict(WHOLE, assetId=f"hot{n}", runId=f"r{n}-{copy}")))
        assert len(slots) == 5 and len(set(slots.values())) == 5             # five assets, one slot each
        assert launcher.lambda_client.invoke.call_count == 5                 # no call while every slot is held
        # A run ends and frees its slot: the probe, an ordinary asset, takes it on its first try.
        slots.pop(0)
        _run(launcher, _record("probe", dict(WHOLE, assetId="probe", runId="rp")))
        assert slots[0] == "probe" and _result(launcher) == "launched"


# ---------------------------------------------------------------------------------------------------------------
# The slot read (item 4)
# ---------------------------------------------------------------------------------------------------------------

class TestSlotRead:
    def test_every_slot_held_waits_without_calling_execute_workflow(self, launcher):
        _slot_rows(launcher, {i: 10 for i in range(5)})
        assert _failures(_run(launcher, _record())) == []
        launcher.lambda_client.invoke.assert_not_called()
        assert _result(launcher) == "waited"
        request = launcher.dynamodb.batch_get_item.call_args.kwargs["RequestItems"][launcher.locks_table_name]
        assert request["ConsistentRead"] is True and len(request["Keys"]) == 5

    def test_the_free_slots_are_the_candidates(self, launcher):
        _slot_rows(launcher, {0: 10, 2: 10, 4: 10})
        _run(launcher, _record())
        event = json.loads(launcher.lambda_client.invoke.call_args.kwargs["Payload"])
        assert event["systemExecution"]["concurrencySlots"] == {"count": 5, "candidates": [1, 3]}

    def test_an_expired_row_is_free(self, launcher):
        now = int(time.time())
        launcher.dynamodb.batch_get_item.return_value = {"Responses": {launcher.locks_table_name: [
            {el.LOCK_KEY_ATTRIBUTE: el.system_slot_key("GLOBAL", "system-asset-data-catalog", i),
             el.EXPIRES_AT_ATTRIBUTE: now - 1} for i in range(5)]}}
        _run(launcher, _record())
        launcher.lambda_client.invoke.assert_called_once()

    def test_an_old_held_slot_is_offered_so_execute_workflow_can_take_over_a_lost_holder(self, launcher):
        _slot_rows(launcher, {0: 10, 1: 10, 2: launcher.SLOT_STRANDED_CHECK_SECONDS + 5, 3: 10, 4: 10})
        _run(launcher, _record())
        event = json.loads(launcher.lambda_client.invoke.call_args.kwargs["Payload"])
        assert event["systemExecution"]["concurrencySlots"]["candidates"] == [2]

    def test_keys_the_read_left_unprocessed_count_as_free(self, launcher):
        key = el.system_slot_key("GLOBAL", "system-asset-data-catalog", 3)
        _slot_rows(launcher, {i: 10 for i in range(5) if i != 3})
        launcher.dynamodb.batch_get_item.return_value["UnprocessedKeys"] = {
            launcher.locks_table_name: {"Keys": [{el.LOCK_KEY_ATTRIBUTE: key}]}}
        _run(launcher, _record())
        event = json.loads(launcher.lambda_client.invoke.call_args.kwargs["Payload"])
        assert event["systemExecution"]["concurrencySlots"]["candidates"] == [3]

    def test_a_large_slot_count_reads_a_sample_of_one_hundred(self, monkeypatch):
        module = _load(monkeypatch, LAUNCHER_SLOT_COUNT="400")
        module.lambda_client.invoke.return_value = _answer(200)
        _run(module, _record())
        request = module.dynamodb.batch_get_item.call_args.kwargs["RequestItems"][module.locks_table_name]
        assert len(request["Keys"]) == 100
        event = json.loads(module.lambda_client.invoke.call_args.kwargs["Payload"])
        assert len(event["systemExecution"]["concurrencySlots"]["candidates"]) == 16

    def test_slot_request_keeps_only_valid_distinct_candidates(self):
        assert cl.slot_request(5, [4, 4, 1, 9]) == {"count": 5, "candidates": [1, 4]}
        assert cl.slot_request(5, []) == {"count": 5}


# ---------------------------------------------------------------------------------------------------------------
# A launch given up (item 5)
# ---------------------------------------------------------------------------------------------------------------

def _updates(launcher):
    return [(c.kwargs["UpdateExpression"], c.kwargs["ConditionExpression"])
            for c in launcher.state_table.update_item.call_args_list]


class TestGivenUp:
    def test_the_slot_wait_limit_releases_the_marker_and_marks_the_asset_for_the_sweep(self, launcher):
        _slot_rows(launcher, {i: 10 for i in range(5)})
        _run(launcher, _record(body=dict(WHOLE, slotWaits=cl.MAX_SLOT_WAITS)))
        assert [m["MessageAttributes"]["reason"]["StringValue"] for m in _sent(launcher)] == ["slotWaitLimit"]
        updates = _updates(launcher)
        assert updates[0][1] == "pendingWholeAssetRunId = :run AND attribute_not_exists(plannedAt)"
        assert updates[1][1] == "nextWholeAssetRunId = :run"
        assert updates[2][0] == "SET coverageCheckDue = :t, launchDeadLetteredAt = :at"

    def test_the_defer_limit_releases_the_marker(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(
            400, {"code": "EXECUTION_LOCK_CONFLICT", "message": el.LOCK_CONFLICT_MESSAGE})
        _run(launcher, _record(body=dict(WHOLE, deferCount=cl.MAX_DEFERS)))
        assert [m["QueueUrl"] for m in _sent(launcher)] == [DLQ_URL]
        assert len(_updates(launcher)) == 3

    def test_the_last_receive_of_a_retried_launch_releases_the_marker(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(500, {"message": "boom"})
        record = _record(body=WHOLE)
        record["attributes"] = {"ApproximateReceiveCount": "2"}
        assert _failures(_run(launcher, record)) == ["m1"]
        assert _updates(launcher) == []                                     # SQS will deliver it again
        record["attributes"] = {"ApproximateReceiveCount": "3"}
        assert _failures(_run(launcher, record)) == ["m1"]                  # then SQS dead-letters it
        assert len(_updates(launcher)) == 3

    def test_a_failed_release_does_not_change_the_messages_fate(self, launcher):
        _slot_rows(launcher, {i: 10 for i in range(5)})
        launcher.state_table.update_item.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "UpdateItem")
        assert _failures(_run(launcher, _record(body=dict(WHOLE, slotWaits=cl.MAX_SLOT_WAITS)))) == []
        assert _result(launcher) == "deadLettered"


def test_release_writes_against_a_real_table(data_catalog_env):
    """``release_dead_lettered_launch`` on the moto table: the unplanned pending marker and the next marker of the
    run go, and the asset is due for the coverage diff; a planned pending run of another id is left alone."""
    from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
        asset_record, launch_ctx, seed_data_catalog_asset)
    seed_data_catalog_asset(pendingWholeAssetRunId="r1", pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z",
                            nextWholeAssetRunId="r2", nextWholeAssetReason="coalesced", nextSince="2026-11-07T10:00:00Z")
    table = launch_ctx().state_table
    dcs.release_dead_lettered_launch(table, "db1", "a1", "r2", "2026-11-07T12:00:00Z")
    record = asset_record()
    assert record["pendingWholeAssetRunId"] == "r1" and "nextWholeAssetRunId" not in record
    assert record["coverageCheckDue"] is True and record["launchDeadLetteredAt"] == "2026-11-07T12:00:00Z"
    dcs.release_dead_lettered_launch(table, "db1", "a1", "r1", "2026-11-07T12:00:00Z")
    assert asset_record()["pendingWholeAssetRunId"] == "r1"                 # it has listed the asset: not released


def test_promotion_against_a_real_table(data_catalog_env):
    from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
        asset_record, launch_ctx, seed_data_catalog_asset)
    seed_data_catalog_asset(nextWholeAssetRunId="r2", nextWholeAssetReason="schemaChange",
                            nextSince="2026-11-07T10:00:00Z", nextLaunchSentAt="2026-11-07T10:00:00Z")
    table = launch_ctx().state_table
    assert dcs.promote_next_whole_asset_run(table, asset_record(), "db1", "a1", "r2", "2026-11-07T10:01:00Z") is True
    record = asset_record()
    assert (record["pendingWholeAssetRunId"], record["pendingWholeAssetReason"], record["pendingSince"]) == (
        "r2", "schemaChange", "2026-11-07T10:00:00Z")
    assert not any(name in record for name in dcs.NEXT_WHOLE_ASSET_ATTRIBUTES)
    assert dcs.promote_next_whole_asset_run(table, record, "db1", "a1", "r2", "2026-11-07T10:01:00Z") is False
