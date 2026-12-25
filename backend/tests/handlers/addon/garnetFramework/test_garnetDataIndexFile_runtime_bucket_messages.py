# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet file indexer reads a run-time registered bucket's file indexer message exactly as a
configured bucket's, and logs and counts a body it cannot read (#1735).

The add-on is meant to work on run-time registered buckets. Before bucket sync wrote their events into the
configured path's envelope, this indexer read a nested SQS body only when it was an SNS `Notification`, so
every file of a run-time bucket was acknowledged as "0 successful, 0 failed" and never sent to Garnet,
with no log line. The messages are the ones bucket sync publishes for one object of one registration on
each ingest path (`tests/handlers/indexing/runtimeBucketMessages.py`); the indexer's own handler unwraps
them, with the per-record step (`handle_s3_notification`) stubbed to record what it was handed.
"""

import copy
from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.addon.garnetFramework.test_garnet_batch_item_failures import _load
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

CONSUMER = "garnetDataIndexFile"


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


@pytest.fixture
def indexer():
    return _load("garnetDataIndexFile.py", "runtime_messages")


def _run(indexer, *records):
    """(records handed to the per-record step, handler response, logger stand-in) for one batch."""
    handed = []

    def handle(record):
        handed.append(copy.deepcopy(record))
        return True

    log = MagicMock()
    with patch.object(indexer, "handle_s3_notification", side_effect=handle), patch.object(indexer, "logger", log):
        response = indexer.lambda_handler({"Records": list(records)}, MagicMock())
    return handed, response, log


def _logged(log):
    return "\n".join(repr(call) for call in log.mock_calls)


@pytest.mark.unit
class TestARuntimeBucketMessageIsSentAsAConfiguredOne:
    @pytest.mark.parametrize("change", CHANGES)
    def test_the_per_record_step_gets_the_same_record(self, indexer, messages, change):
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        configured_handed, configured_response, _ = _run(indexer, from_topic(configured))
        runtime_handed, runtime_response, _ = _run(indexer, from_topic(runtime))
        assert len(configured_handed) == 1  # control: the configured message is sent
        assert without_origin(runtime_handed) == configured_handed
        assert runtime_response["body"]["successful_records"] == configured_response["body"]["successful_records"] == 1
        assert runtime_response["batchItemFailures"] == configured_response["batchItemFailures"] == []


@pytest.mark.unit
class TestABodyItCannotReadIsLoggedOnceAndCounted:
    def test_the_body_is_logged_with_its_shape_and_counted(self, indexer, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        handed, response, log = _run(indexer, from_topic(unreadable_message(), "bad"),
                                     from_topic(readable, "good"))
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1
        assert "objectKey" in str(warnings[0]) and "unexpectedField" in str(warnings[0])
        assert UNREADABLE_VALUE not in _logged(log) and UNREADABLE_KEY not in _logged(log)
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]
        assert response["body"]["unreadable_records"] == 1
        # Control: the readable message of the same batch is sent; the unreadable one is not redriven.
        assert len(handed) == 1 and response["batchItemFailures"] == []

    def test_control_a_readable_batch_writes_no_count(self, indexer, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        _run(indexer, from_topic(readable))
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == []
