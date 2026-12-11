# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog handler shells answer without reading or writing anything."""

import importlib
import json
from unittest.mock import patch

import pytest

from backend.backend.common.eventLogSummary import event_log_summary

pytestmark = [pytest.mark.unit,
              pytest.mark.temporary]  # pins the data catalog handler shells later tasks replace

PACKAGE = "backend.backend.handlers.addon.assetDataCatalog"
SECRET_BODY = "record-body-that-must-not-be-logged"


def _module(name):
    return importlib.import_module(f"{PACKAGE}.{name}")


def _api_event(path, method="GET"):
    return {"version": "2.0", "rawPath": path,
            "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}


def _sqs_event():
    return {"Records": [
        {"messageId": "m1", "eventSource": "aws:sqs", "body": SECRET_BODY},
        {"messageId": "m2", "eventSource": "aws:sqs", "body": SECRET_BODY},
    ]}


@pytest.mark.parametrize("module,path,method", [
    ("assetDataCatalogService", "/addon/data-catalog/database/d1/assets/a1/status", "GET"),
    ("dataCatalogQueryService", "/addon/data-catalog/database/d1/assets/a1/queries", "POST"),
])
def test_api_shells_answer_404(module, path, method):
    response = _module(module).lambda_handler(_api_event(path, method), None)
    assert response["statusCode"] == 404
    assert json.loads(response["body"]) == {"message": "Not Found"}


@pytest.mark.parametrize("module", ["assetDataCatalogFileSync", "assetDataCatalogAssetSync"])
def test_sqs_shells_fail_every_record(module):
    response = _module(module).lambda_handler(_sqs_event(), None)
    assert response == {"batchItemFailures": [{"itemIdentifier": "m1"}, {"itemIdentifier": "m2"}]}


def test_sweep_shell_returns_not_implemented():
    response = _module("assetDataCatalogReconcileSweep").lambda_handler({"operation": "both"}, None)
    assert response == {"status": "notImplemented"}


@pytest.mark.parametrize("module", [
    "assetDataCatalogService", "dataCatalogQueryService", "assetDataCatalogFileSync",
    "assetDataCatalogAssetSync", "assetDataCatalogReconcileSweep"])
def test_shells_log_only_the_event_summary(module):
    event = _sqs_event()
    mod = _module(module)
    assert SECRET_BODY in json.dumps(event)  # control: the body is in the event
    with patch.object(mod, "logger") as logger:
        mod.lambda_handler(event if "Sync" in module else _api_event("/x"), None)
    logged = [str(a) for call in logger.info.call_args_list for a in call.args]
    assert len(logged) == 1
    assert logged == [event_log_summary(event if "Sync" in module else _api_event("/x"))]
    assert not any(SECRET_BODY in text for text in logged)
