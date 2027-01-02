#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Where the catalog pipeline puts things inside an asset."""

import pytest

from sysdata_catalog_harness import load_local

layout = load_local("catalogLayout")

pytestmark = pytest.mark.unit


def test_part_name():
    assert layout.part_name("9b1e0c2d4f6a", 0) == "part-9b1e0c2d4f6a-00000.parquet"
    assert layout.part_name("all", 12) == "part-all-00012.parquet"


def test_run_folder():
    assert layout.run_folder("imu", "3f2a9c0b11de") == ".vams-catalog/tables/imu/3f2a9c0b11de/"


def test_file_index_folder():
    assert layout.run_folder(layout.FILE_INDEX_TABLE, "3f2a9c0b11de") == ".vams-catalog/tables/file_index/3f2a9c0b11de/"


def test_byo_location():
    assert layout.byo_location("imu") == ".vams-catalog/tables/imu/"


@pytest.mark.parametrize("key,expected", [
    ("a1/", "a1/"), ("/scans/a1/", "scans/a1/"), ("team1/dbA/a9/", "team1/dbA/a9/"), ("//a1/", "a1/")])
def test_asset_root(key, expected):
    assert layout.asset_root({"assetLocation": {"Key": key}}) == expected


@pytest.mark.parametrize("row", [{"assetLocation": {"Key": "a1"}}, {"assetLocation": {"Key": ""}},
                                 {"assetId": "a1"}, {"assetLocation": None}, {"assetLocation": {"Key": "/"}}])
def test_asset_root_refuses_a_row_without_a_folder_location(row):
    with pytest.raises(ValueError):
        layout.asset_root(row)


@pytest.mark.parametrize("relative", ["../x", "/x", "a//b", "a/../b", "./x", "a/./b", "", "a/../", "//"])
def test_catalog_object_key_rejects_escapes(relative):
    with pytest.raises(ValueError):
        layout.catalog_object_key("a1/", relative)


def test_catalog_object_key_joins_a_clean_path():
    assert layout.catalog_object_key("a1/", ".vams-catalog/schema.json") == "a1/.vams-catalog/schema.json"
    assert layout.catalog_object_key("a1/", ".vams-catalog/tables/imu/") == "a1/.vams-catalog/tables/imu/"
    with pytest.raises(ValueError):
        layout.catalog_object_key("a1", "x")


def test_hidden_segments():
    assert layout.has_hidden_segment("_x/a.parquet")
    assert layout.has_hidden_segment(".x/a.parquet")
    assert layout.has_hidden_segment("a/_b/c")
    assert not layout.has_hidden_segment("a_x/b.parquet")
    assert not layout.has_hidden_segment("a/b.c")


def test_location_uri_for_unusual_roots_is_raw():
    uri = layout.location_uri("b", "assets/day 1/a+b é#2/", ".vams-catalog/tables/imu/3f2a9c0b11de/")
    assert uri == "s3://b/assets/day 1/a+b é#2/.vams-catalog/tables/imu/3f2a9c0b11de/"
    assert "%" not in uri


def test_a_percent_in_a_root_is_kept_once():
    assert layout.location_uri("b", "assets/100%/", ".vams-catalog/tables/t/r/") == "s3://b/assets/100%/.vams-catalog/tables/t/r/"


def test_location_encoding_is_the_s0a_record():
    assert layout.LOCATION_ENCODING == "raw"
