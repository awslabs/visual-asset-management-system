# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The abort and details events of the catalog launch module reach the execution service routes they name.

The add-on cross-calls the execution service (abort) and the execution details function (details) as
SYSTEM_USER with a `lambdaCrossCall` event. These tests pass `build_abort_event` and
`build_execution_details_event` to the real `lambda_handler` of executionService under each
EXECUTION_SERVICE_ROUTES set, with the table reads, the state machine and the writes stubbed, so a change to
the routes, the route sets or the event shapes fails here.

executionService resolves its table names at import (mirrors test_abort_late_batch_registration.py)."""

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

for _name, _value in [
    ("ASSET_STORAGE_TABLE_NAME", "t-assets"),
    ("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "t-exec-v2"),
    ("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "t-wf-inputs"),
    ("PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME", "t-pexec"),
    ("WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME", "t-wf-cfg"),
    ("PIPELINE_EXECUTION_INPUT_FILES_STORAGE_TABLE_NAME", "t-pin-files"),
    ("PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE_NAME", "t-pin-md"),
    ("PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE_NAME", "t-pin-cfg"),
    ("PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE_NAME", "t-of"),
    ("PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE_NAME", "t-om"),
    ("PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME", "t-or"),
    ("PIPELINE_EXECUTION_LOGS_STORAGE_TABLE_NAME", "t-logs"),
    ("WORKFLOW_STORAGE_TABLE_NAME", "t-workflows"),
    ("PIPELINE_STORAGE_TABLE_NAME", "t-pipelines"),
    ("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2"),
]:
    os.environ.setdefault(_name, _value)

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl  # noqa: E402
from backend.backend.handlers.workflows import executionService as svc  # noqa: E402

pytestmark = pytest.mark.unit

MOD = "backend.backend.handlers.workflows.executionService"
EXEC_ID = "e1000000000000000000000000000001"
MAIN_ROW = {"workflowExecutionId": EXEC_ID, "workflowDatabaseId:workflowId": "GLOBAL:wf",
            "workflowDatabaseId": "GLOBAL", "workflowId": "wf", "workflow_execution_arn": "arn:ex:main",
            "executionStatus": "RUNNING", "executionStopDate": ""}


class _Store:
    """The one main row the stubs read and write."""

    def __init__(self, row):
        self.row = dict(row) if row else None

    def read(self, execution_id, consistent_read=False):
        return dict(self.row) if self.row and execution_id == EXEC_ID else None

    def persist(self, table, item, attributes, only_if_not_terminal=False):
        self.row = dict(item)
        return True


@pytest.fixture
def harness(monkeypatch):
    seen = SimpleNamespace(tokens=None)

    def claims(event):
        seen.tokens = [(event.get("lambdaCrossCall") or {}).get("userName")]
        return {"tokens": seen.tokens, "roles": ["admin"], "externalAttributes": [], "mfaEnabled": False}

    store = _Store(MAIN_ROW)
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    patches = [
        patch(f"{MOD}.request_to_claims", side_effect=claims),
        patch(f"{MOD}.CasbinEnforcer", enforcer),
        patch(f"{MOD}.get_execution_main_row", side_effect=lambda *a, **k: store.read(*a, **k)),
        patch(f"{MOD}.authorize_abort", return_value=(True, "")),
        patch(f"{MOD}.get_pipeline_execution_rows", return_value=[]),
        patch(f"{MOD}._stop_sfn_execution", return_value=True),
        patch(f"{MOD}._cancel_output_copies", return_value=[]),
        patch(f"{MOD}._persist_reconciled_main_row", side_effect=store.persist),
        patch(f"{MOD}.emit_workflow_execution_completed"),
        patch(f"{MOD}.log_actions"),
        patch(f"{MOD}.log_action"),
        patch.object(svc.el, "release_locks_for_execution"),
        patch.object(svc.dynamodb, "Table", return_value=MagicMock()),
    ]
    for p in patches:
        p.start()
    try:
        yield SimpleNamespace(store=store, seen=seen)
    finally:
        for p in reversed(patches):
            p.stop()


def _message(response):
    return json.loads(response["body"]).get("message", "")


class TestAbortEvent:
    def test_the_abort_event_aborts_as_the_system_user(self, harness, monkeypatch):
        monkeypatch.setenv("EXECUTION_SERVICE_ROUTES", "service")
        with patch(f"{MOD}.abort_group") as abort_group, \
                patch(f"{MOD}.abort_execution", wraps=svc.abort_execution) as abort_execution:
            response = svc.lambda_handler(cl.build_abort_event(EXEC_ID), None)
        assert response["statusCode"] == 200
        assert harness.seen.tokens == ["SYSTEM_USER"]
        abort_execution.assert_called_once()
        abort_group.assert_not_called()
        assert harness.store.row["executionStatus"] == "ABORTED"

    def test_a_repeat_abort_is_200_and_keeps_the_terminal_status(self, harness, monkeypatch):
        monkeypatch.setenv("EXECUTION_SERVICE_ROUTES", "service")
        assert svc.lambda_handler(cl.build_abort_event(EXEC_ID), None)["statusCode"] == 200
        harness.store.row["executionStatus"] = "SUCCEEDED"
        again = svc.lambda_handler(cl.build_abort_event(EXEC_ID), None)
        assert again["statusCode"] == 200
        assert harness.store.row["executionStatus"] == "SUCCEEDED"

    def test_an_unknown_execution_is_404(self, harness, monkeypatch):
        monkeypatch.setenv("EXECUTION_SERVICE_ROUTES", "service")
        missing = "e2000000000000000000000000000002"
        response = svc.lambda_handler(cl.build_abort_event(missing), None)
        assert response["statusCode"] == 404

    def test_the_event_names_no_group(self):
        assert "groupId" not in cl.build_abort_event(EXEC_ID)["queryStringParameters"]


class TestDetailsEvent:
    def test_the_details_event_reconciles_the_status_once(self, harness, monkeypatch):
        monkeypatch.setenv("EXECUTION_SERVICE_ROUTES", "details")
        with patch(f"{MOD}.handle_details_request", wraps=svc.handle_details_request) as handler, \
                patch(f"{MOD}.get_workflow_execution_configuration_row", return_value={}), \
                patch(f"{MOD}.authorize_execution_access", return_value=(True, "")), \
                patch(f"{MOD}._enforce_api", return_value=True), \
                patch(f"{MOD}._reconcile_main_status") as reconcile, \
                patch(f"{MOD}.get_execution_details", wraps=svc.get_execution_details) as details:
            try:
                svc.lambda_handler(cl.build_execution_details_event(EXEC_ID), None)
            except Exception:  # nosec B110 - the view body past the reconcile is not under test
                pass
        handler.assert_called_once()
        details.assert_called_once()
        reconcile.assert_called_once()
        assert harness.seen.tokens == ["SYSTEM_USER"]


class TestEachEventReachesOnlyItsOwnRouteSet:
    """Control: the abort event under `details` and the details event under `service` each answer 404, and
    neither handler is reached."""

    def test_the_abort_event_under_details_is_404(self, harness, monkeypatch):
        monkeypatch.setenv("EXECUTION_SERVICE_ROUTES", "details")
        with patch(f"{MOD}.abort_execution") as abort_execution, \
                patch(f"{MOD}.handle_delete_request") as handle_delete:
            response = svc.lambda_handler(cl.build_abort_event(EXEC_ID), None)
        assert response["statusCode"] == 404
        abort_execution.assert_not_called()
        handle_delete.assert_not_called()

    def test_the_details_event_under_service_is_404(self, harness, monkeypatch):
        monkeypatch.setenv("EXECUTION_SERVICE_ROUTES", "service")
        with patch(f"{MOD}.handle_details_request") as handler, \
                patch(f"{MOD}._reconcile_main_status") as reconcile:
            response = svc.lambda_handler(cl.build_execution_details_event(EXEC_ID), None)
        assert response["statusCode"] == 404
        handler.assert_not_called()
        reconcile.assert_not_called()
