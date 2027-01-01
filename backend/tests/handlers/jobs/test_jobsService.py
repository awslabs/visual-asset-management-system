# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The jobs handler: Tier 1, literal routes before {jobId}, paging, status mapping and audit actions.

The service rules are tested in tests/common/jobs; here the handler is driven through its routes with
a real service over moto's DynamoDB and a test kind that exists only in this file."""

import json

import boto3
import pytest
from moto import mock_aws
from pydantic import BaseModel

from backend.backend.handlers.jobs import jobsService as svc
from common.jobs.kinds import CANCEL_CANCELLED, NO_EXTRA_CHECKS, PARAMS_NOT_SENSITIVE, JobKind, JobLaunchRejected
from common.jobs.service import JobService
from common.jobs.store import JobStore

pytestmark = pytest.mark.unit


class Params(BaseModel):
    databaseId: str
    assetId: str


class FakeEnforcer:
    allow_route = True
    allow_all = True

    def __init__(self, claims):
        self.claims = claims

    def enforceAPI(self, event):
        return FakeEnforcer.allow_route

    def enforce(self, obj, act):
        return FakeEnforcer.allow_all

    def policy_has_object_type(self, name):
        return True


KIND = JobKind(
    id="core.Test", version=1, display_name_key="jobs.test", params_model=Params,
    launch=lambda job, caller: {"backendRef": {"type": "internal", "id": "r"}},
    authorize=NO_EXTRA_CHECKS, authorize_read=NO_EXTRA_CHECKS, redact_params=PARAMS_NOT_SENSITIVE,
    cancel=lambda job: CANCEL_CANCELLED, scope=lambda p: (p.databaseId, p.assetId),
)


@pytest.fixture
def harness(monkeypatch):
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName="jobs", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"}
                                  for n in ("jobId", "ownerUserId", "scopeKey", "ownerOpenKey")],
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {"IndexName": "ByOwnerIndex", "Projection": {"ProjectionType": "ALL"},
                 "KeySchema": [{"AttributeName": "ownerUserId", "KeyType": "HASH"},
                               {"AttributeName": "jobId", "KeyType": "RANGE"}]},
                {"IndexName": "ByScopeIndex", "Projection": {"ProjectionType": "ALL"},
                 "KeySchema": [{"AttributeName": "scopeKey", "KeyType": "HASH"},
                               {"AttributeName": "jobId", "KeyType": "RANGE"}]},
                {"IndexName": "ByOwnerOpenIndex", "Projection": {"ProjectionType": "KEYS_ONLY"},
                 "KeySchema": [{"AttributeName": "ownerOpenKey", "KeyType": "HASH"},
                               {"AttributeName": "jobId", "KeyType": "RANGE"}]},
            ])
        table = boto3.resource("dynamodb", region_name="us-east-1").Table("jobs")
        registry = {KIND.id: KIND}
        FakeEnforcer.allow_route = FakeEnforcer.allow_all = True
        records = []
        monkeypatch.setattr(svc, "service", JobService(
            JobStore(table), lambda: registry,
            asset_loader=lambda d, a: {"databaseId": d, "assetId": a, "assetName": a},
            database_loader=lambda d: {"databaseId": d}))
        monkeypatch.setattr(svc, "request_to_claims", lambda event: {
            "tokens": [event["user"]], "roles": ["r"], "mfaEnabled": True})
        monkeypatch.setattr(svc, "CasbinEnforcer", FakeEnforcer)
        monkeypatch.setattr(svc, "bind_request", lambda e, c: None)
        monkeypatch.setattr(svc, "issue_token", lambda cursor, purpose="list": json.dumps(cursor))
        monkeypatch.setattr(svc, "read_optional_token",
                            lambda token, purpose="list": json.loads(token) if token else None)
        monkeypatch.setattr(svc, "log_action", lambda event, action=None, **kw: records.append(
            (action, kw)))
        yield records


