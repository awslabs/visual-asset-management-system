#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``pipelineEnd`` of the Gaussian Splat Toolbox pipeline reports a failed run to the calling VAMS workflow (#1779).

The container reports its own failure with an error that already starts "Pipeline Failure: ", so
``pipelineEnd`` adds the prefix only to an error that lacks it: the workflow showed
"Pipeline Failure: Pipeline Failure: ..." and the generic cause instead of the container's own. The helper
is the Potree Viewer's ``external_task_failure`` (a Lambda asset cannot import across pipelines); a test
pins the copy to that source."""

import ast
import importlib
import os
import pathlib
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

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

POTREE = pathlib.Path(_LAMBDA_DIR).parents[2] / "preview/pcPotreeViewer/lambda/pipelineEnd.py"


def _load():
    if "pipelineEnd" in sys.modules:
        return importlib.reload(sys.modules["pipelineEnd"])
    return importlib.import_module("pipelineEnd")


def _run(error):
    mod = _load()
    client = MagicMock()
    with patch.object(mod, "sfn", client):
        mod.lambda_handler({"externalSfnTaskToken": "tok-1", "error": error}, MagicMock())
    return client.send_task_failure.call_args.kwargs


@pytest.mark.unit
class TestPipelineEndFailureReport:
    def test_a_container_failure_is_reported_with_one_prefix_and_its_own_cause(self):
        sent = _run({"Error": "Pipeline Failure: The file has no points",
                     "Cause": "See AWS cloudwatch logs for full error log and cause."})
        assert sent["error"] == "Pipeline Failure: The file has no points"
        assert sent["cause"] == "See AWS cloudwatch logs for full error log and cause."

    def test_an_error_without_the_prefix_gets_it_once(self):
        sent = _run({"Error": "States.TaskFailed", "Cause": '{"errorMessage": "x", "stackTrace": ["/var/task/a.py"]}'})
        assert sent["error"] == "Pipeline Failure: States.TaskFailed"
        assert sent["cause"] == "See AWS cloudwatch logs for error cause."

    def test_an_over_long_error_is_cut_to_what_step_functions_accepts(self):
        sent = _run({"Error": "Pipeline Failure: " + "e" * 400, "Cause": "full message"})
        assert len(sent["error"]) == 256 and sent["error"].endswith("...")

    def test_the_helper_is_the_potree_viewers(self):
        def function(path):
            tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
            nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                     and n.name in ("_bounded", "external_task_failure")]
            for node in nodes:
                node.body = [n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
            return [ast.dump(n) for n in nodes]

        assert function(pathlib.Path(_LAMBDA_DIR) / "pipelineEnd.py") == function(POTREE)
