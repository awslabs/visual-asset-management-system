# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""favoritesOnly, includeMetrics and usage-field sorting on POST /search (#3103, slice 4), against the real
search module loaded by path (the root conftest mocks the handlers and common packages)."""

import json
import os
from unittest.mock import MagicMock

import pytest

from backend.tests import usageMetricsHarness
from backend.tests.handlers.osSemanticSearch.test_database_access_filter_exact_match import search_module  # noqa: F401

usageMetricsHarness.load_common()

CLAIMS = {"tokens": ["u1"], "roles": ["r"]}


def _builder(module, accessible=("db1", "db2")):
    manager = MagicMock()
    manager.get_accessible_databases.return_value = list(accessible)
    return module.DualIndexQueryBuilder(manager)


def _filters(query):
    return query["query"]["bool"]["filter"]


def _favorites_clause(query):
    found = [f for f in _filters(query) if "should" in f.get("bool", {}) and "str_assetid.keyword" in json.dumps(f)]
    return found[0] if found else None


@pytest.mark.unit
class TestFavoritesOnlyQuery:
    def test_both_indexes_get_the_callers_favorites_filter_and_keep_the_authz_filters(self, search_module, monkeypatch):
        seen = []
        monkeypatch.setattr(search_module, "caller_favorite_assets",
                            lambda user: seen.append(user) or [("db1", "a"), ("db2", "b")])
        builder = _builder(search_module)
        request = search_module.SearchRequestModel(favoritesOnly=True)
        asset_query, file_query = builder.build_dual_index_queries(request, CLAIMS)
        assert seen == ["u1"]
        for query in (asset_query, file_query):
            clause = _favorites_clause(query)
            assert clause is not None
            # The database pre-filter is still there: the favorites filter narrows, it never widens.
            assert any("str_databaseid.keyword" in json.dumps(f) and "terms" in f for f in _filters(query))

    def test_without_favorites_only_no_favorites_read_and_no_filter(self, search_module, monkeypatch):
        read = MagicMock()
        monkeypatch.setattr(search_module, "caller_favorite_assets", read)
        asset_query, file_query = _builder(search_module).build_dual_index_queries(
            search_module.SearchRequestModel(), CLAIMS)
        read.assert_not_called()
        assert _favorites_clause(asset_query) is None and _favorites_clause(file_query) is None

    def test_mutation_check_the_filter_test_fails_without_the_filter(self, search_module, monkeypatch):
        """The assertion above would catch a build that skips the filter: with add_filter made a no-op the
        favorites clause is gone."""
        monkeypatch.setattr(search_module, "caller_favorite_assets", lambda user: [("db1", "a")])
        monkeypatch.setattr(search_module, "add_filter", lambda query, clause: query)
        asset_query, _ = _builder(search_module).build_dual_index_queries(
            search_module.SearchRequestModel(favoritesOnly=True), CLAIMS)
        assert _favorites_clause(asset_query) is None

    @pytest.mark.parametrize("value", ["true", 1, "yes"])
    def test_a_non_boolean_is_refused(self, search_module, value):
        with pytest.raises(Exception):
            search_module.SearchRequestModel(favoritesOnly=value)


def _event(body):
    return {"body": json.dumps(body), "requestContext": {"http": {"method": "POST", "path": "/search"}}}


@pytest.mark.unit
class TestHandler:
    def test_switch_off_answers_404_before_any_read(self, search_module, monkeypatch):
        monkeypatch.setattr(search_module, "usage_metrics_enabled", lambda: False)
        read = MagicMock()
        monkeypatch.setattr(search_module, "caller_favorite_assets", read)
        manager = MagicMock()
        manager.is_available.return_value = True
        response = search_module.handle_post_request(_event({"favoritesOnly": True}), manager, MagicMock(),
                                                      MagicMock(), CLAIMS)
        assert response["statusCode"] == 404
        read.assert_not_called()

    def test_a_failed_favorites_read_is_an_error_not_an_empty_result(self, search_module, monkeypatch):
        monkeypatch.setattr(search_module, "usage_metrics_enabled", lambda: True)
        builder = MagicMock()
        builder.build_dual_index_queries.side_effect = search_module.FavoritesUnavailable("throttled")
        manager = MagicMock()
        manager.is_available.return_value = True
        response = search_module.handle_post_request(_event({"favoritesOnly": True}), manager, builder,
                                                      MagicMock(), CLAIMS)
        assert response["statusCode"] == 500


@pytest.mark.unit
class TestSort:
    def test_a_usage_field_sorts_missing_last_and_survives_the_index_without_it(self, search_module):
        builder = _builder(search_module)
        sort = builder._build_sort_config([{"field": "num_um_fav_count", "order": "desc"}], "file")
        assert sort[0] == {"num_um_fav_count": {"order": "desc", "missing": "_last", "unmapped_type": "long"}}

    def test_a_usage_date_gets_a_date_unmapped_type(self, search_module):
        assert search_module.usage_sort_entry("date_um_dl_last") == {
            "date_um_dl_last": {"order": "asc", "missing": "_last", "unmapped_type": "date"}}

    def test_other_fields_are_unchanged(self, search_module):
        assert search_module.usage_sort_entry({"str_assetname.keyword": {"order": "asc"}}) == {
            "str_assetname.keyword": {"order": "asc"}}

    def test_usage_fields_are_core_fields(self, search_module):
        assert search_module.FieldClassifier.is_core_field("num_um_dl_count", "asset")
        assert search_module.FieldClassifier.is_core_field("num_um_fav_count", "asset")
        assert not search_module.FieldClassifier.is_core_field("num_um_fav_count", "file")


# One asset hit and one file hit through the handler, without the new fields. The body was recorded from the
# development branch before #3103 with the same inputs; it must stay identical with the switch on and off.
_RAW = {
    "took": 3, "timed_out": False,
    "_shards": {"total": 2, "successful": 2, "skipped": 0, "failed": 0},
    "hits": {"total": {"value": 2, "relation": "eq"}, "max_score": 1.0, "hits": [
        {"_index": "a", "_id": "db1#a1", "_score": 1.0, "_index_type": "asset",
         "_source": {"str_rectype": "asset", "str_databaseid": "db1", "str_assetid": "a1", "str_assetname": "A",
                     "num_um_dl_count": 4}},
        {"_index": "f", "_id": "db1#a1#/x.glb", "_score": 0.5, "_index_type": "file",
         "_source": {"str_rectype": "file", "str_databaseid": "db1", "str_assetid": "a1", "str_key": "/x.glb"}},
    ]},
    "aggregations": {}, "aggregationTotal": 2,
}
_GOLDEN = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "search_without_usage_fields.json")))


@pytest.mark.unit
class TestUnchangedWithoutTheNewFields:
    @pytest.mark.parametrize("usage_on", [True, False])
    @pytest.mark.parametrize("extra", [{}, {"favoritesOnly": False, "includeMetrics": False}])
    def test_the_whole_body_is_the_pre_change_body(self, search_module, monkeypatch, usage_on, extra):
        processed = search_module.SearchResponseModel(**json.loads(json.dumps(_RAW)))
        processor = MagicMock()
        processor.process_dual_search_response.return_value = processed
        builder = MagicMock()
        builder.build_dual_index_queries.return_value = ({}, {})
        manager = MagicMock()
        manager.is_available.return_value = True
        favorites = MagicMock()
        monkeypatch.setattr(search_module, "_search_until_page_full", lambda *a, **k: ({}, None, False))
        monkeypatch.setattr(search_module, "_log_search", lambda *a, **k: None)
        monkeypatch.setattr(search_module, "usage_metrics_enabled", lambda: usage_on)
        monkeypatch.setattr(search_module, "mark_favorite_hits", favorites)
        event = {"body": json.dumps({"query": "x", "entityTypes": ["asset", "file"], **extra}),
                 "requestContext": {"http": {"method": "POST", "path": "/search"}}}
        response = search_module.handle_post_request(event, manager, builder, processor, CLAIMS)
        assert {"statusCode": response["statusCode"], "body": json.loads(response["body"])} == _GOLDEN
        favorites.assert_not_called()
