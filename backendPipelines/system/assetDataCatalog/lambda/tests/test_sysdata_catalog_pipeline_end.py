#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""pipelineEnd of the catalog pipeline: a caught error fails the task token; every other end, a recorded failure
included, succeeds it."""

import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit


def make():
    m = load_handler("pipelineEnd")
    m.sfn = MagicMock()
    return m


def test_a_caught_error_sends_task_failure():
    m = make()
    m.lambda_handler({"externalSfnTaskToken": "tok", "error": {"Error": "States.TaskFailed",
                                                                "Cause": "x" * 5000}}, None)
    m.sfn.send_task_failure.assert_called_once_with(
        taskToken="tok", error="Pipeline Failure: States.TaskFailed",
        cause="See AWS cloudwatch logs for error cause.")
    m.sfn.send_task_success.assert_not_called()


def test_a_recorded_failure_sends_task_success():
    m = make()
    m.lambda_handler({"externalSfnTaskToken": "tok",
                      "outcome": {"status": "failed", "error": "DataCatalogFolderConflict",
                                  "cause": "The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json."}},
                     None)
    m.sfn.send_task_success.assert_called_once()
    m.sfn.send_task_failure.assert_not_called()


def test_success_sends_task_success():
    m = make()
    m.lambda_handler({"externalSfnTaskToken": "tok", "outcome": {"status": "committed"}}, None)
    m.sfn.send_task_success.assert_called_once_with(taskToken="tok",
                                                    output=json.dumps({"status": "Pipeline Success"}))
    m.sfn.send_task_failure.assert_not_called()


def test_a_token_the_workflow_already_ended_is_not_an_error():
    for code in ("TaskDoesNotExist", "InvalidToken", "TaskTimedOut"):
        m = make()
        m.sfn.send_task_success.side_effect = ClientError({"Error": {"Code": code, "Message": "x"}}, "x")
        m.lambda_handler({"externalSfnTaskToken": "tok", "outcome": {"status": "committed"}}, None)


def test_any_other_report_failure_is_raised_so_the_state_fails():
    m = make()
    m.sfn.send_task_success.side_effect = ClientError({"Error": {"Code": "ThrottlingException",
                                                                  "Message": "x"}}, "x")
    with pytest.raises(ClientError):
        m.lambda_handler({"externalSfnTaskToken": "tok", "outcome": {"status": "committed"}}, None)


def test_a_state_without_a_token_reports_nothing():
    m = make()
    m.lambda_handler({"outcome": {"status": "committed"}}, None)
    m.sfn.send_task_success.assert_not_called()
    m.sfn.send_task_failure.assert_not_called()


def test_the_token_is_never_logged():
    m = make()
    m.logger = MagicMock()
    m.lambda_handler({"externalSfnTaskToken": "tok-secret", "error": {"Error": "E", "Cause": "c"}}, None)
    m.lambda_handler({"externalSfnTaskToken": "tok-secret", "outcome": {"status": "committed"}}, None)
    assert "tok-secret" not in " ".join(str(c) for c in m.logger.method_calls)
