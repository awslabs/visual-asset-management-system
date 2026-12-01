# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A permanent delete removes the metadata and attributes of the deleted file only (#2127).

A key with an empty segment after the asset's location (`{location}/x.glb`) is its own file at
`//x.glb`, apart from `{location}x.glb` at `/x.glb`, and each keeps its file metadata and attribute
rows under its own path (#1977). When bucket sync sees a permanent delete it removes the rows of the
deleted key's listed path. Collapsing the leading slashes there made a delete of `//x.glb` remove the
rows of `/x.glb` and leave its own behind.

The handler runs for real from the S3 event to the table writes. The metadata and attribute tables are
in-memory stand-ins that answer a `DatabaseIdAssetIdFilePathIndex` query only with the rows of the key
asked for, as DynamoDB does, so each assertion is about which rows are left.
"""

import sys
from unittest.mock import MagicMock

import pytest

from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

al = sys.modules['common.assetLocations']

BUCKET = "asset-bucket"
FILE_PATH_FIELD = "databaseId:assetId:filePath"


class _FileRecordTable:
    """A file metadata or file attribute table holding two rows per file path."""

    def __init__(self, row_key, database_id, asset_id, paths):
        self.row_key = row_key
        self.rows = [{row_key: f"{name}{path}", FILE_PATH_FIELD: f"{database_id}:{asset_id}:{path}"}
                     for path in paths for name in ("field1", "field2")]
        self.queried = []

    def query(self, IndexName, KeyConditionExpression, **kwargs):
        assert IndexName == "DatabaseIdAssetIdFilePathIndex"
        name, value = KeyConditionExpression.get_expression()["values"]
        assert name.name == FILE_PATH_FIELD
        self.queried.append(value)
        return {"Items": [dict(row) for row in self.rows if row[FILE_PATH_FIELD] == value]}

    def delete_item(self, Key):
        self.rows = [row for row in self.rows
                     if (row[self.row_key], row[FILE_PATH_FIELD]) != (Key[self.row_key], Key[FILE_PATH_FIELD])]

    def paths(self):
        """The file paths that still have rows, each once."""
        return sorted({row[FILE_PATH_FIELD].split(":", 2)[2] for row in self.rows})


def _asset_row(asset_id, location):
    return {"databaseId": "db1", "assetId": asset_id, "bucketId": "bucket-1",
            "assetLocation": {"Key": location}, "assetType": ".glb"}


def _deleted(key):
    return {"Records": [{"eventSource": "aws:s3", "eventName": "ObjectRemoved:Delete",
                         "s3": {"bucket": {"name": BUCKET}, "object": {"key": key}}}]}


def _versions_left_for(*keys):
    """list_object_versions for a bucket where only `keys` still have versions (an archive: a delete marker
    over a live version). Every other key is permanently deleted."""
    def _list(Bucket, Prefix, MaxKeys=None, **kwargs):
        if Prefix in keys:
            return {"Versions": [{"Key": Prefix, "VersionId": "v1", "IsLatest": False}],
                    "DeleteMarkers": [{"Key": Prefix, "VersionId": "dm1", "IsLatest": True}]}
        return {}
    return _list


def _wire(m, monkeypatch, asset_id, paths, first_folder_row=None, location_row=None, versions_left=()):
    """Bucket sync with the asset `asset_id` holding file records at `paths`.

    `first_folder_row` is the asset the key's first folder names (the fast path); `location_row` the
    asset the location index finds when the first folder names none. Returns the two tables.
    """
    metadata = _FileRecordTable("metadataKey", "db1", asset_id, paths)
    attributes = _FileRecordTable("attributeKey", "db1", asset_id, paths)
    s3_client = MagicMock()
    s3_client.list_object_versions.side_effect = _versions_left_for(*versions_left)
    resolution = (al.Resolution(al.RESOLVED_FOUND,
                                entry=al.LocationEntry(database_id="db1", asset_id=asset_id, bucket_id="bucket-1",
                                                       location=location_row["assetLocation"]["Key"]),
                                row=location_row)
                  if location_row else al.Resolution(al.RESOLVED_NOT_FOUND))
    for name, value in {
        "asset_bucket_prefix": "",
        "RESERVED_S3_PREFIX_FOLDERS": set(),
        "get_bucket_id": MagicMock(return_value="bucket-1"),
        "validate_asset_id": MagicMock(return_value=True),
        "lookup_asset": MagicMock(return_value=first_folder_row),
        "held_by_another_location": MagicMock(return_value=False),
        "resolve_by_location": MagicMock(return_value=resolution),
        "update_asset_type": MagicMock(return_value=True),
        "publish_to_file_indexer_sns": MagicMock(),
        "s3_client": s3_client,
        "asset_file_metadata_table": metadata,
        "file_attribute_table": attributes,
    }.items():
        monkeypatch.setattr(m, name, value)
    return metadata, attributes


def _assert_left(tables, expected):
    for table in tables:
        assert table.paths() == sorted(expected), (
            f"{table.row_key} rows left for {table.paths()}, expected {sorted(expected)}")


@pytest.mark.unit
class TestFolderAsset:
    """An asset stored at the folder `a1/`, found by the key's first folder."""

    def _wire(self, m, monkeypatch, paths, **kwargs):
        return _wire(m, monkeypatch, "a1", paths, first_folder_row=_asset_row("a1", "a1/"), **kwargs)

    def test_a_delete_of_the_double_slash_file_keeps_the_single_slash_file_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/x.glb", "//x.glb"])
        m.lambda_handler_deleted(_deleted("a1//x.glb"), MagicMock())
        _assert_left(tables, ["/x.glb"])

    def test_a_delete_of_the_single_slash_file_keeps_the_double_slash_file_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/x.glb", "//x.glb"])
        m.lambda_handler_deleted(_deleted("a1/x.glb"), MagicMock())
        _assert_left(tables, ["//x.glb"])

    def test_after_the_api_removed_its_own_records_the_other_file_keeps_its_records(self, monkeypatch):
        """A permanent delete through VAMS removes the rows of `//x.glb` itself; the ObjectRemoved event
        bucket sync then handles must leave `/x.glb` alone."""
        m = _load()
        tables = self._wire(m, monkeypatch, ["/x.glb"])
        m.lambda_handler_deleted(_deleted("a1//x.glb"), MagicMock())
        _assert_left(tables, ["/x.glb"])

    def test_a_triple_slash_file_removes_only_its_own_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/x.glb", "//x.glb", "///x.glb"])
        m.lambda_handler_deleted(_deleted("a1///x.glb"), MagicMock())
        _assert_left(tables, ["/x.glb", "//x.glb"])

    def test_an_empty_segment_inside_a_folder_removes_only_its_own_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/a/b.glb", "/a//b.glb", "//a//b.glb"])
        m.lambda_handler_deleted(_deleted("a1/a//b.glb"), MagicMock())
        _assert_left(tables, ["/a/b.glb", "//a//b.glb"])

    def test_empty_segments_before_and_inside_a_folder_remove_only_their_own_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/a/b.glb", "/a//b.glb", "//a//b.glb"])
        m.lambda_handler_deleted(_deleted("a1//a//b.glb"), MagicMock())
        _assert_left(tables, ["/a/b.glb", "/a//b.glb"])

    def test_a_single_slash_file_in_a_subfolder_still_removes_its_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/sub/x.glb", "/x.glb"])
        m.lambda_handler_deleted(_deleted("a1/sub/x.glb"), MagicMock())
        _assert_left(tables, ["/x.glb"])

    @pytest.mark.parametrize("key", ["a1//x.glb", "a1/x.glb"])
    def test_a_file_with_a_version_left_keeps_every_record(self, key, monkeypatch):
        m = _load()
        metadata, attributes = self._wire(m, monkeypatch, ["/x.glb", "//x.glb"], versions_left=(key,))
        m.lambda_handler_deleted(_deleted(key), MagicMock())
        _assert_left((metadata, attributes), ["/x.glb", "//x.glb"])
        assert metadata.queried == [] and attributes.queried == []


@pytest.mark.unit
class TestLocationIndexFolderAsset:
    """An asset stored at `projects/alpha/`, found through the location index."""

    def test_a_delete_of_the_double_slash_file_keeps_the_single_slash_file_records(self, monkeypatch):
        m = _load()
        tables = _wire(m, monkeypatch, "owner-1", ["/x.glb", "//x.glb"],
                       location_row=_asset_row("owner-1", "projects/alpha/"))
        m.lambda_handler_deleted(_deleted("projects/alpha//x.glb"), MagicMock())
        _assert_left(tables, ["/x.glb"])

    def test_a_delete_of_the_single_slash_file_keeps_the_double_slash_file_records(self, monkeypatch):
        m = _load()
        tables = _wire(m, monkeypatch, "owner-1", ["/x.glb", "//x.glb"],
                       location_row=_asset_row("owner-1", "projects/alpha/"))
        m.lambda_handler_deleted(_deleted("projects/alpha/x.glb"), MagicMock())
        _assert_left(tables, ["//x.glb"])


@pytest.mark.unit
class TestSingleFileAsset:
    """An asset created from the one object `a1/model.glb`: its object is `/model.glb` and its companion
    folder `a1/model.glb/` holds `/x.glb`, and `a1/model.glb//x.glb` is `//x.glb`."""

    def _wire(self, m, monkeypatch, paths):
        return _wire(m, monkeypatch, "a1", paths, first_folder_row=_asset_row("a1", "a1/model.glb"))

    def test_a_delete_of_the_double_slash_companion_keeps_the_other_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/model.glb", "/x.glb", "//x.glb"])
        m.lambda_handler_deleted(_deleted("a1/model.glb//x.glb"), MagicMock())
        _assert_left(tables, ["/model.glb", "/x.glb"])

    def test_a_delete_of_the_single_slash_companion_keeps_the_other_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/model.glb", "/x.glb", "//x.glb"])
        m.lambda_handler_deleted(_deleted("a1/model.glb/x.glb"), MagicMock())
        _assert_left(tables, ["/model.glb", "//x.glb"])

    def test_a_delete_of_the_object_removes_its_records(self, monkeypatch):
        m = _load()
        tables = self._wire(m, monkeypatch, ["/model.glb", "/x.glb", "//x.glb"])
        m.lambda_handler_deleted(_deleted("a1/model.glb"), MagicMock())
        _assert_left(tables, ["/x.glb", "//x.glb"])


@pytest.mark.unit
class TestTheDeleterKeysThePathGiven:
    """`delete_file_metadata_on_s3_delete` keys the path it is given, adding a `/` only when it has none."""

    @pytest.mark.parametrize("path, left", [
        ("//x.glb", ["/x.glb"]),
        ("/x.glb", ["//x.glb"]),
        ("x.glb", ["//x.glb"]),
        ("///x.glb", ["/x.glb", "//x.glb"]),
    ])
    def test_only_the_rows_of_the_path_are_removed(self, path, left, monkeypatch):
        m = _load()
        paths = ["/x.glb", "//x.glb"] + (["///x.glb"] if path == "///x.glb" else [])
        tables = _wire(m, monkeypatch, "a1", paths)
        m.delete_file_metadata_on_s3_delete("db1", "a1", path)
        _assert_left(tables, left)

    @pytest.mark.parametrize("path", ["", "/", "//", "/sub/"])
    def test_a_folder_or_empty_path_removes_nothing(self, path, monkeypatch):
        m = _load()
        metadata, attributes = _wire(m, monkeypatch, "a1", ["/x.glb", "//x.glb"])
        m.delete_file_metadata_on_s3_delete("db1", "a1", path)
        _assert_left((metadata, attributes), ["/x.glb", "//x.glb"])
        assert metadata.queried == [] and attributes.queried == []