def call(method, path, user="alice", body=None, query=None, path_params=None):
    event = {"user": user, "requestContext": {"http": {"method": method, "path": path}},
             "queryStringParameters": query, "pathParameters": path_params,
             "body": json.dumps(body) if body is not None else None}
    response = svc.lambda_handler.__wrapped__(event, None) if hasattr(
        svc.lambda_handler, "__wrapped__") else svc.lambda_handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def create(user="alice"):
    return call("POST", "/jobs", user, {"kind": "core.Test",
                                        "params": {"databaseId": "db1", "assetId": "a1"}})


def test_create_returns_202_and_records_the_action(harness):
    status, body = create()
    assert status == 202 and body["state"] == "QUEUED"
    action, kw = harness[-1]
    assert action == "jobCreate" and kw["jobId"] == body["jobId"] and kw["changes"]["kind"] == "core.Test"


def test_the_route_decides_before_anything_else(harness):
    FakeEnforcer.allow_route = False
    assert call("GET", "/jobs")[0] == 403
    assert call("POST", "/jobs", body={"kind": "core.Test", "params": {}})[0] == 403


def test_literal_routes_are_not_job_ids(harness):
    assert call("GET", "/jobs/kinds")[0] == 200
    status, body = call("GET", "/jobs/all-users", query={"databaseId": "db1", "assetId": "a1"})
    assert status == 200 and body == {"Items": []}
    assert call("GET", "/jobs/all-users")[0] == 400


def test_get_list_and_cancel_by_the_owner_only(harness):
    _, job = create()
    job_id = job["jobId"]
    assert call("GET", f"/jobs/{job_id}", path_params={"jobId": job_id})[0] == 200
    assert call("GET", f"/jobs/{job_id}", "bob", path_params={"jobId": job_id})[0] == 404
    assert call("POST", f"/jobs/{job_id}/cancel", "bob", path_params={"jobId": job_id})[0] == 404
    status, body = call("POST", f"/jobs/{job_id}/cancel", path_params={"jobId": job_id})
    assert status == 200 and body["state"] == "CANCELLED"
    assert call("POST", f"/jobs/{job_id}/cancel", path_params={"jobId": job_id})[0] == 409
    assert [i["jobId"] for i in call("GET", "/jobs")[1]["Items"]] == [job_id]
    assert call("GET", "/jobs", "bob")[1] == {"Items": []}


def test_paging_returns_a_token_and_the_next_page(harness):
    ids = [create()[1]["jobId"] for _ in range(3)]
    status, first = call("GET", "/jobs", query={"pageSize": "2"})
    assert status == 200 and len(first["Items"]) == 2 and first["NextToken"]
    _, second = call("GET", "/jobs", query={"pageSize": "2", "startingToken": first["NextToken"]})
    assert [i["jobId"] for i in first["Items"] + second["Items"]] == list(reversed(ids))
    assert "NextToken" not in second
    assert call("GET", "/jobs", query={"pageSize": "x"})[0] == 400


def test_a_deeply_nested_body_is_a_400_not_a_500(harness):
    deep = "[" * 100000 + "]" * 100000
    event = {"user": "alice", "requestContext": {"http": {"method": "POST", "path": "/jobs"}},
             "queryStringParameters": None, "pathParameters": None, "body": deep}
    response = svc.lambda_handler.__wrapped__(event, None) if hasattr(
        svc.lambda_handler, "__wrapped__") else svc.lambda_handler(event, None)
    assert response["statusCode"] == 400


def test_the_shared_view_checks_the_asset_first(harness):
    FakeEnforcer.allow_all = False
    status, _ = call("GET", "/jobs/all-users", query={"databaseId": "db1", "assetId": "a1"})
    assert status == 403


def test_bad_bodies_are_400_and_unknown_kinds_404(harness):
    assert call("POST", "/jobs", body=None)[0] == 400
    assert call("POST", "/jobs", body={"kind": "core.Nope", "params": {}})[0] == 404
    assert call("POST", "/jobs", body={"kind": "core.Test", "params": {"databaseId": "d"}})[0] == 400


