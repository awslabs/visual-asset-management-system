# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog launcher honours the workflow's launch limits (LAUNCHER_LAUNCH_RATE_*): a launch over a limit
waits like one with no free slot (re-sent with a delay, never dropped), a launch that waits for a slot spends
none of the minute's budget, an unreadable counter lets the launch through, and a burst of launches over
several minutes is all launched in the end."""

import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.handlers.addon.assetDataCatalog.catalogLaunch import MAX_SLOT_WAITS
from backend.tests.handlers.addon.assetDataCatalog.test_catalogLauncher import (
    BODY, _answer, _load, _record, _result, _run, _sent)

pytestmark = pytest.mark.unit

TABLE = "locks"


class Clock:
    def __init__(self, start=1_800_000_000):
        self.now = start

    def __call__(self):
        return self.now


@pytest.fixture
def table():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        yield resource.create_table(
            TableName=TABLE, KeySchema=[{"AttributeName": "lockKey", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "lockKey", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")


def _launcher(monkeypatch, table, clock, per_asset="0", per_workflow="0"):
    module = _load(monkeypatch, LAUNCHER_LAUNCH_RATE_PER_ASSET=per_asset, LAUNCHER_LAUNCH_RATE_PER_WORKFLOW=per_workflow)
    module.lambda_client.invoke.side_effect = lambda **kwargs: _answer(200)
    module._limiter = module.lt.LaunchRateLimiter(table, now=clock)
    return module


def _body(index, asset=None):
    return dict(BODY, runId=f"run{index}", assetId=asset or f"ast{index}", relativeFileKey=f"/f{index}.mcap")


def _row_count(table):
    return table.scan()["Count"]


def test_no_limit_touches_no_counter(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock())
    for index in range(5):
        _run(launcher, _record(body=_body(index)))
    assert launcher.lambda_client.invoke.call_count == 5
    assert _row_count(table) == 0


def test_a_launch_over_the_workflow_limit_waits_and_is_sent_again(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock(), per_workflow="2")
    for index in range(3):
        _run(launcher, _record(body=_body(index)))
    assert launcher.lambda_client.invoke.call_count == 2
    assert _result(launcher) == "waited"
    [again] = _sent(launcher)
    message = json.loads(again["MessageBody"])
    assert message["slotWaits"] == 1 and message["runId"] == "run2"
    assert again["DelaySeconds"] >= 15


def test_a_launch_over_the_asset_limit_waits_but_another_asset_launches(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock(), per_asset="1")
    _run(launcher, _record(body=_body(1, asset="asta")))
    _run(launcher, _record(body=_body(2, asset="asta")))
    assert launcher.lambda_client.invoke.call_count == 1 and _result(launcher) == "waited"
    _run(launcher, _record(body=_body(3, asset="astb")))
    assert launcher.lambda_client.invoke.call_count == 2 and _result(launcher) == "launched"


def test_the_limit_resets_with_the_next_minute(monkeypatch, table):
    clock = Clock()
    launcher = _launcher(monkeypatch, table, clock, per_workflow="1")
    _run(launcher, _record(body=_body(1)))
    _run(launcher, _record(body=_body(2)))
    assert launcher.lambda_client.invoke.call_count == 1
    clock.now += 60
    _run(launcher, _record(body=_body(2)))
    assert launcher.lambda_client.invoke.call_count == 2


def test_a_launch_with_no_free_slot_spends_none_of_the_budget(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock(), per_workflow="1")
    launcher._slot_candidates = lambda: []
    _run(launcher, _record(body=_body(1)))
    assert launcher.lambda_client.invoke.call_count == 0 and _row_count(table) == 0


def test_an_unreadable_counter_lets_the_launch_through(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock(), per_workflow="1")

    class Broken:
        def update_item(self, **kwargs):
            raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                              "UpdateItem")

    launcher._limiter = launcher.lt.LaunchRateLimiter(Broken())
    _run(launcher, _record(body=_body(1)))
    assert launcher.lambda_client.invoke.call_count == 1 and _result(launcher) == "launched"


def test_a_malformed_environment_value_is_unlimited(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock(), per_asset="many", per_workflow="-4")
    assert launcher.launch_rate.limited is False


def test_a_rate_wait_past_the_wait_limit_goes_to_the_dlq_not_the_floor(monkeypatch, table):
    launcher = _launcher(monkeypatch, table, Clock(), per_workflow="1")
    _run(launcher, _record(body=_body(1)))
    _run(launcher, _record(body=dict(_body(2), slotWaits=MAX_SLOT_WAITS)))
    assert _result(launcher) == "deadLettered"
    assert _sent(launcher)[-1]["MessageAttributes"]["reason"]["StringValue"] == "slotWaitLimit"


def test_a_burst_over_several_minutes_is_deferred_not_dropped(monkeypatch, table):
    """90 launches across 30 assets, 20 a minute for the workflow and 2 a minute for an asset: every launch is
    deferred while over a limit and all 90 are launched within a few minutes, none dead-lettered."""
    clock = Clock()
    launcher = _launcher(monkeypatch, table, clock, per_asset="2", per_workflow="20")
    pending = [_body(index, asset=f"ast{index % 30}") for index in range(90)]
    launched = set()
    dead_lettered = 0
    for _minute in range(10):
        queue, pending = pending, []
        for body in queue:
            launcher.sqs_client.send_message.reset_mock()
            before = launcher.lambda_client.invoke.call_count
            _run(launcher, _record(body=body))
            if launcher.lambda_client.invoke.call_count > before:
                launched.add(body["runId"])
                continue
            [sent] = _sent(launcher)
            if sent["QueueUrl"] == launcher.dlq_url:
                dead_lettered += 1
            else:
                pending.append(json.loads(sent["MessageBody"]))
        clock.now += 60
        if not pending:
            break
    assert len(launched) == 90 and dead_lettered == 0 and pending == []
