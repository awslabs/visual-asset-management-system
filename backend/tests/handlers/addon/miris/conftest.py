# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fakes for the Miris handlers: Secrets Manager, the HTTP seam, the asset and file-metadata
tables, the enforcer, the Lambda context and the loggers."""

import json
import os
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# The root harness replaces `common` with a mock package, so the real `common.compliance` package
# is registered as a package object whose `__path__` points at the source tree, as
# `tests/handlers/assets/conftest.py` does. The viewer key handler imports
# `common.compliance.quarantineGuard` at module load, and its tests patch that module instance.
_BACKEND_SOURCE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend"))

# The upload file release function reads the workflow execution tables; the root harness names
# neither.
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "workflowExecutionsStorageTableV2")
os.environ.setdefault("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "workflowExecutionInputsStorageTable")

if "common.compliance" not in sys.modules:
    _compliance_pkg = types.ModuleType("common.compliance")
    _compliance_pkg.__path__ = [os.path.join(_BACKEND_SOURCE, "common", "compliance")]
    _compliance_pkg.__package__ = "common.compliance"
    sys.modules["common.compliance"] = _compliance_pkg
if "common" in sys.modules:
    setattr(sys.modules["common"], "compliance", sys.modules["common.compliance"])

from backend.backend.handlers.addon.miris import (  # noqa: E402
    getAssetStatus,
    mintViewerKey,
    mirisIntegration,
    viewerKeyCleanup,
)


_S3_SOURCE = os.path.join(_BACKEND_SOURCE, "common", "s3.py")
_CONSTANTS_SOURCE = os.path.join(_BACKEND_SOURCE, "common", "constants.py")


def real_blocklist_helper():
    """validateUnallowedFileExtensionAndContentType from the real source with the real merged lists.

    tests/conftest.py replaces `common.s3` with a stand-in that allows every file and
    `common.constants` with a MagicMock, so the helper is executed from its own source segment, as
    tests/handlers/assets/test_assetExportService_blocklist.py loads it."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("constants_for_miris_blocklist", _CONSTANTS_SOURCE)
    constants = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(constants)
    with open(_S3_SOURCE, encoding="utf-8") as f:
        source = f.read()
    start = source.index("def validateUnallowedFileExtensionAndContentType(")
    end = source.index("\ndef validateS3AssetExtensionsAndContentType(", start)
    namespace = {
        "os": os,
        "logger": MagicMock(),
        "UNALLOWED_MIME_LIST": constants.UNALLOWED_MIME_LIST,
        "UNALLOWED_FILE_EXTENSION_LIST": constants.UNALLOWED_FILE_EXTENSION_LIST,
    }
    exec(compile(source[start:end], _S3_SOURCE, "exec"), namespace)
    return namespace["validateUnallowedFileExtensionAndContentType"]


INTEGRATION_KEY = "test-integration-key-do-not-log-7f3a9c"
# A test placeholder ARN in the example account; the pragma sits on the value's own line.
SECRET_ARN = (
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:test-miris-api-key-AbCdEf"  # pragma: allowlist secret
)
BASE_URL = "https://miris.example.test"
DATABASE_ID = "db-1"
ASSET_ID = "asset-1"
STORED_UUID = "8d65af7c-5412-404b-a494-fbd2cdb62442"
OTHER_UUID = "bc336bab-e3e4-4c50-bd00-9d6cbbd9f194"
SORT_KEY_FIELD = "databaseId:assetId:filePath"


def metadata_table(rows_by_file=None):
    """A file-metadata table answering get_item from {databaseId:assetId:filePath: {key: value}}."""
    rows_by_file = rows_by_file or {}
    table = MagicMock()

    def get_item(Key):
        value = rows_by_file.get(Key[SORT_KEY_FIELD], {}).get(Key["metadataKey"])
        if value is None:
            return {}
        return {"Item": {"metadataKey": Key["metadataKey"], SORT_KEY_FIELD: Key[SORT_KEY_FIELD], "metadataValue": value}}

    table.get_item.side_effect = get_item
    return table


