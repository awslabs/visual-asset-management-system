# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A start refused for too many concurrent queries first frees the user's queries that Athena has finished.

The slot rows are written by the real slot writer (through real starts) in a moto table; Athena is a fake that
returns terminal and running states."""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQuerySlots as slots
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

from .query_lifecycle_world import CLAIMS, OTHER_CLAIMS, USER, a4, a6, body_of, make_world

pytestmark = pytest.mark.unit

CAP_USER = svc.MAX_CONCURRENT_QUERIES_PER_USER


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.asset()
        yield w


def _fill(world):
    """The user's slots, all held by real started queries."""
    return [world.start()[1] for _ in range(CAP_USER)]


def _execution_of(world, query_id):
    return world.query_row(query_id)["athenaQueryExecutionIds"][0]


def _user_slots(world):
    return [r for r in world.rows("USERSLOT#") if f"#{USER}#" in r["queryKey"]]


def test_a_finished_query_whose_page_was_left_frees_its_slot_for_the_next_start(world):
    ids = _fill(world)
    world.athena.set_state(_execution_of(world, ids[0]), "SUCCEEDED", scanned=10)
    response = world.run(a4())
    assert response["statusCode"] == 200, response["body"]
    assert world.query_row(ids[0])["status"] == "SUCCEEDED"  # recorded, with its bytes, not just released
    assert world.query_row(ids[1])["status"] == "QUEUED"
    assert len(_user_slots(world)) == CAP_USER


@pytest.mark.parametrize("state", ["SUCCEEDED", "FAILED", "CANCELLED"])
def test_every_terminal_athena_state_frees_the_slot(world, state):
    ids = _fill(world)
    world.athena.set_all(state)
    assert world.run(a4())["statusCode"] == 200
    assert all(world.query_row(i)["status"] in ("SUCCEEDED", "FAILED", "CANCELLED") for i in ids)


def test_two_running_queries_still_refuse_with_the_hint(world):
    ids = _fill(world)
    response = world.run(a4())
    assert response["statusCode"] == 429 and response["headers"]["Retry-After"] == "5"
    assert body_of(response)["retryAfterSeconds"] == 5
    assert all(world.query_row(i)["status"] == "QUEUED" for i in ids)
    assert len(_user_slots(world)) == CAP_USER


def test_the_reconcile_reads_at_most_the_users_queries(world):
    _fill(world)
    before = world.athena.reads
    world.run(a4())
    assert world.athena.reads - before <= CAP_USER


def test_a_slot_of_another_user_is_not_touched(world):
    world.claims = OTHER_CLAIMS
    other_id = world.start()[1]
    world.claims = CLAIMS
    world.athena.set_all("SUCCEEDED")  # the other user's query has finished too
    ids = _fill(world)
    world.athena.set_state(_execution_of(world, ids[0]), "SUCCEEDED")
    assert world.run(a4())["statusCode"] == 200
    assert world.query_row(other_id)["status"] == "QUEUED"  # only the starter's own queries are reconciled
    assert [r for r in world.rows("USERSLOT#") if "#u2#" in r["queryKey"]]


def test_a_start_in_progress_without_execution_ids_is_never_ended(world):
    ids = _fill(world)
    world.queries.update_item(Key={"queryKey": f"QUERY#{ids[0]}"},
                              UpdateExpression="REMOVE athenaQueryExecutionIds")
    world.athena.set_state(_execution_of(world, ids[1]), "RUNNING")
    assert world.run(a4())["statusCode"] == 429
    assert world.query_row(ids[0])["status"] == "QUEUED"


def test_an_athena_outage_during_the_reconcile_keeps_the_refusal(world):
    _fill(world)
    world.athena.fail_reads = "ThrottlingException"
    response = world.run(a4())
    assert response["statusCode"] == 429
    assert len(_user_slots(world)) == CAP_USER


def test_the_deployment_cap_is_still_enforced_after_a_reconcile(world):
    for index in range(svc.MAX_CONCURRENT_QUERIES):
        slots.acquire_slots(world.queries, f"held{index}", f"other{index}", max_concurrent=svc.MAX_CONCURRENT_QUERIES,
                            max_per_user=2, max_runtime_seconds=svc.MAX_QUERY_RUNTIME_SECONDS, now=world.now,
                            on_expired=lambda owner: None)
    assert world.run(a4())["statusCode"] == 429
    assert world.athena.started == []


def test_the_reaper_records_and_releases_a_finished_query(world):
    ids = _fill(world)
    world.athena.set_state(_execution_of(world, ids[0]), "FAILED")
    counts = svc.reap_queries(world.now)
    assert counts["ended"] == 1
    assert world.query_row(ids[0])["status"] == "FAILED"
    assert len(_user_slots(world)) == CAP_USER - 1


def test_a_failed_release_of_one_slot_does_not_leave_the_other_held(world, monkeypatch):
    qid = world.start()[1]
    record = world.query_row(qid)
    real = slots.release_slots

    def flaky(table, query_id, keys):
        if keys and keys[0] == record["slotKey"]:
            raise slots.SlotsUnavailable("slotRelease")
        return real(table, query_id, keys)

    monkeypatch.setattr(svc.slots, "release_slots", flaky)
    svc._release_record_slots(world.queries, record)
    assert world.queries.get_item(Key={"queryKey": record["userSlotKey"]}).get("Item") is None
    assert world.queries.get_item(Key={"queryKey": record["slotKey"]}).get("Item") is not None


def test_a_database_start_of_a_user_at_the_cap_is_refused_before_the_scope_is_built(world, monkeypatch):
    _fill(world)

    def not_built(*args, **kwargs):
        raise AssertionError("the scope of the database must not be enumerated for a refused start")

    monkeypatch.setattr(svc, "build_database_scope", not_built)
    response = world.run(a6())
    assert response["statusCode"] == 429 and response["headers"]["Retry-After"] == "5"
    assert body_of(response)["code"] == "DATA_CATALOG_CONCURRENCY_LIMIT"
    assert world.athena.started == [] or len(world.athena.started) == CAP_USER


def test_a_database_start_frees_finished_queries_before_it_decides_to_refuse(world, monkeypatch):
    ids = _fill(world)
    world.athena.set_all("SUCCEEDED")
    built = []
    real = svc.build_database_scope
    monkeypatch.setattr(svc, "build_database_scope", lambda *a, **k: built.append(1) or real(*a, **k))
    response = world.run(a6())
    assert built, "a user whose queries finished is not refused early"
    assert response["statusCode"] != 429
    assert all(world.query_row(i)["status"] == "SUCCEEDED" for i in ids)


def test_a_start_that_ran_out_of_time_before_its_slots_is_a_retryable_429_not_a_503(world, monkeypatch):
    armed = []

    class _Marker:
        def __getattr__(self, name):
            return getattr(__import__("uuid"), name)

        def uuid4(self):
            armed.append(1)           # the launch has begun: the plan is built, no slot is taken yet
            return __import__("uuid").uuid4()

    real_check = svc._Deadline.check

    def check(self):
        if armed:
            raise svc.UpstreamUnavailable("deadline")
        real_check(self)

    monkeypatch.setattr(svc, "uuid", _Marker())
    monkeypatch.setattr(svc._Deadline, "check", check)
    response = world.run(a4())
    assert response["statusCode"] == 429 and response["headers"]["Retry-After"] == "5"
    assert world.athena.started == [] and _user_slots(world) == []