def test_a_denied_kind_check_is_a_generic_403(harness):
    FakeEnforcer.allow_all = False
    kind_with_check = JobKind(**{**KIND.__dict__, "authorize": lambda c, p: [({"object__type": "pipeline"}, "GET")]})
    svc.service._registry = lambda: {kind_with_check.id: kind_with_check}
    status, body = create()
    assert status == 403


def test_a_refusal_code_is_returned_beside_the_message(harness):
    def refuse(job, caller):
        raise JobLaunchRejected("Too many active jobs", 409, code="ACTIVE_JOB_LIMIT")
    kind = JobKind(**{**KIND.__dict__, "launch": refuse})
    svc.service._registry = lambda: {kind.id: kind}
    status, body = create()
    assert status == 409
    assert body == {"message": "Too many active jobs", "code": "ACTIVE_JOB_LIMIT"}


def test_an_error_without_a_code_has_no_code_key(harness):
    status, body = call("POST", "/jobs", body={"kind": "core.Nope", "params": {}})
    assert status == 404 and "code" not in body


def test_the_output_link_route_answers_the_link_and_records_the_output(harness):
    def output_url(c, job, output_id):
        return {"url": "https://example.com/x", "expiresInSeconds": 300} if output_id == "archive" else None
    kind = JobKind(**{**KIND.__dict__, "outputs": lambda j: [{"id": "archive"}], "output_url": output_url})
    svc.service._registry = lambda: {kind.id: kind}
    _, job = create()
    job_id = job["jobId"]
    status, body = call("POST", f"/jobs/{job_id}/outputs/archive/url",
                        path_params={"jobId": job_id, "outputId": "archive"})
    assert status == 200 and body["url"] == "https://example.com/x" and body["expiresInSeconds"] == 300
    action, kw = harness[-1]
    assert action == "jobOutputUrl" and kw["jobId"] == job_id
    assert kw["details"] == {"outputId": "archive", "ownerUserId": "alice"}
    assert kw["database_id"] == "db1" and kw["asset_id"] == "a1"
    assert "url" not in json.dumps(kw)
    status, _ = call("POST", f"/jobs/{job_id}/outputs/other/url",
                     path_params={"jobId": job_id, "outputId": "other"})
    assert status == 404


def test_the_database_id_alone_lists_and_shares_database_jobs(harness):
    status, body = call("GET", "/jobs", query={"databaseId": "db1"})
    assert status == 200 and body == {"Items": []}
    status, body = call("GET", "/jobs/all-users", query={"databaseId": "db1"})
    assert status == 200 and body == {"Items": []}
    assert call("GET", "/jobs", query={"assetId": "a1"})[0] == 400
    assert call("GET", "/jobs", query={"databaseId": "a#b"})[0] == 400


@pytest.mark.parametrize("claims", [
    {"tokens": ["alice"], "roles": ["editor"], "mfaEnabled": False},
    {"tokens": ["alice"], "roles": ["reader"], "mfaEnabled": False, "apiKeyId": "key-9"},
], ids=["mfa-less", "api-key"])
def test_launch_gets_the_claims_the_authorizer_passed(harness, monkeypatch, claims):
    seen = {}

    def launch(job, caller):
        seen["caller"] = caller
        return {}
    kind = JobKind(**{**KIND.__dict__, "launch": launch})
    svc.service._registry = lambda: {kind.id: kind}
    monkeypatch.setattr(svc, "request_to_claims", lambda event: dict(claims))
    status, body = create()
    assert status == 202
    assert seen["caller"].claims_dict() == claims
    assert "key-9" not in json.dumps(body) and "roles" not in json.dumps(body)
    action, kw = harness[-1]
    assert action == "jobCreate" and "key-9" not in json.dumps(kw, default=str)


# ----- kind create routes (common/jobs/createRoutes.py) -----

