# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every VAMS writer of S3 object metadata stores a non-ASCII asset ID, user ID, file path or primary type (#2578).

S3 user metadata must be ASCII, and botocore refuses a request with any other character in a metadata value
before sending it (``ParamValidationError``). Each test drives one writer with a non-ASCII value and sends
the request it builds through a REAL botocore client (tests/common/s3RealClient.py; only the transport is
local), so the assertion is on what botocore would put on the wire: the value as an RFC 2047 encoded word.
The expected words are computed in the test, not with the code under test. On a tree without the encoding
each test fails: the writer's call raises ParamValidationError (or the writer reports failure).
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ParamValidationError

# Module-level imports populate the real backend.backend.handlers packages before the root conftest's
# autouse fixture runs. These test modules set the environment each handler reads at import time.
from tests.handlers.assets import test_uploadFile_key_length as key_length  # noqa: E402
from tests.handlers.assets import test_createAsset_conditional_put as create_asset_test  # noqa: E402
from backend.backend.handlers.assets import sqsUploadFileLarge as large  # noqa: E402
from backend.backend.handlers.assets import uploadFile as uf  # noqa: E402

from backend.backend.common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    UPLOAD_ID_METADATA_KEY,
    VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY,
    VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY,
    VAMS_CHANGE_SOURCE_FILE_MOVE,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
    VAMS_PRIMARY_TYPE_METADATA_KEY,
    folder_marker_metadata,
    replace_metadata_copy_args,
)
from tests.common.s3RealClient import RecordingS3, WritingS3, encoded_word, s3_returned

DATABASE_ID = "db-001"
ASSET_ID = "\u8d44\u4ea7-1"          # 资产-1
USER_ID = "\u30e6\u30fc\u30b6\u30fc"  # ユーザー
FILE_PATH = "/\u8bbe\u8ba1.txt"       # /设计.txt
CLAIMS = {"tokens": [USER_ID], "roles": []}


def _source_head(**extra):
    return {"ContentLength": 12, "ContentType": "text/plain", "VersionId": "src-v1", "Metadata": {}, **extra}


# ------------------------------------------------------------------ uploadFile

@pytest.fixture
def upload_env():
    """uploadFile with everything initialize_upload touches stubbed except the S3 metadata writes."""
    from backend.backend.handlers.assets import uploadFile as uf
    writer = WritingS3()
    asset = {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucketId": "bucket-1",
             "assetLocation": {"Key": ASSET_ID + "/"}}
    with patch.object(uf, "check_user_rate_limit", return_value=True), \
            patch.object(uf, "get_asset_details", return_value=asset), \
            patch.object(uf, "get_database_details", return_value={"databaseId": DATABASE_ID}), \
            patch.object(uf, "get_default_bucket_details", return_value={
                "bucketId": "bucket-1", "bucketName": "asset-bucket", "baseAssetsPrefix": ""}), \
            patch.object(uf, "validateUnallowedFileExtensionAndContentType", return_value=True), \
            patch.object(uf, "save_upload_details", MagicMock()), \
            patch.object(uf, "generate_presigned_url", return_value="https://example.invalid/part"), \
            patch.object(uf, "s3", writer):
        yield uf, writer


def _initialize_request(asset_id=ASSET_ID, file_size=2048):
    from backend.backend.models.assetsV3 import InitializeUploadRequestModel
    return InitializeUploadRequestModel(assetId=asset_id, databaseId=DATABASE_ID, uploadType="assetFile",
                                        files=[{"relativeKey": "/scan.glb", "file_size": file_size}])


def _initialize_event(asset_id=ASSET_ID):
    return {
        "body": json.dumps({"assetId": asset_id, "databaseId": DATABASE_ID, "uploadType": "assetFile",
                            "files": [{"relativeKey": "/scan.glb", "file_size": 2048}]}),
        "requestContext": {"http": {"path": "/uploads", "method": "POST"}},
        "headers": {},
    }


