# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A capability whose governing route the caller may not use is refused by asset ingest as the same 403 every
other route answers, and the denial is audited with the ingest request.

Before, the forwarded createAsset call refused it and ingest wrapped that as a 400 "Error creating asset", and
the internal call left no authorization denial record. The ingest handler now probes the governing routes itself,
with its own event, before it creates anything.
"""

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("CREATE_ASSET_LAMBDA_FUNCTION_NAME", "test-create-asset")
os.environ.setdefault("FILE_UPLOAD_LAMBDA_FUNCTION_NAME", "test-file-upload")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import ingestAsset as ia  # noqa: E402
from tests.assetCapabilityProbes import ALPHA, ALPHA_ROUTE, BETA, install  # noqa: E402

DB, ASSET = "db-one", "asset-1"


def _event(complete):
    body = {"databaseId": DB, "assetId": ASSET, "assetName": "n", "description": "desc", "isDistributable": True,
            "assetCapabilities": [ALPHA]}
    if complete:
        body.update(uploadId="u1", files=[{"relativeKey": f"{ASSET}/a.glb", "uploadIdS3": "s",
                                           "parts": [{"PartNumber": 1, "ETag": "e"}]}])
    else:
        body["files"] = [{"relativeKey": f"{ASSET}/a.glb", "file_size": 1}]
    return {"requestContext": {"http": {"method": "POST", "path": "/ingest-asset"},
                               "authorizer": {"jwt": {}}, "requestId": "req-1"},
            "body": json.dumps(body)}


class _Enforcer:
    probes = []
    denied = set()

    def __init__(self, claims):
        pass

    def enforce(self, obj, action):
        return True

    def enforceAPI(self, event):
        return True

    def enforceAPIPath(self, path, method, audit_event=None):
        _Enforcer.probes.append((method, path, audit_event))
        return path not in _Enforcer.denied


@pytest.fixture
def handler(monkeypatch):
    install(monkeypatch, namespace=ia.denied_governing_route.__globals__)
    _Enforcer.probes = []
    _Enforcer.denied = set()
    monkeypatch.setattr(ia, "request_to_claims", lambda event: {"tokens": ["u1"], "roles": []})
    monkeypatch.setattr(ia, "CasbinEnforcer", _Enforcer)
    monkeypatch.setattr(ia, "log_action", MagicMock())
    monkeypatch.setattr(ia, "verify_asset_exists", MagicMock(return_value=False))
    done = MagicMock(dict=lambda: {}, files=[], fileResults=[])
    monkeypatch.setattr(ia, "initialize_ingest", MagicMock(return_value=done))
    monkeypatch.setattr(ia, "complete_ingest", MagicMock(return_value=done))
    return ia


@pytest.mark.unit
@pytest.mark.parametrize("complete", [False, True], ids=["initialize", "complete"])
class TestGoverningRouteDenial:
    def test_a_denied_probe_is_the_standard_403_and_creates_nothing(self, handler, complete):
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        response = handler.lambda_handler(_event(complete), None)
        assert response["statusCode"] == 403
        assert json.loads(response["body"]) == {"message": "Not Authorized"}
        handler.initialize_ingest.assert_not_called()
        handler.complete_ingest.assert_not_called()

    def test_the_denial_is_audited_with_the_ingest_event(self, handler, complete):
        event = _event(complete)
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        handler.lambda_handler(event, None)
        assert _Enforcer.probes == [("POST", ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET), event)]

    def test_an_allowed_probe_goes_on_to_the_ingest(self, handler, complete):
        response = handler.lambda_handler(_event(complete), None)
        assert response["statusCode"] == 200
        assert (handler.complete_ingest if complete else handler.initialize_ingest).called

    def test_an_existing_asset_ignores_the_field_and_is_not_probed(self, handler, complete):
        handler.verify_asset_exists.return_value = True
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        assert handler.lambda_handler(_event(complete), None)["statusCode"] == 200
        assert _Enforcer.probes == []

    def test_a_request_without_capabilities_is_not_probed(self, handler, complete):
        event = _event(complete)
        body = json.loads(event["body"])
        del body["assetCapabilities"]
        event["body"] = json.dumps(body)
        assert handler.lambda_handler(event, None)["statusCode"] == 200
        assert _Enforcer.probes == []
        handler.verify_asset_exists.assert_not_called()

    def test_an_id_without_a_governing_route_is_not_denied(self, handler, complete):
        event = _event(complete)
        body = json.loads(event["body"])
        body["assetCapabilities"] = [BETA]
        event["body"] = json.dumps(body)
        assert handler.lambda_handler(event, None)["statusCode"] == 200
        assert _Enforcer.probes == []
