# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The core Jobs framework against moto's DynamoDB: registry lanes, state machine, store, and the
service rules (owner binding, deny by default, asset read by the framework, generic errors, cancel,
reconcile, cap, paging, add-on hiding). A test kind is registered only here; core ships none."""

import json
import time

import boto3
import pytest
from botocore.exceptions import ConnectTimeoutError, ConnectionClosedError, ReadTimeoutError, ResponseStreamingError
from moto import mock_aws
from typing import List

from pydantic import BaseModel, Extra, root_validator

from common.jobs import states
from common.jobs.kinds import (
    CANCEL_ACCEPTED, CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, NO_EXTRA_CHECKS, PARAMS_NOT_SENSITIVE,
    AUDIT_DETAIL_OMITTED_KEY, DEFAULT_MAX_PARAMS_BYTES, MAX_AUDIT_DETAIL_BYTES, MAX_AUDIT_DETAIL_KEYS,
    MAX_PARAMS_BYTES_CEILING, MAX_RETRY_AFTER_SECONDS, MIN_RETRY_AFTER_SECONDS,
    JobAccessDenied, JobActionRejected, LaunchContext, api_route_check, require_api_route,
    JobContext, JobKind, JobKindError, JobLaunchRejected, bounded_details, bounded_retry_after, validate_kind,
    MAX_REFUSAL_DETAILS_BYTES, MAX_REFUSAL_DETAIL_KEYS, MAX_REFUSAL_DETAIL_STRING,
)
from common.jobs.registry import switch_listed, build_registry, get_registry, reset_registry_cache
from common.jobs.service import (
    JobError, JobService, LAUNCH_SETTLE_SECONDS, RECONCILE_MAX_PER_LIST, RECONCILE_MIN_AGE_SECONDS,
    RECONCILE_TIME_BUDGET_SECONDS,
)
from common.jobs.store import (
    JobNotUpdated, JobStore, build_record, is_valid_job_id, is_valid_scope_id, new_job_id, scope_key,
)

pytestmark = pytest.mark.unit

NOW = 1_800_000_000
ASSET = {"databaseId": "db1", "assetId": "a1", "assetName": "a1", "assetType": ".glb", "tags": []}


class Params(BaseModel):
    databaseId: str
    assetId: str
    note: str = ""

    class Config:
        extra = Extra.forbid


class FakeEnforcer:
    def __init__(self, allow=None, has_job=True):
        self.allow = allow if allow is not None else (lambda obj, act: True)
        self.has_job = has_job
        self.calls = []

    def enforce(self, obj, act):
        self.calls.append((obj, act))
        return self.allow(obj, act)

    def policy_has_object_type(self, name):
        return self.has_job if name == "job" else True


def make_kind(kind_id="core.Test", **overrides):
    values = dict(
        id=kind_id, version=1, display_name_key="jobs.test", params_model=Params,
        launch=lambda job, caller: {"backendRef": {"type": "internal", "id": "run-1"}},
        authorize=lambda ctx, p: [({"object__type": "pipeline", "databaseId": p.databaseId}, "GET")],
        authorize_read=NO_EXTRA_CHECKS,
        redact_params=lambda p: {k: v for k, v in p.items() if k != "note"},
        cancel=lambda job: CANCEL_CANCELLED,
        scope=lambda p: (p.databaseId, p.assetId),
        feature=None,
    )
    values.update(overrides)
    return JobKind(**values)


@pytest.fixture
def table():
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
        yield boto3.resource("dynamodb", region_name="us-east-1").Table("jobs")


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def load_asset(database_id, asset_id):
    if (database_id, asset_id) == ("db1", "a1"):
        return dict(ASSET)
    return None


DATABASE = {"databaseId": "db1", "description": "d", "defaultBucketId": "b"}


def load_database(database_id):
    return dict(DATABASE) if database_id == "db1" else None


def make_service(table, kinds, clock=None, asset_loader=load_asset, monotonic=None,
                 database_loader=load_database):
    registry = {k.id: k for k in kinds}
    clock = clock or Clock()
    kwargs = {"monotonic": monotonic} if monotonic else {}
    return JobService(JobStore(table, clock), lambda: registry, clock=clock,
                      asset_loader=asset_loader, database_loader=database_loader, **kwargs)


def ctx(user="alice", enforcer=None):
    return JobContext(user_id=user, enforcer=enforcer or FakeEnforcer())


def create(service, user="alice", kind="core.Test", enforcer=None, **params):
    body = {"databaseId": "db1", "assetId": "a1", **params}
    return service.create_job(ctx(user, enforcer), kind, body)[0]


class TestRegistry:
    def test_the_shipped_lanes_are_valid_and_merge(self):
        # The lanes are read as they are; what they hold is not asserted, so the first kind does not
        # break this test.
        reset_registry_cache()
        registry = get_registry()
        assert all(kind_id == kind.id for kind_id, kind in registry.items())

    def test_lanes_merge_in_order(self):
        registry = build_registry([make_kind("core.A")], [make_kind("addon.B", feature="X")],
                                  [make_kind("custom.C")])
        assert list(registry) == ["core.A", "addon.B", "custom.C"]

    def test_a_repeated_id_fails_closed(self):
        with pytest.raises(JobKindError):
            build_registry([make_kind("core.A"), make_kind("core.A")])

    def test_a_kind_outside_its_lane_fails_closed(self):
        with pytest.raises(JobKindError):
            build_registry([], [], [make_kind("core.A")])

    def test_an_addon_kind_is_registered_only_while_its_switch_is_on(self):
        kind = make_kind("addon.Thing", feature="SWITCH")
        assert "addon.Thing" in build_registry([], [kind], [], lambda f: True)
        assert "addon.Thing" not in build_registry([], [kind], [], lambda f: False)

    @pytest.mark.parametrize("bad", ["Test", "core", "core..A", "other.A", "core.a b", "x" * 70])
    def test_malformed_ids_are_refused(self, bad):
        with pytest.raises(JobKindError):
            validate_kind(make_kind(bad))

    def test_an_addon_kind_must_name_a_switch_and_others_must_not(self):
        with pytest.raises(JobKindError):
            validate_kind(make_kind("addon.A", feature=None))
        with pytest.raises(JobKindError):
            validate_kind(make_kind("core.A", feature="SWITCH"))

    def test_limits_are_bounded(self):
        with pytest.raises(JobKindError):
            validate_kind(make_kind(retention_days=0))
        with pytest.raises(JobKindError):
            validate_kind(make_kind(max_open_per_user=500))
        with pytest.raises(JobKindError):
            validate_kind(make_kind(reconcile_timeout_seconds=60))

    @pytest.mark.parametrize("hook", ["authorize", "authorize_read", "redact_params"])
    def test_a_kind_cannot_leave_out_an_authorization_or_redaction_hook(self, hook):
        # No permissive default: the constructor needs every hook (a TypeError at import).
        values = dict(id="core.A", version=1, display_name_key="k", params_model=Params,
                      launch=lambda job, caller: {}, authorize=NO_EXTRA_CHECKS, authorize_read=NO_EXTRA_CHECKS,
                      redact_params=PARAMS_NOT_SENSITIVE)
        del values[hook]
        with pytest.raises(TypeError):
            JobKind(**values)
        values[hook] = None
        with pytest.raises(JobKindError):
            validate_kind(JobKind(**values))

    def test_the_explicit_markers_are_accepted(self):
        validate_kind(make_kind(authorize=NO_EXTRA_CHECKS, redact_params=PARAMS_NOT_SENSITIVE))


class TestAddonSwitchFailsClosed:
    """In a deployed Lambda the switches come from ADDON_FEATURES_ENABLED. Unset means none is on."""

    def test_unset_means_no_addon_kind(self, monkeypatch):
        monkeypatch.delenv("ADDON_FEATURES_ENABLED", raising=False)
        assert switch_listed("SWITCH") is False
        assert "addon.Thing" not in build_registry(
            [], [make_kind("addon.Thing", feature="SWITCH")], [], switch_listed)

    def test_set_without_the_switch_means_no_addon_kind(self, monkeypatch):
        monkeypatch.setenv("ADDON_FEATURES_ENABLED", "OTHER")
        assert switch_listed("SWITCH") is False

    def test_set_with_the_switch_registers_the_kind(self, monkeypatch):
        monkeypatch.setenv("ADDON_FEATURES_ENABLED", "OTHER,SWITCH")
        assert "addon.Thing" in build_registry(
            [], [make_kind("addon.Thing", feature="SWITCH")], [], switch_listed)

    def test_the_merged_registry_of_the_shipped_lanes_reads_the_variable(self, monkeypatch):
        import common.addonJobKinds as lane
        monkeypatch.setattr(lane, "ADDON_JOB_KINDS", (make_kind("addon.Thing", feature="SWITCH"),))
        monkeypatch.delenv("ADDON_FEATURES_ENABLED", raising=False)
        reset_registry_cache()
        try:
            assert "addon.Thing" not in get_registry()
            monkeypatch.setenv("ADDON_FEATURES_ENABLED", "SWITCH")
            reset_registry_cache()
            assert "addon.Thing" in get_registry()
        finally:
            monkeypatch.undo()
            reset_registry_cache()

    def test_a_create_of_an_addon_kind_that_is_off_is_the_same_404(self, table, monkeypatch):
        monkeypatch.delenv("ADDON_FEATURES_ENABLED", raising=False)
        registry = build_registry([], [make_kind("addon.Thing", feature="SWITCH")], [],
                                  switch_listed)
        service = JobService(JobStore(table), lambda: registry, asset_loader=load_asset)
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "addon.Thing", {"databaseId": "db1", "assetId": "a1"})
        assert (error.value.status_code, error.value.message) == (404, "Job kind not found")
        assert service.list_kinds(ctx()) == []


class TestStatesAndIds:
    def test_terminal_states_never_change(self):
        for terminal in states.TERMINAL_STATES:
            for new in states.ALL_STATES:
                assert not states.can_transition(terminal, new)

    def test_open_states_move_forward(self):
        assert states.can_transition(states.QUEUED, states.RUNNING)
        assert states.can_transition(states.RUNNING, states.RUNNING)
        assert not states.can_transition(states.RUNNING, states.QUEUED)

    def test_ids_are_sortable_and_valid(self):
        first, second = new_job_id(1000), new_job_id(2000)
        assert first < second and is_valid_job_id(first) and len(first) == 26
        assert not is_valid_job_id("../etc") and not is_valid_job_id(None)
        assert new_job_id(1000) != first

    def test_scope_ids_cannot_collide_on_the_joiner(self):
        assert not is_valid_scope_id("a#b") and not is_valid_scope_id("")
        assert not is_valid_scope_id("x" * 300) and not is_valid_scope_id("a\nb")
        assert is_valid_scope_id("asset-1")


class TestStore:
    def test_state_writes_are_conditional_and_terminal_is_final(self, table):
        store = JobStore(table)
        job = build_record(new_job_id(), "core.Test", 1, "alice", states.RUNNING, {}, "db1", "a1",
                           now=NOW)
        store.create(job)
        with pytest.raises(Exception):
            store.create(job)  # same id twice
        store.update(job["jobId"], states.OPEN_STATES, {"state": states.SUCCEEDED})
        with pytest.raises(JobNotUpdated):
            store.update(job["jobId"], states.OPEN_STATES, {"state": states.FAILED})
        assert store.get(job["jobId"])["state"] == states.SUCCEEDED

    def test_a_stale_version_or_snapshot_state_does_not_write(self, table):
        store = JobStore(table)
        job = build_record(new_job_id(), "core.Test", 1, "alice", states.QUEUED, {}, None, None, now=NOW)
        store.create(job)
        first = store.update(job["jobId"], {states.QUEUED}, {"state": states.RUNNING}, expected_version=1)
        assert first["version"] == 2
        with pytest.raises(JobNotUpdated):
            store.update(job["jobId"], {states.QUEUED}, {"progress": {"x": 1}}, expected_version=1)
        with pytest.raises(JobNotUpdated):  # the snapshot said QUEUED, the row is RUNNING
            store.update(job["jobId"], {states.QUEUED}, {"progress": {"x": 1}}, expected_version=2)
        assert "progress" not in store.get(job["jobId"])

    def test_the_open_index_holds_only_open_jobs_and_counts_exactly(self, table):
        store = JobStore(table)
        ids = []
        for i in range(3):
            job = build_record(new_job_id(NOW * 1000 + i), "core.Test", 1, "alice", states.QUEUED, {},
                               None, None, now=NOW)
            store.create(job)
            ids.append(job["jobId"])
        assert sorted(store.open_job_ids("alice", "core.Test", 10)) == sorted(ids)
        assert store.open_job_ids("alice", "core.Other", 10) == []
        assert store.open_job_ids("bob", "core.Test", 10) == []
        assert len(store.open_job_ids("alice", "core.Test", 2)) == 2
        store.update(ids[0], states.OPEN_STATES, {"state": states.SUCCEEDED})
        assert sorted(store.open_job_ids("alice", "core.Test", 10)) == sorted(ids[1:])
        assert "ownerOpenKey" not in store.get(ids[0])

    def test_listing_is_newest_first_and_pages(self, table):
        store = JobStore(table)
        ids = []
        for i in range(5):
            job = build_record(new_job_id(NOW * 1000 + i), "core.Test", 1, "alice", states.QUEUED,
                               {}, "db1", f"a{i}", now=NOW)
            store.create(job)
            ids.append(job["jobId"])
        store.create(build_record(new_job_id(NOW * 1000 + 9), "core.Test", 1, "bob", states.QUEUED,
                                  {}, "db1", "a1", now=NOW))
        page1, key = store.list_by_owner("alice", 2)
        page2, key2 = store.list_by_owner("alice", 2, key)
        page3, key3 = store.list_by_owner("alice", 2, key2)
        assert [j["jobId"] for j in page1 + page2 + page3] == list(reversed(ids))
        assert key3 is None
        scope_items, _ = store.list_by_scope(scope_key("db1", "a1"), 10)
        assert {j["ownerUserId"] for j in scope_items} == {"alice", "bob"}

    def test_a_filter_still_fills_a_page(self, table):
        store = JobStore(table)
        for i in range(6):
            kind = "core.Odd" if i % 2 else "core.Test"
            store.create(build_record(new_job_id(NOW * 1000 + i), kind, 1, "alice", states.QUEUED,
                                      {}, None, None, now=NOW))
        items, _ = store.list_by_owner("alice", 3, kind="core.Odd")
        assert len(items) == 3 and {j["kind"] for j in items} == {"core.Odd"}

    def test_an_expired_row_reads_as_gone_in_get_and_in_a_list(self, table):
        store = JobStore(table, Clock(NOW + 100))
        live = build_record(new_job_id(), "core.Test", 1, "alice", states.QUEUED, {}, None, None, now=NOW)
        dead = build_record(new_job_id(), "core.Test", 1, "alice", states.QUEUED, {}, None, None, now=NOW)
        dead["expiresAt"] = NOW + 50  # past its TTL, not yet deleted by DynamoDB
        store.create(live)
        store.create(dead)
        assert store.get(dead["jobId"]) is None
        assert [j["jobId"] for j in store.list_by_owner("alice", 10)[0]] == [live["jobId"]]
        assert [j["jobId"] for j in store.list_by_scope("none", 10)[0]] == []


class TestCreate:
    def test_a_job_is_created_for_the_caller_only(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        stored = JobStore(table).get(job["jobId"])
        assert stored["ownerUserId"] == "alice" and stored["state"] == states.QUEUED
        assert stored["backendRef"]["id"] == "run-1"
        assert "backendRef" not in job
        assert job["params"] == {"databaseId": "db1", "assetId": "a1"}  # redacted copy
        assert job["capabilities"]["canCancel"] is True

    def test_an_owner_in_the_params_is_refused(self, table):
        service = make_service(table, [make_kind()])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "d", "assetId": "a",
                                                    "ownerUserId": "bob"})
        assert error.value.status_code == 400
        # The unknown key the caller sent is not echoed back.
        assert "ownerUserId" not in error.value.message and "unknown field" in error.value.message

    @pytest.mark.parametrize("kind", [None, 5, "core.Nope", "addon.Hidden"])
    def test_an_unknown_kind_is_the_same_404(self, table, kind):
        service = make_service(table, [make_kind()])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), kind, {})
        assert (error.value.status_code, error.value.message) == (404, "Job kind not found")

    def test_a_kind_not_visible_to_the_caller_is_a_404(self, table):
        service = make_service(table, [make_kind(visible=lambda c: False)])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "d", "assetId": "a"})
        assert error.value.status_code == 404

    def test_params_must_be_a_small_object(self, table):
        service = make_service(table, [make_kind()])
        deep = cur = {}
        for _ in range(5000):
            cur["a"] = {}
            cur = cur["a"]
        for bad in ("text", ["a"], {"databaseId": "d", "assetId": "a", "note": "x" * 9000}, deep):
            with pytest.raises(JobError) as error:
                service.create_job(ctx(), "core.Test", bad)
            assert error.value.status_code == 400

    def test_the_kind_authorization_decides_and_denies_generically(self, table):
        service = make_service(table, [make_kind()])
        deny = FakeEnforcer(allow=lambda obj, act: obj.get("object__type") != "pipeline")
        with pytest.raises(JobError) as error:
            create(service, enforcer=deny)
        assert (error.value.status_code, error.value.message) == (403, "Not Authorized")
        assert JobStore(table).list_by_owner("alice", 10)[0] == []

    def test_a_failing_authorize_hook_denies(self, table):
        def boom(c, p):
            raise RuntimeError("x")
        service = make_service(table, [make_kind(authorize=boom)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 403

    def test_the_framework_checks_the_asset_even_when_the_kind_adds_no_check(self, table):
        service = make_service(table, [make_kind(authorize=NO_EXTRA_CHECKS)])
        deny_asset = FakeEnforcer(allow=lambda obj, act: obj.get("object__type") != "asset")
        with pytest.raises(JobError) as error:
            create(service, enforcer=deny_asset)
        assert (error.value.status_code, error.value.message) == (403, "Not Authorized")
        assert JobStore(table).list_by_owner("alice", 10)[0] == []
        # The check is GET on the live asset record.
        seen = FakeEnforcer()
        create(service, enforcer=seen)
        assert any(o["object__type"] == "asset" and o["assetName"] == "a1" and a == "GET"
                   for o, a in seen.calls)

    def test_an_unknown_or_archived_asset_and_a_missing_loader_are_the_same_403(self, table):
        service = make_service(table, [make_kind(authorize=NO_EXTRA_CHECKS)])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "gone"})
        assert error.value.status_code == 403
        service = make_service(table, [make_kind(authorize=NO_EXTRA_CHECKS)], asset_loader=None)
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 403

    def test_a_kind_without_an_asset_is_not_asset_checked(self, table):
        kind = make_kind(scope=lambda p: (None, None))
        service = make_service(table, [kind], asset_loader=None)
        job = create(service)
        assert job["assetId"] is None

    @pytest.mark.parametrize("asset_id", ["a#b", "", "x" * 300])
    def test_a_scope_with_a_bad_id_is_a_400(self, table, asset_id):
        service = make_service(table, [make_kind()])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": asset_id})
        assert error.value.status_code == 400

    def test_a_failing_launch_is_a_generic_500(self, table):
        def boom(job, caller):
            raise RuntimeError("secret detail")
        service = make_service(table, [make_kind(launch=boom)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 500 and "secret" not in error.value.message
        [row] = JobStore(table).list_by_owner("alice", 10)[0]
        assert row["state"] == states.FAILED and row["stateReason"] == "launchFailed"
        assert "ownerOpenKey" not in row


class TestLaunchOutcomeUnknown:
    @pytest.mark.parametrize("error", [
        ReadTimeoutError(endpoint_url="http://x"), ConnectTimeoutError(endpoint_url="http://x"),
        ResponseStreamingError(error="cut"), ConnectionClosedError(endpoint_url="http://x")])
    def test_a_client_side_timeout_leaves_the_row_queued_for_the_reconcile_to_decide(self, table, error):
        def launch(job, caller):
            raise error
        service = make_service(table, [make_kind(launch=launch)])
        job = create(service)
        assert job["state"] == states.QUEUED
        [row] = JobStore(table).list_by_owner("alice", 10)[0]
        assert row["state"] == states.QUEUED and "stateReason" not in row and "backendRef" not in row
        assert row.get("ownerOpenKey")

    def test_a_definite_failure_still_ends_the_row_failed(self, table):
        def launch(job, caller):
            raise ValueError("bad")
        service = make_service(table, [make_kind(launch=launch)])
        with pytest.raises(JobError):
            create(service)
        [row] = JobStore(table).list_by_owner("alice", 10)[0]
        assert row["state"] == states.FAILED and row["stateReason"] == "launchFailed"


class TestRowFirstAndIdempotency:
    def test_the_row_exists_before_the_backend_is_called_and_the_job_id_is_the_token(self, table):
        seen = {}

        def launch(job, caller):
            row = JobStore(table).get(job["jobId"])
            seen.update(row=row, token=job["idempotencyToken"], jobId=job["jobId"])
            return {"backendRef": {"type": "internal", "id": "r"}}
        service = make_service(table, [make_kind(launch=launch)])
        job = create(service)
        assert seen["row"]["state"] == states.QUEUED and seen["row"]["ownerUserId"] == "alice"
        assert seen["token"] == seen["jobId"] == job["jobId"]

    def test_a_failed_row_write_starts_no_backend_run(self, table, monkeypatch):
        calls = []
        service = make_service(table, [make_kind(launch=lambda job, caller: calls.append(1) or {})])

        def fail(item):
            raise RuntimeError("throttled")
        monkeypatch.setattr(service.store, "create", fail)
        with pytest.raises(RuntimeError):
            create(service)
        assert calls == []

    def test_a_rejected_launch_ends_the_row_hidden_and_returns_the_status(self, table):
        def full(job, caller):
            raise JobLaunchRejected("Queue is full", 429)
        service = make_service(table, [make_kind(launch=full)])
        with pytest.raises(JobError) as error:
            create(service)
        assert (error.value.status_code, error.value.message) == (429, "Queue is full")
        [row] = table.scan()["Items"]
        assert row["state"] == states.FAILED and row["stateReason"] == "launchRejected"
        assert row["expiresAt"] <= NOW + 24 * 3600
        # Round 18 D-A: the hidden row leaves the listing indexes; the owner is kept under another name.
        assert "ownerUserId" not in row and "scopeKey" not in row and "ownerOpenKey" not in row
        assert row["refusedOwnerUserId"] == "alice"
        assert JobStore(table).list_by_owner("alice", 10)[0] == []
        assert JobStore(table).list_by_scope("db1#a1", 10)[0] == []
        assert service.list_jobs(ctx(), 10, None)[0] == []
        with pytest.raises(JobError) as gone:
            service.get_job(ctx(), row["jobId"])
        assert gone.value.status_code == 404
        # It does not count against the cap.
        assert JobStore(table).open_job_ids("alice", "core.Test", 10) == []



class TestListsAfterABurstOfRefusals:
    """Round 18 D-A: refused creates (429 at a cap) must not leave empty pages with a next-page token. Their rows
    leave the listing indexes, and a list reads on until the page is full or the index is exhausted."""

    def _burst(self, table, visible=3, refused=60):
        clock = Clock()
        service = make_service(table, [make_kind(max_open_per_user=50)], clock=clock)
        ids = []
        for _ in range(visible):
            ids.append(create(service)["jobId"])
            clock.now += 1
        refusing = make_service(table, [make_kind(max_open_per_user=50, launch=self._refuse)], clock=clock)
        for _ in range(refused):
            with pytest.raises(JobError):
                create(refusing)
            clock.now += 1
        return service, ids

    @staticmethod
    def _refuse(job, caller):
        raise JobLaunchRejected("Queue is full", 429)

    def _pages(self, fetch):
        sizes, items, token = [], [], None
        while True:
            page, token = fetch(token)
            sizes.append(len(page))
            items.extend(page)
            if not token:
                return sizes, items

    def test_my_jobs_fill_their_pages(self, table):
        service, ids = self._burst(table)
        sizes, items = self._pages(lambda start: service.list_jobs(ctx(), 2, start))
        assert [j["jobId"] for j in items] == list(reversed(ids))
        assert sizes[0] == 2 and 0 not in sizes[:-1]

    def test_the_shared_view_fills_its_pages(self, table):
        service, ids = self._burst(table)
        sizes, items = self._pages(lambda start: service.list_all_users(ctx("bob"), 2, start, "db1", "a1"))
        assert [j["jobId"] for j in items] == list(reversed(ids))
        assert sizes[0] == 2 and 0 not in sizes[:-1]

    def test_rows_refused_before_the_fix_are_skipped_in_the_read(self, table):
        # A row ended before this change still carries its index keys: the read filter skips it and the page
        # still fills from the rows behind it.
        service, ids = self._burst(table, visible=3, refused=0)
        for n in range(60):
            record = build_record(new_job_id(), "core.Test", 1, "alice", states.FAILED,
                                  {"databaseId": "db1", "assetId": "a1"}, "db1", "a1", now=NOW + 100 + n)
            record["stateReason"] = "launchRejected"
            table.put_item(Item=record)
        page, token = service.list_jobs(ctx(), 2, None)
        assert [j["jobId"] for j in page] == list(reversed(ids))[:2] and token

    def test_rows_the_reader_may_not_see_do_not_count_toward_the_page(self, table):
        service, ids = self._burst(table, visible=4, refused=0)
        hidden = set(ids[2:])  # the two newest
        enforcer = FakeEnforcer(allow=lambda obj, act: not (obj.get("object__type") == "job"
                                                            and obj.get("jobId") in hidden))
        page, _ = service.list_all_users(ctx("bob", enforcer), 2, None, "db1", "a1")
        assert [j["jobId"] for j in page] == list(reversed(ids[:2]))


class OperationParams(BaseModel):
    operation: str
    mergeWith: list = None

    class Config:
        extra = Extra.forbid


class Step(BaseModel):
    column: str
    value: str = ""

    class Config:
        extra = Extra.forbid


class NestedParams(BaseModel):
    """Like the ROS 2 conversion kind: params checked by a root validator, and a list of nested models."""
    databaseId: str
    assetId: str
    params: dict = None
    steps: List[Step] = []

    class Config:
        extra = Extra.forbid

    @root_validator(skip_on_failure=True)
    def _conversion(cls, values):
        params = values.get("params")
        if params is None:
            raise ValueError("a conversion needs params.operation")
        values["params"] = OperationParams.parse_obj(params).dict()
        return values


class TestValidationMessages:
    """Round 18 D-E: a missing required field is named, also when a root validator or a nested model reports it,
    and a key the caller sent is never echoed."""

    def _message(self, table, body):
        service = make_service(table, [make_kind(params_model=NestedParams)])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1", **body})
        assert error.value.status_code == 400
        return error.value.message

    def test_a_missing_nested_field_is_named(self, table):
        assert self._message(table, {"params": {}}) == "Invalid params: operation: required"

    def test_a_root_validator_text_naming_a_declared_field_is_reported_as_required(self, table):
        assert self._message(table, {}) == "Invalid params: params.operation: required"

    def test_a_missing_field_in_a_nested_list_is_named_by_its_path(self, table):
        assert self._message(table, {"params": {"operation": "convert"}, "steps": [{"value": "x"}]}) == \
            "Invalid params: steps[0].column: required"

    def test_a_key_the_caller_sent_is_never_echoed(self, table):
        message = self._message(table, {"params": {"operation": "convert", "secretKeyXyz": 1}})
        assert "secretKeyXyz" not in message and message == "Invalid params: unknown field"
        message = self._message(table, {"params": {"operation": "convert"}, "steps": [{"column": "c", "zzTopSecret": 1}]})
        assert "zzTopSecret" not in message and message == "Invalid params: unknown field"
        assert self._message(table, {"params": {"operation": "c"}, "extraKeyAbc": 1}) == "Invalid params: unknown field"

    def test_a_root_validator_text_without_a_declared_field_is_just_invalid(self, table):
        class Strict(NestedParams):
            @root_validator(skip_on_failure=True)
            def _other(cls, values):
                raise ValueError("Mallory needs zebra")
        service = make_service(table, [make_kind(params_model=Strict)])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1",
                                                    "params": {"operation": "c"}})
        assert error.value.message == "Invalid params: invalid"

class TestLaunchRefusals:
    @pytest.mark.parametrize("status", [400, 404, 409, 429, 503])
    def test_a_refusal_answers_with_its_status_message_and_code(self, table, status):
        def refuse(job, caller):
            raise JobLaunchRejected("Kind not enabled", status, code="KIND_NOT_ENABLED")
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        assert (error.value.status_code, error.value.message, error.value.code) == (
            status, "Kind not enabled", "KIND_NOT_ENABLED")

    @pytest.mark.parametrize("status", [200, 201, 302, 401, 403, 500, 418])
    def test_a_refusal_with_any_other_status_is_a_generic_500(self, table, status):
        def refuse(job, caller):
            raise JobLaunchRejected("nope", status)
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        assert (error.value.status_code, error.value.message, error.value.code) == (
            500, "Internal Server Error", None)

    @pytest.mark.parametrize("code", ["lower", "A", "HAS SPACE", "X" * 80, 7])
    def test_a_malformed_code_is_dropped(self, table, code):
        def refuse(job, caller):
            raise JobLaunchRejected("Queue is full", 429, code=code)
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.code is None and error.value.status_code == 429


class TestTheAssetOnTheContext:
    def test_the_kind_checks_receive_the_asset_the_framework_loaded(self, table):
        seen = {}

        def authorize(c, p):
            seen["create"] = c.asset
            return [({**c.asset, "object__type": "asset"}, "POST")]

        def authorize_read(c, job):
            seen["read"] = c.asset
            return []
        service = make_service(table, [make_kind(authorize=authorize, authorize_read=authorize_read)])
        enforcer = FakeEnforcer()
        create(service, enforcer=enforcer)
        assert seen["create"]["assetName"] == "a1"
        assert ({**ASSET, "object__type": "asset"}, "POST") in enforcer.calls
        service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db1", "a1")
        assert seen["read"]["assetName"] == "a1"

    def test_a_job_without_an_asset_has_none_on_the_context(self, table):
        seen = {}

        def authorize(c, p):
            seen["asset"] = c.asset
            return []
        service = make_service(table, [make_kind(authorize=authorize, scope=lambda p: (None, None))],
                               asset_loader=None)
        create(service)
        assert seen["asset"] is None


def link_kind(**overrides):
    calls = []

    def outputs(job):
        return [{"id": "archive", "name": "a1.zip", "size": 10}] if job.get("state") == states.SUCCEEDED else []

    def output_url(c, job, output_id):
        calls.append((c.user_id, c.asset, output_id))
        if output_id != "archive":
            return None
        return {"url": "https://example.com/a1.zip?sig=x", "expiresInSeconds": 600}
    values = dict(outputs=outputs, output_url=output_url)
    values.update(overrides)
    return make_kind(**values), calls


def finish(table, job_id):
    JobStore(table).update(job_id, states.OPEN_STATES, {"state": states.SUCCEEDED})


class TestOutputLinks:
    def test_outputs_and_output_url_go_together(self):
        with pytest.raises(JobKindError):
            validate_kind(make_kind(outputs=lambda j: []))
        with pytest.raises(JobKindError):
            validate_kind(make_kind(output_url=lambda c, j, o: None))
        validate_kind(link_kind()[0])

    def test_the_owner_gets_a_short_lived_link_after_the_checks_run_again(self, table):
        kind, calls = link_kind()
        service = make_service(table, [kind])
        job = create(service)
        finish(table, job["jobId"])
        enforcer = FakeEnforcer()
        link = service.output_url(ctx("alice", enforcer), job["jobId"], "archive")
        assert link == {"jobId": job["jobId"], "outputId": "archive",
                        "url": "https://example.com/a1.zip?sig=x", "expiresInSeconds": 600}
        # The asset read ran again and the kind got the loaded record.
        assert any(o.get("object__type") == "asset" and a == "GET" for o, a in enforcer.calls)
        assert calls == [("alice", ASSET, "archive")]

    def test_the_kind_read_checks_run_again_for_the_owner(self, table):
        kind, _ = link_kind(authorize_read=lambda c, j: [({"object__type": "pipeline"}, "GET")])
        service = make_service(table, [kind])
        job = create(service)
        finish(table, job["jobId"])
        deny = FakeEnforcer(allow=lambda o, a: o.get("object__type") != "pipeline")
        with pytest.raises(JobError) as error:
            service.output_url(ctx("alice", deny), job["jobId"], "archive")
        assert error.value.status_code == 404

    def test_a_reader_with_the_shared_view_gets_a_link_and_sees_the_outputs(self, table):
        kind, calls = link_kind()
        service = make_service(table, [kind])
        job = create(service)
        finish(table, job["jobId"])
        items, _ = service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db1", "a1")
        assert items[0]["outputs"] == [{"id": "archive", "name": "a1.zip", "size": 10}]
        link = service.output_url(ctx("carol", FakeEnforcer()), job["jobId"], "archive")
        assert link["url"].startswith("https://") and calls[-1][0] == "carol"

    def test_a_reader_without_the_job_grant_or_asset_read_gets_the_same_404(self, table):
        kind, calls = link_kind()
        service = make_service(table, [kind])
        job = create(service)
        finish(table, job["jobId"])
        no_job = FakeEnforcer(allow=lambda o, a: o.get("object__type") != "job")
        no_asset = FakeEnforcer(allow=lambda o, a: o.get("object__type") != "asset")
        for enforcer, user in ((no_job, "carol"), (no_asset, "carol"), (no_asset, "alice")):
            with pytest.raises(JobError) as error:
                service.output_url(ctx(user, enforcer), job["jobId"], "archive")
            assert (error.value.status_code, error.value.message) == (404, "Job not found")
        assert calls == []

    @pytest.mark.parametrize("output_id", ["missing", "../x", "", "a" * 80, "has space"])
    def test_an_unknown_or_malformed_output_is_a_404(self, table, output_id):
        kind, _ = link_kind()
        service = make_service(table, [kind])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.output_url(ctx(), job["jobId"], output_id)
        assert error.value.status_code == 404

    def test_an_unknown_job_and_a_kind_without_outputs_are_404(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        for job_id in (new_job_id(), "bad", job["jobId"]):
            with pytest.raises(JobError) as error:
                service.output_url(ctx(), job_id, "archive")
            assert error.value.status_code == 404

    @pytest.mark.parametrize("link", [
        {"url": "http://example.com/x", "expiresInSeconds": 60},
        {"url": "https://example.com/x", "expiresInSeconds": 7200},
        {"url": "https://example.com/x", "expiresInSeconds": 0},
        {"url": "https://example.com/x"}, {"expiresInSeconds": 60}, "https://example.com/x",
        {"url": "https://example.com/x", "expiresInSeconds": True},
    ])
    def test_a_link_outside_the_contract_is_a_500(self, table, link):
        kind, _ = link_kind(output_url=lambda c, j, o: link)
        service = make_service(table, [kind])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.output_url(ctx(), job["jobId"], "archive")
        assert error.value.status_code == 500

    def test_a_refused_link_answers_with_its_status_and_code(self, table):
        def refuse(c, j, o):
            raise JobActionRejected("Archive not ready", 409, code="NOT_READY")
        kind, _ = link_kind(output_url=refuse)
        service = make_service(table, [kind])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.output_url(ctx(), job["jobId"], "archive")
        assert (error.value.status_code, error.value.message, error.value.code) == (
            409, "Archive not ready", "NOT_READY")

    def test_a_malformed_outputs_answer_lists_nothing(self, table):
        kind, _ = link_kind(outputs=lambda j: [{"id": "../bad"}])
        service = make_service(table, [kind])
        job = create(service)
        assert service.get_job(ctx(), job["jobId"])["outputs"] == []


class DbParams(BaseModel):
    databaseId: str

    class Config:
        extra = Extra.forbid


class NoScopeParams(BaseModel):
    note: str = ""

    class Config:
        extra = Extra.forbid


def database_kind(kind_id="core.DbTest", **overrides):
    values = dict(params_model=DbParams, scope=lambda p: (p.databaseId, None),
                  authorize=NO_EXTRA_CHECKS)
    values.update(overrides)
    return make_kind(kind_id, **values)


def deployment_kind(kind_id="core.Global", **overrides):
    values = dict(params_model=NoScopeParams, scope=lambda p: (None, None), authorize=NO_EXTRA_CHECKS)
    values.update(overrides)
    return make_kind(kind_id, **values)


class TestScopeLevels:
    """Three levels: asset (databaseId + assetId), database (databaseId only), none (deployment level)."""

    def test_a_database_job_checks_database_get_and_gives_the_kind_the_record(self, table):
        seen = {}

        def authorize(c, p):
            seen["ctx"] = c
            return []
        service = make_service(table, [database_kind(authorize=authorize)])
        enforcer = FakeEnforcer()
        job = service.create_job(ctx("alice", enforcer), "core.DbTest", {"databaseId": "db1"})[0]
        assert (job["databaseId"], job["assetId"]) == ("db1", None)
        assert ({**DATABASE, "object__type": "database"}, "GET") in enforcer.calls
        assert not any(o.get("object__type") == "asset" for o, a in enforcer.calls)
        assert seen["ctx"].database == DATABASE and seen["ctx"].asset is None
        assert JobStore(table).get(job["jobId"])["scopeKey"] == "db1#"

    def test_a_database_job_without_database_read_or_of_an_unknown_database_is_the_same_403(self, table):
        service = make_service(table, [database_kind()])
        deny = FakeEnforcer(allow=lambda o, a: o.get("object__type") != "database")
        for enforcer, database_id in ((deny, "db1"), (FakeEnforcer(), "db-unknown")):
            with pytest.raises(JobError) as error:
                service.create_job(ctx("alice", enforcer), "core.DbTest", {"databaseId": database_id})
            assert (error.value.status_code, error.value.message) == (403, "Not Authorized")
        service = make_service(table, [database_kind()], database_loader=None)
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.DbTest", {"databaseId": "db1"})
        assert error.value.status_code == 403
        assert JobStore(table).list_by_owner("alice", 10)[0] == []

    @pytest.mark.parametrize("database_id", ["a#b", "", "x" * 300, "a\nb"])
    def test_a_database_job_with_a_bad_id_is_a_400(self, table, database_id):
        service = make_service(table, [database_kind()])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.DbTest", {"databaseId": database_id})
        assert error.value.status_code == 400

    def test_an_asset_without_a_database_is_a_400(self, table):
        service = make_service(table, [make_kind(scope=lambda p: (None, p.assetId))])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 400

    def test_database_jobs_list_under_the_database_and_apart_from_its_asset_jobs(self, table):
        service = make_service(table, [database_kind(), make_kind()])
        db_job = service.create_job(ctx(), "core.DbTest", {"databaseId": "db1"})[0]
        asset_job = create(service)
        service.create_job(ctx("bob"), "core.DbTest", {"databaseId": "db1"})
        by_db, _ = service.list_jobs(ctx(), 10, None, database_id="db1")
        assert [j["jobId"] for j in by_db] == [db_job["jobId"]]
        by_asset, _ = service.list_jobs(ctx(), 10, None, database_id="db1", asset_id="a1")
        assert [j["jobId"] for j in by_asset] == [asset_job["jobId"]]
        mine, _ = service.list_jobs(ctx(), 10, None)
        assert {j["jobId"] for j in mine} == {db_job["jobId"], asset_job["jobId"]}

    def test_the_shared_view_of_a_database_checks_database_get(self, table):
        service = make_service(table, [database_kind()])
        service.create_job(ctx("alice"), "core.DbTest", {"databaseId": "db1"})
        service.create_job(ctx("bob"), "core.DbTest", {"databaseId": "db1"})
        items, _ = service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db1", None)
        assert {i["ownerUserId"] for i in items} == {"alice", "bob"}
        deny = FakeEnforcer(allow=lambda o, a: o.get("object__type") != "database")
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", deny), 10, None, "db1", None)
        assert (error.value.status_code, error.value.message) == (403, "Not Authorized")
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db-unknown", None)
        assert error.value.status_code == 403

    def test_a_deployment_level_job_has_only_the_owner_binding_and_the_kind_check(self, table):
        checks = []

        def authorize(c, p):
            checks.append((c.asset, c.database))
            return [({"object__type": "pipeline", "databaseId": "GLOBAL"}, "POST")]
        service = make_service(table, [deployment_kind(authorize=authorize)], asset_loader=None,
                               database_loader=None)
        enforcer = FakeEnforcer()
        job = service.create_job(ctx("alice", enforcer), "core.Global", {})[0]
        assert (job["databaseId"], job["assetId"]) == (None, None)
        assert checks == [(None, None)]
        assert [o["object__type"] for o, a in enforcer.calls] == ["pipeline"]
        assert "scopeKey" not in JobStore(table).get(job["jobId"])
        assert service.get_job(ctx("alice"), job["jobId"])["jobId"] == job["jobId"]
        with pytest.raises(JobError) as error:
            service.get_job(ctx("bob"), job["jobId"])
        assert (error.value.status_code, error.value.message) == (404, "Job not found")
        deny = FakeEnforcer(allow=lambda o, a: False)
        with pytest.raises(JobError) as error:
            service.create_job(ctx("alice", deny), "core.Global", {})
        assert error.value.status_code == 403

    def test_a_deployment_level_job_is_never_in_a_shared_view(self, table):
        service = make_service(table, [deployment_kind()], asset_loader=None, database_loader=None)
        service.create_job(ctx("alice"), "core.Global", {})
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, None, None)
        assert error.value.status_code == 400

    def test_an_output_link_of_a_database_job_rechecks_the_database(self, table):
        kind = database_kind(outputs=lambda j: [{"id": "report"}],
                             output_url=lambda c, j, o: {"url": "https://example.com/r", "expiresInSeconds": 60})
        service = make_service(table, [kind])
        job = service.create_job(ctx(), "core.DbTest", {"databaseId": "db1"})[0]
        assert service.output_url(ctx(), job["jobId"], "report")["url"] == "https://example.com/r"
        deny = FakeEnforcer(allow=lambda o, a: o.get("object__type") != "database")
        with pytest.raises(JobError) as error:
            service.output_url(ctx("alice", deny), job["jobId"], "report")
        assert (error.value.status_code, error.value.message) == (404, "Job not found")


FULL_ROLES = ["editor", "mfa-admin"]
# What the authorizer passes for a session without MFA: the role that needs MFA is dropped.
MFA_LESS_CLAIMS = {"tokens": ["alice"], "roles": ["editor"], "mfaEnabled": False}
# An API key session: the key's own, narrower roles and its id.
API_KEY_CLAIMS = {"tokens": ["alice"], "roles": ["reader"], "mfaEnabled": False, "apiKeyId": "key-1",
                  "authMethod": "apiKey"}


class TestLaunchContext:
    def _capture(self, table, **kind_overrides):
        seen = {}

        def launch(job, caller):
            seen["job"] = job
            seen["caller"] = caller
            return {"backendRef": {"type": "internal", "id": "r"}}
        service = make_service(table, [make_kind(launch=launch, **kind_overrides)])
        return service, seen

    @pytest.mark.parametrize("claims", [MFA_LESS_CLAIMS, API_KEY_CLAIMS], ids=["mfa-less", "api-key"])
    def test_launch_gets_the_callers_effective_roles_not_the_owners_full_roles(self, table, claims):
        service, seen = self._capture(table)
        enforcer = FakeEnforcer()
        caller_ctx = JobContext(user_id="alice", enforcer=enforcer, claims=dict(claims))
        service.create_job(caller_ctx, "core.Test", {"databaseId": "db1", "assetId": "a1"})
        caller = seen["caller"]
        assert isinstance(caller, LaunchContext)
        assert list(caller.roles) == claims["roles"] and set(caller.roles) != set(FULL_ROLES)
        assert caller.mfa_enabled is False and caller.user_id == "alice"
        assert caller.api_key_id == claims.get("apiKeyId")
        # The same enforcer the create was decided with: built from these claims, not re-derived.
        assert caller.enforcer is enforcer
        # The scope record the framework loaded.
        assert caller.asset["assetName"] == "a1" and caller.database is None

    def test_a_database_job_launch_gets_the_database_record(self, table):
        seen = {}

        def launch(job, caller):
            seen["caller"] = caller
            return {}
        service = make_service(table, [database_kind(launch=launch)])
        service.create_job(JobContext("alice", FakeEnforcer(), claims=dict(MFA_LESS_CLAIMS)),
                           "core.DbTest", {"databaseId": "db1"})
        assert seen["caller"].database["databaseId"] == "db1" and seen["caller"].asset is None

    def test_the_context_is_read_only_and_not_serializable(self, table):
        service, seen = self._capture(table)
        service.create_job(JobContext("alice", FakeEnforcer(), claims=dict(API_KEY_CLAIMS)), "core.Test",
                           {"databaseId": "db1", "assetId": "a1"})
        caller = seen["caller"]
        with pytest.raises(AttributeError):
            caller.roles = ("admin",)
        with pytest.raises(TypeError):
            caller.claims["roles"] = ["admin"]
        import pickle
        with pytest.raises(TypeError):
            pickle.dumps(caller)
        assert caller.claims_dict() == API_KEY_CLAIMS
        assert "reader" not in repr(caller) and "key-1" not in str(caller)

    def test_the_context_never_reaches_the_stored_row_or_the_job_passed_to_launch(self, table):
        service, seen = self._capture(table)
        view = service.create_job(JobContext("alice", FakeEnforcer(), claims=dict(API_KEY_CLAIMS)),
                                  "core.Test", {"databaseId": "db1", "assetId": "a1"})[0]
        stored = JobStore(table).get(view["jobId"])
        for text in (json.dumps(stored, default=str), json.dumps(seen["job"], default=str),
                     json.dumps(view, default=str)):
            for secret in ("key-1", "apiKeyId", "authMethod", "mfaEnabled", '"roles"', "reader"):
                assert secret not in text, secret

    def test_the_context_is_not_logged_when_the_launch_fails(self, table, caplog):
        def boom(job, caller):
            raise RuntimeError(f"failed for {caller!r}")
        service = make_service(table, [make_kind(launch=boom)])
        with caplog.at_level("DEBUG"):
            with pytest.raises(JobError):
                service.create_job(JobContext("alice", FakeEnforcer(), claims=dict(API_KEY_CLAIMS)),
                                   "core.Test", {"databaseId": "db1", "assetId": "a1"})
        logged = caplog.text + "".join(str(r.exc_info) for r in caplog.records if r.exc_info)
        assert "key-1" not in logged and "reader" not in logged

    def test_reconcile_cancel_outputs_and_links_get_no_caller(self, table):
        args = {}

        def reconcile(*a):
            args["reconcile"] = a
            return {"state": states.SUCCEEDED}

        def cancel(*a):
            args["cancel"] = a
            return CANCEL_ACCEPTED

        def outputs(*a):
            args["outputs"] = a
            return [{"id": "o1"}]

        def output_url(*a):
            args["output_url"] = a
            return {"url": "https://example.com/o1", "expiresInSeconds": 60}
        clock = Clock()
        service = make_service(table, [make_kind(reconcile=reconcile, cancel=cancel, outputs=outputs,
                                                 output_url=output_url)], clock)
        claims_ctx = JobContext("alice", FakeEnforcer(), claims=dict(API_KEY_CLAIMS))
        first = service.create_job(claims_ctx, "core.Test", {"databaseId": "db1", "assetId": "a1"})[0]
        second = service.create_job(claims_ctx, "core.Test", {"databaseId": "db1", "assetId": "a1"})[0]
        service.cancel_job(ctx(), second["jobId"])
        clock.now += 100
        service.get_job(ctx(), first["jobId"])
        service.output_url(ctx(), first["jobId"], "o1")
        assert len(args["reconcile"]) == 1 and isinstance(args["reconcile"][0], dict)
        assert len(args["cancel"]) == 1 and len(args["outputs"]) == 1
        # output_url gets the reading caller's JobContext, not a LaunchContext.
        assert not any(isinstance(a, LaunchContext) for hook in args.values() for a in hook)
        for hook in args.values():
            assert "key-1" not in json.dumps([a for a in hook if isinstance(a, dict)], default=str)

    def test_a_kind_whose_launch_takes_only_the_job_fails_at_import(self):
        with pytest.raises(JobKindError) as error:
            validate_kind(make_kind(launch=lambda job: {}))
        assert "launch takes (job, caller)" in str(error.value)


class TestParamsCap:
    """Contract item 24: a kind may raise the params cap up to 64 KB; the default stays 8 KB; the cap is
    checked before the params model and any authorization hook."""

    def test_the_default_stays_8_kb_and_is_checked_before_authorize(self, table):
        calls = []
        kind = make_kind(authorize=lambda c, p: calls.append(p) or [])
        service = make_service(table, [kind])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1", "note": "x" * 9000})
        assert error.value.status_code == 400 and error.value.message == "params must be an object of at most 8 KB"
        assert calls == []

    def test_a_kind_may_raise_its_cap_to_64_kb(self, table):
        calls = []
        kind = make_kind(max_params_bytes=MAX_PARAMS_BYTES_CEILING, authorize=lambda c, p: calls.append(1) or [])
        service = make_service(table, [kind])
        job, _ = service.create_job(ctx(), "core.Test",
                                    {"databaseId": "db1", "assetId": "a1", "note": "x" * 60000})
        assert job["state"] == "QUEUED" and calls == [1]
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1", "note": "x" * 66000})
        assert error.value.status_code == 400 and error.value.message == "params must be an object of at most 64 KB"
        assert calls == [1]

    def test_a_cap_that_is_not_whole_kilobytes_is_named_in_bytes(self, table):
        service = make_service(table, [make_kind(max_params_bytes=100)])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1", "note": "x" * 100})
        assert error.value.message == "params must be an object of at most 100 bytes"

    def test_the_shipped_default_is_8_kb(self):
        assert DEFAULT_MAX_PARAMS_BYTES == 8192 and MAX_PARAMS_BYTES_CEILING == 65536
        assert make_kind().max_params_bytes == 8192

    @pytest.mark.parametrize("bad", [0, -1, MAX_PARAMS_BYTES_CEILING + 1, True, "8192", 8192.0])
    def test_a_cap_outside_the_bounds_fails_at_import(self, bad):
        with pytest.raises(JobKindError) as error:
            validate_kind(make_kind(max_params_bytes=bad))
        assert "max_params_bytes" in str(error.value)
        validate_kind(make_kind(max_params_bytes=MAX_PARAMS_BYTES_CEILING))


class TestRetryHint:
    """Contract item 25: a refusal may carry retry_after_seconds, answered on a 429 or a 503 only, 1-900 s."""

    @pytest.mark.parametrize("status,value,expected", [
        (429, 30, 30), (503, 60, 60), (429, 2.2, 3), (429, 1, 1), (429, 900, 900), (503, 5000, 900),
        (429, float("inf"), 900), (429, 0, None), (429, 0.5, None), (429, -5, None), (429, True, None),
        (429, "10", None), (429, float("nan"), None), (429, None, None), (409, 30, None), (400, 30, None),
        (404, 30, None),
    ])
    def test_a_launch_refusal_carries_its_bounded_hint(self, table, status, value, expected):
        def refuse(job, caller):
            raise JobLaunchRejected("Queue is full", status, retry_after_seconds=value)
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == status and error.value.retry_after_seconds == expected

    def test_a_refusal_without_a_hint_has_none(self, table):
        def refuse(job, caller):
            raise JobLaunchRejected("Queue is full", 429)
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.retry_after_seconds is None

    def test_a_refusal_with_a_status_it_may_not_use_drops_the_hint(self, table):
        def refuse(job, caller):
            raise JobLaunchRejected("Queue is full", 418, retry_after_seconds=30)
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 500 and error.value.retry_after_seconds is None

    def test_an_output_link_refusal_carries_its_hint(self, table):
        def output_url(c, job, output_id):
            raise JobActionRejected("Archive not ready", 503, code="NOT_READY", retry_after_seconds=45)
        service = make_service(table, [make_kind(outputs=lambda j: [{"id": "archive"}], output_url=output_url)])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.output_url(ctx(), job["jobId"], "archive")
        assert (error.value.status_code, error.value.code, error.value.retry_after_seconds) == (503, "NOT_READY", 45)

    def test_the_helper_bounds(self):
        assert (MIN_RETRY_AFTER_SECONDS, MAX_RETRY_AFTER_SECONDS) == (1, 900)
        assert bounded_retry_after(429, 12) == 12 and bounded_retry_after(200, 12) is None



class TestRefusalDetails:
    """Contract item 37: a refusal may carry a flat, bounded `details` object, answered beside the message and
    code on 400, 404, 409, 429 and 503; a bad shape drops the details only, and a 500 never carries them."""

    def _refuse(self, table, status, details):
        def refuse(job, caller):
            raise JobLaunchRejected("Query refused", status, code="QUERY_REFUSED", details=details)
        service = make_service(table, [make_kind(launch=refuse)])
        with pytest.raises(JobError) as error:
            create(service)
        return error.value

    @pytest.mark.parametrize("status", [400, 404, 409, 429, 503])
    def test_details_are_answered_beside_the_message_and_code(self, table, status):
        details = {"reason": "tableNotJoinable", "limit": 500, "ratio": 0.5, "partial": False}
        error = self._refuse(table, status, details)
        assert (error.status_code, error.message, error.code) == (status, "Query refused", "QUERY_REFUSED")
        assert error.details == details

    @pytest.mark.parametrize("details", [
        "text", ["a"], {}, {"Reason": "x"}, {"a b": 1}, {1: "x"}, {"reason": None}, {"reason": ["x"]},
        {"reason": {"nested": 1}}, {"reason": "x" * (MAX_REFUSAL_DETAIL_STRING + 1)}, {"n": float("nan")},
        {"n": float("inf")}, {f"k{i}": i for i in range(MAX_REFUSAL_DETAIL_KEYS + 1)},
        {f"k{i}": "x" * 250 for i in range(MAX_REFUSAL_DETAIL_KEYS)},
    ])
    def test_a_bad_shape_drops_the_details_and_keeps_the_message(self, table, caplog, details):
        error = self._refuse(table, 409, details)
        assert error.details is None and error.message == "Query refused" and error.code == "QUERY_REFUSED"
        if details:
            assert "outside the contract" in caplog.text
        assert "x" * 250 not in caplog.text

    def test_the_bounds(self):
        assert (MAX_REFUSAL_DETAIL_KEYS, MAX_REFUSAL_DETAIL_STRING, MAX_REFUSAL_DETAILS_BYTES) == (8, 256, 2048)
        full = {f"k{i}": "x" * 200 for i in range(MAX_REFUSAL_DETAIL_KEYS)}
        assert bounded_details(full) == full
        assert bounded_details(None) is None

    def test_a_refusal_with_a_status_it_may_not_use_carries_no_details(self, table):
        error = self._refuse(table, 418, {"reason": "x"})
        assert error.status_code == 500 and error.details is None and error.code is None

    def test_an_output_link_refusal_carries_its_details(self, table):
        def output_url(c, job, output_id):
            raise JobActionRejected("Archive not ready", 409, code="NOT_READY", details={"stage": "packing"})
        service = make_service(table, [make_kind(outputs=lambda j: [{"id": "archive"}], output_url=output_url)])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.output_url(ctx(), job["jobId"], "archive")
        assert error.value.details == {"stage": "packing"}

    def test_no_details_by_default(self, table):
        assert self._refuse(table, 429, None).details is None

class TestAuditDetail:
    """Contract item 26: a kind's audit_detail(job, params) goes into the jobCreate and jobCancel records,
    from the stored (redacted) params, bounded by the framework; a bad result or a failing hook is left out
    and never fails the create or the cancel."""

    def test_no_hook_adds_nothing(self, table):
        service = make_service(table, [make_kind()])
        _, _, detail = service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert detail == {}

    def test_the_create_detail_comes_from_the_stored_redacted_params(self, table):
        seen = {}

        def audit_detail(job, params):
            seen["job"], seen["params"] = job, params
            return {"literals": ["a", "b"], "note": params.get("note"), "assetId": params["assetId"]}
        service = make_service(table, [make_kind(audit_detail=audit_detail)])
        job, kind, detail = service.create_job_audited(
            ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1", "note": "secret-ish"})
        # redact_params of the test kind drops note: the hook never sees it.
        assert detail == {"literals": ["a", "b"], "note": None, "assetId": "a1"}
        assert "note" not in seen["params"] and seen["job"]["jobId"] == job["jobId"]
        assert kind.id == "core.Test"

    def test_the_cancel_detail_uses_the_stored_row(self, table):
        kind = make_kind(audit_detail=lambda job, params: {"stage": job["state"], "assetId": params["assetId"]})
        service = make_service(table, [kind])
        job = create(service)
        view, detail = service.cancel_job_audited(ctx(), job["jobId"])
        assert view["state"] == "CANCELLED" and detail == {"stage": "CANCELLED", "assetId": "a1"}

    def test_a_failing_hook_is_left_out_and_its_error_is_not_logged(self, table, caplog):
        def audit_detail(job, params):
            raise ValueError("literal-value-xyz")
        service = make_service(table, [make_kind(audit_detail=audit_detail)])
        job, _, detail = service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert job["state"] == "QUEUED" and detail == {AUDIT_DETAIL_OMITTED_KEY: "failed"}
        assert "literal-value-xyz" not in caplog.text
        view, detail = service.cancel_job_audited(ctx(), job["jobId"])
        assert view["state"] == "CANCELLED" and detail == {AUDIT_DETAIL_OMITTED_KEY: "failed"}

    @pytest.mark.parametrize("answer", [
        "text", ["a"], {"Bad": 1}, {"with space": 1}, {"a" * 49: 1}, {1: "x"}, {AUDIT_DETAIL_OMITTED_KEY: "x"},
        {f"k{i}": i for i in range(MAX_AUDIT_DETAIL_KEYS + 1)},
    ])
    def test_an_answer_outside_the_contract_is_left_out(self, table, answer):
        service = make_service(table, [make_kind(audit_detail=lambda job, params: answer)])
        _, _, detail = service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert detail == {AUDIT_DETAIL_OMITTED_KEY: "invalid"}

    def test_a_too_large_answer_is_left_out(self, table):
        big = {"literals": "x" * (MAX_AUDIT_DETAIL_BYTES + 1)}
        service = make_service(table, [make_kind(audit_detail=lambda job, params: big)])
        _, _, detail = service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert detail == {AUDIT_DETAIL_OMITTED_KEY: "tooLarge"}

    def test_the_largest_allowed_answer_is_kept_for_the_audit_writer_to_cut(self, table):
        answer = {f"k{i}": "x" for i in range(MAX_AUDIT_DETAIL_KEYS)}
        answer["k0"] = "x" * (MAX_AUDIT_DETAIL_BYTES - 400)
        service = make_service(table, [make_kind(audit_detail=lambda job, params: answer)])
        _, _, detail = service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert detail == answer

    def test_none_adds_nothing_and_the_plain_create_and_cancel_keep_their_shape(self, table):
        service = make_service(table, [make_kind(audit_detail=lambda job, params: None)])
        _, _, detail = service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert detail == {}
        job, kind = service.create_job(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert service.cancel_job(ctx(), job["jobId"])["state"] == "CANCELLED"

    def test_a_refused_create_writes_no_detail(self, table):
        calls = []

        def refuse(job, caller):
            raise JobLaunchRejected("Queue is full", 429)
        service = make_service(table, [make_kind(launch=refuse, audit_detail=lambda j, p: calls.append(1) or {})])
        with pytest.raises(JobError):
            service.create_job_audited(ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert calls == []

    def test_a_create_detail_reads_the_full_params_above_the_stored_cap(self, table):
        # In-development defect D1 (wave 2): the stored copy is cut to a marker above 4 KB, so a kind with a
        # larger params cap lost what its audit detail records.
        kind = make_kind(max_params_bytes=MAX_PARAMS_BYTES_CEILING, redact_params=PARAMS_NOT_SENSITIVE,
                         audit_detail=lambda job, params: {"note": params.get("note")})
        service = make_service(table, [kind])
        note = "n" * 6000
        job, _, detail = service.create_job_audited(
            ctx(), "core.Test", {"databaseId": "db1", "assetId": "a1", "note": note})
        assert detail == {"note": note}
        assert json.loads(table.get_item(Key={"jobId": job["jobId"]})["Item"]["paramsJson"]) == {"truncated": True}

    def test_a_hook_that_is_not_callable_fails_at_import(self):
        with pytest.raises(JobKindError) as error:
            validate_kind(make_kind(audit_detail="nope"))
        assert "audit_detail" in str(error.value)

ZIP_ROUTE = "/database/db1/assets/a1/download/zip"
ZIP_ALL_USERS = "/database/db1/assets/a1/download/zip-all-users"
ZIP_URL = "/database/db1/assets/a1/download/zip/req-1/url"


def deny_api_route(path):
    """An enforcer that allows everything but one Tier 1 route."""
    return FakeEnforcer(allow=lambda obj, act: not (obj.get("object__type") == "api" and obj.get("route__path") == path))


def route_kind(**overrides):
    """A kind that replaces a feature with its own routes and checks those routes (wave 2 S-1)."""
    def output_url(c, job, output_id):
        require_api_route(c, "POST", ZIP_URL)
        return {"url": "https://example.com/a", "expiresInSeconds": 60}
    values = dict(
        authorize=lambda c, p: [api_route_check("POST", ZIP_ROUTE)],
        authorize_read=lambda c, job: [api_route_check("GET", ZIP_ALL_USERS)],
        outputs=lambda j: [{"id": "archive"}], output_url=output_url,
    )
    values.update(overrides)
    return make_kind(**values)


class TestRouteChecksOfAReplacedFeature:
    """Wave 2 S-1: a kind checks the Tier 1 route of the feature it replaces; a role denied that route gets
    403 on create, is left out of the shared view and gets 404 on another user's output link."""

    def test_a_denied_route_refuses_the_create_although_asset_get_and_the_kind_are_allowed(self, table):
        service = make_service(table, [route_kind()])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(enforcer=deny_api_route(ZIP_ROUTE)), "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert error.value.status_code == 403 and error.value.message == "Not Authorized"
        assert create(service)["state"] == "QUEUED"

    def test_a_denied_shared_view_route_leaves_the_job_out(self, table):
        service = make_service(table, [route_kind()])
        create(service, user="alice")
        items, _ = service.list_all_users(ctx("bob", deny_api_route(ZIP_ALL_USERS)), 25, None, "db1", "a1")
        assert items == []
        items, _ = service.list_all_users(ctx("bob"), 25, None, "db1", "a1")
        assert len(items) == 1

    def test_a_denied_link_route_is_404_for_a_reader_and_403_for_the_owner(self, table):
        service = make_service(table, [route_kind()])
        job_id = create(service, user="alice")["jobId"]
        with pytest.raises(JobError) as error:
            service.output_url(ctx("bob", deny_api_route(ZIP_URL)), job_id, "archive")
        assert error.value.status_code == 404
        with pytest.raises(JobError) as error:
            service.output_url(ctx("alice", deny_api_route(ZIP_URL)), job_id, "archive")
        assert error.value.status_code == 403
        assert service.output_url(ctx("alice"), job_id, "archive")["url"] == "https://example.com/a"
        assert service.output_url(ctx("bob"), job_id, "archive")["url"] == "https://example.com/a"

    def test_the_check_names_the_route_as_tier_1_does(self):
        assert api_route_check("POST", ZIP_ROUTE) == ({"object__type": "api", "route__path": ZIP_ROUTE}, "POST")

    @pytest.mark.parametrize("method,path", [
        ("FETCH", ZIP_ROUTE), ("POST", "database/db1"), ("POST", "/database/../admin"), ("POST", "/a?b=c"),
        ("POST", "/a//b"), ("POST", "/" + "a" * 1100), ("POST", None),
    ])
    def test_a_malformed_check_is_a_denial(self, method, path):
        with pytest.raises(JobKindError):
            api_route_check(method, path)
        with pytest.raises(JobAccessDenied):
            require_api_route(ctx(), method, path)

    def test_no_enforcer_or_a_failing_enforcer_is_a_denial(self):
        with pytest.raises(JobAccessDenied):
            require_api_route(JobContext(user_id="alice"), "POST", ZIP_ROUTE)

        def boom(obj, act):
            raise RuntimeError("x")
        with pytest.raises(JobAccessDenied):
            require_api_route(ctx(enforcer=FakeEnforcer(allow=boom)), "POST", ZIP_ROUTE)


