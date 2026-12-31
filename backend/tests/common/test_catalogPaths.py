# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""common.catalogPaths: the catalog folder key and the asset-relative path, from the asset's own row.

Two registrations, one per layout, and rows that store their own location: nothing here composes a key
from a base prefix and an asset id.
"""

import inspect

import pytest

from common import assetLocations, fileAttribution
from common import catalogPaths as cp

pytestmark = pytest.mark.unit

FLAT = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "assets/", "assetLayout": "{assetId}"}
BY_DATABASE = {"bucketId": "b2", "bucketName": "bkt2", "baseAssetsPrefix": "team1/",
               "assetLayout": "{databaseId}/{assetId}"}


def _row(key, database_id="dbA", asset_id="a1"):
    row = {"databaseId": database_id, "assetId": asset_id}
    if key is not None:
        row["assetLocation"] = {"Key": key}
    return row


class TestAssetRootKey:
    @pytest.mark.parametrize("row,registration,expected", [
        (_row("assets/a1/"), FLAT, "assets/a1/"),
        (_row("/scans/a1/"), FLAT, "scans/a1/"),
        (_row("assets/projects/p7/"), FLAT, "assets/projects/p7/"),
        (_row("team1/dbA/a9/", asset_id="a9"), BY_DATABASE, "team1/dbA/a9/"),
        (_row("assets/a1"), FLAT, "assets/a1"),
    ])
    def test_the_stored_root_without_leading_slashes(self, row, registration, expected):
        assert cp.asset_root_key(row, registration) == expected
        assert cp.asset_root_key(row, registration) == fileAttribution.stored_location(row, registration)

    def test_a_single_file_location_is_not_a_folder(self):
        assert not assetLocations.is_folder_location(cp.asset_root_key(_row("assets/a1"), FLAT))


class TestCatalogKey:
    def test_flat_layout(self):
        assert cp.catalog_key(_row("assets/a1/"), "parquet/t1/part-0.parquet", FLAT, None) == \
            "assets/a1/.vams-catalog/parquet/t1/part-0.parquet"

    def test_by_database_layout(self):
        row = _row("team1/dbA/a9/", asset_id="a9")
        assert cp.catalog_key(row, "parquet/t1/part-0.parquet", BY_DATABASE, None) == \
            "team1/dbA/a9/.vams-catalog/parquet/t1/part-0.parquet"

    def test_an_existing_folder_root_is_used_as_stored(self):
        assert cp.catalog_key(_row("assets/projects/p7/"), "schema.json", FLAT, None) == \
            "assets/projects/p7/.vams-catalog/schema.json"

    @pytest.mark.parametrize("relative", ["../x", "/abs", "a//b", "", "a/../b", "a/", "./x", "a/./b", ".", "..",
                                          "a\\b", "a\x00b", "a\nb", "a\x7fb"])
    def test_a_relative_path_that_is_not_plain_raises(self, relative):
        with pytest.raises(cp.CatalogPathError):
            cp.catalog_key(_row("assets/a1/"), relative, FLAT, None)

    def test_a_key_over_the_s3_limit_raises_and_the_limit_itself_passes(self):
        row = _row("assets/a1/")
        prefix = "assets/a1/.vams-catalog/"
        fits = "k" * (cp.MAX_KEY_BYTES - len(prefix))
        assert len(cp.catalog_key(row, fits, FLAT, None).encode()) == cp.MAX_KEY_BYTES
        with pytest.raises(cp.CatalogPathError):
            cp.catalog_key(row, fits + "k", FLAT, None)
        # Multi-byte characters count as bytes, not characters.
        with pytest.raises(cp.CatalogPathError):
            cp.catalog_key(row, "\u00e9" * (cp.MAX_KEY_BYTES // 2), FLAT, None)

    def test_a_key_held_by_a_nested_asset_is_refused(self):
        """The writer passes the asset's NestedLocations; a catalog key inside another asset's location is not
        a write target."""
        row = _row("assets/a1/")
        entry = assetLocations.LocationEntry("dbA", "child1", "b1", "assets/a1/.vams-catalog/child/")
        nested = assetLocations.NestedLocations("assets/a1/", [entry], source="rows")
        assert nested  # anti-vacuous: the nested location counts
        with pytest.raises(cp.CatalogPathError):
            cp.catalog_key(row, "child/part-0.parquet", FLAT, nested=nested)
        # Control: a sibling key and the same key with no nested locations are fine.
        assert cp.catalog_key(row, "other/part-0.parquet", FLAT, nested=nested) == \
            "assets/a1/.vams-catalog/other/part-0.parquet"
        assert cp.catalog_key(row, "child/part-0.parquet", FLAT, None) == "assets/a1/.vams-catalog/child/part-0.parquet"
        empty = assetLocations.NestedLocations("assets/a1/", [], source="rows")
        assert cp.catalog_key(row, "child/part-0.parquet", FLAT, nested=empty)

    def test_nested_locations_of_another_location_are_refused(self):
        """A NestedLocations built for a sibling asset must not stand in for this asset's own."""
        row = _row("assets/a1/")
        other = assetLocations.NestedLocations("assets/a2/", [], source="rows")
        with pytest.raises(cp.CatalogPathError):
            cp.catalog_key(row, "x", FLAT, other)
        # The leading slash of a stored location does not make the same root another one.
        same = assetLocations.NestedLocations("/assets/a1/", [], source="rows")
        assert cp.catalog_key(row, "x", FLAT, same) == "assets/a1/.vams-catalog/x"

    def test_nested_is_a_required_argument(self):
        with pytest.raises(TypeError):
            cp.catalog_key(_row("assets/a1/"), "x", FLAT)

    def test_location_state_names_the_three_cases(self):
        assert cp.location_state(_row("assets/a1/")) == cp.LOCATION_FOLDER
        assert cp.location_state(_row("/assets/a1/")) == cp.LOCATION_FOLDER
        assert cp.location_state(_row("assets/a1")) == cp.LOCATION_SINGLE_FILE
        assert cp.location_state(_row(None)) == cp.LOCATION_MISSING
        assert cp.location_state(_row("")) == cp.LOCATION_MISSING
        assert cp.location_state(None) == cp.LOCATION_MISSING

    @pytest.mark.parametrize("row", [_row("assets/a1"), _row(None)])
    def test_a_non_folder_location_has_no_catalog_key(self, row):
        with pytest.raises(cp.CatalogPathError):
            cp.catalog_key(row, "x", FLAT, None)


