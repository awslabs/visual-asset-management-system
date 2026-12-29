#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``pipelineEnd`` of the Gaussian Splat Toolbox pipeline when the workflow's task token is already answered (#3090).

The container sends its own failure callback on the workflow's token before it exits, so the end step's
SendTaskFailure for the same run gets TaskTimedOut ("Provided task does not exist anymore"). That answer
is logged and the invocation succeeds; the workflow keeps the container's reason. A token that is still
open (a run the container never reported, such as a Batch fault) gets the end step's own report, and any
other Step Functions error still fails the invocation."""

import importlib
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

if "customLogging" not in sys.modules:
    _cl_pkg = types.ModuleType("customLogging")
    _cl_logger = types.ModuleType("customLogging.logger")
    _cl_logger.safeLogger = lambda **kw: MagicMock()
    _cl_pkg.logger = _cl_logger
    sys.modules["customLogging"] = _cl_pkg
    sys.modules["customLogging.logger"] = _cl_logger

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

CONTAINER_FAILURE = {"Error": "States.TaskFailed",
                     "Cause": '{"Status": "FAILED", "StatusReason": "Essential container in task exited"}'}


def _load():
    if "pipelineEnd" in sys.modules:
        return importlib.reload(sys.modules["pipelineEnd"])
    return importlib.import_module("pipelineEnd")


def _client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": "Task Timed Out: 'Provided task does not exist anymore'"}},
                       operation)


def _run(event, side_effect=None):
    mod = _load()
    client, logger = MagicMock(), MagicMock()
    client.send_task_failure.side_effect = side_effect
    client.send_task_success.side_effect = side_effect
    with patch.object(mod, "sfn", client), patch.object(mod, "logger", logger):
        result = mod.lambda_handler(event, MagicMock())
    return result, client, logger


@pytest.mark.unit
class TestPipelineEndClosedToken:
    @pytest.mark.parametrize("code", ["TaskTimedOut", "TaskDoesNotExist"])
    def test_a_failure_the_container_already_reported_is_logged_not_raised(self, code):
        event = {"externalSfnTaskToken": "tok-1", "error": CONTAINER_FAILURE}
        result, client, logger = _run(event, _client_error(code, "SendTaskFailure"))
        assert result == event
        assert client.send_task_failure.call_count == 1
        warnings = [str(c.args[0]) for c in logger.warning.call_args_list]
        assert warnings == [f"Workflow task already answered ({code}); nothing to report"]

    def test_a_token_that_is_not_valid_is_logged_as_an_error_not_as_answered(self):
        # A token that is not valid was never answered and can never be: the log says so at error level,
        # and the invocation still ends cleanly, as for a closed token.
        event = {"externalSfnTaskToken": "tok-1", "error": CONTAINER_FAILURE}
        result, client, logger = _run(event, _client_error("InvalidToken", "SendTaskFailure"))
        assert result == event
        assert client.send_task_failure.call_count == 1
        logger.warning.assert_not_called()
        errors = [str(c.args[0]) for c in logger.error.call_args_list]
        assert errors[-1] == (
            "The workflow task token is not valid (InvalidToken); the workflow task cannot be answered"
        )

    def test_an_open_token_gets_the_end_steps_own_report_once(self):
        # A run the container did not report (a Batch fault, an out-of-memory kill): the first and only
        # report is this one, with the run's error.
        event = {"externalSfnTaskToken": "tok-1", "error": CONTAINER_FAILURE}
        result, client, logger = _run(event)
        assert result == event
        client.send_task_failure.assert_called_once_with(
            taskToken="tok-1",
            error="Pipeline Failure: States.TaskFailed",
            cause="See AWS cloudwatch logs for error cause.",
        )
        logger.warning.assert_not_called()

    def test_a_closed_token_on_the_success_path_is_logged_not_raised(self):
        event = {"externalSfnTaskToken": "tok-1"}
        result, client, logger = _run(event, _client_error("TaskTimedOut", "SendTaskSuccess"))
        assert result == event
        assert client.send_task_success.call_count == 1
        assert logger.warning.call_count == 1

    @pytest.mark.parametrize("code", ["AccessDeniedException", "ThrottlingException", "InvalidOutput"])
    def test_any_other_step_functions_error_still_fails_the_invocation(self, code):
        event = {"externalSfnTaskToken": "tok-1", "error": CONTAINER_FAILURE}
        with pytest.raises(ClientError) as raised:
            _run(event, _client_error(code, "SendTaskFailure"))
        assert raised.value.response["Error"]["Code"] == code

    def test_no_token_sends_nothing(self):
        result, client, _ = _run({"error": CONTAINER_FAILURE})
        client.send_task_failure.assert_not_called()
        client.send_task_success.assert_not_called()
