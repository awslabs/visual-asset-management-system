# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset export of an asset on a disconnected bucket registration answers the 409 (#1769, in-dev D3).

The export lists each authorized asset's files in a worker pool, and the loop that collects the listings
caught every error, logged it and left the asset out, so an export of a disconnected asset answered 200 with
`assets: []`. The loop now lets `BucketNotConnectedError` through, and the export route answers it with the
one 409. Driven through `export_assets` with the real bucket lookup over a registration row stored `retired`.
"""

from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
from tests.handlers.assets.test_assetExportService_file_paging import (
    _CountingQueryClient,
    _FakeS3,
    _PREFIX,
    _asset_item,
    _keys,
    _offline_patches,
)

DISCONNECTED = {"bucketId": "bucket-1", "bucketName": "bucket-name", "baseAssetsPrefix": "db1/", "retired": True}
CONNECTED = {"bucketId": "bucket-1", "bucketName": "bucket-name", "baseAssetsPrefix": "db1/"}


def _export(m, row):
    buckets_table = MagicMock()
    buckets_table.query.return_value = {"Items": [dict(row)]}
    assets = [_asset_item()]
    patches = [p for p in _offline_patches(m, _FakeS3({_PREFIX: _keys(3)}), _CountingQueryClient(), assets)
               if getattr(p, "attribute", None) != "get_default_bucket_details"]
    patches.append(patch.object(m, "buckets_table", buckets_table))
    for one in patches:
        one.start()
    m.bucket_cache.clear()
    try:
        request_model = m.AssetExportRequestModel(fetchAssetRelationships=False)
        return m.export_assets("db1", assets[0]["assetId"], request_model, {"tokens": ["alice"], "roles": []},
                               {"requestContext": {}})
    finally:
        m.bucket_cache.clear()
        for one in reversed(patches):
            one.stop()


@pytest.mark.unit
class TestExportOfADisconnectedAsset:
    def test_the_export_raises_the_409_instead_of_an_empty_page(self):
        m = _load_asset_export_service()
        with pytest.raises(Exception) as raised:
            _export(m, DISCONNECTED)
        assert type(raised.value).__name__ == "BucketNotConnectedError"
        assert raised.value.status_code == 409

    def test_a_connected_asset_still_exports_its_files(self):
        m = _load_asset_export_service()
        result = _export(m, CONNECTED)
        assert len(result["assets"]) == 1
        assert len(result["assets"][0]["files"]) == 3
