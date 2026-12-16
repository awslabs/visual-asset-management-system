# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unarchiving an asset with its files brings its empty folders back (#1775).

The asset archive wrote no history record for a folder marker (a key ending in `/`), and the unarchive restores
only the delete markers named by an assetArchive record, so an empty folder stayed archived while its
files returned. The archive now records each folder marker (with `isFolderMarker`, and the location's own marker
as '/'), the unarchive restores them, and a restored folder is not counted as a file. An archive made before
this change has no such records and keeps its earlier result.
"""

import pytest

from tests.handlers.assets.test_assetService_single_file_location import (  # noqa: F401 (fixture and helpers)
    BUCKET,
    FOLDER_LOCATION,
    _history_items,
    _live,
    svc,
)


def _put(client, *keys):
    for key in keys:
        client.put_object(Bucket=BUCKET, Key=key, Body=b"")


def _feed_history(svc):
    """Make the history table answer the unarchive's query with the rows the archive wrote."""
    svc.asset_file_version_history_table.query.return_value = {"Items": _history_items(
        svc.asset_file_version_history_table)}


@pytest.mark.unit
class TestEmptyFoldersComeBack:
    def test_the_archive_records_each_folder_marker(self, svc):
        _put(svc.test_client, "proj/a/", "proj/a/empty/", "proj/a/full/", "proj/a/full/f.txt")
        svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        by_path = {i["filePath"]: i for i in _history_items(svc.asset_file_version_history_table)}
        assert by_path["/empty/"].get("isFolderMarker") is True
        assert by_path["/full/"].get("isFolderMarker") is True
        assert by_path["/"].get("isFolderMarker") is True
        assert "isFolderMarker" not in by_path["/full/f.txt"]

    def test_an_unarchive_restores_the_empty_folder_and_the_files(self, svc):
        client = svc.test_client
        _put(client, "proj/a/", "proj/a/empty/", "proj/a/full/", "proj/a/full/f.txt")
        svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")
        for key in ("proj/a/empty/", "proj/a/full/f.txt", "proj/a/"):
            assert not _live(client, key), key
        _feed_history(svc)

        restored = svc.unarchive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        for key in ("proj/a/empty/", "proj/a/full/", "proj/a/full/f.txt", "proj/a/x.txt", "proj/a/"):
            assert _live(client, key), f"{key} was not restored"
        assert restored == 2, "x.txt and f.txt are the files; folders are not counted"

    def test_an_archive_made_before_this_change_restores_what_it_recorded_only(self, svc):
        client = svc.test_client
        _put(client, "proj/a/empty/", "proj/a/full/f.txt")
        svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")
        rows = [i for i in _history_items(svc.asset_file_version_history_table) if not i.get("isFolderMarker")]
        svc.asset_file_version_history_table.query.return_value = {"Items": rows}

        svc.unarchive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        assert _live(client, "proj/a/full/f.txt")
        assert not _live(client, "proj/a/empty/")

    def test_a_folder_a_user_archived_on_purpose_stays_archived(self, svc):
        client = svc.test_client
        _put(client, "proj/a/kept/", "proj/a/other/")
        client.delete_object(Bucket=BUCKET, Key="proj/a/kept/")  # archived by a user before the asset archive
        svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")
        _feed_history(svc)

        svc.unarchive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        assert _live(client, "proj/a/other/")
        assert not _live(client, "proj/a/kept/")
