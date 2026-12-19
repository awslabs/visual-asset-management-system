# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The query lifecycle against the REAL ``CasbinEnforcer`` (policies built with the authorization harness): who may
start, see, stop and list what, and that a stored scope is decided again on every call to the query status route. Tier 1 (the route
check) is stood in by an enforcer that allows the route, so every denial below is a Tier 2 decision of the real
enforcer. Tables are moto; Athena, Glue and S3 are fakes."""

import pytest

import backend.backend.common.assetScopeClassification as asc
import backend.backend.handlers.authz as authz
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope_module
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys as keys
from backend.tests.handlers.authz.search_authz_harness import ALLOW_ALL, ROLE, USER_ID, constraint, crit, policies

from .query_lifecycle_world import A, D, a4, a6, a7_delete, a7_get, body_of, make_world

pytestmark = pytest.mark.unit

REAL_CLASSIFY = asc.classify_database_asset_access
OWNER = {"tokens": [USER_ID], "roles": [], "mfaEnabled": True}
INTRUDER = {"tokens": ["intruder"], "roles": [], "mfaEnabled": True}
ALLOW_DB = constraint("allow-db", [crit("databaseId", "equals", D)])
ONLY_TYPE_X = [constraint("c", [crit("databaseId", "equals", D), crit("assetType", "equals", "typeX")])]
NOT_THE_ASSET = [constraint("c", [crit("databaseId", "equals", D), crit("assetType", "equals", "typeZ")])]


class RealTier2:
    """Tier 1 allows the route; every Tier 2 call goes to the real enforcer."""

    def __init__(self, real):
        self.real = real

    def enforceAPI(self, event):
        return True

    def __getattr__(self, name):
        return getattr(self.real, name)


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        monkeypatch.setattr(scope_module, "classify_database_asset_access", REAL_CLASSIFY)
        w.claims = OWNER
        w.asset(assetType="typeX")
        yield w


def as_user(world, constraints, claims=OWNER):
    """Context manager: ``world`` enforces ``constraints`` for the harness user, through the real enforcer."""
    manager = policies(constraints, [ROLE])

    class Context:
        def __enter__(self_inner):
            manager.__enter__()
            world.claims = claims
            world.enforcer = RealTier2(authz.CasbinEnforcer(OWNER))
            return world

        def __exit__(self_inner, *exc):
            return manager.__exit__(*exc)

    return Context()


def test_a_reader_of_the_asset_starts_sees_and_stops_their_own_query(world):
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start()
        assert world.run(a7_get(query_id))["statusCode"] == 200
        assert body_of(world.run(a7_delete(query_id))) == {"queryId": query_id, "status": "CANCELLED"}


def test_a4_denied_by_tier_2_is_403_whether_or_not_the_asset_exists(world):
    with as_user(world, NOT_THE_ASSET):
        existing = world.run(a4())
        missing = world.run(a4(asset="never-created"))
    assert existing["statusCode"] == missing["statusCode"] == 403
    assert existing["body"] == missing["body"]
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_another_user_cannot_see_stop_or_learn_of_a_query_even_with_full_access(world):
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start()
    with as_user(world, [ALLOW_ALL], claims=INTRUDER):
        got = world.run(a7_get(query_id))
        deleted = world.run(a7_delete(query_id))
        unknown = world.run(a7_get("3" * 32))
    for response in (got, deleted):
        assert response["statusCode"] == 404
        assert body_of(response) == {"message": "Query not found", "code": "DATA_CATALOG_QUERY_NOT_FOUND"}
    assert got["body"] == unknown["body"]
    assert world.athena.stopped == [] and world.query_row(query_id)["status"] == "QUEUED"


def test_the_owner_who_lost_access_to_the_stored_scope_is_refused_on_every_a7_call(world):
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start()
    with as_user(world, NOT_THE_ASSET):
        assert world.run(a7_get(query_id))["statusCode"] == 403
        assert world.run(a7_delete(query_id))["statusCode"] == 403
    assert world.athena.stopped == [] and world.athena.reads == 0
    with as_user(world, [ALLOW_ALL]):  # access restored: the same query answers again
        assert world.run(a7_get(query_id))["statusCode"] == 200


def test_a_database_query_status_follows_the_callers_live_class(world):
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start(a6())
    with as_user(world, NOT_THE_ASSET):
        # The stored class was FULL; the live classification is PARTIAL, which still passes the database GET. The
        # status of the query answers; the result rows are filtered per asset by the page filter.
        assert world.run(a7_get(query_id))["statusCode"] == 200
    with as_user(world, []):
        assert world.run(a7_get(query_id))["statusCode"] == 403


def test_a6_names_only_the_assets_the_real_policy_lets_the_caller_read(world):
    world.asset("x2", assetType="typeX")
    world.asset("y1", assetType="typeY")
    with as_user(world, ONLY_TYPE_X):
        _, query_id = world.start(a6())
    sql = world.athena.started[0]["QueryString"]
    assert keys.asset_key(D, A) in sql and keys.asset_key(D, "x2") in sql
    assert keys.asset_key(D, "y1") not in sql
    assert world.query_row(query_id)["scopeClass"] == "PARTIAL" and world.query_row(query_id)["assetCount"] == 2


def test_a6_with_a_policy_that_reads_nothing_is_refused_not_empty(world):
    with as_user(world, []):
        response = world.run(a6())
    assert response["statusCode"] == 403 and world.athena.started == []


def test_a6_whose_policy_matches_no_catalogued_asset_is_a_finished_empty_query(world):
    with as_user(world, NOT_THE_ASSET):
        response = world.run(a6())
    assert response["statusCode"] == 200 and body_of(response)["status"] == "SUCCEEDED"
    assert world.athena.started == []


def test_a_scope_class_stored_on_the_record_is_never_trusted(world):
    """The record says FULL; the caller's current policy is narrower, and the stored class cannot widen it."""
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start(a6())
    world.queries.update_item(Key={"queryKey": f"QUERY#{query_id}"}, UpdateExpression="SET scopeClass = :c",
                              ExpressionAttributeValues={":c": "FULL"})
    with as_user(world, []):
        assert world.run(a7_get(query_id))["statusCode"] == 403
