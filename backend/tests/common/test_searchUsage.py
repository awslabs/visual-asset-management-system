# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""favoritesOnly and isFavorite in search (#3103, slice 4): the caller's favorites read, the filter, and the
star on asset hits."""

import pytest

from backend.tests import usageMetricsHarness

usageMetricsHarness.load_common()

import common.searchUsage as su  # noqa: E402


class _Table:
    def __init__(self, rows, fail=False):
        self.rows = rows
        self.calls = []
        self.fail = fail

    def query(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("throttled")
        start = 0
        if "ExclusiveStartKey" in kwargs:
            start = kwargs["ExclusiveStartKey"]["i"]
        page = self.rows[start:start + kwargs["Limit"]]
        out = {"Items": page}
        if start + len(page) < len(self.rows):
            out["LastEvaluatedKey"] = {"i": start + len(page)}
        return out


def _rows(n, db="db1"):
    return [{"fav": f"A#{db}#asset-{i:05d}"} for i in range(n)]


@pytest.mark.unit
class TestCallerFavorites:
    def test_reads_every_page_of_the_callers_rows(self, monkeypatch):
        table = _Table(_rows(2500))
        monkeypatch.setattr(su, "favorites_table", lambda: table)
        pairs = su.caller_favorite_assets("u1", cap=5000)
        assert len(pairs) == 2500 and len(table.calls) == 3
        condition = table.calls[0]["KeyConditionExpression"]
        assert condition._values[0]._values[1] == "u1"

    def test_the_cap_bounds_the_read(self, monkeypatch):
        table = _Table(_rows(7000))
        monkeypatch.setattr(su, "favorites_table", lambda: table)
        assert len(su.caller_favorite_assets("u1", cap=5000)) == 5000
        assert len(table.calls) == 5
        assert sum(c["Limit"] for c in table.calls) == 5000

    def test_a_failed_read_raises_never_empty(self, monkeypatch):
        monkeypatch.setattr(su, "favorites_table", lambda: _Table([], fail=True))
        with pytest.raises(su.FavoritesUnavailable):
            su.caller_favorite_assets("u1", cap=10)


@pytest.mark.unit
class TestFilter:
    def test_one_group_per_database(self):
        clause = su.favorites_filter_clause([("db1", "a"), ("db1", "b"), ("db2", "a"), ("db1", "a")])
        groups = clause["bool"]["should"]
        assert clause["bool"]["minimum_should_match"] == 1
        assert {g["bool"]["filter"][0]["term"]["str_databaseid.keyword"]: g["bool"]["filter"][1]["terms"]["str_assetid.keyword"]
                for g in groups} == {"db1": ["a", "b"], "db2": ["a"]}

    def test_no_favorites_matches_nothing(self):
        assert su.favorites_filter_clause([]) == {"bool": {"must_not": {"match_all": {}}}}

    def test_add_filter_to_a_bool_query_keeps_its_filters(self):
        query = {"size": 10, "query": {"bool": {"must": [{"match": {"x": 1}}], "filter": [{"term": {"y": 2}}]}}}
        out = su.add_filter(query, {"term": {"z": 3}})
        assert out["query"]["bool"]["filter"] == [{"term": {"y": 2}}, {"term": {"z": 3}}]
        assert out["query"]["bool"]["must"] == [{"match": {"x": 1}}] and out["size"] == 10
        assert query["query"]["bool"]["filter"] == [{"term": {"y": 2}}]  # the input is not changed

    def test_add_filter_to_match_all(self):
        out = su.add_filter({"query": {"match_all": {}}}, {"term": {"z": 3}})
        assert out["query"] == {"bool": {"must": [{"match_all": {}}], "filter": [{"term": {"z": 3}}]}}


@pytest.mark.unit
class TestMarkHits:
    def test_asset_hits_and_file_hits_get_the_assets_star(self, monkeypatch):
        calls = []

        def flags(user, pairs):
            calls.append((user, list(pairs)))
            return {p: p == ("db1", "a") for p in pairs}
        monkeypatch.setattr(su, "get_favorite_flags", flags)
        hits = [{"_index_type": "asset", "_source": {"str_databaseid": "db1", "str_assetid": "a"}},
                {"_index_type": "asset", "_source": {"str_databaseid": "db1#deleted", "str_assetid": "b"}},
                {"_index_type": "file", "_source": {"str_databaseid": "db1", "str_assetid": "a", "str_key": "/f"}}]
        su.mark_favorite_hits(hits, "u1")
        assert hits[0]["isFavorite"] is True and hits[1]["isFavorite"] is False
        assert hits[2]["isFavorite"] is True  # the file's parent asset, from the same read
        assert calls == [("u1", [("db1", "a"), ("db1", "b")])]

    def test_file_hit_of_unreadable_favorites_is_none(self, monkeypatch):
        def boom(user, pairs):
            raise RuntimeError("down")
        monkeypatch.setattr(su, "get_favorite_flags", boom)
        hits = [{"_index_type": "file", "_source": {"str_databaseid": "db1", "str_assetid": "a", "str_key": "/f"}}]
        su.mark_favorite_hits(hits, "u1")
        assert hits[0]["isFavorite"] is None

    def test_a_failed_read_is_none_never_false(self, monkeypatch):
        def boom(user, pairs):
            raise RuntimeError("down")
        monkeypatch.setattr(su, "get_favorite_flags", boom)
        hits = [{"_index_type": "asset", "_source": {"str_databaseid": "db1", "str_assetid": "a"}}]
        su.mark_favorite_hits(hits, "u1")
        assert hits[0]["isFavorite"] is None

    def test_one_read_per_100_assets(self, monkeypatch):
        sizes = []
        monkeypatch.setattr(su, "get_favorite_flags", lambda u, p: sizes.append(len(p)) or {})
        hits = [{"_index_type": "asset", "_source": {"str_databaseid": "db1", "str_assetid": f"a{i}"}} for i in range(250)]
        su.mark_favorite_hits(hits, "u1")
        assert sizes == [100, 100, 50]
