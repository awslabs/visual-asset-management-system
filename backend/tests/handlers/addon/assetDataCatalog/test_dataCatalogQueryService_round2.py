# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Round 2 of the query lifecycle: the bytes a stopped query scanned are charged (M1), timeouts and connection errors
take the 503 path and never leak a slot or stop the reaper (M2), the time budget is real (M3), and the Lows of the
review (legacy ids, slot leaks, a lowered slot limit, final statistics)."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import (
    BotoCoreError, ConnectionClosedError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError)

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as compiler
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQuerySlots as slots

from .query_lifecycle_world import (
    A, NOW, USER, a4, a6, a7_delete, a7_get, body_of, client_error, make_world)

pytestmark = pytest.mark.unit

RUNTIME = svc.MAX_QUERY_RUNTIME_SECONDS
UNAVAILABLE = {"message": "Service unavailable"}
HOUR = slots.hour_bucket(NOW)

ERRORS = {
    "read-timeout": lambda: ReadTimeoutError(endpoint_url="https://athena.example"),
    "connect-timeout": lambda: ConnectTimeoutError(endpoint_url="https://athena.example"),
    "endpoint": lambda: EndpointConnectionError(endpoint_url="https://athena.example"),
    "closed": lambda: ConnectionClosedError(endpoint_url="https://athena.example"),
}
ERROR_IDS = sorted(ERRORS)
# Where the request stands when the call fails: before it left (nothing can be running) or after (it may be).
UNCERTAIN_IDS = ["read-timeout", "closed"]
NOT_SENT_IDS = ["connect-timeout", "endpoint"]


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(svc.time, "sleep", lambda seconds: None)
    with make_world(monkeypatch) as w:
        w.asset()
        yield w


def _used(world):
    return slots.read_user_bytes(world.queries, USER, HOUR)


def _held(world):
    return len(world.rows("SLOT#")) + len(world.rows("USERSLOT#"))


def _status(world, query_id):
    return world.run(a7_get(query_id))


# --------------------------------------------------------------------------------------------------------------
# M1: the bytes a stopped chunk scanned are charged
# --------------------------------------------------------------------------------------------------------------

def test_the_fake_reports_no_bytes_for_a_running_query_and_the_stop_figure_after_it_ends(world):
    _, query_id = world.start()
    execution_id = world.query_row(query_id)["athenaQueryExecutionIds"][0]
    world.athena.will_scan(execution_id, 300)
    assert world.athena.get_query_execution(execution_id)["QueryExecution"]["Statistics"] == {}  # running: none
    world.athena.stop_query_execution(execution_id)
    assert world.athena.get_query_execution(execution_id)["QueryExecution"]["Statistics"] == {"DataScannedInBytes": 300}


def test_a_cancelled_query_is_charged_what_it_scanned_before_the_stop(world):
    _, query_id = world.start()
    world.athena.will_scan(world.query_row(query_id)["athenaQueryExecutionIds"][0], 300)
    assert body_of(world.run(a7_delete(query_id)))["status"] == "CANCELLED"
    assert _used(world) == 300
    record = world.query_row(query_id)
    assert record["dataScannedInBytes"] == 300 and "dataScannedEstimated" not in record


def test_the_final_figure_is_read_again_until_the_stop_has_taken_effect(world):
    _, query_id = world.start()
    world.athena.will_scan(world.query_row(query_id)["athenaQueryExecutionIds"][0], 300)
    world.athena.stop_lag = 2  # the chunk still reports RUNNING for two more reads
    world.run(a7_delete(query_id))
    assert _used(world) == 300 and "dataScannedEstimated" not in world.query_row(query_id)


@pytest.mark.parametrize("how", ["cancel", "runtime-cap", "takeover"])
def test_every_way_a_chunk_is_stopped_charges_the_final_figure(world, how, monkeypatch):
    if how == "takeover":
        monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 1)
        monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 1)
    _, query_id = world.start()
    world.athena.will_scan(world.query_row(query_id)["athenaQueryExecutionIds"][0], 777)
    if how == "cancel":
        world.run(a7_delete(query_id))
    elif how == "runtime-cap":
        world.now = NOW + RUNTIME + 1
        _status(world, query_id)
    else:
        world.now = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 5
        world.start()
    assert _used(world) == 777


