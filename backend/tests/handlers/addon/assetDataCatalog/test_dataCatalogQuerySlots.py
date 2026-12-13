# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The query slots and the per-user scan counter (spec 9.6), over a moto query-state table. The races are staged
at the write: a callback or a thread runs between the read of a slot and its conditional put."""

import os
import random
import threading
from decimal import Decimal
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQuerySlots as slots

pytestmark = pytest.mark.unit

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
NOW = 1_800_000_000
RUNTIME = 600


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        yield ddb.create_table(
            TableName="t-query", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "queryKey", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "queryKey", "AttributeType": "S"}])


def _acquire(table, query_id, user="u1", *, max_concurrent=3, max_per_user=2, now=NOW, on_expired=None, rng=None):
    return slots.acquire_slots(table, query_id, user, max_concurrent=max_concurrent, max_per_user=max_per_user,
                               max_runtime_seconds=RUNTIME, now=now, on_expired=on_expired or (lambda owner: None),
                               rng=rng or random.Random(1))


def _row(table, key):
    return table.get_item(Key={"queryKey": key}).get("Item")


def test_acquire_takes_a_user_slot_then_a_deployment_slot(table):
    lease = _acquire(table, "q1")
    assert lease.user_slot_key.startswith("USERSLOT#u1#") and lease.slot_key.startswith("SLOT#")
    for key in (lease.user_slot_key, lease.slot_key):
        row = _row(table, key)
        assert row["leaseOwnerQueryId"] == "q1"
        assert row["leaseExpiresAt"] == NOW + RUNTIME + slots.LEASE_GRACE_SECONDS
        assert row["expiresAt"] == row["leaseExpiresAt"] + 86400


def test_contention_raises_no_slot_when_all_held(table):
    for index in range(3):
        _acquire(table, f"q{index}", user=f"user{index}")
    with pytest.raises(slots.NoSlotAvailable):
        _acquire(table, "q9", user="someone-else")


def test_user_cap_reached_before_deployment_slots(table):
    _acquire(table, "q1")
    _acquire(table, "q2")
    with pytest.raises(slots.NoSlotAvailable):
        _acquire(table, "q3")
    held = [item["queryKey"] for item in table.scan()["Items"] if item["queryKey"].startswith("SLOT#")]
    assert len(held) == 2  # the third request took nothing at the deployment level


def test_deployment_slot_failure_releases_the_user_slot(table):
    for index in range(3):
        _acquire(table, f"q{index}", user=f"user{index}")
    with pytest.raises(slots.NoSlotAvailable):
        _acquire(table, "q9", user="fresh")
    assert [item for item in table.scan()["Items"] if item["queryKey"].startswith("USERSLOT#fresh")] == []


def test_slots_tried_in_random_order():
    orders = set()
    for seed in range(12):
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name=REGION)
            fresh = ddb.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                                     KeySchema=[{"AttributeName": "queryKey", "KeyType": "HASH"}],
                                     AttributeDefinitions=[{"AttributeName": "queryKey", "AttributeType": "S"}])
            orders.add(_acquire(fresh, "q", max_concurrent=5, rng=random.Random(seed)).slot_key)
    assert len(orders) > 1


def test_release_only_by_owner(table):
    lease = _acquire(table, "q1")
    slots.release_slots(table, "someone-else", [lease.slot_key, lease.user_slot_key])
    assert _row(table, lease.slot_key) is not None and _row(table, lease.user_slot_key) is not None
    slots.release_slots(table, "q1", [lease.slot_key, lease.user_slot_key, "SLOT#never-held"])
    assert _row(table, lease.slot_key) is None and _row(table, lease.user_slot_key) is None


def test_table_unavailable_raises_slots_unavailable():
    with mock_aws():
        missing = boto3.resource("dynamodb", region_name=REGION).Table("no-such-table")
        with pytest.raises(slots.SlotsUnavailable):
            _acquire(missing, "q1")
        with pytest.raises(slots.SlotsUnavailable):
            slots.read_user_bytes(missing, "u1", 1)
        with pytest.raises(slots.SlotsUnavailable):
            slots.add_user_bytes(missing, "u1", 1, 5)
        with pytest.raises(slots.SlotsUnavailable):
            slots.release_slots(missing, "q1", ["SLOT#0"])


def test_expired_slot_calls_on_expired_before_the_put(table):
    first = _acquire(table, "old", max_concurrent=1, max_per_user=1)
    calls = []

    def on_expired(owner):
        # At the call the old row is still in place: the put has not happened yet.
        calls.append((owner, _row(table, first.slot_key)["leaseOwnerQueryId"]))

    later = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 1
    lease = _acquire(table, "new", max_concurrent=1, max_per_user=1, now=later, on_expired=on_expired)
    assert calls == [("old", "old"), ("old", "old")]  # the user slot row and the deployment slot row
    assert lease.slot_key == first.slot_key
    assert _row(table, lease.slot_key)["leaseOwnerQueryId"] == "new"


def test_a_held_lease_is_not_taken_over(table):
    _acquire(table, "old", max_concurrent=1, max_per_user=1)
    spy = MagicMock()
    with pytest.raises(slots.NoSlotAvailable):
        _acquire(table, "new", max_concurrent=1, max_per_user=1, now=NOW + RUNTIME, on_expired=spy)
    spy.assert_not_called()


def test_a_takeover_that_fails_leaves_the_slot_alone(table):
    _acquire(table, "old", max_concurrent=1, max_per_user=1)

    def failing(owner):
        raise RuntimeError("could not stop")

    later = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 1
    with pytest.raises(slots.NoSlotAvailable):
        _acquire(table, "new", max_concurrent=1, max_per_user=1, now=later, on_expired=failing)
    assert _row(table, "SLOT#0")["leaseOwnerQueryId"] == "old"


def test_two_takeovers_of_one_expired_slot_give_it_to_one(table):
    """Both callers read the row as expired and stop its owner; only one conditional put can win."""
    _acquire(table, "old", max_concurrent=1, max_per_user=1)
    later = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 1
    winners, losers = [], []
    gate = threading.Barrier(2)

    def contender(name):
        def on_expired(owner):
            try:
                gate.wait(timeout=5)  # both have read the expired row before either puts
            except threading.BrokenBarrierError:
                pass
        try:
            winners.append(_acquire(table, name, user=name, max_concurrent=1, max_per_user=1, now=later,
                                    on_expired=on_expired).slot_key)
        except slots.NoSlotAvailable:
            losers.append(name)

    threads = [threading.Thread(target=contender, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert len(winners) == 1 and len(losers) == 1
    assert _row(table, "SLOT#0")["leaseOwnerQueryId"] in ("a", "b")
    # The loser released the user slot it had taken before the deployment slot failed.
    held = [item["queryKey"] for item in table.scan()["Items"]
            if item["queryKey"].startswith("USERSLOT#") and item["leaseOwnerQueryId"] in ("a", "b")]
    assert len(held) == 1


def test_a_put_that_loses_between_read_and_write_moves_on(table):
    """A stale read: the row looked free, another caller took it before this put."""
    real_put = table.put_item
    state = {"first": True}

    def racing_put(**kwargs):
        if state["first"] and kwargs["Item"]["queryKey"].startswith("SLOT#"):
            state["first"] = False
            real_put(Item={"queryKey": kwargs["Item"]["queryKey"], "leaseOwnerQueryId": "rival",
                           "leaseExpiresAt": NOW + 999, "expiresAt": NOW + 9999})
        return real_put(**kwargs)

    table.put_item = racing_put
    lease = _acquire(table, "q1", max_concurrent=2, max_per_user=1)
    assert _row(table, lease.slot_key)["leaseOwnerQueryId"] == "q1"
    assert [_row(table, key)["leaseOwnerQueryId"] for key in ("SLOT#0", "SLOT#1")].count("rival") == 1


def test_hour_bucket_and_seconds_to_next_hour():
    assert slots.hour_bucket(0) == 0 and slots.hour_bucket(3599.9) == 0 and slots.hour_bucket(3600) == 1
    assert slots.seconds_to_next_hour(0) == 3600
    assert slots.seconds_to_next_hour(3599) == 1
    assert slots.seconds_to_next_hour(3600 * 5 + 10) == 3590
    assert slots.seconds_to_next_hour(3599.7) >= 1


def test_add_user_bytes_accumulates_and_sets_ttl(table):
    slots.add_user_bytes(table, "u1", 7, 100)
    slots.add_user_bytes(table, "u1", 7, 50)
    row = _row(table, slots.user_bytes_key("u1", 7))
    assert row["bytes"] == Decimal(150)
    assert row["expiresAt"] == 8 * 3600 + 86400
    assert slots.read_user_bytes(table, "u1", 7) == 150
    assert slots.read_user_bytes(table, "u1", 8) == 0 and slots.read_user_bytes(table, "u2", 7) == 0


def test_concurrent_adds_are_not_lost(table):
    threads = [threading.Thread(target=slots.add_user_bytes, args=(table, "u1", 1, 10)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert slots.read_user_bytes(table, "u1", 1) == 80


def test_a_user_id_with_separators_cannot_reach_another_users_row():
    assert slots.user_slot_key("a#1", 0) != slots.user_slot_key("a", 10)
    assert slots.user_bytes_key("a#1", 5) != slots.user_bytes_key("a", 15)


def test_slot_and_counter_errors_carry_no_aws_text(table):
    error = ClientError({"Error": {"Code": "ProvisionedThroughputExceededException",
                                   "Message": "secret table name t-query"}}, "PutItem")
    broken = MagicMock()
    broken.get_item.return_value = {}
    broken.put_item.side_effect = error
    with pytest.raises(slots.SlotsUnavailable) as raised:
        _acquire(broken, "q1")
    assert "secret" not in str(raised.value)
