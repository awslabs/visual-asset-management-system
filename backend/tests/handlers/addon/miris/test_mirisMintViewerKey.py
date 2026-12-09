# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""POST /addon/miris/viewer-key: a key is returned only after both authorization tiers and the
binding check pass, for the Miris asset recorded on the file. Each key is minted for that asset
and recorded. No key material reaches a log, audit entry, row or error."""

import importlib
import json
import logging
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.miris import mintViewerKey, mirisIntegration
from backend.tests.quarantineRefusalBody import assert_is_the_quarantine_refusal

from .conftest import (
    ASSET_ID,
    DATABASE_ID,
    OTHER_UUID,
    STORED_UUID,
    FakeLambdaContext,
    asset_table as _asset_table,
    claims_after_normalizing,
    enforcer as _enforcer,
    metadata_table as _metadata_table,
    rest_event,
)

pytestmark = pytest.mark.unit

USER_ID = "alice@example.com"
KEY_ID = "3f2b8c1e-9a4d-4e7f-8b6a-1c2d3e4f5a6b"
VIEWER_KEY_MATERIAL = "minted-viewer-key-material-do-not-log"
MIRIS_ERROR_BODY = "miris-error-body-must-not-surface"
ROUTE_PATH = "/addon/miris/viewer-key"
FIXED_NOW = datetime(2026, 10, 15, 18, 49, 28, 734000, tzinfo=timezone.utc)
FIXED_EPOCH_SECONDS = 1792090168.5
ASSET_TAG = f"vams-asset-{ASSET_ID}"
DATABASE_TAG = f"vams-database-{DATABASE_ID}"

_AS_USER = claims_after_normalizing({"tokens": [USER_ID], "roles": []})
_AS_NOBODY = claims_after_normalizing({"tokens": [], "roles": []})


def _event(file_path="/scene.usd", method="POST", path=ROUTE_PATH, body=None, raw_body=None,
           database_id=DATABASE_ID, asset_id=ASSET_ID):
    if raw_body is None:
        payload = {"databaseId": database_id, "assetId": asset_id, "filePath": file_path}
        payload = {k: v for k, v in payload.items() if v is not None}
        payload.update(body or {})
        raw_body = json.dumps(payload)
    return rest_event(method, path, body=raw_body)


def _streamed(uuid=STORED_UUID):
    return _metadata_table({f"{DATABASE_ID}:{ASSET_ID}:/scene.usd": {"miris_asset_uuid": uuid}})


def _asset_read(tags=("vams", ASSET_TAG, DATABASE_TAG)):
    return (200, {"id": STORED_UUID, "state": "streamable", "tags": list(tags)})


BOUND = _asset_read()
CREATED = (200, {"id": KEY_ID, "key": VIEWER_KEY_MATERIAL, "expires_at": "2026-10-15T19:04:28Z"})


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW if tz is not None else FIXED_NOW.replace(tzinfo=None)


_UNSET = object()
ASSET_BUCKET = "vams-asset-bucket"


class FakeFileS3:
    """Answers head_object for the file check: `outcome` is a HeadObject response dict, or an error
    code (a str) raised as a ClientError. Records each call."""

    def __init__(self, outcome=None):
        self.outcome = {"ContentType": "model/vnd.usd"} if outcome is None else outcome
        self.head_calls = []

    def head_object(self, **kwargs):
        self.head_calls.append(kwargs)
        if isinstance(self.outcome, str):
            raise ClientError({"Error": {"Code": self.outcome, "Message": "x"}}, "HeadObject")
        return self.outcome


def _buckets_table(registered=True):
    table = MagicMock()
    item = {"bucketId": "bucket-1", "bucketName": ASSET_BUCKET, "bucketRegion": "us-east-1"}
    table.query.return_value = {"Items": [item] if registered else []}
    return table


def _invoke(event, miris_api, metadata_table=None, asset_table=None, key_table=_UNSET,
            enforcer=None, audit=None, ttl_minutes="15", context=None, claims=_AS_USER,
            file_s3=None, buckets_table=None):
    with patch.object(mintViewerKey, "asset_file_metadata_table", metadata_table or _streamed()), \
         patch.object(mintViewerKey, "asset_table", asset_table or _asset_table()), \
         patch.object(mintViewerKey, "s3", file_s3 or FakeFileS3()), \
         patch.object(mintViewerKey, "buckets_table", buckets_table or _buckets_table()), \
         patch.object(mintViewerKey, "miris_viewer_key_table", MagicMock() if key_table is _UNSET else key_table), \
         patch.object(mintViewerKey, "CasbinEnforcer", return_value=enforcer or _enforcer()), \
         patch.object(mintViewerKey, "request_to_claims", side_effect=claims), \
         patch.object(mintViewerKey, "log_auth_other", audit or MagicMock()), \
         patch.object(mintViewerKey, "viewer_key_ttl_minutes_setting", ttl_minutes), \
         patch.object(mintViewerKey, "datetime", _FixedDatetime), \
         patch.object(mintViewerKey.time, "time", return_value=FIXED_EPOCH_SECONDS):
        response = mintViewerKey.lambda_handler(event, context or FakeLambdaContext())
    return response, json.loads(response["body"])


def _methods(miris_api, method):
    return [c for c in miris_api.calls if c["method"] == method]


def _no_store(response):
    return "no-store" in [d.strip() for d in response["headers"]["Cache-Control"].split(",")]


class TestMint:
    def test_mints_records_and_audits_one_key_scoped_to_the_files_asset(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])
        key_table, audit, event = MagicMock(), MagicMock(), _event()

        response, body = _invoke(event, miris_api, key_table=key_table, audit=audit)

        assert response["statusCode"] == 200
        assert _no_store(response)
        assert body == {"filePath": "/scene.usd", "mirisAssetUuid": STORED_UUID,
                        "viewerKey": VIEWER_KEY_MATERIAL, "expiresAt": "2026-10-15T19:04:28Z"}
        read, create = miris_api.calls
        assert (read["method"], read["url"]) == ("GET", f"{miris_api.base_url}/v1/asset/{STORED_UUID}")
        assert read["headers"]["Miris-API-Key"] == miris_api.integration_key
        assert create["json"] == {
            "name": f"vams:{DATABASE_ID}:{ASSET_ID}:1792090168500",
            "tags": [],
            "asset_ids": [STORED_UUID],
            "expires_at": "2026-10-15T19:04:28Z",
        }

        put = key_table.put_item.call_args.kwargs
        expiry_epoch = int(datetime(2026, 10, 15, 19, 4, 28, tzinfo=timezone.utc).timestamp())
        assert put["Item"] == {
            "mirisViewerKeyId": KEY_ID, "databaseId": DATABASE_ID, "assetId": ASSET_ID,
            "filePath": "/scene.usd", "userId": USER_ID, "mirisAssetUuid": STORED_UUID,
            "createdAt": "2026-10-15T18:49:28Z", "expiresAt": "2026-10-15T19:04:28Z",
            "ttl": expiry_epoch + 3600,
        }
        assert "attribute_not_exists" in put["ConditionExpression"]

        audit_event, secondary_type, data = audit.call_args.args
        assert audit_event is event
        assert secondary_type == "mirisViewerKeyMint"
        assert data == {"userId": USER_ID, "databaseId": DATABASE_ID, "assetId": ASSET_ID,
                        "filePath": "/scene.usd", "mirisAssetUuid": STORED_UUID,
                        "mirisViewerKeyId": KEY_ID, "expiresAt": "2026-10-15T19:04:28Z"}
        assert VIEWER_KEY_MATERIAL not in json.dumps([put, audit.call_args.args[1:]])

    @pytest.mark.parametrize("ttl_minutes, expires_at", [("1", "2026-10-15T18:50:28Z"), ("60", "2026-10-15T19:49:28Z")])
    def test_the_expiry_follows_the_configured_ttl(self, miris_api, ttl_minutes, expires_at):
        miris_api.responses.extend([BOUND, CREATED])
        _, body = _invoke(_event(), miris_api, ttl_minutes=ttl_minutes)
        assert body["expiresAt"] == expires_at
        assert _methods(miris_api, "POST")[0]["json"]["expires_at"] == expires_at

    def test_a_client_supplied_uuid_is_ignored(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])
        _, body = _invoke(_event(body={"mirisAssetUuid": OTHER_UUID}), miris_api)
        assert body["mirisAssetUuid"] == STORED_UUID
        assert _methods(miris_api, "POST")[0]["json"]["asset_ids"] == [STORED_UUID]

    def test_a_long_asset_id_is_hashed_into_a_capped_name(self, miris_api):
        long_asset_id = "a" * 255
        table = _metadata_table({f"{DATABASE_ID}:{long_asset_id}:/scene.usd": {"miris_asset_uuid": STORED_UUID}})
        miris_api.responses.extend([(200, {"state": "x", "tags": [f"vams-asset-{long_asset_id}", DATABASE_TAG]}), CREATED])
        _invoke(_event(asset_id=long_asset_id), miris_api, metadata_table=table)

        name = _methods(miris_api, "POST")[0]["json"]["name"]
        assert len(name) <= mirisIntegration.MAX_VIEWER_KEY_NAME_LENGTH
        assert long_asset_id not in name
        assert name.startswith("vams:") and name.endswith(":1792090168500")
        assert mirisIntegration.viewer_key_name(DATABASE_ID, "a" * 256, 1) != (
            mirisIntegration.viewer_key_name(DATABASE_ID, "a" * 255 + "b", 1))


class TestNoKeyIsReturned:
    """On each refusal no key is returned, minted, recorded or audited."""

    @staticmethod
    def _assert_no_key(response, miris_api, key_table=None, audit=None):
        assert "viewerKey" not in json.loads(response["body"])
        assert VIEWER_KEY_MATERIAL not in response["body"]
        assert MIRIS_ERROR_BODY not in response["body"]
        assert _methods(miris_api, "POST") == []
        if key_table is not None:
            key_table.put_item.assert_not_called()
        if audit is not None:
            audit.assert_not_called()

    def test_tier1_denial_is_403_before_any_read(self, miris_api):
        asset_table, metadata_table = _asset_table(), _streamed()
        response, _ = _invoke(_event(), miris_api, asset_table=asset_table, metadata_table=metadata_table,
                              enforcer=_enforcer(api=False))
        assert response["statusCode"] == 403
        asset_table.get_item.assert_not_called()
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []

    def test_tier2_denial_is_403_before_any_metadata_read(self, miris_api):
        metadata_table, audit = _streamed(), MagicMock()
        response, _ = _invoke(_event(), miris_api, metadata_table=metadata_table,
                              enforcer=_enforcer(entity=False), audit=audit)
        assert response["statusCode"] == 403
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []
        self._assert_no_key(response, miris_api, audit=audit)

    def test_tier2_is_checked_as_a_read_of_the_asset(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])
        enforcer = _enforcer()
        _invoke(_event(), miris_api, enforcer=enforcer)
        asset_arg, action = enforcer.enforce.call_args.args
        assert action == "GET"
        assert (asset_arg["object__type"], asset_arg["databaseId"], asset_arg["assetId"]) == (
            "asset", DATABASE_ID, ASSET_ID)

    @pytest.mark.parametrize("metadata_table, status, state", [
        (_metadata_table(), 404, "notStreamed"),
        (_streamed(uuid="  "), 404, "notStreamed"),
        (_streamed(uuid="not-a-uuid"), 400, "invalidUuid"),
    ], ids=["no-stream", "blank-uuid", "invalid-uuid"])
    def test_a_file_without_a_usable_stream_returns_no_key(self, miris_api, metadata_table, status, state):
        response, body = _invoke(_event(), miris_api, metadata_table=metadata_table)
        assert (response["statusCode"], body["state"]) == (status, state)
        assert miris_api.calls == []

    @pytest.mark.parametrize("outcome", [
        _asset_read(tags=("vams", ASSET_TAG)),
        _asset_read(tags=("vams", ASSET_TAG, "vams-database-db-2")),
        404,
    ], ids=["database-tag-missing", "same-asset-id-other-database", "missing-miris-asset"])
    def test_an_unbound_asset_is_403_not_bound(self, miris_api, outcome):
        miris_api.responses.append(outcome)
        key_table, audit = MagicMock(), MagicMock()
        response, body = _invoke(_event(), miris_api, key_table=key_table, audit=audit)
        assert (response["statusCode"], body["state"]) == (403, "notBound")
        assert ASSET_TAG in body["message"] and DATABASE_TAG in body["message"]
        self._assert_no_key(response, miris_api, key_table, audit)

    @pytest.mark.parametrize("outcome", [
        (500, MIRIS_ERROR_BODY), (302, MIRIS_ERROR_BODY), (200, {"tags": [ASSET_TAG, DATABASE_TAG]}),
        requests.ConnectionError(MIRIS_ERROR_BODY),
    ], ids=["500", "redirect", "no-state", "transport"])
    def test_an_unreadable_binding_is_502(self, miris_api, outcome):
        miris_api.responses.append(outcome)
        key_table = MagicMock()
        response, _ = _invoke(_event(), miris_api, key_table=key_table)
        assert response["statusCode"] == 502
        assert len(miris_api.calls) == 1
        self._assert_no_key(response, miris_api, key_table)

    def test_too_little_time_left_is_504_without_a_miris_call(self, miris_api):
        key_table = MagicMock()
        response, _ = _invoke(_event(), miris_api, key_table=key_table,
                              context=FakeLambdaContext(remaining_ms=2000))
        assert response["statusCode"] == 504
        assert miris_api.calls == []
        self._assert_no_key(response, miris_api, key_table)

    @pytest.mark.parametrize("missing", ["MIRIS_API_KEY_SECRET_ARN", "MIRIS_API_BASE_URL"])
    def test_a_missing_integration_setting_is_503_before_any_read(self, miris_api, monkeypatch, missing):
        monkeypatch.setattr(mirisIntegration, missing, "")
        asset_table = _asset_table()
        response, _ = _invoke(_event(), miris_api, asset_table=asset_table)
        assert response["statusCode"] == 503
        asset_table.get_item.assert_not_called()
        assert miris_api.calls == []
        self._assert_no_key(response, miris_api)


class TestAuthorizationAndValidation:
    def test_no_caller_identity_is_403(self, miris_api):
        response, _ = _invoke(_event(), miris_api, claims=_AS_NOBODY)
        assert response["statusCode"] == 403
        assert miris_api.calls == []

    def test_a_missing_asset_is_400_without_a_miris_call(self, miris_api):
        response, body = _invoke(_event(), miris_api, asset_table=_asset_table(found=False))
        assert (response["statusCode"], body["message"]) == (400, "Asset not found")
        assert miris_api.calls == []

    def test_a_caller_who_may_not_read_gets_the_same_403_whether_or_not_the_asset_exists(
            self, miris_api):
        """Access is decided before existence, as the core download route decides it: the request's
        ids stand in for a missing record."""
        missing_enforcer, refused_enforcer = _enforcer(entity=False), _enforcer(entity=False)
        missing, missing_body = _invoke(_event(), miris_api, asset_table=_asset_table(found=False),
                                        enforcer=missing_enforcer)
        refused, refused_body = _invoke(_event(), miris_api, enforcer=refused_enforcer)

        assert (missing["statusCode"], missing_body) == (refused["statusCode"], refused_body)
        assert missing["statusCode"] == 403
        stand_in, action = missing_enforcer.enforce.call_args.args
        assert (stand_in, action) == (
            {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "object__type": "asset"}, "GET")
        assert miris_api.calls == []

    def test_a_caller_who_may_read_gets_the_asset_not_found_answer(self, miris_api):
        """[control] The same missing asset, for a caller the stand-in is allowed for."""
        response, body = _invoke(_event(), miris_api, asset_table=_asset_table(found=False),
                                 enforcer=_enforcer())
        assert (response["statusCode"], body["message"]) == (400, "Asset not found")

    @pytest.mark.parametrize("event", [
        _event(None),
        _event("/../secret.usd"),
        _event(raw_body="{not json"),
        _event(raw_body="[]"),
        _event(database_id="db 1"),
        _event(asset_id="../asset-2"),
        _event(method="GET"),
        _event(path="/addon/miris/asset-status"),
    ], ids=["missing-path", "traversal", "bad-json", "array", "bad-database", "asset-traversal",
            "other-method", "status-route"])
    def test_an_invalid_request_is_400_without_any_read(self, miris_api, event):
        asset_table = _asset_table()
        response, _ = _invoke(event, miris_api, asset_table=asset_table)
        assert response["statusCode"] == 400
        asset_table.get_item.assert_not_called()
        assert miris_api.calls == []

    def test_ids_in_path_parameters_are_not_read(self, miris_api):
        asset_table = _asset_table()
        event = _event(database_id=None, asset_id=None)
        event["pathParameters"] = {"databaseId": DATABASE_ID, "assetId": ASSET_ID}
        response, _ = _invoke(event, miris_api, asset_table=asset_table)
        assert response["statusCode"] == 400
        asset_table.get_item.assert_not_called()

    def test_a_request_received_long_ago_is_504_without_a_miris_call(self, miris_api):
        event = _event()
        event["requestContext"]["requestTimeEpoch"] = int((FIXED_EPOCH_SECONDS - 27) * 1000)
        response, _ = _invoke(event, miris_api)
        assert response["statusCode"] == 504
        assert miris_api.calls == []


def _compliance_table(state="quarantined", exception_granted=False):
    table = MagicMock()
    table.get_item.return_value = {"Item": {
        "databaseId": DATABASE_ID, "assetId": ASSET_ID, "complianceState": state,
        "exceptionGranted": exception_granted}}
    return table


@pytest.fixture
def quarantine_block():
    """The deployment's quarantine block switched on, with the compliance asset state table the
    handler's own guard reads (the module `check_quarantine_block` was bound from)."""
    guard = importlib.import_module(mintViewerKey.check_quarantine_block.__module__)
    table = _compliance_table()
    with patch.object(guard, "quarantine_blocks_download", True), \
         patch.object(guard, "compliance_asset_state_table", table):
        yield table


