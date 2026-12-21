# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet indexers' bucket details carry the registration's folder layout (#2397).

`common.assetLocations.derive_location` builds the folder of an asset row that stores no location from
the registration's `assetLayout`; a registration dict without it reads as `{assetId}`. The Physna helper
already passes `layout_fields(bucket)`; the three Garnet `get_bucket_details` helpers now do too, so a
location-less row on a `{databaseId}/{assetId}` registration resolves to `{prefix}{databaseId}/{assetId}/`.
"""

import sys
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.addon.garnetFramework import garnetDataIndexAsset as ga
from backend.backend.handlers.addon.garnetFramework import garnetDataIndexDatabase as gd
from backend.backend.handlers.addon.garnetFramework import garnetDataIndexFile as gf

fa = sys.modules["common.fileAttribution"]

MODULES = [ga, gd, gf]
DB_LAYOUT = "{databaseId}/{assetId}"


def _buckets_table(row):
    table = MagicMock()
    table.query.return_value = {"Items": [row]}
    return table


def _row(**extra):
    return {"bucketId": "reg-1", "bucketName": "asset-bucket", "baseAssetsPrefix": "team1/", **extra}


@pytest.mark.unit
@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
class TestBucketDetailsLayout:
    def test_a_database_layout_registration_keeps_its_layout(self, module, monkeypatch):
        monkeypatch.setattr(module, "s3_asset_buckets_table", _buckets_table(_row(assetLayout=DB_LAYOUT)))
        details = module.get_bucket_details("reg-1")
        assert details["assetLayout"] == DB_LAYOUT

    def test_a_row_without_a_layout_reads_as_asset_id(self, module, monkeypatch):
        monkeypatch.setattr(module, "s3_asset_buckets_table", _buckets_table(_row()))
        details = module.get_bucket_details("reg-1")
        assert details["assetLayout"] == "{assetId}"

    def test_a_location_less_row_derives_the_database_folder(self, module, monkeypatch):
        monkeypatch.setattr(module, "s3_asset_buckets_table", _buckets_table(_row(assetLayout=DB_LAYOUT)))
        details = module.get_bucket_details("reg-1")
        assert fa.stored_location({"databaseId": "db1", "assetId": "a1"}, details) == "team1/db1/a1/"
