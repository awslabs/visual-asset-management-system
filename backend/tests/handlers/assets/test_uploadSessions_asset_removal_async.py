# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An archived or permanently deleted asset cancels its sessions without waiting for S3 (#2926, S2-D8)."""

import json
import os
import time
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from common import uploadSessions as us  # noqa: E402
from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, DATABASE_ID, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024


def _asset_service():
    from backend.tests.handlers.assets.test_assetService_history import _load
    return _load()


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _session_with_upload(env):
    sid = env.create(partSizeBytes=5 * MIB)
    fid = env.register(sid, [small_file("a.bin", 12 * MIB)])[0]["fileId"]
    env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"partNumbers": [1]})
    return sid, fid


@pytest.mark.unit
class TestCancelDoesNotWaitForS3:
    def test_with_a_queue_the_call_marks_the_session_and_sends_a_cleanup_message_only(self, env, monkeypatch):
        sid, fid = _session_with_upload(env)
        sent = []

        def no_s3_work(*args, **kwargs):
            raise AssertionError("the call must not clean S3 when the message was sent")

        monkeypatch.setattr(us, "cleanup_files", no_s3_work)
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() + 5, enqueue=lambda m: sent.append(m) or True)
        assert result["queued"] == 1 and result["cancelled"] == 1
        assert sent == [{"type": us.MESSAGE_CLEANUP_CHECK, "uploadId": sid}]
        head = env.head(sid)
        assert head["status"] == "CANCELLED" and head["cancelledReason"] == "assetRemoved"
        assert int(head["expiresAt"]) <= us.now_epoch() + us.ASSET_REMOVED_HEAD_TTL_SECONDS
        assert len(env.multipart_uploads()) == 1  # left for the finaliser
        assert env.file_item(sid, fid) is not None

    def test_a_session_with_thousands_of_files_costs_no_per_file_work(self, env, monkeypatch):
        sid = env.create()
        with env.files.batch_writer() as batch:
            for index in range(3000):
                batch.put_item(Item={"uploadId": sid, "fileId": f"file-{index:05d}", "state": "PENDING",
                                     "stagedBucket": "b", "stagedKey": f"k{index}", "s3UploadId": f"u{index}"})
        monkeypatch.setattr(us, "cleanup_files", MagicMock(side_effect=AssertionError("per-file work")))
        monkeypatch.setattr(us, "query_files_page", MagicMock(side_effect=AssertionError("per-file read")))
        started = time.monotonic()
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() + 5, enqueue=lambda m: True)
        assert result["queued"] == 1 and time.monotonic() - started < 2

    def test_a_session_whose_message_could_not_be_sent_is_cleaned_in_the_call(self, env):
        sid, fid = _session_with_upload(env)
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() + 20, enqueue=lambda m: False)
        assert result["queued"] == 0 and result["cleaned"] == 1
        assert env.multipart_uploads() == [] and env.file_item(sid, fid) is None

    def test_a_settled_session_is_not_queued_and_a_verified_one_is_not_queued_again(self, env):
        done = env.create()
        env.uploads.update_item(Key={"uploadId": done, "assetId": ASSET_ID}, UpdateExpression="SET #s = :c",
                                ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":c": "COMPLETED"})
        cancelled = env.create()
        env.uploads.update_item(Key={"uploadId": cancelled, "assetId": ASSET_ID},
                                UpdateExpression="SET #s = :c, cleanupVerifiedAt = :t",
                                ExpressionAttributeNames={"#s": "status"},
                                ExpressionAttributeValues={":c": "CANCELLED", ":t": us.iso()})
        sent = []
        us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID, time.monotonic() + 5,
                                     enqueue=lambda m: sent.append(m) or True)
        assert sent == []

    def test_without_a_queue_function_the_behaviour_is_unchanged(self, env):
        sid, fid = _session_with_upload(env)
        result = us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                              time.monotonic() + 20)
        assert result["cleaned"] == 1 and env.multipart_uploads() == []


@pytest.mark.unit
class TestAssetServiceHook:
    def test_the_hook_sends_one_cleanup_message_per_session_to_the_finaliser_queue(self, env, monkeypatch):
        sid, _fid = _session_with_upload(env)
        queue = boto3.client("sqs", region_name="us-east-1").create_queue(QueueName="finaliser")["QueueUrl"]
        assetService = _asset_service()
        monkeypatch.setenv("UPLOAD_SESSIONS_ENABLED", "true")
        monkeypatch.setenv("UPLOAD_SESSIONS_FINALISER_QUEUE_URL", queue)
        monkeypatch.setattr(assetService, "asset_upload_table", env.uploads)
        monkeypatch.setattr(assetService, "sqs_client", boto3.client("sqs", region_name="us-east-1"))
        monkeypatch.setattr(assetService, "s3", env.s3)
        monkeypatch.setattr(us, "cleanup_files", MagicMock(side_effect=AssertionError("S3 work in the delete")))
        assetService.cancel_upload_sessions_for_asset(DATABASE_ID, ASSET_ID)
        messages = boto3.client("sqs", region_name="us-east-1").receive_message(QueueUrl=queue)["Messages"]
        body = json.loads(messages[0]["Body"])
        assert body == {"v": us.MESSAGE_VERSION, "type": us.MESSAGE_CLEANUP_CHECK, "uploadId": sid}
        assert env.head(sid)["status"] == "CANCELLED"

    def test_a_failed_send_leaves_the_session_cancelled_and_does_no_s3_or_files_table_work(self, env, monkeypatch):
        sid, fid = _session_with_upload(env)
        assetService = _asset_service()
        monkeypatch.setenv("UPLOAD_SESSIONS_ENABLED", "true")
        monkeypatch.setenv("UPLOAD_SESSIONS_FINALISER_QUEUE_URL", "")
        monkeypatch.setattr(assetService, "asset_upload_table", env.uploads)
        monkeypatch.setattr(us, "cleanup_files", MagicMock(side_effect=AssertionError("S3 work in the delete")))
        assetService.cancel_upload_sessions_for_asset(DATABASE_ID, ASSET_ID)
        assert env.head(sid)["status"] == "CANCELLED"
        assert env.file_item(sid, fid)["state"] == "PENDING" and len(env.multipart_uploads()) == 1

    def test_a_cancelled_head_still_awaiting_cleanup_survives_the_permanent_delete(self):
        assetService = _asset_service()
        awaiting = {"uploadId": "u", "resumable": True, "status": "CANCELLED"}
        assert assetService.session_head_awaits_cleanup(awaiting)
        assert not assetService.session_head_awaits_cleanup({**awaiting, "cleanupVerifiedAt": "2026-12-22T00:00:00Z"})
        assert not assetService.session_head_awaits_cleanup({**awaiting, "status": "OPEN"})
        assert not assetService.session_head_awaits_cleanup({"uploadId": "legacy", "status": "CANCELLED"})
