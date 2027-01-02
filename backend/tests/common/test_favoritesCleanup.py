# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cleanup of a permanently deleted asset's favorites and usage counter rows (moto tables)."""

import threading
import time

import pytest

from backend.tests.common import favoritesFixtures as fx

favorites, cleanup, usage = fx.load()
DB, ASSET, OTHER = "db1", "asset1", "asset2"


ROLLUPS = []


@pytest.fixture
def tables(monkeypatch):
    with fx.mock_aws():
        resource = fx.create_tables()
        fx.reset_module_clients(favorites, cleanup)
        monkeypatch.setattr(favorites.time, "sleep", lambda seconds: None)
        # moto is not thread safe: one removal at a time here; TestParallelRemoval turns the pool on and
        # serializes moto itself.
        monkeypatch.setattr(cleanup, "CLEANUP_WORKERS", 1)
        ROLLUPS.clear()
        monkeypatch.setattr(favorites, "record_favorite_rollup",
                            lambda db, asset, user, delta: ROLLUPS.append((db, asset, delta)) or True)
        monkeypatch.setattr(cleanup, "record_favorite_rollup",
                            lambda db, asset, user, delta: ROLLUPS.append((db, asset, delta)) or True)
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
        # the other asset's favorite is untouched; the database roll-up events net to what is left of it
        assert len(_fav_rows(tables, "db1#asset2")) == 1
        assert sum(delta for _db, _asset, delta in ROLLUPS) == 1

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

    def test_the_database_keeps_the_assets_download_upload_and_workflow_counts_as_history(self, tables):
        _seed(tables)
        before = _row(tables, usage.database_key(DB))
        cleanup.cleanup_asset(DB, ASSET)
        assert _row(tables, usage.database_key(DB)) == before
        # only the favorite roll-up moves: one event per page, netting to minus the removed favorites
        assert sum(delta for _db, _asset, delta in ROLLUPS) == 1  # the adds of the seed net with the removals

    def test_a_database_row_is_never_created_or_changed_by_the_cleanup(self, tables):
        _put_metrics(tables, usage.asset_key(DB, ASSET), dlCount=9, ulCount=4)
        cleanup.cleanup_asset(DB, ASSET)
        assert _row(tables, usage.database_key(DB)) is None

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

        def stop_after_ten(user, db, asset, rollup=True, count_asset=True):
            removed["n"] += 1
            if removed["n"] > 10:
                raise cleanup.OutOfTime()
            return real(user, db, asset, rollup=rollup, count_asset=count_asset)
        monkeypatch.setattr(cleanup, "remove_favorite", stop_after_ten)
        with pytest.raises(cleanup.OutOfTime):
            cleanup.cleanup_asset(DB, ASSET)
        assert len(_fav_rows(tables, "db1#asset1")) == 20
        monkeypatch.setattr(cleanup, "remove_favorite", real)
        result = cleanup.cleanup_asset(DB, ASSET)
        assert result["favoritesRemoved"] == 20
        assert _fav_rows(tables, "db1#asset1") == []
        assert sum(delta for _db, _asset, delta in ROLLUPS) == 1
        assert int(_row(tables, usage.database_key(DB))["dlCount"]) == 10  # history, unchanged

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

    def test_rows_and_favorites_of_an_asset_created_again_are_kept(self, tables):
        _seed(tables, users=4, files=6)
        removed_at = "2026-12-28T12:00:00.000Z"
        fav_table = tables.Table(fx.FAVORITES_TABLE)
        for user in ("user00", "user01"):  # added before the removal: the old asset's
            fav_table.update_item(Key={"userId": user, "fav": f"A#{DB}#{ASSET}"},
                                  UpdateExpression="SET addedAt = :t", ExpressionAttributeValues={":t": "2026-12-27T00:00:00.000Z"})
        for user in ("user02", "user03"):  # added after it: the new asset's
            fav_table.update_item(Key={"userId": user, "fav": f"A#{DB}#{ASSET}"},
                                  UpdateExpression="SET addedAt = :t", ExpressionAttributeValues={":t": "2026-12-28T13:00:00.000Z"})
        newer = usage.file_key(DB, ASSET, "/new.bin")
        _put_metrics(tables, newer, dlCount=1, lastDlAt="2026-12-28T13:00:00.000Z")
        tables.Table(fx.METRICS_TABLE).update_item(
            Key={"pk": usage.asset_key(DB, ASSET)[0], "sk": usage.asset_key(DB, ASSET)[1]},
            UpdateExpression="SET lastDlAt = :t", ExpressionAttributeValues={":t": "2026-12-28T13:00:00.000Z"})
        result = cleanup.cleanup_asset(DB, ASSET, removed_at=removed_at)
        assert result["favoritesRemoved"] == 2
        assert {r["userId"] for r in _fav_rows(tables, "db1#asset1")} == {"user02", "user03"}
        assert _row(tables, newer) is not None  # the new asset's file row
        assert _row(tables, usage.asset_key(DB, ASSET)) is not None  # and its asset row
        assert _row(tables, usage.file_key(DB, ASSET, "/f0.bin")) is None  # the old file rows are gone

    def test_a_run_stops_when_the_asset_exists_again(self, tables):
        _seed(tables, users=4, files=6)
        result = cleanup.cleanup_asset(DB, ASSET, still_gone=lambda: False)
        assert result == {"favoritesRemoved": 0, "counterRowsDeleted": 0}
        assert len(_fav_rows(tables, "db1#asset1")) == 4
        assert _row(tables, usage.file_key(DB, ASSET, "/f0.bin")) is not None

    def test_the_asset_coming_back_between_the_pages_ends_the_run_there(self, tables, monkeypatch):
        _seed(tables, users=30, files=6)
        monkeypatch.setattr(cleanup, "QUERY_PAGE", 10)
        answers = iter([True, False])  # gone for the first page, back for the second
        result = cleanup.cleanup_asset(DB, ASSET, still_gone=lambda: next(answers, False))
        assert result == {"favoritesRemoved": 0, "counterRowsDeleted": 0}  # reported as stopped
        remaining = len(_fav_rows(tables, "db1#asset1"))
        assert 0 < remaining < 30

    def test_a_removed_user_counter_never_goes_below_zero(self, tables):
        favorites.add_favorite("alice", DB, ASSET, 10)
        tables.Table(fx.FAVORITES_TABLE).update_item(
            Key={"userId": "alice", "fav": "#META"}, UpdateExpression="SET favTotal = :z",
            ExpressionAttributeValues={":z": 0})
        cleanup.cleanup_asset(DB, ASSET)
        assert _fav_rows(tables) == [] and _total(tables, "alice") == 0

    def test_a_large_asset_with_many_file_rows_and_favorites_is_cleaned_completely(self, tables, monkeypatch):
        """10,000 file rows and 400 favorites, cleaned through runs cut short by the deadline, as the
        consumer does on redelivery; the totals of the run match a single uninterrupted cleanup."""
        _seed(tables, users=400, files=0)
        with _metrics(tables).batch_writer() as batch:
            for index in range(10000):
                pk, sk = usage.file_key(DB, ASSET, f"/big/f{index:05d}.bin")
                batch.put_item(Item={"pk": pk, "sk": sk, "dlCount": 1})
        calls = {"n": 0}
        real = cleanup._check

        def cut_every_so_often(deadline):
            calls["n"] += 1
            if calls["n"] % 150 == 0:
                raise cleanup.OutOfTime()
            return real(deadline)

        monkeypatch.setattr(cleanup, "_check", cut_every_so_often)
        runs, removed, rows = 0, 0, 0
        while True:
            runs += 1
            assert runs < 50
            try:
                result = cleanup.cleanup_asset(DB, ASSET)
            except cleanup.OutOfTime:
                continue
            removed, rows = result["favoritesRemoved"], result["counterRowsDeleted"]
            break
        assert runs > 1
        assert _fav_rows(tables, "db1#asset1") == []
        assert all(_total(tables, f"user{i:02d}") == (1 if i == 0 else 0) for i in range(400))
        leftovers = _metrics(tables).query(
            KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": "A#db1#asset1"})["Items"]
        assert leftovers == [] and rows >= 1
        # every removed favorite was rolled up exactly once across all the runs
        assert sum(delta for _db, _asset, delta in ROLLUPS) == 1  # 401 adds, 400 removals, each once
        assert int(_row(tables, usage.database_key(DB))["dlCount"]) == 10


@pytest.mark.unit
class TestParallelRemoval:
    def test_users_are_removed_side_by_side_without_touching_the_asset_counter(self, tables, monkeypatch):
        _seed(tables, users=40)
        real = cleanup.remove_favorite
        monkeypatch.setattr(cleanup, "CLEANUP_WORKERS", 8)
        active, peak, lock, moto_lock, calls = [0], [0], threading.Lock(), threading.Lock(), []

        def spy(user, db, asset, rollup=True, count_asset=True):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                calls.append(count_asset)
            threading.Event().wait(0.02)  # time.sleep is patched out by the fixture
            try:
                with moto_lock:
                    return real(user, db, asset, rollup=rollup, count_asset=count_asset)
            finally:
                with lock:
                    active[0] -= 1

        monkeypatch.setattr(cleanup, "remove_favorite", spy)
        assert cleanup.remove_all_favorites(DB, ASSET) == 40
        assert peak[0] > 1, "removals ran one at a time"
        assert peak[0] <= cleanup.CLEANUP_WORKERS
        assert calls and not any(calls), "the cleanup must leave the asset's counter row out of each removal"
        assert _fav_rows(tables, favorites.scope_key(DB, ASSET)) == []
        assert all(_total(tables, f"user{i:02d}") == (1 if i == 0 else 0) for i in range(40))

    def test_a_removal_that_can_skip_the_asset_row_leaves_its_count_alone(self, tables):
        favorites.add_favorite("solo", DB, ASSET, 5000)
        before = _row(tables, usage.asset_key(DB, ASSET))["favCount"]
        assert favorites.remove_favorite("solo", DB, ASSET, rollup=False, count_asset=False) is True
        assert _row(tables, usage.asset_key(DB, ASSET))["favCount"] == before
        assert _total(tables, "solo") == 0

    def test_a_failing_removal_does_not_stop_the_page_from_reporting_what_it_removed(self, tables, monkeypatch):
        _seed(tables, users=10)
        real = cleanup.remove_favorite

        def flaky(user, db, asset, rollup=True, count_asset=True):
            if user == "user03":
                raise RuntimeError("boom")
            return real(user, db, asset, rollup=rollup, count_asset=count_asset)

        monkeypatch.setattr(cleanup, "remove_favorite", flaky)
        with pytest.raises(RuntimeError):
            cleanup.remove_all_favorites(DB, ASSET)
        assert sum(delta for _db, _asset, delta in ROLLUPS if delta < 0) == -9
        assert len(_fav_rows(tables, favorites.scope_key(DB, ASSET))) == 1


class TestRollupEvents:
    def test_one_event_per_page_not_one_per_row(self, tables):
        for index in range(250):
            favorites.add_favorite(f"user{index:03d}", DB, ASSET, 5000)
        ROLLUPS.clear()
        cleanup.cleanup_asset(DB, ASSET)
        assert sum(delta for _db, _asset, delta in ROLLUPS) == -250
        assert len(ROLLUPS) == 3 and all(delta < 0 for _db, _asset, delta in ROLLUPS)  # pages of 100, 100, 50

    def test_a_run_cut_short_still_reports_what_it_removed(self, tables, monkeypatch):
        for index in range(30):
            favorites.add_favorite(f"user{index:02d}", DB, ASSET, 5000)
        ROLLUPS.clear()
        real = cleanup.remove_favorite
        count = {"n": 0}

        def stop_after_ten(user, db, asset, rollup=True, count_asset=True):
            count["n"] += 1
            if count["n"] > 10:
                raise cleanup.OutOfTime()
            return real(user, db, asset, rollup=rollup, count_asset=count_asset)
        monkeypatch.setattr(cleanup, "remove_favorite", stop_after_ten)
        with pytest.raises(cleanup.OutOfTime):
            cleanup.cleanup_asset(DB, ASSET)
        assert sum(delta for _db, _asset, delta in ROLLUPS) == -10


class _FakeIndex:
    """The favorites index of one asset as an in-memory list, served 100 rows a page like the real query."""

    def __init__(self, users):
        self.rows = [f"user{n:05d}" for n in range(users)]

    def query(self, **kwargs):
        start = 0
        if "ExclusiveStartKey" in kwargs:
            start = self.rows.index(kwargs["ExclusiveStartKey"]["userId"]) + 1 if kwargs["ExclusiveStartKey"]["userId"] in self.rows else 0
        # the real index no longer lists removed rows: the page is the first 100 that remain after the cursor
        page = self.rows[start:start + 100]
        response = {"Items": [{"userId": u, "fav": f"A#{DB}#{ASSET}"} for u in page]}
        if start + 100 < len(self.rows):
            response["LastEvaluatedKey"] = {"userId": page[-1], "fav": f"A#{DB}#{ASSET}"}
        return response


@pytest.mark.unit
class TestVeryLargeAsset:
    """An asset 50,000 users favorited: each run is bounded, makes progress and the whole cleanup finishes in
    a few runs, far under the queue's receive limit."""

    USERS = 50000
    PER_RUN = 12000

    def test_fifty_thousand_favorites_finish_in_a_few_bounded_runs(self, monkeypatch):
        index = _FakeIndex(self.USERS)
        removed = []
        events = []
        monkeypatch.setattr(cleanup, "favorites_table", lambda: index)

        lock = threading.Lock()

        def fake_remove(user, db, asset, rollup=True, count_asset=True):
            with lock:
                if len(removed_this_run) >= self.PER_RUN:
                    raise cleanup.OutOfTime()
                removed_this_run.append(user)
            return True

        monkeypatch.setattr(cleanup, "remove_favorite", fake_remove)
        monkeypatch.setattr(cleanup, "record_favorite_rollup", lambda db, asset, user, delta: events.append(delta) or True)
        monkeypatch.setattr(cleanup, "remove_asset_counters", lambda db, asset, deadline=None: 0)
        runs = 0
        while index.rows:
            runs += 1
            assert runs <= 25, "more runs than the queue's receive limit"
            removed_this_run = []
            try:
                cleanup.remove_all_favorites(DB, ASSET)
            except cleanup.OutOfTime:
                pass
            removed.extend(removed_this_run)
            gone = set(removed_this_run)
            index.rows = [u for u in index.rows if u not in gone]
        assert len(removed) == self.USERS and len(set(removed)) == self.USERS
        assert runs == 5  # 12,000 a run: 50,000 users
        assert sum(events) == -self.USERS