class TestAssetDistributionRule:
    """The rule the core file routes apply before serving content: the asset is distributable and,
    while the quarantine block is on, not quarantined. Checked after both authorization tiers and
    before the file's stream metadata or Miris is read."""

    def test_an_asset_that_is_not_distributable_returns_no_key(self, miris_api):
        metadata_table, key_table, audit = _streamed(), MagicMock(), MagicMock()
        response, body = _invoke(_event(), miris_api, asset_table=_asset_table(distributable=False),
                                 metadata_table=metadata_table, key_table=key_table, audit=audit)
        assert (response["statusCode"], body) == (400, {"message": "Asset not distributable"})
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []
        key_table.put_item.assert_not_called()
        audit.assert_not_called()

    def test_a_quarantined_asset_returns_the_quarantine_refusal(self, miris_api, quarantine_block):
        metadata_table, key_table = _streamed(), MagicMock()
        response, _ = _invoke(_event(), miris_api, metadata_table=metadata_table, key_table=key_table)
        assert_is_the_quarantine_refusal(response)
        quarantine_block.get_item.assert_called_once_with(
            Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID}, ConsistentRead=True)
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []
        key_table.put_item.assert_not_called()

    def test_a_granted_exception_returns_a_key(self, miris_api, quarantine_block):
        quarantine_block.get_item.return_value = _compliance_table(exception_granted=True).get_item.return_value
        miris_api.responses.extend([BOUND, CREATED])
        response, body = _invoke(_event(), miris_api)
        assert response["statusCode"] == 200
        assert body["viewerKey"]

    def test_a_denied_caller_gets_the_denial_before_the_quarantine_is_read(self, miris_api,
                                                                         quarantine_block):
        response, _ = _invoke(_event(), miris_api, enforcer=_enforcer(entity=False))
        assert response["statusCode"] == 403
        quarantine_block.get_item.assert_not_called()
        assert miris_api.calls == []

    def test_with_the_block_off_no_compliance_state_is_read(self, miris_api):
        guard = importlib.import_module(mintViewerKey.check_quarantine_block.__module__)
        table = _compliance_table()
        miris_api.responses.extend([BOUND, CREATED])
        with patch.object(guard, "quarantine_blocks_download", False), \
             patch.object(guard, "compliance_asset_state_table", table):
            response, _ = _invoke(_event(), miris_api)
        assert response["statusCode"] == 200
        table.get_item.assert_not_called()


