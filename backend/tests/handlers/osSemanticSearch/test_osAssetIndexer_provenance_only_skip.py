# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The search asset indexer does not reindex a stream record the relay flagged as provenance-only."""

from unittest.mock import MagicMock

import pytest

from backend.tests.handlers.osSemanticSearch.test_osAssetIndexer_end_to_end import _load_asset_indexer

_FLAGGED = {
    "eventName": "MODIFY", "eventSource": "aws:dynamodb",
    "vamsProvenanceOnly": True,
    "dynamodb": {"Keys": {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}},
                 "NewImage": {"databaseId": {"S": "db"}, "assetId": {"S": "a1"},
                              "lastChangeSource": {"S": "metadataEdit"}}},
}


@pytest.mark.unit
class TestAssetIndexerSkipsFlaggedRecords:

    def test_a_flagged_modify_reads_and_writes_nothing(self):
        module = _load_asset_indexer()
        module.process_asset_index_request = MagicMock()
        result = module.handle_asset_stream(dict(_FLAGGED))
        assert result.success is True and result.operation == "skip"
        module.process_asset_index_request.assert_not_called()

    def test_an_unflagged_modify_is_still_indexed(self):
        module = _load_asset_indexer()
        module.process_asset_index_request = MagicMock(return_value="indexed")
        record = {k: v for k, v in _FLAGGED.items() if k != "vamsProvenanceOnly"}
        assert module.handle_asset_stream(record) == "indexed"
        request = module.process_asset_index_request.call_args.args[0]
        assert (request.databaseId, request.assetId, request.operation) == ("db", "a1", "index")

    def test_a_remove_is_still_deleted(self):
        module = _load_asset_indexer()
        module.process_asset_index_request = MagicMock(return_value="deleted")
        record = {"eventName": "REMOVE", "dynamodb": {"Keys": _FLAGGED["dynamodb"]["Keys"]}}
        assert module.handle_asset_stream(record) == "deleted"
        assert module.process_asset_index_request.call_args.args[0].operation == "delete"
