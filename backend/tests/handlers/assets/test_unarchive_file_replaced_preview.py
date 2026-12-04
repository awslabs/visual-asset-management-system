# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unarchiving a file restores only the previews it was archived with (#1774).

A file archive marks the file and each of its previews with a delete marker within moments of one another. A
preview that was replaced earlier (its old version archived on its own) or archived later by itself also
carries a delete marker, and the file unarchive restored every archived `{file}.previewFile.*`, bringing the
replaced preview back beside the current one. It now restores a preview only when its current delete marker was
made by the same archive: within PREVIEW_ARCHIVED_WITH_FILE_SECONDS of the file's marker.
"""

import datetime
import os

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402

BUCKET = "asset-bucket"
BASE_KEY = "db1/a1/"
OWN = f"{BASE_KEY}model.glb"
OLD_PREVIEW = f"{BASE_KEY}model.glb.previewFile.png"
CURRENT_PREVIEW = f"{BASE_KEY}model.glb.previewFile.gif"
CLAIMS = {"tokens": ["alice"]}
NO_OP_HELPERS = (
    "delete_assetAuxiliary_files", "delete_file_metadata", "delete_file_version_records",
    "send_subscription_email", "write_archive_history", "copy_auxiliary_files", "move_auxiliary_files",
)
START = datetime.datetime(2026, 12, 1, 12, 0, 0)


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += datetime.timedelta(**kwargs)


@pytest.fixture
def asset(monkeypatch):
    from backend.backend.handlers.assets import assetFiles as af

    clock = Clock()
    monkeypatch.setattr("moto.s3.models.utcnow", clock)
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        monkeypatch.setattr(af, "s3_client", client)
        monkeypatch.setattr(af, "s3_resource", boto3.resource("s3", region_name="us-east-1"))
        monkeypatch.setattr(af, "get_asset_with_permissions", lambda d, a, op, claims: {"assetId": a})
        monkeypatch.setattr(af, "get_asset_s3_location", lambda a: (BUCKET, BASE_KEY))
        for name in NO_OP_HELPERS:
            monkeypatch.setattr(af, name, lambda *args, **kwargs: None)
        yield af, client, clock


def _is_current(client, key):
    try:
        client.head_object(Bucket=BUCKET, Key=key)
        return True
    except client.exceptions.ClientError:
        return False


@pytest.mark.unit
class TestOnlyThePreviewsArchivedWithTheFileReturn:
    def test_a_replaced_preview_stays_archived(self, asset):
        af, client, clock = asset
        client.put_object(Bucket=BUCKET, Key=OWN, Body=b"glb")
        client.put_object(Bucket=BUCKET, Key=OLD_PREVIEW, Body=b"old")
        clock.advance(minutes=5)
        # The preview was replaced: the old one is archived on its own, a new one (another format) takes over
        client.delete_object(Bucket=BUCKET, Key=OLD_PREVIEW)
        client.put_object(Bucket=BUCKET, Key=CURRENT_PREVIEW, Body=b"new")
        clock.advance(hours=3)
        af.archive_file("db1", "a1", "/model.glb", False, CLAIMS)
        assert not _is_current(client, OWN) and not _is_current(client, CURRENT_PREVIEW)
        clock.advance(days=2)

        response = af.unarchive_file("db1", "a1", "/model.glb", CLAIMS)

        assert sorted(response.affectedFiles) == ["/model.glb", "/model.glb.previewFile.gif"]
        assert _is_current(client, OWN) and _is_current(client, CURRENT_PREVIEW)
        assert not _is_current(client, OLD_PREVIEW), "the replaced preview came back"

    def test_every_preview_archived_with_the_file_returns(self, asset):
        af, client, clock = asset
        for key in (OWN, OLD_PREVIEW, CURRENT_PREVIEW):
            client.put_object(Bucket=BUCKET, Key=key, Body=key.encode())
        clock.advance(seconds=5)
        af.archive_file("db1", "a1", "/model.glb", False, CLAIMS)
        clock.advance(days=1)

        response = af.unarchive_file("db1", "a1", "/model.glb", CLAIMS)

        assert sorted(response.affectedFiles) == [
            "/model.glb", "/model.glb.previewFile.gif", "/model.glb.previewFile.png"]
        assert all(_is_current(client, k) for k in (OWN, OLD_PREVIEW, CURRENT_PREVIEW))

    def test_a_preview_archived_by_itself_later_stays_archived(self, asset):
        af, client, clock = asset
        for key in (OWN, CURRENT_PREVIEW):
            client.put_object(Bucket=BUCKET, Key=key, Body=key.encode())
        clock.advance(seconds=5)
        client.delete_object(Bucket=BUCKET, Key=OWN)
        clock.advance(hours=1)
        client.delete_object(Bucket=BUCKET, Key=CURRENT_PREVIEW)

        response = af.unarchive_file("db1", "a1", "/model.glb", CLAIMS)

        assert response.affectedFiles == ["/model.glb"]
        assert _is_current(client, OWN) and not _is_current(client, CURRENT_PREVIEW)


@pytest.mark.unit
class TestTheWindowRule:
    def test_times_within_the_window_match(self):
        from backend.backend.handlers.assets import assetFiles as af
        base = {"LastModified": START}
        near = {"LastModified": START + datetime.timedelta(seconds=af.PREVIEW_ARCHIVED_WITH_FILE_SECONDS)}
        far = {"LastModified": START + datetime.timedelta(seconds=af.PREVIEW_ARCHIVED_WITH_FILE_SECONDS + 1)}
        before = {"LastModified": START - datetime.timedelta(minutes=10)}
        assert af._archived_with_file(base, near) is True
        assert af._archived_with_file(base, far) is False
        assert af._archived_with_file(base, before) is False

    def test_a_missing_marker_or_time_never_matches(self):
        from backend.backend.handlers.assets import assetFiles as af
        assert af._archived_with_file({"LastModified": START}, None) is False
        assert af._archived_with_file(None, {"LastModified": START}) is False
        assert af._archived_with_file({"LastModified": START}, {}) is False