def test_a_failed_chunk_charges_its_live_siblings_final_figure(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    _, query_id = world.start(a6())
    first, second = world.query_row(query_id)["athenaQueryExecutionIds"]
    world.athena.set_state(first, "FAILED", scanned=5)
    world.athena.will_scan(second, 40)
    _status(world, query_id)
    assert _used(world) == 45


def test_an_unavailable_final_figure_charges_the_per_query_cutoff_and_says_so(world):
    _, query_id = world.start()
    world.athena.stop_lag = 10 ** 6  # the stop never shows within the bounded re-reads
    world.run(a7_delete(query_id))
    assert _used(world) == svc.BYTES_SCANNED_CUTOFF_PER_QUERY
    record = world.query_row(query_id)
    assert record["dataScannedEstimated"] is True and record["dataScannedInBytes"] == svc.BYTES_SCANNED_CUTOFF_PER_QUERY
    assert world.athena.reads <= 1 + svc.FINAL_STATISTICS_ROUNDS + 1  # bounded re-reads, never a loop


def test_a_start_then_cancel_loop_cannot_run_free(world, monkeypatch):
    monkeypatch.setattr(svc, "BYTES_SCANNED_CUTOFF_PER_QUERY", 10)
    monkeypatch.setattr(svc, "MAX_BYTES_SCANNED_PER_USER_PER_HOUR", 25)
    world.athena.stop_lag = 10 ** 6
    answers = []
    for _ in range(5):
        response = world.run(a4())
        answers.append(response["statusCode"])
        if response["statusCode"] == 200:
            world.run(a7_delete(body_of(response)["queryId"]))
    assert answers == [200, 200, 200, 429, 429]
    assert _used(world) == 30


def test_a_queued_chunk_that_was_cancelled_before_it_ran_scanned_nothing(world):
    _, query_id = world.start()
    execution_id = world.query_row(query_id)["athenaQueryExecutionIds"][0]
    world.athena.executions[execution_id]["state"] = "QUEUED"
    world.run(a7_delete(query_id))
    assert _used(world) == 0 and "dataScannedEstimated" not in world.query_row(query_id)


def test_a_statistic_that_stays_missing_for_a_running_chunk_is_estimated_not_zero(world):
    _, query_id = world.start()
    execution_id = world.query_row(query_id)["athenaQueryExecutionIds"][0]
    real = world.athena.get_query_execution

    def without_statistics(QueryExecutionId):
        answer = real(QueryExecutionId)
        answer["QueryExecution"]["Statistics"] = {}
        return answer

    with patch.object(world.athena, "get_query_execution", side_effect=without_statistics):
        world.run(a7_delete(query_id))
    assert execution_id and _used(world) == svc.BYTES_SCANNED_CUTOFF_PER_QUERY


# --------------------------------------------------------------------------------------------------------------
# L1 of the smoke: runtime statistics that are not ready at the terminal write
# --------------------------------------------------------------------------------------------------------------

def test_missing_row_counts_are_read_again_and_stored_when_ready(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=1)
    world.athena.stats_missing = 2
    world.athena.output_rows = 20
    _status(world, query_id)
    assert [int(n) for n in world.query_row(query_id)["chunkOutputRows"]] == [20]
    assert world.athena.stats_reads == 3


def test_row_counts_that_never_come_are_logged_and_the_terminal_state_is_still_written(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=1)
    world.athena.stats_missing = 10 ** 6
    with patch.object(svc, "logger", MagicMock()) as spy:
        assert body_of(_status(world, query_id))["status"] == "SUCCEEDED"
    assert "chunkOutputRows" not in world.query_row(query_id)
    assert world.athena.stats_reads == svc.RUNTIME_STATISTICS_ATTEMPTS
    assert any("row counts" in str(call.args[0]) for call in spy.warning.call_args_list)


# --------------------------------------------------------------------------------------------------------------
# M2: timeouts and connection errors
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_reading_athena_answers_503_and_records_nothing(world, kind):
    _, query_id = world.start()
    world.athena.inject["get"] = [ERRORS[kind]()]
    response = _status(world, query_id)
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.query_row(query_id)["status"] == "QUEUED" and len(world.rows("SLOT#")) == 1


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_stopping_a_query_answers_503_and_changes_nothing(world, kind):
    _, query_id = world.start()
    world.athena.inject["stop"] = [ERRORS[kind]()]
    response = world.run(a7_delete(query_id))
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.query_row(query_id)["status"] == "QUEUED"
    assert body_of(world.run(a7_delete(query_id)))["status"] == "CANCELLED"


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_reading_the_runtime_statistics_does_not_hold_back_the_end_state(world, kind):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=3)
    world.athena.inject["stats"] = [ERRORS[kind]()] * svc.RUNTIME_STATISTICS_ATTEMPTS
    assert body_of(_status(world, query_id))["status"] == "SUCCEEDED"
    assert "chunkOutputRows" not in world.query_row(query_id)


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_start_that_timed_out_is_repeated_once_with_the_same_token(world, kind):
    world.athena.inject["start"] = [ERRORS[kind]()]
    response, query_id = world.start()
    assert world.athena.start_calls == 2 and len(world.athena.executions) == 1
    assert world.query_row(query_id)["athenaQueryExecutionIds"] == list(world.athena.executions)
    assert body_of(response)["status"] == "QUEUED"


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_start_athena_accepted_whose_answer_was_lost_does_not_start_a_second_query(world, kind):
    world.athena.accept_without_answering(ERRORS[kind]())
    _, query_id = world.start()
    assert len(world.athena.executions) == 1 and world.athena.start_calls == 2
    assert world.query_row(query_id)["athenaQueryExecutionIds"] == list(world.athena.executions)


