# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A registration's layout decides a new asset's folder and its previews' folder (#1979).

`layout_of` reads the stored `assetLayout` (a row without one is from an earlier version: `{assetId}`);
`derive_location` and `derive_asset_preview_prefix` compose the folders; `parse_layout` reads the ids a key
names. The workflow output writer composes its destination through them.
"""

import pytest

from common import bucketRegistrations
from common.assetLocations import (
    ASSET_LAYOUT_ASSET_ID,
    ASSET_LAYOUT_DATABASE_ASSET_ID,
    ParsedKey,
    derive_asset_preview_prefix,
    derive_location,
    layout_fields,
    layout_of,
    names_database,
    parse_layout,
)

ASSET_ID_ROW = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "team1/", "assetLayout": "{assetId}"}
DATABASE_ROW = {"bucketId": "b2", "bucketName": "bkt", "baseAssetsPrefix": "team2/",
                "assetLayout": "{databaseId}/{assetId}"}
EARLIER_ROW = {"bucketId": "b3", "bucketName": "bkt", "baseAssetsPrefix": "/"}


@pytest.mark.unit
class TestLayoutOf:
    def test_a_row_from_an_earlier_version_is_asset_id(self):
        assert layout_of(EARLIER_ROW) == ASSET_LAYOUT_ASSET_ID
        assert layout_of(None) == ASSET_LAYOUT_ASSET_ID
        assert layout_of({"assetLayout": "projects/{assetId}"}) == ASSET_LAYOUT_ASSET_ID

    def test_the_stored_layout_is_read(self):
        assert layout_of(ASSET_ID_ROW) == ASSET_LAYOUT_ASSET_ID
        assert layout_of(DATABASE_ROW) == ASSET_LAYOUT_DATABASE_ASSET_ID
        assert names_database(DATABASE_ROW) and not names_database(ASSET_ID_ROW)
        assert layout_fields(EARLIER_ROW) == {"assetLayout": "{assetId}"}

    def test_the_registration_module_reexports_it(self):
        assert bucketRegistrations.layout_of(DATABASE_ROW) == "{databaseId}/{assetId}"


@pytest.mark.unit
class TestComposition:
    def test_an_asset_folder_follows_the_layout(self):
        assert derive_location(ASSET_ID_ROW, "dbA", "x") == "team1/x/"
        assert derive_location(DATABASE_ROW, "dbA", "x") == "team2/dbA/x/"
        assert derive_location(EARLIER_ROW, "dbA", "x") == "x/"
        assert derive_location({**DATABASE_ROW, "baseAssetsPrefix": "/"}, "dbA", "x") == "dbA/x/"

    def test_two_databases_get_two_folders_for_one_asset_id(self):
        assert derive_location(DATABASE_ROW, "dbA", "x") != derive_location(DATABASE_ROW, "dbB", "x")
        assert (derive_asset_preview_prefix(DATABASE_ROW, "dbA", "x")
                != derive_asset_preview_prefix(DATABASE_ROW, "dbB", "x"))

    def test_preview_folders_follow_the_layout(self):
        assert derive_asset_preview_prefix(ASSET_ID_ROW, "dbA", "x") == "team1/previews/x/"
        assert derive_asset_preview_prefix(DATABASE_ROW, "dbA", "x") == "team2/previews/dbA/x/"
        assert derive_asset_preview_prefix(EARLIER_ROW, "", "x") == "previews/x/"

    def test_a_database_layout_without_a_database_id_is_refused(self):
        with pytest.raises(ValueError):
            derive_location(DATABASE_ROW, "", "x")
        with pytest.raises(ValueError):
            derive_asset_preview_prefix(DATABASE_ROW, None, "x")


@pytest.mark.unit
class TestParseLayout:
    def test_an_asset_id_key(self):
        assert parse_layout(ASSET_ID_ROW, "team1/x/a/b.glb") == ParsedKey(None, "x", "team1/x/")
        assert parse_layout(ASSET_ID_ROW, "/team1/x/") == ParsedKey(None, "x", "team1/x/")
        assert parse_layout(ASSET_ID_ROW, "team1/x") is None
        assert parse_layout(ASSET_ID_ROW, "other/x/a.glb") is None

    def test_a_database_key(self):
        assert parse_layout(DATABASE_ROW, "team2/dbA/x/a.glb") == ParsedKey("dbA", "x", "team2/dbA/x/")
        assert parse_layout(DATABASE_ROW, "team2/dbA/x/") == ParsedKey("dbA", "x", "team2/dbA/x/")
        # A key directly under the database folder names no asset
        assert parse_layout(DATABASE_ROW, "team2/dbA/a.glb") is None
        assert parse_layout(DATABASE_ROW, "team2/dbA/") is None
        assert parse_layout(DATABASE_ROW, "team2//x/a.glb") is None

    def test_a_root_registration(self):
        root = {**DATABASE_ROW, "baseAssetsPrefix": "/"}
        assert parse_layout(root, "dbA/x/a.glb") == ParsedKey("dbA", "x", "dbA/x/")
        assert parse_layout(EARLIER_ROW, "x/a.glb") == ParsedKey(None, "x", "x/")