def _create_route(monkeypatch):
    from common.apiRouteTypes import POST
    from common.apiRoutes import ApiRoute
    from common.jobs.createRoutes import JobCreateRoute

    route = ApiRoute("/addon/test/database/{databaseId}/things", (POST,), "addons")
    created = JobCreateRoute(route, "core.Test", lambda path_params, body: {"databaseId": path_params.get("databaseId"),
                                                                         "assetId": body.get("value")})
    monkeypatch.setattr(svc, "job_create_routes", lambda: (created,))
    return route


def test_a_kind_create_route_creates_like_post_jobs_and_records_job_create(harness, monkeypatch):
    _create_route(monkeypatch)
    status, body = call("POST", "/addon/test/database/db1/things", body={"value": "x"},
                        path_params={"databaseId": "db1"})
    assert status == 202 and body["kind"] == "core.Test" and body["state"] == "QUEUED"
    assert body["databaseId"] == "db1" and body["assetId"] == "x"
    action, kw = harness[-1]
    assert action == "jobCreate" and kw["jobId"] == body["jobId"] and kw["changes"]["kind"] == "core.Test"


def test_a_kind_create_route_runs_tier1_on_its_own_path_and_validates_the_params(harness, monkeypatch):
    _create_route(monkeypatch)
    FakeEnforcer.allow_route = False
    assert call("POST", "/addon/test/database/db1/things", body={"value": "x"},
                path_params={"databaseId": "db1"})[0] == 403
    FakeEnforcer.allow_route = True
    # The kind's params model refuses what the route builds from a bad body, before any row.
    assert call("POST", "/addon/test/database/db1/things", body={"other": "x"},
                path_params={"databaseId": "db1"})[0] == 400
    assert call("POST", "/addon/test/database/db1/things", body=None, path_params={"databaseId": "db1"})[0] == 400


def test_an_unknown_post_path_is_still_refused(harness, monkeypatch):
    _create_route(monkeypatch)
    assert call("POST", "/addon/test/elsewhere", body={"value": "x"})[0] == 400

def raw_create(params=None):
    event = {"user": "alice", "requestContext": {"http": {"method": "POST", "path": "/jobs"}},
             "queryStringParameters": None, "pathParameters": None,
             "body": json.dumps({"kind": "core.Test", "params": params or {"databaseId": "db1", "assetId": "a1"}})}
    return svc.lambda_handler.__wrapped__(event, None) if hasattr(
        svc.lambda_handler, "__wrapped__") else svc.lambda_handler(event, None)


@pytest.mark.parametrize("status", [429, 503])
def test_a_retry_hint_is_answered_in_the_body_and_the_header(harness, status):
    def refuse(job, caller):
        raise JobLaunchRejected("Busy", status, code="BUSY", retry_after_seconds=12.5)
    kind = JobKind(**{**KIND.__dict__, "launch": refuse})
    svc.service._registry = lambda: {kind.id: kind}
    response = raw_create()
    assert response["statusCode"] == status
    assert json.loads(response["body"]) == {"message": "Busy", "code": "BUSY", "retryAfterSeconds": 13}
    assert response["headers"]["Retry-After"] == "13"
    assert "Retry-After" in response["headers"]["Access-Control-Expose-Headers"]


def test_a_retry_hint_on_another_status_is_not_answered(harness):
    def refuse(job, caller):
        raise JobLaunchRejected("Conflict", 409, retry_after_seconds=30)
    kind = JobKind(**{**KIND.__dict__, "launch": refuse})
    svc.service._registry = lambda: {kind.id: kind}
    response = raw_create()
    assert response["statusCode"] == 409
    assert json.loads(response["body"]) == {"message": "Conflict"}
    assert "Retry-After" not in response["headers"]


def test_the_framework_cap_refusal_has_no_retry_hint(harness):
    kind = JobKind(**{**KIND.__dict__, "max_open_per_user": 1})
    svc.service._registry = lambda: {kind.id: kind}
    assert raw_create()["statusCode"] == 202
    response = raw_create()
    assert response["statusCode"] == 429 and "Retry-After" not in response["headers"]
    assert "retryAfterSeconds" not in json.loads(response["body"])