@pytest.mark.parametrize("kind", UNCERTAIN_IDS)
def test_a_start_lost_twice_is_503_and_keeps_the_record_for_the_reaper(world, kind):
    world.athena.inject["start"] = [ERRORS[kind](), ERRORS[kind]()]
    response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    (query_id,) = world.query_ids()
    record = world.query_row(query_id)
    assert record["chunkCount"] == 1 and record["athenaQueryExecutionIds"] == []
    assert len(world.rows("SLOT#")) == 1 and len(world.rows("USERSLOT#")) == 1  # held: Athena may be running it
    # Before the runtime cap the record is not finished; the reaper ends it at the cap and the slots go.
    assert svc.lambda_handler({"operation": "reapQueries"}, None)["ended"] == 0
    world.now = NOW + RUNTIME + 1
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["ended"] == 1 and _held(world) == 0
    assert world.query_row(query_id)["status"] == "CANCELLED" and world.query_row(query_id)["cancelReason"] == "runtime"


def test_a_query_missing_a_chunk_is_never_recorded_as_finished(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    world.athena.inject["start"] = [None, ReadTimeoutError(endpoint_url="u"), ReadTimeoutError(endpoint_url="u")]
    assert world.run(a6())["statusCode"] == 503
    (query_id,) = world.query_ids()
    (known,) = world.query_row(query_id)["athenaQueryExecutionIds"]
    world.athena.set_state(known, "SUCCEEDED", scanned=9)
    svc.lambda_handler({"operation": "reapQueries"}, None)
    assert world.query_row(query_id)["status"] == "QUEUED"
    world.now = NOW + RUNTIME + 1
    svc.lambda_handler({"operation": "reapQueries"}, None)
    record = world.query_row(query_id)
    assert record["status"] == "CANCELLED" and _used(world) == 9 and _held(world) == 0


def test_the_owner_can_cancel_a_query_whose_start_was_lost(world):
    world.athena.inject["start"] = [ReadTimeoutError(endpoint_url="u")] * 2
    world.run(a4())
    (query_id,) = world.query_ids()
    assert body_of(world.run(a7_delete(query_id))) == {"queryId": query_id, "status": "CANCELLED"}
    assert _held(world) == 0


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_on_the_query_table_answers_503_and_holds_nothing(world, kind):
    with patch.object(world.queries, "get_item", side_effect=ERRORS[kind]()):
        assert world.run(a4())["statusCode"] == 503  # the bytes budget read
    assert _held(world) == 0 and world.athena.started == []
    real = world.queries.put_item

    def timing_out(**kwargs):
        if kwargs["Item"]["queryKey"].startswith("QUERY#"):
            raise ERRORS[kind]()
        return real(**kwargs)

    with patch.object(world.queries, "put_item", side_effect=timing_out):
        response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert _held(world) == 0 and world.query_ids() == []


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_slot_write_that_timed_out_is_freed_and_answers_503(world, kind):
    real = world.queries.put_item
    state = {"first": True}

    def lands_then_times_out(**kwargs):
        if state["first"] and kwargs["Item"]["queryKey"].startswith("USERSLOT#"):
            state["first"] = False
            real(**kwargs)  # the write landed, the answer was lost
            raise ERRORS[kind]()
        return real(**kwargs)

    with patch.object(world.queries, "put_item", side_effect=lands_then_times_out):
        response = world.run(a4())
    assert response["statusCode"] == 503 and _held(world) == 0


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_reading_the_status_record_answers_503(world, kind):
    _, query_id = world.start()
    with patch.object(world.queries, "get_item", side_effect=ERRORS[kind]()):
        assert _status(world, query_id)["statusCode"] == 503


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_in_glue_answers_503(world, kind):
    with patch.object(world.glue, "get_table", side_effect=ERRORS[kind]()):
        response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE and _held(world) == 0


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_reading_the_schema_file_answers_503(world, kind):
    world.table(A, "sensor")
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    with patch.object(world.s3, "get_object", side_effect=ERRORS[kind]()):
        response = world.run(a4(body))
    assert response["statusCode"] == 503 and _held(world) == 0


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_reading_an_asset_row_answers_503_through_the_handler_net(world, kind):
    with patch.object(svc, "get_asset_record", side_effect=ERRORS[kind]()):
        response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_timeout_in_the_terminal_write_is_repeated_and_counted_once(world, kind):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=40)
    client = world.queries.meta.client
    real = client.transact_write_items
    calls = []

    def lands_then_times_out(**kwargs):
        calls.append(1)
        result = real(**kwargs)  # the write landed; the answer was lost
        if len(calls) == 1:
            raise ERRORS[kind]()
        return result

    with patch.object(client, "transact_write_items", side_effect=lands_then_times_out):
        assert body_of(_status(world, query_id))["status"] == "SUCCEEDED"
    assert len(calls) == 2 and _used(world) == 40 and _held(world) == 0


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_a_terminal_write_that_keeps_timing_out_is_503_and_writes_nothing_twice(world, kind):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=40)
    with patch.object(world.queries.meta.client, "transact_write_items", side_effect=ERRORS[kind]()):
        assert _status(world, query_id)["statusCode"] == 503
    assert world.query_row(query_id)["status"] == "QUEUED" and _used(world) == 0
    assert body_of(_status(world, query_id))["status"] == "SUCCEEDED" and _used(world) == 40


