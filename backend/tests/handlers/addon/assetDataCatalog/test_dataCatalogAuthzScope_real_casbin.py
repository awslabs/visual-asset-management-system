# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The scope module against the REAL ``CasbinEnforcer`` (policies built with the search authorization harness):
memoised verdicts equal direct ``enforce``, a stored class never outlives a narrowed or unreadable policy, and
every page goes through ``authorize_page``."""

import random

import pytest

import backend.backend.common.assetScopeClassification as asc
import backend.backend.handlers.authz as authz
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope
from backend.tests.handlers.authz.search_authz_harness import ALLOW_ALL, ROLE, USER_ID, constraint, crit, policies

from .test_dataCatalogAuthzScope import CAP, D, World, _real_authorization_object, world  # noqa: F401

pytestmark = pytest.mark.unit

REAL_CLASSIFY = asc.classify_database_asset_access
CL = {"tokens": [USER_ID], "roles": [], "mfaEnabled": True}
ALLOW_DB = constraint("allow-db", [crit("databaseId", "equals", D)])
NARROW = [constraint("c", [crit("databaseId", "equals", D), crit("assetType", "equals", "typeX")])]


@pytest.fixture
def real(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(scope, "classify_database_asset_access", REAL_CLASSIFY)
    return world


def enf():
    return authz.CasbinEnforcer(CL)


def unreadable_enforcer():
    """An enforcer whose policy could not be read: it denies everything and says why."""
    with policies([ALLOW_DB], [ROLE]):
        e = enf()
    svc = authz.CasbinEnforcerService.__new__(authz.CasbinEnforcerService)
    svc._policy_unavailable = True
    svc._user_id = "x"
    svc._enforcer = None
    e.service_object = svc
    assert e.policy_unavailable() is True
    return e


def build(w, mode="rows", **kw):
    return scope.build_database_scope(CL, D, mode, max_assets=kw.pop("max_assets", 5000), catalog_table=w.catalog,
                                      asset_table_name="t-assets", dynamodb=w.ddb, enforcer=kw.pop("enforcer", None) or enf(),
                                      **kw)


def page(w, ids, enforcer=None, stored=None):
    return scope.filter_page_assets(D, ids, CL, asset_table_name="t-assets", dynamodb=w.ddb,
                                    enforcer=enforcer or enf(), stored_scope_class=stored)


def test_full_real(real):
    for i in range(3):
        real.asset(f"a{i}")
    with policies([ALLOW_ALL], [ROLE]):
        result = build(real)
    assert result.scope_class == "FULL" and result.asset_count == 3


def test_equals_database_policy_classifies_partial_and_contains_all_is_full(real):
    """R21: `databaseId equals d1` cannot allow the archived form, so it is PARTIAL."""
    real.asset("a1")
    with policies([ALLOW_DB], [ROLE]):
        assert build(real).scope_class == "PARTIAL"
    with policies([constraint("all", [crit("databaseId", "contains", ".*")])], [ROLE]):
        assert build(real).scope_class == "FULL"


def test_partial_type_and_memo_match_enforce(real):
    real.asset("x1", assetType="typeX", tags=["t1"])
    real.asset("x2", assetType="typeX", tags=["t1", "secret"])
    real.asset("y1", assetType="typeY", tags=["t1"])
    real.asset("n1", assetType=None)
    cons = [constraint("c", [crit("databaseId", "equals", D), crit("assetType", "equals", "typeX")]),
            constraint("deny", [crit("tags", "is_one_of", ["secret"])], effect="deny")]
    with policies(cons, [ROLE]):
        result = build(real)
    assert result.scope_class == "PARTIAL"
    assert set(result.scope.asset_keys) == {scope.asset_key(D, "x1")}


@pytest.mark.parametrize("seed", range(6))
def test_fuzz_memo_vs_direct_enforce(real, seed):
    rnd = random.Random(seed)
    types = ["typeX", "typeY", "", None, "TypeX", "typeX\n"]
    tagsets = [[], ["a"], ["secret"], ["a", "secret"], ["Secret"]]
    names = ["n1", "n2", "pre-n1", "n1-post", "ünï", "n 1"]
    ids = []
    for i in range(60):
        aid = f"as{i}"
        ids.append(aid)
        row = {"tags": rnd.choice(tagsets), "assetName": rnd.choice(names)}
        asset_type = rnd.choice(types)
        if asset_type is not None:
            row["assetType"] = asset_type
        real.asset(aid, **row)
    cons = [
        constraint("a1", [crit("databaseId", "equals", D)],
                   [crit("assetType", "equals", "typeX"), crit("assetType", "equals", "typeY")]),
        constraint("d1", [crit("tags", "is_one_of", ["secret"])], effect="deny"),
        constraint("d2", [crit("assetName", "starts_with", "pre")], effect="deny"),
        constraint("d3", [crit("assetName", "does_not_contain", "n1")], effect="deny"),
    ]
    with policies(cons, [ROLE]):
        e = enf()
        direct = set()
        for aid in ids:
            row = real.assets.get_item(Key={"databaseId": D, "assetId": aid})["Item"]
            if e.enforce({**row, "object__type": "asset"}, "GET"):
                direct.add(aid)
        result = build(real)
        got = ({a for a in ids if scope.asset_key(D, a) in set(result.scope.asset_keys or ())}
               if result.scope else set())
        assert got == direct
        allowed, _, _ = page(real, ids)
        assert allowed == direct


def test_unreadable_policy_is_503_on_build(real):
    real.asset("a1")
    assert unreadable_enforcer().effective_object_policies("asset", "GET") is None
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        build(real, enforcer=unreadable_enforcer())


def test_no_roles_is_forbidden(real):
    real.asset("a1")
    with policies([ALLOW_DB], []):
        with pytest.raises(scope.DataCatalogScopeForbidden):
            build(real)


# ---- H1: a stored class is never trusted ----------------------------------------------------------------------------

def test_a_stored_full_class_does_not_outlive_a_narrowed_policy(real):
    """The caller started as FULL and is now limited to typeX. Whatever class the query record stored, the page
    filter classifies the caller now."""
    real.asset("x1", assetType="typeX")
    real.asset("y1", assetType="typeY")
    with policies(NARROW, [ROLE]):
        allowed, dropped, _ = page(real, ["x1", "y1"], stored="FULL")
    assert allowed == {"x1"} and dropped is True


def test_a_stored_full_class_does_not_outlive_an_unreadable_policy(real):
    real.asset("a1")
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        page(real, ["a1"], enforcer=unreadable_enforcer(), stored="FULL")
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        page(real, ["a1"], enforcer=unreadable_enforcer())


def test_a_stored_partial_class_can_only_tighten(real):
    real.asset("a1")
    enforcer_calls = []
    with policies([ALLOW_ALL], [ROLE]):
        e = enf()
        original = e.enforce
        e.enforce = lambda obj, act: enforcer_calls.append(obj) or original(obj, act)
        allowed, _, _ = page(real, ["a1"], enforcer=e, stored="PARTIAL")
    assert allowed == {"a1"} and len(enforcer_calls) == 1


def test_a_caller_who_lost_all_asset_access_is_refused_on_a_page(real):
    real.asset("a1")
    with policies([constraint("c", [crit("databaseId", "equals", "other-db")])], [ROLE]):
        with pytest.raises(scope.DataCatalogScopeForbidden):
            page(real, ["a1"], stored="FULL")


def test_recheck_returns_the_current_class(real):
    record = {"databaseId": D, "scopeClass": "FULL"}
    with policies([constraint("all", [crit("databaseId", "contains", ".*")])], [ROLE]):
        assert scope.recheck_stored_scope(record, CL, asset_table=real.assets, enforcer=enf()) == "FULL"
    with policies(NARROW, [ROLE]):
        assert scope.recheck_stored_scope(record, CL, asset_table=real.assets, enforcer=enf()) == "PARTIAL"
    with policies([ALLOW_DB], []):
        assert scope.recheck_stored_scope(record, CL, asset_table=real.assets, enforcer=enf()) is None


# ---- M3: the single entry point ---------------------------------------------------------------------------------------

def _rows(*asset_ids, database_id=D):
    return [{"asset_id": a, "database_id": database_id, "size_bytes": i} for i, a in enumerate(asset_ids)]


def _authorize(w, record, rows, enforcer=None, **kw):
    return scope.authorize_page(record, rows, CL, asset_table=w.assets, asset_table_name="t-assets", dynamodb=w.ddb,
                                enforcer=enforcer or enf(), **kw)


def test_authorize_page_filters_a_whole_database_scope_and_strips_the_hidden_fields(real, monkeypatch):
    for a in ("a0", "a1", "a2", "a3"):
        real.asset(a)
    real.asset("a4", status="archived")
    real.quarantine("a0")
    monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "true")
    with policies([constraint("all", [crit("databaseId", "contains", ".*")])], [ROLE]):
        built = build(real, max_assets=2)
        assert built.scope.all_assets_in_database is True  # the SQL names no key and reads a0 and a4 too
        result = _authorize(real, {"databaseId": D, "scopeClass": "FULL"}, _rows("a0", "a1", "a4", "ghost", "a2"))
    assert [r["size_bytes"] for r in result.rows] == [1, 4]
    assert all(set(r) == {"size_bytes"} for r in result.rows)
    assert result.dropped is True and result.quarantine_dropped is True and result.scope_class == "FULL"


def test_authorize_page_applies_the_current_class_not_the_stored_one(real):
    real.asset("x1", assetType="typeX")
    real.asset("y1", assetType="typeY")
    with policies(NARROW, [ROLE]):
        result = _authorize(real, {"databaseId": D, "scopeClass": "FULL"}, _rows("x1", "y1"))
    assert [r["size_bytes"] for r in result.rows] == [0] and result.scope_class == "PARTIAL"


def test_authorize_page_drops_rows_that_do_not_name_their_asset(real):
    """Fail closed: a row without the hidden fields, or from another database, is never returned."""
    real.asset("a1")
    rows = [{"size_bytes": 1}, {"asset_id": "a1", "size_bytes": 2}, {"asset_id": "a1", "database_id": "other", "size_bytes": 3},
            {"asset_id": 5, "database_id": D, "size_bytes": 4}, {"asset_id": "a1", "database_id": D, "size_bytes": 5}]
    with policies([ALLOW_ALL], [ROLE]):
        result = _authorize(real, {"databaseId": D}, rows)
    assert [r["size_bytes"] for r in result.rows] == [5] and result.dropped is True


def test_authorize_page_refuses_a_caller_who_lost_access(real):
    real.asset("a1")
    with policies([ALLOW_DB], []):
        with pytest.raises(scope.DataCatalogScopeForbidden):
            _authorize(real, {"databaseId": D}, _rows("a1"))


def test_authorize_page_is_a_503_on_an_unreadable_policy(real):
    real.asset("a1")
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        _authorize(real, {"databaseId": D, "scopeClass": "FULL"}, _rows("a1"), enforcer=unreadable_enforcer())


def test_authorize_page_asset_scope(real, monkeypatch):
    real.asset("a1")
    real.asset("a2")
    real.quarantine("a2")
    record = {"databaseId": D, "assetId": "a1", "scopeClass": "asset"}
    rows = [{"size_bytes": 1}, {"size_bytes": 2}]
    with policies([ALLOW_ALL], [ROLE]):
        assert len(_authorize(real, record, rows).rows) == 2
        monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "true")
        assert len(_authorize(real, record, rows).rows) == 2
        quarantined = _authorize(real, {"databaseId": D, "assetId": "a2"}, rows)
        assert quarantined.rows == () and quarantined.quarantine_dropped is True
        with pytest.raises(scope.DataCatalogScopeForbidden):
            _authorize(real, {"databaseId": D, "assetId": "ghost"}, rows)


def test_authorize_page_is_the_documented_single_entry_point():
    doc = scope.__doc__
    assert "authorize_page" in doc and "MUST go through" in doc
    assert "COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD" in doc and "never trusted" in doc


# ---- L1: no token never reaches the real enforcer ------------------------------------------------------------------------

@pytest.mark.parametrize("claims", [{"tokens": []}, {}, None])
def test_no_token_is_forbidden_before_the_real_enforcer_is_built(real, claims):
    with pytest.raises(scope.DataCatalogScopeForbidden):
        scope.build_database_scope(claims, D, "rows", max_assets=5, catalog_table=real.catalog,
                                   asset_table_name="t-assets", dynamodb=real.ddb)
    with pytest.raises(scope.DataCatalogScopeForbidden):
        scope.filter_page_assets(D, ["a1"], claims, asset_table_name="t-assets", dynamodb=real.ddb)
    assert scope.recheck_stored_scope({"databaseId": D}, claims, asset_table=real.assets) is None


# ---- ids and archived database ids ---------------------------------------------------------------------------------------

def test_odd_ids_are_kept_and_a_hash_id_is_not(real):
    ids = ["ünï cödé", "a b", "名前", "x'y", "a\nb", "emoji😀"]
    for i in ids:
        real.asset(i)
    with policies([ALLOW_ALL], [ROLE]):
        result = build(real)
        allowed, _, _ = page(real, ids)
    assert result.asset_count == len(ids) and allowed == set(ids)


def test_an_archived_database_id_gets_no_scope(real):
    real.asset("a1")
    with policies([ALLOW_DB], [ROLE]):
        try:
            result = scope.build_database_scope(CL, D + "#deleted", "rows", max_assets=5, catalog_table=real.catalog,
                                                asset_table_name="t-assets", dynamodb=real.ddb, enforcer=enf())
            assert result.scope is None
        except scope.DataCatalogScopeForbidden:
            pass
