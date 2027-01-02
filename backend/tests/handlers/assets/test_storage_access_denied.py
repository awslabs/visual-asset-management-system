# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""An asset request that Amazon S3 refuses because the role lacks a bucket or AWS KMS key grant answers
403 with one fixed message instead of a bare 500 (upload initialization), a generic 400 (copy) or an
unhandled error (download check). The S3 error text, which can name a role and a key, stays in the log.
An owner mismatch keeps its own answer."""

import os
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402
from backend.tests.handlers.assets import test_uploadFile_preview_extension_init as upload_init  # noqa: E402
from common.bucketOwnerMismatch import note_bucket_owner_mismatch, reset_bucket_owner_mismatch  # noqa: E402
from common.storageAccessDenied import (  # noqa: E402
    STORAGE_ACCESS_DENIED_MESSAGE, StorageAccessDeniedError, is_storage_access_denied,
    raise_if_storage_access_denied)

BUCKET = "vams-test-assets"
LOCATION = "db1/a1/"
CLAIMS = {"tokens": ["tester"], "roles": []}
KMS_TEXT = ("User: arn:aws:sts::111122223333:assumed-role/vams-role/fn is not authorized to perform: "
            "kms:GenerateDataKey on resource: arn:aws:kms:us-east-1:444455556666:key/abcd")


def _denied(code="AccessDenied", operation="CreateMultipartUpload"):
    return ClientError({"Error": {"Code": code, "Message": KMS_TEXT}}, operation)


@pytest.fixture(autouse=True)
def _no_owner_mismatch():
    reset_bucket_owner_mismatch()
    yield
    reset_bucket_owner_mismatch()


@pytest.mark.unit
class TestClassification:
    @pytest.mark.parametrize("code", ["AccessDenied", "AccessDeniedException", "KMS.AccessDeniedException", "403"])
    def test_access_denied_codes_are_a_storage_refusal(self, code):
        assert is_storage_access_denied(_denied(code))

    def test_other_errors_are_not(self):
        assert not is_storage_access_denied(_denied("NoSuchKey"))
        assert not is_storage_access_denied(ValueError("AccessDenied"))

    def test_an_owner_mismatch_is_left_to_its_own_answer(self):
        note_bucket_owner_mismatch()
        assert not is_storage_access_denied(_denied())
        raise_if_storage_access_denied(_denied(), "a test")  # returns, raises nothing

    def test_the_refusal_is_fixed_and_leaks_nothing(self):
        with pytest.raises(StorageAccessDeniedError) as refusal:
            raise_if_storage_access_denied(_denied(), "a test")
        assert refusal.value.status_code == 403
        assert str(refusal.value) == STORAGE_ACCESS_DENIED_MESSAGE
        for leaked in ("arn:", "kms", "111122223333", "vams-role"):
            assert leaked not in str(refusal.value)


@pytest.fixture
def af(monkeypatch):
    from backend.backend.handlers.assets import assetFiles as module

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_object(Bucket=BUCKET, Key=LOCATION, Body=b"")
        client.put_object(Bucket=BUCKET, Key=LOCATION + "plain.txt", Body=b"plain")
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
        yield module


@pytest.mark.unit
class TestCopy:
    def test_control_a_readable_copy_succeeds(self, af):
        assert af.copy_file("db1", "a1", "/plain.txt", "/copy.txt", None, None, CLAIMS).success is True

    def test_a_refused_copy_answers_the_fixed_403(self, af, monkeypatch):
        transfer = MagicMock()
        transfer.meta.client.copy.side_effect = _denied(operation="CopyObject")
        monkeypatch.setattr(af, "s3_resource", transfer)
        with pytest.raises(StorageAccessDeniedError) as refusal:
            af.copy_file("db1", "a1", "/plain.txt", "/copy.txt", None, None, CLAIMS)
        assert refusal.value.status_code == 403

    def test_a_refused_source_check_answers_the_fixed_403(self, af, monkeypatch):
        client = MagicMock()
        client.head_object.side_effect = _denied(operation="HeadObject")
        monkeypatch.setattr(af, "s3_client", client)
        with pytest.raises(StorageAccessDeniedError):
            af.copy_file("db1", "a1", "/plain.txt", "/copy.txt", None, None, CLAIMS)

    def test_a_refused_preview_copy_still_returns_false(self, af, monkeypatch):
        transfer = MagicMock()
        transfer.meta.client.copy.side_effect = _denied(operation="CopyObject")
        monkeypatch.setattr(af, "s3_resource", transfer)
        assert af.copy_s3_object(BUCKET, LOCATION + "plain.txt", BUCKET, LOCATION + "p.txt") is False

    def test_an_owner_mismatch_is_not_turned_into_this_answer(self, af, monkeypatch):
        note_bucket_owner_mismatch()
        transfer = MagicMock()
        transfer.meta.client.copy.side_effect = _denied(operation="CopyObject")
        monkeypatch.setattr(af, "s3_resource", transfer)
        with pytest.raises(af.VAMSGeneralErrorResponse) as refusal:
            af.copy_file("db1", "a1", "/plain.txt", "/copy.txt", None, None, CLAIMS)
        assert not isinstance(refusal.value, StorageAccessDeniedError)


@pytest.mark.unit
class TestMove:
    def test_control_a_readable_move_succeeds(self, af):
        assert af.move_file("db1", "a1", "/plain.txt", "/moved.txt", CLAIMS).success is True

    def test_a_refused_copy_step_answers_the_fixed_403(self, af, monkeypatch):
        transfer = MagicMock()
        transfer.meta.client.copy.side_effect = _denied(operation="CopyObject")
        monkeypatch.setattr(af, "s3_resource", transfer)
        with pytest.raises(StorageAccessDeniedError) as refusal:
            af.move_file("db1", "a1", "/plain.txt", "/moved.txt", CLAIMS)
        assert refusal.value.status_code == 403

    def test_a_refused_source_check_answers_the_fixed_403(self, af, monkeypatch):
        client = MagicMock()
        client.head_object.side_effect = _denied(operation="HeadObject")
        monkeypatch.setattr(af, "s3_client", client)
        with pytest.raises(StorageAccessDeniedError):
            af.move_file("db1", "a1", "/plain.txt", "/moved.txt", CLAIMS)

    def test_a_refused_destination_version_listing_answers_the_fixed_403(self, af, monkeypatch):
        client = MagicMock(wraps=af.s3_client)
        client.list_object_versions.side_effect = _denied(operation="ListObjectVersions")
        monkeypatch.setattr(af, "s3_client", client)
        with pytest.raises(StorageAccessDeniedError) as refusal:
            af.move_file("db1", "a1", "/plain.txt", "/moved.txt", CLAIMS)
        assert refusal.value.status_code == 403

    def test_a_refused_preview_move_still_returns_false(self, af, monkeypatch):
        transfer = MagicMock()
        transfer.meta.client.copy.side_effect = _denied(operation="CopyObject")
        monkeypatch.setattr(af, "s3_resource", transfer)
        assert af.move_s3_object(BUCKET, LOCATION + "plain.txt", BUCKET, LOCATION + "p.txt") is False

    def test_an_owner_mismatch_is_not_turned_into_this_answer(self, af, monkeypatch):
        note_bucket_owner_mismatch()
        transfer = MagicMock()
        transfer.meta.client.copy.side_effect = _denied(operation="CopyObject")
        monkeypatch.setattr(af, "s3_resource", transfer)
        with pytest.raises(af.VAMSGeneralErrorResponse) as refusal:
            af.move_file("db1", "a1", "/plain.txt", "/moved.txt", CLAIMS)
        assert not isinstance(refusal.value, StorageAccessDeniedError)


@pytest.mark.unit
class TestUploadInitialization:
    @staticmethod
    def _event():
        import json
        return {
            "body": json.dumps({"assetId": "asset1", "databaseId": "db-001", "uploadType": "assetFile",
                                "files": [{"relativeKey": "/scans/pump.glb", "file_size": 2048}]}),
            "requestContext": {"http": {"path": "/uploads", "method": "POST"}},
            "headers": {},
        }

    @staticmethod
    def _asset():
        return {"databaseId": "db-001", "assetId": "asset1", "bucketId": "bucket-1",
                "assetLocation": {"Key": "asset1/"}}

    def _call(self, mock_s3_error=None):
        from unittest.mock import patch
        with upload_init._initialize_upload_env(self._asset()) as (uf, mock_s3), \
                patch.object(uf, "request_to_claims", return_value=CLAIMS), \
                patch.object(uf, "CasbinEnforcer", MagicMock()):
            if mock_s3_error is not None:
                mock_s3.create_multipart_upload.side_effect = mock_s3_error
            return uf.lambda_handler(self._event(), MagicMock())

    def test_control_a_readable_bucket_initializes(self):
        assert self._call()["statusCode"] == 200

    def test_a_refused_multipart_upload_answers_the_fixed_403(self):
        import json
        response = self._call(_denied())
        assert response["statusCode"] == 403
        assert json.loads(response["body"])["message"] == STORAGE_ACCESS_DENIED_MESSAGE
        for leaked in ("arn:", "kms", "111122223333", "vams-role"):
            assert leaked not in response["body"]

    def test_another_s3_error_keeps_its_answer(self):
        response = self._call(_denied("InternalError"))
        assert response["statusCode"] == 500

    def test_an_owner_mismatch_keeps_its_own_answer(self):
        note_bucket_owner_mismatch()
        response = self._call(_denied())
        assert response["statusCode"] != 403  # the audit wrapper turns the mismatch into its own 403


@pytest.mark.unit
class TestDownload:
    @staticmethod
    def _event(body):
        import json
        return {
            "body": json.dumps(body),
            "pathParameters": {"databaseId": "db1", "assetId": "asset1"},
            "requestContext": {"http": {"method": "POST", "path": "/database/db1/assets/asset1/download"}},
        }

    def test_a_refused_download_check_answers_the_fixed_403_and_issues_no_url(self):
        import json
        from tests.handlers.assets.test_downloadAsset_bulk import _load, _wire_asset_context
        m = _load()
        _wire_asset_context(m)
        m.s3.head_object.side_effect = _denied(operation="HeadObject")

        response = m.lambda_handler(self._event({"downloadType": "assetFile", "key": "/a.txt"}), None)

        assert response["statusCode"] == 403
        assert json.loads(response["body"])["message"] == STORAGE_ACCESS_DENIED_MESSAGE
        assert m.s3.generate_presigned_url.call_count == 0

    def test_control_a_readable_file_still_gets_a_url(self):
        from tests.handlers.assets.test_downloadAsset_bulk import _load, _wire_asset_context
        m = _load()
        _wire_asset_context(m)

        response = m.lambda_handler(self._event({"downloadType": "assetFile", "key": "/a.txt"}), None)

        assert response["statusCode"] == 200
        assert m.s3.generate_presigned_url.call_count == 1
