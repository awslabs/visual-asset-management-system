# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The resource-name budget does not include the time spent building the SSM client.

``backend-test`` failed now and then with ``TimeoutError: Resource name read did not finish within 4.0s``
and then ``ResourceNameUnavailableError``, raised before the first SSM call (#2286).

``_refresh_cache`` took its deadline, then the reader it called built the SSM client
(``_get_ssm_client``, a ``boto3.client`` call the first time a container runs). Building that client
was inside the 4-second budget. The tests' fixtures clear the client, so every test builds it inside its
own budget, and a garbage collection during that build can last longer than the budget.

The budget is now taken after the client is built. A slow client build no longer uses the time the SSM
calls have. The tests stand in for the build with a clock that jumps while the client is built, as a
garbage collection would make the real one move, and keep every SSM call instant.
"""

import contextlib
import os

import boto3
import pytest
from moto import mock_aws

from tests.common.test_resourceNames import ALL_OVERRIDE_ENV_VARS, PREFIX, _put

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def rn(monkeypatch):
    """Fresh resourceNames module, as test_resourceNames' fixture, plus a clock the tests move."""
    monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", PREFIX)
    for var in ALL_OVERRIDE_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    import common.resourceNames as resourceNames
    for name, value in (("_cache", {}), ("_cache_fetched_at", 0.0), ("_ssm_client", None),
                        ("_missing_keys", {}), ("_failed_sweeps", 0), ("_sweep_retry_after", 0.0),
                        ("_window_logged_for", None), ("_cache_complete", True)):
        monkeypatch.setattr(resourceNames, name, value, raising=False)
    clock = {"now": 1000.0}
    monkeypatch.setattr(resourceNames, "_monotonic", lambda: clock["now"], raising=False)
    return resourceNames, clock


@contextlib.contextmanager
def _client_build_takes(module, clock, seconds):
    """The one build of the SSM client moves the clock by ``seconds``. Every SSM call stays instant."""
    real_get = module._get_ssm_client
    built = []

    def slow_get():
        if not built:
            built.append(True)
            clock["now"] += seconds
        return real_get()

    module._get_ssm_client = slow_get
    try:
        yield built
    finally:
        module._get_ssm_client = real_get


def _slow_client(module, clock, seconds):
    """A stand-in for the reader's client: every call moves the clock by ``seconds``, then runs on
    the real (moto) client. Returned to the reader on every ``_get_ssm_client()`` call, so that call
    is left free to charge a slow build to the clock first."""
    client = module._get_ssm_client() if module._ssm_client is not None else None
    if client is None:
        client = boto3.client("ssm", region_name=REGION)

    def slow(method):
        def call(*args, **kwargs):
            clock["now"] += seconds
            return method(*args, **kwargs)
        return call

    stand_in = type("SlowClient", (), {})()
    for name in ("get_parameters", "get_parameters_by_path", "get_parameter"):
        setattr(stand_in, name, slow(getattr(client, name)))
    return stand_in


@contextlib.contextmanager
def _every_ssm_call_takes(module, clock, seconds):
    """Every call the resource-name reader makes on its client moves the clock by ``seconds``. The
    client is built here, outside the lookup, so the build is not charged to any budget."""
    real_get = module._get_ssm_client
    stand_in = _slow_client(module, clock, seconds)
    module._get_ssm_client = lambda: stand_in
    try:
        yield stand_in
    finally:
        module._get_ssm_client = real_get


@contextlib.contextmanager
def _slow_build_then_slow_calls(module, clock, build_seconds, call_seconds):
    """The CI shape, both parts inside one lookup: the reader's first ``_get_ssm_client()`` charges
    ``build_seconds`` to the clock, and every call then costs ``call_seconds``."""
    real_get = module._get_ssm_client
    stand_in = _slow_client(module, clock, call_seconds)
    built = []

    def slow_get():
        if not built:
            built.append(True)
            clock["now"] += build_seconds
        return stand_in

    module._get_ssm_client = slow_get
    try:
        yield built
    finally:
        module._get_ssm_client = real_get


def _published_table_name():
    ssm = boto3.client("ssm", region_name=REGION)
    _put(ssm, "dynamoTables/assetStorage", "built-slowly")
    return ssm


@pytest.mark.unit
@mock_aws
class TestTheBudgetExcludesTheClientBuild:
    def test_a_table_name_resolves_after_a_client_build_longer_than_the_budget(self, rn):
        """The repro of the issue: the build takes 4.1 s, every SSM call is instant."""
        module, clock = rn
        _published_table_name()
        assert 4.1 > module.SWEEP_BUDGET_SECONDS

        with _client_build_takes(module, clock, 4.1):
            name = module.get_table_name(module.ResourceKeys.ASSET_STORAGE_TABLE)

        assert name == "built-slowly"

    def test_the_slow_build_leaves_no_failed_sweep_behind(self, rn):
        """A slow build is not an SSM failure: it opens no back-off window and records no miss."""
        module, clock = rn
        _published_table_name()
        with _client_build_takes(module, clock, 4.1):
            module.get_table_name(module.ResourceKeys.ASSET_STORAGE_TABLE)

        assert module._failed_sweeps == 0
        assert module._sweep_retry_after == 0.0
        assert module._missing_keys == {}

    def test_the_whole_budget_is_still_available_to_the_ssm_calls(self, rn):
        """After a slow build the calls get the full budget, not what is left of it: the lookup's two
        SSM calls (the chunk read, then one sweep page) take 1.9 s each, 3.8 s in all. That fits in
        the 4 s budget and in nothing the 4.1 s build would leave behind."""
        module, clock = rn
        _published_table_name()
        budget = module.SWEEP_BUDGET_SECONDS
        assert 2 * 1.9 <= budget < 3 * 1.9, "sized for two calls inside the budget"

        with _slow_build_then_slow_calls(module, clock, 4.1, 1.9) as built:
            name = module.get_table_name(module.ResourceKeys.ASSET_STORAGE_TABLE)

        assert built, "the build must happen inside the lookup"
        assert name == "built-slowly"
        assert module._cache == {"dynamoTables/assetStorage": "built-slowly"}
        assert clock["now"] - 1000.0 == pytest.approx(4.1 + 2 * 1.9), "two calls were made, each charged"

    def test_the_budget_still_bounds_the_ssm_calls(self, rn):
        """Only the build is outside the budget: calls that outlast it still time out."""
        module, clock = rn
        _published_table_name()
        with _every_ssm_call_takes(module, clock, module.SWEEP_BUDGET_SECONDS + 0.1):
            with pytest.raises(module.ResourceNameUnavailableError):
                module.get_table_name(module.ResourceKeys.ASSET_STORAGE_TABLE)

    def test_control_an_instant_client_build_is_unchanged(self, rn):
        module, clock = rn
        _published_table_name()
        with _client_build_takes(module, clock, 0.0):
            assert module.get_table_name(module.ResourceKeys.ASSET_STORAGE_TABLE) == "built-slowly"


@pytest.mark.unit
@mock_aws
class TestWhereTheBudgetIsTaken:
    def test_refresh_cache_builds_the_client_before_it_takes_its_deadline(self, rn, monkeypatch):
        """The order the issue asks for: client first, then the clock."""
        module, clock = rn
        order = []
        real_get, real_monotonic = module._get_ssm_client, module._monotonic
        monkeypatch.setattr(module, "_get_ssm_client", lambda: (order.append("client"), real_get())[1])
        monkeypatch.setattr(module, "_monotonic", lambda: (order.append("clock"), real_monotonic())[1])
        _published_table_name()

        module._refresh_cache()

        assert order[0] == "client"
        assert module._cache == {"dynamoTables/assetStorage": "built-slowly"}
