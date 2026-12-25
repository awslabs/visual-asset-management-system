# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Physna file sync reads a run-time registered bucket's file indexer message exactly as a configured
bucket's, and logs and counts a body it cannot read (#1735).

The add-on is meant to work on run-time registered buckets. Before bucket sync wrote their events into the
configured path's envelope, this function read a nested SQS body only when it was an SNS `Notification`
and skipped any other with no log line, so a run-time bucket's files were never synced. The messages are
the ones bucket sync publishes for one object of one registration on each ingest path
(`tests/handlers/indexing/runtimeBucketMessages.py`); the function's own handler unwraps them, with the
per-record step (`_safe_handle_s3_record`) stubbed to record what it was handed.
"""

import copy
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.addon.physna import physnaFileSync as pfs
from tests.handlers.indexing.runtimeBucketMessages import (
    CHANGES,
    UNREADABLE_KEY,
    UNREADABLE_VALUE,
    bucket_sync_messages,
    from_topic,
    unreadable_counts,
    unreadable_message,
    without_origin,
)

CONSUMER = "physnaFileSync"


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


def _run(monkeypatch, *records):
    """(records handed to the per-record step, handler response, logger stand-in) for one batch."""
    handed = []

    def handle(record):
        handed.append(copy.deepcopy(record))
        return True

    log = MagicMock()
    monkeypatch.setattr(pfs, "_safe_handle_s3_record", handle)
    monkeypatch.setattr(pfs, "logger", log)
    response = pfs.lambda_handler({"Records": list(records)}, MagicMock())
    return handed, response, log


def _logged(log):
    return "\n".join(repr(call) for call in log.mock_calls)


@pytest.mark.unit
class TestARuntimeBucketMessageIsSyncedAsAConfiguredOne:
    @pytest.mark.parametrize("change", CHANGES)
    def test_the_per_record_step_gets_the_same_record(self, monkeypatch, messages, change):
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        configured_handed, configured_response, _ = _run(monkeypatch, from_topic(configured))
        runtime_handed, runtime_response, _ = _run(monkeypatch, from_topic(runtime))
        assert len(configured_handed) == 1  # control: the configured message is synced
        assert without_origin(runtime_handed) == configured_handed
        assert runtime_response["body"]["successful"] == configured_response["body"]["successful"] == 1
        assert runtime_response["batchItemFailures"] == configured_response["batchItemFailures"] == []


@pytest.mark.unit
class TestABodyItCannotReadIsLoggedOnceAndCounted:
    def test_the_body_is_logged_with_its_shape_and_counted(self, monkeypatch, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        handed, response, log = _run(monkeypatch, from_topic(unreadable_message(), "bad"),
                                     from_topic(readable, "good"))
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1
        assert "objectKey" in str(warnings[0]) and "unexpectedField" in str(warnings[0])
        assert UNREADABLE_VALUE not in _logged(log) and UNREADABLE_KEY not in _logged(log)
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]
        # Control: the readable message of the same batch is synced; the unreadable one is not redriven.
        assert len(handed) == 1 and response["batchItemFailures"] == []

    def test_a_queue_body_that_is_not_a_notification_is_logged_and_counted(self, monkeypatch, capsys):
        _, response, log = _run(monkeypatch, {"messageId": "x", "eventSource": "aws:sqs",
                                              "body": '{"Records": []}'})
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1 and "Records" in str(warnings[0])
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]
        assert response["batchItemFailures"] == []

    def test_control_a_readable_batch_writes_no_count(self, monkeypatch, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        _run(monkeypatch, from_topic(readable))
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == []
