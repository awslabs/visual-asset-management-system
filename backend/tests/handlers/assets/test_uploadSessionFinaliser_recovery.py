# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A COMPLETING session is recovered without a reader (#1528): a delayed settle message re-drives the moves and
schedules its successor, the cleanup check never cleans an unsettled session, a poison message reaches the
dead-letter queue, cancel of a completing session is refused, and a failed hold-mode file is named."""

import json
import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE_NAME", "test-copy-jobs-table")

from backend.backend.handlers.assets import uploadSessionCleanup as cleanup  # noqa: E402
from backend.backend.handlers.assets import uploadSessionFinaliser as fin  # noqa: E402
from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionFinaliserHarness import FinaliserEnv  # noqa: E402
from backend.tests.uploadSessionHarness import DATABASE_ID  # noqa: E402

us = fin.us


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield FinaliserEnv(svc, fin, monkeypatch)


def _complete_without_moving(env, names):
    sid, ids = env.session_with(names, completionMode="holdUntilComplete")
    env.complete_session(sid)  # the move message is "lost": nothing is run
    return sid, ids


@pytest.mark.unit
class TestSettleRecheck:
    def test_complete_queues_a_delayed_recheck(self, env):
        sid, _ = _complete_without_moving(env, ["a.txt"])
        sent = [json.loads(c.kwargs["MessageBody"]) for c in env.queue.send_message.call_args_list]
        assert {"v": 1, "type": "settle", "uploadId": sid, "recheck": True} in sent
        assert env.queue.send_message.call_args.kwargs["DelaySeconds"] == us.SETTLE_RECHECK_DELAY_SECONDS

    def test_a_recheck_redrives_the_moves_and_queues_its_successor(self, env):
        sid, ids = _complete_without_moving(env, ["a.txt", "b.txt"])
        env.run(env.message("settle", sid, recheck=True))
        sent = env.sent()
        assert {"v": 1, "type": "settle", "uploadId": sid, "recheck": True} in sent
        ranges = [m for m in sent if m["type"] == "moveRange"]
        assert ranges and ranges[0]["uploadId"] == sid
        # The successor is queued before the work, with the delay.
        delays = [c.kwargs.get("DelaySeconds") for c in env.fin_queue.send_message.call_args_list]
        assert delays[0] == us.SETTLE_RECHECK_DELAY_SECONDS
        # Running the redriven range moves the files and ends the chain.
        env.run(ranges[0])
        assert env.head(sid)["status"] == "COMPLETED"
        env.fin_queue.reset_mock()
        env.run(env.message("settle", sid, recheck=True))
        assert [m for m in env.sent() if m.get("recheck")] == []

    def test_an_ordinary_settle_message_does_not_start_a_chain(self, env):
        sid, _ = _complete_without_moving(env, ["a.txt"])
        env.run(env.message("settle", sid))
        assert env.sent() == []


@pytest.mark.unit
class TestUnsettledSessionIsNotCleaned:
    def test_the_cleanup_check_leaves_a_completing_session_and_looks_again(self, env):
        sid, ids = _complete_without_moving(env, ["a.txt"])
        env.run(env.message("cleanupCheck", sid))
        assert env.state(sid, ids["a.txt"]) == "UPLOADED"
        sent = env.sent()
        assert sent == [{"v": 1, "type": "cleanupCheck", "uploadId": sid}]
        assert env.fin_queue.send_message.call_args.kwargs["DelaySeconds"] == us.CLEANUP_CHECK_DELAY_SECONDS

    def test_the_stream_cleanup_keeps_the_staged_object_of_a_file_being_moved(self, env, monkeypatch):
        sid, ids = env.session_with(["a.txt"])
        file_id = ids["a.txt"]
        calls = []
        monkeypatch.setattr(cleanup.us, "cleanup_file_item", lambda client, item: calls.append(item) or True)
        record = {"eventName": "REMOVE", "eventID": "e1", "userIdentity": {"principalId": "dynamodb.amazonaws.com"},
                  "dynamodb": {"OldImage": {"uploadId": {"S": "u"}, "fileId": {"S": file_id},
                                            "state": {"S": "MOVING"}}}}
        result = cleanup.lambda_handler({"Records": [record]}, None)
        assert calls == [] and len(result["batchItemFailures"]) == 1


@pytest.mark.unit
class TestPoisonMessage:
    def test_an_unparseable_body_is_reported_failed(self, env):
        result = fin.lambda_handler({"Records": [{"messageId": "m0", "body": "not json"}]}, None)
        assert len(result["batchItemFailures"]) == 1


@pytest.mark.unit
class TestCancelWhileCompleting:
    def test_cancel_is_refused_with_session_completing(self, env):
        sid, ids = _complete_without_moving(env, ["a.txt"])
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 409 and body["code"] == "SESSION_COMPLETING"
        assert env.head(sid)["status"] == "COMPLETING"
        assert env.state(sid, ids["a.txt"]) == "UPLOADED"

    def test_cancel_works_once_the_session_has_settled(self, env):
        sid, _ids = _complete_without_moving(env, ["a.txt"])
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 202 and body["status"] == "COMPLETED"


def _refuse(env, sid, names, ids):
    """The database now accepts only .txt files; the named files were renamed to .glb after staging."""
    env.databases.put_item(Item={"databaseId": DATABASE_ID, "restrictFileUploadsToExtensions": ".txt"})
    for name in names:
        env.files.update_item(Key={"uploadId": sid, "fileId": ids[name]}, UpdateExpression="SET relativeKey = :k",
                              ExpressionAttributeValues={":k": "/" + name.replace(".txt", ".glb")})


@pytest.mark.unit
class TestFailedFilesInTheView:
    def test_a_finished_session_names_its_failed_files_with_reasons(self, env):
        sid, ids = env.session_with(["ok.txt", "bad.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        _refuse(env, sid, ["bad.txt"], ids)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 200 and body["status"] == "COMPLETED_WITH_ERRORS"
        assert body["failedFiles"] == [{"relativeKey": "/bad.glb", "reason": "extensionNotAllowed"}]
        assert body["failedFilesMore"] is False

    def test_the_list_is_bounded(self, env, monkeypatch):
        monkeypatch.setattr(us, "FAILED_FILES_IN_VIEW", 2)
        sid, ids = env.session_with(["a.txt", "b.txt", "c.txt", "d.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        _refuse(env, sid, ["b.txt", "c.txt", "d.txt"], ids)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        body = env.call("GET", f"/uploads/sessions/{sid}")[1]
        assert len(body["failedFiles"]) == 2 and body["failedFilesMore"] is True