class TestFileMustBeLive:
    """The core stream route's rule for a file's latest version: a key is returned only while the
    file's current object exists and is not archived, checked before its metadata or Miris is read.
    An archived file keeps its `miris_*` metadata, so the stream would otherwise still play."""

    def _refused(self, miris_api, file_s3, **kwargs):
        # Miris would bind and mint, so only the file check can refuse.
        miris_api.responses.extend([BOUND, CREATED])
        metadata_table, key_table, audit = _streamed(), MagicMock(), MagicMock()
        response, body = _invoke(_event(), miris_api, file_s3=file_s3, metadata_table=metadata_table,
                                 key_table=key_table, audit=audit, **kwargs)
        assert (response["statusCode"], body) == (404, {"message": "File not found", "state": "fileNotFound"})
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []
        key_table.put_item.assert_not_called()
        audit.assert_not_called()

    def test_a_live_file_is_headed_at_its_key_and_gets_a_key(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])
        file_s3 = FakeFileS3()
        response, body = _invoke(_event(), miris_api, file_s3=file_s3)
        assert response["statusCode"] == 200
        assert body["viewerKey"] == VIEWER_KEY_MATERIAL
        assert file_s3.head_calls == [{"Bucket": ASSET_BUCKET, "Key": f"{ASSET_ID}/scene.usd"}]

    def test_an_archived_file_gets_no_key(self, miris_api):
        # A file VAMS archived: its current version is a delete marker, which HeadObject answers 404.
        self._refused(miris_api, FakeFileS3("404"))

    @pytest.mark.parametrize("head", [
        {"Metadata": {"vams-status": "archived"}},
        {"Metadata": {"vams-status": "deleted"}},
        {"StorageClass": "GLACIER"},
        {"DeleteMarker": True},
    ])
    def test_an_object_read_as_archived_gets_no_key(self, miris_api, head):
        self._refused(miris_api, FakeFileS3(head))

    @pytest.mark.parametrize("code", ["NoSuchKey", "NotFound"])
    def test_a_file_that_does_not_exist_gets_no_key(self, miris_api, code):
        self._refused(miris_api, FakeFileS3(code))

    def test_a_key_over_the_s3_limit_gets_no_key_without_an_s3_call(self, miris_api):
        file_s3 = FakeFileS3()
        root_key = "r" * 1020 + "/"
        self._refused(miris_api, file_s3, asset_table=_asset_table(root_key=root_key))
        assert file_s3.head_calls == []

    def test_a_failed_check_is_500_and_never_read_as_live(self, miris_api):
        metadata_table, key_table = _streamed(), MagicMock()
        response, _ = _invoke(_event(), miris_api, file_s3=FakeFileS3("AccessDenied"),
                              metadata_table=metadata_table, key_table=key_table)
        assert response["statusCode"] == 500
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []
        key_table.put_item.assert_not_called()

    def test_an_unregistered_bucket_is_refused_without_an_s3_call(self, miris_api):
        file_s3 = FakeFileS3()
        response, body = _invoke(_event(), miris_api, file_s3=file_s3,
                                 buckets_table=_buckets_table(registered=False))
        assert (response["statusCode"], body) == (400, {"message": "Asset location not found"})
        assert file_s3.head_calls == []
        assert miris_api.calls == []

    @pytest.mark.parametrize("registration", [
        {"retired": True},
        {"source": "runtime", "status": "pending"},
        {"source": "runtime", "status": "disabled"},
    ])
    def test_a_disconnected_bucket_is_409_as_the_core_stream_route_answers(
            self, miris_api, registration):
        from common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE
        buckets_table = _buckets_table()
        buckets_table.query.return_value["Items"][0].update(registration)
        file_s3, metadata_table, key_table = FakeFileS3(), _streamed(), MagicMock()
        response, body = _invoke(_event(), miris_api, file_s3=file_s3, buckets_table=buckets_table,
                                 metadata_table=metadata_table, key_table=key_table)
        assert (response["statusCode"], body) == (409, {"message": BUCKET_NOT_CONNECTED_MESSAGE})
        assert file_s3.head_calls == []
        metadata_table.get_item.assert_not_called()
        assert miris_api.calls == []
        key_table.put_item.assert_not_called()

    def test_a_runtime_registration_that_is_active_still_gets_a_key(self, miris_api):
        # Control: the 409 is about the registration's state, not its source.
        miris_api.responses.extend([BOUND, CREATED])
        buckets_table = _buckets_table()
        buckets_table.query.return_value["Items"][0].update({"source": "runtime", "status": "active"})
        response, _ = _invoke(_event(), miris_api, buckets_table=buckets_table)
        assert response["statusCode"] == 200

    def test_a_denied_caller_gets_the_denial_before_the_file_is_checked(self, miris_api):
        file_s3 = FakeFileS3()
        response, _ = _invoke(_event(), miris_api, file_s3=file_s3, enforcer=_enforcer(entity=False))
        assert response["statusCode"] == 403
        assert file_s3.head_calls == []


