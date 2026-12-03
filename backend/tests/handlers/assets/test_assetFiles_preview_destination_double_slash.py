# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""A copy, move or rename writes the file's preview beside the destination key, empty segments kept (#2258).

``{location}//q.glb`` is its own file at ``//q.glb`` (#1977), and ``{location}/q.glb`` is another file at
``/q.glb``. The preview destination was ``os.path.join(os.path.dirname(dest_key), name)``, and ``dirname``
drops the ``/`` run before the file name: a copy, move or rename to ``//q.glb`` wrote its preview to
``{location}/q.glb.previewFile.png``, a new version of ``/q.glb``'s preview, and left ``//q.glb`` without one.
These tests run the three operations through ``copy_file`` and ``move_file`` against a versioned moto bucket.
"""

import os

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402

BUCKET = "vams-test-assets"
LOCATION = "db1/a1/"
CLAIMS = {"tokens": ["tester"], "roles": []}

SOURCE = LOCATION + "y.glb"
SOURCE_PREVIEW = LOCATION + "y.glb.previewFile.png"
# Another file, /q.glb, whose preview must stay as it is
OTHER = LOCATION + "q.glb"
OTHER_PREVIEW = LOCATION + "q.glb.previewFile.png"
OTHER_PREVIEW_BODY = b"the preview of /q.glb"
SOURCE_PREVIEW_BODY = b"the preview of the source"
SEED = {LOCATION: b"", SOURCE: b"y", SOURCE_PREVIEW: SOURCE_PREVIEW_BODY,
        OTHER: b"q", OTHER_PREVIEW: OTHER_PREVIEW_BODY,
        LOCATION + "a/": b"", LOCATION + "a/q.glb": b"aq", LOCATION + "a/q.glb.previewFile.png": OTHER_PREVIEW_BODY,
        # The rename sources: a file in the folder of each destination
        LOCATION + "/y.glb": b"yy", LOCATION + "/y.glb.previewFile.png": SOURCE_PREVIEW_BODY,
        LOCATION + "a//y.glb": b"ayy", LOCATION + "a//y.glb.previewFile.png": SOURCE_PREVIEW_BODY}


def _versions(client, key):
    listing = client.list_object_versions(Bucket=BUCKET, Prefix=key)
    return ([v for v in listing.get("Versions", []) if v["Key"] == key]
            + [m for m in listing.get("DeleteMarkers", []) if m["Key"] == key])


def _body(client, key):
    return client.get_object(Bucket=BUCKET, Key=key)["Body"].read()


@pytest.fixture
def af(monkeypatch):
    """assetFiles against a versioned moto bucket holding one folder asset."""
    from backend.backend.handlers.assets import assetFiles as module

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key, body in SEED.items():
            client.put_object(Bucket=BUCKET, Key=key, Body=body)

        asset = {"databaseId": "db1", "assetId": "a1", "bucketId": "b1", "assetLocation": {"Key": LOCATION}}
        from tests.common.fileAttributionFakes import AttributionAssetTable, AttributionBucketsTable, registration
        monkeypatch.setattr(module, "asset_table", AttributionAssetTable([asset]))
        monkeypatch.setattr(module, "buckets_table", AttributionBucketsTable([registration("b1", BUCKET, "")]))
        monkeypatch.setattr(module, "s3_client", client)
        monkeypatch.setattr(module, "s3_resource", boto3.resource("s3", region_name="us-east-1"))
        monkeypatch.setattr(module, "get_asset_with_permissions", lambda *args, **kwargs: asset)
        monkeypatch.setattr(module, "get_default_bucket_details",
                            lambda bucket_id: {"bucketId": bucket_id, "bucketName": BUCKET,
                                               "baseAssetsPrefix": ""})
        monkeypatch.setattr(module, "asset_file_version_history_table", None)
        monkeypatch.setattr(module, "MAX_PARALLEL_S3_WORKERS", 1)
        for name in ("send_subscription_email", "delete_assetAuxiliary_files", "delete_file_metadata",
                     "delete_file_version_records", "move_auxiliary_files", "copy_auxiliary_files"):
            monkeypatch.setattr(module, name, lambda *args, **kwargs: None)
        # No metadata rows are copied; the move path compares the count
        monkeypatch.setattr(module, "_copy_file_metadata_to_destination", lambda *args, **kwargs: 0)
        module.test_client = client
        yield module


def _run(af, operation, dest_path):
    """Copy or move /y.glb to the destination, or rename the file named y.glb in the destination's folder."""
    if operation == "copy":
        return af.copy_file("db1", "a1", "/y.glb", dest_path, None, None, CLAIMS)
    if operation == "move":
        return af.move_file("db1", "a1", "/y.glb", dest_path, CLAIMS)
    folder = dest_path.rsplit("/", 1)[0]
    return af.move_file("db1", "a1", folder + "/y.glb", dest_path, CLAIMS)


OPERATIONS = ["copy", "move", "rename"]


@pytest.mark.unit
class TestThePreviewGoesBesideTheDestination:
    @pytest.mark.parametrize("operation", OPERATIONS)
    def test_double_slash_destination_gets_its_own_preview_and_q_keeps_its(self, af, operation):
        response = _run(af, operation, "//q.glb")
        client = af.test_client

        assert _body(client, LOCATION + "/q.glb.previewFile.png") == SOURCE_PREVIEW_BODY
        # /q.glb's preview: one version, the original bytes
        assert len(_versions(client, OTHER_PREVIEW)) == 1
        assert _body(client, OTHER_PREVIEW) == OTHER_PREVIEW_BODY
        assert "/q.glb.previewFile.png" not in response.affectedFiles
        assert "//q.glb.previewFile.png" in response.affectedFiles

    @pytest.mark.parametrize("operation", OPERATIONS)
    def test_an_empty_segment_further_down_is_kept(self, af, operation):
        _run(af, operation, "/a//q.glb")
        client = af.test_client

        assert _body(client, LOCATION + "a//q.glb.previewFile.png") == SOURCE_PREVIEW_BODY
        assert len(_versions(client, LOCATION + "a/q.glb.previewFile.png")) == 1

    @pytest.mark.parametrize("operation,dest_path,dest_preview", [
        ("copy", "/r.glb", "r.glb.previewFile.png"),
        ("move", "/a/r.glb", "a/r.glb.previewFile.png"),
        ("rename", "/r.glb", "r.glb.previewFile.png"),
    ])
    def test_control_a_plain_destination_is_unchanged(self, af, operation, dest_path, dest_preview):
        response = _run(af, operation, dest_path)
        client = af.test_client

        assert _body(client, LOCATION + dest_preview) == SOURCE_PREVIEW_BODY
        assert "/" + dest_preview in response.affectedFiles
        if operation == "copy":
            assert _body(client, SOURCE_PREVIEW) == SOURCE_PREVIEW_BODY
        else:
            # The source preview moved with its file
            assert "/y.glb.previewFile.png" in response.affectedFiles
            with pytest.raises(client.exceptions.ClientError):
                client.head_object(Bucket=BUCKET, Key=SOURCE_PREVIEW)
