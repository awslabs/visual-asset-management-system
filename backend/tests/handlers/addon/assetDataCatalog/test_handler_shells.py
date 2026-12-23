# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog handler shells answer without reading or writing anything."""

import importlib
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.eventLogSummary import event_log_summary

pytestmark = [pytest.mark.unit,
              pytest.mark.temporary]  # pins the data catalog handler shells later tasks replace

PACKAGE = "backend.backend.handlers.addon.assetDataCatalog"
SECRET_BODY = "record-body-that-must-not-be-logged"


SHELLS = ["assetDataCatalogService", "dataCatalogQueryService", "assetDataCatalogFileSync",
          "assetDataCatalogAssetSync", "assetDataCatalogReconcileSweep"]
# Imported at collection, while handlers.auth and handlers.authz are still the repo-wide stand-ins; the
# permission tests that follow import the real authorization module and replace them.
_MODULES = {name: importlib.import_module(f"{PACKAGE}.{name}") for name in SHELLS}


def _module(name):
    return _MODULES[name]


def _api_event(path, method="GET"):
    return {"version": "2.0", "rawPath": path,
            "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}


def _sqs_event():
    return {"Records": [
        {"messageId": "m1", "eventSource": "aws:sqs", "body": SECRET_BODY},
        {"messageId": "m2", "eventSource": "aws:sqs", "body": SECRET_BODY},
    ]}


@pytest.mark.parametrize("module", ["assetDataCatalogService", "dataCatalogQueryService"])
def test_api_shells_answer_404_to_a_caller_holding_the_route(module):
    mod = _module(module)
    enforcer = MagicMock()
    enforcer.enforceAPI.return_value = True
    event = _api_event("/addon/data-catalog/database/d1/assets/a1/status", "GET")
    with patch.object(mod, "CasbinEnforcer", return_value=enforcer), \
            patch.object(mod, "request_to_claims", return_value={"tokens": ["u"]}):
        response = mod.lambda_handler(event, None)
    assert enforcer.enforceAPI.call_count == 1
    assert response["statusCode"] == 404
    assert json.loads(response["body"]) == {"message": "Not Found"}


@pytest.mark.parametrize("module", ["assetDataCatalogService", "dataCatalogQueryService"])
def test_api_shells_answer_403_before_any_404_when_tier_1_denies_or_no_token(module):
    mod = _module(module)
    event = _api_event("/addon/data-catalog/queries/q1", "GET")
    enforcer = MagicMock()
    enforcer.enforceAPI.return_value = False
    with patch.object(mod, "CasbinEnforcer", return_value=enforcer), \
            patch.object(mod, "request_to_claims", return_value={"tokens": ["u"]}):
        assert mod.lambda_handler(event, None)["statusCode"] == 403
    with patch.object(mod, "CasbinEnforcer") as never, \
            patch.object(mod, "request_to_claims", return_value={"tokens": []}):
        assert mod.lambda_handler(event, None)["statusCode"] == 403
    never.assert_not_called()


def test_the_scheduled_reaper_event_is_answered_without_raising_and_without_a_warning():
    """A direct invocation carries no HTTP request, so no route check runs, nothing raises, and the five-minute
    schedule logs nothing above INFO (no warned 'General error' per run)."""
    mod = _module("dataCatalogQueryService")
    with patch.object(mod, "CasbinEnforcer") as enforcer, patch.object(mod, "logger") as logger, \
            patch.dict(mod.general_error.__globals__, {"logger": MagicMock()}):
        response = mod.lambda_handler({"operation": "reapQueries"}, None)
        shared = mod.general_error.__globals__["logger"]
    assert response["statusCode"] == 404
    assert json.loads(response["body"]) == {"message": "Not Found"}
    enforcer.assert_not_called()
    assert logger.info.call_count == 2
    logger.warning.assert_not_called()
    logger.error.assert_not_called()
    shared.warning.assert_not_called()
    shared.error.assert_not_called()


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
    with patch.object(mod, "logger") as logger, \
            patch.object(mod, "CasbinEnforcer", create=True), \
            patch.object(mod, "request_to_claims", create=True, return_value={"tokens": ["u"]}):
        mod.lambda_handler(event if "Sync" in module else _api_event("/x"), None)
    logged = [str(a) for call in logger.info.call_args_list for a in call.args]
    assert len(logged) == 1
    assert logged == [event_log_summary(event if "Sync" in module else _api_event("/x"))]
    assert not any(SECRET_BODY in text for text in logged)
