# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet asset and database entities say where an asset's files are (#2398).

A consumer cannot build an asset's folder from `baseAssetsPrefix` plus the asset id: the folder can be
`{prefix}{databaseId}/{assetId}/` or any stored location (`bucketExistingKey`). `VAMSAsset` carries
`assetLocation`, the asset's location in its bucket (the stored `assetLocation.Key`, or the folder the
registration's layout derives for a row that stores none), and `VAMSDatabase` carries the registration's
`assetLayout`.
"""

import pytest

from backend.backend.handlers.addon.garnetFramework import garnetDataIndexAsset as ga
from backend.backend.handlers.addon.garnetFramework import garnetDataIndexDatabase as gd

DB_LAYOUT = "{databaseId}/{assetId}"


def _bucket(layout="{assetId}"):
    return {"bucketId": "reg-1", "bucketName": "asset-bucket", "baseAssetsPrefix": "team1/", "assetLayout": layout}


def _asset(**extra):
    return {"databaseId": "db1", "assetId": "a1", "assetName": "A1", "bucketId": "reg-1", **extra}


@pytest.mark.unit
class TestAssetLocationProperty:
    def test_a_stored_folder_location_is_sent(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset(assetLocation={"Key": "existing/folder/"}), _bucket())
        assert entity["assetLocation"] == {"type": "Property", "value": "existing/folder/"}

    def test_a_stored_single_file_location_is_sent_without_a_leading_slash(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset(assetLocation={"Key": "/proj/model.glb"}), _bucket())
        assert entity["assetLocation"]["value"] == "proj/model.glb"

    def test_a_database_layout_row_without_a_location_derives_its_database_folder(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset(), _bucket(DB_LAYOUT))
        assert entity["assetLocation"]["value"] == "team1/db1/a1/"

    def test_an_asset_id_layout_row_without_a_location_derives_its_folder(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset(), _bucket())
        assert entity["assetLocation"]["value"] == "team1/a1/"

    def test_an_archived_row_derives_the_live_database_folder(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset(databaseId="db1#deleted"), _bucket(DB_LAYOUT))
        assert entity["assetLocation"]["value"] == "team1/db1/a1/"

    def test_a_stored_location_is_sent_without_bucket_details(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset(assetLocation={"Key": "existing/folder/"}))
        assert entity["assetLocation"]["value"] == "existing/folder/"

    def test_no_location_and_no_bucket_details_sends_no_property(self):
        entity = ga.convert_asset_to_ngsi_ld(_asset())
        assert "assetLocation" not in entity


@pytest.mark.unit
class TestDatabaseAssetLayoutProperty:
    @pytest.mark.parametrize("layout", ["{assetId}", DB_LAYOUT])
    def test_the_registration_layout_is_sent(self, layout):
        entity = gd.convert_database_to_ngsi_ld({"databaseId": "db1"}, _bucket(layout))
        assert entity["assetLayout"] == {"type": "Property", "value": layout}

    def test_no_bucket_details_sends_no_layout(self):
        entity = gd.convert_database_to_ngsi_ld({"databaseId": "db1"})
        assert "assetLayout" not in entity
