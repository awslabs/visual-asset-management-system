# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset export leaves out the files of assets nested inside the exported asset's location.

A file belongs to the deepest stored location that holds it (``common.assetLocations``), and every
file route leaves a nested asset's keys alone. Export listed everything under the exported asset's
location, so the nested asset's files were returned (and, for a distributable asset with
``generatePresignedUrls``, signed) as the parent's. The listing now takes the asset's
``NestedLocations`` and drops those keys before they are built or counted against the file budget.
"""

import sys
from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.assets.test_assetExportService_authz_fail_closed import (  # noqa: E402
    _load_asset_export_service,
    _DB,
    _ASSET,
)
from tests.handlers.assets.test_assetExportService_file_paging import (  # noqa: E402
    _CountingQueryClient,
    _FakeS3,
    _asset_item,
    _run_batch,
)

al = sys.modules["common.assetLocations"]

PARENT_PREFIX = f"{_DB}/{_ASSET}/"
NESTED_LOCATION = f"{PARENT_PREFIX}inner/"
KEYS = [f"{PARENT_PREFIX}own.glb", f"{PARENT_PREFIX}sub/own2.glb",
        f"{NESTED_LOCATION}theirs.glb", f"{NESTED_LOCATION}deeper/theirs2.glb"]


def _nested():
    return al.NestedLocations(
        PARENT_PREFIX, [al.LocationEntry(_DB, "inner-asset", "bucket-1", NESTED_LOCATION)], source="index")


@pytest.mark.unit
class TestExportLeavesNestedAssetFilesOut:
    def test_listing_drops_keys_a_nested_location_holds(self):
        m = _load_asset_export_service()
        s3 = _FakeS3({PARENT_PREFIX: KEYS})
        with patch.object(m, "s3_client", s3):
            files = m.list_s3_files("bucket-name", PARENT_PREFIX, exclude_folders=True, nested=_nested())
        assert [f["key"] for f in files] == KEYS[:2]

    def test_without_nested_locations_every_key_is_listed(self):
        m = _load_asset_export_service()
        s3 = _FakeS3({PARENT_PREFIX: KEYS})
        with patch.object(m, "s3_client", s3):
            files = m.list_s3_files("bucket-name", PARENT_PREFIX, exclude_folders=True)
        assert sorted(f["key"] for f in files) == sorted(KEYS)

    def test_nested_keys_do_not_spend_the_file_budget(self):
        m = _load_asset_export_service()
        s3 = _FakeS3({PARENT_PREFIX: KEYS})
        with patch.object(m, "s3_client", s3):
            files = m.list_s3_files("bucket-name", PARENT_PREFIX, max_objects=2, exclude_folders=True,
                                    nested=_nested())
        assert [f["key"] for f in files] == KEYS[:2]

    def test_export_of_the_parent_returns_and_signs_only_its_own_files(self):
        m = _load_asset_export_service()
        s3 = _FakeS3({PARENT_PREFIX: KEYS})
        asset = dict(_asset_item(), isDistributable=True)
        with patch.object(m, "nested_locations_of_asset", MagicMock(return_value=_nested())):
            entries, _ = _run_batch(m, s3, _CountingQueryClient(), [asset], generatePresignedUrls=True)
        files = entries[0]["files"]
        assert sorted(f["relativePath"] for f in files) == ["/own.glb", "/sub/own2.glb"]
        assert not any("inner" in f["relativePath"] for f in files)
