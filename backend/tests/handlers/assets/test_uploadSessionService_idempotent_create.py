# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A repeated create with a clientRequestId (#1528): an open session of the same requester with the same
options is returned; different options and sessions that are no longer open answer 409; the create answer
carries uploadId; complete after cancel is refused; a skip never deletes a file the finaliser claimed;
the 410 names the cleanup state; the cap message names the limit."""

import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, DATABASE_ID, SessionEnv, small_file  # noqa: E402

us = svc.us
MIB = 1024 * 1024


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _create(env, **extra):
    return env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID, **extra})


@pytest.mark.unit
class TestRepeatedCreate:
    def test_same_options_on_an_open_session_answers_200_with_the_session(self, env):
        first = _create(env, clientRequestId="r1", completionMode="holdUntilComplete")
        again = _create(env, clientRequestId="r1", completionMode="holdUntilComplete")
        assert first[0] == 201 and again[0] == 200
        assert again[1]["sessionId"] == first[1]["sessionId"] == again[1]["uploadId"]
        assert again[1]["status"] == "OPEN"

    def test_different_completion_mode_answers_conflict_naming_the_option(self, env):
        first = _create(env, clientRequestId="r1")
        status, body, _ = _create(env, clientRequestId="r1", completionMode="holdUntilComplete")
        assert status == 409 and body["code"] == "CLIENT_REQUEST_ID_CONFLICT"
        assert body["option"] == "completionMode" and body["uploadId"] == first[1]["sessionId"]

    def test_different_part_size_and_checksum_and_group_conflict(self, env):
        _create(env, clientRequestId="r1", partSizeBytes=5 * MIB)
        assert _create(env, clientRequestId="r1", partSizeBytes=8 * MIB)[1]["option"] == "partSizeBytes"
        assert _create(env, clientRequestId="r1", partSizeBytes=5 * MIB, checksumAlgorithm="SHA-256")[1]["option"] \
            == "checksumAlgorithm"
        assert _create(env, clientRequestId="r1", partSizeBytes=5 * MIB, groupId="g1")[1]["option"] == "groupId"

    def test_a_cancelled_session_is_never_returned_as_a_create(self, env):
        first = _create(env, clientRequestId="r1")
        env.call("POST", f"/uploads/sessions/{first[1]['sessionId']}/cancel")
        status, body, _ = _create(env, clientRequestId="r1", completionMode="holdUntilComplete")
        assert status == 409 and body["code"] == "CLIENT_REQUEST_ID_USED"
        assert body["uploadId"] == first[1]["sessionId"] and body["status"] == "CANCELLED"

    def test_a_completed_session_answers_used_with_its_status(self, env):
        first = _create(env, clientRequestId="r1")
        sid = first[1]["sessionId"]
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID}, UpdateExpression="SET #s = :c",
                                ExpressionAttributeNames={"#s": "status"},
                                ExpressionAttributeValues={":c": us.SESSION_COMPLETED})
        status, body, _ = _create(env, clientRequestId="r1")
        assert status == 409 and body["code"] == "CLIENT_REQUEST_ID_USED" and body["status"] == "COMPLETED"

    def test_create_answer_carries_both_ids(self, env):
        status, body, _ = _create(env)
        assert status == 201 and body["uploadId"] == body["sessionId"]


@pytest.mark.unit
class TestStateAnswers:
    def test_complete_after_cancel_is_a_409(self, env):
        sid = env.create()
        env.register(sid, [small_file("a.bin", 1 * MIB)])
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/complete", {})
        assert status == 409 and body["code"] == "SESSION_NOT_OPEN" and body["status"] == "CANCELLED"

    def test_the_cap_message_names_the_limit(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(max_open_sessions_per_user=1))
        assert _create(env)[0] == 201
        status, body, _ = _create(env)
        assert status == 409 and body["code"] == "SESSION_LIMIT_REACHED" and "(1)" in body["message"]
        assert "cancel" in body["message"].lower()

    def test_expired_answer_names_the_cleanup_state(self, env):
        sid = env.create()
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="SET sessionExpiresAt = :p",
                                ExpressionAttributeValues={":p": us.now_epoch() - 10})
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 410 and body["code"] == "SESSION_EXPIRED" and body["cleanup"] in ("complete", "continuing")
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 410 and body["cleanup"] == "complete"


@pytest.mark.unit
class TestSkipOrder:
    def test_a_file_claimed_by_the_finaliser_keeps_its_staged_object(self, env, monkeypatch):
        sid = env.create()
        fid = env.register(sid, [small_file("a.bin", 1 * MIB)])[0]["fileId"]
        deleted = []
        monkeypatch.setattr(us, "cleanup_file_item", lambda client, item: deleted.append(item) or True)
        monkeypatch.setattr(us, "transition_file", lambda *a, **k: None)  # the finaliser won the claim
        status, _body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")
        assert status == 409 and deleted == []

    def test_a_repeat_finishes_a_cleanup_that_failed(self, env, monkeypatch):
        sid = env.create()
        fid = env.register(sid, [small_file("a.bin", 1 * MIB)])[0]["fileId"]
        real = us.cleanup_file_item
        monkeypatch.setattr(us, "cleanup_file_item", lambda client, item: False)
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")[0] == 503
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")[0] == 503
        monkeypatch.setattr(us, "cleanup_file_item", real)
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")[0] == 202
