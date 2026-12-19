# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The time bound of the query handler, proven on the real call sequence and not by adding constants.

A fake clock replaces the handler's clock. Every call the handler makes to DynamoDB, Glue, Athena and the schema
read is wrapped so that it takes its WORST time on that clock (the sum of the client's timeouts and attempts,
computed here from the client configurations) and either succeeds or times out. Each path of the handler then runs
for real (start, status, cancel, takeover, a failed start, the reaper) and the clock says how long it took. A call
the handler adds without the deadline gate, or a retry loop without a check, makes a path longer than the model
allows, and these tests fail. The last test disables the gate and shows that the harness sees the difference."""

import itertools

import pytest
from botocore.exceptions import ReadTimeoutError

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as compiler
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQuerySlots as slots

from .query_lifecycle_world import A, D, NOW, USER, a4, a6, a7_delete, a7_get, a8, a9, make_world

pytestmark = pytest.mark.unit

LIMIT = 29.0
RUNTIME = svc.MAX_QUERY_RUNTIME_SECONDS

# What one call costs at worst, from the clients' own configuration (not from the model's constants).
def _call_cost(config):
    """Every known address blackholed on every attempt, DNS aside, held to the call cap."""
    attempts = config.retries["total_max_attempts"]
    return min(svc.CALL_CAP_SECONDS, attempts * (svc.MAX_ENDPOINT_ADDRESSES * config.connect_timeout
                                                 + config.read_timeout) + (attempts - 1) * 1.0)


DEPENDENCY_CALL = _call_cost(svc._dependency_config)
ATHENA_CALL = _call_cost(svc._athena_read_config)
SCHEMA_CALL = svc.S3_CALL_SECONDS


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Timed:
    """A dependency whose every call takes ``cost * factor`` seconds of the fake clock while ``active``. A call whose
    name is in ``timeouts`` (or every call when ``timeouts`` is ``"all"``) ends in a read timeout, as a dependency
    that does not answer does."""

    def __init__(self, target, clock, cost, switch):
        self._target, self._clock, self._cost, self._switch = target, clock, cost, switch

    def __getattr__(self, name):
        value = getattr(self._target, name)
        if callable(value):
            def timed(*args, **kwargs):
                if self._switch["active"]:
                    self._clock.advance(self._cost * self._switch["factor"])
                    timeouts = self._switch["timeouts"]
                    if timeouts == "all" or name in timeouts:
                        raise ReadTimeoutError(endpoint_url="https://dependency.example")
                return value(*args, **kwargs)
            return timed
        if isinstance(value, (str, bytes, int, float, bool, type(None), dict, list, tuple, set, frozenset)):
            return value
        return Timed(value, self._clock, self._cost, self._switch)


@pytest.fixture
def harness(monkeypatch):
    with make_world(monkeypatch) as world:
        world.asset()
        clock = Clock()
        switch = {"active": False, "factor": 1.0, "timeouts": ()}
        monkeypatch.setattr(svc, "_monotonic", clock)
        monkeypatch.setattr(svc.time, "sleep", lambda seconds: clock.advance(seconds))
        for name, raw, cost in (
                ("query_table", world.queries, DEPENDENCY_CALL), ("asset_table", world.assets, DEPENDENCY_CALL),
                ("buckets_table", world.buckets, DEPENDENCY_CALL), ("catalog_state_table", world.catalog, DEPENDENCY_CALL),
                ("dynamodb", world.ddb, DEPENDENCY_CALL), ("glue_client", world.glue, DEPENDENCY_CALL),
                ("athena", world.athena, ATHENA_CALL), ("athena_start", world.athena, ATHENA_CALL)):
            monkeypatch.setattr(svc, name, svc.gated(Timed(raw, clock, cost, switch)))

        def bounded(call, seconds):
            if switch["active"]:
                clock.advance(SCHEMA_CALL * switch["factor"])
                if switch["timeouts"]:
                    raise svc.UpstreamUnavailable("timeout")
            return call()

        monkeypatch.setattr(svc, "_bounded", bounded)
        world.clock, world.switch = clock, switch
        yield world


def _run(world, request, *, factor=1.0, timeouts=()):
    world.switch.update(active=True, factor=factor, timeouts=timeouts)
    started = world.clock.now
    try:
        response = world.run(request)
    finally:
        world.switch["active"] = False
    return response, world.clock.now - started


def _reap(world, *, factor=1.0, timeouts=()):
    world.switch.update(active=True, factor=factor, timeouts=timeouts)
    started = world.clock.now
    try:
        svc.lambda_handler({"operation": "reapQueries"}, None)
    finally:
        world.switch["active"] = False
    return world.clock.now - started


FACTORS = [1.0, 0.5, 0.2, 0.1, 0.05]
FAILURES = ["slow", "all-timeout", "writes-timeout"]
WRITES = ("put_item", "update_item", "delete_item", "transact_write_items", "start_query_execution",
          "stop_query_execution")


def _timeouts(kind):
    return {"slow": (), "all-timeout": "all", "writes-timeout": WRITES}[kind]


def _assert_within_model(elapsed, path):
    assert elapsed <= svc.WORST_REQUEST_SECONDS + 1e-9, f"{path}: {elapsed:.1f} s over the modelled {svc.WORST_REQUEST_SECONDS} s"
    assert elapsed + svc.COLD_START_MARGIN_SECONDS <= LIMIT, f"{path}: {elapsed:.1f} s leaves no cold start margin"


def test_the_model_holds_the_limit_with_the_cold_start_margin():
    assert svc.WORST_CALL_SECONDS == max(DEPENDENCY_CALL, ATHENA_CALL, SCHEMA_CALL)
    assert svc.WORST_REQUEST_SECONDS == (svc.REQUEST_BUDGET_SECONDS + svc.WORST_CALL_SECONDS
                                         + svc.CLEANUP_BUDGET_SECONDS + svc.WORST_CALL_SECONDS
                                         + svc.AUDIT_FLUSH_SECONDS)
    assert svc.WORST_REQUEST_SECONDS + svc.COLD_START_MARGIN_SECONDS <= LIMIT
    assert svc.REAPER_BUDGET_SECONDS + 2 * svc.WORST_CALL_SECONDS + svc.COLD_START_MARGIN_SECONDS <= LIMIT


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a4_start_returns_inside_the_bound(harness, failure, factor):
    response, elapsed = _run(harness, a4(), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "asset query start")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a6_start_returns_inside_the_bound(harness, failure, factor):
    harness.asset("a2")
    response, elapsed = _run(harness, a6(), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "database query start")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a_start_that_must_clean_up_returns_inside_the_bound(harness, failure, factor):
    """The chunk start times out, so the handler runs its cleanup after the request budget may be spent."""
    _, elapsed = _run(harness, a4(), factor=factor, timeouts=("start_query_execution", "put_item")
                      if failure != "slow" else ("start_query_execution",))
    _assert_within_model(elapsed, "asset query start with cleanup")


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_status_of_a_running_query_returns_inside_the_bound(harness, failure, factor):
    query_id = body(harness.run(a4()))
    response, elapsed = _run(harness, a7_get(query_id), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "query status")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_the_terminal_write_returns_inside_the_bound(harness, failure, factor):
    """The query finished: the status call reads Athena, writes the terminal state and releases the slots."""
    query_id = body(harness.run(a4()))
    harness.athena.set_all("SUCCEEDED", scanned=5)
    _, elapsed = _run(harness, a7_get(query_id), factor=factor,
                      timeouts=("transact_write_items",) if failure == "writes-timeout" else _timeouts(failure))
    _assert_within_model(elapsed, "query status terminal write")


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_cancel_returns_inside_the_bound(harness, failure, factor):
    query_id = body(harness.run(a4()))
    harness.athena.stop_lag = 3
    harness.athena.will_scan(next(iter(harness.athena.executions)), 100)
    response, elapsed = _run(harness, a7_delete(query_id), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "query cancel")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a8_of_a_finished_query_returns_inside_the_bound(harness, failure, factor):
    """The results route observes the query (the terminal write), reads a page, reads the row counts and filters the page."""
    query_id = body(harness.run(a4()))
    execution = harness.query_row(query_id)["athenaQueryExecutionIds"][0]
    harness.athena.set_all("SUCCEEDED", scanned=5)
    harness.athena.set_results(execution, ["c0"], [["a"], ["b"]], ["varchar"])
    response, elapsed = _run(harness, a8(query_id), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "results route")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a8_that_must_read_missing_row_counts_returns_inside_the_bound(harness, failure, factor):
    harness.finished_query(rows=[["1"]], output_rows=None)
    harness.athena.fail_stats = True
    response, elapsed = _run(harness, a8("1" * 32), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "results row counts")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a8_database_scope_and_a9_return_inside_the_bound(harness, failure, factor):
    for index in range(2, 6):
        harness.asset(f"a{index}")
    harness.enforcer.classes[D] = "PARTIAL"
    rows = [[str(i), D, f"a{1 + i % 5}", D, f"a{1 + i % 5}"] for i in range(40)]
    harness.finished_query("2" * 32, rows=[[f"/{i}.csv"] + row[1:3] for i, row in enumerate(rows)],
                           asset_id=None, mode="rows", aliases=("c0", "h0", "h1"), types=("varchar",) * 3,
                           columns=[{"name": "n", "type": "string"}], hidden={"databaseId": "h0", "assetId": "h1"})
    harness.finished_query("3" * 32, rows=[[D, f"a{1 + i % 5}", f"/{i}.csv", "v", D, f"a{1 + i % 5}"]
                                           for i in range(40)],
                           asset_id=None, mode="files", aliases=("c0", "c1", "c2", "c3", "h0", "h1"),
                           types=("varchar",) * 6, columns=[{"name": "x", "type": "string"}] * 4,
                           hidden={"databaseId": "h0", "assetId": "h1"})
    harness.finished_query("4" * 32, rows=[[f"s3://vams-assets/a1/{i}.csv"] for i in range(40)], mode="files",
                           aliases=("h2",), types=("varchar",), columns=[], hidden={"path": "h2"})
    for request in (a8("2" * 32), a9("3" * 32), a9("4" * 32)):
        response, elapsed = _run(harness, request, factor=factor, timeouts=_timeouts(failure))
        _assert_within_model(elapsed, "results/resolve page")
        assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a8_with_a_repeated_results_read_returns_inside_the_bound(harness, failure, factor):
    """The first results read times out and is repeated once; every other call takes its worst time as well."""
    harness.finished_query(rows=[["1"], ["2"]])
    harness.athena.inject["results"] = [ReadTimeoutError(endpoint_url="https://athena.example")]
    response, elapsed = _run(harness, a8("1" * 32), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "results repeated read")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a9_in_place_with_the_nested_lookup_returns_inside_the_bound(harness, failure, factor, monkeypatch):
    harness.finished_query(rows=[[f"s3://vams-assets/a1/{i}.csv"] for i in range(40)], mode="files",
                           aliases=("h2",), types=("varchar",), columns=[], hidden={"path": "h2"})

    def nested(table, buckets, asset, bucket_name, **kwargs):
        table.get_item(Key={"databaseId": asset["databaseId"], "assetId": asset["assetId"]})  # a gated read
        from common.assetLocations import NestedLocations
        return NestedLocations("a1/")

    monkeypatch.setattr(svc, "nested_locations_of_asset", nested)
    response, elapsed = _run(harness, a9("1" * 32), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "resolve in place")
    assert response["statusCode"] in (200, 503)


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a_start_that_takes_over_an_expired_slot_returns_inside_the_bound(harness, failure, factor, monkeypatch):
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 1)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 1)
    body(harness.run(a4()))
    harness.now = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 5
    _, elapsed = _run(harness, a4(), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "asset query start with takeover")


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_a_start_with_a_stalled_slot_loop_returns_inside_the_bound(harness, failure, factor, monkeypatch):
    for index in range(svc.MAX_CONCURRENT_QUERIES):  # every deployment slot is held: the loop walks all the rows
        slots.acquire_slots(harness.queries, f"held{index}", f"other{index}", max_concurrent=svc.MAX_CONCURRENT_QUERIES,
                            max_per_user=2, max_runtime_seconds=RUNTIME, now=NOW, on_expired=lambda owner: None)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 200)  # a configuration with many slots
    _, elapsed = _run(harness, a4(), factor=factor, timeouts=_timeouts(failure))
    _assert_within_model(elapsed, "asset query start, slot loop")


@pytest.mark.parametrize("failure,factor", list(itertools.product(FAILURES, FACTORS)))
def test_the_reaper_pass_returns_inside_its_bound(harness, failure, factor, monkeypatch):
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 6)
    for _ in range(5):
        body(harness.run(a4()))
    harness.athena.set_all("SUCCEEDED", scanned=3)
    harness.now = NOW + RUNTIME + 1
    elapsed = _reap(harness, factor=factor, timeouts=_timeouts(failure))
    assert elapsed <= svc.REAPER_BUDGET_SECONDS + svc.WORST_CALL_SECONDS + 1e-9
    assert elapsed + svc.COLD_START_MARGIN_SECONDS <= LIMIT


def test_the_harness_sees_an_ungated_path(harness, monkeypatch):
    """Control: with every deadline check removed, the terminal write (three attempts) and its releases run on after
    the budget and the same harness measures a path far over the limit. A gate that is missing therefore fails the
    tests above."""
    query_id = body(harness.run(a4()))
    harness.athena.set_all("SUCCEEDED", scanned=5)
    monkeypatch.setattr(svc, "_gate", lambda: None)  # no gate on any client
    monkeypatch.setattr(svc._Deadline, "check", lambda self: None)  # and no explicit check in the code either
    monkeypatch.setattr(svc._Deadline, "expired", lambda self: False)
    _, elapsed = _run(harness, a7_get(query_id), factor=1.0, timeouts=("transact_write_items",))
    assert elapsed > svc.WORST_REQUEST_SECONDS and elapsed + svc.COLD_START_MARGIN_SECONDS > LIMIT


def test_every_dependency_attribute_of_the_handler_is_gated():
    """The gate is the invariant: each client the handler holds is a gated wrapper."""
    for name in ("query_table", "asset_table", "buckets_table", "catalog_state_table", "dynamodb", "glue_client",
                 "athena", "athena_start"):
        assert isinstance(getattr(svc, name), svc._Gated), name


def test_a_spent_deadline_refuses_the_next_call_and_the_cleanup_scope_has_its_own(harness):
    spent = svc._Deadline(0.0)
    harness.clock.advance(1.0)
    with svc._deadline_scope(spent):
        with pytest.raises(svc.UpstreamUnavailable):
            svc.query_table.get_item(Key={"queryKey": "QUERY#x"})
        with svc._cleanup_scope():
            svc.query_table.get_item(Key={"queryKey": "QUERY#x"})  # the cleanup scope has a fresh budget
    assert USER and A and compiler


def body(response):
    import json
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["queryId"]
