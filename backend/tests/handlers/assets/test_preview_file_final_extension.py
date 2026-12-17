# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A `.previewFile.` name is checked on the extension after each marker, the last one included.

A preview of a file whose name already holds the marker carries one extension per marker
(`m.glb.previewFile.png.previewFile.webp`), and the object's own extension is the text after the
LAST marker. Reading only the text after the first one took `x.glb.previewFile.png.previewFile.txt`
for a `.png` preview, and a `.previewFile.` path is exempt from the database's
`restrictFileUploadsToExtensions` list. Every copy of the rule is driven here: the shared helper,
the upload initialization and both completions, the large-file completion, the ingest-asset
initialize stage, and the two listing helpers.
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("CREATE_ASSET_LAMBDA_FUNCTION_NAME", "test-create-asset")
os.environ.setdefault("FILE_UPLOAD_LAMBDA_FUNCTION_NAME", "test-file-upload")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

# Module-level imports populate the real backend.backend.handlers.assets package in sys.modules
# before the root conftest's autouse fixture runs.
from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402
from backend.backend.handlers.assets import ingestAsset  # noqa: F401,E402
from backend.backend.handlers.assets import sqsUploadFileLarge  # noqa: F401,E402
from backend.backend.handlers.assets import uploadFile  # noqa: F401,E402
from common.s3PathPatterns import preview_file_has_allowed_extension  # noqa: E402
from tests.handlers.assets import test_uploadFile_completion_blocklist as completion  # noqa: E402
from tests.handlers.assets import test_uploadFile_preview_extension_init as init  # noqa: E402
from tests.handlers.assets.test_assetExportService_authz_fail_closed import (  # noqa: E402
    _load_asset_export_service,
)

PREVIEW_REFUSAL = "Preview file"

# Accepted before the change: the text after the FIRST marker is an image extension, the text
# after the last is not (or is empty). These fail on the old rule.
NEWLY_REFUSED = [
    "/x.glb.previewFile.png.previewFile.exe",
    "/x.glb.previewFile.png.previewFile.html",
    "/x.glb.previewFile.png.previewFile.EXE",
    "/x.glb.previewFile.PNG.previewFile.Html",
    "/x.glb.previewFile.png.previewFile.webp.",
    "/x.glb.previewFile.png.previewFile.",
    "/m.glb.previewFile.png.previewFile.webp.previewFile.txt",
]
# Refused before and after.
STILL_REFUSED = [
    "/x.previewFile.exe",
    "/x.glb.previewFile.",
    "/x.glb.previewFile.png.",
    "/model.gltf.previewFile.p.png",
    "/x.glb.previewFile.exe.previewFile.png",
    "/x.previewFile.previewFile.png",
]
# Accepted before and after: ordinary previews, the forms the preview pipelines write
# (`{file}.previewFile.{gif|png|jpg}`) and a preview of a file whose name holds the marker.
ACCEPTED = [
    "/a.glb.previewFile.png",
    "/a.glb.previewFile.PNG",
    "/sub/scan.e57.previewFile.gif",
    "/model.gltf.previewFile.jpg",
    "/m.glb.previewFile.png.previewFile.webp",
    "/m.glb.previewFile.JPG.previewFile.Gif",
]
REFUSED = NEWLY_REFUSED + STILL_REFUSED
# The request models refuse a relativeKey ending in a dot, so the handler-level cases leave those out.
NEWLY_REFUSED_BY_HANDLERS = [key for key in NEWLY_REFUSED if not key.endswith(".")]
REFUSED_BY_HANDLERS = [key for key in REFUSED if not key.endswith(".")]


def _export_check(key):
    return _load_asset_export_service().is_allowed_preview_extension(key)


RULE_COPIES = {
    "s3PathPatterns.preview_file_has_allowed_extension": preview_file_has_allowed_extension,
    "uploadFile.validate_preview_file_extension": uploadFile.validate_preview_file_extension,
    "sqsUploadFileLarge.validate_preview_file_extension":
        sqsUploadFileLarge.validate_preview_file_extension,
    "assetFiles.is_allowed_preview_extension": assetFiles.is_allowed_preview_extension,
    "assetExportService.is_allowed_preview_extension": _export_check,
}


@pytest.mark.unit
@pytest.mark.parametrize("copy", sorted(RULE_COPIES))
class TestEveryCopyOfTheRule:
    @pytest.mark.parametrize("key", REFUSED)
    def test_a_non_image_extension_after_any_marker_is_refused(self, copy, key):
        assert RULE_COPIES[copy](key) is False

    @pytest.mark.parametrize("key", ACCEPTED)
    def test_an_image_extension_after_every_marker_is_accepted(self, copy, key):
        assert RULE_COPIES[copy](key) is True


RESTRICTED_DATABASE = {"databaseId": init.DATABASE_ID, "restrictFileUploadsToExtensions": ".glb"}


def _initialize(relativeKey):
    from backend.backend.models.assetsV3 import InitializeUploadRequestModel
    request = InitializeUploadRequestModel(
        assetId=init.ASSET_ID, databaseId=init.DATABASE_ID, uploadType="assetFile",
        files=[{"relativeKey": relativeKey, "file_size": 1024}])
    with init._initialize_upload_env(init._asset()) as (uf, mock_s3), \
            patch.object(uf, "get_database_details", return_value=RESTRICTED_DATABASE):
        try:
            uf.initialize_upload(request, init.CLAIMS)
        except uf.VAMSGeneralErrorResponse as error:
            return str(error), mock_s3
    return None, mock_s3


@pytest.mark.unit
class TestUploadInitializationOnARestrictedDatabase:
    @pytest.mark.parametrize("key", REFUSED_BY_HANDLERS)
    def test_refused_before_any_upload(self, key):
        error, mock_s3 = _initialize(key)
        assert error is not None and "Preview files must have" in error, error
        mock_s3.create_multipart_upload.assert_not_called()

    @pytest.mark.parametrize("key", ACCEPTED + ["/main.glb"])
    def test_accepted(self, key):
        error, mock_s3 = _initialize(key)
        assert error is None, error
        mock_s3.create_multipart_upload.assert_called_once()


def _complete(relativeKey):
    record = completion._upload_record([relativeKey])
    # The blocklist passes every name, so only the preview rule can refuse one.
    with completion._completion_env(record, blocklist=lambda key, content_type: True) \
            as (uf, mock_s3, mock_copy), \
            patch.object(uf, "get_database_details", return_value=RESTRICTED_DATABASE):
        response = uf.complete_upload(completion.UPLOAD_ID,
                                      completion._request(completion._multipart(relativeKey)),
                                      completion._rest_event())
    return completion._result(response, relativeKey), mock_copy


@pytest.mark.unit
class TestUserCompletion:
    @pytest.mark.parametrize("key", NEWLY_REFUSED_BY_HANDLERS)
    def test_refused_and_not_copied(self, key):
        result, mock_copy = _complete(key)
        assert result.success is False
        assert result.error.startswith(PREVIEW_REFUSAL), result.error
        mock_copy.assert_not_called()

    @pytest.mark.parametrize("key", ["/a.glb.previewFile.png", "/m.glb.previewFile.png.previewFile.webp"])
    def test_accepted_previews_are_copied(self, key):
        result, mock_copy = _complete(key)
        assert result.success is True, result.error
        mock_copy.assert_called_once()


def _complete_external(relativeKey):
    """The external (workflow output) completion's per-file errors; the call stops at the first S3 read."""
    from backend.backend.models.assetsV3 import CompleteExternalUploadRequestModel
    request = CompleteExternalUploadRequestModel.construct(
        assetId=completion.ASSET_ID, databaseId=completion.DATABASE_ID, uploadType="assetFile",
        workflowId=None, workflowExecutionId=None, changeUserId=None, sourceBucket=None,
        files=[MagicMock(relativeKey=relativeKey, tempKey="temp/up-1/x")])
    uf = uploadFile
    with patch.object(uf, "get_default_bucket_details", return_value={
        "bucketId": "bucket-1", "bucketName": completion.BUCKET, "baseAssetsPrefix": ""}), \
            patch.object(uf, "external_upload_source", return_value={"bucketName": completion.BUCKET}), \
            patch.object(uf, "get_database_details", return_value=RESTRICTED_DATABASE), \
            patch.object(uf, "validateUnallowedFileExtensionAndContentType", return_value=True), \
            patch.object(uf, "FileCompletionResult", side_effect=lambda **kw: kw) as result, \
            patch.object(uf, "s3", MagicMock()) as mock_s3:
        mock_s3.head_object.side_effect = RuntimeError("stop after the per-file checks")
        try:
            uf._complete_claimed_external_upload(
                completion.UPLOAD_ID, request, {}, {}, completion._asset(), "alice@corp", {})
        except Exception:
            pass
    return [call.kwargs.get("error") or "" for call in result.call_args_list]


@pytest.mark.unit
class TestExternalCompletion:
    @pytest.mark.parametrize("key", NEWLY_REFUSED_BY_HANDLERS)
    def test_refused(self, key):
        errors = _complete_external(key)
        assert [e for e in errors if e.startswith(PREVIEW_REFUSAL)], errors

    @pytest.mark.parametrize("key", ["/scan.e57.previewFile.gif", "/m.glb.previewFile.png.previewFile.webp"])
    def test_pipeline_previews_pass_the_name_checks(self, key):
        assert not [e for e in _complete_external(key) if e.startswith(PREVIEW_REFUSAL)]


@pytest.mark.unit
class TestIngestAssetInitialize:
    @pytest.mark.parametrize("key", NEWLY_REFUSED_BY_HANDLERS)
    def test_refused_before_the_asset_is_created(self, key):
        # The blocklist passes every name, so only the preview rule can refuse one.
        with patch.object(ingestAsset, "validateUnallowedFileExtensionAndContentType", return_value=True), \
                pytest.raises(ingestAsset.VAMSGeneralErrorResponse) as err:
            ingestAsset.verify_files_can_initialize(RESTRICTED_DATABASE, [SimpleNamespace(relativeKey=key)])
        assert "Preview files must have" in str(err.value)

    @pytest.mark.parametrize("key", ACCEPTED)
    def test_accepted(self, key):
        with patch.object(ingestAsset, "validateUnallowedFileExtensionAndContentType", return_value=True):
            ingestAsset.verify_files_can_initialize(RESTRICTED_DATABASE, [SimpleNamespace(relativeKey=key)])
