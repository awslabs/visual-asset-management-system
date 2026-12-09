# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The classification is sound against the real per-object enforce: FULL allows every asset of the
database and NONE allows none (PARTIAL claims nothing)."""

import pytest

# hypothesis joins the backend dev group with the response-budget helpers (Task 8a); until that lands the
# property test is skipped where it is not installed.
hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

import backend.backend.handlers.authz as authz_module
from backend.tests.handlers.authz.search_authz_harness import CLAIMS, ROLE, constraint, crit, policies

DATABASES = ("db1", "db-2", "d.b")
VALUES = st.sampled_from(["db1", "db", ".*", "d.b", "db-2", "[a-z]+", "1", "(x", "a|b", "red", "x]", "[", ""])
FIELDS = ("databaseId", "assetName", "assetType", "tags")
CRITERION = st.builds(crit, st.sampled_from(FIELDS), st.sampled_from(sorted(authz_module._RULE_OPERATORS)), VALUES)
CONSTRAINT = st.builds(lambda i, a, o, e: constraint(f"c{i}", a, o, effect=e), st.integers(0, 99),
                       st.lists(CRITERION, max_size=3), st.lists(CRITERION, max_size=2),
                       st.sampled_from(["allow", "deny"]))
ASSET = st.fixed_dictionaries({"databaseId": st.sampled_from(DATABASES),
                               "assetName": st.sampled_from(["a", "db1", "x]", "red"]),
                               "assetType": st.sampled_from([".glb", ".e57", ".csv"]),
                               "tags": st.lists(st.sampled_from(["red", "blue", "[x"]), max_size=2)})


@pytest.mark.unit
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(constraints=st.lists(CONSTRAINT, max_size=4), assets=st.lists(ASSET, min_size=1, max_size=8))
def test_full_allows_every_asset_and_none_allows_none(constraints, assets):
    with policies(constraints, (ROLE,)):
        enforcer = authz_module.CasbinEnforcer(CLAIMS)
        classes = enforcer.classify("asset", "GET", list(DATABASES))
        for asset in assets:
            try:
                allowed = enforcer.enforce({"object__type": "asset", **asset}, "GET")
            except Exception:
                allowed = False
            if classes[asset["databaseId"]] == "FULL":
                assert allowed, (constraints, asset)
            if classes[asset["databaseId"]] == "NONE":
                assert not allowed, (constraints, asset)