@pytest.mark.parametrize("kind", ERROR_IDS)
def test_one_timeout_never_aborts_the_reaper_pass(world, kind, monkeypatch):
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 3)
    ids = []
    for index in range(3):
        world.claims = {"tokens": [f"user{index}"], "roles": []}
        ids.append(world.start()[1])
    world.now = NOW + RUNTIME + 1
    first_execution = world.query_row(ids[0])["athenaQueryExecutionIds"][0]
    real = world.athena.get_query_execution

    def flaky(QueryExecutionId):
        if QueryExecutionId == first_execution:
            raise ERRORS[kind]()
        return real(QueryExecutionId=QueryExecutionId)

    with patch.object(world.athena, "get_query_execution", side_effect=lambda QueryExecutionId: flaky(QueryExecutionId)):
        counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["failed"] == 1 and counts["ended"] == 2
    assert [world.query_row(i)["status"] for i in ids] == ["QUEUED", "CANCELLED", "CANCELLED"]


def test_the_reaper_survives_an_unreadable_slot_table_and_a_query_it_cannot_read(world):
    world.start()
    with patch.object(svc, "batch_get_items", side_effect=ReadTimeoutError(endpoint_url="u")):
        counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["failed"] == 1
    with patch.object(svc, "_get_query_record", side_effect=ReadTimeoutError(endpoint_url="u")):
        counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["failed"] == 1 and len(world.rows("SLOT#")) == 1


