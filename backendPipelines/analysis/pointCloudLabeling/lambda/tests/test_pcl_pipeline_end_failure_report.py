#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""pipelineEnd of the point cloud labeling pipeline reports a finished run to the calling VAMS workflow.

The container reports its own failure with an error that already starts "Pipeline Failure: ", so
pipelineEnd adds the prefix only to an error that lacks it. The helper is the Potree Viewer's
external_task_failure (a Lambda asset cannot import across pipelines); a test pins the copy to that source."""

import ast
import os
import pathlib
import sys
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

POTREE = pathlib.Path(support.BACKEND_PIPELINES_DIR) / "preview/pcPotreeViewer/lambda/pipelineEnd.py"


def _run(event, send_failure=None, send_success=None):
    mod = support.load("pipelineEnd.py")
    client = MagicMock()
    if send_failure is not None:
        client.send_task_failure = send_failure
    if send_success is not None:
        client.send_task_success = send_success
    with patch.object(mod, "sfn", client):
        result = mod.lambda_handler(event, MagicMock())
    return client, result


def _failure(error):
    client, _ = _run({"externalSfnTaskToken": "tok-1", "error": error})
    return client.send_task_failure.call_args.kwargs


@pytest.mark.unit
class TestPipelineEndFailureReport:
    def test_a_container_failure_is_reported_with_one_prefix_and_its_own_cause(self):
        sent = _failure({"Error": "Pipeline Failure: NoWeights", "Cause": "No usable weights"})
        assert sent["taskToken"] == "tok-1"
        assert sent["error"] == "Pipeline Failure: NoWeights"
        assert sent["cause"] == "No usable weights"

    def test_an_error_without_the_prefix_gets_it_once_and_the_generic_cause(self):
        sent = _failure({"Error": "States.TaskFailed", "Cause": '{"stackTrace": ["/var/task/a.py"]}'})
        assert sent["error"] == "Pipeline Failure: States.TaskFailed"
        assert sent["cause"] == "See AWS cloudwatch logs for error cause."

    def test_an_over_long_error_is_cut_to_what_step_functions_accepts(self):
        sent = _failure({"Error": "Pipeline Failure: " + "e" * 400, "Cause": "c" * 40000})
        assert len(sent["error"]) == 256 and sent["error"].endswith("...")
        assert len(sent["cause"]) == 32768

    def test_success_reports_task_success(self):
        client, _ = _run({"externalSfnTaskToken": "tok-1"})
        assert client.send_task_success.call_args.kwargs["taskToken"] == "tok-1"
        client.send_task_failure.assert_not_called()

    def test_no_token_reports_nothing(self):
        client, result = _run({"error": {"Error": "x"}})
        client.send_task_failure.assert_not_called()
        client.send_task_success.assert_not_called()
        assert "error" in result

    @pytest.mark.parametrize("code", ["TaskDoesNotExist", "TaskTimedOut", "InvalidToken"])
    def test_a_token_that_is_already_closed_does_not_fail_the_state(self, code):
        refused = MagicMock(side_effect=ClientError({"Error": {"Code": code, "Message": "m"}}, "SendTaskFailure"))
        _, result = _run({"externalSfnTaskToken": "tok-1", "error": {"Error": "x"}}, send_failure=refused)
        assert "error" in result

    def test_any_other_report_error_fails_the_state_visibly(self):
        refused = MagicMock(side_effect=ClientError({"Error": {"Code": "ThrottlingException", "Message": "m"}}, "SendTaskFailure"))
        with pytest.raises(ClientError):
            _run({"externalSfnTaskToken": "tok-1", "error": {"Error": "x"}}, send_failure=refused)

    def test_the_helper_is_the_potree_viewers(self):
        def functions(path):
            tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
            nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                     and n.name in ("_bounded", "external_task_failure")]
            for node in nodes:
                node.body = [n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
            return [ast.dump(n) for n in nodes]

        mine = functions(pathlib.Path(support.LAMBDA_DIR) / "pipelineEnd.py")
        assert len(mine) == 2 and mine == functions(POTREE)