class TestNotConfigured:
    def test_tier1_is_checked_before_the_configuration(self, miris_api, monkeypatch):
        monkeypatch.setattr(mirisIntegration, "MIRIS_API_KEY_SECRET_ARN", "")
        response, _ = _invoke(_event(), miris_api, enforcer=_enforcer(api=False))
        assert response["statusCode"] == 403

    @pytest.mark.parametrize("ttl_minutes", ["0", "61", "abc"])
    def test_a_bad_ttl_setting_is_500_without_a_miris_call(self, miris_api, ttl_minutes):
        response, _ = _invoke(_event(), miris_api, ttl_minutes=ttl_minutes)
        assert response["statusCode"] == 500
        assert miris_api.calls == []


@pytest.fixture
def clock(monkeypatch, miris_api):
    """A controllable `time.monotonic`; `per_request[method]` seconds pass during each request."""
    state = SimpleNamespace(now=1000.0, per_request={})
    monkeypatch.setattr(mirisIntegration.time, "monotonic", lambda: state.now)
    inner = mirisIntegration._get_session()

    def request(method, url, **kwargs):
        state.now += state.per_request.get(method, 0)
        return inner.request(method, url, **kwargs)

    monkeypatch.setattr(mirisIntegration, "_get_session", lambda: SimpleNamespace(request=request))
    return state