def test_every_botocore_error_class_in_the_family_is_a_503_not_a_500(world):
    class Odd(BotoCoreError):
        fmt = "odd"

    with patch.object(svc, "get_asset_record", side_effect=Odd()):
        assert world.run(a4())["statusCode"] == 503


# --------------------------------------------------------------------------------------------------------------
# M3: the time budget
# --------------------------------------------------------------------------------------------------------------

def test_the_worst_case_is_summed_from_the_client_configurations_and_stays_under_the_limit():
    for config in (svc._athena_read_config, svc._athena_start_config, svc._dependency_config):
        assert config.connect_timeout and config.read_timeout
        # a blackholed connect to every known address ends before the call cap does
        assert svc.MAX_ENDPOINT_ADDRESSES * config.connect_timeout < svc.CALL_CAP_SECONDS
        assert config.retries["total_max_attempts"] <= 2
    assert svc.WORST_CALL_SECONDS == max(svc._worst_call_seconds(svc._athena_read_config),
                                         svc._worst_call_seconds(svc._dependency_config), svc.S3_CALL_SECONDS)
    # One call in flight when the budget ends, the cleanup budget, one cleanup call in flight when it ends, and the
    # audit flush at the end of the request.
    assert svc.WORST_REQUEST_SECONDS == (svc.REQUEST_BUDGET_SECONDS + svc.WORST_CALL_SECONDS
                                         + svc.CLEANUP_BUDGET_SECONDS + svc.WORST_CALL_SECONDS
                                         + svc.AUDIT_FLUSH_SECONDS)
    assert svc.WORST_REQUEST_SECONDS + 2 <= svc.LAMBDA_AND_API_LIMIT_SECONDS == 29
    assert svc.REAPER_BUDGET_SECONDS + 2 * svc.WORST_CALL_SECONDS + 2 <= svc.LAMBDA_AND_API_LIMIT_SECONDS


def test_the_live_clients_carry_those_configurations():
    assert svc.dynamodb.meta.client.meta.config.connect_timeout == svc._dependency_config.connect_timeout
    assert svc.dynamodb.meta.client.meta.config.read_timeout == svc._dependency_config.read_timeout
    assert svc.glue_client.meta.config.read_timeout == svc._dependency_config.read_timeout
    assert svc.athena.meta.config.read_timeout == svc._athena_read_config.read_timeout
    assert svc.athena_start.meta.config.retries["total_max_attempts"] == 1


def test_the_slot_loop_checks_the_deadline_between_rows(world):
    for index in range(5):  # every deployment slot is held, so the loop must walk the rows
        slots.acquire_slots(world.queries, f"h{index}", f"other{index}", max_concurrent=5, max_per_user=2,
                            max_runtime_seconds=RUNTIME, now=NOW, on_expired=lambda owner: None)
    held_before = _held(world)
    seen = []

    def check():
        seen.append(1)
        if len(seen) >= 3:
            raise svc.UpstreamUnavailable("deadline")

    with pytest.raises(svc.UpstreamUnavailable):
        slots.acquire_slots(world.queries, "q1", USER, max_concurrent=5, max_per_user=2, max_runtime_seconds=RUNTIME,
                            now=NOW, on_expired=lambda owner: None, check=check)
    assert len(seen) == 3
    assert _held(world) == held_before  # the user slot taken before the deadline is released


