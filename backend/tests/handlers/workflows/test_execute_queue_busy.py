# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""D1: contention that outlasts the enqueue retry budget is a retryable 503 with its own code, never the 429 of a
full queue (the trigger dispatcher defers only the full-queue text)."""

import inspect
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

for _name, _value in {
        "ASSET_STORAGE_TABLE_NAME": "t-assets", "WORKFLOW_STORAGE_TABLE_V2_NAME": "t-wf-v2",
        "PIPELINE_STORAGE_TABLE_V2_NAME": "t-pipe-v2", "PIPELINE_TEMPLATES_STORAGE_TABLE_NAME": "t-templates",
        "PIPELINE_TEMPLATE_TAG_SCHEMA_STORAGE_TABLE_NAME": "t-tagschema",
        "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME": "t-buckets", "S3_ASSETAUXILIARY_STORAGE_BUCKET": "t-aux",
        "METADATA_SERVICE_LAMBDA_FUNCTION_NAME": "t-md-svc", "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME": "t-exec-v2",
        "PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME": "t-pexec",
        "PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE_NAME": "t-pin-md",
        "PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE_NAME": "t-pin-cfg",
        "WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME": "t-wf-inputs",
        "WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME": "t-wf-cfg",
        "WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE_NAME": "queue"}.items():
    os.environ.setdefault(_name, _value)

if "common.workflows.stepfunctions_builder" not in sys.modules:
    _stub = types.ModuleType("common.workflows.stepfunctions_builder")
    _stub.get_task_builder = lambda *a, **k: None
    sys.modules["common.workflows.stepfunctions_builder"] = _stub

from backend.backend.handlers.workflows import executeWorkflow as ewv2  # noqa: E402

eq = ewv2.eqm


@pytest.mark.unit
class TestQueueBusyAnswer:
    def test_a_busy_enqueue_becomes_the_busy_exception_not_the_full_one(self):
        queue_cfg = MagicMock()
        queue_cfg.cap_for.return_value = 1
        queue_cfg.fairness = "perAsset"
        queue_cfg.max_queued = 10
        with patch.object(ewv2, "_queue_table", return_value=MagicMock()), \
             patch.object(eq, "try_acquire_slot", return_value=False), \
             patch.object(eq, "enqueue", side_effect=eq.QueueBusy(eq.QUEUE_BUSY_MESSAGE)):
            with pytest.raises(ewv2.ExecutionQueueBusy):
                ewv2._take_slot_or_enqueue(
                    queue_cfg, "E1", {}, "db", "wf", "arn", {}, [], "bucket", "prefix", "", 100)

    def test_the_503_body_carries_the_message_and_the_code(self):
        source = inspect.getsource(ewv2)
        block = source[source.index("except ExecutionQueueBusy:"):]
        block = block[:block.index("except ", 10)]
        assert "statusCode=503" in block
        assert '{"message": eqm.QUEUE_BUSY_MESSAGE, "code": eqm.QUEUE_BUSY_ERROR_CODE}' in block
        assert eq.QUEUE_BUSY_MESSAGE != eq.QUEUE_FULL_MESSAGE
