#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Folder exclusivity of an inPlace table (an Athena probe: Athena reads a Location recursively and hides names
that start with _ or . below it)."""

import pytest

from sysdata_catalog_harness import load_local

exclusivity = load_local("folderExclusivity")

pytestmark = pytest.mark.unit

TABLE = {"name": "sensor", "source": "inPlace", "format": "csv", "location": "data/sensor/",
         "match": ["data/sensor/*.csv", "data/sensor/*.CSV"]}
NOT_EXCLUSIVE = "inPlaceLocationNotExclusive"


def test_an_exclusive_folder_passes():
    keys = ["/data/sensor/a.csv", "/data/sensor/b.CSV", "/data/sensor/day1/c.csv"]
    assert exclusivity.check_exclusive(TABLE, keys) is None


def test_a_file_whose_extension_case_has_no_glob_is_not_exclusive():
    assert exclusivity.check_exclusive(dict(TABLE, match=["data/sensor/*.csv"]), ["/data/sensor/b.CSV"]) \
        == NOT_EXCLUSIVE


def test_an_empty_folder_passes():
    assert exclusivity.check_exclusive(TABLE, []) is None


@pytest.mark.parametrize("key", [
    "/data/sensor/a.csv.previewFile.png",       # a preview object
    "/data/sensor/a.previewFile.csv",           # a preview marker in a data name
    "/data/sensor/notes.txt",                   # another extension
    "/data/sensor/model.glb",
    "/data/sensor/_tmp/a.csv",                  # a hidden folder below the location
    "/data/sensor/.hidden.csv",                 # a hidden file name
    "/data/sensor/a/.b/c.csv",
    "/data/sensor//a.csv",                      # an empty segment
    "/data/sensor/",                            # the location itself is not a file
    "/data/other/a.csv",                        # outside the location
    "data/sensor/a.csv",                        # not a canonical key
])
def test_a_foreign_object_makes_the_folder_not_exclusive(key):
    assert exclusivity.check_exclusive(TABLE, ["/data/sensor/a.csv", key]) == NOT_EXCLUSIVE


def test_a_file_that_matches_no_glob_is_another_tables_file():
    table = dict(TABLE, match=["data/sensor/raw_*.csv"])
    assert exclusivity.check_exclusive(table, ["/data/sensor/raw_1.csv"]) is None
    assert exclusivity.check_exclusive(table, ["/data/sensor/raw_1.csv", "/data/sensor/other.csv"]) == NOT_EXCLUSIVE


def test_the_extension_follows_the_format():
    parquet = dict(TABLE, format="parquet", match=["data/sensor/*"])
    assert exclusivity.check_exclusive(parquet, ["/data/sensor/a.parquet"]) is None
    assert exclusivity.check_exclusive(parquet, ["/data/sensor/a.csv"]) == NOT_EXCLUSIVE
    jsonl = dict(TABLE, format="jsonl", match=["data/sensor/*"])
    assert exclusivity.check_exclusive(jsonl, ["/data/sensor/a.jsonl", "/data/sensor/b.ndjson"]) is None


def test_a_hidden_segment_above_the_location_is_not_counted():
    table = dict(TABLE, location="_raw/data/", match=["_raw/data/*.csv"])
    assert exclusivity.check_exclusive(table, ["/_raw/data/a.csv"]) is None