def test_a_request_that_runs_out_of_time_in_the_slot_loop_is_503_and_holds_nothing(world, monkeypatch):
    for index in range(svc.MAX_CONCURRENT_QUERIES):
        slots.acquire_slots(world.queries, f"h{index}", f"other{index}", max_concurrent=svc.MAX_CONCURRENT_QUERIES,
                            max_per_user=2, max_runtime_seconds=RUNTIME, now=NOW, on_expired=lambda owner: None)
    held_before = _held(world)
    ticks = {"n": 0}

    class Slow:
        def __init__(self, seconds):
            self.cleanup = seconds == svc.CLEANUP_BUDGET_SECONDS

        def expired(self):
            return False

        def remaining(self):
            return 5.0

        def check(self):
            if not self.cleanup:
                ticks["n"] += 1
                if ticks["n"] > 4:
                    raise svc.UpstreamUnavailable("deadline")

    monkeypatch.setattr(svc, "_Deadline", Slow)
    response = world.run(a4())
    assert response["statusCode"] == 503 and _held(world) == held_before


def test_the_cleanup_has_one_budget_for_all_its_steps_not_one_per_chunk(world):
    lease = slots.acquire_slots(world.queries, "q9", USER, max_concurrent=5, max_per_user=2, max_runtime_seconds=RUNTIME,
                                now=NOW, on_expired=lambda owner: None)
    ids = [f"ex-{i}" for i in range(5)]
    for execution_id in ids:
        world.athena.executions[execution_id] = {"state": "RUNNING", "reason": "", "scanned": 0, "will_scan": 0}

    class Budget:
        def __init__(self, seconds):
            pass

        def expired(self):
            return bool(world.athena.stopped)  # the three state steps and one stop run, then the budget is gone

        def check(self):
            if self.expired():
                raise svc.UpstreamUnavailable("deadline")

    with patch.object(svc, "_Deadline", Budget):
        svc._abandon("q9", lease, ids)
    assert len(world.athena.stopped) == 1
    assert _held(world) == 0  # the state steps ran first: nothing is held


def test_the_state_steps_of_the_cleanup_run_even_when_stopping_a_chunk_fails(world):
    lease = slots.acquire_slots(world.queries, "q8", USER, max_concurrent=5, max_per_user=2, max_runtime_seconds=RUNTIME,
                                now=NOW, on_expired=lambda owner: None)
    world.athena.executions["ex-0"] = {"state": "RUNNING", "reason": "", "scanned": 0, "will_scan": 0}
    world.athena.inject["stop"] = [ReadTimeoutError(endpoint_url="u")]
    svc._abandon("q8", lease, ["ex-0"])
    assert _held(world) == 0


def test_a_hung_schema_read_is_given_up_after_its_own_limit(world, monkeypatch):
    world.table(A, "sensor")
    monkeypatch.setattr(svc, "S3_CALL_SECONDS", 0.05)
    hang = MagicMock(side_effect=lambda **kwargs: threading.Event().wait(0.5))
    monkeypatch.setattr(world.s3, "get_object", hang)
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    started = time.monotonic()
    response = world.run(a4(body))
    assert response["statusCode"] == 503 and time.monotonic() - started < 0.45 + 0.4
    assert _held(world) == 0


