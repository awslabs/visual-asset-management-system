# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where upload sessions meet the rest of VAMS: the legacy routes' guards, route matching, the stream
cleanup function, the asset delete and archive cancel path and the client limits (#1528)."""

import json
import os
import time
from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.types import TypeSerializer
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

import sys  # noqa: E402

from common import assetUploads, uploadStatus  # noqa: E402

apiRoutes = sys.modules["common.apiRoutes"]
from common import uploadSessions as us  # noqa: E402
from backend.backend.handlers.assets import uploadFile as uf  # noqa: E402
from backend.backend.handlers.assets import uploadSessionCleanup as cleanup  # noqa: E402
from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, DATABASE_ID, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024


def _asset_service():
    from backend.tests.handlers.assets.test_assetService_history import _load
    return _load()


SESSION = "11111111-2222-4333-8444-555555555555"


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _owner(path):
    return next(r for r in apiRoutes.get_public_api_routes() if r.matches(path)).path


@pytest.mark.unit
class TestLegacyGuards:
    def test_legacy_complete_refuses_a_session_head_with_the_generic_message(self):
        head = {"uploadId": SESSION, "assetId": "a", "databaseId": "d", "uploadType": "assetFile",
                "resumable": True, "files": [], "expiresAt": int(time.time()) + 1000}
        refusal = assetUploads.completion_refusal(head, "d", "a", "assetFile")
        assert refusal.reason == assetUploads.UPLOAD_RECORD_NOT_FOUND and refusal.audited is False

    def test_a_legacy_record_is_completable_exactly_as_before(self):
        record = {"uploadId": "y1", "assetId": "a", "databaseId": "d", "uploadType": "assetFile",
                  "expiresAt": int(time.time()) + 1000}
        assert assetUploads.completion_refusal(record, "d", "a", "assetFile") is None

    def test_the_status_view_of_a_session_head_uses_the_legacy_status_strings(self):
        for session_state, legacy in (("COMPLETING", "processing_async"), ("COMPLETED", "completed"),
                                      ("COMPLETED_WITH_ERRORS", "completed_with_errors"), ("OPEN", "OPEN")):
            view = uploadStatus.status_view({"uploadId": SESSION, "assetId": "a", "databaseId": "d",
                                             "resumable": True, "status": session_state})
            assert view["status"] == legacy and view["asyncFiles"] == []
        legacy_view = uploadStatus.status_view({"uploadId": "y1", "assetId": "a", "databaseId": "d",
                                                "status": "COMPLETING"})
        assert legacy_view["status"] == "COMPLETING"

    def test_legacy_status_answers_the_sessions_segment_as_a_missing_upload(self, monkeypatch):
        """With the session routes not deployed, GET /uploads/sessions lands on the status route: 404, as for any
        missing upload, not a 400 for a malformed id. A real id still reads."""
        class Allow:
            def __init__(self, claims):
                pass

            def enforceAPI(self, event):
                return True

            def enforce(self, obj, action):
                return True

        table = MagicMock()
        table.get_item.return_value = {}
        monkeypatch.setattr(uf, "CasbinEnforcer", Allow)
        monkeypatch.setattr(uf, "asset_upload_table", table)
        monkeypatch.setattr(uf, "claims_and_roles", {"tokens": ["alice"]}, raising=False)
        event = {"pathParameters": {"uploadId": "sessions"}, "queryStringParameters": None,
                 "requestContext": {"http": {"method": "GET", "path": "/uploads/sessions"}}}
        answer = uf.get_upload_status(event)
        assert answer["statusCode"] == 404 and json.loads(answer["body"]) == {"message": uf.UPLOAD_NOT_FOUND_MESSAGE}
        table.get_item.assert_not_called()

    def test_legacy_status_is_requester_only_for_a_session_record(self, monkeypatch):
        class Allow:
            def __init__(self, claims):
                pass

            def enforceAPI(self, event):
                return True

            def enforce(self, obj, action):
                return True

        record = {"uploadId": SESSION, "assetId": "a1", "databaseId": "db-a", "resumable": True,
                  "UserId": "alice", "status": "OPEN", "files": []}
        table = MagicMock()
        table.get_item.return_value = {"Item": record}
        monkeypatch.setattr(uf, "CasbinEnforcer", Allow)
        monkeypatch.setattr(uf, "asset_upload_table", table)
        monkeypatch.setattr(uf, "get_asset_details", lambda d, a: {"databaseId": d, "assetId": a, "bucketId": "b"})
        event = {"pathParameters": {"uploadId": SESSION},
                 "queryStringParameters": {"assetId": "a1", "databaseId": "db-a"},
                 "requestContext": {"http": {"method": "GET", "path": f"/uploads/{SESSION}"}}}
        monkeypatch.setattr(uf, "claims_and_roles", {"tokens": ["alice"]}, raising=False)
        assert uf.get_upload_status(event)["statusCode"] == 200
        monkeypatch.setattr(uf, "claims_and_roles", {"tokens": ["bob"]}, raising=False)
        denied = uf.get_upload_status(event)
        assert denied["statusCode"] == 404 and json.loads(denied["body"]) == {"message": uf.UPLOAD_NOT_FOUND_MESSAGE}
        legacy = dict(record)
        legacy.pop("resumable")
        table.get_item.return_value = {"Item": legacy}
        assert uf.get_upload_status(event)["statusCode"] == 200  # a legacy record stays readable by asset readers


@pytest.mark.unit
class TestRouteCollisions:
    @pytest.mark.parametrize("path,template", [
        ("/uploads/sessions", "/uploads/sessions"),
        (f"/uploads/sessions/{SESSION}", "/uploads/sessions/{uploadId}"),
        (f"/uploads/sessions/{SESSION}/files/complete", "/uploads/sessions/{uploadId}/files/complete"),
        (f"/uploads/sessions/{SESSION}/cancel", "/uploads/sessions/{uploadId}/cancel"),
        (f"/uploads/sessions/{SESSION}/files/{'a' * 26}/skip", "/uploads/sessions/{uploadId}/files/{fileId}/skip"),
        (f"/uploads/sessions/{SESSION}/files/{'a' * 26}/complete",
         "/uploads/sessions/{uploadId}/files/{fileId}/complete"),
        (f"/uploads/sessions/{SESSION}/files/{'a' * 26}/parts/urls",
         "/uploads/sessions/{uploadId}/files/{fileId}/parts/urls"),
        (f"/uploads/sessions/{SESSION}/parts/urls", "/uploads/sessions/{uploadId}/parts/urls"),
        (f"/uploads/sessions/{SESSION}/complete", "/uploads/sessions/{uploadId}/complete"),
        ("/uploads/y123", "/uploads/{uploadId}"),
        ("/uploads/y123/complete", "/uploads/{uploadId}/complete"),
    ])
    def test_the_most_specific_template_wins_in_the_audit_resolver(self, path, template):
        from common import auditActions
        assert auditActions.resolve_route_template(path) == template

    def test_the_handler_dispatches_files_complete_to_the_batch_route_not_a_file(self, env):
        sid = env.create()
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": ["a" * 26]})
        assert status == 200 and "files" in body
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/complete/skip")
        assert status == 404  # "complete" is never a file id

    def test_every_session_route_is_reachable_and_tagged_with_the_switch(self):
        from common.addonFeatures import CORE_FEATURE_UPLOAD_SESSIONS
        assert len(apiRoutes.UPLOAD_SESSION_ROUTES) == 10
        assert all(r.addon_feature == CORE_FEATURE_UPLOAD_SESSIONS == "UPLOADSESSIONS"
                   for r in apiRoutes.UPLOAD_SESSION_ROUTES)
        assert set(apiRoutes.UPLOAD_SESSION_ROUTES) <= set(apiRoutes.ALL_API_ROUTES)
        assert all(r.path.startswith("/uploads/") for r in apiRoutes.UPLOAD_SESSION_ROUTES)

    def test_the_routes_are_absent_from_the_listing_when_the_switch_is_off(self, monkeypatch):
        monkeypatch.setenv("ADDON_FEATURES_ENABLED", "")
        assert not any(r in apiRoutes.get_public_api_routes() for r in apiRoutes.UPLOAD_SESSION_ROUTES)
        monkeypatch.setenv("ADDON_FEATURES_ENABLED", "UPLOADSESSIONS")
        assert all(r in apiRoutes.get_public_api_routes() for r in apiRoutes.UPLOAD_SESSION_ROUTES)

    def test_every_session_route_method_has_an_audit_action(self):
        from common.auditActions import AUDIT_ROUTE_ACTIONS
        for route in apiRoutes.UPLOAD_SESSION_ROUTES:
            for method in route.methods:
                assert (route.path, method) in AUDIT_ROUTE_ACTIONS, (route.path, method)

    def test_the_handler_names_the_audit_action_of_each_route(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        env.audit.reset_mock()
        env.call("GET", f"/uploads/sessions/{sid}")
        env.call("GET", "/uploads/sessions")
        env.call("GET", f"/uploads/sessions/{sid}/files")
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        actions = {c.args[1] for c in env.audit.call_args_list if len(c.args) > 1}
        assert {"uploadSessionGet", "uploadSessionList", "uploadSessionFilesList", "uploadSessionCancel"} <= actions


def _stream_record(item, principal="dynamodb.amazonaws.com", event="REMOVE", sequence="1"):
    serializer = TypeSerializer()
    return {"eventName": event, "userIdentity": {"type": "Service", "principalId": principal},
            "dynamodb": {"SequenceNumber": sequence,
                         "OldImage": {k: serializer.serialize(v) for k, v in item.items()}}}


@pytest.mark.unit
class TestStreamCleanup:
    def _item(self, env, state="PENDING"):
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("a.bin", 12 * MIB)])[0]["fileId"]
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"partNumbers": [1]})
        return env.file_item(sid, fid)

    def test_a_ttl_removal_aborts_the_upload_and_deletes_the_staged_object(self, env, monkeypatch):
        item = self._item(env)
        monkeypatch.setattr(cleanup, "s3", env.s3)
        monkeypatch.setattr(cleanup, "log_action", MagicMock())
        result = cleanup.lambda_handler({"Records": [_stream_record(item)]}, MagicMock())
        assert result == {"batchItemFailures": []} and env.multipart_uploads() == []

    def test_it_is_idempotent_when_the_upload_is_already_gone(self, env, monkeypatch):
        item = self._item(env)
        monkeypatch.setattr(cleanup, "s3", env.s3)
        monkeypatch.setattr(cleanup, "log_action", MagicMock())
        env.s3.abort_multipart_upload(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"])
        assert cleanup.lambda_handler({"Records": [_stream_record(item)]}, MagicMock())["batchItemFailures"] == []

    def test_a_removal_that_was_not_ttl_is_left_alone(self, env, monkeypatch):
        item = self._item(env)
        monkeypatch.setattr(cleanup, "s3", env.s3)
        monkeypatch.setattr(cleanup, "log_action", MagicMock())
        cleanup.lambda_handler({"Records": [_stream_record(item, principal="someone")]}, MagicMock())
        cleanup.lambda_handler({"Records": [_stream_record(item, event="MODIFY")]}, MagicMock())
        assert len(env.multipart_uploads()) == 1

    def test_a_file_that_cannot_be_cleaned_is_reported_for_retry_and_the_rest_continue(self, env, monkeypatch):
        item = self._item(env)
        bad = dict(item, fileId="b" * 26)
        broken = MagicMock()
        broken.abort_multipart_upload.side_effect = RuntimeError("down")
        calls = {"n": 0}

        def pick(*args, **kwargs):
            calls["n"] += 1
            raise RuntimeError("down")

        monkeypatch.setattr(cleanup.us, "cleanup_file_item", lambda s3, i: i["fileId"] != "b" * 26 and True)
        monkeypatch.setattr(cleanup, "log_action", MagicMock())
        records = [_stream_record(bad, sequence="9"), _stream_record(item, sequence="10")]
        result = cleanup.lambda_handler({"Records": records}, MagicMock())
        assert result == {"batchItemFailures": [{"itemIdentifier": "9"}]}

    def test_a_record_without_a_usable_image_is_skipped_not_retried_forever(self, env, monkeypatch):
        monkeypatch.setattr(cleanup, "s3", env.s3)
        record = {"eventName": "REMOVE", "userIdentity": {"principalId": "dynamodb.amazonaws.com"},
                  "dynamodb": {"SequenceNumber": "5", "OldImage": {}}}
        assert cleanup.lambda_handler({"Records": [record]}, MagicMock()) == {"batchItemFailures": []}


@pytest.mark.unit
class TestAssetRemovalCancelsSessions:
    def test_open_sessions_are_cancelled_cleaned_and_their_file_items_deleted(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("a.bin", 12 * MIB)])[0]["fileId"]
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"partNumbers": [1]})
        done = env.create()
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() + 20)
        assert result["sessions"] == 2 and result["cancelled"] == 2
        assert env.multipart_uploads() == [] and env.files.scan()["Items"] == []
        assert env.head(sid)["status"] == "CANCELLED" and env.head(done)["status"] == "CANCELLED"

    def test_a_session_of_another_asset_is_left_alone(self, env):
        env.assets.put_item(Item={"databaseId": DATABASE_ID, "assetId": "asset-two", "bucketId": "bucket-1"})
        other = env.create()
        env.uploads.update_item(Key={"uploadId": other, "assetId": ASSET_ID}, UpdateExpression="SET x = :x",
                                ExpressionAttributeValues={":x": 1})
        us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, "asset-two", time.monotonic() + 5)
        assert env.head(other)["status"] == "OPEN"

    def test_the_asset_service_hook_does_nothing_without_the_feature(self, monkeypatch):
        assetService = _asset_service()
        monkeypatch.delenv("UPLOAD_SESSIONS_ENABLED", raising=False)
        called = MagicMock()
        monkeypatch.setattr(us, "cancel_sessions_for_asset", called)
        assetService.cancel_upload_sessions_for_asset("db", "asset")
        called.assert_not_called()

    def test_the_asset_service_hook_never_fails_the_asset_operation(self, monkeypatch):
        assetService = _asset_service()
        monkeypatch.setenv("UPLOAD_SESSIONS_ENABLED", "true")
        monkeypatch.setattr(assetService, "asset_upload_table", MagicMock())
        monkeypatch.setattr(us, "cancel_sessions_for_asset", MagicMock(side_effect=RuntimeError("down")))
        assetService.cancel_upload_sessions_for_asset("db", "asset")
