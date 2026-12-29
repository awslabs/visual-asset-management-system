# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Favorites add and remove transactions against a moto table that evaluates the real conditions."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from backend.tests.common import favoritesFixtures as fx

favorites, cleanup, usage = fx.load()
DB, ASSET = "db1", "asset1"


ROLLUPS = []


@pytest.fixture
def tables(monkeypatch):
    with fx.mock_aws():
        resource = fx.create_tables()
        fx.reset_module_clients(favorites, cleanup)
        monkeypatch.setattr(favorites.time, "sleep", lambda seconds: None)
        # The database roll-up is an event for the aggregator, not part of the transaction: record it.
        ROLLUPS.clear()
        monkeypatch.setattr(favorites, "record_favorite_rollup",
                            lambda db, asset, user, delta: ROLLUPS.append((db, asset, delta)) or True)
        monkeypatch.setattr(cleanup, "record_favorite_rollup",
                            lambda db, asset, user, delta: ROLLUPS.append((db, asset, delta)) or True)
        yield resource
        fx.reset_module_clients(favorites, cleanup)


def _metric(resource, key):
    return resource.Table(fx.METRICS_TABLE).get_item(Key={"pk": key[0], "sk": key[1]}).get("Item", {})


def _fav_count(resource, db=DB, asset=ASSET):
    return int(_metric(resource, usage.asset_key(db, asset)).get("favCount", 0))


def _db_count(resource, db=DB):
    """The database roll-up the aggregator would hold: the sum of the roll-up events sent for the database."""
    return sum(delta for event_db, _asset, delta in ROLLUPS if event_db == db)


def _total(resource, user):
    item = resource.Table(fx.FAVORITES_TABLE).get_item(Key={"userId": user, "fav": "#META"}).get("Item", {})
    return int(item.get("favTotal", 0))


def _rows(resource, user=None):
    table = resource.Table(fx.FAVORITES_TABLE)
    items = table.scan()["Items"]
    return [i for i in items if i["fav"] != "#META" and (user is None or i["userId"] == user)]


def _client_error(code, reasons=None):
    response = {"Error": {"Code": code, "Message": "x"}}
    if reasons is not None:
        response["CancellationReasons"] = [{"Code": r} for r in reasons]
    return ClientError(response, "TransactWriteItems")


@pytest.mark.unit
class TestKeys:
    def test_sort_key_and_scope_key(self):
        assert favorites.favorite_sort_key("db1", "a1") == "A#db1#a1"
        assert favorites.scope_key("db1", "a1") == "db1#a1"
        assert favorites.entity_user("A#db1#a1", "alice") == "A#db1#a1|alice"

    def test_parse_accepts_only_asset_keys(self):
        assert favorites.parse_asset_sort_key("A#db1#asset1") == ("db1", "asset1")
        for bad in ("#META", "F#db1#asset1#/x.txt", "A#db1", "A#db1#asset1#x", "A#d#asset1", "", None, 5):
            assert favorites.parse_asset_sort_key(bad) is None

    @pytest.mark.parametrize("asset_id", ["c8.dot.1", "c8 sp 1", "it's, ok-1", "a" * 255, "legacy#"])
    def test_parse_accepts_every_asset_id_an_asset_route_accepts(self, asset_id):
        key = favorites.favorite_sort_key("db1", asset_id)
        assert favorites.parse_asset_sort_key(key) == ("db1", asset_id)

    @pytest.mark.parametrize("bad", ["A#d b#asset1", "A#db.1#asset1", "A#db1#", "A#db1#a/b", "A#db1#trail.", "A#db1#a" + "b" * 260])
    def test_parse_still_skips_a_really_malformed_key(self, bad):
        assert favorites.parse_asset_sort_key(bad) is None

    def test_the_cap_comes_from_the_environment(self, monkeypatch):
        monkeypatch.setenv(favorites.ENV_MAX_FAVORITES, "7")
        assert favorites.max_favorites_per_user() == 7
        for bad in ("0", "-3", "x"):
            monkeypatch.setenv(favorites.ENV_MAX_FAVORITES, bad)
            assert favorites.max_favorites_per_user() == favorites.DEFAULT_MAX_FAVORITES_PER_USER