class BigParams(BaseModel):
    databaseId: str
    assetId: str
    terms: list = []


def test_a_kind_with_a_64_kb_cap_takes_a_large_body_through_the_handler(harness):
    kind = JobKind(**{**KIND.__dict__, "params_model": BigParams, "max_params_bytes": 65536})
    svc.service._registry = lambda: {kind.id: kind}
    params = {"databaseId": "db1", "assetId": "a1", "terms": ["t" * 100] * 400}
    assert raw_create(params)["statusCode"] == 202
    small = JobKind(**{**KIND.__dict__, "params_model": BigParams})
    svc.service._registry = lambda: {small.id: small}
    response = raw_create(params)
    assert response["statusCode"] == 400
    assert json.loads(response["body"])["message"] == "params must be an object of at most 8 KB"


def test_the_kind_audit_detail_is_in_the_create_and_cancel_records(harness):
    kind = JobKind(**{**KIND.__dict__,
                      "audit_detail": lambda job, params: {"literals": ["needle"], "assetId": params["assetId"]}})
    svc.service._registry = lambda: {kind.id: kind}
    status, job = create()
    assert status == 202
    action, kw = harness[-1]
    assert action == "jobCreate" and kw["details"] == {"literals": ["needle"], "assetId": "a1"}
    assert kw["changes"]["kind"] == "core.Test"
    job_id = job["jobId"]
    status, _ = call("POST", f"/jobs/{job_id}/cancel", path_params={"jobId": job_id})
    assert status == 200
    action, kw = harness[-1]
    assert action == "jobCancel" and kw["details"] == {"literals": ["needle"], "assetId": "a1"}
    assert kw["changes"] == {"cancelRequested": True}


def test_a_kind_without_audit_detail_writes_no_details(harness):
    status, job = create()
    action, kw = harness[-1]
    assert action == "jobCreate" and kw["details"] is None


def test_a_failing_audit_detail_does_not_fail_the_create(harness):
    def audit_detail(job, params):
        raise RuntimeError("boom")
    kind = JobKind(**{**KIND.__dict__, "audit_detail": audit_detail})
    svc.service._registry = lambda: {kind.id: kind}
    status, _ = create()
    assert status == 202
    action, kw = harness[-1]
    assert action == "jobCreate" and kw["details"] == {"kindDetailOmitted": "failed"}


@pytest.mark.parametrize("status", [400, 404, 409, 429, 503])
def test_refusal_details_are_answered_beside_the_message_and_code(harness, status):
    def refuse(job, caller):
        raise JobLaunchRejected("Query refused", status, code="QUERY_REFUSED",
                                details={"reason": "tableNotJoinable", "limit": 500})
    kind = JobKind(**{**KIND.__dict__, "launch": refuse})
    svc.service._registry = lambda: {kind.id: kind}
    response = raw_create()
    assert response["statusCode"] == status
    assert json.loads(response["body"]) == {"message": "Query refused", "code": "QUERY_REFUSED",
                                            "details": {"reason": "tableNotJoinable", "limit": 500}}


def test_a_refusal_with_bad_details_keeps_its_message_and_a_500_carries_none(harness):
    def refuse(job, caller):
        raise JobLaunchRejected("Query refused", 409, details={"reason": {"nested": True}})
    kind = JobKind(**{**KIND.__dict__, "launch": refuse})
    svc.service._registry = lambda: {kind.id: kind}
    assert json.loads(raw_create()["body"]) == {"message": "Query refused"}

    def refuse_500(job, caller):
        raise JobLaunchRejected("Query refused", 418, details={"reason": "x"})
    kind = JobKind(**{**KIND.__dict__, "launch": refuse_500})
    svc.service._registry = lambda: {kind.id: kind}
    response = raw_create()
    assert response["statusCode"] == 500 and "details" not in json.loads(response["body"])