def test_the_status_path_stops_calling_athena_when_its_budget_is_gone(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    world.asset("a3")
    _, query_id = world.start(a6())
    reads_before = world.athena.reads

    class Budget:
        def __init__(self, seconds):
            pass

        def expired(self):
            return world.athena.reads > reads_before  # one chunk was read, then the time is gone

        def remaining(self):
            return 0.0 if self.expired() else 5.0

        def check(self):
            if self.expired():
                raise svc.UpstreamUnavailable("deadline")

    monkeypatch.setattr(svc, "_Deadline", Budget)
    assert _status(world, query_id)["statusCode"] == 503
    assert world.athena.reads - reads_before == 1  # the second chunk was not read


# --------------------------------------------------------------------------------------------------------------
# Lows
# --------------------------------------------------------------------------------------------------------------

def test_an_asset_id_with_a_hash_is_a_clean_400_not_a_500(world):
    world.asset("legacy#1", table_row=False, catalogued=False)
    response = world.run(a4(asset="legacy#1"))
    assert response["statusCode"] == 400  # the path-id validator refuses it before the handler reads anything
    assert world.athena.started == [] and _held(world) == 0


def test_the_hash_check_answers_the_not_enabled_400_when_the_id_reaches_the_handler(world):
    row = world.asset("legacy#2", table_row=False, catalogued=False)
    with patch.object(svc, "validate", return_value=(True, "")):
        response = world.run(a4(asset="legacy#2"))
    assert row and response["statusCode"] == 400
    assert body_of(response) == {"message": "Asset is not set for Data Catalog",
                                 "code": "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"}
    assert world.athena.started == [] and _held(world) == 0


@pytest.mark.parametrize("asset_id", ["has space", "a,b", "o'brien", "caf\u00e9-\u00fc\u00f1\u00ed", "plain-id"])
def test_legacy_asset_ids_without_a_hash_start_a_query(world, asset_id):
    world.asset(asset_id)
    with patch.object(svc, "validate", return_value=(True, "")):
        response = world.run(a4(asset=asset_id))
    assert response["statusCode"] == 200, response["body"]
    assert len(world.athena.started) == 1


def test_an_unexpected_raise_between_the_slots_and_the_record_frees_them(world):
    with patch.object(svc, "_query_record", side_effect=RuntimeError("boom")):
        response = world.run(a4())
    assert response["statusCode"] == 500 and _held(world) == 0 and world.query_ids() == []


def test_slots_left_by_a_killed_start_are_freed_by_lease_expiry_and_the_reaper(world):
    """A Lambda killed between the slots and the record leaves slot rows with no query record: the reaper frees the
    deployment slot once its lease has expired, and the user slot is taken over by the user's next start."""
    slots.acquire_slots(world.queries, "killed", USER, max_concurrent=svc.MAX_CONCURRENT_QUERIES,
                        max_per_user=svc.MAX_CONCURRENT_QUERIES_PER_USER, max_runtime_seconds=RUNTIME, now=NOW,
                        on_expired=lambda owner: None)
    world.now = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 1
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["released"] == 1 and len(world.rows("SLOT#")) == 0
    assert world.run(a4())["statusCode"] == 200  # the expired user slot is taken over


def test_rows_above_a_lowered_slot_limit_are_still_observed_and_freed(world, monkeypatch):
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 20)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 20)
    queries = [world.start()[1] for _ in range(8)]
    above = [q for q in queries if slots_index(world.query_row(q)["slotKey"]) >= 5]
    if not above:  # make the case certain whatever the random order was
        record = world.query_row(queries[0])
        world.queries.delete_item(Key={"queryKey": record["slotKey"]})
        world.queries.put_item(Item={"queryKey": "SLOT#12", "leaseOwnerQueryId": queries[0],
                                     "leaseExpiresAt": NOW + 10 ** 6, "expiresAt": NOW + 10 ** 7})
        world.queries.update_item(Key={"queryKey": f"QUERY#{queries[0]}"}, UpdateExpression="SET slotKey = :k",
                                  ExpressionAttributeValues={":k": "SLOT#12"})
        above = [queries[0]]
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 5)  # lowered after the queries started
    world.athena.set_all("SUCCEEDED", scanned=11)
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["aboveLimit"] >= 1
    for query_id in above:
        assert world.query_row(query_id)["status"] == "SUCCEEDED"
    assert len(world.rows("SLOT#")) == 0
    assert _used(world) == 11 * len(queries)


def slots_index(key):
    return int(key[len(slots.SLOT_PREFIX):])


def test_a_new_start_never_uses_a_slot_above_the_limit(world, monkeypatch):
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 2)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 2)
    world.start()
    world.start()
    assert sorted(item["queryKey"] for item in world.rows("SLOT#")) == ["SLOT#0", "SLOT#1"]