def asset_table(found=True, root_key=f"{ASSET_ID}/", distributable=True):
    """An asset table holding one asset; `root_key=None` leaves out its assetLocation."""
    table = MagicMock()
    item = {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucketId": "bucket-1",
            "isDistributable": distributable}
    if root_key is not None:
        item["assetLocation"] = {"Key": root_key}
    table.get_item.return_value = {"Item": item} if found else {}
    return table


def enforcer(api=True, entity=True):
    casbin = MagicMock()
    casbin.enforceAPI.return_value = api
    casbin.enforce.return_value = entity
    return casbin


def rest_event(method, path, query=None, body=None):
    """An API Gateway REST (v1) proxy event, as the deployed API delivers it.

    `requestTimeEpoch` is the time API Gateway received the request; a test that needs it sets it.
    """
    return {
        "resource": path,
        "path": path,
        "httpMethod": method,
        "headers": {"authorization": "Bearer test-token"},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "path": f"/api{path}",
            "stage": "api",
            "identity": {"sourceIp": "203.0.113.10"},
        },
        "body": body,
    }


def claims_after_normalizing(claims):
    """A `request_to_claims` stand-in that normalizes the event in place, as the real one does."""
    from common.auth.apiEvent import normalize_event

    def request_to_claims(event):
        normalize_event(event)
        return claims

    return request_to_claims


def miris_response(status_code, body=""):
    """A fake `requests.Response`. A dict or list `body` is served as JSON, a string as text."""
    response = MagicMock()
    response.status_code = status_code
    if isinstance(body, (dict, list)):
        response.text = json.dumps(body)
        response.json.return_value = body
    else:
        response.text = body
        response.json.side_effect = ValueError("not JSON")
    return response


@pytest.fixture
def miris_api(monkeypatch):
    """Configure the client and replace Secrets Manager and the shared HTTP session.

    Append to `responses` an int status, a `(status, body)` tuple (a dict body is JSON), or an
    exception to raise; each request consumes one. `calls` records every request as a dict of its method, URL and kwargs.
    """
    mirisIntegration._clear_secret_cache()
    monkeypatch.setattr(mirisIntegration, "MIRIS_API_BASE_URL", BASE_URL)
    monkeypatch.setattr(mirisIntegration, "MIRIS_API_KEY_SECRET_ARN", SECRET_ARN)

    # Secret values by ARN; a test sets `secrets[arn]` to change one.
    secrets = {SECRET_ARN: INTEGRATION_KEY}
    secretsmanager = MagicMock()
    secretsmanager.secrets = secrets
    secretsmanager.get_secret_value.side_effect = lambda SecretId: {"SecretString": secrets[SecretId]}
    monkeypatch.setattr(mirisIntegration, "_get_secretsmanager_client", lambda: secretsmanager)

    calls = []
    responses = []

    def fake_request(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        outcome = responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, tuple):
            return miris_response(*outcome)
        return miris_response(outcome)

    monkeypatch.setattr(mirisIntegration, "_get_session", lambda: SimpleNamespace(request=fake_request))
    yield SimpleNamespace(
        integration_key=INTEGRATION_KEY,
        secret_arn=SECRET_ARN,
        base_url=BASE_URL,
        secretsmanager=secretsmanager,
        secrets=secrets,
        calls=calls,
        responses=responses,
    )
    mirisIntegration._clear_secret_cache()


class FakeLambdaContext:
    """A Lambda context reporting a fixed remaining time."""

    def __init__(self, remaining_ms=30000):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


class LogRecorder:
    """Stands in for a module logger and records every line logged through any level."""

    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        def record(*args, **kwargs):
            self.lines.append(f"{level}: " + " ".join(str(a) for a in args) + f" {kwargs}")

        return record

    def text(self):
        return "\n".join(self.lines)


@pytest.fixture
def log_recorder(monkeypatch):
    """Replace the client's and the Miris handlers' loggers with one recorder. The root conftest's
    logger stand-in discards every line, so neither it nor caplog would show a leaked secret."""
    recorder = LogRecorder()
    for module in (mirisIntegration, viewerKeyCleanup, mintViewerKey, getAssetStatus):
        monkeypatch.setattr(module, "logger", recorder)
    return recorder
