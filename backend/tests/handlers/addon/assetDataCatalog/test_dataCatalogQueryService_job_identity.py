# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A query job's launch, status and cancel take the identity from the job's own row in the jobs table, and the
owner's roles from the user roles table. The payload's ``claims`` (and its ``ownerUserId``) decide nothing: a forged
payload runs as the row's owner with that owner's roles only, and a call the row does not vouch for (no row, another
kind, another scope, another owner) is refused with the generic answer, naming nothing."""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryJobKind as job_kind
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

from .query_lifecycle_world import A, D, OTHER, ROWS_BODY, USER, make_world

pytestmark = pytest.mark.unit

JOB = "0" * 25 + "7"
FORBIDDEN = {"refusal": {"statusCode": 403, "message": "Not Authorized"}}
FORGED = {"tokens": [OTHER], "roles": ["admin", "everything"], "mfaEnabled": True, "username": OTHER,
          "externalAttributes": ["x"]}


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.asset()
        w.assign_roles(USER, "r", "reader", "mfa-only")
        seen = []

        def recorder(claims):
            seen.append(claims)
            return w.enforcer

        monkeypatch.setattr(svc, "CasbinEnforcer", recorder)
        monkeypatch.setattr(scope, "CasbinEnforcer", recorder)
        w.seen_claims = seen
        yield w


def call(**fields):
    base = {"op": "launch", "jobId": JOB, "ownerUserId": USER, "databaseId": D, "assetId": A, "query": ROWS_BODY,
            "claims": {"tokens": [USER], "roles": ["r"], "username": USER}}
    base.update(fields)
    return {"jobKindCall": base}


def test_the_kind_id_matches_the_job_kind():
    assert svc.QUERY_JOB_KIND == job_kind.KIND_ID


def test_a_forged_extra_role_is_dropped(world):
    world.job_row(JOB, USER, D, A)
    world.assign_roles(OTHER, "admin")
    forged = {"tokens": [USER], "roles": ["reader", "admin", "everything"], "username": USER}
    answer = svc.lambda_handler(call(claims=forged), None)
    assert "ok" in answer and answer["ok"]["queryId"] == JOB
    assert world.seen_claims, "the enforcer was never built"
    for claims in world.seen_claims:
        assert claims["tokens"] == [USER]
        assert claims["roles"] == ["reader"]
    assert world.query_row(JOB)["createdBy"] == USER


def test_an_api_key_session_keeps_the_narrowed_roles_of_its_key(world):
    world.job_row(JOB, USER, D, A)
    narrowed = {"tokens": [USER], "roles": ["reader"], "authMethod": "apiKey", "apiKeyId": "k1", "mfaEnabled": False}
    assert "ok" in svc.lambda_handler(call(claims=narrowed), None)
    for claims in world.seen_claims:
        assert claims["roles"] == ["reader"] and claims["authMethod"] == "apiKey" and claims["apiKeyId"] == "k1"


def test_an_mfa_session_keeps_its_mfa_gated_role_and_attributes(world):
    world.job_row(JOB, USER, D, A)
    session = {"tokens": [USER], "roles": ["reader", "mfa-only"], "mfaEnabled": True, "externalAttributes": ["a"]}
    assert "ok" in svc.lambda_handler(call(claims=session), None)
    for claims in world.seen_claims:
        assert sorted(claims["roles"]) == ["mfa-only", "reader"]
        assert claims["mfaEnabled"] is True and claims["externalAttributes"] == ["a"]


def test_roles_are_matched_in_any_order(world):
    world.job_row(JOB, USER, D, A)
    assert "ok" in svc.lambda_handler(call(claims={"tokens": [USER], "roles": ["mfa-only", "r", "reader"]}), None)


@pytest.mark.parametrize("roles", [["admin"], [], None])
def test_an_empty_intersection_is_passed_on_empty_not_refused(world, roles):
    """The enforcer decides from the owner's table roles (and its default role), so no payload role can grant."""
    world.job_row(JOB, USER, D, A)
    answer = svc.lambda_handler(call(claims={"tokens": [USER], "roles": roles}), None)
    assert "ok" in answer
    assert world.seen_claims and all(claims["roles"] == [] for claims in world.seen_claims)


def test_a_forged_role_for_an_owner_with_no_table_rows_reaches_the_enforcer_as_no_role(world):
    newcomer = "newcomer"
    world.job_row(JOB, newcomer, D, A)
    forged = {"tokens": [newcomer], "roles": ["admin", "reader"]}
    assert "ok" in svc.lambda_handler(call(ownerUserId=newcomer, claims=forged), None)
    assert world.seen_claims and all(claims["roles"] == [] for claims in world.seen_claims)


def test_payload_tokens_naming_another_user_than_the_row_owner_are_refused(world):
    world.job_row(JOB, USER, D, A)
    world.assign_roles(OTHER, "reader")
    forged = {"tokens": [OTHER], "roles": ["reader"]}
    assert svc.lambda_handler(call(claims=forged), None) == FORBIDDEN
    assert svc.lambda_handler(call(claims=None), None) == FORBIDDEN
    assert world.athena.started == [] and world.rows("QUERY#") == []


def test_a_payload_naming_another_owner_than_the_row_is_refused_and_takes_nothing(world):
    world.job_row(JOB, USER, D, A)
    assert svc.lambda_handler(call(ownerUserId=OTHER, claims=FORGED), None) == FORBIDDEN
    assert world.athena.started == [] and world.rows("QUERY#") == [] and world.rows("USERSLOT#") == []


def test_a_launch_of_a_job_with_no_row_is_refused(world):
    assert svc.lambda_handler(call(), None) == FORBIDDEN
    assert world.athena.started == [] and world.rows("QUERY#") == []


def test_a_launch_of_a_job_of_another_kind_is_refused(world):
    world.job_row(JOB, USER, D, A, kind="addon.assetDataCatalog.ros2.camera")
    assert svc.lambda_handler(call(), None) == FORBIDDEN
    assert world.athena.started == []


@pytest.mark.parametrize("fields", [{"assetId": "other-asset"}, {"assetId": None}, {"databaseId": "other-db"}])
def test_a_launch_whose_scope_differs_from_the_row_is_refused(world, fields):
    world.job_row(JOB, USER, D, A)
    assert svc.lambda_handler(call(**fields), None) == FORBIDDEN
    assert world.athena.started == [] and world.rows("QUERY#") == []


def test_a_launch_with_an_invalid_job_id_is_refused(world):
    assert svc.lambda_handler(call(jobId="not-a-job-id"), None) == FORBIDDEN


def test_a_normal_launch_still_works(world):
    world.job_row(JOB, USER, D, A)
    answer = svc.lambda_handler(call(), None)
    assert answer["ok"]["queryId"] == JOB and answer["ok"]["status"] == "QUEUED"


@pytest.mark.parametrize("op", ["status", "cancel"])
def test_status_and_cancel_need_the_job_row_and_its_owner(world, op):
    world.job_row(JOB, USER, D, A)
    assert "ok" in svc.lambda_handler(call(), None)
    asked = call(op=op)
    del asked["jobKindCall"]["query"]
    assert "ok" in svc.lambda_handler(asked, None)
    # the same call after the row is gone, or naming another owner, is the 404 of an unknown query
    forged = call(op=op, ownerUserId=OTHER)
    del forged["jobKindCall"]["query"]
    refusal = svc.lambda_handler(forged, None)["refusal"]
    assert refusal["statusCode"] == 404
    world.jobs.delete_item(Key={"jobId": JOB})
    assert svc.lambda_handler(asked, None)["refusal"]["statusCode"] == 404