class TestSharedViewOptOut:
    """Wave 2 S-3: a kind with shared_view=False keeps every job creator-bound."""

    def test_another_user_in_the_same_database_sees_nothing(self, table):
        kind = make_kind(shared_view=False, outputs=lambda j: [{"id": "o"}],
                         output_url=lambda c, j, o: {"url": "https://example.com/o", "expiresInSeconds": 60})
        service = make_service(table, [kind])
        job_id = create(service, user="alice")["jobId"]
        items, _ = service.list_all_users(ctx("bob"), 25, None, "db1", "a1")
        assert items == []
        with pytest.raises(JobError) as error:
            service.output_url(ctx("bob"), job_id, "o")
        assert error.value.status_code == 404
        assert service.output_url(ctx("alice"), job_id, "o")["url"] == "https://example.com/o"
        assert [j["jobId"] for j in service.list_jobs(ctx("alice"), 25, None)[0]] == [job_id]

    def test_the_default_shares_and_the_flag_must_be_a_bool(self):
        assert make_kind().shared_view is True
        with pytest.raises(JobKindError):
            validate_kind(make_kind(shared_view="no"))


class TestDeploymentLevelLinks:
    """Wave 2 S-4: another user never gets a link to a deployment-level job."""

    def test_a_non_owner_gets_404_on_a_deployment_level_output(self, table):
        kind = deployment_kind(outputs=lambda j: [{"id": "o"}],
                               output_url=lambda c, j, o: {"url": "https://example.com/o", "expiresInSeconds": 60})
        service = make_service(table, [kind])
        job, _ = service.create_job(ctx("alice"), "core.Global", {})
        with pytest.raises(JobError) as error:
            service.output_url(ctx("bob"), job["jobId"], "o")
        assert error.value.status_code == 404
        assert service.output_url(ctx("alice"), job["jobId"], "o")["expiresInSeconds"] == 60

    def test_the_link_audit_ids_name_the_scope_and_the_owner(self, table):
        service = make_service(table, [route_kind()])
        job_id = create(service, user="alice")["jobId"]
        link, ids = service.output_url_audited(ctx("bob"), job_id, "archive")
        assert ids == {"databaseId": "db1", "assetId": "a1", "ownerUserId": "alice"}
        assert "ownerUserId" not in link and set(link) == {"jobId", "outputId", "url", "expiresInSeconds"}


