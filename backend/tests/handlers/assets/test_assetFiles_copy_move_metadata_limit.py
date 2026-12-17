# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Issue #2665: a copy, move or rename over the 2 KB Amazon S3 user-metadata limit names the limit.

A copy, move or rename writes the destination with replacement user metadata (the asset and database
IDs and the change provenance). When that metadata is over the limit, ``replace_metadata_copy_args``
raises ``UserMetadataTooLargeError``. ``copy_s3_object`` and ``move_s3_object`` caught it and returned
False, so the request answered "Failed to copy file." or "Failed to move file.". The three routes now
answer ``METADATA_REFUSED_MESSAGE``, write nothing and leave the source where it was. A preview file's
copy keeps returning False, so a refused preview does not fail the operation of its base file.
These tests run the operations through ``copy_file`` and ``move_file`` against a versioned moto bucket.
"""

import os

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402
from common.s3MetadataKeys import METADATA_REFUSED_MESSAGE, S3_USER_METADATA_LIMIT_BYTES  # noqa: E402

BUCKET = "vams-test-assets"
LOCATION = "db1/a1/"
CLAIMS = {"tokens": ["tester"], "roles": []}

# Under the limit as stored, over it once the copy adds its change provenance
FULL_NOTES = {"notes": "x" * (S3_USER_METADATA_LIMIT_BYTES - 200)}
FULL = LOCATION + "full.txt"
PLAIN = LOCATION + "plain.txt"


def _exists(client, key):
    try:
        client.head_object(Bucket=BUCKET, Key=key)
        return True
    except client.exceptions.ClientError:
        return False


@pytest.fixture
def af(monkeypatch):
    """assetFiles against a versioned moto bucket holding one folder asset."""
    from backend.backend.handlers.assets import assetFiles as module

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        client.put_object(Bucket=BUCKET, Key=LOCATION, Body=b"")
        client.put_object(Bucket=BUCKET, Key=FULL, Body=b"full", Metadata=FULL_NOTES)
        client.put_object(Bucket=BUCKET, Key=PLAIN, Body=b"plain")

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
        monkeypatch.setattr(module, "_copy_file_metadata_to_destination", lambda *args, **kwargs: 0)
        module.test_client = client
        yield module


def _run(af, operation, source_path, dest_path):
    if operation == "copy":
        return af.copy_file("db1", "a1", source_path, dest_path, None, None, CLAIMS)
    return af.move_file("db1", "a1", source_path, dest_path, CLAIMS)


# (operation, destination): a move goes to another folder, a rename stays in the source's folder
OPERATIONS = [("copy", "/copy.txt"), ("move", "/sub/full.txt"), ("rename", "/renamed.txt")]


@pytest.mark.unit
class TestCopyMoveRenameNameTheMetadataLimit:
    @pytest.mark.parametrize("operation,dest_path", OPERATIONS, ids=[o for o, _ in OPERATIONS])
    def test_an_over_limit_write_answers_the_metadata_message(self, af, operation, dest_path):
        with pytest.raises(af.VAMSGeneralErrorResponse) as refusal:
            _run(af, operation, "/full.txt", dest_path)

        assert str(refusal.value).endswith(METADATA_REFUSED_MESSAGE)
        assert refusal.value.status_code == 400
        client = af.test_client
        # Nothing is written, and the source stays where it was
        assert not _exists(client, LOCATION + dest_path.lstrip("/"))
        assert _exists(client, FULL)

    @pytest.mark.parametrize("operation,dest_path", OPERATIONS, ids=[o for o, _ in OPERATIONS])
    def test_control_a_file_within_the_limit_is_written(self, af, operation, dest_path):
        response = _run(af, operation, "/plain.txt", dest_path.replace("full", "plain"))

        assert response.success is True
        assert _exists(af.test_client, LOCATION + dest_path.replace("full", "plain").lstrip("/"))

    def test_a_refused_preview_copy_still_returns_false(self, af):
        # process_preview_files calls the helpers without raise_metadata_refusal: a preview that cannot
        # be written is reported as not copied, as before
        assert af.copy_s3_object(BUCKET, FULL, BUCKET, LOCATION + "preview-copy.txt",
                                 source_asset_id="a1", source_database_id="db1",
                                 dest_asset_id="a1", dest_database_id="db1",
                                 change_source="fileCopy", change_user_id="tester",
                                 source_rel_path="/full.txt") is False
        assert af.move_s3_object(BUCKET, FULL, BUCKET, LOCATION + "preview-move.txt",
                                 change_source="fileMove", change_user_id="tester",
                                 from_db="db1", from_asset="a1", from_path="/full.txt") is False
        assert _exists(af.test_client, FULL)
