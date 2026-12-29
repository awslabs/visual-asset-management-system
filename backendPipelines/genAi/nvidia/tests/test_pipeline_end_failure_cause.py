#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A failed NVIDIA pipeline run reports a short cause, not the raw Lambda error document (#1155).

The state machine's catch records a Lambda function error as a JSON document holding the message and a
stack trace. ``pipelineEnd`` passed it to the waiting workflow task cut at 256 characters, mid-document,
so the run showed the start of a stack trace. Each pipeline's ``pipelineEnd`` now reports the message
(``errorMessage``), a plain cause as sent, and a default when there is none. The helper is copied from the
CAD STEP agent's ``pipelineEnd.py`` (a Lambda asset cannot import across pipelines); a test pins each copy
to that source.
"""

import ast
import importlib.util
import json
import os
import pathlib
import sys
import types
from unittest.mock import MagicMock

import pytest

NVIDIA = pathlib.Path(__file__).resolve().parents[1]
CAD = NVIDIA.parent / "cadStepAgent/lambda/pipelineEnd.py"
PIPELINES = {
    "cosmos3": NVIDIA / "cosmos/3/lambda/pipelineEnd.py",
    "cosmos-predict": NVIDIA / "cosmos/predict/lambda/pipelineEnd.py",
    "cosmos-reason": NVIDIA / "cosmos/reason/lambda/pipelineEnd.py",
    "cosmos-transfer": NVIDIA / "cosmos/transfer/lambda/pipelineEnd.py",
    "foundationflow": NVIDIA / "foundationflow/lambda/pipelineEnd.py",
    "gr00t": NVIDIA / "gr00t/lambda/pipelineEnd.py",
}
IMAGE_TO_3D = NVIDIA.parent / "imageTo3d/lambda/pipelineEnd.py"

pytestmark = pytest.mark.unit

LAMBDA_ERROR = json.dumps({
    "errorMessage": "numGpus is not usable",
    "errorType": "Exception",
    "stackTrace": ['  File "/var/task/vamsExecute.py", line 12, in lambda_handler\n    raise Exception(msg)\n'] * 4,
})


def _load(name, path):
    os.environ.setdefault("AWS_REGION", "us-east-1")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    package = types.ModuleType("customLogging")
    logger = types.ModuleType("customLogging.logger")
    logger.safeLogger = lambda **kw: MagicMock()
    package.logger = logger
    sys.modules.setdefault("customLogging", package)
    sys.modules.setdefault("customLogging.logger", logger)
    spec = importlib.util.spec_from_file_location(f"pipeline_end_{name}".replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.sfn = MagicMock()
    return module


@pytest.fixture(params=sorted(PIPELINES), ids=sorted(PIPELINES))
def pipeline_end(request):
    return _load(request.param, PIPELINES[request.param])


def _failure(module, error, event_extra=None):
    event = {"externalSfnTaskToken": "tok", "error": error, **(event_extra or {})}
    module.lambda_handler(event, None)
    return module.sfn.send_task_failure.call_args.kwargs


def test_a_lambda_error_document_reports_its_message_without_the_stack_trace(pipeline_end):
    sent = _failure(pipeline_end, {"Error": "Exception", "Cause": LAMBDA_ERROR})
    assert sent["cause"] == "numGpus is not usable"
    assert "stackTrace" not in sent["cause"] and "/var/task" not in sent["cause"]
    assert sent["error"] == "Pipeline Failure: Exception"


def test_a_plain_cause_is_sent_bounded_to_the_step_functions_limit(pipeline_end):
    assert _failure(pipeline_end, {"Error": "States.TaskFailed", "Cause": "x" * 1000})["cause"] == "x" * 256
    assert _failure(pipeline_end, {"Error": "States.TaskFailed", "Cause": "The job exited"})["cause"] == "The job exited"


def test_no_cause_reports_the_default(pipeline_end):
    assert _failure(pipeline_end, {"Error": "States.TaskFailed"})["cause"] == pipeline_end.DEFAULT_CAUSE


def _function(path, name):
    tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.body = [n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
    return ast.dump(node)


@pytest.mark.parametrize("path", [*PIPELINES.values(), IMAGE_TO_3D], ids=[*PIPELINES, "imageTo3d"])
def test_each_copy_of_the_helper_is_the_cad_step_agents(path):
    assert _function(path, "failure_cause") == _function(CAD, "failure_cause")


# --- #1155 (review D4, D5): a failed Batch job reports its own reason, never the Batch job document ---

BATCH_JOB_DOCUMENT = json.dumps({
    "Attempts": [{
        "Container": {
            "ContainerInstanceArn": "arn:aws:ecs:us-east-1:123456789012:container-instance/AWSBatch-X/abc",
            "ExitCode": 1,
            "Reason": "Essential container in task exited",
            "TaskArn": "arn:aws:ecs:us-east-1:123456789012:task/AWSBatch-X/def",
        },
        "StartedAt": 1700000000000,
        "StatusReason": "Essential container in task exited",
    }],
    "Container": {
        "Command": ["python", "/app/run.py"],
        "ExitCode": 1,
        "Reason": "Essential container in task exited",
        "LogStreamName": "job/default/abc",
    },
    "JobArn": "arn:aws:batch:us-east-1:123456789012:job/1234",
    "JobId": "1234-abcd",
    "Status": "FAILED",
    "StatusReason": "Essential container in task exited",
})

ALL_PIPELINES = {**PIPELINES, "imageTo3d": IMAGE_TO_3D}
LABELS = {
    "cosmos3": "Cosmos 3", "cosmos-predict": "Cosmos Predict", "cosmos-reason": "Cosmos Reason",
    "cosmos-transfer": "Cosmos Transfer", "foundationflow": "NVIDIA FoundationFlow", "gr00t": "GR00T",
    "imageTo3d": "Image to 3D",
}


@pytest.fixture(params=sorted(ALL_PIPELINES), ids=sorted(ALL_PIPELINES))
def any_pipeline_end(request):
    return request.param, _load(request.param, ALL_PIPELINES[request.param])


def test_a_batch_job_failure_reports_the_reason_and_exit_code_without_arns(any_pipeline_end):
    name, module = any_pipeline_end
    sent = _failure(module, {"Error": "States.TaskFailed", "Cause": BATCH_JOB_DOCUMENT})
    assert sent["cause"] == (
        f"The {LABELS[name]} job failed: Essential container in task exited (exit code 1). "
        "See the execution logs for job 1234-abcd."
    )
    for leak in ("arn:", "Attempts", "ContainerInstance", "123456789012", "{"):
        assert leak not in sent["cause"]


def test_a_batch_document_without_a_reason_gets_a_fixed_sentence_with_the_job_id(any_pipeline_end):
    name, module = any_pipeline_end
    sent = _failure(module, {"Error": "States.TaskFailed", "Cause": json.dumps({"Attempts": [], "JobId": "j-9"})})
    assert sent["cause"] == f"The {LABELS[name]} job failed. See the execution logs for job j-9."


def test_a_reason_that_holds_an_arn_is_shown_without_it(any_pipeline_end):
    _, module = any_pipeline_end
    document = json.dumps({"JobId": "j-1", "StatusReason": "Host EC2 arn:aws:ec2:us-east-1:123456789012:instance/i-1 terminated."})
    sent = _failure(module, {"Error": "States.TaskFailed", "Cause": document})
    assert "arn:" not in sent["cause"] and "123456789012" not in sent["cause"]
    assert sent["cause"].startswith("The ") and len(sent["cause"]) <= 256


def test_the_batch_cause_is_bounded_to_the_step_functions_limit(any_pipeline_end):
    _, module = any_pipeline_end
    document = json.dumps({"JobId": "j-1", "StatusReason": "r" * 1000})
    assert len(_failure(module, {"Error": "States.TaskFailed", "Cause": document})["cause"]) <= 256


def test_a_lambda_error_and_a_plain_cause_are_unchanged(any_pipeline_end):
    _, module = any_pipeline_end
    assert _failure(module, {"Error": "Exception", "Cause": LAMBDA_ERROR})["cause"] == "numGpus is not usable"
    assert _failure(module, {"Error": "States.TaskFailed", "Cause": "The job exited"})["cause"] == "The job exited"


@pytest.mark.parametrize("path", [p for n, p in ALL_PIPELINES.items() if n != "gr00t"], ids=[n for n in ALL_PIPELINES if n != "gr00t"])
def test_each_copy_of_the_batch_helper_is_the_gr00t_one_with_its_own_label(path):
    for name in ("container_failure_cause", "_clean"):
        assert _function(path, name) == _function(ALL_PIPELINES["gr00t"], name)
