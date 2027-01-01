# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog query job kind (``addon.assetDataCatalog.query``) on the core Jobs framework, driven through
the real ``JobService`` and store (moto). The query function is a fake Lambda client, so these tests pin the call
contract that ``dataCatalogQueryService._job_kind_call`` answers: the launch carries the caller's claims (never the
job row), the scope is asset or database, refusals keep their status and code, reconcile maps the query status onto
the job, and cancel stops it."""

import importlib.util
import io
import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

from common.jobs import states
from common.jobs.kinds import NO_EXTRA_CHECKS, JobContext
from common.jobs.registry import build_registry
from common.jobs.service import JobError, JobService, RECONCILE_MIN_AGE_SECONDS
from common.jobs.store import JobStore

kinds = sys.modules["handlers.addon.assetDataCatalog.dataCatalogQueryJobKind"]

pytestmark = pytest.mark.unit

NOW = 1_800_000_000
KIND = "addon.assetDataCatalog.query"
QUERY = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}], "limit": 10}
CLAIMS = {"tokens": ["alice"], "roles": ["r"], "mfaEnabled": False, "apiKeyId": "key-1"}


def _load_query_models():
    """``models`` is a mock in this harness; the params validator reads the real query parser."""
    name = "models.addon.assetDataCatalog"
    if name in sys.modules and getattr(sys.modules[name], "__file__", None):
        return
    source = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "models", "addon",
                          "assetDataCatalog.py")
    spec = importlib.util.spec_from_file_location(name, os.path.abspath(source))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)


class FakeEnforcer:
    def __init__(self, denied=(), denied_routes=()):
        self.denied = set(denied)
        self.denied_routes = set(denied_routes)
        self.checks = []

    def enforce(self, obj, act):
        self.checks.append((obj.get("object__type"), act))
        if obj.get("object__type") == "api" and obj.get("route__path") in self.denied_routes:
            return False
        return act not in self.denied

    def policy_has_object_type(self, name):
        return True


class FakeLambda:
    def __init__(self):
        self.calls = []
        self.answers = {"launch": lambda call: {"ok": {"queryId": call["jobId"], "status": "QUEUED", "warnings": []}},
                        "status": {"ok": {"queryId": "x", "status": "RUNNING", "mode": "rows",
                                          "scope": {"databaseId": "db1", "assetId": "a1", "assetCount": 1},
                                          "warnings": ["catalog:building"]}},
                        "cancel": {"ok": {"queryId": "x", "status": "CANCELLED"}}}

    def invoke(self, FunctionName, InvocationType, Payload):
        call = json.loads(Payload)["jobKindCall"]
        self.calls.append(call)
        answer = self.answers[call["op"]]
        answer = answer(call) if callable(answer) else answer
        return {"Payload": io.BytesIO(json.dumps(answer).encode())}


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def world(monkeypatch):
    _load_query_models()
    monkeypatch.setenv(kinds.FUNCTION_NAME_ENV, "catalog-query-fn")
    fake = FakeLambda()
    monkeypatch.setattr(kinds, "_launch_client", fake)
    monkeypatch.setattr(kinds, "_client", fake)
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
        registry = build_registry([], (kinds.ASSET_DATA_CATALOG_QUERY_JOB_KIND,), [], lambda feature: True)
        clock = Clock()
        fake.assets = {("db1", "a1"): {"databaseId": "db1", "assetId": "a1"}}
        fake.databases = {"db1": {"databaseId": "db1"}}
        fake.table = table
        kwargs = {"clock": clock, "asset_loader": lambda d, a: fake.assets.get((d, a))}
        import inspect
        if "database_loader" in inspect.signature(JobService).parameters:
            kwargs["database_loader"] = lambda d: fake.databases.get(d)
        fake.service = JobService(JobStore(table), lambda: registry, **kwargs)
        fake.clock = clock
        yield fake


def ctx(user="alice", claims=None, denied=(), denied_routes=()):
    return JobContext(user_id=user, enforcer=FakeEnforcer(denied, denied_routes),
                      claims=claims or dict(CLAIMS, tokens=[user]))


def create(world, params, user="alice"):
    return world.service.create_job(ctx(user), KIND, params)[0]


def _stale(world):
    world.clock.now += RECONCILE_MIN_AGE_SECONDS + 1


def test_the_kind_names_its_hooks_and_the_add_on_switch():
    kind = kinds.ASSET_DATA_CATALOG_QUERY_JOB_KIND
    assert kind.id == KIND and kind.feature == "ASSET_DATA_CATALOG_ADDON"
    assert kind.authorize is kinds._authorize and kind.authorize_read is NO_EXTRA_CHECKS
    assert kind.shared_view is False  # creator-bound, as the add-on's queries were
    assert kind.outputs is None and kind.output_url is None  # results stay on the add-on routes
    assert kind.cancellable and kind.max_open_per_user == 50


def test_an_asset_query_launches_with_the_callers_claims_and_the_job_id(world):
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    call = world.calls[-1]
    assert call["op"] == "launch" and call["jobId"] == job["jobId"] and call["ownerUserId"] == "alice"
    assert call["databaseId"] == "db1" and call["assetId"] == "a1" and call["query"] == QUERY
    # The claims as the authorizer passed them, narrowed roles and API key included; never the owner rebuilt.
    assert call["claims"]["tokens"] == ["alice"] and call["claims"]["apiKeyId"] == "key-1"
    assert call["claims"]["mfaEnabled"] is False
    stored = world.table.get_item(Key={"jobId": job["jobId"]})["Item"]
    assert "claims" not in json.dumps(stored, default=str) and "key-1" not in json.dumps(stored, default=str)
    assert stored["backendRef"] == {"type": "athenaQuery", "id": job["jobId"]}
    assert job["databaseId"] == "db1" and job["assetId"] == "a1"


def test_a_database_query_is_a_database_level_job(world):
    try:
        job = create(world, {"databaseId": "db1", "query": QUERY})
    except JobError as error:  # a framework without database scope would refuse here
        pytest.fail(f"database scope refused: {error.status_code} {error.message}")
    assert job["databaseId"] == "db1" and job["assetId"] is None
    assert "assetId" not in world.calls[-1] or world.calls[-1]["assetId"] is None


def test_the_stored_params_keep_the_scope_the_shape_and_the_typed_texts_not_the_filters(world):
    query = {**QUERY, "where": {"kind": "cmp", "ref": {"column": "file_name"}, "op": "eq", "literal": "needle-3f"}}
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": query})
    assert world.calls[-1]["query"] == query  # the launch gets the whole query
    stored = world.table.get_item(Key={"jobId": job["jobId"]})["Item"]
    # The literal text is kept under searchText (the key the log redaction writes as <redacted>), for the audit
    # search; the filter itself (its column, operator and structure) is not.
    assert "where" not in json.dumps(stored, default=str) and '"cmp"' not in json.dumps(stored, default=str)
    assert job["params"] == {"databaseId": "db1", "assetId": "a1", "query": {"table": "file_index", "limit": 10},
                             "searchText": {"literals": ["needle-3f"]}}


def test_the_create_and_cancel_audit_carry_the_typed_texts_as_the_start_record_did():
    job = {"jobId": "x"}
    params = {"databaseId": "db1", "query": {"table": "file_index", "mode": "rows"},
              "searchText": {"literals": ["needle-3f", "needle-9a"]}}
    detail = kinds.ASSET_DATA_CATALOG_QUERY_JOB_KIND.audit_detail(job, params)
    assert detail == {"table": "file_index", "mode": "rows", "searchText": {"literals": ["needle-3f", "needle-9a"]},
                      "searchTextFields": ["literals"], "searchTextLength": 18}
    assert kinds.ASSET_DATA_CATALOG_QUERY_JOB_KIND.audit_detail(job, {"query": {"table": "t"}}) == {"table": "t"}


def test_many_or_wide_texts_are_cut_to_fit_the_job_record_and_flagged():
    _load_query_models()
    literals = ["\u00e9" * 300 for _ in range(20)]  # escaped JSON takes six bytes a character
    where = {"kind": "in", "ref": {"column": "file_name"}, "literals": literals}
    stored = kinds._redact({"databaseId": "db1", "query": {**QUERY, "where": where}})
    assert stored["searchTextTruncated"] is True
    assert len(json.dumps(stored)) <= kinds.MAX_STORED_PARAMS_JSON_BYTES
    assert stored["searchText"]["literals"] and stored["searchText"]["literals"][0].startswith("\u00e9")


def test_the_kind_takes_a_query_as_large_as_the_old_start_body():
    assert kinds.ASSET_DATA_CATALOG_QUERY_JOB_KIND.max_params_bytes == 65536


def test_a_slot_or_budget_refusal_passes_its_retry_hint_on(world):
    world.answers["launch"] = {"refusal": {"statusCode": 429, "message": "Too many concurrent queries. Retry later.",
                                           "code": "DATA_CATALOG_CONCURRENCY_LIMIT", "retryAfterSeconds": 5}}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    assert raised.value.status_code == 429 and raised.value.retry_after_seconds == 5
    world.answers["launch"] = {"refusal": {"statusCode": 429, "message": "Hourly budget used.",
                                           "code": "DATA_CATALOG_BYTES_BUDGET_EXCEEDED", "retryAfterSeconds": 1234}}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    assert raised.value.retry_after_seconds == 900  # the framework's cut


@pytest.mark.parametrize("query", [{}, {"table": "Bad Name"}, {"table": "file_index", "limit": 0}])
def test_an_invalid_query_is_400_before_any_row_or_call(world, query):
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "assetId": "a1", "query": query})
    assert raised.value.status_code == 400 and world.calls == []


@pytest.mark.parametrize("status,code", [(429, "DATA_CATALOG_CONCURRENCY_LIMIT"),
                                         (429, "DATA_CATALOG_BYTES_BUDGET_EXCEEDED"),
                                         (400, "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"), (503, None)])
def test_a_refusal_keeps_its_status_and_code(world, status, code):
    world.answers["launch"] = {"refusal": {"statusCode": status, "message": "Refused",
                                           **({"code": code} if code else {})}}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    assert raised.value.status_code == status and raised.value.code == code


def test_a_tier2_refusal_in_the_function_names_nothing(world):
    world.answers["launch"] = {"refusal": {"statusCode": 403, "message": "Not Authorized"}}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "query": QUERY})
    assert raised.value.status_code == 404


def test_an_answer_with_no_reason_is_a_500(world):
    world.answers["launch"] = {"refusal": {"statusCode": 500, "message": "Internal Server Error"}}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    assert raised.value.status_code == 500


def test_a_read_reconciles_the_query_into_the_job(world):
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    _stale(world)
    world.answers["status"] = {"ok": {"queryId": job["jobId"], "status": "SUCCEEDED", "mode": "rows",
                                      "dataScannedInBytes": 42,
                                      "scope": {"databaseId": "db1", "assetId": "a1", "assetCount": 1},
                                      "warnings": ["catalog:building"]}}
    read = world.service.get_job(ctx(), job["jobId"])
    call = world.calls[-1]
    assert call == {"op": "status", "jobId": job["jobId"], "ownerUserId": "alice", "databaseId": "db1",
                    "assetId": "a1"}  # no claims on a reconcile
    assert read["state"] == states.SUCCEEDED and read["endedAt"]
    assert read["progress"] == {"mode": "rows", "assetCount": 1, "dataScannedInBytes": 42,
                                "warnings": ["catalog:building"]}


def test_a_failed_query_carries_its_code_and_a_runtime_cap_its_reason(world):
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    _stale(world)
    world.answers["status"] = {"ok": {"status": "FAILED", "code": "DATA_CATALOG_QUERY_FAILED", "mode": "rows",
                                      "scope": {"assetCount": 1}}}
    assert world.service.get_job(ctx(), job["jobId"])["stateReason"] == "DATA_CATALOG_QUERY_FAILED"
    other = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    _stale(world)
    world.answers["status"] = {"ok": {"status": "CANCELLED", "cancelReason": "runtime", "mode": "rows",
                                      "scope": {"assetCount": 1}}}
    assert world.service.get_job(ctx(), other["jobId"])["stateReason"] == "runtimeCap"


def test_a_query_record_that_is_gone_fails_the_job(world):
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    _stale(world)
    world.answers["status"] = {"refusal": {"statusCode": 404, "message": "Query not found"}}
    read = world.service.get_job(ctx(), job["jobId"])
    assert read["state"] == states.FAILED and read["stateReason"] == "queryRecordGone"


def test_cancel_stops_through_the_function_and_only_the_owner_may(world):
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    with pytest.raises(JobError) as raised:
        world.service.cancel_job(ctx("bob"), job["jobId"])
    assert raised.value.status_code == 404 and world.calls[-1]["op"] == "launch"
    cancelled = world.service.cancel_job(ctx(), job["jobId"])
    assert cancelled["state"] == states.CANCELLED and world.calls[-1]["op"] == "cancel"
    assert "claims" not in world.calls[-1]


def test_a_query_that_already_finished_is_not_cancellable(world):
    job = create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    world.answers["cancel"] = {"ok": {"queryId": job["jobId"], "status": "SUCCEEDED"}}
    with pytest.raises(JobError) as raised:
        world.service.cancel_job(ctx(), job["jobId"])
    assert raised.value.status_code == 409


def test_the_query_starts_on_its_two_add_on_create_routes():
    """The add-on path keeps the query literals under the one prefix the web ACL exemption covers."""
    lane = sys.modules["common.addonJobKinds"]
    routes = {route.route.path: route for route in lane.ADDON_JOB_CREATE_ROUTES}
    asset = routes["/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries"]
    database = routes["/addon/data-catalog/database/{databaseId}/queries"]
    assert set(routes) == {asset.route.path, database.route.path}
    assert asset.kind_id == database.kind_id == KIND
    assert all(tuple(route.route.methods) == ("POST",) for route in routes.values())
    assert asset.params({"databaseId": "db1", "assetId": "a1"}, QUERY) == {
        "databaseId": "db1", "assetId": "a1", "query": QUERY}
    assert database.params({"databaseId": "db1"}, QUERY) == {"databaseId": "db1", "query": QUERY}


ASSET_ROUTE = "/addon/data-catalog/database/db1/assets/a1/queries"
DATABASE_ROUTE = "/addon/data-catalog/database/db1/queries"


@pytest.mark.parametrize("params,route", [
    ({"databaseId": "db1", "assetId": "a1", "query": QUERY}, ASSET_ROUTE),
    ({"databaseId": "db1", "query": QUERY}, DATABASE_ROUTE),
])
def test_a_role_denied_the_add_on_query_route_cannot_start_the_query_through_jobs(world, params, route):
    """Wave 2 S-1: asset or database GET and the jobs routes are allowed, the add-on query route is denied."""
    with pytest.raises(JobError) as raised:
        world.service.create_job(ctx(denied_routes={route}), KIND, params)
    assert raised.value.status_code == 403 and raised.value.message == "Not Authorized"
    assert world.calls == [] and world.table.scan()["Items"] == []
    # The other scope's route is not the one checked.
    other = DATABASE_ROUTE if route == ASSET_ROUTE else ASSET_ROUTE
    job = world.service.create_job(ctx(denied_routes={other}), KIND, params)[0]
    assert job["state"] == states.QUEUED


def test_the_check_names_the_concrete_query_route():
    model = kinds.DataCatalogQueryJobParamsModel
    _load_query_models()
    asset = kinds._authorize(None, model(databaseId="db1", assetId="a1", query=QUERY))
    database = kinds._authorize(None, model(databaseId="db1", query=QUERY))
    assert asset == [({"object__type": "api", "route__path": ASSET_ROUTE}, "POST")]
    assert database == [({"object__type": "api", "route__path": DATABASE_ROUTE}, "POST")]


@pytest.mark.parametrize("params", [
    {"databaseId": "db1", "assetId": "a1", "query": QUERY},
    {"databaseId": "db1", "query": QUERY},
])
def test_another_user_in_the_same_database_sees_nothing_of_a_query_job(world, params):
    """Wave 2 S-3: bob has database and asset GET and the job grant, and still sees none of alice's queries."""
    job = create(world, params)
    items, _ = world.service.list_all_users(ctx("bob"), 25, None, "db1", params.get("assetId"))
    assert items == []
    for call in (world.service.get_job, world.service.cancel_job):
        with pytest.raises(JobError) as raised:
            call(ctx("bob"), job["jobId"])
        assert raised.value.status_code == 404
    with pytest.raises(JobError) as raised:
        world.service.output_url(ctx("bob"), job["jobId"], "o0")
    assert raised.value.status_code == 404
    assert [j["jobId"] for j in world.service.list_jobs(ctx(), 25, None)[0]] == [job["jobId"]]
    assert world.service.list_jobs(ctx("bob"), 25, None)[0] == []


