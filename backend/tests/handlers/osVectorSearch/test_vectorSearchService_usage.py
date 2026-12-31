# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""POST /search/nlp usage parity (#3103): favoritesOnly, includeMetrics and the Total Downloads and Last
Upload Date filters, answered from the favorites and usage tables (the service runs without OpenSearch)."""

import json
import os
from unittest.mock import MagicMock

import pytest

import common.searchUsage as su
from tests.handlers.osVectorSearch import test_vectorSearchService as behaviour

svc = behaviour.svc  # fixture; OPENSEARCH_DISABLED=true, so nothing here touches OpenSearch
item, call, FakeStore, rows = behaviour.item, behaviour.call, behaviour.FakeStore, behaviour.rows


def _row(count=None, last=None):
    row = {}
    if count is not None:
        row["dlCount"] = count
    if last:
        row["lastUlAt"] = last
    return row


@pytest.fixture
def usage(monkeypatch, svc):
    """Usage on; favorites a1 only; counter rows by (pk, sk) set by the test."""
    state = {"rows": {}, "favorites": [("db1", "a1")], "reads": []}
    monkeypatch.setattr(svc, "usage_metrics_enabled", lambda: True)
    monkeypatch.setattr(su, "caller_favorite_assets", lambda user, cap=None: list(state["favorites"]))
    monkeypatch.setattr(su, "get_favorite_flags",
                        lambda user, pairs: {p: p in state["favorites"] for p in pairs})

    def batch(keys):
        keys = list(keys)
        state["reads"].append(len(keys))
        return {k: state["rows"][k] for k in keys if k in state["rows"]}
    import common.usageMetricsRead as umr
    monkeypatch.setattr(umr, "batch_get_rows", batch)
    state["svc"] = svc
    return state


def _store():
    return FakeStore([item(asset="a1", path="/x.glb", distance=0.1), item(asset="a2", path="/y.glb", distance=0.2)])


def _assets(svc):
    rows(svc, ("db1", "a1"), ("db1", "a2"))


# The whole answer without the new fields, recorded from the development branch before #3103 (the same
# requests against the pre-change handler gave this exact body; only `took`, a timing, is left out).
_GOLDEN = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "nlp_search_without_usage_fields.json")))


class TestUnchangedWithoutTheNewFields:
    def test_no_usage_keys_and_no_usage_reads(self, svc, usage):
        _assets(svc)
        status, body = call(svc, _store(), {"query": "x"})
        assert status == 200 and usage["reads"] == []
        assert all("isFavorite" not in h and "num_um_dl_count" not in h["_source"] for h in body["hits"]["hits"])

    @pytest.mark.parametrize("usage_on", [True, False])
    @pytest.mark.parametrize("name,body", [("file", {"query": "x"}),
                                           ("asset", {"query": "x", "entityTypes": ["asset"]})])
    def test_the_whole_body_is_the_pre_change_body(self, svc, usage, monkeypatch, usage_on, name, body):
        monkeypatch.setattr(svc, "usage_metrics_enabled", lambda: usage_on)
        _assets(svc)
        store = FakeStore([item(asset="a1", path="/x.glb", distance=0.1), item(asset="a2", path="/y.glb", distance=0.2)])
        status, answer = call(svc, store, body)
        answer.pop("took", None)
        assert {"statusCode": status, "body": answer} == _GOLDEN[name]
        assert usage["reads"] == []


class TestFavoritesOnly:
    def test_only_favorites_and_tier2_still_applies(self, svc, usage):
        _assets(svc)
        usage["favorites"] = [("db1", "a1"), ("db1", "a2")]
        svc.enforcer.enforce.side_effect = lambda obj, action: obj["assetName"] != "a2"
        status, body = call(svc, _store(), {"query": "x", "favoritesOnly": True})
        assert status == 200
        assert [h["_source"]["str_assetid"] for h in body["hits"]["hits"]] == ["a1"]

    def test_mutation_unreadable_favorite_is_never_returned(self, svc, usage):
        """A favorite of an asset the caller can no longer read stays out; dropping the Tier 2 check would fail this."""
        _assets(svc)
        usage["favorites"] = [("db1", "a2")]
        svc.enforcer.enforce.return_value = False
        status, body = call(svc, _store(), {"query": "x", "favoritesOnly": True})
        assert status == 200 and body["hits"]["hits"] == []

    def test_no_favorites_is_an_empty_answer(self, svc, usage):
        _assets(svc)
        usage["favorites"] = []
        _, body = call(svc, _store(), {"query": "x", "favoritesOnly": True})
        assert body["hits"]["hits"] == [] and body["hits"]["total"]["value"] == 0

    def test_failed_favorites_read_is_500_not_empty(self, svc, usage, monkeypatch):
        _assets(svc)

        def boom(user, cap=None):
            raise su.FavoritesUnavailable("x")
        monkeypatch.setattr(su, "caller_favorite_assets", boom)
        status, _ = call(svc, _store(), {"query": "x", "favoritesOnly": True})
        assert status == 500

    def test_switch_off_is_404_before_any_search(self, svc, usage, monkeypatch):
        monkeypatch.setattr(svc, "usage_metrics_enabled", lambda: False)
        store = _store()
        status, _ = call(svc, store, {"query": "x", "favoritesOnly": True})
        assert status == 404 and store.calls == []

    def test_non_boolean_is_400(self, svc, usage):
        status, _ = call(svc, _store(), {"query": "x", "favoritesOnly": "true"})
        assert status == 400


class TestIncludeMetrics:
    def test_counters_and_star_on_file_hits(self, svc, usage):
        _assets(svc)
        usage["rows"][("A#db1#a1", "F#/x.glb")] = _row(7)
        status, body = call(svc, _store(), {"query": "x", "includeMetrics": True})
        hits = {h["_source"]["str_assetid"]: h for h in body["hits"]["hits"]}
        assert status == 200
        assert hits["a1"]["isFavorite"] is True and hits["a2"]["isFavorite"] is False
        assert hits["a1"]["_source"]["num_um_dl_count"] == 7
        assert "num_um_dl_count" not in hits["a2"]["_source"]  # no row: no activity, no field

    def test_one_batched_read_for_the_page(self, svc, usage):
        _assets(svc)
        call(svc, _store(), {"query": "x", "includeMetrics": True})
        assert usage["reads"] == [2]

    def test_unreadable_counters_are_null_and_unreadable_favorites_null(self, svc, usage, monkeypatch):
        _assets(svc)
        import common.usageMetricsRead as umr

        def boom(keys):
            raise umr.UsageMetricsReadError("x")
        monkeypatch.setattr(umr, "batch_get_rows", boom)
        monkeypatch.setattr(su, "get_favorite_flags", lambda u, p: (_ for _ in ()).throw(RuntimeError("down")))
        status, body = call(svc, _store(), {"query": "x", "includeMetrics": True})
        hit = body["hits"]["hits"][0]
        assert status == 200 and hit["isFavorite"] is None and hit["_source"]["num_um_dl_count"] is None

    def test_switch_off_keys_are_absent(self, svc, usage, monkeypatch):
        _assets(svc)
        monkeypatch.setattr(svc, "usage_metrics_enabled", lambda: False)
        status, body = call(svc, _store(), {"query": "x", "includeMetrics": True})
        assert status == 200 and usage["reads"] == []
        assert all("isFavorite" not in h for h in body["hits"]["hits"])

    def test_asset_entity_reads_the_asset_row(self, svc, usage):
        _assets(svc)
        usage["rows"][("A#db1#a1", "#A")] = _row(3, "2026-12-30T10:00:00.000Z")
        _, body = call(svc, _store(), {"query": "x", "entityTypes": ["asset"], "includeMetrics": True})
        first = body["hits"]["hits"][0]
        assert first["_source"]["num_um_dl_count"] == 3 and first["_source"]["date_um_ul_last"].startswith("2026-12-30")
        assert first["isFavorite"] is True


class TestFilters:
    def test_total_downloads_range_on_files(self, svc, usage):
        _assets(svc)
        usage["rows"][("A#db1#a1", "F#/x.glb")] = _row(7)
        _, body = call(svc, _store(), {"query": "x", "totalDownloadsMin": 5})
        assert [h["_source"]["str_assetid"] for h in body["hits"]["hits"]] == ["a1"]
        assert body["hits"]["total"]["value"] == 1
        _, body = call(svc, _store(), {"query": "x", "totalDownloadsMax": 0})
        assert [h["_source"]["str_assetid"] for h in body["hits"]["hits"]] == ["a2"]  # no row reads zero

    def test_filter_reads_the_whole_answer_in_batches_of_100(self, svc, usage):
        _assets(svc)
        call(svc, _store(), {"query": "x", "totalDownloadsMin": 1})
        assert usage["reads"] == [2]

    def test_last_upload_range_on_assets(self, svc, usage):
        _assets(svc)
        usage["rows"][("A#db1#a1", "#A")] = _row(1, "2026-12-30T10:00:00.000Z")
        usage["rows"][("A#db1#a2", "#A")] = _row(1, "2026-11-01T10:00:00.000Z")
        body_in = {"query": "x", "entityTypes": ["asset"], "lastUploadFrom": "2026-12-01", "lastUploadTo": "2026-12-30"}
        _, body = call(svc, _store(), body_in)
        assert [h["_source"]["str_assetid"] for h in body["hits"]["hits"]] == ["a1"]  # the end day is inclusive

    def test_last_upload_on_files_is_400(self, svc, usage):
        status, _ = call(svc, _store(), {"query": "x", "lastUploadFrom": "2026-12-01"})
        assert status == 400

    def test_bad_ranges_and_dates_are_400(self, svc, usage):
        for extra in ({"totalDownloadsMin": 5, "totalDownloadsMax": 2}, {"totalDownloadsMin": -1},
                      {"entityTypes": ["asset"], "lastUploadFrom": "soon"}):
            status, _ = call(svc, _store(), {"query": "x", **extra})
            assert status == 400

    def test_failed_counter_read_is_500_never_an_unfiltered_answer(self, svc, usage, monkeypatch):
        _assets(svc)
        import common.usageMetricsRead as umr

        def boom(keys):
            raise umr.UsageMetricsReadError("x")
        monkeypatch.setattr(umr, "batch_get_rows", boom)
        status, _ = call(svc, _store(), {"query": "x", "totalDownloadsMin": 1})
        assert status == 500

    def test_switch_off_counter_filters_keep_only_what_zero_satisfies(self, svc, usage, monkeypatch):
        _assets(svc)
        monkeypatch.setattr(svc, "usage_metrics_enabled", lambda: False)
        _, body = call(svc, _store(), {"query": "x", "totalDownloadsMin": 1})
        assert body["hits"]["hits"] == []
        _, body = call(svc, _store(), {"query": "x", "totalDownloadsMax": 3})
        assert len(body["hits"]["hits"]) == 2