class TestLaunchClaimsAreForwardedWhole:
    """Wave 2 S-8: the launch context carries every claim the authorizer passed, still never stored."""

    def test_external_attributes_and_custom_keys_reach_launch(self, table):
        seen = {}

        def launch(job, caller):
            seen["caller"] = caller
            return {}
        service = make_service(table, [make_kind(launch=launch)])
        claims = {"tokens": ["alice"], "roles": ["r"], "mfaEnabled": True,
                  "externalAttributes": [{"k": "v"}], "forkClearance": "secret-tier"}
        job, _ = service.create_job(JobContext(user_id="alice", enforcer=FakeEnforcer(), claims=claims),
                                    "core.Test", {"databaseId": "db1", "assetId": "a1"})
        assert seen["caller"].claims_dict() == claims
        assert "secret-tier" not in json.dumps(table.get_item(Key={"jobId": job["jobId"]})["Item"], default=str)


class TestALaunchCutShort:
    """Wave 2 D-H1, the framework rule: an open row without a backend reference is left alone while a launch
    may still run, then reconciled by the kind with the job id only, and may adopt the run it finds."""

    def _setup(self, table, reconcile):
        clock = Clock()

        def launch(job, caller):
            raise RuntimeError("cut short")  # stands in for a Lambda stopped after the backend started
        service = make_service(table, [make_kind(reconcile=reconcile)], clock=clock)
        job_id = new_job_id()
        table.put_item(Item=build_record(job_id, "core.Test", 1, "alice", states.QUEUED,
                                         {"databaseId": "db1", "assetId": "a1"}, "db1", "a1", now=clock.now))
        return service, clock, job_id

    def test_a_young_row_without_a_reference_is_not_reconciled(self, table):
        calls = []
        service, clock, job_id = self._setup(table, lambda job: calls.append(job) or {"state": "FAILED"})
        clock.now += RECONCILE_MIN_AGE_SECONDS + 1
        assert LAUNCH_SETTLE_SECONDS > RECONCILE_MIN_AGE_SECONDS + 1
        assert service.get_job(ctx(), job_id)["state"] == "QUEUED" and calls == []

    def test_an_old_row_is_reconciled_by_job_id_and_adopts_the_run(self, table):
        calls = []

        def reconcile(job):
            calls.append(job)
            return {"state": "RUNNING", "backendRef": {"type": "internal", "id": "found-by-" + job["jobId"]}}
        service, clock, job_id = self._setup(table, reconcile)
        clock.now += LAUNCH_SETTLE_SECONDS
        assert service.get_job(ctx(), job_id)["state"] == "RUNNING"
        assert calls[0]["jobId"] == job_id and "backendRef" not in calls[0]
        assert table.get_item(Key={"jobId": job_id})["Item"]["backendRef"] == {
            "type": "internal", "id": "found-by-" + job_id}

    def test_a_recorded_reference_is_never_replaced(self, table):
        kind = make_kind(reconcile=lambda job: {"state": "RUNNING", "backendRef": {"type": "internal", "id": "other"}})
        clock = Clock()
        service = make_service(table, [kind], clock=clock)
        job_id = create(service)["jobId"]
        clock.now += LAUNCH_SETTLE_SECONDS
        assert service.get_job(ctx(), job_id)["state"] == "QUEUED"
        assert table.get_item(Key={"jobId": job_id})["Item"]["backendRef"]["id"] == "run-1"

    @pytest.mark.parametrize("ref", ["text", {}, {"id": "x" * 2000}])
    def test_a_malformed_reference_changes_nothing(self, table, ref):
        service, clock, job_id = self._setup(table, lambda job: {"state": "RUNNING", "backendRef": ref})
        clock.now += LAUNCH_SETTLE_SECONDS
        assert service.get_job(ctx(), job_id)["state"] == "QUEUED"


