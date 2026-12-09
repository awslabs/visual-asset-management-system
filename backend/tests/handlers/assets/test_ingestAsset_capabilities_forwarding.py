# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset ingest forwards `assetCapabilities` to createAsset only when the request set it, and hands a
capability refusal from createAsset to the caller with its code."""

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
from tests.handlers.assets.test_ingestAsset_upload_status_passthrough import _event as _ingest_event  # noqa: E402

BASE = {"databaseId": "db-one", "assetId": "asset-1", "assetName": "n", "description": "desc",
        "isDistributable": True}


def _initialize_model(**extra):
    return ia.IngestAssetInitializeRequestModel(
        **BASE, files=[{"relativeKey": "asset-1/a.glb", "file_size": 1}], **extra)


def _complete_model(**extra):
    return ia.IngestAssetCompleteRequestModel(
        **BASE, uploadId="u1", files=[{"relativeKey": "asset-1/a.glb", "uploadIdS3": "s",
                                       "parts": [{"PartNumber": 1, "ETag": "e"}]}], **extra)


@pytest.fixture
def invoked(monkeypatch):
    """Runs both stages up to the createAsset invoke; records the payload and answers per `answer`."""
    state = MagicMock()
    state.payloads = []
    state.answer = {"statusCode": 200, "body": "{}"}

    class _Stop(Exception):
        pass

    def invoke_lambda(function_name, payload, invocation_type="RequestResponse"):
        if function_name == ia.create_asset_lambda:
            state.payloads.append(payload)
            if state.answer["statusCode"] == 200:
                raise _Stop()
            return state.answer
        raise _Stop()

    monkeypatch.setattr(ia, "verify_database_exists", lambda database_id: {"databaseId": database_id})
    monkeypatch.setattr(ia, "verify_asset_exists", lambda database_id, asset_id: False)
    monkeypatch.setattr(ia, "verify_files_can_initialize", lambda database, files: None)
    monkeypatch.setattr(ia, "verify_upload_can_complete", lambda event, model: None)
    monkeypatch.setattr(ia, "invoke_lambda", invoke_lambda)
    state.stop = _Stop
    return state


def _run(state, stage, model):
    try:
        if stage == "initialize":
            ia.initialize_ingest(model, {"tokens": ["u1"]}, {"jwt": {}})
        else:
            ia.complete_ingest(model, {"tokens": ["u1"]}, {"jwt": {}}, {"requestContext": {}})
    except state.stop:
        pass


@pytest.mark.unit
@pytest.mark.parametrize("stage,make", [("initialize", _initialize_model), ("complete", _complete_model)])
class TestForwarding:
    def test_an_omitted_field_is_not_forwarded(self, invoked, stage, make):
        _run(invoked, stage, make())
        assert "assetCapabilities" not in invoked.payloads[0]["body"]

    def test_a_list_is_forwarded_and_so_is_an_empty_list(self, invoked, stage, make):
        _run(invoked, stage, make(assetCapabilities=["abc"]))
        assert invoked.payloads[0]["body"]["assetCapabilities"] == ["abc"]
        _run(invoked, stage, make(assetCapabilities=[]))
        assert invoked.payloads[1]["body"]["assetCapabilities"] == []

    def test_the_end_users_authorizer_is_forwarded_with_no_cross_call_marker(self, invoked, stage, make):
        _run(invoked, stage, make(assetCapabilities=["abc"]))
        payload = invoked.payloads[0]
        assert payload["requestContext"]["authorizer"] == {"jwt": {}}
        assert "lambdaCrossCall" not in payload

    def test_a_capability_refusal_keeps_its_code(self, invoked, stage, make):
        invoked.answer = {"statusCode": 400, "body": json.dumps(
            {"message": "A requested capability is not available in this deployment.",
             "code": "CAPABILITY_NOT_AVAILABLE"})}
        with pytest.raises(ia.CapabilityNotAvailableError) as caught:
            _run(invoked, stage, make(assetCapabilities=["abc"]))
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"

    def test_another_refusal_is_still_the_general_error(self, invoked, stage, make):
        invoked.answer = {"statusCode": 400, "body": json.dumps({"message": "Database does not exist"})}
        with pytest.raises(ia.VAMSGeneralErrorResponse):
            _run(invoked, stage, make())


@pytest.mark.unit
def test_the_handler_answers_a_forwarded_refusal_as_a_400_with_the_code(monkeypatch):
    enforcer = MagicMock()
    enforcer.return_value.enforce.return_value = True
    enforcer.return_value.enforceAPI.return_value = True
    monkeypatch.setattr(ia, "request_to_claims", lambda event: {"tokens": ["u1"], "roles": []})
    monkeypatch.setattr(ia, "CasbinEnforcer", enforcer)
    monkeypatch.setattr(ia, "log_action", MagicMock())
    monkeypatch.setattr(ia, "initialize_ingest", MagicMock(side_effect=ia.CapabilityNotAvailableError(
        None, "CAPABILITY_NOT_ALLOWED_IN_DATABASE", "Capability abc is not allowed in this database.")))
    response = ia.lambda_handler(_ingest_event(False), None)
    assert response["statusCode"] == 400
    assert json.loads(response["body"]) == {
        "message": "Capability abc is not allowed in this database.", "code": "CAPABILITY_NOT_ALLOWED_IN_DATABASE"}