def test_a_logical_table_querys_asset_counts_reach_the_jobs_progress(world):
    """#3181 through the job: the status op's union counts (counts, never asset ids) become the job's progress."""
    job = create(world, {"databaseId": "db1", "query": dict(QUERY, table="imu")})
    world.answers["status"] = {"ok": {"queryId": job["jobId"], "status": "RUNNING", "mode": "rows",
                                      "scope": {"databaseId": "db1", "assetId": None, "assetCount": 2},
                                      "warnings": [], "assetsIncluded": 2, "assetsReadable": 3,
                                      "assetsExcluded": {"outOfTimeRange": 1, "bad": "x"}}}
    _stale(world)
    progress = world.service.get_job(ctx(), job["jobId"])["progress"]
    assert progress["assetsIncluded"] == 2 and progress["assetsReadable"] == 3
    assert progress["assetsExcluded"] == {"outOfTimeRange": 1}
    world.answers["status"] = {"ok": {"queryId": job["jobId"], "status": "RUNNING", "mode": "rows",
                                      "scope": {"databaseId": "db1", "assetId": None, "assetCount": 2},
                                      "assetsIncluded": True, "assetsReadable": -1}}
    _stale(world)
    progress = world.service.get_job(ctx(), job["jobId"])["progress"]
    assert "assetsIncluded" not in progress and "assetsReadable" not in progress