class TestCanonicalRelativeKey:
    def test_a_key_in_the_asset(self):
        assert cp.canonical_relative_key(_row("assets/a1/"), "assets/a1/.vams-catalog/x", FLAT) == "/.vams-catalog/x"

    @pytest.mark.parametrize("row", [_row("assets/a1"), _row(None)])
    def test_a_non_folder_location_gives_none_for_any_key(self, row):
        assert cp.canonical_relative_key(row, "assets/a1", FLAT) is None
        assert cp.canonical_relative_key(row, "assets/a1/x", FLAT) is None

    @pytest.mark.parametrize("stored,registration,key,expected", [
        ("a1/", FLAT, "a1/x", "/x"),
        ("a1/", FLAT, "a1//x", "//x"),
        ("a1/", FLAT, "a1///x", "///x"),
        ("a1/", FLAT, "a1/a//b", "/a//b"),
        ("a1/", FLAT, "a1/sub/y", "/sub/y"),
        ("a1/", FLAT, "a10/x", None),
        ("/scans/a1/", FLAT, "scans/a1/x", "/x"),
        ("/scans/a1/", FLAT, "scans/a1//x", "//x"),
        ("team1/dbA/a9/", BY_DATABASE, "team1/dbA/a9/x", "/x"),
        ("team1/dbA/a9/", BY_DATABASE, "team1/dbA/a9//x", "//x"),
        ("team1/dbA/a9/", BY_DATABASE, "team1/dbB/a9/x", None),
    ])
    def test_relative_keys_agree_with_asset_locations(self, stored, registration, key, expected):
        row = _row(stored)
        root = assetLocations.normalize_location(stored)
        assert cp.canonical_relative_key(row, key, registration) == expected
        assert expected == assetLocations.relative_path_in(root, key)
        if expected is not None:
            assert assetLocations.object_key_for_path(root, expected) == key

    @pytest.mark.parametrize("key", ["a1//x", "a1///x"])
    def test_an_empty_segment_is_never_folded(self, key):
        assert cp.canonical_relative_key(_row("a1/"), key, FLAT) not in ("/x", None)
        assert "//" in cp.canonical_relative_key(_row("a1/"), key, FLAT)


class TestSource:
    def test_the_module_composes_no_key_from_a_prefix(self):
        source = inspect.getsource(cp)
        for forbidden in ("baseAssetsPrefix", "object_key_for(", "join_asset_location_key", "lstrip"):
            assert forbidden not in source, forbidden
        assert "object_key_for_path" in source and "relative_path_in" in source
