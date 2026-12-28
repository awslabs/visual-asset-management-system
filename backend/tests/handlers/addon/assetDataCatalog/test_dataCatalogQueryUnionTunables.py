# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The values spike S1 (planning cost of the logical-table union) sets. Each lives in ONE constant of the compiler or
the planner, and the behaviour follows it: these tests change each one and check the code reads it, so a spike result
is a one-line change. The pinned values are the reviewed ones; a spike result that changes one updates its line here
in the same commit."""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogUnionPlanner as up

from . import test_dataCatalogQueryCompiler_union as u

pytestmark = pytest.mark.unit

REVIEWED = {
    (cq, "MAX_UNION_BRANCHES_PER_STATEMENT"): 250,  # provisional until S1
    (cq, "MAX_CHUNKS_PER_QUERY"): 5,
    (cq, "UNION_STATEMENT_OVERHEAD_BYTES"): 30_000,
    (cq, "MAX_STATEMENT_BYTES"): 250_000,
    (up, "MAX_DISTINCT_SCHEMAS"): 64,
}


@pytest.mark.parametrize("module,name", list(REVIEWED), ids=[name for _, name in REVIEWED])
def test_the_value_is_the_reviewed_one(module, name):
    assert getattr(module, name) == REVIEWED[(module, name)]


@pytest.mark.parametrize("cap", [50, 250, 400])
def test_the_branch_cap_sets_the_statement_count(monkeypatch, cap):
    monkeypatch.setattr(cq, "MAX_UNION_BRANCHES_PER_STATEMENT", cap)
    req = u.request()
    compiled = u.compile_plan(req, u.plan(req, [u.asset(f"rec-{i:05d}") for i in range(cap * 2)]))
    assert len(compiled.chunks) == 2
    assert all(chunk.query_string.count("UNION ALL") + 1 == cap for chunk in compiled.chunks)


def test_one_constant_sets_the_most_statements_for_planner_and_compiler(monkeypatch):
    monkeypatch.setattr(cq, "MAX_UNION_BRANCHES_PER_STATEMENT", 10)
    monkeypatch.setattr(cq, "MAX_CHUNKS_PER_QUERY", 3)
    req = u.request()
    plan = u.plan(req, [u.asset(f"rec-{i:05d}") for i in range(35)])
    assert plan.included == 30 and plan.excluded == {"truncated": 5}
    assert len(u.compile_plan(req, plan).chunks) == 3


def test_the_byte_budget_cuts_a_statement_before_the_branch_cap(monkeypatch):
    monkeypatch.setattr(cq, "MAX_STATEMENT_BYTES", cq.UNION_STATEMENT_OVERHEAD_BYTES + 5_000)
    req = u.request()
    compiled = u.compile_plan(req, u.plan(req, [u.asset(f"rec-{i:05d}") for i in range(40)]))
    assert len(compiled.chunks) > 1
    assert all(len(chunk.query_string.encode()) <= cq.MAX_STATEMENT_BYTES for chunk in compiled.chunks)


def test_the_layout_cap_counts_the_rest_as_mismatched(monkeypatch):
    monkeypatch.setattr(up, "MAX_DISTINCT_SCHEMAS", 1)
    assets = [u.asset("rec-1"), u.asset("rec-2"), u.asset("rec-3", "extra")]
    plan = u.plan(u.request(), assets)
    assert plan.included == 2 and plan.excluded == {"schemaMismatch": 1}
