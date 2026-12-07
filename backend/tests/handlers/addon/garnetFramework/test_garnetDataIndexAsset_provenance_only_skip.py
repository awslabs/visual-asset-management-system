# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet asset indexer does not re-send an entity for a record the relay flagged provenance-only."""

import importlib.util
import os
from unittest.mock import MagicMock, patch

import pytest

_PATH = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..",
    "backend", "handlers", "addon", "garnetFramework", "garnetDataIndexAsset.py"))

_RECORD = {
    "eventName": "MODIFY",
    "dynamodb": {"Keys": {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}},
                 "NewImage": {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}}},
}


@pytest.fixture
def garnet():
    spec = importlib.util.spec_from_file_location("garnetDataIndexAsset_provenance_skip", _PATH)
    module = importlib.util.module_from_spec(spec)
    with patch("boto3.resource", return_value=MagicMock()), patch("boto3.client", return_value=MagicMock()):
        spec.loader.exec_module(module)
    module.get_asset_details = MagicMock(return_value=None)
    return module


@pytest.mark.unit
class TestGarnetAssetIndexerSkipsFlaggedRecords:

    def test_a_flagged_modify_loads_nothing(self, garnet):
        assert garnet.handle_asset_stream({**_RECORD, "vamsProvenanceOnly": True}) is True
        garnet.get_asset_details.assert_not_called()

    def test_an_unflagged_modify_still_loads_the_asset(self, garnet):
        garnet.handle_asset_stream(dict(_RECORD))
        garnet.get_asset_details.assert_called_once_with("db", "a1")
