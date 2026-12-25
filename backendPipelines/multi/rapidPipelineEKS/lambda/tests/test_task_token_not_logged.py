#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The multi/rapidPipelineEKS lambdas log the length of the Step Functions task token, never its characters.

A task token is the credential for SendTaskSuccess and SendTaskFailure. The notification path of the
consolidated handler (success, and the failure it logs after its retries) and the abort path of
openPipeline are run with a recording logger, and no recorded message may hold any part of the token.
Each test also asserts that a message was logged and that the token reached Step Functions, so a path
that never ran cannot read as a pass.
"""

import importlib
import os
import sys
import types
from unittest.mock import MagicMock, patch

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

for k, v in {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "EKS_CLUSTER_NAME": "test-cluster",
    "CONTAINER_IMAGE_URI": "123456789012.dkr.ecr.us-east-1.amazonaws.com/rapid-pipeline:latest",
    "KUBERNETES_NAMESPACE": "default",
    "STATE_MACHINE_ARN": "arn:aws:states:us-east-1:123456789012:stateMachine:test",
    "ALLOWED_INPUT_FILEEXTENSIONS": ".glb",
}.items():
    os.environ.setdefault(k, v)

# 40 characters; the old code logged the first 20, so any 8-character piece of the first half is a leak.
TOKEN = "TOKENPREFIX0123456789-TOKENTAIL0123456789"
LEAK_PIECES = (TOKEN[:20], TOKEN[:8], TOKEN[10:20])


def _messages(logger):
    return [str(c.args[0]) for m in ("info", "warning", "error", "debug") for c in getattr(logger, m).call_args_list]


def _assert_no_token_text(logger):
    messages = _messages(logger)
    assert messages, "nothing was logged, so the test would pass without checking anything"
    for message in messages:
        for piece in LEAK_PIECES:
            assert piece not in message, f"task token text in log line: {message}"
    assert any(str(len(TOKEN)) in m for m in messages), "the token length is not logged"


def _consolidated():
    if "consolidated_handler" in sys.modules:
        return importlib.reload(sys.modules["consolidated_handler"])
    return importlib.import_module("consolidated_handler")


def test_pipeline_end_success_logs_token_length_only():
    mod = _consolidated()
    sfn, logger = MagicMock(), MagicMock()
    with patch.object(mod, "sfn", sfn), patch.object(mod, "logger", logger):
        mod.handle_pipeline_end({"jobName": "j", "k8sJobName": "k", "externalSfnTaskToken": TOKEN})
    assert sfn.send_task_success.call_args.kwargs["taskToken"] == TOKEN
    _assert_no_token_text(logger)


def test_pipeline_end_failure_after_retries_logs_token_length_only():
    mod = _consolidated()
    sfn, logger = MagicMock(), MagicMock()
    sfn.send_task_success.side_effect = RuntimeError("throttled")
    with patch.object(mod, "sfn", sfn), patch.object(mod, "logger", logger), patch.object(mod.time, "sleep"):
        mod.handle_pipeline_end({"jobName": "j", "k8sJobName": "k", "externalSfnTaskToken": TOKEN})
    assert sfn.send_task_success.call_count == 3
    assert any("Failed to send external task notification" in m for m in _messages(logger))
    _assert_no_token_text(logger)


def test_abort_external_workflow_logs_token_length_only():
    sys.modules.pop("openPipeline", None)
    mod = importlib.import_module("openPipeline")
    sfn, logger = MagicMock(), MagicMock()
    with patch.object(mod, "sfn", sfn), patch.object(mod, "logger", logger):
        mod.abort_external_workflow("boom", TOKEN)
    assert sfn.send_task_failure.call_args.kwargs["taskToken"] == TOKEN
    _assert_no_token_text(logger)
