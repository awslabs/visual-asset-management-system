#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""What handleError tells the workflow when an Isaac Lab run fails (#1305).

A heartbeat timeout ends a job that waited in RUNNABLE for GPU capacity as well as one whose container
crashed, so the message names both and the 45 minutes the state machine allows (pinned to the construct).
"""

import importlib
import os
import re
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

if "customLogging" not in sys.modules:
    _pkg = types.ModuleType("customLogging")
    _logger = types.ModuleType("customLogging.logger")
    _logger.safeLogger = lambda **kw: MagicMock()
    _pkg.logger = _logger
    sys.modules["customLogging"] = _pkg
    sys.modules["customLogging.logger"] = _logger

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

CONSTRUCT = os.path.join(
    _LAMBDA_DIR, *[".."] * 4,
    "infra/lib/nestedStacks/pipelines/simulation/isaacLabTraining/constructs/isaacLabTraining-construct.ts")


def _handle(error):
    mod = importlib.reload(sys.modules["handleError"]) if "handleError" in sys.modules \
        else importlib.import_module("handleError")
    client = MagicMock()
    with patch.object(mod, "sfn", client):
        mod.lambda_handler({"externalSfnTaskToken": "tok", "jobName": "job-1", "error": error}, None)
    return client.send_task_failure.call_args.kwargs


@pytest.mark.unit
class TestHandleErrorMessages:
    def test_a_heartbeat_timeout_names_both_causes_and_the_window(self):
        sent = _handle({"Error": "States.HeartbeatTimeout"})
        assert "45 minutes" in sent["cause"]
        assert "GPU capacity" in sent["cause"]
        assert "crashed" in sent["cause"]
        assert len(sent["cause"]) <= 256

    def test_a_task_failure_carries_the_cause(self):
        sent = _handle({"Error": "States.TaskFailed", "Cause": "The policy file is missing"})
        assert sent["cause"] == "Job 'job-1' failed: The policy file is missing"

    def test_another_error_names_its_type(self):
        assert _handle({"Error": "Boom", "Cause": "x"})["cause"] == "Job 'job-1' failed: Boom - x"

    def test_the_window_in_the_message_is_the_state_machines(self):
        source = open(CONSTRUCT, encoding="utf-8").read()
        assert re.search(r"heartbeatTimeout: sfn\.Timeout\.duration\(cdk\.Duration\.minutes\(45\)\)", source)