class TestMintFailures:
    @pytest.mark.parametrize("outcomes", [
        [(500, MIRIS_ERROR_BODY)],
        [(200, {"id": KEY_ID}), 204],
        [(200, MIRIS_ERROR_BODY)],
        [requests.ConnectionError(MIRIS_ERROR_BODY)],
    ], ids=["500", "no-key", "non-json", "transport"])
    def test_a_failed_create_is_502_without_the_miris_body(self, miris_api, outcomes):
        miris_api.responses.extend([BOUND] + outcomes)
        key_table, audit = MagicMock(), MagicMock()
        response, body = _invoke(_event(), miris_api, key_table=key_table, audit=audit)
        assert response["statusCode"] == 502
        assert MIRIS_ERROR_BODY not in response["body"]
        assert "viewerKey" not in body
        key_table.put_item.assert_not_called()
        audit.assert_not_called()

    @pytest.mark.parametrize("error, delete_outcome", [
        (ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "PutItem"), 204),
        (RuntimeError("boom"), (503, MIRIS_ERROR_BODY)),
    ], ids=["duplicate-id", "other-and-delete-fails"])
    def test_a_failed_table_put_deletes_the_minted_key_and_is_500(self, miris_api, error, delete_outcome):
        miris_api.responses.extend([BOUND, CREATED, delete_outcome])
        key_table, audit = MagicMock(), MagicMock()
        key_table.put_item.side_effect = error
        response, _ = _invoke(_event(), miris_api, key_table=key_table, audit=audit)

        assert response["statusCode"] == 500
        assert VIEWER_KEY_MATERIAL not in response["body"]
        assert [c["url"] for c in _methods(miris_api, "DELETE")] == [
            f"{miris_api.base_url}/v1/asset-viewer-key/{KEY_ID}"]
        audit.assert_not_called()

    def test_an_unexpected_failure_after_the_mint_is_500_and_logs_only_its_type(self, miris_api, log_recorder):
        miris_api.responses.extend([BOUND, CREATED])
        audit = MagicMock(side_effect=RuntimeError(f"boom {VIEWER_KEY_MATERIAL}"))
        response, _ = _invoke(_event(), miris_api, audit=audit)

        assert response["statusCode"] == 500
        assert VIEWER_KEY_MATERIAL not in response["body"]
        assert "RuntimeError" in log_recorder.text()
        assert "boom" not in log_recorder.text()
        assert not any(line.startswith("exception:") for line in log_recorder.lines)

    def test_a_deadline_reached_after_the_read_is_504_without_a_create(self, miris_api, clock):
        clock.per_request["GET"] = 100
        miris_api.responses.append(BOUND)
        response, _ = _invoke(_event(), miris_api)
        assert response["statusCode"] == 504
        assert _methods(miris_api, "POST") == []

    def test_each_call_fits_in_the_time_left(self, miris_api, clock):
        clock.per_request["GET"] = 3
        miris_api.responses.extend([BOUND, CREATED])
        response, _ = _invoke(_event(), miris_api, context=FakeLambdaContext(remaining_ms=14000))
        assert response["statusCode"] == 200
        # The deadline is 11 s out: the read may use all 11 s, the create the 8 s left after it.
        read, create = miris_api.calls
        assert sum(read["timeout"]) == pytest.approx(11)
        assert sum(create["timeout"]) == pytest.approx(8)

    @pytest.mark.parametrize("late_step", ["create-without-key", "put-fails"])
    def test_a_key_left_without_a_row_is_deleted_even_after_the_deadline(self, miris_api, clock, late_step):
        key_table = MagicMock()
        if late_step == "create-without-key":
            clock.per_request["POST"] = 100
            miris_api.responses.extend([BOUND, (200, {"id": KEY_ID}), 204])
        else:
            miris_api.responses.extend([BOUND, CREATED, 204])

            def put_after_the_deadline(**kwargs):
                clock.now += 100
                raise RuntimeError("boom")

            key_table.put_item.side_effect = put_after_the_deadline
        response, _ = _invoke(_event(), miris_api, key_table=key_table)

        assert response["statusCode"] in (500, 502)
        [delete] = _methods(miris_api, "DELETE")
        assert delete["url"] == f"{miris_api.base_url}/v1/asset-viewer-key/{KEY_ID}"
        assert sum(delete["timeout"]) <= mirisIntegration._CLEANUP_GRACE_SECONDS