@pytest.mark.unit
class TestUploadFileWriters:

    def test_initialize_sends_the_asset_and_user_ids_encoded(self, upload_env):
        uf, writer = upload_env
        response = uf.initialize_upload(_initialize_request(), CLAIMS)

        assert response.files[0].uploadIdS3 == "u1"
        sent = writer.recorder.metadata_sent()
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)
        assert sent[DATABASE_ID_METADATA_KEY] == DATABASE_ID
        assert sent[UPLOAD_ID_METADATA_KEY] == response.uploadId

    def test_initialize_through_the_handler_answers_200(self, upload_env):
        uf, writer = upload_env
        with patch.object(uf, "request_to_claims", return_value=CLAIMS), \
                patch.object(uf, "CasbinEnforcer", MagicMock()):
            response = uf.lambda_handler(_initialize_event(), MagicMock())

        assert response["statusCode"] == 200, response["body"]
        assert writer.recorder.metadata_sent()[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)

    def test_metadata_too_large_once_encoded_is_a_400_before_any_multipart_upload(self, upload_env):
        """250 three-byte characters in both the asset ID and the user ID fit the 2 KB limit as text but not
        encoded; the refusal comes from the pre-loop check, so no multipart upload is created."""
        uf, writer = upload_env
        long_asset = "\u8d44" * 250
        long_claims = {"tokens": ["\u30e6" * 250], "roles": []}
        uf.get_asset_details.return_value = {"databaseId": DATABASE_ID, "assetId": long_asset,
                                             "bucketId": "bucket-1", "assetLocation": {"Key": "x/"}}
        with patch.object(uf, "request_to_claims", return_value=long_claims), \
                patch.object(uf, "CasbinEnforcer", MagicMock()):
            response = uf.lambda_handler(_initialize_event(long_asset), MagicMock())

        assert response["statusCode"] == 400
        assert "too long for the object metadata" in json.loads(response["body"])["message"]
        assert writer.recorder.sent == []

    def test_metadata_that_fits_staged_but_not_as_the_final_copy_is_a_400_before_any_multipart_upload(
            self, upload_env):
        """The final copy drops the upload id (37 characters) and adds a 32-character write token, so it is 7 bytes
        larger than the staged objects' metadata. A user ID that brings the staged set to exactly 2 KB is refused at
        initialize, before any multipart upload exists, instead of failing the completion copy."""
        from backend.backend.common.s3MetadataKeys import (
            S3_USER_METADATA_LIMIT_BYTES, encode_metadata, user_metadata_size,
        )
        uf, writer = upload_env

        def staged(user_id):
            return user_metadata_size(encode_metadata({
                DATABASE_ID_METADATA_KEY: DATABASE_ID, ASSET_ID_METADATA_KEY: ASSET_ID, "uploadid": "y" + "0" * 36,
                "vams-changesource": "upload", VAMS_CHANGE_USER_ID_METADATA_KEY: user_id}))

        user_id = "u" * (S3_USER_METADATA_LIMIT_BYTES - staged(""))
        assert staged(user_id) == S3_USER_METADATA_LIMIT_BYTES
        with patch.object(uf, "request_to_claims", return_value={"tokens": [user_id], "roles": []}), \
                patch.object(uf, "CasbinEnforcer", MagicMock()):
            response = uf.lambda_handler(_initialize_event(), MagicMock())

        assert response["statusCode"] == 400
        assert "too long for the object metadata" in json.loads(response["body"])["message"]
        assert writer.recorder.sent == []

    def test_an_over_limit_refusal_reaching_the_handler_answers_the_metadata_message(self, upload_env):
        """UserMetadataTooLargeError is a ValueError: it gets the metadata refusal message, not its own text."""
        uf, _ = upload_env
        # The class the handler module imported (tests load the module under two package names)
        refusal = uf.UserMetadataTooLargeError("User metadata is 2100 bytes, over the 2048-byte Amazon S3 limit")
        with patch.object(uf, "request_to_claims", return_value=CLAIMS), \
                patch.object(uf, "CasbinEnforcer", MagicMock()), \
                patch.object(uf, "initialize_upload", side_effect=refusal):
            response = uf.lambda_handler(_initialize_event(), MagicMock())

        assert response["statusCode"] == 400
        assert json.loads(response["body"])["message"] == uf.METADATA_REFUSED_MESSAGE

    def test_a_metadata_refusal_raised_anywhere_in_the_handler_is_a_400(self, upload_env):
        uf, _ = upload_env
        refusal = ParamValidationError(report='Non ascii characters found in S3 metadata for key "x"')
        with patch.object(uf, "request_to_claims", return_value=CLAIMS), \
                patch.object(uf, "CasbinEnforcer", MagicMock()), \
                patch.object(uf, "initialize_upload", side_effect=refusal):
            response = uf.lambda_handler(_initialize_event(), MagicMock())

        assert response["statusCode"] == 400
        assert "Non ascii" not in response["body"]

    def test_the_zero_byte_file_is_written_with_the_ids_encoded(self):
        from backend.backend.handlers.assets import uploadFile as uf
        writer = WritingS3()
        with patch.object(uf, "s3", writer):
            assert uf.create_zero_byte_file("asset-bucket", ASSET_ID + "/empty.txt", "y1", DATABASE_ID,
                                            ASSET_ID, USER_ID) is True

        sent = writer.recorder.metadata_sent()
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)

    def test_the_final_copy_of_an_upload_is_sent_with_the_ids_encoded(self):
        from backend.backend.handlers.assets import uploadFile as uf
        captured = {}

        def repeat_safe(*args, extra_args, **kwargs):
            captured.update(extra_args)
            return "v1"

        with patch.object(uf, "copy_s3_object_repeat_safe", side_effect=repeat_safe):
            assert uf.copy_s3_object("asset-bucket", "temp-uploads/y1/" + ASSET_ID + "/f.txt", "asset-bucket",
                                     ASSET_ID + "/f.txt", DATABASE_ID, ASSET_ID,
                                     extra_metadata=uf.build_upload_change_metadata(USER_ID),
                                     source_head=_source_head()) is True

        sent = RecordingS3().copy_with(captured)
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)


# ------------------------------------------------------------------ large uploads and the copy engine

@pytest.mark.unit
class TestLargeUploadWriters:

    def test_the_large_upload_zero_byte_file_is_written_with_the_ids_encoded(self):
        from backend.backend.handlers.assets import sqsUploadFileLarge as large
        writer = WritingS3()
        with patch.object(large, "s3", writer):
            assert large.create_zero_byte_file("asset-bucket", ASSET_ID + "/empty.txt", "y1", DATABASE_ID,
                                               ASSET_ID, large.build_upload_change_metadata(USER_ID)) is True

        sent = writer.recorder.metadata_sent()
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)

    def test_the_large_upload_copy_is_sent_with_the_ids_encoded(self):
        from backend.backend.handlers.assets import sqsUploadFileLarge as large
        source_client = MagicMock()
        source_client.head_object.return_value = _source_head()
        resource = MagicMock()
        with patch.object(large, "s3", source_client), patch.object(large, "s3_resource", resource):
            assert large.copy_s3_object("asset-bucket", "temp-uploads/y1/f.txt", "asset-bucket",
                                        ASSET_ID + "/f.txt", DATABASE_ID, ASSET_ID,
                                        large.build_upload_change_metadata(USER_ID)) is True

        extra_args = resource.meta.client.copy.call_args.kwargs["ExtraArgs"]
        sent = RecordingS3().copy_with(extra_args)
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)

    def test_a_copy_job_carries_metadata_the_engine_can_send(self):
        """The large object copy job (uploads and workflow outputs over the engine threshold) carries the
        final object's metadata; the engine sends it on CreateMultipartUpload through
        replace_metadata_copy_args."""
        from backend.backend.common import largeObjectCopy as loc
        job = loc.build_job(
            kind=loc.KIND_UPLOAD,
            source={"bucket": "asset-bucket", "key": "temp-uploads/y1/f.bin", "region": ""},
            dest={"bucket": "asset-bucket", "key": ASSET_ID + "/f.bin", "region": ""},
            metadata={DATABASE_ID_METADATA_KEY: DATABASE_ID, ASSET_ID_METADATA_KEY: ASSET_ID,
                      VAMS_CHANGE_USER_ID_METADATA_KEY: USER_ID},
            content_headers={}, database_id=DATABASE_ID, asset_id=ASSET_ID, upload_id="y1",
            upload_type="assetFile", relative_key="f.bin", change_user_id=USER_ID, scope_id="y1")

        sent = RecordingS3().multipart_with(job["metadata"])
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)

    def test_the_engine_copy_arguments_send_a_non_ascii_job_metadata(self):
        """What handlers/assets/largeObjectCopy.py sends on CreateMultipartUpload for a job whose metadata
        holds raw text (a job recorded before the job builder encoded it)."""
        args = replace_metadata_copy_args({"ContentType": "text/plain"},
                                          {ASSET_ID_METADATA_KEY: ASSET_ID, "vams-copyuploadtoken": "t1"})
        args.pop("MetadataDirective")
        sent = RecordingS3().multipart_with(args["Metadata"])
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent["vams-copyuploadtoken"] == "t1"


# ------------------------------------------------------------------ folder markers

@pytest.mark.unit
class TestFolderMarkers:

    def test_the_asset_prefix_marker_is_written_with_the_asset_id_encoded(self):
        from tests.handlers.assets.test_createAsset_conditional_put import _load as _load_create_asset
        m = _load_create_asset(fresh=True)
        writer = WritingS3()
        m.s3_client = writer

        m.create_prefix_folder("asset-bucket", ASSET_ID + "/", DATABASE_ID, ASSET_ID)

        assert writer.recorder.metadata_sent()[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)

    def test_a_folder_created_in_the_asset_is_written_with_the_asset_id_encoded(self, monkeypatch):
        from tests.handlers.assets import test_uploadFile_key_length as key_length
        af, _ = key_length._wire_file_ops(monkeypatch)
        writer = WritingS3()
        monkeypatch.setattr(af, "s3_client", writer)

        af.create_folder(DATABASE_ID, ASSET_ID, key_length._folder_request("/scans/raw/"), CLAIMS)

        assert writer.recorder.metadata_sent()[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)

    def test_the_marker_metadata_itself_is_sendable(self):
        sent = RecordingS3().multipart_with(folder_marker_metadata(DATABASE_ID, ASSET_ID))
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)


