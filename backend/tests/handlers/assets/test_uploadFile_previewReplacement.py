# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Replacing a file's preview companion writes a new version of its key and deletes only the
companions of other extensions (#1713). A delete marker on the key being overwritten raises an S3
removal whose provenance cannot be read, which the compliance trigger evaluated as a user change:
with a pipeline rule whose output a chained preview workflow runs on, that evaluation launched the
rule again, every cycle."""

import os
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import uploadFile  # noqa: F401,E402
from backend.tests.handlers.assets.test_uploadFile_preview_extension_external import (  # noqa: E402
    ASSET_BUCKET, UPLOAD_ID, _complete_external_upload_env, _external_request,
)

BUCKET = "asset-bucket"
BASE = "asset-1/model.glb"


@pytest.fixture
def versioned_bucket():
    from backend.backend.handlers.assets import uploadFile as uf
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for extension in ("gif", "png"):
            s3.put_object(Bucket=BUCKET, Key=f"{BASE}.previewFile.{extension}", Body=b"x")
        with patch.object(uf, "s3", s3):
            yield uf, s3


@pytest.mark.unit
def test_the_preview_being_overwritten_gets_no_delete_marker(versioned_bucket):
    uf, s3 = versioned_bucket
    deleted = uf.delete_existing_preview_files(BUCKET, BASE, keep=f"{BASE}.previewFile.gif")
    assert deleted == [f"{BASE}.previewFile.png"]
    markers = s3.list_object_versions(Bucket=BUCKET, Prefix=BASE).get("DeleteMarkers", [])
    assert [marker["Key"] for marker in markers] == [f"{BASE}.previewFile.png"]
    s3.head_object(Bucket=BUCKET, Key=f"{BASE}.previewFile.gif")  # still current


@pytest.mark.unit
def test_without_a_kept_key_every_companion_is_deleted(versioned_bucket):
    uf, _s3 = versioned_bucket
    assert sorted(uf.delete_existing_preview_files(BUCKET, BASE)) == [
        f"{BASE}.previewFile.gif", f"{BASE}.previewFile.png"]


@pytest.mark.unit
def test_a_same_named_file_in_a_subfolder_keeps_its_preview(versioned_bucket):
    """The companions of `asset-1/model.glb` are its own: `asset-1/lod1/model.glb` is another file,
    and its preview stays current."""
    uf, s3 = versioned_bucket
    nested = "asset-1/lod1/model.glb.previewFile.gif"
    s3.put_object(Bucket=BUCKET, Key="asset-1/lod1/model.glb", Body=b"x")
    s3.put_object(Bucket=BUCKET, Key=nested, Body=b"x")
    assert uf.find_existing_preview_files(BUCKET, BASE) == [
        f"{BASE}.previewFile.gif", f"{BASE}.previewFile.png"]
    uf.delete_existing_preview_files(BUCKET, BASE)
    s3.head_object(Bucket=BUCKET, Key=nested)  # still current
    assert uf.find_existing_preview_files(BUCKET, "asset-1/lod1/model.glb") == [nested]


@pytest.mark.unit
def test_the_external_completion_keeps_the_key_its_copy_overwrites():
    """The one caller passes the companion's final key, so a same-extension replacement deletes
    nothing of its own key and a companion of another extension is still removed."""
    companion = "/model.glb.previewFile.gif"
    with _complete_external_upload_env("assetFile") as (uf, mocks):
        with patch.object(uf, "delete_existing_preview_files", return_value=[]) as cleanup:
            response = uf.complete_external_upload(
                UPLOAD_ID, _external_request("assetFile", companion), {})
    assert response.overallSuccess is True
    cleanup.assert_called_once()
    assert cleanup.call_args.args == (ASSET_BUCKET, "asset-1/model.glb")
    assert cleanup.call_args.kwargs["keep"] == "asset-1/model.glb.previewFile.gif"
    # The markers it leaves are recorded as this completion's change (#2151)
    marker_history = cleanup.call_args.kwargs["marker_history"]
    assert (marker_history["databaseId"], marker_history["assetId"], marker_history["location"]) == (
        "db-1", "asset-1", "asset-1/")
    assert marker_history["changeMetadata"]["vams-changesource"] in ("upload", "workflowExecution")
    assert mocks["copy"].call_args.args[3] == "asset-1/model.glb.previewFile.gif"


class _History:
    def __init__(self):
        self.items = []

    def put_item(self, Item, **kwargs):
        assert "ConditionExpression" not in kwargs, "the upload's row replaces a row bucket sync wrote first"
        self.items.append(Item)


@pytest.mark.unit
@pytest.mark.parametrize("change_metadata,expected", [
    ({"vams-changesource": "upload", "vams-changeuserid": "alice"},
     {"changeSource": "upload", "changeUserId": "alice"}),
    ({"vams-changesource": "workflowExecution", "vams-changeuserid": "SYSTEM_USER",
      "vams-changeworkflowid": "wf1", "vams-changeworkflowexecutionid": "ex1"},
     {"changeSource": "workflowExecution", "changeUserId": "SYSTEM_USER", "changeWorkflowId": "wf1",
      "changeWorkflowExecutionId": "ex1"}),
], ids=["external-completion-without-workflow-ids", "workflow-output"])
def test_the_marker_of_a_replaced_preview_records_the_uploads_change(versioned_bucket, change_metadata, expected):
    """A replaced preview's delete marker would otherwise read as a delete made straight in Amazon S3 (#2151). The
    workflow output step is the one caller; the first case is the completion's fallback stamp, which no caller
    sends today."""
    uf, s3 = versioned_bucket
    history = _History()
    with patch.object(uf, "asset_file_version_history_table", history):
        uf.delete_existing_preview_files(BUCKET, BASE, keep=f"{BASE}.previewFile.gif", marker_history={
            "databaseId": "db-1", "assetId": "asset-1", "location": "asset-1/", "changeMetadata": change_metadata})
    marker = s3.list_object_versions(Bucket=BUCKET, Prefix=BASE)["DeleteMarkers"][0]
    [row] = history.items
    assert (row["databaseId:assetId:filePath"], row["versionId"]) == (
        "db-1:asset-1:/model.glb.previewFile.png", marker["VersionId"])
    assert {k: row.get(k) for k in expected} == expected


@pytest.mark.unit
def test_without_marker_history_no_row_is_written(versioned_bucket):
    uf, _s3 = versioned_bucket
    history = _History()
    with patch.object(uf, "asset_file_version_history_table", history):
        uf.delete_existing_preview_files(BUCKET, BASE)
    assert history.items == []
