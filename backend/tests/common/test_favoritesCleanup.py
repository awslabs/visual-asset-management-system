# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cleanup of a permanently deleted asset's favorites and usage counter rows (moto tables)."""

import time

import pytest

from backend.tests.common import favoritesFixtures as fx

favorites, cleanup, usage = fx.load()
DB, ASSET, OTHER = "db1", "asset1", "asset2"


@pytest.fixture
def tables(monkeypatch):
    with fx.mock_aws():
        resource = fx.create_tables()
        fx.reset_module_clients(favorites, cleanup)
        monkeypatch.setattr(favorites.time, "sleep", lambda seconds: None)
        yield resource
        fx.reset_module_clients(favorites, cleanup)


def _metrics(resource):
    return resource.Table(fx.METRICS_TABLE)


def _row(resource, key):
    return _metrics(resource).get_item(Key={"pk": key[0], "sk": key[1]}).get("Item")


def _put_metrics(resource, key, **attributes):
    _metrics(resource).put_item(Item={"pk": key[0], "sk": key[1], **attributes})


def _fav_rows(resource, scope=None):
    items = resource.Table(fx.FAVORITES_TABLE).scan()["Items"]
    items = [i for i in items if i["fav"] != "#META"]
    return [i for i in items if scope is None or i["scopeKey"] == scope]


def _total(resource, user):
    item = resource.Table(fx.FAVORITES_TABLE).get_item(Key={"userId": user, "fav": "#META"}).get("Item", {})
    return int(item.get("favTotal", 0))


def _seed(resource, users=30, files=60):
    """An asset with favorites from many users and counters on its asset row and file rows, a second asset
    whose rows must stay, and database counters that include both."""
    for index in range(users):
        favorites.add_favorite(f"user{index:02d}", DB, ASSET, 5000)
    favorites.add_favorite("user00", DB, OTHER, 5000)
    _put_metrics(resource, usage.asset_key(DB, ASSET), dlCount=7, dlFileCount=40, ulCount=2, wfCount=1,
                 lastDlAt="2026-12-26T00:00:00.000Z")
    _put_metrics(resource, usage.asset_key(DB, OTHER), dlCount=3, dlFileCount=3)
    for index in range(files):
        _put_metrics(resource, usage.file_key(DB, ASSET, f"/f{index}.bin"), dlCount=1)
    _put_metrics(resource, usage.file_key(DB, OTHER, "/keep.bin"), dlCount=1)
    resource.Table(fx.METRICS_TABLE).update_item(
        Key={"pk": "D#db1", "sk": "#D"},
        UpdateExpression="ADD dlCount :a, dlFileCount :b, ulCount :c, wfCount :d",
        ExpressionAttributeValues={":a": 10, ":b": 43, ":c": 2, ":d": 1})


