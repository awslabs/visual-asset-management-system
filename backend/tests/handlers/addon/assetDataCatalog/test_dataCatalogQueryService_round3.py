# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Round 3 (D1 of the re-review): what a failed start tells the handler. A start that never left the machine
(a connect timeout, an unreachable endpoint) is a definite failure: nothing can be running, both slots are freed at
once and the answer is 503. Only a failure after the request left (a read timeout, a closed connection) may have
started a query and keeps the slots for the reaper. Every botocore exception class is classified explicitly and each
is built and driven through a start."""

import inspect

import boto3.exceptions as boto3_exceptions
import botocore.exceptions as botocore_exceptions
import pytest
from botocore.exceptions import BotoCoreError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

from .query_lifecycle_world import NOW, a4, a7_delete, body_of, client_error, make_world

pytestmark = pytest.mark.unit

RUNTIME = svc.MAX_QUERY_RUNTIME_SECONDS
UNAVAILABLE = {"message": "Service unavailable"}


def _all_botocore_error_classes():
    """botocore's own classes, and boto3's two that derive from BotoCoreError (the resource layer)."""
    found = []
    for module in (botocore_exceptions, boto3_exceptions):
        found += [klass for _, klass in inspect.getmembers(module, inspect.isclass)
                  if issubclass(klass, BotoCoreError) and klass.__module__ == module.__name__]
    return found


ALL_CLASSES = sorted(_all_botocore_error_classes(), key=lambda klass: klass.__name__)


def _instance(klass):
    """An instance without running ``__init__`` (many need arguments the handler never reads: it uses the class)."""
    return klass.__new__(klass)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(svc.time, "sleep", lambda seconds: None)
    with make_world(monkeypatch) as w:
        w.asset()
        yield w


def _held(world):
    return len(world.rows("SLOT#")) + len(world.rows("USERSLOT#"))


# --------------------------------------------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------------------------------------------

def test_the_table_lists_every_botocore_exception_class_explicitly():
    assert len(ALL_CLASSES) > 80  # control: the introspection found the family
    missing = [klass.__name__ for klass in ALL_CLASSES if klass.__name__ not in svc._START_OUTCOMES]
    assert missing == [], f"classify these botocore exception classes in _START_OUTCOMES: {missing}"
    assert set(svc._START_OUTCOMES.values()) == {svc.NOT_SENT, svc.UNCERTAIN}
    unknown = [name for name in svc._START_OUTCOMES if name not in {klass.__name__ for klass in ALL_CLASSES}]
    assert unknown == [], f"_START_OUTCOMES names a class botocore does not define: {unknown}"


def test_the_connection_phase_classes_are_not_sent_and_the_response_phase_classes_are_uncertain():
    not_sent = {"ConnectTimeoutError", "EndpointConnectionError", "ProxyConnectionError",
                "NoCredentialsError", "ParamValidationError", "EndpointResolutionError",
                "ResourceNotExistsError", "UnknownAPIVersionError"}
    uncertain = {"ReadTimeoutError", "ConnectionClosedError", "ResponseStreamingError", "IncompleteReadError",
                 "HTTPClientError", "ConnectionError", "ChecksumError", "SSLError"}
    for name in not_sent:
        assert svc._START_OUTCOMES[name] == svc.NOT_SENT, name
    for name in uncertain:
        assert svc._START_OUTCOMES[name] == svc.UNCERTAIN, name


def test_a_subclass_inherits_the_outcome_of_the_nearest_listed_class():
    class Mine(ConnectTimeoutError):  # a class botocore does not know: the listed parent decides
        pass

    class Other(BotoCoreError):
        fmt = "x"

    assert svc.start_error_outcome(Mine.__new__(Mine)) == svc.NOT_SENT
    assert svc.start_error_outcome(Other.__new__(Other)) == svc.UNCERTAIN  # BotoCoreError itself is listed uncertain

    class Unlisted(Exception):
        pass

    assert svc.start_error_outcome(Unlisted()) == svc.UNCERTAIN  # a class nobody listed costs a slot, never a query


@pytest.mark.parametrize("klass", ALL_CLASSES, ids=lambda klass: klass.__name__)
def test_every_class_drives_a_start_to_the_outcome_the_table_gives(world, klass):
    outcome = svc._START_OUTCOMES[klass.__name__]
    world.athena.inject["start"] = [_instance(klass), _instance(klass)]
    response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.athena.start_calls == 2 and world.athena.started == []
    if outcome == svc.NOT_SENT:
        assert _held(world) == 0 and world.query_ids() == []  # nothing is running: nothing is held
    else:
        assert len(world.rows("SLOT#")) == 1 and len(world.rows("USERSLOT#")) == 1
        assert len(world.query_ids()) == 1  # Athena may be running it: the reaper observes the record


# --------------------------------------------------------------------------------------------------------------
# The scenario of the re-review (reproduced on a test deployment)
# --------------------------------------------------------------------------------------------------------------

def test_two_starts_that_never_reached_athena_do_not_lock_the_user_out(world):
    """On 393c965e04: two starts under a connect timeout kept both user slots, and the next start answered 429."""
    unreachable = [ConnectTimeoutError(endpoint_url="https://athena.example")] * 4
    world.athena.inject["start"] = list(unreachable)
    first, second = world.run(a4()), world.run(a4())
    assert first["statusCode"] == second["statusCode"] == 503
    assert _held(world) == 0 and world.query_ids() == []
    world.athena.inject["start"] = []  # Athena is reachable again
    third = world.run(a4())
    assert third["statusCode"] == 200  # not 429 DATA_CATALOG_CONCURRENCY_LIMIT
    assert len(world.athena.started) == 1


def test_an_unreachable_endpoint_is_the_same(world):
    world.athena.inject["start"] = [EndpointConnectionError(endpoint_url="https://athena.example")] * 4
    assert [world.run(a4())["statusCode"] for _ in range(2)] == [503, 503]
    assert _held(world) == 0
    world.athena.inject["start"] = []
    assert world.run(a4())["statusCode"] == 200


def test_users_failing_this_way_cannot_lock_the_deployment(world):
    users = [{"tokens": [f"user{index}"], "roles": []} for index in range(svc.MAX_CONCURRENT_QUERIES + 3)]
    world.athena.inject["start"] = [ConnectTimeoutError(endpoint_url="u")] * 200
    for claims in users:
        world.claims = claims
        for _ in range(svc.MAX_CONCURRENT_QUERIES_PER_USER + 1):
            assert world.run(a4())["statusCode"] == 503
    assert _held(world) == 0 and world.query_ids() == []
    world.athena.inject["start"] = []
    world.claims = {"tokens": ["someone-new"], "roles": []}
    assert world.run(a4())["statusCode"] == 200


def test_a_connect_failure_then_a_good_repeat_starts_one_query(world):
    world.athena.inject["start"] = [ConnectTimeoutError(endpoint_url="u")]
    assert world.run(a4())["statusCode"] == 200
    assert len(world.athena.executions) == 1 and world.athena.start_calls == 2


def test_the_retry_after_a_refused_repeat_is_the_429_when_the_first_never_left(world):
    world.athena.inject["start"] = [ConnectTimeoutError(endpoint_url="u"), client_error("TooManyRequestsException")]
    response = world.run(a4())
    assert response["statusCode"] == 429 and response["headers"]["Retry-After"] == "5"
    assert _held(world) == 0 and world.query_ids() == []


def test_a_mixed_failure_is_uncertain_whichever_order(world):
    for sequence in ([ReadTimeoutError(endpoint_url="u"), ConnectTimeoutError(endpoint_url="u")],
                     [ConnectTimeoutError(endpoint_url="u"), ReadTimeoutError(endpoint_url="u")]):
        world.athena.inject["start"] = list(sequence)
        seen = set(world.query_ids())
        assert world.run(a4())["statusCode"] == 503
        (query_id,) = set(world.query_ids()) - seen
        assert len(world.rows("SLOT#")) == 1
        world.run(a7_delete(query_id))
        assert _held(world) == 0


def test_a_repeat_refused_after_an_uncertain_first_attempt_keeps_the_record(world):
    """The first start may have been accepted (its answer was lost); the repeat is throttled. Nothing names the
    query, so the record and slots stay and the runtime cap ends it (the orphan is bounded by the workgroup cutoff)."""
    world.athena.inject["start"] = [ReadTimeoutError(endpoint_url="u"), client_error("TooManyRequestsException")]
    response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    (query_id,) = world.query_ids()
    assert len(world.rows("SLOT#")) == 1 and len(world.rows("USERSLOT#")) == 1
    world.now = NOW + RUNTIME + 1
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["ended"] == 1 and _held(world) == 0
    assert world.query_row(query_id)["status"] == "CANCELLED"


def test_a_repeat_refused_for_another_reason_after_an_uncertain_first_attempt_is_also_kept(world):
    world.athena.inject["start"] = [ReadTimeoutError(endpoint_url="u"), client_error("InvalidRequestException")]
    assert world.run(a4())["statusCode"] == 503
    assert len(world.query_ids()) == 1 and len(world.rows("SLOT#")) == 1


def test_a_definite_refusal_on_the_first_attempt_is_the_plain_500_and_frees_everything(world):
    world.athena.inject["start"] = [client_error("InvalidRequestException")]
    assert world.run(a4())["statusCode"] == 500
    assert _held(world) == 0 and world.query_ids() == []


def test_the_budget_ending_before_the_repeat_keeps_an_uncertain_start(world, monkeypatch):
    world.athena.inject["start"] = [ReadTimeoutError(endpoint_url="u")]

    class Budget:
        def __init__(self, seconds):
            self.cleanup = seconds == svc.CLEANUP_BUDGET_SECONDS

        def expired(self):
            return not self.cleanup and world.athena.start_calls >= 1

        def remaining(self):
            return 0.0 if self.expired() else 5.0

        def check(self):
            if self.expired():
                raise svc.UpstreamUnavailable("deadline")

    monkeypatch.setattr(svc, "_Deadline", Budget)
    assert world.run(a4())["statusCode"] == 503
    assert len(world.query_ids()) == 1 and len(world.rows("SLOT#")) == 1


def test_the_slots_of_the_user_are_freed_for_the_next_start_after_the_reaper_ends_an_uncertain_one(world):
    world.athena.inject["start"] = [ReadTimeoutError(endpoint_url="u")] * 2
    world.run(a4())
    world.now = NOW + RUNTIME + 1
    svc.lambda_handler({"operation": "reapQueries"}, None)
    assert world.run(a4())["statusCode"] == 200


# --------------------------------------------------------------------------------------------------------------
# L-c: the scope module's catches match the handler's
# --------------------------------------------------------------------------------------------------------------

def test_every_read_of_the_scope_module_turns_a_timeout_into_scope_unavailable(monkeypatch):
    from unittest.mock import MagicMock

    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope

    timeout = ReadTimeoutError(endpoint_url="u")
    monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "true")
    monkeypatch.setattr(scope.quarantineGuard, "compliance_asset_state_table_name", "t-compliance")
    broken = MagicMock()
    broken.batch_get_item.side_effect = timeout
    monkeypatch.setattr(scope.quarantineGuard, "dynamodb", broken)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        scope.quarantined_among("d1", ["a1"])
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        scope._read_rows("t-assets", broken, "d1", ["a1"])
    catalog = MagicMock()
    catalog.query.side_effect = timeout
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        next(scope._catalog_candidate_pages(catalog, "d1"))
    table = MagicMock()
    table.get_item.side_effect = timeout
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        scope.recheck_stored_scope({"databaseId": "d1", "assetId": "a1"}, {"tokens": ["u"]}, asset_table=table)