def test_no_path_logs_a_key_or_a_secret(miris_api, log_recorder, caplog):
    caplog.set_level(logging.DEBUG)
    failing_table = MagicMock()
    failing_table.put_item.side_effect = RuntimeError(f"boom {VIEWER_KEY_MATERIAL}")
    failing_audit = MagicMock(side_effect=RuntimeError(f"boom {VIEWER_KEY_MATERIAL}"))
    miris_api.responses.extend([
        BOUND, CREATED,                                       # success
        BOUND, CREATED, (503, MIRIS_ERROR_BODY),              # put fails, cleanup delete fails
        BOUND, (500, MIRIS_ERROR_BODY),                       # create fails
        _asset_read(tags=("vams",)),                          # not bound
        BOUND, CREATED,                                       # the audit write fails
    ])
    statuses = [
        _invoke(_event(), miris_api)[0]["statusCode"],
        _invoke(_event(), miris_api, key_table=failing_table)[0]["statusCode"],
        _invoke(_event(), miris_api)[0]["statusCode"],
        _invoke(_event(), miris_api)[0]["statusCode"],
        _invoke(_event(), miris_api, audit=failing_audit)[0]["statusCode"],
    ]
    assert statuses == [200, 500, 502, 403, 500]

    # Control: the paths were logged, so an empty log is not what passes.
    text = log_recorder.text()
    assert KEY_ID in text and "HTTP 500" in text and "RuntimeError" in text
    for logged in (text, caplog.text):
        for secret in (VIEWER_KEY_MATERIAL, miris_api.integration_key, MIRIS_ERROR_BODY, "boom"):
            assert secret not in logged


