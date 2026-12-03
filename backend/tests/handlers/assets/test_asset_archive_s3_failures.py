# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset archive fails, and keeps the asset live, when its files could not be archived (#2204).

`archive_multi_assetFiles` logged each failed S3 call and returned, so the caller moved the asset's record to
the archived state while the objects stayed as they were (for example with access denied on the bucket). It now
raises when any file fails, removes the delete markers it already made (so no file is archived and no history
record names a marker that is gone) and writes no history record; the asset stays live and a retry archives
afresh.
"""

import pytest

from tests.handlers.assets.test_assetService_single_file_location import (  # noqa: F401 (fixture and helpers)
    BUCKET,
    FOLDER_LOCATION,
    _history_items,
    _live,
    svc,
)


def _fail_deleting(svc, monkeypatch, failing_key):
    """Every delete of `failing_key` that would make a marker fails like a denied call, until the returned
    switch is turned off."""
    client = svc.test_client
    real = svc.s3.delete_object
    switch = {"on": True}

    def delete_object(**kwargs):
        if switch["on"] and kwargs.get("Key") == failing_key and "VersionId" not in kwargs:
            raise client.exceptions.ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}},
                                                "DeleteObject")
        return real(**kwargs)

    monkeypatch.setattr(svc.s3, "delete_object", delete_object)
    return switch


def _put(client, *keys):
    for key in keys:
        client.put_object(Bucket=BUCKET, Key=key, Body=b"x")


@pytest.mark.unit
class TestArchiveFailsWhenFilesCannotBeArchived:
    def test_every_call_failing_raises_and_changes_nothing(self, svc, monkeypatch):
        client = svc.test_client
        _put(client, "proj/a/one.txt", "proj/a/two.txt")

        def denied(**kwargs):
            raise client.exceptions.ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}},
                                                "DeleteObject")

        monkeypatch.setattr(svc.s3, "delete_object", denied)
        with pytest.raises(Exception) as raised:
            svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        assert "could not be archived" in str(raised.value)
        assert _live(client, "proj/a/one.txt") and _live(client, "proj/a/two.txt")
        assert _history_items(svc.asset_file_version_history_table) == []

    def test_one_failure_undoes_the_markers_already_made(self, svc, monkeypatch):
        client = svc.test_client
        _put(client, "proj/a/one.txt", "proj/a/two.txt", "proj/a/three.txt")
        _fail_deleting(svc, monkeypatch, "proj/a/two.txt")

        with pytest.raises(Exception) as raised:
            svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        assert "1 of" in str(raised.value)
        for key in ("proj/a/one.txt", "proj/a/two.txt", "proj/a/three.txt"):
            assert _live(client, key), f"{key} was left archived by a failed asset archive"
        assert _history_items(svc.asset_file_version_history_table) == []

    def test_a_retry_archives_every_file_once_the_cause_is_gone(self, svc, monkeypatch):
        client = svc.test_client
        _put(client, "proj/a/one.txt", "proj/a/two.txt")
        switch = _fail_deleting(svc, monkeypatch, "proj/a/two.txt")
        with pytest.raises(Exception):
            svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")
        switch["on"] = False

        svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")

        assert not _live(client, "proj/a/one.txt") and not _live(client, "proj/a/two.txt")
        assert {"/one.txt", "/two.txt"} <= {
            i["filePath"] for i in _history_items(svc.asset_file_version_history_table)}

    def test_a_clean_archive_is_unchanged(self, svc):
        _put(svc.test_client, "proj/a/one.txt")
        svc.archive_multi_assetFiles({"Key": FOLDER_LOCATION}, BUCKET, "db1", "a2", "tester")
        assert not _live(svc.test_client, "proj/a/one.txt")
        assert "/one.txt" in [i["filePath"] for i in _history_items(svc.asset_file_version_history_table)]
