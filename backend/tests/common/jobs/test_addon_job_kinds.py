# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog ROS 2 job kinds on the core Jobs framework: the kinds and their params, and each hook's
call of the add-on's job function, driven through the real ``JobService`` and store (moto). The add-on function is
a fake Lambda client, so these tests pin the call contract (``dataCatalogRos2Jobs._internal`` answers it)."""

import io
import json

import boto3
import pytest
from moto import mock_aws

from common.jobs import states
from common.jobs.kinds import JobContext
from common.jobs.registry import build_registry
from common.jobs.service import JobError, JobService, RECONCILE_MIN_AGE_SECONDS
from common.jobs.store import JobStore
import sys  # noqa: E402

# Registered by path in conftest.py (the root harness mocks ``handlers``), so read from sys.modules.
kinds = sys.modules["handlers.addon.assetDataCatalog.dataCatalogJobKinds"]

pytestmark = pytest.mark.unit

NOW = 1_800_000_000
CAMERA = "addon.assetDataCatalog.ros2.camera"
CLAIMS = {"tokens": ["alice"], "roles": ["r"]}
PARAMS = {"databaseId": "db1", "assetId": "asset1", "relativeFileKey": "/bags/run.mcap"}


class FakeEnforcer:
    """Allows everything but the actions in ``denied`` and records every check."""

    def __init__(self, claims=CLAIMS, denied=(), denied_routes=()):
        self.claims_and_roles = claims
        self.denied = set(denied)
        self.denied_routes = set(denied_routes)
        self.checks = []

    def enforce(self, obj, act):
        self.checks.append((obj.get("object__type"), obj.get("assetId"), act))
        if obj.get("object__type") == "api" and obj.get("route__path") in self.denied_routes:
            return False
        return act not in self.denied

    def policy_has_object_type(self, name):
        return True


class FakeLambda:
    """The add-on function: records each call and answers from ``answers[op]`` (a dict or a callable)."""

    def __init__(self):
        self.calls = []
        self.answers = {"launch": {"backendRef": {"type": "batch", "id": "b-1"}},
                        "reconcile": {"state": "RUNNING", "progress": {"outputCount": 0, "outputBytes": 0}},
                        "cancel": {"outcome": "cancelled"}}
        self.function_error = False

    def invoke(self, FunctionName, InvocationType, Payload):
        call = json.loads(Payload)["jobKindCall"]
        self.calls.append((FunctionName, InvocationType, call))
        answer = self.answers[call["op"]]
        answer = answer(call) if callable(answer) else answer
        response = {"Payload": io.BytesIO(json.dumps(answer).encode())}
        if self.function_error:
            response["FunctionError"] = "Unhandled"
        return response

    def ops(self):
        return [call["op"] for _, _, call in self.calls]


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv(kinds.FUNCTION_NAME_ENV, "catalog-job-fn")
    fake = FakeLambda()
    monkeypatch.setattr(kinds, "_lambda_client", fake)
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
        registry = build_registry([], kinds.ASSET_DATA_CATALOG_JOB_KINDS, [], lambda feature: True)
        clock = Clock()
        fake.assets = {("db1", "asset1"): {"databaseId": "db1", "assetId": "asset1", "assetName": "a"}}
        fake.service = JobService(JobStore(table), lambda: registry, clock=clock,
                                  asset_loader=lambda d, a: fake.assets.get((d, a)))
        fake.clock = clock
        yield fake


def ctx(user="alice", claims=CLAIMS):
    return JobContext(user_id=user, enforcer=FakeEnforcer(claims))


def create(world, kind=CAMERA, params=None, user="alice"):
    return world.service.create_job(ctx(user, dict(CLAIMS, tokens=[user])), kind, params or dict(PARAMS))[0]


# --------------------------------------------------------------------------------------------------------------
# The kinds
# --------------------------------------------------------------------------------------------------------------

def test_three_kinds_one_per_compute_sub_switch():
    ids = {kind.id: kind.feature for kind in kinds.ASSET_DATA_CATALOG_JOB_KINDS}
    assert ids == {"addon.assetDataCatalog.ros2.camera": "ASSET_DATA_CATALOG_ROS2_CAMERA",
                   "addon.assetDataCatalog.ros2.pointCloud": "ASSET_DATA_CATALOG_ROS2_POINT_CLOUD",
                   "addon.assetDataCatalog.ros2.conversion": "ASSET_DATA_CATALOG_ROS2_CONVERSION"}
    for kind in kinds.ASSET_DATA_CATALOG_JOB_KINDS:
        assert kind.cancellable and kind.retention_days == 30 and kind.reconcile is not None


def test_each_kind_names_its_hooks_explicitly():
    from common.jobs.kinds import NO_EXTRA_CHECKS, PARAMS_NOT_SENSITIVE

    for kind in kinds.ASSET_DATA_CATALOG_JOB_KINDS:
        assert kind.authorize is kinds._authorize
        assert kind.authorize_read is NO_EXTRA_CHECKS  # the framework checks asset GET and the job grant
        assert kind.redact_params is PARAMS_NOT_SENSITIVE
        assert kind.outputs is kinds._outputs and kind.output_url is kinds._output_url
        assert kind.scope is kinds._scope and kind.reconcile_timeout_seconds == kinds.RECONCILE_TIMEOUT_SECONDS


def test_the_shipped_registry_offers_a_kind_only_while_its_switch_is_listed(monkeypatch):
    from common.jobs import registry as registry_module

    try:
        monkeypatch.delenv("ADDON_FEATURES_ENABLED", raising=False)
        registry_module.reset_registry_cache()
        assert not [k for k in registry_module.get_registry() if k.startswith(kinds.KIND_PREFIX)]
        monkeypatch.setenv("ADDON_FEATURES_ENABLED", "ASSET_DATA_CATALOG_ROS2_POINT_CLOUD")
        registry_module.reset_registry_cache()
        assert [k for k in registry_module.get_registry() if k.startswith(kinds.KIND_PREFIX)] == [
            "addon.assetDataCatalog.ros2.pointCloud"]
    finally:
        registry_module.reset_registry_cache()


def test_a_kind_whose_switch_is_off_is_not_offered():
    registry = build_registry([], kinds.ASSET_DATA_CATALOG_JOB_KINDS, [],
                              lambda feature: feature == "ASSET_DATA_CATALOG_ROS2_CONVERSION")
    assert list(registry) == ["addon.assetDataCatalog.ros2.conversion"]


def test_the_kinds_listing_carries_each_params_schema(world):
    listed = {k["kind"]: k for k in world.service.list_kinds(ctx())}
    assert set(listed) == set(kinds.KIND_IDS.values())
    assert set(listed[CAMERA]["paramsSchema"]["properties"]) == {
        "databaseId", "assetId", "relativeFileKey", "versionId", "caps", "params"}
    assert world.calls == []  # listing kinds calls nothing


@pytest.mark.parametrize("params", [
    dict(PARAMS, kind="camera"),
    dict(PARAMS, ownerUserId="bob"),
    dict(PARAMS, relativeFileKey="/bags/notes.txt"),
    dict(PARAMS, databaseId="d b"),
    dict(PARAMS, caps={"maxPointsPerCloud": 1}),
    dict(PARAMS, params={"topics": []}),
    {"assetId": "asset1", "relativeFileKey": "/bags/run.mcap"},
])
def test_invalid_params_are_400_before_any_call(world, params):
    with pytest.raises(JobError) as raised:
        create(world, params=params)
    assert raised.value.status_code == 400 and world.calls == []


def test_a_conversion_needs_its_operation(world):
    with pytest.raises(JobError) as raised:
        create(world, kind="addon.assetDataCatalog.ros2.conversion")
    assert raised.value.status_code == 400


# --------------------------------------------------------------------------------------------------------------
# Create: authorize, then launch
# --------------------------------------------------------------------------------------------------------------

def test_the_framework_checks_the_asset_before_any_call(world):
    world.assets.clear()
    with pytest.raises(JobError) as raised:
        create(world)
    assert raised.value.status_code == 403 and world.calls == []


def test_a_create_checks_asset_get_and_post_on_the_loaded_record_then_launches(world):
    enforcer = FakeEnforcer()
    job = world.service.create_job(JobContext(user_id="alice", enforcer=enforcer), CAMERA,
                                   dict(PARAMS, caps={"maxFramesPerRun": 5}))[0]
    # GET by the framework, POST by the kind, both on the asset record: no call for either.
    assert [c for c in enforcer.checks if c[0] == "asset"] == [("asset", "asset1", "GET"), ("asset", "asset1", "POST")]
    assert world.ops() == ["launch"]
    name, invocation, launch = world.calls[0]
    assert name == "catalog-job-fn" and invocation == "RequestResponse"
    # The framework's job id is the idempotency token the function keys its job on.
    assert launch["kind"] == "camera" and launch["jobId"] == job["jobId"] and launch["ownerUserId"] == "alice"
    assert launch["params"]["caps"] == {"maxFramesPerRun": 5} and launch["params"]["databaseId"] == "db1"
    assert job["kind"] == CAMERA and job["state"] == states.QUEUED
    assert (job["databaseId"], job["assetId"]) == ("db1", "asset1")
    assert "backendRef" not in job


def test_a_denied_asset_post_is_the_generic_403_and_launches_nothing(world):
    with pytest.raises(JobError) as raised:
        world.service.create_job(JobContext(user_id="alice", enforcer=FakeEnforcer(denied={"POST"})), CAMERA,
                                 dict(PARAMS))
    assert raised.value.status_code == 403 and world.calls == []
    assert world.service.list_jobs(ctx(), 25, None)[0] == []


def test_authorize_refuses_a_context_without_the_matching_asset_record():
    params = kinds.ROS2_JOB_PARAMS_MODELS["camera"].parse_obj(dict(PARAMS))
    for asset in (None, {"databaseId": "db1", "assetId": "other"}, {"databaseId": "db2", "assetId": "asset1"}):
        with pytest.raises(PermissionError):
            kinds._authorize(JobContext(user_id="alice", enforcer=FakeEnforcer(), asset=asset), params)


@pytest.mark.parametrize("status", [400, 404, 409, 429, 503])
def test_a_launch_refusal_keeps_its_status_and_message_and_the_row_is_hidden(world, status):
    world.answers["launch"] = {"status": status, "message": "File not found", "code": "ROS2_ACTIVE_JOB_LIMIT"}
    with pytest.raises(JobError) as raised:
        create(world)
    assert (raised.value.status_code, raised.value.message) == (status, "File not found")
    assert raised.value.code == "ROS2_ACTIVE_JOB_LIMIT"  # the code reaches the error body
    assert world.service.list_jobs(ctx(), 25, None)[0] == []


@pytest.mark.parametrize("answer", [{"status": 200, "message": "ok"}, {"status": 404}, {"message": "x"}, {}])
def test_a_launch_answer_that_is_neither_a_reference_nor_a_refusal_is_a_500(world, answer):
    world.answers["launch"] = answer
    with pytest.raises(JobError) as raised:
        create(world)
    assert raised.value.status_code == 500


def test_a_function_error_or_a_missing_function_name_is_a_500(world, monkeypatch):
    world.function_error = True
    with pytest.raises(JobError) as raised:
        create(world)
    assert raised.value.status_code == 500
    world.function_error = False
    monkeypatch.delenv(kinds.FUNCTION_NAME_ENV)
    with pytest.raises(JobError) as raised:
        create(world)
    assert raised.value.status_code == 500


# --------------------------------------------------------------------------------------------------------------
# Reconcile, cancel, shared view
# --------------------------------------------------------------------------------------------------------------

def _stale(world):
    world.clock.now += RECONCILE_MIN_AGE_SECONDS + 1


def test_a_read_reconciles_through_the_function_and_stores_the_framework_state(world):
    job = create(world)
    _stale(world)
    world.answers["reconcile"] = {"state": "SUCCEEDED", "stateReason": "capped",
                                  "progress": {"outputCount": 3, "outputBytes": 12}}
    read = world.service.get_job(ctx(), job["jobId"])
    assert world.calls[-1][2] == {"op": "reconcile", "jobId": job["jobId"], "databaseId": "db1",
                                  "assetId": "asset1"}
    assert read["state"] == "SUCCEEDED" and read["stateReason"] == "capped"
    assert read["progress"] == {"outputCount": 3, "outputBytes": 12} and read["endedAt"]


def test_a_reconcile_that_reports_the_same_state_only_touches_progress(world):
    job = create(world)
    _stale(world)
    world.answers["reconcile"] = {"state": "QUEUED", "progress": {"outputCount": 0, "outputBytes": 0}}
    read = world.service.get_job(ctx(), job["jobId"])
    assert read["state"] == "QUEUED" and read["progress"] == {"outputCount": 0, "outputBytes": 0}


def test_cancel_stops_through_the_function_and_only_the_owner_may(world):
    job = create(world)
    with pytest.raises(JobError) as raised:
        world.service.cancel_job(ctx("bob"), job["jobId"])
    assert raised.value.status_code == 404 and "cancel" not in world.ops()
    cancelled = world.service.cancel_job(ctx(), job["jobId"])
    assert cancelled["state"] == states.CANCELLED and world.calls[-1][2]["op"] == "cancel"


def test_a_job_the_function_cannot_cancel_is_409(world):
    job = create(world)
    world.answers["cancel"] = {"outcome": "not_cancellable"}
    with pytest.raises(JobError) as raised:
        world.service.cancel_job(ctx(), job["jobId"])
    assert raised.value.status_code == 409


def test_the_shared_view_makes_no_kind_call_and_shows_state_only(world):
    for _ in range(3):
        create(world)
    calls = len(world.calls)
    items, _ = world.service.list_all_users(ctx("bob", dict(CLAIMS, tokens=["bob"])), 25, None, "db1", "asset1")
    assert len(items) == 3 and all(item["params"] == {} and item["progress"] == {} for item in items)
    # No authorization call: the framework decides the shared view (asset GET and the job grant).
    assert [call["op"] for _, _, call in world.calls[calls:]] in ([], ["reconcile"] * 3)


def test_the_shared_view_of_an_asset_the_framework_cannot_load_is_403(world):
    create(world)
    world.assets.clear()
    with pytest.raises(JobError) as raised:
        world.service.list_all_users(ctx("bob", dict(CLAIMS, tokens=["bob"])), 25, None, "db1", "asset1")
    assert raised.value.status_code == 403


# --------------------------------------------------------------------------------------------------------------
# Outputs and output links
# --------------------------------------------------------------------------------------------------------------

LINK = {"url": "https://vams-assets.s3.amazonaws.com/a/.vams-catalog/ros2/x/cam/frame_0.png?X-Amz-Signature=s",
        "expiresInSeconds": 300}


def _ended(world, refs=None):
    job = create(world)
    _stale(world)
    world.answers["reconcile"] = {"state": "SUCCEEDED", "progress": {"outputCount": 2, "outputBytes": 6},
                                  "outputs": refs if refs is not None else [{"id": "o0", "bytes": 3},
                                                                           {"id": "o1", "bytes": 3}]}
    world.service.get_job(ctx(), job["jobId"])
    world.answers["outputUrl"] = dict(LINK)
    return job


def _reader(user="bob", denied=(), denied_routes=()):
    return JobContext(user_id=user, enforcer=FakeEnforcer(dict(CLAIMS, tokens=[user]), denied, denied_routes))


def test_an_ended_job_lists_its_output_references_to_every_reader(world):
    job = _ended(world)
    assert world.service.get_job(ctx(), job["jobId"])["outputs"] == [{"id": "o0", "bytes": 3},
                                                                      {"id": "o1", "bytes": 3}]
    items, _ = world.service.list_all_users(_reader(), 25, None, "db1", "asset1")
    assert items[0]["outputs"] == [{"id": "o0", "bytes": 3}, {"id": "o1", "bytes": 3}]


def test_the_listing_shows_ids_and_sizes_only_whatever_the_row_holds():
    job = {"outputs": [{"id": "o0", "bytes": 3, "key": "cam/secret-name.png"}, {"id": "../x"}, "o2",
                       {"id": "o3", "bytes": -1}]}
    assert kinds._outputs(job) == [{"id": "o0", "bytes": 3}, {"id": "o3", "bytes": 0}]


def test_the_owner_gets_a_link_through_the_function(world):
    job = _ended(world)
    link = world.service.output_url(ctx(), job["jobId"], "o1")
    assert link == {"jobId": job["jobId"], "outputId": "o1", **LINK}
    assert world.calls[-1][2] == {"op": "outputUrl", "jobId": job["jobId"], "databaseId": "db1",
                                  "assetId": "asset1", "outputId": "o1"}


def test_another_reader_needs_asset_put_for_a_link(world):
    job = _ended(world)
    reader = _reader(denied=("PUT",))
    with pytest.raises(JobError) as raised:
        world.service.output_url(reader, job["jobId"], "o0")
    assert raised.value.status_code == 404 and world.ops()[-1] != "outputUrl"
    assert ("asset", "asset1", "PUT") in reader.enforcer.checks
    link = world.service.output_url(_reader(), job["jobId"], "o0")
    assert link["url"] == LINK["url"]


@pytest.mark.parametrize("output_id", ["o01", "x", "o0.png"])
def test_a_malformed_output_id_makes_no_call(world, output_id):
    job = _ended(world)
    calls = len(world.calls)
    with pytest.raises(JobError) as raised:
        world.service.output_url(ctx(), job["jobId"], output_id)
    assert raised.value.status_code == 404 and len(world.calls) == calls


def test_an_output_the_function_does_not_find_is_404_and_a_refusal_keeps_its_message(world):
    job = _ended(world)
    world.answers["outputUrl"] = {}
    with pytest.raises(JobError) as raised:
        world.service.output_url(ctx(), job["jobId"], "o7")
    assert raised.value.status_code == 404
    world.answers["outputUrl"] = {"status": 400, "message": "Asset is quarantined and cannot be downloaded"}
    with pytest.raises(JobError) as raised:
        world.service.output_url(ctx(), job["jobId"], "o0")
    assert raised.value.status_code == 400 and raised.value.message == "Asset is quarantined and cannot be downloaded"


def test_a_role_denied_the_add_on_outputs_route_gets_no_core_link(world):
    """Wave 2 S-1: asset GET, asset PUT and the job grant are allowed, the job's add-on outputs route is denied:
    another user gets 404 and the creator 403, and the function is never asked for a link."""
    job = _ended(world)
    route = f"/addon/data-catalog/database/db1/assets/asset1/jobs/{job['jobId']}/outputs"
    assert kinds.outputs_route(job) == route
    calls = len(world.calls)
    with pytest.raises(JobError) as raised:
        world.service.output_url(_reader(denied_routes={route}), job["jobId"], "o0")
    assert raised.value.status_code == 404
    with pytest.raises(JobError) as raised:
        world.service.output_url(_reader("alice", denied_routes={route}), job["jobId"], "o0")
    assert raised.value.status_code == 403
    assert len(world.calls) == calls
    assert world.service.output_url(_reader(), job["jobId"], "o0")["url"] == LINK["url"]
