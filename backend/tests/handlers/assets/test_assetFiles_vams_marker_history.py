# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""A delete marker VAMS makes gets a file version history row naming the change (#2151).

A marker carries no metadata, and bucket sync records a marker no row names as a delete made straight in Amazon
S3 (``direct``). So VAMS writes the row of every marker its file operations leave on an asset file: an archive
(``fileArchive``, for the file and for each preview file it archives with it) and a move or rename (``fileMove``
or ``fileRename``, at the source of the file and of each preview file that moves with it). VAMS writes it after
the delete, unconditionally, so it replaces a row bucket sync may have written first.
"""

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
OWN_PREVIEW = f"{BASE_KEY}model.glb.previewFile.gif"
CLAIMS = {"tokens": ["alice"]}
NO_OP_HELPERS = (
    "delete_assetAuxiliary_files", "delete_file_metadata", "delete_file_version_records",
    "send_subscription_email", "copy_auxiliary_files", "move_auxiliary_files",
)


class _History:
    def __init__(self):
        self.items = []

    def put_item(self, Item, **kwargs):
        assert "ConditionExpression" not in kwargs, "VAMS's own marker row replaces any row"
        self.items.append(Item)


@pytest.fixture
def asset(monkeypatch):
    from backend.backend.handlers.assets import assetFiles as af

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key in (OWN, OWN_PREVIEW):
            client.put_object(Bucket=BUCKET, Key=key, Body=key.encode())
        monkeypatch.setattr(af, "s3_client", client)
        monkeypatch.setattr(af, "s3_resource", boto3.resource("s3", region_name="us-east-1"))
        monkeypatch.setattr(af, "get_asset_with_permissions",
                            lambda databaseId, assetId, op, claims: {"assetId": assetId})
        monkeypatch.setattr(af, "get_asset_s3_location", lambda a: (BUCKET, BASE_KEY))
        monkeypatch.setattr(af, "_copy_file_metadata_to_destination", lambda *args: 0)
        for name in NO_OP_HELPERS:
            monkeypatch.setattr(af, name, lambda *args, **kwargs: None)
        history = _History()
        monkeypatch.setattr(af, "asset_file_version_history_table", history)
        yield af, client, history


def _marker_of(client, key):
    markers = client.list_object_versions(Bucket=BUCKET, Prefix=key).get("DeleteMarkers", [])
    return next(m["VersionId"] for m in markers if m["Key"] == key and m["IsLatest"])


def _rows(history):
    return {(row["filePath"], row["versionId"]): (row["changeSource"], row["changeUserId"]) for row in history.items}


@pytest.mark.unit
class TestVamsRecordsTheMarkersItMakes:
    def test_an_archive_records_the_file_and_its_preview(self, asset):
        af, client, history = asset
        af.archive_file("db1", "a1", "/model.glb", False, CLAIMS)

        assert _rows(history) == {
            ("/model.glb", _marker_of(client, OWN)): ("fileArchive", "alice"),
            ("/model.glb.previewFile.gif", _marker_of(client, OWN_PREVIEW)): ("fileArchive", "alice"),
        }

    @pytest.mark.parametrize("dest,change_source", [("/model2.glb", "fileRename"), ("/sub/model.glb", "fileMove")])
    def test_a_move_records_the_markers_left_at_the_source(self, asset, dest, change_source):
        af, client, history = asset
        af.move_file("db1", "a1", "/model.glb", dest, CLAIMS)

        assert _rows(history) == {
            ("/model.glb", _marker_of(client, OWN)): (change_source, "alice"),
            ("/model.glb.previewFile.gif", _marker_of(client, OWN_PREVIEW)): (change_source, "alice"),
        }
        assert all(row["databaseId:assetId:filePath"].startswith("db1:a1:/model.glb") for row in history.items)