def _load_handler_copy(monkeypatch):
    """A private copy of the handler module, imported with its own viewer key table name."""
    import importlib.util
    import types

    # The root conftest swaps these packages for bare stand-ins; the copy needs only these names.
    for module_name, attribute in (("handlers.auth", "request_to_claims"),
                                   ("handlers.authz", "CasbinEnforcer"),
                                   ("customLogging.auditLogging", "log_auth_other")):
        stand_in = types.ModuleType(module_name)
        setattr(stand_in, attribute, MagicMock())
        monkeypatch.setitem(sys.modules, module_name, stand_in)
    sys.modules["customLogging.auditLogging"].audited_handler = lambda handler: handler
    sys.modules["customLogging.auditLogging"].log_file_download_streamed = MagicMock()
    monkeypatch.setenv("MIRIS_VIEWER_KEY_STORAGE_TABLE_NAME", "probe-viewer-key-table")
    name = f"{mintViewerKey.__package__}._mint_viewer_key_load_probe"
    spec = importlib.util.spec_from_file_location(name, mintViewerKey.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_key_table_is_resolved_at_module_load(monkeypatch):
    module = _load_handler_copy(monkeypatch)
    assert module.miris_viewer_key_table_name == "probe-viewer-key-table"
    assert module.miris_viewer_key_table.name == "probe-viewer-key-table"


class TestCoreStreamControls:
    """The core stream route's blocklist and audit record, applied to the file whose content a key
    streams: a file the blocklist refuses gets no key and Miris is never called; a key that is
    returned is recorded as a streamed file download."""

    @staticmethod
    def _invoke_with_controls(miris_api, file_s3, file_path="/scene.usd", metadata_table=None,
                              key_table=None):
        from .conftest import real_blocklist_helper

        streamed = MagicMock()
        with patch.object(mintViewerKey, "validateUnallowedFileExtensionAndContentType",
                          real_blocklist_helper()), \
             patch.object(mintViewerKey, "log_file_download_streamed", streamed):
            response, body = _invoke(_event(file_path=file_path), miris_api, file_s3=file_s3,
                                     metadata_table=metadata_table,
                                     key_table=MagicMock() if key_table is None else key_table)
        return response, body, streamed

    def test_a_file_with_a_blocked_content_type_gets_no_key_and_miris_is_not_called(self, miris_api):
        key_table = MagicMock()
        response, body, streamed = self._invoke_with_controls(
            miris_api, FakeFileS3({"ContentType": "application/x-msdownload"}), key_table=key_table)

        assert (response["statusCode"], body) == (
            400, {"message": "Unallowed file extension or content type in asset file"})
        assert miris_api.calls == []
        key_table.put_item.assert_not_called()
        streamed.assert_not_called()

    def test_a_file_with_a_blocked_extension_gets_no_key(self, miris_api):
        metadata = _metadata_table({f"{DATABASE_ID}:{ASSET_ID}:/scene.bat": {"miris_asset_uuid": STORED_UUID}})
        response, body, streamed = self._invoke_with_controls(
            miris_api, FakeFileS3({"ContentType": "model/vnd.usd"}), file_path="/scene.bat",
            metadata_table=metadata)

        assert response["statusCode"] == 400
        assert body == {"message": "Unallowed file extension or content type in asset file"}
        assert miris_api.calls == []
        streamed.assert_not_called()

    def test_a_returned_key_is_recorded_as_a_streamed_download_of_the_file(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])
        metadata = _metadata_table({f"{DATABASE_ID}:{ASSET_ID}:/scene.usd": {
            "miris_asset_uuid": STORED_UUID, "miris_source_version_id": "v-source"}})

        response, _, streamed = self._invoke_with_controls(
            miris_api, FakeFileS3({"ContentType": "model/vnd.usd"}), metadata_table=metadata)

        assert response["statusCode"] == 200
        streamed.assert_called_once()
        _, database_id, asset_id, object_key, custom = streamed.call_args.args
        assert (database_id, asset_id, object_key) == (DATABASE_ID, ASSET_ID, f"{ASSET_ID}/scene.usd")
        assert custom == {"streamType": "mirisViewerKey", "versionId": "v-source",
                          "mirisAssetUuid": STORED_UUID, "mirisViewerKeyId": KEY_ID}
        # No key material in the record.
        assert VIEWER_KEY_MATERIAL not in json.dumps(streamed.call_args.args[1:])

    def test_a_file_without_a_content_type_is_read_as_octet_stream(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])

        response, _, streamed = self._invoke_with_controls(miris_api, FakeFileS3({}))

        assert response["statusCode"] == 200
        streamed.assert_called_once()

    def test_a_refused_mint_writes_no_streamed_record(self, miris_api):
        miris_api.responses.extend([BOUND, 500])

        response, _, streamed = self._invoke_with_controls(miris_api, FakeFileS3({"ContentType": "model/vnd.usd"}))

        assert response["statusCode"] == 502
        streamed.assert_not_called()


class VersionedFileS3:
    """head_object over the file's current object and its versions: a dict is the HeadObject
    response, a str a ClientError code. An unknown version answers NoSuchVersion."""

    def __init__(self, current, versions):
        self.current, self.versions, self.head_calls = current, versions, []

    def head_object(self, **kwargs):
        self.head_calls.append(kwargs)
        outcome = (self.versions.get(kwargs["VersionId"], "NoSuchVersion") if "VersionId" in kwargs
                   else self.current)
        if isinstance(outcome, str):
            raise ClientError({"Error": {"Code": outcome, "Message": "x"}}, "HeadObject")
        return outcome


ALLOWED = {"ContentType": "model/vnd.usd"}
BLOCKED = {"ContentType": "application/x-msdownload"}