class TestSoftCapCountsItself:
    """Wave 2 D-M1: the recheck after the write counts the new row even when the index does not show it yet."""

    def test_a_parallel_create_the_index_has_not_seen_is_refused(self, table, monkeypatch):
        service = make_service(table, [make_kind(max_open_per_user=1)])
        store = service.store
        # The index shows only the other request's row (cap 1), not this one's: the new row must count itself.
        other = new_job_id()
        calls = {"n": 0}

        def open_job_ids(owner, kind, limit):
            calls["n"] += 1
            return [] if calls["n"] == 1 else [other]
        monkeypatch.setattr(store, "open_job_ids", open_job_ids)
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 429


class TestReads:
    """Wave 2 D-L3: a read is eventual unless it decides a write; a miss is read again consistently."""

    def test_a_get_is_eventual_and_a_miss_is_read_again_consistently(self, table, monkeypatch):
        service = make_service(table, [make_kind()])
        job_id = create(service)["jobId"]
        reads = []
        original = table.get_item

        def get_item(**kwargs):
            reads.append(kwargs.get("ConsistentRead"))
            return original(**kwargs)
        monkeypatch.setattr(service.store, "table", type("T", (), {"get_item": staticmethod(get_item)})())
        assert service.store.get(job_id)["jobId"] == job_id and reads == [False]
        reads.clear()
        assert service.store.get(new_job_id()) is None and reads == [False, True]
        reads.clear()
        assert service.store.get(job_id, consistent=True) and reads == [True]


