# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset capability filter of the search routes (#3001), asset index only.

Driven only by the synthetic probe capabilities (core names none). Each behaviour is checked with a registry
that holds capabilities (an add-on on) and with an empty registry (no capability registered, as with every
add-on off).
"""

import json
import os
import re
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from models.indexing import AssetDocumentModel, AssetIndexMapping, FileDocumentModel, FileIndexMapping
from models.search import SearchRequestModel, SimpleSearchRequestModel
from tests.assetCapabilityProbes import ALPHA, BETA, DELTA, GAMMA, install as _install, logged_text
from tests.handlers.osSemanticSearch.test_search_record_type_filter import search_module  # noqa: F401 (fixture)

FIELD = "list_assetcapabilities"


def _installed(search_module, monkeypatch, registry=None):
    return _install(monkeypatch, registry=registry,
                    namespace=search_module.validate_search_capability_filter.__globals__)


def _terms(clause):
    return [item["terms"] for item in clause.get("bool", {}).get("filter", []) if "terms" in item
            and next(iter(item["terms"])).startswith(FIELD)]


#######################
# Request models
#######################


@pytest.mark.unit
class TestRequestModels:
    @pytest.mark.parametrize("model", [SearchRequestModel, SimpleSearchRequestModel])
    def test_a_list_of_ids_is_accepted_and_omitted_is_none(self, model):
        assert model(assetCapabilities=[ALPHA, BETA]).assetCapabilities == [ALPHA, BETA]
        assert model().assetCapabilities is None

    @pytest.mark.parametrize("model", [SearchRequestModel, SimpleSearchRequestModel])
    @pytest.mark.parametrize("bad", [["Bad-Id"], ["ab"], [ALPHA, ALPHA], ["1abc"], [""]])
    def test_a_malformed_or_repeated_id_is_refused(self, model, bad):
        with pytest.raises(ValueError):
            model(assetCapabilities=bad)

    @pytest.mark.parametrize("model", [SearchRequestModel, SimpleSearchRequestModel])
    def test_more_than_32_ids_are_refused(self, model):
        model(assetCapabilities=[f"cap{i:03d}" for i in range(32)])
        with pytest.raises(ValueError):
            model(assetCapabilities=[f"cap{i:03d}" for i in range(33)])


#######################
# Registry validation
#######################


@pytest.mark.unit
class TestRegistryValidation:
    def test_known_ids_pass_including_retired_and_switched_off(self, search_module, monkeypatch):
        # GAMMA is retired; DELTA is in the registry and not available in the deployment
        _installed(search_module, monkeypatch)
        search_module.validate_search_capability_filter([ALPHA, GAMMA, DELTA])
        search_module.validate_search_capability_filter(None)
        search_module.validate_search_capability_filter([])

    def test_an_unknown_id_is_refused_with_the_generic_message_and_not_echoed(self, search_module, monkeypatch):
        logger = _installed(search_module, monkeypatch)
        with pytest.raises(search_module.CapabilityNotAvailableError) as raised:
            search_module.validate_search_capability_filter([ALPHA, "someOtherId"])
        body = search_module.capability_error_body(raised.value)
        assert body["code"] == "CAPABILITY_NOT_AVAILABLE"
        assert "someOtherId" not in json.dumps(body)
        assert "someOtherId" in logged_text(logger)

    def test_with_no_capability_registered_every_id_is_unknown(self, search_module, monkeypatch):
        _installed(search_module, monkeypatch, registry=[])
        search_module.validate_search_capability_filter(None)
        with pytest.raises(search_module.CapabilityNotAvailableError):
            search_module.validate_search_capability_filter([ALPHA])


#######################
# Query builders
#######################


@pytest.mark.unit
class TestQueryBuilders:
    def test_dual_search_filters_the_asset_index_with_one_terms_clause(self, search_module):
        builder = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        request = SearchRequestModel(assetCapabilities=[ALPHA, BETA])
        clause = builder._build_query_clause(request, ["db1"], "asset")
        assert _terms(clause) == [{f"{FIELD}.keyword": [ALPHA, BETA]}]

    def test_dual_search_without_the_field_adds_no_clause(self, search_module):
        builder = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        for index_type in ("asset", "file"):
            clause = builder._build_query_clause(SearchRequestModel(), ["db1"], index_type)
            assert FIELD not in json.dumps(clause)

    def test_dual_search_matches_no_file_document_when_filtered(self, search_module):
        builder = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        clause = builder._build_query_clause(SearchRequestModel(assetCapabilities=[ALPHA]), ["db1"], "file")
        assert clause == {"match_none": {}}

    def test_the_filter_sits_beside_the_database_access_filter(self, search_module):
        builder = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        clause = builder._build_query_clause(SearchRequestModel(assetCapabilities=[ALPHA]), ["db1"], "asset")
        filters = json.dumps(clause["bool"]["filter"])
        assert "db1" in filters and FIELD in filters
        assert FIELD not in json.dumps(clause["bool"].get("must", []))

    def test_simple_search_filters_the_asset_index_and_nothing_else_selects(self, search_module):
        builder = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        request = SimpleSearchRequestModel(assetCapabilities=[ALPHA])
        clause = builder._build_simple_query_clause(request, ["db1"], "asset")
        assert _terms(clause) == [{f"{FIELD}.keyword": [ALPHA]}]
        # a capability-only request is a browse within the filter, not a foreign criterion
        assert clause["bool"]["must"] == [{"match_all": {}}]

    def test_simple_search_matches_no_file_document_when_filtered(self, search_module):
        builder = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        request = SimpleSearchRequestModel(assetCapabilities=[ALPHA])
        assert builder._build_simple_query_clause(request, ["db1"], "file") == {"match_none": {}}

    def test_simple_search_combines_with_another_criterion(self, search_module):
        builder = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        request = SimpleSearchRequestModel(assetCapabilities=[ALPHA], assetName="widget")
        clause = builder._build_simple_query_clause(request, ["db1"], "asset")
        assert _terms(clause) and "widget" in json.dumps(clause["bool"]["must"])

    @pytest.mark.parametrize("index_type", ["asset", "file"])
    def test_an_empty_list_applies_no_filter_on_either_route(self, search_module, index_type):
        dual = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        simple = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        for clause in (
            dual._build_query_clause(SearchRequestModel(assetCapabilities=[]), ["db1"], index_type),
            simple._build_simple_query_clause(
                SimpleSearchRequestModel(assetCapabilities=[]), ["db1"], index_type),
        ):
            assert clause != {"match_none": {}}
            assert FIELD not in json.dumps(clause)

    def test_the_nlp_request_model_ignores_the_field(self):
        from models.vectorsearch import NlpSearchRequestModel
        request = NlpSearchRequestModel(query="pump", assetCapabilities=["alphaCap"])
        assert not hasattr(request, "assetCapabilities")

    def test_the_field_counts_toward_the_clause_budget_message(self, search_module):
        assert "assetCapabilities" in search_module.SIMPLE_SEARCH_SENT_FIELDS
        assert "assetCapabilities" in search_module.SEARCH_SENT_FIELDS

    def test_the_field_is_not_a_general_search_field(self, search_module):
        classifier = search_module.FieldClassifier
        assert FIELD in classifier.ASSET_CORE_FIELDS
        assert FIELD not in classifier.FILE_CORE_FIELDS
        assert FIELD not in classifier.get_searchable_core_fields("asset")
        assert FIELD not in classifier.get_searchable_core_fields("file")


#######################
# Handlers: 400 on an unknown id
#######################


def _manager():
    manager = MagicMock()
    manager.is_available.return_value = True
    return manager


@pytest.mark.unit
class TestHandlers:
    @pytest.mark.parametrize("route", ["search", "simple"])
    def test_an_unknown_id_answers_400_with_the_code_and_no_echo(self, search_module, monkeypatch, route):
        _installed(search_module, monkeypatch)
        event = {"body": json.dumps({"assetCapabilities": ["someOtherId"]}), "requestContext": {}}
        if route == "search":
            response = search_module.handle_post_request(event, _manager(), MagicMock(), MagicMock(), {})
        else:
            response = search_module.handle_simple_post_request(event, _manager(), MagicMock(), MagicMock(), {})
        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "CAPABILITY_NOT_AVAILABLE"
        assert "someOtherId" not in response["body"]

    @pytest.mark.parametrize("route", ["search", "simple"])
    def test_with_no_capability_registered_a_filter_is_refused_and_no_filter_still_searches(
            self, search_module, monkeypatch, route):
        _installed(search_module, monkeypatch, registry=[])
        handler = search_module.handle_post_request if route == "search" else search_module.handle_simple_post_request
        event = {"body": json.dumps({"assetCapabilities": [ALPHA]}), "requestContext": {}}
        assert handler(event, _manager(), MagicMock(), MagicMock(), {})["statusCode"] == 400


#######################
# Index documents and mapping
#######################


@pytest.mark.unit
class TestIndexSide:
    def test_the_asset_document_model_carries_the_field_and_the_file_model_does_not(self):
        assert FIELD in AssetDocumentModel.__fields__
        assert FIELD not in FileDocumentModel.__fields__

    def test_the_asset_mapping_has_the_field_like_list_tags_dynamic_definition(self):
        properties = AssetIndexMapping.get_mapping()["mappings"]["properties"]
        assert properties[FIELD] == {"type": "text", "fields": {"keyword": {"type": "keyword"}}}
        assert FIELD not in FileIndexMapping.get_mapping()["mappings"]["properties"]

    def _build(self, asset_indexer, details):
        request = asset_indexer.AssetIndexRequest(databaseId="db1", assetId="a1", operation="index")
        return asset_indexer.build_asset_document(request, details, {}, {}, {}, {}, False)

    def test_build_asset_document_writes_the_sorted_unique_list(self, search_module):
        import importlib
        from tests.handlers.osSemanticSearch.test_osAssetIndexer_end_to_end import _load_asset_indexer
        indexer = _load_asset_indexer()
        doc = self._build(indexer, {"assetCapabilities": [BETA, ALPHA, ALPHA], "tags": []})
        assert doc.list_assetcapabilities == sorted([ALPHA, BETA])
        assert FIELD in doc.dict(exclude_unset=True)

    @pytest.mark.parametrize("details", [{"tags": []}, {"assetCapabilities": []}, {"assetCapabilities": None}])
    def test_an_asset_without_capabilities_writes_no_field(self, details):
        from tests.handlers.osSemanticSearch.test_osAssetIndexer_end_to_end import _load_asset_indexer
        indexer = _load_asset_indexer()
        doc = self._build(indexer, details)
        assert FIELD not in doc.dict(exclude_unset=True)


#######################
# Core names no capability
#######################


@pytest.mark.unit
class TestCoreNamesNoCapability:
    CORE_FILES = (
        "backend/handlers/osSemanticSearch/search.py",
        "backend/handlers/osSemanticSearch/osAssetIndexer.py",
        "backend/handlers/osSemanticSearch/osFileIndexer.py",
        "backend/models/search.py",
        "backend/models/indexing.py",
    )

    def _lane_ids(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend")
        ids = set()
        for lane in ("common/addonAssetCapabilities.py", "custom/customAssetCapabilities.py"):
            with open(os.path.join(root, lane), encoding="utf-8") as handle:
                ids.update(re.findall(r'"id":\s*"([A-Za-z0-9]+)"', handle.read()))
        return ids

    def test_no_capability_id_of_an_add_on_or_custom_lane_appears_in_the_changed_core_files(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        for relative in self.CORE_FILES:
            with open(os.path.join(root, relative), encoding="utf-8") as handle:
                text = handle.read()
            for capability_id in self._lane_ids():
                assert capability_id not in text, f"{relative} names the capability {capability_id}"