class TestStreamedSourceVersion:
    """The blocklist reads the version the key streams: the source version the Miris asset was built
    from (`miris_source_version_id`) when the stream metadata names one, else the current object."""

    @staticmethod
    def _metadata(source_version=None):
        values = {"miris_asset_uuid": STORED_UUID}
        if source_version is not None:
            values["miris_source_version_id"] = source_version
        return _metadata_table({f"{DATABASE_ID}:{ASSET_ID}:/scene.usd": values})

    def _call(self, miris_api, file_s3, source_version=None):
        return TestCoreStreamControls._invoke_with_controls(
            miris_api, file_s3, metadata_table=self._metadata(source_version))

    def test_a_blocked_source_version_gets_no_key_even_when_the_current_object_is_allowed(self, miris_api):
        file_s3 = VersionedFileS3(ALLOWED, {"v-source": BLOCKED})

        response, body, streamed = self._call(miris_api, file_s3, "v-source")

        assert (response["statusCode"], body) == (
            400, {"message": "Unallowed file extension or content type in asset file"})
        assert file_s3.head_calls == [{"Bucket": ASSET_BUCKET, "Key": f"{ASSET_ID}/scene.usd"},
                                      {"Bucket": ASSET_BUCKET, "Key": f"{ASSET_ID}/scene.usd",
                                       "VersionId": "v-source"}]
        assert miris_api.calls == []
        streamed.assert_not_called()

    def test_an_allowed_source_version_gets_a_key_when_only_the_current_object_is_blocked(self, miris_api):
        """The key streams the source version's bytes, as the core stream route serves the version it
        is asked for, so that version's type decides, not the current object's."""
        miris_api.responses.extend([BOUND, CREATED])
        file_s3 = VersionedFileS3(BLOCKED, {"v-source": ALLOWED})

        response, _, streamed = self._call(miris_api, file_s3, "v-source")

        assert response["statusCode"] == 200
        assert streamed.call_args.args[4]["versionId"] == "v-source"

    @pytest.mark.parametrize("source_version", [None, "", "   "], ids=["absent", "empty", "blank"])
    def test_without_a_source_version_the_current_object_decides(self, miris_api, source_version):
        file_s3 = VersionedFileS3(BLOCKED, {})

        response, _, _ = self._call(miris_api, file_s3, source_version)

        assert response["statusCode"] == 400
        assert [c.get("VersionId") for c in file_s3.head_calls] == [None]
        assert miris_api.calls == []

    def test_without_a_source_version_an_allowed_current_object_gets_a_key(self, miris_api):
        miris_api.responses.extend([BOUND, CREATED])
        file_s3 = VersionedFileS3(ALLOWED, {})

        response, _, streamed = self._call(miris_api, file_s3)

        assert response["statusCode"] == 200
        assert len(file_s3.head_calls) == 1
        assert streamed.call_args.args[4]["versionId"] is None

    @pytest.mark.parametrize("code", ["NoSuchVersion", "404", "405", "MethodNotAllowed"],
                             ids=["no-such-version", "not-found", "delete-marker", "method-not-allowed"])
    def test_a_source_version_that_no_longer_exists_gets_no_key(self, miris_api, code):
        """The file is live, so a missing source version is not reported as an archived file."""
        file_s3 = VersionedFileS3(ALLOWED, {"v-source": code})

        response, body, streamed = self._call(miris_api, file_s3, "v-source")

        assert response["statusCode"] == 404
        assert body["state"] == "sourceVersionNotFound"
        assert body["state"] != "fileNotFound"
        assert miris_api.calls == []
        streamed.assert_not_called()

    def test_a_renamed_file_whose_copied_metadata_names_the_old_keys_version_is_not_archived(
            self, miris_api):
        """A move or rename copies the `miris_*` metadata to the new key, where the old key's version
        does not exist: the live file answers `sourceVersionNotFound`, which the viewer meets with the
        upload offer, never `fileNotFound`, which it reports as an archived file."""
        file_s3 = VersionedFileS3(ALLOWED, {})
        metadata = _metadata_table({f"{DATABASE_ID}:{ASSET_ID}:/renamed.usd": {
            "miris_asset_uuid": STORED_UUID, "miris_source_version_id": "v-of-the-old-key"}})

        response, body, streamed = TestCoreStreamControls._invoke_with_controls(
            miris_api, file_s3, file_path="/renamed.usd", metadata_table=metadata)

        assert (response["statusCode"], body["state"]) == (404, "sourceVersionNotFound")
        assert "Upload the file to Miris again" in body["message"]
        assert file_s3.head_calls[-1] == {"Bucket": ASSET_BUCKET, "Key": f"{ASSET_ID}/renamed.usd",
                                          "VersionId": "v-of-the-old-key"}
        assert miris_api.calls == []
        streamed.assert_not_called()

    def test_an_archived_file_with_a_source_version_is_still_file_not_found(self, miris_api):
        """[control] The current object decides first: an archived file answers `fileNotFound` and
        its source version is never headed."""
        file_s3 = VersionedFileS3({"Metadata": {"vams-status": "archived"}}, {"v-source": ALLOWED})

        response, body, _ = self._call(miris_api, file_s3, "v-source")

        assert (response["statusCode"], body) == (404, {"message": "File not found", "state": "fileNotFound"})
        assert [c.get("VersionId") for c in file_s3.head_calls] == [None]
        assert miris_api.calls == []

    def test_the_null_source_version_is_headed_as_null(self, miris_api):
        file_s3 = VersionedFileS3(ALLOWED, {"null": BLOCKED})

        response, _, _ = self._call(miris_api, file_s3, "null")

        assert response["statusCode"] == 400
        assert file_s3.head_calls[-1]["VersionId"] == "null"
        assert miris_api.calls == []

    def test_a_failed_source_version_head_is_500_and_never_read_as_passing(self, miris_api):
        file_s3 = VersionedFileS3(ALLOWED, {"v-source": "AccessDenied"})

        response, _, streamed = self._call(miris_api, file_s3, "v-source")

        assert response["statusCode"] == 500
        assert miris_api.calls == []
        streamed.assert_not_called()

    def test_a_blocked_extension_is_refused_whatever_version_is_named(self, miris_api):
        file_s3 = VersionedFileS3(ALLOWED, {"v-source": ALLOWED})
        metadata = _metadata_table({f"{DATABASE_ID}:{ASSET_ID}:/scene.bat": {
            "miris_asset_uuid": STORED_UUID, "miris_source_version_id": "v-source"}})

        response, _, _ = TestCoreStreamControls._invoke_with_controls(
            miris_api, file_s3, file_path="/scene.bat", metadata_table=metadata)

        assert response["statusCode"] == 400
        assert miris_api.calls == []
