# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workflow runs are counted once per input asset when a launch fully started (#3103, slice 2b).

Counted: a user's launch and a file-upload trigger launch (SYSTEM_USER by design, decision D4).
Not counted: a system pipeline (a workflow marked isSystem, or a system-execution launch), another
SYSTEM_USER launch (a compliance rule), a launch refused by a concurrency restriction, a launch whose
records failed after start_execution, and a launch that never started.
"""

import json
from unittest.mock import patch

import pytest

from tests.handlers.workflows import test_execute_per_input_file_version_lock as harness
from tests.handlers.workflows.test_execute_per_input_file_version_lock import WF_DB, WF_ID, _LockTable, _run

ewv2 = harness.ewv2

ONE_FILE = {"inputFiles": [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/f.glb"}]}
TWO_ASSETS = {"inputFiles": [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/f.glb"},
                             {"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/g.glb"}]}


def _cross_call_event(trigger=None, user="SYSTEM_USER", body=ONE_FILE):
    payload = dict(body)
    if trigger:
        payload["triggerType"] = trigger
    return {
        "requestContext": {"http": {"method": "POST", "path": f"/workflows/{WF_DB}/{WF_ID}/execute"}},
        "pathParameters": {"workflowDatabaseId": WF_DB, "workflowId": WF_ID},
        "queryStringParameters": {},
        "body": json.dumps(payload),
        "lambdaCrossCall": {"userName": user},
    }


def _counted(**run_kwargs):
    with patch.object(ewv2, "record_workflow_run", return_value=True) as hook:
        response, sfn, _log, _stop = _run(run_kwargs.pop("table", None) or _LockTable(), **run_kwargs)
    return response, sfn, hook


@pytest.mark.unit
class TestCountedLaunches:
    def test_a_user_launch_counts_the_input_asset(self):
        response, sfn, hook = _counted(body=ONE_FILE)
        assert response["statusCode"] == 200
        sfn.start_execution.assert_called_once()
        hook.assert_called_once_with([("db1", "a1")], "user1")

    def test_two_files_of_one_asset_are_one_run_of_that_asset(self):
        _response, _sfn, hook = _counted(body=TWO_ASSETS)
        assert hook.call_args.args[0] == [("db1", "a1")]

    def test_a_file_upload_trigger_launch_counts(self):
        response, _sfn, hook = _counted(tokens=("SYSTEM_USER",),
                                        event=_cross_call_event(trigger="fileUpload"))
        assert response["statusCode"] == 200
        hook.assert_called_once_with([("db1", "a1")], "SYSTEM_USER")


@pytest.mark.unit
class TestLaunchesThatAreNotCounted:
    def test_a_system_user_launch_that_is_not_a_trigger_counts_nothing(self):
        response, _sfn, hook = _counted(tokens=("SYSTEM_USER",), event=_cross_call_event())
        assert response["statusCode"] == 200
        hook.assert_not_called()

    def test_a_system_pipeline_workflow_counts_nothing(self, monkeypatch):
        original = harness._workflow
        monkeypatch.setattr(harness, "_workflow", lambda restriction: {**original(restriction), "isSystem": True})
        response, _sfn, hook = _counted(body=ONE_FILE)
        assert response["statusCode"] == 200
        hook.assert_not_called()

    def test_a_launch_refused_by_a_concurrency_restriction_counts_nothing(self):
        table = _LockTable(held={f"{WF_DB}:{WF_ID}|asset|db1:a1": "E-running"})
        response, sfn, hook = _counted(table=table, restriction="perAsset", tokens=("SYSTEM_USER",),
                                       event=_cross_call_event(trigger="fileUpload"))
        assert response["statusCode"] == 400
        sfn.start_execution.assert_not_called()
        hook.assert_not_called()

    def test_a_user_launch_refused_by_a_concurrency_restriction_counts_nothing(self):
        table = _LockTable(held={f"{WF_DB}:{WF_ID}|asset|db1:a1": "E-running"})
        response, _sfn, hook = _counted(table=table, restriction="perAsset", body=ONE_FILE)
        assert response["statusCode"] == 400
        hook.assert_not_called()

    def test_a_launch_whose_records_failed_after_start_counts_nothing(self):
        with patch.object(ewv2, "record_workflow_run", return_value=True) as hook:
            response, sfn, _log, _stop = _run(_LockTable(), persist_error=RuntimeError("write failed"),
                                              body=ONE_FILE)
        assert response["statusCode"] == 500
        sfn.start_execution.assert_called_once()
        hook.assert_not_called()

    def test_a_launch_that_failed_to_start_counts_nothing(self):
        with patch.object(ewv2, "record_workflow_run", return_value=True) as hook:
            response, _sfn, _log, _stop = _run(_LockTable(), start_error=RuntimeError("sfn down"), body=ONE_FILE)
        assert response["statusCode"] != 200
        hook.assert_not_called()


@pytest.mark.unit
class TestTheRunnerIsBestEffort:
    def test_a_failing_counter_never_fails_the_launch(self):
        from backend.backend.common import usageMetrics
        import sys
        producer = sys.modules[usageMetrics.record_workflow_run.__module__]
        with patch.object(producer, "_send_bodies", side_effect=RuntimeError("queue down")), \
                patch.object(producer, "usage_metrics_enabled", return_value=True):
            response, _sfn, _log, _stop = _run(_LockTable(), body=ONE_FILE)
        assert response["statusCode"] == 200
