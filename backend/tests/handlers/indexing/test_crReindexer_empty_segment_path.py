# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The re-index fallback touches the record of a file whose key has an empty segment, not another file's.

Before the location index is ready, the bucket walk binds a key whose first folder names no asset (an asset created
on an existing key) to the asset its object metadata names, when that asset's location holds the key, and touches
the record at the key's path in that asset. The path dropped every '/' after the location, so for the key
``projects/building-a//x.glb`` (the file ``//x.glb``) it touched ``/x.glb``, the record of
``projects/building-a/x.glb``: that file was re-indexed and ``//x.glb`` was not (#2128).

The path is everything after the location, the path ``relative_path_in`` gives the key and the one the walk uses
once the location index is ready.
"""

from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.assetLocations import relative_path_in
from tests.handlers.indexing.test_crReindexer_batch_and_response import (  # noqa: F401 (fixture)
    _utility,
    crReindexer,
)

STAMP = {"assetid": "x-b", "databaseid": "db1"}


def _owner(location, bucket_id="b1"):
    """The asset record the object metadata names, stored at `location`."""
    return {"databaseId": "db1", "assetId": "x-b", "bucketId": bucket_id, "assetLocation": {"Key": location}}


def _touched_paths(m, keys, location, base_prefix=""):
    """Walk `keys` before the location index is ready, every object stamped for the asset stored at `location`;
    return the paths touched, in walk order, and the scan results."""
    s3 = MagicMock()
    s3.get_paginator.return_value.paginate.return_value = [{"Contents": [{"Key": key} for key in keys]}]
    s3.head_object.return_value = {"Metadata": dict(STAMP)}
    table = MagicMock()
    table.get_item.return_value = {"Item": _owner(location)}
    dynamodb_resource = MagicMock()
    dynamodb_resource.Table.return_value = table
    written = []

    def capture(files, timestamp):
        written.extend(dict(entry) for entry in files)
        return {"success": len(files), "failed": 0, "errors": []}

    with patch.object(m, "s3_client", s3), \
            patch.object(m, "dynamodb_resource", dynamodb_resource), \
            patch.object(m, "index_ready", return_value=False), \
            patch.object(m.ReindexUtility, "_resolve_database_id", return_value=None), \
            patch.object(m.ReindexUtility, "_update_files_in_metadata_table", side_effect=capture):
        results = _utility(m)._process_bucket("bucket", base_prefix, dry_run=False, bucket_id="b1")
    assert all((entry["databaseId"], entry["assetId"]) == ("db1", "x-b") for entry in written)
    return [entry["relative_path"] for entry in written], results


# (the asset's stored location, the key, the path its record is at). The path is relative_path_in's.
EMPTY_SEGMENT = [
    ("projects/building-a/", "projects/building-a//x.glb", "//x.glb"),
    ("projects/building-a/", "projects/building-a///x.glb", "///x.glb"),
    ("projects/building-a/", "projects/building-a//a//b.glb", "//a//b.glb"),
    ("/projects/building-a/", "projects/building-a//x.glb", "//x.glb"),
    ("projects/building-a", "projects/building-a//x.glb", "//x.glb"),
    ("projects/model.glb", "projects/model.glb//x.glb", "//x.glb"),
]
ORDINARY = [
    ("projects/building-a/", "projects/building-a/x.glb", "/x.glb"),
    ("projects/building-a/", "projects/building-a/sub/m.glb", "/sub/m.glb"),
    ("projects/building-a/", "projects/building-a/a//b.glb", "/a//b.glb"),
    ("projects/building-a", "projects/building-a/x.glb", "/x.glb"),
    ("projects/model.glb", "projects/model.glb/x.glb", "/x.glb"),
]


@pytest.mark.unit
class TestStampedFallbackKeepsTheEmptySegment:
    @pytest.mark.parametrize("location, key, path", EMPTY_SEGMENT)
    def test_the_touch_names_the_file_of_the_key(self, crReindexer, location, key, path):
        assert relative_path_in(location, key) == path, "the path the indexed walk gives the key"
        touched, results = _touched_paths(crReindexer, [key], location)

        assert touched == [path], "the fallback touched another file's record"
        assert results["skipped_no_asset"] == 0

    def test_with_the_other_file_present_each_key_touches_its_own_record(self, crReindexer):
        touched, _ = _touched_paths(
            crReindexer, ["projects/building-a//x.glb", "projects/building-a/x.glb"], "projects/building-a/")

        assert touched == ["//x.glb", "/x.glb"]

    def test_under_a_non_root_base_prefix(self, crReindexer):
        touched, _ = _touched_paths(crReindexer, ["assets/projects/building-a//x.glb"],
                                    "assets/projects/building-a/", base_prefix="assets/")

        assert touched == ["//x.glb"]

    @pytest.mark.parametrize("location, key, path", ORDINARY)
    def test_an_ordinary_key_touches_the_same_path_as_before(self, crReindexer, location, key, path):
        assert relative_path_in(location, key) == path
        touched, _ = _touched_paths(crReindexer, [key], location)

        assert touched == [path]

    @pytest.mark.parametrize("location, key", [
        ("projects/building-a/", "projects/building-ab/x.glb"),
        ("projects/model.glb", "projects/model.glb"),
        ("projects/model.glb", "projects/model.glbx/x.glb"),
    ], ids=["sibling-folder", "single-file-own-key", "single-file-sibling"])
    def test_a_key_the_fallback_did_not_bind_is_still_skipped(self, crReindexer, location, key):
        # Control: only the path changed; the keys the fallback refused are refused as before.
        touched, results = _touched_paths(crReindexer, [key], location)

        assert touched == []
        assert results["skipped_no_asset"] == 1
