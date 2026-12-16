# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""POST /search/nlp holds its OpenSearch-only constraints under the engine's clause limit, as /search does
(#2362): a request that would build a query over it is a 400 naming the fields sent, answered before any
vector search, not an OpenSearchConstraintsFailed (503) after it."""

import sys

import pytest

from tests.handlers.authz.search_authz_harness import load_search_module
from tests.handlers.osVectorSearch import test_vectorSearchService as behaviour
from tests.handlers.osVectorSearch.test_vectorSearchService import FakeStore, call, item, rows

svc = behaviour.svc


@pytest.fixture
def real_search(svc, monkeypatch):
    svc.opensearch_disabled = False
    module = load_search_module("search_under_test_nlp_clause_budget")
    monkeypatch.setitem(sys.modules, "handlers.osSemanticSearch.search", module)
    return module


def _pairs(count):
    return " AND ".join(f"k{i}:v{i}" for i in range(count))


def _filters(count, words):
    """``count`` query_string filters of ``words`` distinct terms each (a term is one clause)."""
    return [{"query_string": {"query": " ".join(f"w{n}x{i}" for i in range(words))}} for n in range(count)]


def test_constraints_over_the_budget_are_a_400_before_any_search(svc, real_search):
    rows(svc, ("db1", "a1"))
    store = FakeStore([item(path="a.glb", distance=0.1)])
    status, body = call(svc, store, {"query": "tractor", "metadataQuery": _pairs(60),
                                     "filters": _filters(8, 130), "tags": [f"t{i}" for i in range(50)]})
    assert status == 400
    assert "too large for the search engine" in body["message"]
    assert "`filters`, `metadataQuery` and `tags` together hold" in body["message"]
    assert store.calls == []
    assert not svc.embed_text.called


def test_constraints_inside_the_budget_are_searched(svc, real_search):
    rows(svc, ("db1", "a1"))
    store = FakeStore([item(path="a.glb", distance=0.1)])
    status, _ = call(svc, store, {"query": "tractor", "metadataQuery": _pairs(60),
                                     "filters": _filters(2, 130), "tags": ["x"]})
    assert status != 400
    assert store.calls
