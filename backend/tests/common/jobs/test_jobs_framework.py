# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The core Jobs framework against moto's DynamoDB: registry lanes, state machine, store, and the
service rules (owner binding, deny by default, generic errors, cancel, reconcile, paging, add-on
hiding). A test kind is registered only here; core ships none."""

import json

import boto3
import pytest
from moto import mock_aws
from pydantic import BaseModel, Extra

from common.jobs import states
from common.jobs.kinds import (
    CANCEL_ACCEPTED, CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, JobContext, JobKind, JobKindError,
    JobLaunchRejected, validate_kind,
)
from common.jobs.registry import build_registry, get_registry
from common.jobs.service import JobError, JobService, RECONCILE_MIN_AGE_SECONDS
from common.jobs.store import JobStore, build_record, is_valid_job_id, new_job_id, scope_key

pytestmark = pytest.mark.unit

NOW = 1_800_000_000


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
        launch=lambda job: {"backendRef": {"type": "internal", "id": "run-1"}},
        authorize=lambda ctx, p: [({"object__type": "asset", "databaseId": p.databaseId}, "GET")],
        cancel=lambda job: CANCEL_CANCELLED,
        scope=lambda p: (p.databaseId, p.assetId),
        redact_params=lambda p: {k: v for k, v in p.items() if k != "note"},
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
                                  for n in ("jobId", "ownerUserId", "scopeKey")],
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {"IndexName": "ByOwnerIndex", "Projection": {"ProjectionType": "ALL"},
                 "KeySchema": [{"AttributeName": "ownerUserId", "KeyType": "HASH"},
                               {"AttributeName": "jobId", "KeyType": "RANGE"}]},
                {"IndexName": "ByScopeIndex", "Projection": {"ProjectionType": "ALL"},
                 "KeySchema": [{"AttributeName": "scopeKey", "KeyType": "HASH"},
                               {"AttributeName": "jobId", "KeyType": "RANGE"}]},
            ])
        yield boto3.resource("dynamodb", region_name="us-east-1").Table("jobs")


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def make_service(table, kinds, clock=None):
    registry = {k.id: k for k in kinds}
    return JobService(JobStore(table), lambda: registry, clock=clock or Clock())


def ctx(user="alice", enforcer=None):
    return JobContext(user_id=user, enforcer=enforcer or FakeEnforcer())


def create(service, user="alice", kind="core.Test", enforcer=None, **params):
    body = {"databaseId": "db1", "assetId": "a1", **params}
    return service.create_job(ctx(user, enforcer), kind, body)[0]


class TestRegistry:
    def test_the_shipped_lanes_merge_and_offer_no_addon_kind_without_the_switch_list(self, monkeypatch):
        """Core and custom lanes ship empty. The add-on lane holds the Asset Data Catalog ROS 2 kinds, offered
        only when the switch list names their switch; with no list (a function that was not told) none is
        offered, so the registry fails closed."""
        from common.jobs import registry as registry_module

        monkeypatch.delenv("ADDON_FEATURES_ENABLED", raising=False)
        registry_module.reset_registry_cache()
        try:
            assert get_registry() == {}
            registry_module.reset_registry_cache()
            monkeypatch.setenv("ADDON_FEATURES_ENABLED", "ASSET_DATA_CATALOG_ROS2_CAMERA,OTHER")
            assert list(get_registry()) == ["addon.assetDataCatalog.ros2.camera"]
        finally:
            registry_module.reset_registry_cache()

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


class TestStore:
    def test_state_writes_are_conditional_and_terminal_is_final(self, table):
        store = JobStore(table)
        job = build_record(new_job_id(), "core.Test", 1, "alice", states.RUNNING, {}, "db1", "a1",
                           now=NOW)
        store.create(job)
        with pytest.raises(Exception):
            store.create(job)  # same id twice
        store.update(job["jobId"], states.OPEN_STATES, {"state": states.SUCCEEDED})
        from common.jobs.store import JobNotUpdated
        with pytest.raises(JobNotUpdated):
            store.update(job["jobId"], states.OPEN_STATES, {"state": states.FAILED})
        assert store.get(job["jobId"])["state"] == states.SUCCEEDED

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

    def test_an_expired_row_reads_as_gone(self, table):
        store = JobStore(table)
        job = build_record(new_job_id(), "core.Test", 1, "alice", states.QUEUED, {}, None, None, now=1)
        job["expiresAt"] = 5
        store.create(job)
        assert store.get(job["jobId"]) is None


class TestCreate:
    def test_a_job_is_created_for_the_caller_only(self, table):
        service = make_service(table, [make_kind()])
        job = create(service)
        stored = JobStore(table).get(job["jobId"])
        assert stored["ownerUserId"] == "alice" and stored["state"] == states.QUEUED
        assert "backendRef" not in job
        assert job["params"] == {"databaseId": "db1", "assetId": "a1"}  # redacted copy
        assert job["capabilities"]["canCancel"] is True

    def test_an_owner_in_the_params_is_refused(self, table):
        service = make_service(table, [make_kind()])
        with pytest.raises(JobError) as error:
            service.create_job(ctx(), "core.Test", {"databaseId": "d", "assetId": "a",
                                                    "ownerUserId": "bob"})
        assert error.value.status_code == 400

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
        for bad in ("text", ["a"], {"databaseId": "d", "assetId": "a", "note": "x" * 9000}):
            with pytest.raises(JobError) as error:
                service.create_job(ctx(), "core.Test", bad)
            assert error.value.status_code == 400

    def test_the_kind_authorization_decides_and_denies_generically(self, table):
        service = make_service(table, [make_kind()])
        deny = FakeEnforcer(allow=lambda obj, act: False)
        with pytest.raises(JobError) as error:
            create(service, enforcer=deny)
        assert (error.value.status_code, error.value.message) == (403, "Not Authorized")
        assert deny.calls[0][1] == "GET"
        assert JobStore(table).list_by_owner("alice", 10)[0] == []

    def test_a_failing_authorize_hook_denies(self, table):
        def boom(c, p):
            raise RuntimeError("x")
        service = make_service(table, [make_kind(authorize=boom)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 403

    def test_the_open_job_cap_is_enforced_per_user_and_kind(self, table):
        service = make_service(table, [make_kind(max_open_per_user=2), make_kind("core.Other")])
        create(service)
        create(service)
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 429
        create(service, user="bob")  # another user is not affected
        create(service, kind="core.Other")  # another kind is not affected

    def test_a_rejected_launch_writes_no_row(self, table):
        def full(job):
            raise JobLaunchRejected("Queue is full", 429)
        service = make_service(table, [make_kind(launch=full)])
        with pytest.raises(JobError) as error:
            create(service)
        assert (error.value.status_code, error.value.message) == (429, "Queue is full")
        assert JobStore(table).list_by_owner("alice", 10)[0] == []

    def test_a_failing_launch_is_a_generic_500(self, table):
        def boom(job):
            raise RuntimeError("secret detail")
        service = make_service(table, [make_kind(launch=boom)])
        with pytest.raises(JobError) as error:
            create(service)
        assert error.value.status_code == 500 and "secret" not in error.value.message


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
            service.list_jobs(ctx(), 10, None, database_id="db1")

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


class TestCancel:
    def test_cancel_ends_the_job_and_sets_retention(self, table):
        service = make_service(table, [make_kind(retention_days=3)])
        job = create(service)
        cancelled = service.cancel_job(ctx(), job["jobId"])
        stored = JobStore(table).get(job["jobId"])
        assert cancelled["state"] == states.CANCELLED
        assert stored["expiresAt"] == NOW + 3 * 86400 and stored["endedAt"] == NOW

    def test_an_accepted_stop_stays_open_until_reconcile_confirms(self, table):
        service = make_service(table, [make_kind(cancel=lambda j: CANCEL_ACCEPTED)])
        job = create(service)
        result = service.cancel_job(ctx(), job["jobId"])
        assert result["state"] == states.QUEUED and result["cancelRequestedAt"]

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

    def test_a_finish_during_the_stop_wins(self, table):
        holder = {}

        def cancel(job):
            JobStore(table).update(job["jobId"], states.OPEN_STATES, {"state": states.SUCCEEDED})
            return CANCEL_CANCELLED
        service = make_service(table, [make_kind(cancel=cancel)])
        job = create(service)
        with pytest.raises(JobError) as error:
            service.cancel_job(ctx(), job["jobId"])
        assert error.value.status_code == 409
        assert JobStore(table).get(job["jobId"])["state"] == states.SUCCEEDED, holder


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

    def test_a_terminal_answer_ends_the_job_with_retention(self, table):
        clock = Clock()
        service = make_service(table, [make_kind(retention_days=2, reconcile=lambda j: {
            "state": states.SUCCEEDED, "stateReason": "done.ok", "outputs": [{"id": "o1"}]})], clock)
        job = create(service)
        clock.now += 100
        view = service.get_job(ctx(), job["jobId"])
        stored = JobStore(table).get(job["jobId"])
        assert view["state"] == states.SUCCEEDED and stored["expiresAt"] == clock.now + 2 * 86400
        assert view["outputs"] == [{"id": "o1"}]

    @pytest.mark.parametrize("answer", [
        {"state": "BOGUS"}, {"state": states.QUEUED, "stateReason": "bad reason with spaces"},
        {"state": states.RUNNING, "progress": "text"}, {"outputs": [{"x": "y" * 5000}]}, "text",
    ])
    def test_an_invalid_answer_changes_nothing(self, table, answer):
        clock = Clock()
        service = make_service(table, [make_kind(reconcile=lambda j: answer)], clock)
        job = create(service)
        clock.now += 100
        assert service.get_job(ctx(), job["jobId"])["state"] == states.QUEUED

    def test_a_failing_reconcile_is_skipped(self, table):
        def boom(job):
            raise RuntimeError("x")
        clock = Clock()
        service = make_service(table, [make_kind(reconcile=boom)], clock)
        job = create(service)
        clock.now += 100
        assert service.get_job(ctx(), job["jobId"])["state"] == states.QUEUED

    def test_a_list_reconciles_at_most_a_bounded_number(self, table):
        clock = Clock()
        seen = []
        service = make_service(table, [make_kind(max_open_per_user=50, reconcile=lambda j: seen.append(1))],
                               clock)
        for _ in range(15):
            create(service)
        clock.now += 100
        service.list_jobs(ctx(), 100, None)
        assert len(seen) == 10


class TestSharedView:
    def _setup(self, table, allow):
        service = make_service(table, [make_kind(
            authorize_read=lambda c, job: [({"object__type": "asset", "databaseId": job["databaseId"]}, "GET")])])
        create(service, user="alice")
        create(service, user="bob")
        return service, FakeEnforcer(allow=allow)

    def test_both_ids_are_required(self, table):
        service, enforcer = self._setup(table, lambda o, a: True)
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", enforcer), 10, None, "db1", None)
        assert error.value.status_code == 400

    def test_a_caller_without_a_job_grant_is_refused(self, table):
        service, _ = self._setup(table, lambda o, a: True)
        with pytest.raises(JobError) as error:
            service.list_all_users(ctx("carol", FakeEnforcer(has_job=False)), 10, None, "db1", "a1")
        assert error.value.status_code == 403

    def test_every_job_needs_the_job_grant_and_the_kind_read_check(self, table):
        service, enforcer = self._setup(table, lambda o, a: True)
        items, _ = service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")
        assert {i["ownerUserId"] for i in items} == {"alice", "bob"}
        assert all(i["params"] == {} for i in items)  # another user's params are not shown
        assert all(i["capabilities"]["canCancel"] is False for i in items)

    def test_a_job_the_caller_may_not_read_is_left_out_without_a_count(self, table):
        def only_bob(obj, act):
            return obj.get("object__type") != "job" or obj["jobOwnerUserId"] == "bob"
        service, enforcer = self._setup(table, only_bob)
        items, _ = service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")
        assert [i["ownerUserId"] for i in items] == ["bob"]

    def test_a_denied_kind_read_check_hides_the_job(self, table):
        def no_asset(obj, act):
            return obj.get("object__type") == "job"
        service, enforcer = self._setup(table, no_asset)
        assert service.list_all_users(ctx("carol", enforcer), 10, None, "db1", "a1")[0] == []

    def test_unknown_kinds_are_never_shared(self, table):
        store = JobStore(table)
        service = make_service(table, [make_kind()])
        store.create(build_record(new_job_id(), "core.Removed", 1, "bob", states.QUEUED, {}, "db1",
                                  "a1", now=NOW))
        assert service.list_all_users(ctx("carol", FakeEnforcer()), 10, None, "db1", "a1")[0] == []


def test_the_view_never_carries_the_backend_reference(table):
    service = make_service(table, [make_kind()])
    job = create(service)
    assert "backendRef" not in json.dumps(service.get_job(ctx(), job["jobId"]))
    assert JobStore(table).get(job["jobId"])["backendRef"]["id"] == "run-1"
