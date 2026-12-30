# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The compliance trigger reads a run-time registered bucket's file indexer message exactly as a
configured bucket's, and logs and counts a body it cannot read (#1735).

The messages are the ones bucket sync publishes for one object of one registration on each ingest path
(`tests/handlers/indexing/runtimeBucketMessages.py`); the trigger's own handler reads them from its queue,
with the per-record evaluation step (`_evaluate_file_record`) stubbed to record what it was handed.
"""

import copy
import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("SNS_TOPIC_ARN", "arn:aws:sns:us-east-1:123456789012:test-indexer-topic")

from handlers.compliance import complianceTrigger as trigger  # noqa: E402
from tests.handlers.indexing.runtimeBucketMessages import (  # noqa: E402
    CHANGES,
    UNREADABLE_KEY,
    UNREADABLE_VALUE,
    bucket_sync_messages,
    from_topic,
    unreadable_counts,
    unreadable_message,
    without_origin,
)

CONSUMER = "complianceTrigger"


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


def _run(*records):
    """([(S3 record, message)] handed to the evaluation step, handler response, logger stand-in)."""
    handed = []

    def evaluate(s3_record, message, decided, batch=None):
        handed.append((copy.deepcopy(s3_record), copy.deepcopy(message)))

    log = MagicMock()
    with patch.object(trigger, "_evaluate_file_record", side_effect=evaluate), patch.object(trigger, "logger", log):
        response = trigger.lambda_handler({"Records": list(records)}, MagicMock())
    return handed, response, log


def _logged(log):
    return "\n".join(repr(call) for call in log.mock_calls)


@pytest.mark.unit
class TestARuntimeBucketMessageIsEvaluatedAsAConfiguredOne:
    @pytest.mark.parametrize("change", CHANGES)
    def test_the_evaluation_step_gets_the_same_record_and_message(self, messages, change):
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        configured_handed, configured_response, _ = _run(from_topic(configured))
        runtime_handed, runtime_response, _ = _run(from_topic(runtime))
        assert len(configured_handed) == 1  # control: the configured message is evaluated
        # The record (the trigger's shared helper read both envelopes before) and the message it comes in.
        assert [without_origin(r) for r, _ in runtime_handed] == [r for r, _ in configured_handed]
        assert [without_origin(m) for _, m in runtime_handed] == [without_origin(m) for _, m in configured_handed]
        assert runtime_response == configured_response == {"batchItemFailures": []}


@pytest.mark.unit
class TestABodyItCannotReadIsLoggedOnceAndCounted:
    def test_the_body_is_logged_with_its_shape_and_counted(self, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        handed, response, log = _run(from_topic(unreadable_message(), "bad"), from_topic(readable, "good"))
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1
        assert "objectKey" in str(warnings[0]) and "unexpectedField" in str(warnings[0])
        assert UNREADABLE_VALUE not in _logged(log) and UNREADABLE_KEY not in _logged(log)
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]
        # Control: the readable message of the same batch is evaluated; the unreadable one is not redriven.
        assert len(handed) == 1 and response == {"batchItemFailures": []}

    def test_a_queue_record_that_is_not_json_is_logged_and_counted(self, capsys):
        _, response, log = _run({"messageId": "x", "eventSource": "aws:sqs", "body": "not json"})
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1 and "not JSON" in str(warnings[0])
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]
        assert response == {"batchItemFailures": []}

    def test_control_a_readable_batch_writes_no_count(self, messages, capsys):
        [readable] = messages["created"]["runtime"]["file_indexer"]
        _run(from_topic(readable))
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == []
