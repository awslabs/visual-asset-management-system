# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset preview download names no file, so the `key` it may carry is ignored (#2210).

`downloadType: assetPreview` serves the preview the asset record stores (`previewLocation`). An older
web client sends that stored key as `key`; for an asset whose id holds two dots in a row (`..model`,
`a..b`, which an earlier release could create) the key validator refused it, so the asset page showed a
raw validation error instead of the preview. The model drops the key unread for a preview, the handler
signs and audits the stored preview, and a file download keeps every check: a full key with a `..` segment is
still refused when `..` is a whole segment, and the file's path in the asset is accepted.

Each test loads its own copy of the download handler by path, against the module copies the root
conftest gives that test (its resourceNames among them), with the handler's stand-in imports set through
`monkeypatch`, so nothing the load changes outlives the test.
"""

import importlib.util
import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

_DOWNLOAD_ASSET_PATH = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "assets", "downloadAsset.py"))

DB = "db1"
DOTTED_ASSET = "..model"
STORED_PREVIEW = f"previews/{DOTTED_ASSET}/preview.png"
SIGNED_URL = "https://signed.example/preview.png"


@pytest.fixture
def model():
    from models.assetsV3 import DownloadAssetRequestModel
    return DownloadAssetRequestModel


@pytest.fixture
def handler(monkeypatch):
    """A fresh downloadAsset module for this test, wired to an authorized caller and a distributable
    `..model` asset whose stored preview is STORED_PREVIEW."""
    for name, value in (("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-buckets-table"),
                        ("ASSET_STORAGE_TABLE_NAME", "test-asset-table"),
                        ("PRESIGNED_URL_TIMEOUT_SECONDS", "86400"),
                        ("AWS_REGION", "us-east-1")):
        monkeypatch.setenv(name, value)

    # The mock handlers packages do not provide what downloadAsset imports from these modules
    versions = types.ModuleType("handlers.assets.assetVersions")
    versions.resolve_file_version_from_asset_version = MagicMock(return_value=None)
    versions.resolve_asset_version_id_from_alias = MagicMock(return_value=None)
    authz = types.ModuleType("handlers.authz")
    authz.CasbinEnforcer = MagicMock()
    auth = types.ModuleType("handlers.auth")
    auth.request_to_claims = MagicMock()
    for module in (versions, authz, auth):
        monkeypatch.setitem(sys.modules, module.__name__, module)

    with patch("boto3.client", return_value=MagicMock()), patch("boto3.resource", return_value=MagicMock()):
        spec = importlib.util.spec_from_file_location("downloadAsset_preview_key_under_test", _DOWNLOAD_ASSET_PATH)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)

    m.request_to_claims = MagicMock(return_value={"tokens": ["test-user"], "roles": [], "mfaEnabled": False})
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    enforcer.return_value.enforce.return_value = True
    m.CasbinEnforcer = enforcer
    m.get_asset_details = MagicMock(return_value={
        "databaseId": DB, "assetId": DOTTED_ASSET, "isDistributable": True, "bucketId": "bucket-1",
        "assetLocation": {"Key": f"{DOTTED_ASSET}/"}, "previewLocation": {"Key": STORED_PREVIEW},
    })
    m.get_default_bucket_details = MagicMock(return_value={
        "bucketId": "bucket-1", "bucketName": "test-bucket", "baseAssetsPrefix": "",
    })
    m.check_quarantine_block = MagicMock()
    m.validateUnallowedFileExtensionAndContentType = MagicMock(return_value=True)
    m.validateS3AssetExtensionsAndContentType = MagicMock(return_value=True)
    m.log_file_download = MagicMock()
    m.log_file_download_bulk = MagicMock()
    m.s3 = MagicMock()
    m.s3.head_object.return_value = {"ContentType": "image/png", "ContentLength": 10}
    m.s3.generate_presigned_url.return_value = SIGNED_URL
    return m


def _event(body):
    return {
        "path": f"/database/{DB}/assets/{DOTTED_ASSET}/download",
        "httpMethod": "POST",
        "requestContext": {"identity": {"sourceIp": "10.0.0.1"}},
        "pathParameters": {"databaseId": DB, "assetId": DOTTED_ASSET},
        "queryStringParameters": None,
        "headers": {},
        "body": json.dumps(body),
    }


def _signed_key(m):
    return m.s3.generate_presigned_url.call_args.kwargs["Params"]["Key"]


@pytest.mark.unit
class TestTheModelDropsAPreviewKey:

    @pytest.mark.parametrize("key", [
        STORED_PREVIEW, "a..b/preview.png", "../etc/passwd", "x" * 5000, "",
    ], ids=["stored-dotted", "dotted-mid", "traversal", "over-long", "empty"])
    def test_an_asset_preview_key_is_dropped_unread(self, model, key):
        assert model(downloadType="assetPreview", key=key).key is None

    def test_an_asset_preview_without_a_key_still_parses(self, model):
        assert model(downloadType="assetPreview").key is None

    def test_a_file_key_with_two_dots_inside_a_name_is_accepted(self, model):
        key = f"{DOTTED_ASSET}/scene.glb"
        assert model(downloadType="assetFile", key=key).key == key

    def test_a_file_key_with_a_dot_dot_segment_is_still_refused(self, model):
        with pytest.raises(ValidationError) as raised:
            model(downloadType="assetFile", key="asset1/../scene.glb")
        assert "key is invalid. Cannot contain a '..' path segment." in str(raised.value)

    def test_the_path_in_the_asset_of_a_file_is_accepted(self, model):
        assert model(downloadType="assetFile", key="/scene.glb").key == "/scene.glb"

    def test_bulk_file_keys_with_two_dots_inside_a_name_are_accepted(self, model):
        keys = [f"{DOTTED_ASSET}/scene.glb"]
        assert [k["key"] for k in model(downloadType="assetFile", keys=keys).keys] == keys

    def test_bulk_file_keys_with_a_dot_dot_segment_are_still_refused(self, model):
        with pytest.raises(ValidationError) as raised:
            model(downloadType="assetFile", keys=["asset1/../scene.glb"])
        assert "keys is invalid. Cannot contain a '..' path segment." in str(raised.value)

    def test_version_parameters_are_still_refused_for_an_asset_preview(self, model):
        with pytest.raises(ValidationError):
            model(downloadType="assetPreview", key=STORED_PREVIEW, versionId="v1")


@pytest.mark.unit
class TestTheDownloadRoute:

    def test_an_asset_preview_request_with_the_stored_dotted_key_is_served(self, handler):
        response = handler.lambda_handler(_event({"downloadType": "assetPreview", "key": STORED_PREVIEW}),
                                          MagicMock())
        assert response["statusCode"] == 200, response
        body = json.loads(response["body"])
        assert (body["downloadUrl"], body["downloadType"]) == (SIGNED_URL, "assetPreview")
        assert _signed_key(handler) == STORED_PREVIEW

    def test_an_asset_preview_signs_the_stored_preview_whatever_key_is_sent(self, handler):
        response = handler.lambda_handler(
            _event({"downloadType": "assetPreview", "key": f"{DOTTED_ASSET}/scene.glb"}), MagicMock())
        assert response["statusCode"] == 200, response
        assert _signed_key(handler) == STORED_PREVIEW

    def test_an_asset_preview_download_audits_the_stored_preview(self, handler):
        handler.lambda_handler(_event({"downloadType": "assetPreview", "key": "anything"}), MagicMock())
        handler.log_file_download.assert_called_once()
        assert handler.log_file_download.call_args.args[3] == STORED_PREVIEW

    def test_a_file_download_by_a_key_with_a_dot_dot_segment_is_still_refused(self, handler):
        response = handler.lambda_handler(
            _event({"downloadType": "assetFile", "key": f"{DOTTED_ASSET}/../scene.glb"}), MagicMock())
        assert response["statusCode"] == 400, response
        assert "Cannot contain a '..' path segment." in json.loads(response["body"])["message"]
        handler.s3.generate_presigned_url.assert_not_called()

    def test_a_bulk_download_by_keys_with_a_dot_dot_segment_is_still_refused(self, handler):
        response = handler.lambda_handler(
            _event({"downloadType": "assetFile", "keys": [f"{DOTTED_ASSET}/../scene.glb"]}), MagicMock())
        assert response["statusCode"] == 400, response
        handler.s3.generate_presigned_url.assert_not_called()

    def test_a_file_download_by_its_path_in_the_asset_is_served(self, handler):
        response = handler.lambda_handler(_event({"downloadType": "assetFile", "key": "/scene.glb"}), MagicMock())
        assert response["statusCode"] == 200, response
        assert _signed_key(handler) == f"{DOTTED_ASSET}/scene.glb"
        assert handler.log_file_download.call_args.args[3] == "/scene.glb"