class TestSharedViewReconcileBound:
    """Wave 2 S-9 (decided): a shared-view list reconciles other users' rows within the list budget only."""

    def test_at_most_the_list_budget_of_other_users_rows_is_reconciled(self, table):
        calls = []
        clock = Clock()
        service = make_service(table, [make_kind(max_open_per_user=10,
                                                 reconcile=lambda job: calls.append(job["jobId"]) or None)], clock=clock)
        for _ in range(RECONCILE_MAX_PER_LIST + 3):
            create(service, user="alice")
        clock.now += LAUNCH_SETTLE_SECONDS
        service.list_all_users(ctx("bob"), 25, None, "db1", "a1")
        assert len(calls) == RECONCILE_MAX_PER_LIST

class TestOpenJobCap:
    def test_the_cap_is_enforced_per_user_and_kind(self, table):
        service = make_service(table, [make_kind(max_open_per_user=2), make_kind("core.Other")])
        create(service)
        create(service)
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 429
        create(service, user="bob")  # another user is not affected
        create(service, kind="core.Other")  # another kind is not affected

    def test_jobs_that_finished_in_the_backend_do_not_lock_the_user_out(self, table):
        clock = Clock()
        finished = {"done": False}

        def reconcile(job):
            return {"state": states.SUCCEEDED} if finished["done"] else None
        service = make_service(table, [make_kind(max_open_per_user=2, reconcile=reconcile)], clock)
        create(service)
        create(service)
        with pytest.raises(JobError):
            create(service)  # really at the cap
        finished["done"] = True
        clock.now += RECONCILE_MIN_AGE_SECONDS + 1  # nobody has read the jobs since
        create(service)  # the counted rows are reconciled first, so this succeeds

    def test_parallel_creates_cannot_overshoot_the_cap(self, table, monkeypatch):
        service = make_service(table, [make_kind(max_open_per_user=2)])
        # Both racers passed the pre-check with a count of zero.
        monkeypatch.setattr(service, "_open_count", lambda c, k, limit: 0)
        create(service)
        create(service)
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 429
        assert len(JobStore(table).open_job_ids("alice", "core.Test", 10)) == 2
        assert service.list_jobs(ctx(), 10, None)[0] and len(service.list_jobs(ctx(), 10, None)[0]) == 2


