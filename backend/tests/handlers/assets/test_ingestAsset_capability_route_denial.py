# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A capability whose governing route the caller may not use is refused by asset ingest as the same 403 every
other route answers, and the denial is audited with the ingest request.

createAsset probes the governing routes after it validates the list (so a caller without the route gets a 400 for
an unknown, retired, unavailable, not-allowed or ineligible id, never a 403) and before it writes. The forwarded
call carries the end user's authorizer and an internal-call marker, so createAsset's own probe writes the one
authorization denial record (user, route, crossCall, the ingest request id). Ingest answers the standard 403 and
does not probe again, so a refused ingest leaves exactly one record.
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


class _Lambda:
    """Stands in for the createAsset lambda: validates like createAsset, then probes, then 'writes'."""

    def __init__(self):
        self.calls = []
        self.status = 200
        self.body = {}
        self.payloads = []
        self.probe = False


@pytest.fixture
def handler(monkeypatch):
    install(monkeypatch, namespace=ia.denied_governing_route.__globals__)
    _Enforcer.probes = []
    _Enforcer.denied = set()
    monkeypatch.setattr(ia, "request_to_claims", lambda event: {"tokens": ["u1"], "roles": []})
    monkeypatch.setattr(ia, "CasbinEnforcer", _Enforcer)
    monkeypatch.setattr(ia, "log_action", MagicMock())
    monkeypatch.setattr(ia, "verify_asset_exists", MagicMock(return_value=False))
    monkeypatch.setattr(ia, "verify_database_exists", MagicMock(return_value={}))
    monkeypatch.setattr(ia, "verify_files_can_initialize", MagicMock())
    monkeypatch.setattr(ia, "verify_upload_can_complete", MagicMock())
    state = _Lambda()

    def invoke(function_name, payload, invocation_type="RequestResponse"):
        state.calls.append(function_name)
        if function_name == ia.create_asset_lambda:
            state.payloads.append(payload)
            if state.probe:
                # createAsset's own probe, with the forwarded event as the audit event
                denied = ia.denied_governing_route(_Enforcer(None), [ALPHA], DB, ASSET, payload)
                state.status = 403 if denied is not None else 200
            return {"statusCode": state.status, "body": json.dumps(state.body)}
        return {"statusCode": 200, "body": json.dumps({"uploadId": "u1", "files": []})}

    monkeypatch.setattr(ia, "invoke_lambda", invoke)
    ia.lambda_state = state
    return ia


def _created(handler):
    return handler.create_asset_lambda in handler.lambda_state.calls


@pytest.mark.unit
@pytest.mark.parametrize("complete", [False, True], ids=["initialize", "complete"])
class TestGoverningRouteDenial:
    def test_a_denied_create_is_the_standard_403_and_goes_no_further(self, handler, complete):
        handler.lambda_state.status = 403
        handler.lambda_state.body = {"message": "Not Authorized"}
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        response = handler.lambda_handler(_event(complete), None)
        assert response["statusCode"] == 403
        assert json.loads(response["body"]) == {"message": "Not Authorized"}
        assert _created(handler)
        assert handler.file_upload_lambda not in handler.lambda_state.calls

    def test_a_refused_ingest_writes_exactly_one_denial_record(self, handler, complete):
        event = _event(complete)
        handler.lambda_state.probe = True
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        assert handler.lambda_handler(event, None)["statusCode"] == 403
        audited = [probe for probe in _Enforcer.probes if probe[2] is not None]
        assert len(audited) == 1
        method, path, audit_event = audited[0]
        assert (method, path) == ("POST", ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET))
        # the record is made from the forwarded call: the end user's authorizer, marked internal
        assert audit_event is handler.lambda_state.payloads[0]
        assert audit_event["requestContext"]["authorizer"] == event["requestContext"]["authorizer"]
        assert handler.AUDIT_INTERNAL_CALL_KEY in audit_event


    def test_a_refused_id_is_a_400_and_is_not_probed_by_ingest(self, handler, complete):
        handler.lambda_state.status = 400
        handler.lambda_state.body = {"message": "A requested capability is not available in this deployment.",
                                     "code": "CAPABILITY_NOT_AVAILABLE"}
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        response = handler.lambda_handler(_event(complete), None)
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["code"] == "CAPABILITY_NOT_AVAILABLE"
        assert _Enforcer.probes == []

    def test_an_allowed_create_goes_on_to_the_upload(self, handler, complete):
        response = handler.lambda_handler(_event(complete), None)
        assert response["statusCode"] == 200
        assert _created(handler)
        assert handler.file_upload_lambda in handler.lambda_state.calls

    def test_an_existing_asset_ignores_the_field_and_is_not_created_or_probed(self, handler, complete):
        handler.verify_asset_exists.return_value = True
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId=ASSET)}
        assert handler.lambda_handler(_event(complete), None)["statusCode"] == 200
        assert not _created(handler)
        assert _Enforcer.probes == []

    def test_a_request_without_capabilities_is_not_probed(self, handler, complete):
        event = _event(complete)
        body = json.loads(event["body"])
        del body["assetCapabilities"]
        event["body"] = json.dumps(body)
        assert handler.lambda_handler(event, None)["statusCode"] == 200
        assert _Enforcer.probes == []