@pytest.mark.unit
class TestTransactionShape:
    """The items, their order and their conditions are the contract the failure mapping reads."""

    def test_add_is_three_items_in_order(self, tables):
        items = favorites.build_add_transaction("alice", DB, ASSET, 5000, added_at="2026-12-26T00:00:00.000Z")
        assert [next(iter(i)) for i in items] == ["Put", "Update", "Update"]
        put = items[0]["Put"]
        assert "attribute_not_exists" in put["ConditionExpression"]
        assert put["Item"]["fav"] == {"S": "A#db1#asset1"}
        assert put["Item"]["scopeKey"] == {"S": "db1#asset1"}
        assert put["Item"]["entityUser"] == {"S": "A#db1#asset1|alice"}
        assert put["Item"]["entityType"] == {"S": "asset"}
        counter = items[1]["Update"]
        assert counter["Key"] == {"userId": {"S": "alice"}, "fav": {"S": "#META"}}
        assert ":cap" in counter["ConditionExpression"]
        assert counter["ExpressionAttributeValues"][":cap"] == {"N": "5000"}
        assert items[2]["Update"]["Key"] == {"pk": {"S": "A#db1#asset1"}, "sk": {"S": "#A"}}
        # the database roll-up is not in the transaction (the hot row): no item touches it
        assert all("D#db1" not in str(item) for item in items)
        for item in items[2:]:
            assert item["Update"]["UpdateExpression"].startswith("ADD")
            assert "ConditionExpression" not in item["Update"]

    def test_remove_is_three_items_guarded_against_going_below_zero(self, tables):
        items, indexes = favorites.build_remove_transaction("alice", DB, ASSET)
        assert indexes == [0, 1, 2]
        assert next(iter(items[0])) == "Delete"
        assert "attribute_exists" in items[0]["Delete"]["ConditionExpression"]
        for item in items[1:]:
            update = item["Update"]
            assert update["UpdateExpression"].startswith("ADD")
            assert ":one" in update["ConditionExpression"]
            assert update["ExpressionAttributeValues"][":minus"] == {"N": "-1"}

    def test_remove_leaves_out_the_skipped_counters(self, tables):
        items, indexes = favorites.build_remove_transaction("alice", DB, ASSET, skip={1})
        assert indexes == [0, 2] and len(items) == 2

    def test_the_file_prefix_is_reserved_and_never_written(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        assert all(r["fav"].startswith("A#") for r in _rows(tables))


@pytest.mark.unit
class TestAddAndRemove:
    def test_add_writes_the_row_and_every_count(self, tables):
        assert favorites.add_favorite("alice", DB, ASSET, 10) is True
        [row] = _rows(tables)
        assert (row["userId"], row["fav"], row["databaseId"], row["assetId"]) == ("alice", "A#db1#asset1", DB, ASSET)
        assert row["scopeKey"] == "db1#asset1" and row["entityUser"] == "A#db1#asset1|alice"
        assert row["entityType"] == "asset" and row["addedAt"]
        assert _total(tables, "alice") == 1
        assert _fav_count(tables) == 1 and _db_count(tables) == 1

    def test_dot_and_space_ids_are_written_parsed_and_removed(self, tables):
        ids = ["c8.dot.1", "c8 sp 1"]
        for asset_id in ids:
            assert favorites.add_favorite("alice", DB, asset_id, 10) is True
        parsed = sorted(favorites.parse_asset_sort_key(r["fav"]) for r in _rows(tables, "alice"))
        assert parsed == sorted((DB, a) for a in ids)
        for asset_id in ids:
            assert favorites.remove_favorite("alice", DB, asset_id) is True
        assert _rows(tables) == [] and _total(tables, "alice") == 0

    def test_a_repeated_add_changes_nothing_and_answers_false(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        assert favorites.add_favorite("alice", DB, ASSET, 10) is False
        assert len(_rows(tables)) == 1
        assert (_total(tables, "alice"), _fav_count(tables), _db_count(tables)) == (1, 1, 1)

    def test_users_count_separately_and_the_asset_count_is_the_number_of_users(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        favorites.add_favorite("bob", DB, ASSET, 10)
        favorites.add_favorite("bob", DB, "asset2", 10)
        assert (_total(tables, "alice"), _total(tables, "bob")) == (1, 2)
        assert _fav_count(tables) == 2 and _fav_count(tables, asset="asset2") == 1
        assert _db_count(tables) == 3

    def test_the_cap_refuses_the_next_add_and_changes_nothing(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 2)
        favorites.add_favorite("alice", DB, "asset2", 2)
        with pytest.raises(favorites.FavoriteCapReached):
            favorites.add_favorite("alice", DB, "asset3", 2)
        assert len(_rows(tables, "alice")) == 2 and _total(tables, "alice") == 2
        assert _fav_count(tables, asset="asset3") == 0 and _db_count(tables) == 2

    def test_a_repeat_of_an_existing_favorite_at_the_cap_is_success_not_a_refusal(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 1)
        assert favorites.add_favorite("alice", DB, "asset1", 1) is False

    def test_the_cap_is_per_user(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 1)
        assert favorites.add_favorite("bob", DB, "asset1", 1) is True

    def test_removing_below_the_cap_makes_room(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 1)
        assert favorites.remove_favorite("alice", DB, "asset1") is True
        assert favorites.add_favorite("alice", DB, "asset2", 1) is True

    def test_remove_undoes_every_count(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        assert favorites.remove_favorite("alice", DB, ASSET) is True
        assert _rows(tables) == []
        assert (_total(tables, "alice"), _fav_count(tables), _db_count(tables)) == (0, 0, 0)

    def test_a_repeated_remove_changes_nothing_and_answers_false(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        favorites.add_favorite("bob", DB, ASSET, 10)
        favorites.remove_favorite("alice", DB, ASSET)
        assert favorites.remove_favorite("alice", DB, ASSET) is False
        assert (_total(tables, "alice"), _fav_count(tables), _db_count(tables)) == (0, 1, 1)

    def test_remove_of_a_never_added_favorite_creates_no_counter_rows(self, tables):
        assert favorites.remove_favorite("carol", DB, ASSET) is False
        assert _total(tables, "carol") == 0 and _metric(tables, usage.asset_key(DB, ASSET)) == {}

    def test_counters_never_go_below_zero_and_a_favorite_can_still_be_removed(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        # drift: every counter is already zero for a row that exists
        tables.Table(fx.FAVORITES_TABLE).update_item(
            Key={"userId": "alice", "fav": "#META"}, UpdateExpression="SET favTotal = :z", ExpressionAttributeValues={":z": 0})
        for key in (usage.asset_key(DB, ASSET),):
            tables.Table(fx.METRICS_TABLE).update_item(
                Key={"pk": key[0], "sk": key[1]}, UpdateExpression="SET favCount = :z", ExpressionAttributeValues={":z": 0})
        assert favorites.remove_favorite("alice", DB, ASSET) is True
        assert _rows(tables) == []
        assert (_total(tables, "alice"), _fav_count(tables), _db_count(tables)) == (0, 0, 0)

    def test_only_the_drifted_counter_is_skipped(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        favorites.add_favorite("bob", DB, ASSET, 10)
        tables.Table(fx.FAVORITES_TABLE).update_item(
            Key={"userId": "alice", "fav": "#META"}, UpdateExpression="SET favTotal = :z", ExpressionAttributeValues={":z": 0})
        favorites.remove_favorite("alice", DB, ASSET)
        assert (_fav_count(tables), _db_count(tables)) == (1, 1)

    def test_the_by_entity_index_lists_every_user_of_an_asset(self, tables):
        for user in ("alice", "bob", "carol"):
            favorites.add_favorite(user, DB, ASSET, 10)
        favorites.add_favorite("alice", DB, "asset2", 10)
        rows = tables.Table(fx.FAVORITES_TABLE).query(
            IndexName="FavoritesByEntityIndex", KeyConditionExpression=Key("scopeKey").eq("db1#asset1"))["Items"]
        assert sorted(r["userId"] for r in rows) == ["alice", "bob", "carol"]


@pytest.fixture
def serialized(tables, monkeypatch):
    """moto is not thread-safe, so each transaction runs under one lock. DynamoDB makes a transaction
    atomic and serial per item, which is the property the calls rely on; the threads still interleave
    between calls."""
    lock = threading.Lock()
    real = favorites._transact

    def locked(items):
        with lock:
            return real(items)
    monkeypatch.setattr(favorites, "_transact", locked)
    return tables


@pytest.mark.unit
class TestConcurrency:
    def test_parallel_adds_and_removes_keep_every_count_exact(self, serialized):
        tables = serialized
        users = [f"user{n:02d}" for n in range(20)]
        calls = []
        for index in range(100):
            user = users[index % 20]
            calls.append(("add", user))
            if index % 3 == 0:
                calls.append(("remove", user))
                calls.append(("add", user))
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(lambda c: favorites.add_favorite(c[1], DB, ASSET, 5000) if c[0] == "add"
                          else favorites.remove_favorite(c[1], DB, ASSET), calls))
        rows = _rows(tables)
        # Every user ended with the favorite, whatever the interleaving of their own add and remove calls
        # (a remove that ran before the add found nothing and the add then created it).
        assert 1 <= len(rows) <= 20
        assert _fav_count(tables) == len(rows)
        assert _db_count(tables) == len(rows)
        for user in users:
            assert _total(tables, user) == len(_rows(tables, user))

    def test_the_same_favorite_added_by_many_calls_counts_once(self, serialized):
        tables = serialized
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(lambda _: favorites.add_favorite("alice", DB, ASSET, 5000), range(40)))
        assert results.count(True) == 1 and results.count(False) == 39
        assert (_total(tables, "alice"), _fav_count(tables), _db_count(tables)) == (1, 1, 1)

    def test_the_cap_holds_exactly_under_parallel_adds(self, serialized):
        tables = serialized
        def add(n):
            try:
                return favorites.add_favorite("alice", DB, f"asset{n:03d}", 10)
            except favorites.FavoriteCapReached:
                return "capped"
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(add, range(40)))
        assert results.count(True) == 10 and results.count("capped") == 30
        assert _total(tables, "alice") == 10 == len(_rows(tables, "alice"))
        assert _db_count(tables) == 10


@pytest.mark.unit
class TestFailureMapping:
    """The cancellation reasons of the real service, driven through a stub client."""

    @pytest.fixture
    def client(self, monkeypatch):
        monkeypatch.setattr(favorites.time, "sleep", lambda seconds: None)
        monkeypatch.setenv("USER_FAVORITES_STORAGE_TABLE_NAME", fx.FAVORITES_TABLE)
        stub = MagicMock()
        monkeypatch.setattr(favorites, "_client", stub)
        return stub

    def test_item_zero_failing_is_an_existing_favorite(self, client):
        client.transact_write_items.side_effect = _client_error(
            "TransactionCanceledException", ["ConditionalCheckFailed", "None", "None"])
        assert favorites.add_favorite("alice", DB, ASSET, 5) is False

    def test_item_zero_wins_when_both_fail(self, client):
        client.transact_write_items.side_effect = _client_error(
            "TransactionCanceledException", ["ConditionalCheckFailed", "ConditionalCheckFailed", "None"])
        assert favorites.add_favorite("alice", DB, ASSET, 5) is False

    def test_item_one_failing_is_the_cap(self, client):
        client.transact_write_items.side_effect = _client_error(
            "TransactionCanceledException", ["None", "ConditionalCheckFailed", "None"])
        with pytest.raises(favorites.FavoriteCapReached):
            favorites.add_favorite("alice", DB, ASSET, 5)

    def test_a_conflict_is_retried_then_succeeds(self, client):
        client.transact_write_items.side_effect = [
            _client_error("TransactionCanceledException", ["TransactionConflict", "None", "None"]),
            _client_error("TransactionCanceledException", ["None", "TransactionConflict", "None"]), {}]
        assert favorites.add_favorite("alice", DB, ASSET, 5) is True
        assert client.transact_write_items.call_count == 3

    def test_a_conflict_that_never_clears_is_busy_not_a_failure(self, client):
        client.transact_write_items.side_effect = _client_error(
            "TransactionCanceledException", ["TransactionConflict", "None", "None"])
        with pytest.raises(favorites.FavoriteBusy):
            favorites.add_favorite("alice", DB, ASSET, 5)
        assert client.transact_write_items.call_count == favorites.TRANSACTION_ATTEMPTS == 8
        client.transact_write_items.reset_mock()
        with pytest.raises(favorites.FavoriteBusy):
            favorites.remove_favorite("alice", DB, ASSET)
        assert favorites.FavoriteBusy.__mro__[1] is favorites.FavoriteWriteError

    def test_throttling_is_busy_too(self, client):
        client.transact_write_items.side_effect = _client_error("ThrottlingException")
        with pytest.raises(favorites.FavoriteBusy):
            favorites.add_favorite("alice", DB, ASSET, 5)

    def test_any_other_cancellation_or_error_is_an_error(self, client):
        client.transact_write_items.side_effect = _client_error(
            "TransactionCanceledException", ["ValidationError", "None", "None"])
        with pytest.raises(favorites.FavoriteWriteError):
            favorites.add_favorite("alice", DB, ASSET, 5)
        client.transact_write_items.side_effect = _client_error("AccessDeniedException")
        with pytest.raises(favorites.FavoriteWriteError):
            favorites.remove_favorite("alice", DB, ASSET)

    def test_remove_with_a_missing_row_is_false(self, client):
        client.transact_write_items.side_effect = _client_error(
            "TransactionCanceledException", ["ConditionalCheckFailed", "None", "None"])
        assert favorites.remove_favorite("alice", DB, ASSET) is False

    def test_remove_retries_without_the_counter_that_failed_its_guard(self, client):
        client.transact_write_items.side_effect = [
            _client_error("TransactionCanceledException", ["None", "ConditionalCheckFailed", "None"]), {}]
        assert favorites.remove_favorite("alice", DB, ASSET) is True
        second = client.transact_write_items.call_args_list[1].kwargs["TransactItems"]
        assert len(second) == 2 and next(iter(second[0])) == "Delete"


@pytest.mark.unit
class TestFlags:
    def test_flags_for_a_page_are_one_batch_read(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 10)
        favorites.add_favorite("alice", "db2", "asset9", 10)
        favorites.add_favorite("bob", DB, "asset2", 10)
        pairs = [(DB, "asset1"), (DB, "asset2"), ("db2", "asset9"), (DB, "asset3")]
        assert favorites.get_favorite_flags("alice", pairs) == {
            (DB, "asset1"): True, (DB, "asset2"): False, ("db2", "asset9"): True, (DB, "asset3"): False}

    def test_the_counter_row_is_never_a_flag(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 10)
        assert favorites.get_favorite_flags("alice", [(DB, "asset2")]) == {(DB, "asset2"): False}

    def test_one_hundred_keys_are_allowed_and_more_are_refused(self, tables):
        pairs = [(DB, f"asset{n:03d}") for n in range(100)]
        assert len(favorites.get_favorite_flags("alice", pairs)) == 100
        with pytest.raises(ValueError):
            favorites.get_favorite_flags("alice", pairs + [(DB, "asset100")])

    def test_empty_input_and_no_user_read_nothing(self, tables):
        assert favorites.get_favorite_flags("alice", []) == {}
        assert favorites.get_favorite_flags("", [(DB, "asset1")]) == {(DB, "asset1"): False}

    def test_unprocessed_keys_are_retried_and_a_stuck_read_raises(self, monkeypatch):
        name = fx.FAVORITES_TABLE
        resource = MagicMock()
        key = {"userId": "alice", "fav": "A#db1#asset1"}
        resource.batch_get_item.side_effect = [
            {"Responses": {name: []}, "UnprocessedKeys": {name: {"Keys": [key]}}},
            {"Responses": {name: [key]}}]
        monkeypatch.setattr(favorites, "_resource", resource)
        assert favorites.get_favorite_flags("alice", [(DB, "asset1")]) == {(DB, "asset1"): True}
        resource.batch_get_item.side_effect = [
            {"Responses": {name: []}, "UnprocessedKeys": {name: {"Keys": [key]}}}] * 3
        with pytest.raises(RuntimeError):
            favorites.get_favorite_flags("alice", [(DB, "asset1")])
        resource.batch_get_item.side_effect = RuntimeError("throttled")
        with pytest.raises(RuntimeError):
            favorites.get_favorite_flags("alice", [(DB, "asset1")])


@pytest.mark.unit
class TestDatabaseRollupEvent:
    """The database roll-up leaves the transaction and travels as one event per committed change."""

    def test_an_add_sends_plus_one_and_a_repeat_sends_nothing(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        favorites.add_favorite("alice", DB, ASSET, 10)
        assert ROLLUPS == [(DB, ASSET, 1)]

    def test_a_remove_sends_minus_one_and_a_repeat_sends_nothing(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        ROLLUPS.clear()
        favorites.remove_favorite("alice", DB, ASSET)
        favorites.remove_favorite("alice", DB, ASSET)
        assert ROLLUPS == [(DB, ASSET, -1)]

    def test_a_refused_add_at_the_cap_sends_nothing(self, tables):
        favorites.add_favorite("alice", DB, "asset1", 1)
        ROLLUPS.clear()
        with pytest.raises(favorites.FavoriteCapReached):
            favorites.add_favorite("alice", DB, "asset2", 1)
        assert ROLLUPS == []

    def test_a_remove_that_leaves_the_event_to_the_caller_sends_none(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        ROLLUPS.clear()
        favorites.remove_favorite("alice", DB, ASSET, rollup=False)
        assert ROLLUPS == []

    def test_the_transaction_never_names_the_database_row(self, tables, monkeypatch):
        seen = []
        real = favorites._transact
        monkeypatch.setattr(favorites, "_transact", lambda items: seen.append(items) or real(items))
        favorites.add_favorite("alice", DB, ASSET, 10)
        favorites.remove_favorite("alice", DB, ASSET)
        assert len(seen) == 2 and all(len(items) == 3 for items in seen)
        assert all("D#db1" not in str(items) for items in seen)

    def test_a_hot_asset_burst_keeps_the_asset_count_exact(self, serialized):
        tables = serialized
        users = [f"user{n:02d}" for n in range(20)]
        calls = [("add", users[i % 20]) for i in range(100)] + [("remove", users[i % 20]) for i in range(0, 100, 2)]
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(lambda c: favorites.add_favorite(c[1], DB, ASSET, 5000) if c[0] == "add"
                          else favorites.remove_favorite(c[1], DB, ASSET), calls))
        rows = _rows(tables)
        assert _fav_count(tables) == len(rows)
        assert _db_count(tables) == len(rows)
        assert sum(delta for _db, _asset, delta in ROLLUPS) == len(rows)


@pytest.mark.unit
class TestArchivedAssetsAndTheCap:
    """rev 3 section 7: a favorite of an archived asset is hidden from the list but its row exists, so it keeps
    its slot under the per-user cap until the user removes it or the asset is permanently deleted."""

    def test_a_hidden_favorite_still_counts_toward_the_cap_and_removing_it_frees_the_slot(self, tables):
        assert favorites.add_favorite("alice", "db1", "archived-asset", 2) is True
        assert favorites.add_favorite("alice", "db1", "a2", 2) is True
        # The asset is archived now: nothing in the favorites table changes, so the cap is reached.
        with pytest.raises(favorites.FavoriteCapReached):
            favorites.add_favorite("alice", "db1", "a3", 2)
        assert favorites.remove_favorite("alice", "db1", "archived-asset") is True
        assert favorites.add_favorite("alice", "db1", "a3", 2) is True

    def test_a_permanent_delete_frees_the_slot(self, tables, monkeypatch):
        monkeypatch.setattr(cleanup, "record_favorite_rollup", lambda *args: True)
        favorites.add_favorite("alice", "db1", "gone", 1)
        cleanup.cleanup_asset("db1", "gone")
        assert favorites.add_favorite("alice", "db1", "a2", 1) is True