# ------------------------------------------------------------------ file copy, move, rename, primary type

def _asset_files_with_copy_capture(monkeypatch, source_metadata=None):
    from tests.handlers.assets import test_uploadFile_key_length as key_length
    af, mock_s3 = key_length._wire_file_ops(monkeypatch)
    mock_s3.head_object.return_value = _source_head(Metadata=source_metadata or {})
    resource = MagicMock()
    monkeypatch.setattr(af, "s3_resource", resource)
    return af, resource


@pytest.mark.unit
class TestFileOperationWriters:

    def test_a_move_of_a_non_ascii_file_name_is_sent_with_its_source_path_encoded(self, monkeypatch):
        """Symptom 2 of #2578: the move of a file whose name is not ASCII, in an asset whose ID is ASCII."""
        af, resource = _asset_files_with_copy_capture(monkeypatch)

        assert af.copy_s3_object("asset-bucket", "a1/\u8bbe\u8ba1.txt", "asset-bucket", "a1/\u8bbe\u8ba1-2.txt",
                                 source_asset_id="a1", source_database_id=DATABASE_ID, dest_asset_id="a1",
                                 dest_database_id=DATABASE_ID, change_source=VAMS_CHANGE_SOURCE_FILE_MOVE,
                                 change_user_id="alice", source_rel_path=FILE_PATH) is True

        sent = RecordingS3().copy_with(resource.meta.client.copy.call_args.kwargs["ExtraArgs"])
        assert sent[VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY] == encoded_word(FILE_PATH)
        assert sent[VAMS_CHANGE_SOURCE_METADATA_KEY] == VAMS_CHANGE_SOURCE_FILE_MOVE

    def test_a_copy_out_of_a_non_ascii_asset_is_sent_with_both_asset_ids_encoded(self, monkeypatch):
        af, resource = _asset_files_with_copy_capture(monkeypatch)

        assert af.copy_s3_object("asset-bucket", ASSET_ID + "/seed.txt", "asset-bucket", "\u8d44\u4ea7-2/seed.txt",
                                 source_asset_id=ASSET_ID, source_database_id=DATABASE_ID,
                                 dest_asset_id="\u8d44\u4ea7-2", dest_database_id=DATABASE_ID,
                                 change_source="fileCopy", change_user_id=USER_ID,
                                 source_rel_path="/seed.txt") is True

        sent = RecordingS3().copy_with(resource.meta.client.copy.call_args.kwargs["ExtraArgs"])
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word("\u8d44\u4ea7-2")
        assert sent[VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY] == encoded_word(ASSET_ID)
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)

    @pytest.mark.parametrize("stored", [encoded_word, s3_returned], ids=["as-sent", "as-s3-returns"])
    def test_metadata_already_encoded_on_the_source_is_carried_unchanged(self, monkeypatch, stored):
        """A copy keeps the source object's metadata; a value stored encoded, in the form VAMS sends or the form
        Amazon S3 returns, is sent as one B word of its text and not encoded a second time."""
        af, resource = _asset_files_with_copy_capture(
            monkeypatch, source_metadata={ASSET_ID_METADATA_KEY: stored(ASSET_ID)})

        assert af.copy_s3_object("asset-bucket", ASSET_ID + "/seed.txt", "asset-bucket", ASSET_ID + "/seed-2.txt",
                                 change_source="fileCopy", change_user_id="alice",
                                 source_rel_path="/seed.txt") is True

        sent = RecordingS3().copy_with(resource.meta.client.copy.call_args.kwargs["ExtraArgs"])
        assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)

    def test_a_non_ascii_primary_type_is_sent_encoded(self, monkeypatch):
        from tests.handlers.assets import test_uploadFile_key_length as key_length
        af, mock_s3 = key_length._wire_file_ops(monkeypatch)
        mock_s3.head_object.return_value = _source_head()
        resource = MagicMock()
        monkeypatch.setattr(af, "s3_resource", resource)
        monkeypatch.setattr(af, "send_subscription_email", lambda *args, **kwargs: None)

        af.set_primary_file(DATABASE_ID, key_length.ASSET_ID, "/scan.glb", "other", "\u8bbe\u8ba1", CLAIMS)

        sent = RecordingS3().copy_with(resource.meta.client.copy.call_args.kwargs["ExtraArgs"])
        assert sent[VAMS_PRIMARY_TYPE_METADATA_KEY] == encoded_word("\u8bbe\u8ba1")
        assert sent[VAMS_CHANGE_USER_ID_METADATA_KEY] == encoded_word(USER_ID)
