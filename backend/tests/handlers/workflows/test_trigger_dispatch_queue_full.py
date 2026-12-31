# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file-upload trigger launch the workflow execution queue refuses as full (429) is deferred, not lost.

The launch goes back to the dispatch queue with a delay, as a launch over its rate limit does, and after
MAX_RATE_DEFERS deferrals moves to the dead-letter queue with a reason. A system-slot 429 is not a queue-full
answer, and the dispatcher's copy of the message is the queue's own."""

import io
import json
import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("WORKFLOW_TRIGGERS_STORAGE_TABLE_NAME", "t-triggers")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "t-buckets")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")

from backend.backend.common.workflows import dispatchMetrics as dm  # noqa: E402
from backend.backend.common.workflows import executionQueue as eq  # noqa: E402
from backend.backend.common.workflows import launchThrottle as lt  # noqa: E402
from backend.backend.handlers.workflows.sfn import workflowTriggerDispatch as wd  # noqa: E402


def _answer(status, message):
    payload = json.dumps({"statusCode": status, "body": json.dumps({"message": message})}).encode("utf-8")
    return {"Payload": io.BytesIO(payload)}


@pytest.fixture(autouse=True)
def _fresh_counters():
    wd._counters.reset()
    yield


@pytest.mark.unit
class TestQueueFullDeferral:
    def test_the_dispatcher_matches_the_queue_message(self):
        assert wd.QUEUE_FULL_MESSAGE == eq.QUEUE_FULL_MESSAGE

    def test_a_full_queue_defers_the_launch_with_one_more_deferral(self):
        sent = MagicMock()
        with patch.object(wd.ewi, "invoke_execute_workflow", return_value=_answer(429, eq.QUEUE_FULL_MESSAGE)), \
             patch.object(wd, "_send_deferred_launch", sent), \
             patch.object(wd, "_dispatch_queue_url", "q"), patch.object(wd, "_dispatch_dlq_url", "dlq"):
            assert wd._invoke_execute("db", "wf", {"outputAssetId": "a"}, defer_count=2) is False
        args, kwargs = sent.call_args
        assert args[0] == "q" and args[4] == 3 and kwargs["delay_seconds"] > 0
        counts = wd._counters.snapshot()
        assert counts[dm.LAUNCHES_QUEUE_FULL_DEFERRED] == 1 and counts[dm.LAUNCHES_FAILED] == 0

    def test_past_the_deferral_bound_the_launch_goes_to_the_dead_letter_queue(self):
        sent = MagicMock()
        with patch.object(wd.ewi, "invoke_execute_workflow", return_value=_answer(429, eq.QUEUE_FULL_MESSAGE)), \
             patch.object(wd, "_send_deferred_launch", sent), \
             patch.object(wd, "_dispatch_queue_url", "q"), patch.object(wd, "_dispatch_dlq_url", "dlq"):
            wd._invoke_execute("db", "wf", {}, defer_count=lt.MAX_RATE_DEFERS)
        args, kwargs = sent.call_args
        assert args[0] == "dlq" and kwargs["reason"] == wd.QUEUE_FULL_DEFER_REASON
        assert wd._counters.snapshot()[dm.LAUNCHES_RATE_DEAD_LETTERED] == 1

    def test_another_429_is_a_failed_launch_as_before(self):
        sent = MagicMock()
        with patch.object(wd.ewi, "invoke_execute_workflow", return_value=_answer(429, "busy")), \
             patch.object(wd, "_send_deferred_launch", sent):
            assert wd._invoke_execute("db", "wf", {}) is False
        sent.assert_not_called()
        assert wd._counters.snapshot()[dm.LAUNCHES_FAILED] == 1

    def test_a_deferral_that_cannot_be_sent_counts_a_failed_launch(self):
        with patch.object(wd.ewi, "invoke_execute_workflow", return_value=_answer(429, eq.QUEUE_FULL_MESSAGE)), \
             patch.object(wd, "_dispatch_queue_url", ""):
            wd._invoke_execute("db", "wf", {})
        assert wd._counters.snapshot()[dm.LAUNCHES_FAILED] == 1
