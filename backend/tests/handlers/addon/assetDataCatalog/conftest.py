# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import importlib.util
import os
import sys
import types

import pytest

# The modules the add-on tests import bind common.constants at import, during collection, and the
# permission-template guardrail imports handlers.authz, which needs the real object-type mapping. The
# repo-wide tests/conftest.py installs a bare mock, so the real module (pure data) is pinned here first,
# as the auth conftest does.
_BACKEND_PKG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend"))


def _install_real_constants():
    common_pkg = sys.modules.get("common")
    if not isinstance(common_pkg, types.ModuleType) or not hasattr(common_pkg, "__path__"):
        common_pkg = types.ModuleType("common")
        common_pkg.__path__ = [os.path.join(_BACKEND_PKG_DIR, "common")]
        sys.modules["common"] = common_pkg
    spec = importlib.util.spec_from_file_location(
        "common.constants", os.path.join(_BACKEND_PKG_DIR, "common", "constants.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["common.constants"] = module
    spec.loader.exec_module(module)


_install_real_constants()

# Environment the auth handlers read at import time.
os.environ.setdefault("USER_STORAGE_TABLE_NAME", "test-user-table")
os.environ.setdefault("COGNITO_AUTH_ENABLED", "true")
os.environ.setdefault("AUTH_MODE", "cognito")
os.environ.setdefault("API_FRONTED", "none")
os.environ.setdefault("USER_POOL_ID", "test-pool-id")
os.environ.setdefault("APP_CLIENT_ID", "test-client-id")
os.environ.setdefault("COGNITO_BASE_URL", "https://cognito-idp.us-east-1.amazonaws.com")
os.environ.setdefault("JWT_ISSUER_URL", "https://test.issuer.com")
os.environ.setdefault("JWT_AUDIENCE", "test-audience")
os.environ.setdefault("ALLOWED_IP_RANGES", "[]")
os.environ.setdefault("IGNORED_PATHS", "[]")
os.environ.setdefault("API_KEY_STORAGE_TABLE_NAME", "test-apikey-table")
os.environ.setdefault("USER_ROLES_STORAGE_TABLE_NAME", "test-userroles-table")

# boto3 region, needed before any module that builds a module-level dynamodb/s3 resource is imported.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

# Table names the dataset catalog handlers read through ResourceKeys.
os.environ.setdefault("ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME", "test-dataset-catalog-state-table")
os.environ.setdefault("ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE_NAME", "test-dataset-query-table")
os.environ.setdefault("JOBS_STORAGE_TABLE_NAME", "test-jobs-table")
os.environ.setdefault("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "test-workflow-execution-inputs-table")

# Environment the five add-on functions carry (infra: assetDataCatalogFunctions.ts).
os.environ.setdefault("ASSET_DATA_CATALOG_GLUE_DATABASE", "test_asset_data_catalog")
os.environ.setdefault("ASSET_DATA_CATALOG_WORKGROUP", "test-asset-data-catalog")
os.environ.setdefault("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123456789012/test-launcher")
os.environ.setdefault("ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123456789012/test-asset-sync")
# The batching window is 0 here, so a batched launch is visible on the moto queue at once; the window's delay is
# pinned by test_catalog_micro_batching.py with its own value.
os.environ.setdefault("DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS", "0")
# Two different values, so a handler that reads the wrong name invokes the wrong function in its test.
os.environ.setdefault("EXECUTION_ABORT_FUNCTION_NAME", "test-execution-abort")
os.environ.setdefault("EXECUTION_DETAILS_FUNCTION_NAME", "test-execution-details")
# The prune function asset sync invokes for a due deleteSuperseded message (the prune tests set the real value).
os.environ.setdefault("ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME", "assetDataCatalogPrune")
# The configuration values (infra: dataCatalogConfigEnvironment).
os.environ.setdefault("DATA_CATALOG_LAUNCHER_MAX_CONCURRENCY", "5")
os.environ.setdefault("DATA_CATALOG_CATALOG_DISTRIBUTED_MAP_MAX_CONCURRENCY", "10")
os.environ.setdefault("DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB", "2048")
os.environ.setdefault("DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR", "false")
os.environ.setdefault("DATA_CATALOG_CATALOG_RECONCILE_SWEEP_INTERVAL_HOURS", "24")
os.environ.setdefault("DATA_CATALOG_QUERY_BYTES_SCANNED_CUTOFF_PER_QUERY", "10737418240")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES", "5")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES_PER_USER", "2")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS", "600")
os.environ.setdefault("DATA_CATALOG_QUERY_RESULT_REUSE_MAX_AGE_MINUTES", "0")
os.environ.setdefault("DATA_CATALOG_QUERY_RESULTS_RETENTION_DAYS", "7")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY", "5000")
os.environ.setdefault("DATA_CATALOG_QUERY_MAX_BYTES_SCANNED_PER_USER_PER_HOUR", "107374182400")
# The session-scoped start is tested on its own (test_dataCatalogQueryCredentials*.py); the other suites start with the
# function's client, as a deployment with ``query.scopedCredentials: off`` does.
os.environ.setdefault("DATA_CATALOG_QUERY_SCOPED_CREDENTIALS", "off")


# The query service holds the current request's deadline in a context variable. A test that leaves one set would
# make every later gated call in the same process fail with "deadline", so this fixture fails the
# test that leaks it and resets it, whatever the order the tests run in.
_QUERY_SERVICE_MODULES = (
    "backend.backend.handlers.addon.assetDataCatalog.dataCatalogQueryService",
    "handlers.addon.assetDataCatalog.dataCatalogQueryService",
)


def _loaded_query_services():
    return [sys.modules[name] for name in _QUERY_SERVICE_MODULES if name in sys.modules]


@pytest.fixture(autouse=True)
def _no_leaked_query_deadline():
    for module in _loaded_query_services():
        if module.current_deadline() is not None:
            module._current_deadline.set(None)
    yield
    leaked = [module.__name__ for module in _loaded_query_services() if module.current_deadline() is not None]
    for module in _loaded_query_services():
        module._current_deadline.set(None)
    if leaked:
        pytest.fail(f"the test left the query deadline set in {leaked}; restore it (see _deadline_scope)")


# The query modules' clients, tables and helpers are patched by many tests. A patch that is undone in the wrong
# order (patch.object inside a fixture with monkeypatch on top) puts a fake back for every later test in the process,
# which only shows when the files run in another order. This fixture is set up before, and torn down
# after, every other fixture of the test, so it sees the module as the test left it: it restores any attribute that
# was rebound and fails the test.
_GUARDED_MODULES = _QUERY_SERVICE_MODULES + (
    "backend.backend.handlers.addon.assetDataCatalog.dataCatalogQuerySlots",
    "backend.backend.handlers.addon.assetDataCatalog.dataCatalogAuthzScope",
)


def _module_bindings():
    return {name: (sys.modules[name], dict(vars(sys.modules[name]))) for name in _GUARDED_MODULES
            if name in sys.modules}


@pytest.fixture(autouse=True)
def _no_leaked_query_module_patch():
    before = _module_bindings()
    yield
    rebound = []
    for name, (module, attributes) in before.items():
        current = vars(module)
        for attribute, value in attributes.items():
            if current.get(attribute, value) is not value:
                rebound.append(f"{name.rsplit('.', 1)[-1]}.{attribute}")
                setattr(module, attribute, value)
    if rebound:
        pytest.fail(f"the test left these module attributes rebound: {sorted(rebound)}; undo every patch in "
                    "reverse order (one monkeypatch, or patch.object only when nothing patches on top)")


# --------------------------------------------------------------------------------------------------------------
# The file subscriber's fixtures: a fake clock, a stand-in for the prune invoke, and one moto
# world with the asset, bucket and catalog-state tables, two versioned buckets and the launcher queue.
# --------------------------------------------------------------------------------------------------------------

class Clock:
    """The handlers' time: ``now`` in epoch seconds, moved by ``advance``."""

    def __init__(self, now):
        self.now = now

    def advance(self, seconds):
        self.now += seconds


class PruneStub:
    """Replaces ``dataCatalogFileRouting.invoke_prune``: records each call and answers a committed prune."""

    def __init__(self):
        self.payloads = []
        self.function_names = []
        self._raise_next = []
        self.outcome = "committed"

    def raise_next(self, exc):
        self._raise_next.append(exc)

    def __call__(self, lambda_client, function_name, payload):
        self.function_names.append(function_name)
        self.payloads.append(payload)
        if self._raise_next:
            raise self._raise_next.pop(0)
        return {"operation": payload["operation"], "outcome": self.outcome, "runKey": "000000000000"}


_ROUTING = "backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting"
_LAUNCHES = "backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches"
_FILE_SYNC = "backend.backend.handlers.addon.assetDataCatalog.assetDataCatalogFileSync"


@pytest.fixture
def clock(monkeypatch):
    import importlib
    launches = importlib.import_module(_LAUNCHES)
    fake = Clock(1794045600.0)  # 2026-11-07T10:00:00Z
    monkeypatch.setattr(launches, "now_epoch", lambda: fake.now)
    return fake


@pytest.fixture
def prune_stub(monkeypatch):
    import importlib
    routing = importlib.import_module(_ROUTING)
    stub = PruneStub()
    monkeypatch.setattr(routing, "invoke_prune", stub)
    return stub


@pytest.fixture
def data_catalog_env(monkeypatch, clock, prune_stub):
    import importlib

    import boto3
    from moto import mock_aws

    from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h

    with mock_aws():
        region = os.environ["AWS_DEFAULT_REGION"]
        h.install_world(monkeypatch, clock, importlib.import_module(_FILE_SYNC),
                        importlib.import_module(_ROUTING), boto3.client("s3", region_name=region), region)
        try:
            yield h.ENV
        finally:
            h.ENV = None


# --------------------------------------------------------------------------------------------------------------
# The asset reconciler's fixture: the moto world of assetSyncWorld.py.
# --------------------------------------------------------------------------------------------------------------

@pytest.fixture
def asset_sync(monkeypatch):
    from moto import mock_aws

    from backend.tests.handlers.addon.assetDataCatalog import assetSyncWorld

    with mock_aws():
        yield assetSyncWorld.install(monkeypatch, os.environ["AWS_DEFAULT_REGION"])
