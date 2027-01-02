# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset export counts as a standard download only when it issued file URLs (#3103).

One download action per asset that received at least one URL, every URL a file delivery. A metadata-only
export, a non-distributable asset and a file the signer could not sign count nothing.
"""

from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
from tests.handlers.assets.test_assetExportService_download_controls import (
    _ASSET,
    _DB,
    _OTHER_ASSET,
    _SIGNED_URL,
    _Spies,
    _asset_item,
    _live_keys,
    _run_batch,
)


def _counted(m, assets, spies, **overrides):
    counter = MagicMock()
    with patch.object(m, "count_download", counter):
        _run_batch(m, assets, spies, **overrides)
    return counter


@pytest.mark.unit
class TestExportUsageMetrics:
    def test_an_export_with_urls_is_one_standard_download_action_for_the_asset(self):
        m = _load_asset_export_service()
        counter = _counted(m, [_asset_item()], _Spies(), generatePresignedUrls=True)
        counter.assert_called_once()
        args, kwargs = counter.call_args
        assert args[:3] == (_DB, _ASSET, "alice")
        assert kwargs["file_paths"] == ["/model.glb", "/texture.png"] and kwargs["file_count"] == 2
        assert "context" not in kwargs  # standard

    def test_a_metadata_only_export_counts_nothing(self):
        m = _load_asset_export_service()
        counter = _counted(m, [_asset_item()], _Spies(), generatePresignedUrls=False)
        counter.assert_not_called()

    def test_a_non_distributable_asset_counts_nothing(self):
        m = _load_asset_export_service()
        counter = _counted(m, [_asset_item(distributable=False)], _Spies(), generatePresignedUrls=True)
        counter.assert_not_called()

    def test_only_signed_files_are_counted(self):
        m = _load_asset_export_service()
        spies = _Spies()
        texture_key = _live_keys(_ASSET)[1]
        spies.sign.side_effect = lambda bucket, key, version_id: None if key == texture_key else _SIGNED_URL
        counter = _counted(m, [_asset_item()], spies, generatePresignedUrls=True)
        assert counter.call_args.kwargs["file_paths"] == ["/model.glb"]

    def test_each_asset_with_urls_counts_for_itself(self):
        m = _load_asset_export_service()
        counter = _counted(m, [_asset_item(), _asset_item(_OTHER_ASSET)], _Spies(), generatePresignedUrls=True)
        assert counter.call_count == 2
        counted_assets = {call.args[1] for call in counter.call_args_list}
        assert counted_assets == {_ASSET, _OTHER_ASSET}
