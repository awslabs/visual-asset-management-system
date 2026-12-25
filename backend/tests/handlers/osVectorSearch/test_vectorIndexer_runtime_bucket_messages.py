# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The vector indexer (natural-language search) reads a run-time registered bucket's file indexer message
exactly as a configured bucket's, and logs and counts a body it cannot read (#1735).

The messages are the ones bucket sync publishes for one object of one registration on each ingest path
(`tests/handlers/indexing/runtimeBucketMessages.py`); the indexer's own handler unwraps them, with the
per-record step (`handle_s3_record`) stubbed to record what it was handed.
"""

import copy
from unittest.mock import MagicMock, patch

import pytest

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
from tests.handlers.osVectorSearch.vectorsearch_support import load_handler

CONSUMER = "vectorIndexer"


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


@pytest.fixture
def indexer():
    module = load_handler("vectorIndexer")
    module.asset_storage_table = MagicMock()
    module.s3_asset_buckets_table = MagicMock()
    return module


def _run(indexer, *records):
    """([(record, bucket hint, prefix hint)] handed to the per-record step, response, logger stand-in)."""
    handed = []

    def handle(record, bucket_name_hint, bucket_prefix_hint, time_left=None):
        handed.append((copy.deepcopy(record), bucket_name_hint, bucket_prefix_hint))
        return indexer.Outcome(True, "put")

    log = MagicMock()
    with patch.object(indexer, "handle_s3_record", side_effect=handle), patch.object(indexer, "logger", log):
        response = indexer.lambda_handler({"Records": list(records)}, MagicMock())
    return handed, response, log


def _logged(log):
    return "\n".join(repr(call) for call in log.mock_calls)


@pytest.mark.unit
class TestARuntimeBucketMessageIsIndexedAsAConfiguredOne:
    @pytest.mark.parametrize("change", CHANGES)
    def test_the_per_record_step_gets_the_same_record_and_hints(self, indexer, messages, change):
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        configured_handed, configured_response, _ = _run(indexer, from_topic(configured))
        runtime_handed, runtime_response, _ = _run(indexer, from_topic(runtime))
        assert len(configured_handed) == 1  # control: the configured message is dispatched
        assert without_origin(runtime_handed) == without_origin(configured_handed)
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
        # Control: the readable message of the same batch is dispatched; the unreadable one is not redriven.
        assert len(handed) == 1 and response["batchItemFailures"] == []

    def test_control_a_readable_batch_writes_no_count(self, indexer, messages, capsys):
        [readable] = messages["created"]["runtime"]["file_indexer"]
        _run(indexer, from_topic(readable))
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == []
