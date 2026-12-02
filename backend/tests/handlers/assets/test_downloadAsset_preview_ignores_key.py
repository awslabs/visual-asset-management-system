# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset preview download names no file, so the `key` it may carry is ignored (#2210).

`downloadType: assetPreview` serves the preview the asset record stores (`previewLocation`). An older
web client sends that stored key as `key`; for an asset whose id holds two dots in a row (`..model`,
`a..b`, which an earlier release could create) the key validator refused it, so the asset page showed a
raw validation error instead of the preview. The model drops the key unread for a preview, the handler
signs and audits the stored preview, and a file download keeps every check: a full key with `..` is
still refused, and the file's path in the asset is accepted.
"""

import json
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from backend.tests.handlers.assets import test_downloadAsset_quarantine_guard as dl
from models.assetsV3 import DownloadAssetRequestModel

DOTTED_ASSET = "..model"
STORED_PREVIEW = f"previews/{DOTTED_ASSET}/preview.png"


def _event(body, asset_id=DOTTED_ASSET):
    event = dl._event("assetFile")
    event["path"] = f"/database/{dl._DB}/assets/{asset_id}/download"
    event["pathParameters"] = {"databaseId": dl._DB, "assetId": asset_id}
    event["body"] = json.dumps(body)
    return event


def _wired(asset_id=DOTTED_ASSET):
    m = dl._load()
    s3, enforcer = dl._wire(m)
    m.get_asset_details.return_value.update({
        "assetId": asset_id,
        "assetLocation": {"Key": f"{asset_id}/"},
        "previewLocation": {"Key": STORED_PREVIEW},
    })
    return m, s3


@pytest.mark.unit
class TestTheModelDropsAPreviewKey:

    @pytest.mark.parametrize("key", [
        STORED_PREVIEW, "a..b/preview.png", "../etc/passwd", "x" * 5000, "",
    ], ids=["stored-dotted", "dotted-mid", "traversal", "over-long", "empty"])
    def test_an_asset_preview_key_is_dropped_unread(self, key):
        model = DownloadAssetRequestModel(downloadType="assetPreview", key=key)
        assert model.key is None

    def test_an_asset_preview_without_a_key_still_parses(self):
        assert DownloadAssetRequestModel(downloadType="assetPreview").key is None

    def test_a_file_key_with_two_dots_is_still_refused(self):
        with pytest.raises(ValidationError) as raised:
            DownloadAssetRequestModel(downloadType="assetFile", key=f"{DOTTED_ASSET}/scene.glb")
        assert "key is invalid. Cannot contain '..'." in str(raised.value)

    def test_the_path_in_the_asset_of_a_file_is_accepted(self):
        assert DownloadAssetRequestModel(downloadType="assetFile", key="/scene.glb").key == "/scene.glb"

    def test_bulk_file_keys_with_two_dots_are_still_refused(self):
        with pytest.raises(ValidationError) as raised:
            DownloadAssetRequestModel(downloadType="assetFile", keys=[f"{DOTTED_ASSET}/scene.glb"])
        assert "keys is invalid. Cannot contain '..'." in str(raised.value)

    def test_version_parameters_are_still_refused_for_an_asset_preview(self):
        with pytest.raises(ValidationError):
            DownloadAssetRequestModel(downloadType="assetPreview", key=STORED_PREVIEW, versionId="v1")


@pytest.mark.unit
class TestTheDownloadRoute:

    def test_an_asset_preview_request_with_the_stored_dotted_key_is_served(self):
        m, s3 = _wired()
        response = m.lambda_handler(_event({"downloadType": "assetPreview", "key": STORED_PREVIEW}),
                                    MagicMock())
        assert response["statusCode"] == 200, response
        body = json.loads(response["body"])
        assert (body["downloadUrl"], body["downloadType"]) == (dl._SIGNED_URL, "assetPreview")
        assert s3.generate_presigned_url.call_args.kwargs["Params"]["Key"] == STORED_PREVIEW

    def test_an_asset_preview_signs_the_stored_preview_whatever_key_is_sent(self):
        m, s3 = _wired()
        response = m.lambda_handler(
            _event({"downloadType": "assetPreview", "key": f"{DOTTED_ASSET}/scene.glb"}), MagicMock())
        assert response["statusCode"] == 200, response
        assert s3.generate_presigned_url.call_args.kwargs["Params"]["Key"] == STORED_PREVIEW

    def test_an_asset_preview_download_audits_the_stored_preview(self):
        m, _s3 = _wired()
        m.lambda_handler(_event({"downloadType": "assetPreview", "key": "anything"}), MagicMock())
        m.log_file_download.assert_called_once()
        assert m.log_file_download.call_args.args[3] == STORED_PREVIEW

    def test_a_file_download_by_its_full_dotted_key_is_still_refused(self):
        m, s3 = _wired()
        response = m.lambda_handler(
            _event({"downloadType": "assetFile", "key": f"{DOTTED_ASSET}/scene.glb"}), MagicMock())
        assert response["statusCode"] == 400, response
        assert "Cannot contain '..'." in json.loads(response["body"])["message"]
        s3.generate_presigned_url.assert_not_called()

    def test_a_bulk_download_by_full_dotted_keys_is_still_refused(self):
        m, s3 = _wired()
        response = m.lambda_handler(
            _event({"downloadType": "assetFile", "keys": [f"{DOTTED_ASSET}/scene.glb"]}), MagicMock())
        assert response["statusCode"] == 400, response
        s3.generate_presigned_url.assert_not_called()

    def test_a_file_download_by_its_path_in_the_asset_is_served(self):
        m, s3 = _wired()
        response = m.lambda_handler(_event({"downloadType": "assetFile", "key": "/scene.glb"}), MagicMock())
        assert response["statusCode"] == 200, response
        assert s3.generate_presigned_url.call_args.kwargs["Params"]["Key"] == f"{DOTTED_ASSET}/scene.glb"
        assert m.log_file_download.call_args.args[3] == "/scene.glb"
