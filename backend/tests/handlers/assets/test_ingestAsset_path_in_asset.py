# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""POST /ingest-asset names each file to the upload step by its path in the asset (#2087).

The route's contract is unchanged: a caller's relativeKey starts with "{assetId}/". The upload step reads a key
without a leading "/" as a full key only when the asset's location holds it, so "{assetId}/x" named the file at
"{location}{assetId}/x" for an asset whose folder is not "{assetId}/" at the bucket root: under a base prefix
("team1/{assetId}/") or on the "{databaseId}/{assetId}" layout. The route now sends "/x" in both stages, which
the upload step resolves to "{location}x" on every layout, and gives the caller back its own keys in the
responses.
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("CREATE_ASSET_LAMBDA_FUNCTION_NAME", "test-create-asset")
os.environ.setdefault("FILE_UPLOAD_LAMBDA_FUNCTION_NAME", "test-file-upload")

from backend.backend.handlers.assets import ingestAsset as ia  # noqa: E402
from common.assetLocations import object_key_for_request  # noqa: E402

ASSET_ID = "asset-1"
KEYS = [f"{ASSET_ID}/a.glb", f"{ASSET_ID}/textures/b.png"]


def _event(complete):
    body = {"databaseId": "db-one", "assetId": ASSET_ID, "assetName": "Asset 1", "description": "an asset",
            "isDistributable": True, "tags": []}
    if complete:
        body["uploadId"] = "up-1"
        body["files"] = [{"relativeKey": key, "uploadIdS3": f"s3-up-{i}", "parts": [{"PartNumber": 1, "ETag": "e1"}]}
                         for i, key in enumerate(KEYS)]
    else:
        body["files"] = [{"relativeKey": key, "file_size": 1024} for key in KEYS]
    return {"requestContext": {"http": {"method": "POST", "path": "/ingest-asset"},
                               "authorizer": {"jwt": {"claims": {"sub": "u1"}}}},
            "pathParameters": None, "queryStringParameters": None,
            "headers": {"authorization": "Bearer test-token"}, "body": json.dumps(body)}


def _upload_step(payload):
    """The upload step's answer: it echoes the relativeKey of each file it was sent, as uploadFile does."""
    files = json.loads(json.dumps(payload["body"]["files"]))
    if "uploadId" in (payload.get("pathParameters") or {}):
        body = {"fileResults": [{"relativeKey": f["relativeKey"], "uploadIdS3": f["uploadIdS3"], "success": True}
                                for f in files], "overallSuccess": True}
    else:
        body = {"uploadId": "up-1", "files": [{"relativeKey": f["relativeKey"], "uploadIdS3": f"s3-up-{i}",
                                               "numParts": 1, "partUploadUrls": []}
                                              for i, f in enumerate(files)]}
    return {"statusCode": 200, "body": json.dumps(body)}


def _run(complete):
    sent = []

    def invoke_lambda(function_name, payload, invocation_type="RequestResponse"):
        sent.append(payload)
        return _upload_step(payload)

    enforcer = MagicMock()
    enforcer.return_value.enforce.return_value = True
    enforcer.return_value.enforceAPI.return_value = True
    with patch.object(ia, "request_to_claims", return_value={"tokens": ["u1"], "roles": []}), \
            patch.object(ia, "CasbinEnforcer", enforcer), \
            patch.object(ia, "verify_database_exists", return_value={}), \
            patch.object(ia, "verify_asset_exists", return_value=True), \
            patch.object(ia, "invoke_lambda", side_effect=invoke_lambda):
        response = ia.lambda_handler(_event(complete), None)
    assert response["statusCode"] == 200, response
    [payload] = sent
    return [f["relativeKey"] for f in payload["body"]["files"]], json.loads(response["body"])


@pytest.mark.unit
@pytest.mark.parametrize("complete", [False, True], ids=["initialize", "complete"])
class TestTheUploadStepGetsThePathInTheAsset:
    def test_each_file_is_sent_by_its_path_in_the_asset(self, complete):
        sent, _ = _run(complete)
        assert sent == ["/a.glb", "/textures/b.png"]

    @pytest.mark.parametrize("location", ["asset-1/", "team1/asset-1/", "db-one/asset-1/", "team1/db-one/asset-1/"],
                             ids=["root-assetId", "base-prefix", "databaseId-layout", "prefix-and-databaseId"])
    def test_the_upload_step_stores_each_file_in_the_assets_folder(self, complete, location):
        sent, _ = _run(complete)
        assert [object_key_for_request(location, key) for key in sent] == [
            f"{location}a.glb", f"{location}textures/b.png"]

    def test_the_caller_gets_its_own_keys_back(self, complete):
        _, body = _run(complete)
        rows = body["fileResults"] if complete else body["files"]
        assert [row["relativeKey"] for row in rows] == KEYS


@pytest.mark.unit
class TestThePathOfAKey:
    @pytest.mark.parametrize("key, path", [
        ("asset-1/a.glb", "/a.glb"),
        ("asset-1/deep/er/a.glb", "/deep/er/a.glb"),
        ("asset-1//a.glb", "//a.glb"),
    ])
    def test_a_key_of_the_asset_becomes_its_path_in_the_asset(self, key, path):
        assert ia.path_in_asset_of_ingest_key("asset-1", key) == path

    @pytest.mark.parametrize("key", ["/a.glb", "asset-10/a.glb", "other/a.glb"])
    def test_any_other_key_is_kept(self, key):
        # The request model refuses these on initialize; a completion sends the key initialization recorded.
        assert ia.path_in_asset_of_ingest_key("asset-1", key) == key