@pytest.mark.parametrize("refusal,details", [
    ({"statusCode": 400, "code": "DATA_CATALOG_QUERY_INVALID", "reason": "tableNotJoinable",
      "message": "This table reads files in place and cannot be queried across assets. Query it from its asset."},
     {"reason": "tableNotJoinable"}),
    ({"statusCode": 400, "code": "DATA_CATALOG_SCOPE_TOO_LARGE", "maxAssetsPerSummary": 2, "assetsInScope": 3,
      "message": "A summary across assets reads at most 2 assets, and 3 readable assets hold this table."},
     {"maxAssetsPerSummary": 2, "assetsInScope": 3}),
])
def test_a_union_refusal_keeps_its_reason_and_numbers_as_the_job_refusals_details(world, refusal, details):
    """Core Jobs contract item 37: the union refusal's reason and summary numbers reach the caller as details."""
    world.answers["launch"] = {"refusal": refusal}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "query": dict(QUERY, table="imu")})
    assert raised.value.status_code == 400 and raised.value.code == refusal["code"]
    assert raised.value.details == details


def test_a_refusal_without_union_fields_has_no_details(world):
    world.answers["launch"] = {"refusal": {"statusCode": 429, "code": "DATA_CATALOG_CONCURRENCY_LIMIT",
                                           "message": "Too many queries", "retryAfterSeconds": 5}}
    with pytest.raises(JobError) as raised:
        create(world, {"databaseId": "db1", "assetId": "a1", "query": QUERY})
    assert raised.value.details is None and raised.value.retry_after_seconds == 5
