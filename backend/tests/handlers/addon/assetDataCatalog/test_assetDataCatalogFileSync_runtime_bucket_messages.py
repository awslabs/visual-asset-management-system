# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog file subscriber is one of the file indexer topic's consumers, so it gets a
run-time registered bucket's message as well as a configured bucket's (#1735).

Until the handler replaces it, the function is a shell: it must hand every record back as a batch item
failure, the run-time one included, so no message is deleted unprocessed, and it must not log the object
key. The messages are the ones bucket sync publishes for one object of one registration
(`tests/handlers/indexing/runtimeBucketMessages.py`).
"""

from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogFileSync as fs
from tests.handlers.indexing.runtimeBucketMessages import CHANGES, KEY, bucket_sync_messages, from_topic


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


def _run(monkeypatch, *records):
    log = MagicMock()
    monkeypatch.setattr(fs, "logger", log)
    return fs.lambda_handler({"Records": list(records)}, MagicMock()), log


@pytest.mark.unit
class TestTheShellKeepsEveryMessageOnTheQueue:
    @pytest.mark.parametrize("change", CHANGES)
    def test_a_runtime_bucket_message_is_handed_back_like_a_configured_one(self, monkeypatch, messages, change):
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        response, log = _run(monkeypatch, from_topic(configured, "configured"), from_topic(runtime, "runtime"))
        assert response["batchItemFailures"] == [{"itemIdentifier": "configured"}, {"itemIdentifier": "runtime"}]
        assert KEY not in "\n".join(repr(call) for call in log.mock_calls)