@pytest.mark.unit
class TestCleanupAsset:
    def test_removes_every_users_favorite_and_the_counts_that_follow(self, tables):
        _seed(tables)
        result = cleanup.cleanup_asset(DB, ASSET)
        assert result["favoritesRemoved"] == 30
        assert _fav_rows(tables, "db1#asset1") == []
        for index in range(30):
            expected = 1 if index == 0 else 0  # user00 also keeps the favorite of the other asset
            assert _total(tables, f"user{index:02d}") == expected
        # the other asset's favorite is untouched, and the database roll-up is exactly what is left of it
        assert len(_fav_rows(tables, "db1#asset2")) == 1
        assert int(_row(tables, usage.database_key(DB))["favCount"]) == 1

    def test_deletes_the_asset_row_and_every_file_row_and_only_those(self, tables):
        _seed(tables, files=250)
        result = cleanup.cleanup_asset(DB, ASSET)
        assert result["counterRowsDeleted"] == 251
        assert _row(tables, usage.asset_key(DB, ASSET)) is None
        leftovers = _metrics(tables).query(
            KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": "A#db1#asset1"})["Items"]
        assert leftovers == []
        assert _row(tables, usage.asset_key(DB, OTHER)) is not None
        assert _row(tables, usage.file_key(DB, OTHER, "/keep.bin")) is not None

    def test_takes_the_assets_counts_off_the_database_row(self, tables):
        _seed(tables)
        cleanup.cleanup_asset(DB, ASSET)
        database = _row(tables, usage.database_key(DB))
        assert (int(database["dlCount"]), int(database["dlFileCount"]), int(database["ulCount"]),
                int(database["wfCount"])) == (3, 3, 0, 0)

    def test_a_database_row_smaller_than_the_asset_goes_to_zero_not_below(self, tables):
        _put_metrics(tables, usage.asset_key(DB, ASSET), dlCount=9, ulCount=4)
        _put_metrics(tables, usage.database_key(DB), dlCount=2)
        cleanup.cleanup_asset(DB, ASSET)
        database = _row(tables, usage.database_key(DB))
        assert int(database["dlCount"]) == 0
        assert "ulCount" not in database  # never created by a subtraction

    def test_an_asset_with_nothing_to_clean_does_nothing(self, tables):
        assert cleanup.cleanup_asset(DB, "asset9") == {"favoritesRemoved": 0, "counterRowsDeleted": 0}
        assert _row(tables, usage.database_key(DB)) is None

    def test_a_second_run_changes_nothing(self, tables):
        _seed(tables)
        cleanup.cleanup_asset(DB, ASSET)
        before = (_row(tables, usage.database_key(DB)), [_total(tables, f"user{i:02d}") for i in range(30)])
        assert cleanup.cleanup_asset(DB, ASSET) == {"favoritesRemoved": 0, "counterRowsDeleted": 0}
        assert (_row(tables, usage.database_key(DB)), [_total(tables, f"user{i:02d}") for i in range(30)]) == before

    def test_a_run_that_runs_out_of_time_resumes_without_double_counting(self, tables, monkeypatch):
        _seed(tables)
        removed = {"n": 0}
        real = cleanup.remove_favorite

        def stop_after_ten(user, db, asset):
            removed["n"] += 1
            if removed["n"] > 10:
                raise cleanup.OutOfTime()
            return real(user, db, asset)
        monkeypatch.setattr(cleanup, "remove_favorite", stop_after_ten)
        with pytest.raises(cleanup.OutOfTime):
            cleanup.cleanup_asset(DB, ASSET)
        assert len(_fav_rows(tables, "db1#asset1")) == 20
        monkeypatch.setattr(cleanup, "remove_favorite", real)
        result = cleanup.cleanup_asset(DB, ASSET)
        assert result["favoritesRemoved"] == 20
        assert _fav_rows(tables, "db1#asset1") == []
        assert int(_row(tables, usage.database_key(DB))["favCount"]) == 1
        assert int(_row(tables, usage.database_key(DB))["dlCount"]) == 3

    def test_the_deadline_ends_the_run_between_writes(self, tables):
        _seed(tables, users=3)
        with pytest.raises(cleanup.OutOfTime):
            cleanup.cleanup_asset(DB, ASSET, deadline=time.monotonic() - 1)
        assert len(_fav_rows(tables, "db1#asset1")) == 3

    def test_an_asset_recreated_with_the_same_id_starts_at_zero(self, tables):
        _seed(tables)
        cleanup.cleanup_asset(DB, ASSET)
        assert _row(tables, usage.asset_key(DB, ASSET)) is None
        assert favorites.get_favorite_flags("user05", [(DB, ASSET)]) == {(DB, ASSET): False}
        assert favorites.add_favorite("user05", DB, ASSET, 5000) is True
        assert int(_row(tables, usage.asset_key(DB, ASSET))["favCount"]) == 1
        assert "dlCount" not in _row(tables, usage.asset_key(DB, ASSET))

    def test_a_removed_user_counter_never_goes_below_zero(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        tables.Table(fx.FAVORITES_TABLE).update_item(
            Key={"userId": "alice", "fav": "#META"}, UpdateExpression="SET favTotal = :z",
            ExpressionAttributeValues={":z": 0})
        cleanup.cleanup_asset(DB, ASSET)
        assert _fav_rows(tables) == [] and _total(tables, "alice") == 0

    def test_the_rollup_attributes_are_the_registry_counters_without_favorites(self):
        names = set(cleanup._database_rollup_attributes())
        assert {"dlCount", "dlFileCount", "dlViewerCount", "dlViewerFileCount", "ulCount", "wfCount"} <= names
        assert "favCount" not in names
        assert not any(n.startswith("last") for n in names)
