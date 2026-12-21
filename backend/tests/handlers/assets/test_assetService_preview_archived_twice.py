# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset preview that is already archived gets no second delete marker (#2194).

``archive_file_preview`` called ``DeleteObject`` on the preview key every time, and Amazon S3 adds a delete
marker on a key whose current version is already one. ``unarchive_file_preview`` removes only the marker that
is the current version, so after archive, record-only unarchive, archive and unarchive with files the first
marker was still current and the preview stayed archived. The archive now leaves a preview whose current
version is a delete marker as it is, so one unarchive restores it.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.assets.test_assetService_selective_unarchive import _load

BUCKET = "asset-bucket"
PREVIEW = "previews/a1/preview.png"
SIBLING = "previews/a1/preview.png.bak"
LOCATION = {"Key": PREVIEW}


@pytest.fixture
def service():
    m = _load()
    saved = {name: getattr(m, name) for name in ("s3", "mark_file_as_archived")}
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        s3.put_object(Bucket=BUCKET, Key=PREVIEW, Body=b"png")
        m.s3 = s3
        m.mark_file_as_archived = saved["mark_file_as_archived"]
        yield m, s3
    for name, value in saved.items():
        setattr(m, name, value)


def _markers(s3, key=PREVIEW):
    listed = s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("DeleteMarkers", [])
    return [d for d in listed if d["Key"] == key]


def _is_current(s3, key=PREVIEW):
    return key in [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]


@pytest.mark.unit
class TestPreviewArchivedTwice:
    def test_archiving_an_archived_preview_adds_no_second_delete_marker(self, service):
        m, s3 = service

        m.archive_file_preview(LOCATION, BUCKET)
        m.archive_file_preview(LOCATION, BUCKET)

        assert len(_markers(s3)) == 1

    def test_the_preview_is_restored_after_archive_record_only_unarchive_archive_unarchive(self, service):
        m, s3 = service

        # Archive, a record-only unarchive (no S3 call for the preview), archive again, unarchive with files
        m.archive_file_preview(LOCATION, BUCKET)
        m.archive_file_preview(LOCATION, BUCKET)
        m.unarchive_file_preview(LOCATION, BUCKET)

        assert _markers(s3) == []
        assert _is_current(s3)

    def test_a_preview_that_is_not_archived_is_archived(self, service):
        m, s3 = service

        m.archive_file_preview(LOCATION, BUCKET)

        assert len(_markers(s3)) == 1
        assert not _is_current(s3)

    def test_a_restored_preview_is_archived_again(self, service):
        m, s3 = service

        m.archive_file_preview(LOCATION, BUCKET)
        m.unarchive_file_preview(LOCATION, BUCKET)
        m.archive_file_preview(LOCATION, BUCKET)

        assert len(_markers(s3)) == 1
        assert not _is_current(s3)

    def test_an_archived_key_that_only_starts_with_the_preview_key_does_not_stop_the_archive(self, service):
        m, s3 = service
        s3.put_object(Bucket=BUCKET, Key=SIBLING, Body=b"x")
        s3.delete_object(Bucket=BUCKET, Key=SIBLING)

        m.archive_file_preview(LOCATION, BUCKET)

        assert len(_markers(s3)) == 1
        assert not _is_current(s3)

    def test_a_failed_version_read_archives_the_preview_as_before(self, service, monkeypatch):
        m, s3 = service
        monkeypatch.setattr(m, "list_all_object_versions", MagicMock(side_effect=RuntimeError("AccessDenied")))

        m.archive_file_preview(LOCATION, BUCKET)

        assert not _is_current(s3)
