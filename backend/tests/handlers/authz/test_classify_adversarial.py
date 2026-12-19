# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Adversarial properties for CasbinEnforcer.classify. Skipped where hypothesis is not installed (the backend
dev requirements pin it)."""

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

import backend.backend.handlers.authz as authz_module
from backend.tests.handlers.authz.search_authz_harness import CLAIMS, ROLE, OTHER_ROLE, USER_ID, constraint, crit, policies

DBS = ("db1", "db-2", "DB1", " db1", "db1\n", "d.b")
SCALAR = st.sampled_from(["db1", "db", ".*", "db1.*", "d.b", "db-2", "[a-z]+", "1", "(x", "a|b", "red", "[", "",
                          "\\.", "(?i)db1", "db1\\Z", "^db1$", "#deleted", "None", " db1"])
VALUE = st.one_of(SCALAR, st.lists(SCALAR, max_size=3))   # list values, including []
FIELDS = ("databaseId", "assetName", "assetType", "tags", "bogusField", "")
OPS = sorted(authz_module._RULE_OPERATORS) + ["not_an_operator"]
CRIT = st.builds(crit, st.sampled_from(FIELDS), st.sampled_from(OPS), VALUE)
GROUP = st.sampled_from([ROLE, OTHER_ROLE, None])
CONSTRAINT = st.builds(
    lambda i, a, o, e, g: constraint(f"c{i}", a, o, effect=e, group=g, users=(USER_ID,) if g is None else ()),
    st.integers(0, 99), st.lists(CRIT, max_size=3), st.lists(CRIT, max_size=2),
    st.sampled_from(["allow", "deny"]), GROUP)
ASSET = st.fixed_dictionaries({
    "assetName": st.sampled_from(["a", "db1", "red", "x\ny", "", None]),
    "assetType": st.sampled_from([".glb", ".csv", "", None]),
    "tags": st.one_of(st.none(), st.just(""), st.lists(st.sampled_from(["red", "blue", ""]), max_size=2)),
})


@pytest.mark.unit
@settings(max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(constraints=st.lists(CONSTRAINT, max_size=5), assets=st.lists(ASSET, min_size=1, max_size=6),
       roles=st.sampled_from([(ROLE,), (ROLE, OTHER_ROLE)]))
def test_no_input_yields_full_when_an_asset_is_denied(constraints, assets, roles):
    with policies(constraints, roles):
        enforcer = authz_module.CasbinEnforcer(CLAIMS)
        classes = enforcer.classify("asset", "GET", list(DBS))
        for database_id in DBS:
            for asset in assets:
                try:
                    allowed = enforcer.enforce({"object__type": "asset", "databaseId": database_id, **asset}, "GET")
                except Exception:
                    allowed = False
                if classes[database_id] == "FULL":
                    assert allowed, (constraints, database_id, asset)
                    try:
                        archived_allowed = enforcer.enforce(
                            {"object__type": "asset", "databaseId": database_id + "#deleted", **asset}, "GET")
                    except Exception:
                        archived_allowed = False
                    assert archived_allowed, (constraints, database_id, asset)
                if classes[database_id] == "NONE":
                    assert not allowed, (constraints, database_id, asset)
