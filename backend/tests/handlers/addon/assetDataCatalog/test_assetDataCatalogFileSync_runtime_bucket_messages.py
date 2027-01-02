# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog file subscriber routes a run-time registered bucket's file indexer message
exactly as a configured bucket's (#1735).

The subscriber's queue is on the file indexer topic, so it gets the messages bucket sync publishes for a
run-time registered bucket as well as a configured one (`tests/handlers/indexing/runtimeBucketMessages.py`).
The handler reads them through the shared envelope walker; here the routing step (`route_s3`) is stubbed to
record the S3 record it was handed, and the apply and prune steps do nothing.
"""

import copy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogFileSync as fs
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


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


def _run(monkeypatch, *records):
    """(S3 records handed to the routing step, handler response, logger stand-in) for one batch."""
    handed = []

    def route(payload, route_ctx):
        handed.append(copy.deepcopy(payload))
        return object()

    log = MagicMock()
    clients = SimpleNamespace(s3=MagicMock(), asset_table=MagicMock(), bucket_table=MagicMock(),
                              state_table=MagicMock(), sqs=MagicMock())
    monkeypatch.setenv("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", "https://sqs.example/launcher")
    monkeypatch.setattr(fs, "file_sync_clients", lambda: clients)
    monkeypatch.setattr(fs, "route_s3", route)
    monkeypatch.setattr(fs, "_apply", lambda *args, **kwargs: None)
    monkeypatch.setattr(fs, "_prune", lambda *args, **kwargs: None)
    monkeypatch.setattr(fs, "logger", log)
    response = fs.lambda_handler({"Records": list(records)}, MagicMock())
    return handed, response, log


def _logged(log):
    return "\n".join(repr(call) for call in log.mock_calls)


@pytest.mark.unit
class TestARuntimeBucketMessageIsRoutedAsAConfiguredOne:
    @pytest.mark.parametrize("change", CHANGES)
    def test_the_routing_step_gets_the_same_record(self, monkeypatch, messages, change):
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        configured_handed, configured_response, _ = _run(monkeypatch, from_topic(configured))
        runtime_handed, runtime_response, _ = _run(monkeypatch, from_topic(runtime))
        assert len(configured_handed) == 1  # control: the configured message is routed
        assert without_origin(runtime_handed) == configured_handed
        assert runtime_response["batchItemFailures"] == configured_response["batchItemFailures"] == []


@pytest.mark.unit
class TestABodyItCannotReadIsLoggedOnceAndCounted:
    def test_the_body_is_logged_with_its_shape_and_counted(self, monkeypatch, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        handed, response, log = _run(monkeypatch, from_topic(unreadable_message(), "bad"),
                                     from_topic(readable, "good"))
        warnings = [call for call in log.warning.call_args_list if fs.CONSUMER in str(call)]
        assert len(warnings) == 1
        assert "objectKey" in str(warnings[0]) and "unexpectedField" in str(warnings[0])
        assert UNREADABLE_VALUE not in _logged(log) and UNREADABLE_KEY not in _logged(log)
        assert unreadable_counts(capsys.readouterr().out, fs.CONSUMER) == [1]
        # Control: the readable message of the same batch is routed; the unreadable one is not redriven.
        assert len(handed) == 1 and response["batchItemFailures"] == []

    def test_a_queue_body_that_is_not_a_notification_is_logged_and_counted(self, monkeypatch, capsys):
        _, response, log = _run(monkeypatch, {"messageId": "x", "eventSource": "aws:sqs",
                                              "body": '{"Records": []}'})
        warnings = [call for call in log.warning.call_args_list if fs.CONSUMER in str(call)]
        assert len(warnings) == 1 and "Records" in str(warnings[0])
        assert unreadable_counts(capsys.readouterr().out, fs.CONSUMER) == [1]
        assert response["batchItemFailures"] == []

    def test_control_a_readable_batch_writes_no_count(self, monkeypatch, messages, capsys):
        [readable] = messages["created"]["configured"]["file_indexer"]
        _run(monkeypatch, from_topic(readable))
        assert unreadable_counts(capsys.readouterr().out, fs.CONSUMER) == []