class TestOwnerBindingAndReads:
    def test_another_users_job_unknown_and_malformed_ids_are_the_same_404(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        for who, job_id in (("bob", job["jobId"]), ("alice", new_job_id()), ("alice", "../x")):
            with pytest.raises(JobError) as error:
                service.get_job(ctx(who), job_id)
            assert (error.value.status_code, error.value.message) == (404, "Job not found")

    def test_my_jobs_lists_only_mine_and_filters(self, table):
        service = make_service(table, [make_kind()])
        mine = create(service)
        create(service, user="bob")
        items, _ = service.list_jobs(ctx(), 10, None)
        assert [i["jobId"] for i in items] == [mine["jobId"]]
        assert service.list_jobs(ctx(), 10, None, state=states.RUNNING)[0] == []
        by_asset, _ = service.list_jobs(ctx(), 10, None, database_id="db1", asset_id="a1")
        assert [i["jobId"] for i in by_asset] == [mine["jobId"]]
        with pytest.raises(JobError):
            service.list_jobs(ctx(), 10, None, state="BOGUS")
        with pytest.raises(JobError):
            service.list_jobs(ctx(), 10, None, asset_id="a1")
        # databaseId alone lists the caller's database-level jobs, not the jobs of its assets.
        assert service.list_jobs(ctx(), 10, None, database_id="db1")[0] == []

    @pytest.mark.parametrize("kwargs", [
        {"kind": "not a kind"}, {"kind": "x" * 100}, {"database_id": "a#b", "asset_id": "c"},
        {"database_id": "a", "asset_id": "b#c"}, {"database_id": "a\x00", "asset_id": "c"},
    ])
    def test_filters_are_validated_at_the_boundary(self, table, kwargs):
        service = make_service(table, [make_kind()])
        with pytest.raises(JobError) as error:
            service.list_jobs(ctx(), 10, None, **kwargs)
        assert error.value.status_code == 400

    def test_page_size_is_bounded(self, table):
        service = make_service(table, [make_kind(max_open_per_user=50)])
        for _ in range(3):
            create(service)
        assert len(service.list_jobs(ctx(), 0, None)[0]) == 1
        assert len(service.list_jobs(ctx(), 10_000, None)[0]) == 3

    def test_an_addon_kind_that_is_off_is_hidden_and_an_unknown_core_kind_shows_as_unknown(self, table):
        store = JobStore(table)
        service = make_service(table, [make_kind()])
        store.create(build_record(new_job_id(), "addon.Gone", 1, "alice", states.RUNNING,
                                  {"secret": "x"}, None, None, now=NOW))
        orphan = build_record(new_job_id(), "core.Removed", 1, "alice", states.RUNNING,
                              {"secret": "x"}, None, None, now=NOW)
        store.create(orphan)
        items, _ = service.list_jobs(ctx(), 10, None)
        assert [(i["jobId"], i["kind"], i["params"]) for i in items] == [(orphan["jobId"], "unknown", {})]
        with pytest.raises(JobError):
            service.get_job(ctx(), store.list_by_owner("alice", 10)[0][-1]["jobId"])

    def test_kinds_list_offers_only_visible_kinds(self, table):
        service = make_service(table, [make_kind(), make_kind("core.Hidden", visible=lambda c: False)])
        kinds = service.list_kinds(ctx())
        assert [k["kind"] for k in kinds] == ["core.Test"]
        assert "paramsSchema" in kinds[0] and kinds[0]["cancellable"] is True


class TestOwnerLosesAssetAccess:
    def test_get_is_a_404_once_the_owner_can_no_longer_read_the_asset(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        assert service.get_job(ctx(), job["jobId"])["jobId"] == job["jobId"]
        denied = FakeEnforcer(allow=lambda obj, act: False)
        with pytest.raises(JobError) as error:
            service.get_job(ctx("alice", denied), job["jobId"])
        assert error.value.status_code == 404


class TestCancel:
    def test_cancel_ends_the_job_and_sets_retention(self, table):
        service = make_service(table, [make_kind(retention_days=3)])
        job = create(service)
        cancelled = service.cancel_job(ctx(), job["jobId"])
        stored = JobStore(table).get(job["jobId"])
        assert cancelled["state"] == states.CANCELLED
        assert stored["expiresAt"] == NOW + 3 * 86400 and stored["endedAt"] == NOW
        assert JobStore(table).open_job_ids("alice", "core.Test", 10) == []

    def test_an_accepted_stop_stays_open_until_reconcile_confirms(self, table):
        service = make_service(table, [make_kind(cancel=lambda j: CANCEL_ACCEPTED)])
        job = create(service)
        result = service.cancel_job(ctx(), job["jobId"])
        assert result["state"] == states.QUEUED and result["cancelRequestedAt"]

    def test_a_repeated_cancel_does_not_call_the_backend_again(self, table):
        calls = []
        service = make_service(table, [make_kind(cancel=lambda j: calls.append(1) or CANCEL_ACCEPTED)])
        job = create(service)
        service.cancel_job(ctx(), job["jobId"])
        again = service.cancel_job(ctx(), job["jobId"])
        assert len(calls) == 1 and again["cancelRequestedAt"]

    def test_double_cancel_and_finished_jobs_are_409(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        service.cancel_job(ctx(), job["jobId"])
        with pytest.raises(JobError) as error:
            service.cancel_job(ctx(), job["jobId"])
        assert error.value.status_code == 409

    def test_not_cancellable_kinds_and_outcomes_are_409(self, table):
        service = make_service(table, [make_kind(cancel=None), make_kind("core.Two",
                               cancel=lambda j: CANCEL_NOT_CANCELLABLE)])
        for kind in ("core.Test", "core.Two"):
            job = create(service, kind=kind)
            with pytest.raises(JobError) as error:
                service.cancel_job(ctx(), job["jobId"])
            assert error.value.status_code == 409

    def test_only_the_owner_can_cancel(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.cancel_job(ctx("bob"), job["jobId"])
        assert error.value.status_code == 404
        assert JobStore(table).get(job["jobId"])["state"] == states.QUEUED

    def test_a_cancel_the_kinds_own_sync_already_recorded_is_a_success(self, table):
        def cancel(job):
            JobStore(table).update(job["jobId"], states.OPEN_STATES, {"state": states.CANCELLED})
            return CANCEL_CANCELLED
        service = make_service(table, [make_kind(cancel=cancel)])
        job = create(service)
        result = service.cancel_job(ctx(), job["jobId"])
        assert result["state"] == states.CANCELLED

    def test_a_finish_during_the_stop_wins(self, table):
        def cancel(job):
            JobStore(table).update(job["jobId"], states.OPEN_STATES, {"state": states.SUCCEEDED})
            return CANCEL_CANCELLED
        service = make_service(table, [make_kind(cancel=cancel)])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.cancel_job(ctx(), job["jobId"])
        assert error.value.status_code == 409
        assert JobStore(table).get(job["jobId"])["state"] == states.SUCCEEDED


class TestReconcile:
    def test_a_stale_open_job_is_reconciled_on_read(self, table):
        clock = Clock()
        seen = []

        def reconcile(job):
            seen.append(job["jobId"])
            return {"state": states.RUNNING, "progress": {"done": 1}}
        service = make_service(table, [make_kind(reconcile=reconcile)], clock)
        job = create(service)
        clock.now += RECONCILE_MIN_AGE_SECONDS + 1
        view = service.get_job(ctx(), job["jobId"])
        assert view["state"] == states.RUNNING and view["progress"] == {"done": 1}
        assert len(seen) == 1

    def test_a_fresh_job_is_not_reconciled(self, table):
        seen = []
        service = make_service(table, [make_kind(reconcile=lambda j: seen.append(1))])
        job = create(service)
        service.get_job(ctx(), job["jobId"])
        assert seen == []

    def test_reconcile_runs_once_per_interval_even_when_nothing_changed(self, table):
        clock = Clock()
        seen = []
        service = make_service(table, [make_kind(reconcile=lambda j: seen.append(1))], clock)
        job = create(service)
        clock.now += RECONCILE_MIN_AGE_SECONDS + 1
        service.get_job(ctx(), job["jobId"])
        service.get_job(ctx(), job["jobId"])
        assert len(seen) == 1

    def test_a_failing_reconcile_is_not_called_again_on_every_read(self, table):
        clock = Clock()
        seen = []

        def boom(job):
            seen.append(1)
            raise RuntimeError("x")
        service = make_service(table, [make_kind(reconcile=boom)], clock)
        job = create(service)
        clock.now += RECONCILE_MIN_AGE_SECONDS + 1
        assert service.get_job(ctx(), job["jobId"])["state"] == states.QUEUED
        service.get_job(ctx(), job["jobId"])
        assert len(seen) == 1

    def test_a_terminal_answer_ends_the_job_with_retention(self, table):
        clock = Clock()
        service = make_service(table, [make_kind(retention_days=2, reconcile=lambda j: {
            "state": states.SUCCEEDED, "stateReason": "done.ok", "outputs": [{"id": "o1"}]})], clock)
        job = create(service)
        clock.now += 100
        view = service.get_job(ctx(), job["jobId"])
        stored = JobStore(table, clock).get(job["jobId"])
        assert view["state"] == states.SUCCEEDED and stored["expiresAt"] == clock.now + 2 * 86400
        assert view["outputs"] == [{"id": "o1"}]
        assert JobStore(table).open_job_ids("alice", "core.Test", 10) == []

    @pytest.mark.parametrize("answer", [
        {"state": "BOGUS"}, {"state": states.QUEUED, "stateReason": "bad reason with spaces"},
        {"state": states.RUNNING, "progress": "text"}, {"outputs": [{"x": "y" * 5000}]}, "text",
        {"state": states.RUNNING, "stateReason": "launchRejected"},
    ])
    def test_an_invalid_answer_changes_nothing(self, table, answer):
        clock = Clock()
        service = make_service(table, [make_kind(reconcile=lambda j: answer)], clock)
        job = create(service)
        clock.now += 100
        assert service.get_job(ctx(), job["jobId"])["state"] == states.QUEUED

    def test_a_concurrent_writer_is_not_overwritten_by_a_stale_snapshot(self, table):
        clock = Clock()

        def reconcile(job):
            # Another request moves the job to RUNNING while this reconcile is in flight.
            JobStore(table, clock).update(job["jobId"], {states.QUEUED}, {"state": states.RUNNING})
            return {"state": states.QUEUED, "progress": {"stale": True}}
        service = make_service(table, [make_kind(reconcile=reconcile)], clock)
        job = create(service)
        clock.now += 100
        view = service.get_job(ctx(), job["jobId"])
        stored = JobStore(table, clock).get(job["jobId"])
        assert stored["state"] == states.RUNNING and "progress" not in stored
        assert view["state"] == states.QUEUED  # the response shows the snapshot it read; the row is intact

    def test_a_list_reconciles_at_most_a_bounded_number(self, table):
        clock = Clock()
        seen = []
        service = make_service(table, [make_kind(max_open_per_user=50, reconcile=lambda j: seen.append(1))],
                               clock)
        for _ in range(15):
            create(service)
        clock.now += 100
        service.list_jobs(ctx(), 100, None)
        assert len(seen) == RECONCILE_MAX_PER_LIST == 3

    def test_a_slow_kind_is_cut_off_at_its_timeout(self, table):
        import threading
        clock = Clock()
        release = threading.Event()
        finished = []

        def slow(job):
            # Blocks until the test lets it go, so the call returning first proves the cut-off without a
            # wall-clock bound that a loaded host could break.
            release.wait(30)
            finished.append(1)
            return {"state": states.SUCCEEDED}
        service = make_service(table, [make_kind(reconcile=slow, reconcile_timeout_seconds=0.2)], clock)
        job = create(service)
        clock.now += 100
        try:
            view = service.get_job(ctx(), job["jobId"])
            assert finished == []  # the kind was still running when the call answered
            assert view["state"] == states.QUEUED
        finally:
            release.set()

    def test_the_time_budget_stops_reconciling_the_rest_of_the_page(self, table):
        clock = Clock()
        ticks = {"now": 0.0}
        seen = []

        def reconcile(job):
            seen.append(1)
            ticks["now"] += RECONCILE_TIME_BUDGET_SECONDS + 1  # the first call spends the budget
            return None
        service = make_service(table, [make_kind(max_open_per_user=50, reconcile=reconcile)], clock,
                               monotonic=lambda: ticks["now"])
        for _ in range(3):
            create(service)
        clock.now += 100
        service.list_jobs(ctx(), 100, None)
        assert len(seen) == 1


class TestSharedView:
    def _setup(self, table, allow):
        service = make_service(table, [make_kind(
            authorize_read=lambda c, job: [({"object__type": "pipeline", "databaseId": job["databaseId"]}, "GET")],
            reconcile=lambda j: {"state": states.RUNNING, "progress": {"file": "secret-name.glb"},
                                 "outputs": [{"id": "o"}]})])
        create(service, user="alice")
        create(service, user="bob")
        return service, FakeEnforcer(allow=allow)

    def test_the_database_id_is_required(self, table):
        service, enforcer = self._setup(table, lambda o, a: True)
        for database_id in (None, ""):
            with pytest.raises(JobError) as error:
                service.list_all_users(ctx("carol", enforcer), 10, None, database_id, "a1")
            assert error.value.status_code == 400

    def test_a_caller_without_a_job_grant_is_refused(self, table):
        service, _ = self._setup(table, lambda o, a: True)
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", FakeEnforcer(has_job=False)), 10, None, "db1", "a1")
        assert error.value.status_code == 403

    def test_a_job_grant_without_asset_read_lists_nothing_and_says_403(self, table):
        service, enforcer = self._setup(table, lambda o, a: o.get("object__type") != "asset")
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")
        assert (error.value.status_code, error.value.message) == (403, "Not Authorized")

    def test_an_unknown_asset_is_the_same_403(self, table):
        service, enforcer = self._setup(table, lambda o, a: True)
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a-other")
        assert error.value.status_code == 403

    def test_every_job_needs_the_job_grant_and_the_kind_read_check(self, table):
        service, enforcer = self._setup(table, lambda o, a: True)
        items, _ = service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")
        assert {i["ownerUserId"] for i in items} == {"alice", "bob"}
        assert all(i["params"] == {} for i in items)  # another user's params are not shown
        assert all(i["capabilities"]["canCancel"] is False for i in items)

    def test_another_users_progress_and_outputs_are_not_shown(self, table):
        clock = Clock()
        service = make_service(table, [make_kind(
            authorize_read=NO_EXTRA_CHECKS,
            reconcile=lambda j: {"state": states.RUNNING, "progress": {"file": "secret-name.glb"},
                                 "outputs": [{"id": "o"}]})], clock)
        create(service, user="alice")
        clock.now += 100
        items, _ = service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db1", "a1")
        assert items[0]["state"] == states.RUNNING
        assert items[0]["progress"] == {} and items[0]["outputs"] == []
        own, _ = service.list_jobs(ctx("alice"), 10, None)
        assert own[0]["progress"] == {"file": "secret-name.glb"} and own[0]["outputs"] == [{"id": "o"}]

    def test_a_job_the_caller_may_not_read_is_left_out_without_a_count(self, table):
        def only_bob(obj, act):
            return obj.get("object__type") != "job" or obj["jobOwnerUserId"] == "bob"
        service, enforcer = self._setup(table, only_bob)
        items, _ = service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")
        assert [i["ownerUserId"] for i in items] == ["bob"]

    def test_a_denied_kind_read_check_hides_the_job(self, table):
        def no_pipeline(obj, act):
            return obj.get("object__type") != "pipeline"
        service, enforcer = self._setup(table, no_pipeline)
        assert service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")[0] == []

    def test_unknown_kinds_and_refused_launches_are_never_shared(self, table):
        store = JobStore(table)
        service = make_service(table, [make_kind()])
        store.create(build_record(new_job_id(), "core.Removed", 1, "bob", states.QUEUED, {}, "db1",
                                  "a1", now=NOW))
        rejected = build_record(new_job_id(), "core.Test", 1, "bob", states.FAILED, {}, "db1", "a1",
                                now=NOW)
        rejected["stateReason"] = "launchRejected"
        store.create(rejected)
        assert service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db1", "a1")[0] == []


def test_the_view_never_carries_the_backend_reference(table):
    service = make_service(table, [make_kind()])
    job = create(service)
    assert "backendRef" not in json.dumps(service.get_job(ctx(), job["jobId"]))
    assert JobStore(table).get(job["jobId"])["backendRef"]["id"] == "run-1"
