# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workflow output writer composes a preview key, and the folder of an asset row without a stored location,
through the registration's layout (#1979): `{databaseId}/{assetId}` keeps two databases' assets with one id
apart."""

import pytest

from backend.tests.handlers.workflows.test_output_metadata_type_key import po  # noqa: E402

ASSET_ID_ROW = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "team1/", "assetLayout": "{assetId}"}
DATABASE_ROW = {"bucketId": "b2", "bucketName": "bkt", "baseAssetsPrefix": "team2/",
                "assetLayout": "{databaseId}/{assetId}"}


@pytest.mark.unit
class TestWorkflowOutputDestination:
    def test_a_preview_of_a_database_layout_asset(self):
        asset = {"databaseId": "dbA", "assetId": "x", "assetLocation": {"Key": "team2/dbA/x/"}}
        assert po._destination_key({"relativeFilePath": "/p/thumb.png", "fileType": "preview"}, asset,
                                   DATABASE_ROW) == "team2/previews/dbA/x/thumb.png"
        assert po._destination_key({"relativeFilePath": "/p/thumb.png", "fileType": "preview"}, asset,
                                   ASSET_ID_ROW) == "team1/previews/x/thumb.png"

    def test_a_file_of_an_asset_row_without_a_location(self):
        asset = {"databaseId": "dbA#deleted", "assetId": "x"}
        assert po._destination_key({"relativeFilePath": "/a.glb"}, asset, DATABASE_ROW) == "team2/dbA/x/a.glb"
        assert po._destination_key({"relativeFilePath": "/a.glb"}, asset, ASSET_ID_ROW) == "team1/x/a.glb"
