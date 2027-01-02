# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The query lifecycle against the REAL ``CasbinEnforcer`` (policies built with the authorization harness): who may
start, see, stop and list what, and that a stored scope is decided again on every call to the query status route. Tier 1 (the route
check) is stood in by an enforcer that allows the route, so every denial below is a Tier 2 decision of the real
enforcer. Tables are moto; Athena, Glue and S3 are fakes."""

from unittest.mock import patch

import pytest

import backend.backend.common.assetScopeClassification as asc
import backend.backend.handlers.authz as authz
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope_module
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys as keys
from backend.tests.handlers.authz.search_authz_harness import ALLOW_ALL, ROLE, USER_ID, constraint, crit, policies

from .query_lifecycle_world import A, D, Q1, a4, a6, a7_delete, a7_get, a8, a9, body_of, make_world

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
        unknown = world.run(a7_get("3" * 26))
    for response in (got, deleted):
        assert response["statusCode"] == 404
        assert body_of(response) == {"message": "Query not found", "code": "DATA_CATALOG_QUERY_NOT_FOUND"}
    assert got["body"] == unknown["body"]
    assert world.athena.stopped == [] and world.query_row(query_id)["status"] == "QUEUED"


def test_the_owner_who_lost_access_to_the_stored_scope_reads_no_results(world):
    """A status or cancel call is the core job's read or cancel: the jobs service checks asset GET on every one
    (tests/common/jobs). The results route checks the stored scope itself."""
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start()
    world.athena.set_all("SUCCEEDED")
    with as_user(world, NOT_THE_ASSET):
        assert world.run(a8(query_id))["statusCode"] == 403
    with as_user(world, [ALLOW_ALL]):  # access restored: the stored-scope check passes again
        assert world.run(a8(query_id))["statusCode"] != 403


def test_a_database_query_status_follows_the_callers_live_class(world):
    with as_user(world, [ALLOW_ALL]):
        _, query_id = world.start(a6())
    with as_user(world, NOT_THE_ASSET):
        # The stored class was FULL; the live classification is PARTIAL, which still passes the database GET. The
        # status of the query answers; the result rows are filtered per asset by the page filter.
        assert world.run(a7_get(query_id))["statusCode"] == 200
    world.athena.set_all("SUCCEEDED")
    with as_user(world, []):
        assert world.run(a8(query_id))["statusCode"] == 403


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
    world.athena.set_all("SUCCEEDED")
    with as_user(world, []):
        assert world.run(a8(query_id))["statusCode"] == 403


# --------------------------------------------------------------------------------------------------------------
# The results and resolve routes with the real policy: the page filter and the stored-scope check on every page
# --------------------------------------------------------------------------------------------------------------

FILE_ALIASES = ("c0", "c1", "c2", "c3", "h0", "h1")


def _database_files_query(world, query_id=Q1):
    """A finished database-scope files query whose rows name three assets of the database."""
    rows = [[D, asset, f"/{asset}.csv", "v", D, asset] for asset in (A, "x2", "y1")]
    return world.finished_query(
        query_id, rows=rows, asset_id=None, mode="files", aliases=FILE_ALIASES, types=("varchar",) * 6,
        columns=[{"name": n, "type": "string"} for n in ("database_id", "asset_id", "relative_key", "version_id")],
        hidden={"databaseId": "h0", "assetId": "h1"}, user=USER_ID, extra={"scopeClass": "FULL"})


def test_a8_and_a9_of_another_user_answer_the_unknown_query_404(world):
    world.finished_query(rows=[["1"]], user=USER_ID)
    with as_user(world, [ALLOW_ALL], claims=INTRUDER):
        got, resolved, unknown = world.run(a8(Q1)), world.run(a9(Q1)), world.run(a8("3" * 26))
    assert got["statusCode"] == resolved["statusCode"] == 404
    assert got["body"] == resolved["body"] == unknown["body"]
    assert world.athena.results_calls == []


def test_a8_and_a9_are_refused_when_the_owner_lost_the_stored_scope(world):
    world.finished_query(rows=[["1"]], mode="files", aliases=("c0",), user=USER_ID)
    with as_user(world, NOT_THE_ASSET):
        assert world.run(a8(Q1))["statusCode"] == 403
        assert world.run(a9(Q1))["statusCode"] == 403
    assert world.athena.results_calls == []
    with as_user(world, [ALLOW_ALL]):
        assert world.run(a8(Q1))["statusCode"] == 200


def test_a9_database_scope_keeps_only_the_assets_the_real_policy_lets_the_caller_read(world):
    world.asset("x2", assetType="typeX")
    world.asset("y1", assetType="typeY")
    _database_files_query(world)
    with as_user(world, [ALLOW_ALL]):
        assert [f["assetId"] for f in body_of(world.run(a9(Q1)))["files"]] == [A, "x2", "y1"]
    with as_user(world, ONLY_TYPE_X):  # the stored FULL class is never trusted
        assert [f["assetId"] for f in body_of(world.run(a9(Q1)))["files"]] == [A, "x2"]
        body = body_of(world.run(a8(Q1)))
        assert [row[2] for row in body["rows"]] == ["/a1.csv", "/x2.csv"]
        assert body["warnings"] == ["truncated:rows"]


def test_a8_a_page_read_after_the_policy_narrowed_leaves_out_the_assets_it_no_longer_allows(world):
    world.asset("x2", assetType="typeX")
    world.asset("y1", assetType="typeY")
    _database_files_query(world)
    with as_user(world, [ALLOW_ALL]):
        first = body_of(world.run(a8(Q1, page_size=1)))
        assert [row[2] for row in first["rows"]] == ["/a1.csv"]
    with as_user(world, ONLY_TYPE_X):
        second = body_of(world.run(a8(Q1, token=first["NextToken"], page_size=5)))
    assert [row[2] for row in second["rows"]] == ["/x2.csv"] and second["warnings"] == ["truncated:rows"]


def _nested_from_rows(world, monkeypatch):
    from common.assetLocations import nested_locations_in_rows
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

    def from_rows(table, buckets, asset, bucket_name, location=None, **kwargs):
        stored = ((asset or {}).get("assetLocation") or {}).get("Key")
        return nested_locations_in_rows(world.assets.scan()["Items"], location or stored,
                                        owner=(asset["databaseId"], asset["assetId"]))

    monkeypatch.setattr(svc, "nested_locations_of_asset", from_rows)


def test_a9_never_names_a_file_of_an_asset_nested_in_the_callers_asset(world, monkeypatch):
    """The caller may read a1 and not b1 (stored inside a1's folder). The real policy decides the caller's access to
    each asset; the nested rule decides whose file a key is, whatever the caller may read."""
    _nested_from_rows(world, monkeypatch)
    world.asset("b1", assetType="typeZ", assetLocation={"Key": "a1/sub/b1/"})
    world.finished_query(rows=[["s3://vams-assets/a1/sub/b1/secret.csv"], ["s3://vams-assets/a1/own.csv"]],
                         mode="files", aliases=("h2",), types=("varchar",), columns=[], hidden={"path": "h2"},
                         user=USER_ID)
    with as_user(world, ONLY_TYPE_X):
        files = body_of(world.run(a9(Q1)))["files"]
    assert [(f["assetId"], f["relativeFileKey"]) for f in files] == [(A, "/own.csv")]
    with as_user(world, [ALLOW_ALL]):  # even a caller who may read both assets gets the key under its own asset only
        files = body_of(world.run(a9(Q1)))["files"]
    assert [(f["assetId"], f["relativeFileKey"]) for f in files] == [(A, "/own.csv")]


def test_a4_refuses_an_in_place_table_over_a_nested_asset_under_the_real_policy(world, monkeypatch):
    _nested_from_rows(world, monkeypatch)
    world.table(A, "raw", source="inPlace")
    world.asset("b1", assetType="typeZ", assetLocation={"Key": "a1/sub/b1/"})
    body = {"table": "raw", "select": [{"kind": "column", "ref": {"column": "i"}}], "limit": 10}
    with as_user(world, ONLY_TYPE_X):
        response = world.run(a4(body))
    assert response["statusCode"] == 400
    assert body_of(response)["code"] == "DATA_CATALOG_QUERY_INVALID"
    assert "another asset also holds" in body_of(response)["message"]
    assert world.athena.started == []
    with as_user(world, NOT_THE_ASSET):  # a caller without access still gets the generic 403, not this answer
        assert world.run(a4(body))["statusCode"] == 403


NO_ROLES_OWNER = {"tokens": [USER_ID], "roles": [], "mfaEnabled": True}
FORGED_OWNER = {"tokens": [USER_ID], "roles": ["admin", ROLE], "mfaEnabled": True}


def launch_without_assignments(world, default_role, claims):
    """The owner holds no role rows; the real enforcer decides, with the configured default role or without."""
    world.claims = claims
    with patch.object(authz, "DEFAULT_ROLE_NAME", default_role), patch.object(
        authz.CasbinEnforcerService, "_read_role_from_table", return_value={"roleName": default_role}
    ):
        with as_user_no_roles(world):
            return world.run(a4())


def as_user_no_roles(world):
    manager = policies([ALLOW_ALL], [])

    class Context:
        def __enter__(self_inner):
            manager.__enter__()
            world.enforcer = RealTier2(authz.CasbinEnforcer(NO_ROLES_OWNER))
            return world

        def __exit__(self_inner, *exc):
            return manager.__exit__(*exc)

    return Context()


def test_an_owner_with_no_assignments_launches_through_the_configured_default_role(world):
    assert launch_without_assignments(world, ROLE, NO_ROLES_OWNER)["statusCode"] == 200


def test_an_owner_with_no_assignments_is_refused_when_no_default_role_is_configured(world):
    response = launch_without_assignments(world, "", NO_ROLES_OWNER)
    assert response["statusCode"] == 403 and world.athena.started == []


def test_a_forged_payload_role_adds_nothing_for_an_owner_with_no_assignments(world):
    response = launch_without_assignments(world, "", FORGED_OWNER)
    assert response["statusCode"] == 403 and world.athena.started == []
