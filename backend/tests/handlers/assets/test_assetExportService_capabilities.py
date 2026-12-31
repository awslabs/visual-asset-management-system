# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset export carries the capability ids stored on each asset as `assetcapabilities`.

The ids are exported as stored, sorted, whether or not the registry still offers them, and an asset stored
before capabilities existed exports `[]`.
"""

import pytest

from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service, _ASSET
from tests.handlers.assets.test_assetExportService_download_controls import _Spies, _asset_item, _run_batch


@pytest.mark.unit
class TestExportCapabilities:
    def test_the_stored_ids_are_exported_even_when_the_registry_no_longer_offers_them(self):
        m = _load_asset_export_service()
        asset = {**_asset_item(), "assetCapabilities": ["goneCap", "probeBeta"]}
        entry = _run_batch(m, [asset], _Spies())[_ASSET]
        assert entry["assetcapabilities"] == ["goneCap", "probeBeta"]

    @pytest.mark.parametrize("stored", [None, []])
    def test_an_asset_without_capabilities_exports_an_empty_list(self, stored):
        m = _load_asset_export_service()
        asset = _asset_item()
        if stored is not None:
            asset["assetCapabilities"] = stored
        assert _run_batch(m, [asset], _Spies())[_ASSET]["assetcapabilities"] == []

    def test_the_export_model_declares_the_field_with_an_empty_default(self):
        from models.assetExport import AssetExportAssetModel
        assert AssetExportAssetModel.__fields__["assetcapabilities"].default == []
