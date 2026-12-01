# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""A file's info and its version list show one provenance for a version (#1888, in-dev D23).

The v2.6 to v2.7 upgrade step ``assetLocationFileToFolder`` moves a single-file asset's file into its folder by
copying every version (change source ``fileRelocate`` on each copy's object metadata). The file version history
row of each copy keeps the provenance of the version it was copied from (who wrote that content, how and when)
and carries ``relocatedBy: fileRelocate``; a copy whose source version had no row gets one whose change source
is ``fileRelocate``. The version list returns ``relocatedBy`` with the row's change fields, and the file's info
takes the current version's provenance from its history row when it has one, so both read the same:

-   a relocated version: the source's ``changeSource`` (for example ``direct``) and ``relocatedBy``;
-   a version with an ordinary row: the row's provenance, which bucket sync wrote from the object metadata;
-   a version with no row: the object metadata, as before.
"""

import os
from datetime import datetime
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402

BUCKET = "asset-bucket"
BASE_KEY = "proj/a.glb/"
FULL_KEY = "proj/a.glb/a.glb"
CLAIMS = {"tokens": ["alice"]}

RELOCATED_METADATA = {
    "vams-changesource": "fileRelocate", "vams-changeuserid": "SYSTEM_USER",
    "vams-changeassetfileversionfrom": "src-2", "vams-changeassetfilepathfrom": "/a.glb",
}


class _HistoryTable:
    """The history table's two reads: the asset's rows (version list) and one row (file info)."""

    def __init__(self, rows):
        self.rows = rows
        self.get_item_calls = []

    def query(self, **kwargs):
        return {"Items": list(self.rows)}

    def get_item(self, Key):
        self.get_item_calls.append(Key)
        for row in self.rows:
            if (row["databaseId:assetId:filePath"] == Key["databaseId:assetId:filePath"]
                    and row["versionId"] == Key["versionId"]):
                return {"Item": dict(row)}
        return {}


def _row(version_id, **fields):
    return {"databaseId:assetId:filePath": "db1:x1:/a.glb", "databaseId:assetId": "db1:x1", "filePath": "/a.glb",
            "versionId": version_id, **fields}


def _file_info(monkeypatch, rows, include_versions, head_metadata=None):
    from backend.backend.handlers.assets import assetFiles as af

    s3_client = MagicMock()
    s3_client.head_object.return_value = {
        "ContentLength": 4, "ContentType": "model/gltf-binary", "LastModified": datetime(2026, 11, 30),
        "ETag": '"e"', "VersionId": "copy-2", "Metadata": RELOCATED_METADATA if head_metadata is None else head_metadata,
    }
    s3_client.get_paginator.return_value.paginate.return_value = []
    s3_client.list_objects_v2.return_value = {"Contents": []}
    monkeypatch.setattr(af, "s3_client", s3_client)
    monkeypatch.setattr(af, "list_all_object_versions", lambda bucket, key, client=None: {"Versions": [
        {"Key": FULL_KEY, "VersionId": "copy-2", "IsLatest": True, "LastModified": datetime(2026, 11, 30),
         "Size": 4, "ETag": '"e"'},
        {"Key": FULL_KEY, "VersionId": "copy-1", "IsLatest": False, "LastModified": datetime(2026, 11, 30),
         "Size": 4, "ETag": '"e"'},
    ], "DeleteMarkers": []})
    table = _HistoryTable(rows)
    monkeypatch.setattr(af, "asset_file_version_history_table", table)
    versions_table = MagicMock()
    versions_table.query.return_value = {"Items": []}
    monkeypatch.setattr(af, "asset_version_files_table", versions_table, raising=False)
    monkeypatch.setattr(af, "get_asset_with_permissions",
                        lambda databaseId, assetId, op, claims, include_archived=False: {"assetId": assetId})
    monkeypatch.setattr(af, "get_asset_s3_location", lambda asset: (BUCKET, BASE_KEY))
    monkeypatch.setattr(af, "is_file_archived", lambda bucket, key, version_id=None: False)
    return af.get_file_info("db1", "x1", "/a.glb", include_versions, CLAIMS), table


ROWS = [
    # The moved row of a direct S3 write: the source's provenance, marked relocated
    _row("copy-2", changeSource="direct", relocatedBy="fileRelocate"),
    # The row the step writes for a copy whose source had none
    _row("copy-1", changeSource="fileRelocate", changeUserId="SYSTEM_USER", changeAssetFileVersionFrom="src-1",
         relocatedBy="fileRelocate"),
]


@pytest.mark.unit
class TestRelocatedVersionProvenance:
    def test_the_version_list_returns_the_relocation_mark_with_the_source_provenance(self, monkeypatch):
        response, _ = _file_info(monkeypatch, ROWS, include_versions=True)

        versions = {v.versionId: v for v in response.versions}
        assert versions["copy-2"].changeSource == "direct"
        assert versions["copy-2"].relocatedBy == "fileRelocate"
        assert versions["copy-1"].changeSource == "fileRelocate"
        assert versions["copy-1"].relocatedBy == "fileRelocate"
        assert versions["copy-1"].changeAssetFileVersionFrom == "src-1"

    @pytest.mark.parametrize("include_versions", [True, False], ids=["with-versions", "info-only"])
    def test_the_file_info_shows_what_the_current_version_entry_shows(self, monkeypatch, include_versions):
        response, table = _file_info(monkeypatch, ROWS, include_versions=include_versions)

        assert response.changeSource == "direct"
        assert response.changeUserId is None  # the row's, not the object's SYSTEM_USER
        assert response.relocatedBy == "fileRelocate"
        # With the versions the row comes from the list already read; without them one row is read
        assert len(table.get_item_calls) == (0 if include_versions else 1)

    def test_without_a_history_row_the_object_metadata_stays(self, monkeypatch):
        response, _ = _file_info(monkeypatch, [], include_versions=False,
                                 head_metadata={"vams-changesource": "upload", "vams-changeuserid": "alice"})

        assert response.changeSource == "upload" and response.changeUserId == "alice"
        assert response.relocatedBy is None

    def test_an_ordinary_row_reads_as_before(self, monkeypatch):
        rows = [_row("copy-2", changeSource="upload", changeUserId="alice")]
        response, _ = _file_info(monkeypatch, rows, include_versions=False,
                                 head_metadata={"vams-changesource": "upload", "vams-changeuserid": "alice"})

        assert response.changeSource == "upload" and response.changeUserId == "alice"
        assert response.relocatedBy is None


def _listing(monkeypatch, rows, metadata):
    from backend.backend.handlers.assets import assetFiles as af

    class _S3:
        def list_objects_v2(self, **kwargs):
            return {"Contents": [{"Key": FULL_KEY, "Size": 4, "ETag": '"e"', "LastModified": datetime(2026, 11, 30),
                                  "StorageClass": "STANDARD"}]}

        def head_object(self, Bucket, Key, **kwargs):
            return {"VersionId": "copy-2", "Metadata": metadata}

    monkeypatch.setattr(af, "s3_client", _S3())
    table = _HistoryTable(rows)
    monkeypatch.setattr(af, "asset_file_version_history_table", table)
    result = af.list_s3_objects_with_archive_status(BUCKET, BASE_KEY, {}, include_archived=False, basic_mode=False,
                                                    history_owner=("db1", "x1"))
    return result["items"][0], table


@pytest.mark.unit
class TestRelocatedCurrentVersionInTheListing:
    def test_a_relocated_current_version_shows_its_history_row(self, monkeypatch):
        item, table = _listing(monkeypatch, ROWS, RELOCATED_METADATA)

        assert item["changeSource"] == "direct" and item["relocatedBy"] == "fileRelocate"
        assert item["changeUserId"] is None
        assert table.get_item_calls == [{"databaseId:assetId:filePath": "db1:x1:/a.glb", "versionId": "copy-2"}]

    def test_any_other_current_version_reads_no_history(self, monkeypatch):
        item, table = _listing(monkeypatch, ROWS, {"vams-changesource": "upload", "vams-changeuserid": "alice"})

        assert item["changeSource"] == "upload" and item.get("relocatedBy") is None
        assert table.get_item_calls == []
