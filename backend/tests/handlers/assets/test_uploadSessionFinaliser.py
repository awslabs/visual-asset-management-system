# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The finaliser of resumable upload sessions against moto (#1528, #2927; R9 to R11, R15, decisions 19, 20, 22).

Moves in both completion modes, the move-time rechecks, partial-batch failure, redelivery and redrive, the exactly
once settle and event, the delayed cleanup pass, and the file outcome of the large object copy engine."""

import json
import os
import time
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE_NAME", "test-copy-jobs-table")

from backend.backend.handlers.assets import uploadSessionFinaliser as fin  # noqa: E402
from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionFinaliserHarness import FinaliserEnv  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, BOB, BUCKET, DATABASE_ID, FakeEnforcer  # noqa: E402

us = fin.us
moves = fin.moves
FINAL = f"assets/{ASSET_ID}/"


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield FinaliserEnv(svc, fin, monkeypatch)


@pytest.fixture
def unversioned(monkeypatch):
    with mock_aws():
        yield FinaliserEnv(svc, fin, monkeypatch, versioned=False)


def _final_keys(env):
    pages = env.s3.list_objects_v2(Bucket=BUCKET, Prefix=FINAL).get("Contents", [])
    return sorted(o["Key"] for o in pages)


def _staged_versions(env):
    response = env.s3.list_object_versions(Bucket=BUCKET, Prefix="assets/temp-uploads/")
    return list(response.get("Versions", [])) + list(response.get("DeleteMarkers", []))


@pytest.mark.unit
class TestAutoMove:
    def test_a_completed_file_moves_into_the_asset_and_its_staged_object_is_removed(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt", b"hello world")
        assert env.state(sid, fid) == "UPLOADED"
        result = env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert result == {"batchItemFailures": []}
        item = env.file_item(sid, fid)
        assert item["state"] == "DONE" and item["finalVersionId"] and "moveClaimedAt" not in item
        body = env.final_object(f"{FINAL}a.txt")
        assert body["Body"].read() == b"hello world"
        assert not _staged_versions(env), "the staged object and every version of it are gone"
        moved = env.audited("uploadSessionMove")
        assert len(moved) == 1 and moved[0].kwargs["on_behalf_of"] == "alice"
        assert moved[0].kwargs["file_path"] == "/a.txt"

    def test_the_final_object_carries_the_upload_provenance_of_the_requester(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        metadata = env.final_object(f"{FINAL}a.txt")["Metadata"]
        assert any(value == "alice" for value in metadata.values())
        assert any(value == "upload" for value in metadata.values())

    def test_a_moveFiles_message_for_a_hold_session_that_is_still_open_moves_nothing(self, env):
        sid = env.create(completionMode="holdUntilComplete")
        fid = env.upload_file(sid, "a.txt")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "UPLOADED" and _final_keys(env) == []

    def test_files_that_landed_stay_when_the_session_is_cancelled_later(self, env):
        sid = env.create()
        first = env.upload_file(sid, "a.txt")
        second = env.upload_file(sid, "b.txt")
        env.run(env.message("moveFiles", sid, fileIds=[first]))
        status, _, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 202
        env.run(env.message("moveFiles", sid, fileIds=[second]))
        assert env.state(sid, first) == "DONE"
        assert env.state(sid, second) == "CANCELLED"
        assert _final_keys(env) == [f"{FINAL}a.txt"]

    def test_a_zero_byte_file_is_created_at_its_final_key(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "empty.txt", b"")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "DONE"
        assert env.final_object(f"{FINAL}empty.txt")["ContentLength"] == 0

    def test_a_file_the_session_does_not_hold_is_ignored(self, env):
        sid = env.create()
        env.upload_file(sid, "a.txt")
        other = "z" * 26
        assert env.run(env.message("moveFiles", sid, fileIds=[other]))["batchItemFailures"] == []
        assert _final_keys(env) == []


@pytest.mark.unit
class TestHoldUntilComplete:
    def test_nothing_moves_until_the_session_is_completed_and_then_the_session_settles(self, env):
        sid, ids = env.session_with(["a.txt", "b.txt", "c.txt"], completionMode="holdUntilComplete")
        assert _final_keys(env) == []
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert _final_keys(env) == [f"{FINAL}a.txt", f"{FINAL}b.txt", f"{FINAL}c.txt"]
        head = env.head(sid)
        assert head["status"] == "COMPLETED" and head["completedAt"] and head["filesDone"] == 3
        env.events.put_events.assert_called_once()
        entry = env.events.put_events.call_args.kwargs["Entries"][0]
        assert entry["DetailType"] == "uploadSession.completed"
        assert entry["Source"] == f"vams-test.uploadSession.{sid}" and entry["EventBusName"] == "orchestration-bus"

    def test_one_invocation_walks_every_page_and_settles_without_a_self_message(self, env):
        sid, ids = env.session_with([f"f{i}.txt" for i in range(5)], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=2))
        assert env.sent() == []
        assert len(_final_keys(env)) == 5
        assert env.head(sid)["status"] == "COMPLETED"
        assert env.events.put_events.call_count == 1

    def test_when_the_time_runs_out_the_range_hands_on_from_a_stored_cursor(self, env, monkeypatch):
        sid, ids = env.session_with([f"f{i}.txt" for i in range(5)], completionMode="holdUntilComplete")
        env.complete_session(sid)
        real = time.monotonic
        clock = {"offset": 0.0}
        original = fin._move_many

        def move_then_run_out_of_time(file_ids, move_env):
            result = original(file_ids, move_env)
            clock["offset"] = 10000.0
            return result

        monkeypatch.setattr(fin, "_move_many", move_then_run_out_of_time)
        monkeypatch.setattr(fin.time, "monotonic", lambda: real() + clock["offset"])
        env.run(env.message("moveRange", sid, afterFileId="", limit=2))
        sent = env.sent()
        assert len(sent) == 1 and sent[0]["type"] == "moveRange" and sent[0]["afterFileId"]
        assert env.head(sid)["moveCursor"] == sent[0]["afterFileId"]
        assert env.head(sid)["status"] == "COMPLETING"
        clock["offset"] = 0.0
        monkeypatch.setattr(fin, "_move_many", original)
        env.fin_queue.reset_mock()
        env.run(sent[0])
        assert env.sent() == [] and len(_final_keys(env)) == 5
        assert env.head(sid)["status"] == "COMPLETED"

    def test_a_session_of_ten_thousand_files_needs_no_self_message_chain(self, env, monkeypatch):
        sid, _ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        template = env.file_item(sid, _ids["a.txt"])
        with env.files.batch_writer() as writer:
            for index in range(10000):
                writer.put_item(Item={**template, "fileId": "f%05d" % index, "state": "DONE"})
        hops = 0
        message = env.message("moveRange", sid, afterFileId="", limit=50)
        while message and hops < 300:
            hops += 1
            env.fin_queue.reset_mock()
            env.run(message)
            sent = env.sent()
            message = sent[0] if sent else None
        assert hops <= 3, "the chain is bounded by invocations, not pages"
        assert env.head(sid)["status"] in ("COMPLETED", "COMPLETED_WITH_ERRORS")

    def test_a_refused_file_ends_the_session_with_errors_and_the_others_still_land(self, env):
        sid, ids = env.session_with(["a.txt", "b.txt"], completionMode="holdUntilComplete")
        # The database now accepts only .glb files: both files were staged under the earlier rule.
        env.databases.put_item(Item={"databaseId": DATABASE_ID, "restrictFileUploadsToExtensions": ".txt"})
        env.complete_session(sid)
        item = env.file_item(sid, ids["b.txt"])
        env.files.update_item(Key={"uploadId": sid, "fileId": item["fileId"]},
                              UpdateExpression="SET relativeKey = :k", ExpressionAttributeValues={":k": "/b.glb"})
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.state(sid, ids["a.txt"]) == "DONE"
        failed = env.file_item(sid, ids["b.txt"])
        assert failed["state"] == "FAILED" and failed["error"]["code"] == "extensionNotAllowed"
        assert env.head(sid)["status"] == "COMPLETED_WITH_ERRORS"
        assert env.audited("uploadSessionMoveFailed")[0].kwargs["reason"] == "extensionNotAllowed"

    def test_a_session_whose_every_file_fails_is_FAILED(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.executable_keys.add(env.file_item(sid, ids["a.txt"])["stagedKey"])
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.state(sid, ids["a.txt"]) == "FAILED"
        assert env.head(sid)["status"] == "FAILED"

    def test_a_permission_revoked_after_complete_does_not_stop_the_move(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        FakeEnforcer.api_allowed = False
        FakeEnforcer.deny_asset_actions = {"GET", "POST", "PUT", "DELETE"}
        env.claims = BOB
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.state(sid, ids["a.txt"]) == "DONE"
        assert env.head(sid)["status"] == "COMPLETED"


@pytest.mark.unit
class TestMoveTimeRechecks:
    def test_a_blocked_type_is_refused_at_move_time(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        checks = fin.check_file.__globals__
        monkeypatch.setitem(checks, "validateUnallowedFileExtensionAndContentType", lambda key, ctype, label=None: False)
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        item = env.file_item(sid, fid)
        assert item["state"] == "FAILED" and item["error"]["code"] == "blockedFileType"
        assert _final_keys(env) == [] and _staged_versions(env), "the staged object stays for the session's cleanup"

    def test_an_executable_header_is_refused(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.executable_keys.add(env.file_item(sid, fid)["stagedKey"])
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.file_item(sid, fid)["error"]["code"] == "executableContent" and _final_keys(env) == []

    def test_a_header_that_cannot_be_read_is_retried_not_failed(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.header_error = RuntimeError("SlowDown")
        result = env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert len(result["batchItemFailures"]) == 1
        item = env.file_item(sid, fid)
        assert item["state"] == "UPLOADED" and "moveClaimedAt" not in item and item["lastMoveError"] == "moveFailed"

    def test_a_reserved_folder_name_below_the_asset_moves_like_any_other(self, env):
        """Option B (#1528): a folder named pipeline below the asset is stored, as the one-shot upload stores it."""
        sid = env.create()
        fid = env.upload_file(sid, "src/pipeline/run.py", b"print(1)")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.file_item(sid, fid)["state"] == "DONE"
        assert env.final_object(f"{FINAL}src/pipeline/run.py")["Body"].read() == b"print(1)"

    def test_a_final_key_under_a_system_prefix_is_refused_at_move_time(self, env, monkeypatch):
        """The move repeats the bucket-root system-prefix rule of registration."""
        import sys
        checks = sys.modules[fin.check_file.__module__]
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        monkeypatch.setattr(checks, "lands_in_system_prefix", lambda key, prefix="": True)
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.file_item(sid, fid)["error"]["code"] == "reservedPath"

    def test_a_staged_object_of_another_size_is_refused_on_an_unversioned_bucket(self, unversioned):
        env = unversioned
        sid = env.create()
        fid = env.upload_file(sid, "a.txt", b"12345")
        item = env.file_item(sid, fid)
        env.s3.put_object(Bucket=item["stagedBucket"], Key=item["stagedKey"], Body=b"a much longer replacement")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.file_item(sid, fid)["error"]["code"] == "sizeChanged" and _final_keys(env) == []

    def test_the_move_is_pinned_to_the_staged_version_when_the_key_is_written_again(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt", b"original")
        item = env.file_item(sid, fid)
        assert item["stagedVersionId"]
        env.s3.put_object(Bucket=item["stagedBucket"], Key=item["stagedKey"], Body=b"a later write at the same key")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "DONE"
        assert env.final_object(f"{FINAL}a.txt")["Body"].read() == b"original"

    def test_a_missing_staged_object_fails_the_file_with_a_generic_error(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        item = env.file_item(sid, fid)
        env.s3.delete_object(Bucket=item["stagedBucket"], Key=item["stagedKey"], VersionId=item["stagedVersionId"])
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        failed = env.file_item(sid, fid)
        assert failed["error"]["code"] == "stagedMissing"
        assert BUCKET not in str(failed["error"]) and "temp-uploads" not in str(failed["error"])

    def test_a_deleted_asset_skips_the_file(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.file_item(sid, fid)["error"]["code"] == "assetRemoved"

    def test_the_staging_prefix_is_reserved_so_no_trigger_fires_for_a_staged_object(self, env):
        from common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        item = env.file_item(sid, fid)
        assert "temp-uploads" in RESERVED_S3_PREFIX_FOLDERS and "/temp-uploads/" in "/" + item["stagedKey"]
        assert not item["finalKey"].startswith("assets/temp-uploads/")


@pytest.mark.unit
class TestPartialFailureRetryAndRedrive:
    def test_one_failed_message_in_a_batch_is_reported_and_the_others_complete(self, env, monkeypatch):
        sid = env.create()
        good = env.upload_file(sid, "good.txt")
        bad = env.upload_file(sid, "bad.txt")
        original = fin._copy_into_asset

        def flaky(item, environment, source_head):
            if item["relativeKey"] == "/bad.txt":
                raise ClientError({"Error": {"Code": "SlowDown", "Message": "slow"}}, "CopyObject")
            return original(item, environment, source_head)

        monkeypatch.setattr(fin, "_copy_into_asset", flaky)
        result = env.run(env.message("moveFiles", sid, fileIds=[good]), env.message("moveFiles", sid, fileIds=[bad]))
        failed_ids = [entry["itemIdentifier"] for entry in result["batchItemFailures"]]
        assert failed_ids == [env.last_records[1]["messageId"]]
        assert env.state(sid, good) == "DONE" and env.state(sid, bad) == "UPLOADED"
        # The redelivery succeeds once S3 recovers, and the good file is a no-op the second time.
        monkeypatch.setattr(fin, "_copy_into_asset", original)
        again = env.run(env.message("moveFiles", sid, fileIds=[good]), env.message("moveFiles", sid, fileIds=[bad]))
        assert again == {"batchItemFailures": []}
        assert env.state(sid, bad) == "DONE"
        assert len(_final_keys(env)) == 2

    def test_a_file_that_keeps_failing_is_failed_after_its_attempts(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        monkeypatch.setattr(fin, "_copy_into_asset", MagicMock(side_effect=RuntimeError("boom")))
        for _ in range(us.MAX_FILE_ATTEMPTS + 1):
            env.run(env.message("moveFiles", sid, fileIds=[fid]))
        item = env.file_item(sid, fid)
        assert item["state"] == "FAILED" and item["error"]["code"] == "moveFailed"

    def test_a_redelivered_message_after_a_copy_that_landed_does_not_copy_again(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt", b"payload")
        # The first attempt copies, then dies before it records anything.
        real_record = fin.moves.record_landed
        monkeypatch.setattr(fin.moves, "record_landed", MagicMock(side_effect=RuntimeError("died")))
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert len(env.copies) == 1 and env.state(sid, fid) == "UPLOADED"
        monkeypatch.setattr(fin.moves, "record_landed", real_record)
        result = env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert result == {"batchItemFailures": []}
        assert len(env.copies) == 1, "the object that landed carries the move token, so it is not written twice"
        assert env.state(sid, fid) == "DONE"
        versions = env.s3.list_object_versions(Bucket=BUCKET, Prefix=f"{FINAL}a.txt")["Versions"]
        assert len(versions) == 1

    def test_a_recorded_landing_deletes_the_staged_object_and_finishes_without_a_copy(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        env.files.update_item(Key={"uploadId": sid, "fileId": fid}, UpdateExpression="SET #s = :s, landedAt = :t",
                              ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":s": "UPLOADED", ":t": "now"})
        before = len(env.copies)
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert len(env.copies) == before and env.state(sid, fid) == "DONE"

    def test_an_invalid_message_is_reported_failed_so_it_reaches_the_dlq(self, env):
        result = env.run({"v": 2, "type": "moveFiles", "uploadId": "x"}, {"v": 1, "type": "nope", "uploadId": "y"})
        # A poison message is redelivered and dead-lettered (its alarm fires), never dropped silently.
        assert len(result["batchItemFailures"]) == 2

    def test_a_message_that_cannot_send_its_next_range_is_retried(self, env, monkeypatch):
        sid, _ids = env.session_with(["a.txt", "b.txt", "c.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        monkeypatch.setattr(fin, "_move_many", lambda file_ids, move_env: ({}, file_ids[0]))
        env.fin_queue.send_message.side_effect = RuntimeError("queue down")
        result = env.run(env.message("moveRange", sid, afterFileId="", limit=1))
        assert len(result["batchItemFailures"]) == 1


@pytest.mark.unit
class TestDuplicateDelivery:
    def test_a_live_claim_makes_a_duplicate_back_off_without_copying(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        claimed = moves.claim_move(env.files, env.file_item(sid, fid))
        assert claimed and claimed["state"] == "MOVING"
        assert env.run(env.message("moveFiles", sid, fileIds=[fid])) == {"batchItemFailures": []}
        assert env.copies == [] and env.state(sid, fid) == "MOVING"

    def test_an_expired_claim_is_taken_over(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.files.update_item(Key={"uploadId": sid, "fileId": fid}, UpdateExpression="SET #s = :m, moveClaimedAt = :t",
                              ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":m": "MOVING", ":t": int(time.time()) - 10 * 60})
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "DONE"

    def test_a_file_handed_to_the_copy_engine_is_never_taken_over(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.files.update_item(Key={"uploadId": sid, "fileId": fid},
                              UpdateExpression="SET #s = :m, moveClaimedAt = :t, copyJobId = :j",
                              ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":m": "MOVING", ":t": 1, ":j": "job"})
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "MOVING" and env.copies == []

    def test_two_deliveries_that_read_the_file_before_either_claimed_it_claim_it_once(self, env):
        # Both workers hold the same UPLOADED read; DynamoDB's conditional write lets exactly one claim win.
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        stale_read = env.file_item(sid, fid)
        first = moves.claim_move(env.files, stale_read)
        second = moves.claim_move(env.files, stale_read)
        assert first is not None and first["moveAttempts"] == 1
        assert second is None
        assert env.run(env.message("moveFiles", sid, fileIds=[fid])) == {"batchItemFailures": []}
        assert env.copies == [] and env.state(sid, fid) == "MOVING"

    def test_two_deliveries_that_both_read_the_session_as_completing_settle_it_and_emit_once(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        stale_head = env.head(sid)
        assert stale_head["status"] == "COMPLETING"
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.head(sid)["status"] == "COMPLETED"
        # The slower worker still holds the head it read before the first settled.
        counts = {"DONE": 1}
        assert moves.settle_head(env.uploads, stale_head, "COMPLETED", counts) is None
        env.events.put_events.reset_mock()
        assert fin.events.emit_once(env.events, env.uploads, "bus", "vams-test", fin.events.DETAIL_TYPE_COMPLETED,
                                    stale_head, counts, "COMPLETED") is False
        env.events.put_events.assert_not_called()

    def test_a_settle_message_for_a_settled_session_emits_nothing_more(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        env.run(env.message("settle", sid), env.message("settle", sid))
        assert env.events.put_events.call_count == 1

    def test_a_publish_failure_releases_the_claim_and_the_redelivery_emits_the_event(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.events.put_events.side_effect = RuntimeError("bus down")
        result = env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert len(result["batchItemFailures"]) == 1
        head = env.head(sid)
        assert head["status"] == "COMPLETED" and "eventEmittedAt" not in head
        env.events.put_events.side_effect = None
        assert env.run(env.message("settle", sid)) == {"batchItemFailures": []}
        assert "eventEmittedAt" in env.head(sid) and env.events.put_events.call_count == 2

    def test_a_refused_entry_counts_as_a_failed_publish(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.events.put_events.return_value = {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "ThrottlingException"}]}
        assert len(env.run(env.message("moveRange", sid, afterFileId="", limit=50))["batchItemFailures"]) == 1
        assert "eventEmittedAt" not in env.head(sid)

    def test_no_bus_configured_emits_and_claims_nothing(self, env, monkeypatch):
        monkeypatch.setattr(fin, "EVENT_BUS_NAME", "")
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.head(sid)["status"] == "COMPLETED" and "eventEmittedAt" not in env.head(sid)
        env.events.put_events.assert_not_called()


@pytest.mark.unit
class TestSettleOutcome:
    @pytest.mark.parametrize("counts,expected", [
        ({"DONE": 3}, "COMPLETED"),
        ({"DONE": 2, "SKIPPED": 1}, "COMPLETED"),
        ({"SKIPPED": 2}, "COMPLETED"),
        ({"DONE": 2, "FAILED": 1}, "COMPLETED_WITH_ERRORS"),
        ({"FAILED": 2}, "FAILED"),
        ({"FAILED": 1, "SKIPPED": 1}, "FAILED"),
        ({"DONE": 2, "UPLOADED": 1}, None),
        ({"DONE": 2, "MOVING": 1}, None),
        ({"DONE": 2, "PENDING": 1}, None),
        ({}, "COMPLETED"),
    ])
    def test_outcome_from_file_counts(self, counts, expected):
        assert moves.settle_outcome(counts) == expected

    def test_a_session_with_a_file_still_moving_does_not_settle(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        moves.claim_move(env.files, env.file_item(sid, ids["a.txt"]))
        assert fin.settle_session(sid, time.monotonic() + 30) == "waiting"
        assert env.head(sid)["status"] == "COMPLETING"


class _LazyFiles:
    """A files table of N UPLOADED items that exist only while a page of them is being read: the memory the
    consumer holds is what it asks for, never the session."""

    def __init__(self, total):
        self.total = total
        self.largest_page = 0
        self.calls = 0

    def query(self, **kwargs):
        self.calls += 1
        start = 0
        if kwargs.get("ExclusiveStartKey"):
            start = int(kwargs["ExclusiveStartKey"]["fileId"][:8]) + 1
        limit = min(kwargs.get("Limit", 1000), 1000)
        stop = min(start + limit, self.total)
        items = [{"uploadId": "s", "fileId": ("%08d" % index).ljust(26, "a"), "state": "DONE"}
                 for index in range(start, stop)]
        self.largest_page = max(self.largest_page, len(items))
        response = {"Items": items}
        if stop < self.total:
            response["LastEvaluatedKey"] = {"uploadId": "s", "fileId": items[-1]["fileId"]}
        return response


@pytest.mark.unit
class TestLargeSession:
    def test_a_hundred_thousand_files_are_counted_in_bounded_pages(self):
        table = _LazyFiles(100_000)
        counts, complete = us.count_file_states(table, "s")
        assert complete and counts == {"DONE": 100_000}
        assert table.largest_page <= 1000 and table.calls == 100

    def test_a_range_reads_only_its_own_files(self):
        table = _LazyFiles(100_000)
        rows, next_key = us.query_files_page(table, "s", {"uploadId": "s", "fileId": "00050000".ljust(26, "a")}, 50,
                                             projection="fileId, #state", consistent=True)
        assert len(rows) == 50 and table.largest_page <= 50
        assert next_key["fileId"] == rows[-1]["fileId"] and table.calls == 1


@pytest.mark.unit
class TestLargeFileCompletion:
    def test_a_file_over_the_synchronous_limit_is_completed_by_the_finaliser_and_then_moved(self, env, monkeypatch):
        monkeypatch.setattr(svc.us, "SYNC_COMPLETE_MAX_BYTES", 1)
        sid = env.create()
        fid = env.upload_file(sid, "big.bin", b"0123456789", complete=False)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 202 and body["status"] == "queued"
        queued = [call.kwargs["MessageBody"] for call in env.queue.send_message.call_args_list]
        assert any('"completeFile"' in message for message in queued)
        assert env.state(sid, fid) == "PENDING"
        env.run(env.message("completeFile", sid, fileId=fid))
        assert env.state(sid, fid) == "UPLOADED"
        assert [m for m in env.sent() if m["type"] == "moveFiles" and m["fileIds"] == [fid]]
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "DONE"

    def test_a_file_with_parts_missing_stays_pending_for_the_client(self, env, monkeypatch):
        monkeypatch.setattr(svc.us, "SYNC_COMPLETE_MAX_BYTES", 1)
        sid = env.create(partSizeBytes=5 * 1024 * 1024)
        big = {"relativeKey": "/big.bin", "sizeBytes": 6 * 1024 * 1024, "contentType": "text/plain"}
        row = env.register(sid, [big])[0]
        env.call("POST", f"/uploads/sessions/{sid}/files/{row['fileId']}/parts/urls", {"fromPart": 1})
        assert env.run(env.message("completeFile", sid, fileId=row["fileId"])) == {"batchItemFailures": []}
        assert env.state(sid, row["fileId"]) == "PENDING"

    def _parts_keep_changing(self, env, monkeypatch, sid, fid):
        """The file's parts are rewritten by another client between every listing and completion."""
        def changing(**kwargs):
            raise ClientError({"Error": {"Code": "InvalidPart", "Message": "x"}}, "CompleteMultipartUpload")
        monkeypatch.setattr(fin.s3, "complete_multipart_upload", changing)

    def test_parts_rewritten_during_completion_are_completed_again_later_not_failed(self, env, monkeypatch):
        # A second client (an earlier run still alive) re-sends parts on a KMS bucket: each rewrite changes the
        # part's ETag, so S3 answers InvalidPart twice. The file stays PENDING, its upload is kept, and the
        # completion is queued again with a delay and the next round number.
        monkeypatch.setattr(svc.us, "SYNC_COMPLETE_MAX_BYTES", 1)
        sid = env.create()
        fid = env.upload_file(sid, "big.bin", b"0123456789", complete=False)
        self._parts_keep_changing(env, monkeypatch, sid, fid)
        env.fin_queue.send_message.reset_mock()
        assert env.run(env.message("completeFile", sid, fileId=fid)) == {"batchItemFailures": []}
        item = env.file_item(sid, fid)
        assert item["state"] == "PENDING" and item.get("s3UploadId")
        again = [call.kwargs for call in env.fin_queue.send_message.call_args_list]
        assert len(again) == 1 and again[0]["DelaySeconds"] == fin.PARTS_CHANGED_DELAY_SECONDS
        body = json.loads(again[0]["MessageBody"])
        assert (body["type"], body["fileId"], body["round"]) == ("completeFile", fid, 1)
        uploads = env.s3.list_multipart_uploads(Bucket=item["stagedBucket"]).get("Uploads", [])
        assert any(u["UploadId"] == item["s3UploadId"] for u in uploads), "the staged upload is not aborted"

    def test_parts_that_keep_changing_for_every_round_fail_the_file(self, env, monkeypatch):
        monkeypatch.setattr(svc.us, "SYNC_COMPLETE_MAX_BYTES", 1)
        sid = env.create()
        fid = env.upload_file(sid, "big.bin", b"0123456789", complete=False)
        self._parts_keep_changing(env, monkeypatch, sid, fid)
        env.fin_queue.send_message.reset_mock()
        last = env.message("completeFile", sid, fileId=fid, round=fin.PARTS_CHANGED_MAX_ROUNDS - 1)
        assert env.run(last) == {"batchItemFailures": []}
        item = env.file_item(sid, fid)
        assert item["state"] == "FAILED" and item["error"]["code"] == "partsChanged"
        assert not env.fin_queue.send_message.call_args_list

    def test_parts_changed_on_the_synchronous_route_answer_409_with_a_clear_message(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "small.bin", b"0123456789", complete=False)
        monkeypatch.setattr(svc.s3, "complete_multipart_upload", lambda **kwargs: (_ for _ in ()).throw(
            ClientError({"Error": {"Code": "InvalidPart", "Message": "x"}}, "CompleteMultipartUpload")))
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 409 and body["status"] == "partsChanged" and "another upload" in body["message"]
        assert env.state(sid, fid) == "PENDING"


@pytest.mark.unit
class TestCleanupCheck:
    def test_the_delayed_pass_aborts_an_upload_stored_on_a_cancelled_file_and_verifies_cleanup(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt", complete=False)
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        item = env.file_item(sid, fid)
        assert item["state"] == "CANCELLED"
        # A part-URL call that claimed creation before the cancel stores an upload id afterwards.
        late = env.s3.create_multipart_upload(Bucket=item["stagedBucket"], Key=item["stagedKey"])
        env.files.update_item(Key={"uploadId": sid, "fileId": fid}, UpdateExpression="SET s3UploadId = :u",
                              ExpressionAttributeValues={":u": late["UploadId"]})
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID}, UpdateExpression="REMOVE cleanupVerifiedAt")
        assert len(env.multipart_uploads()) == 1
        assert env.run(env.message("cleanupCheck", sid)) == {"batchItemFailures": []}
        assert env.multipart_uploads() == []
        assert "cleanupVerifiedAt" in env.head(sid)
        assert len(env.audited("uploadSessionCleanup")) == 1

    def test_a_failed_cleanup_is_retried(self, env, monkeypatch):
        sid = env.create()
        env.upload_file(sid, "a.txt")
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        monkeypatch.setattr(fin.us, "cleanup_files", lambda *a, **k: (0, 1, False))
        assert len(env.run(env.message("cleanupCheck", sid))["batchItemFailures"]) == 1

    def test_a_session_that_is_not_cancelled_is_left_alone(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.run(env.message("cleanupCheck", sid))
        assert env.state(sid, fid) == "UPLOADED"


@pytest.mark.unit
class TestAssetRemovedWhileMoving:
    """S2-D9: after a permanent delete or an archive, nothing lands in the asset and no asset is re-created."""

    def _assert_refused(self, env, sid, ids):
        assert _final_keys(env) == [], "no object may land in a removed or archived asset"
        for fid in ids.values():
            item = env.file_item(sid, fid)
            assert item["state"] == "SKIPPED" and item["error"]["code"] == "assetRemoved"
        assert _staged_versions(env) == [], "the staged objects are cleaned"
        assert env.head(sid)["status"] == "CANCELLED" and env.head(sid)["cancelledReason"] == "assetRemoved"

    def test_a_deleted_asset_gets_no_files_and_the_session_is_cancelled(self, env):
        sid, ids = env.session_with(["a.txt", "b.txt", "c.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        self._assert_refused(env, sid, ids)
        assert env.events.put_events.call_count == 0

    def test_an_archived_asset_gets_no_files(self, env):
        sid, ids = env.session_with(["a.txt", "b.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        record = env.assets.get_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})["Item"]
        env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        env.assets.put_item(Item={**record, "databaseId": DATABASE_ID + "#deleted"})
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        self._assert_refused(env, sid, ids)

    def test_an_autoMove_file_is_refused_when_the_asset_was_removed_after_it_uploaded(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        self._assert_refused(env, sid, {"a.txt": fid})

    def test_an_asset_deleted_in_the_middle_of_a_sweep_stops_the_remaining_files(self, env, monkeypatch):
        sid, ids = env.session_with([f"f{i}.txt" for i in range(6)], completionMode="holdUntilComplete")
        env.complete_session(sid)
        original = fin._move_many
        monkeypatch.setattr(fin, "ASSET_RECHECK_SECONDS", 0)

        def move_then_delete(file_ids, move_env):
            result = original(file_ids, move_env)
            env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
            return result

        monkeypatch.setattr(fin, "_move_many", move_then_delete)
        env.run(env.message("moveRange", sid, afterFileId="", limit=2))
        states = sorted(env.state(sid, fid) for fid in ids.values())
        assert states.count("DONE") == 2, "only the first page moved before the delete"
        assert len(_final_keys(env)) == 2
        monkeypatch.setattr(fin, "_move_many", original)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert len(_final_keys(env)) == 2
        assert env.head(sid)["status"] == "CANCELLED"

    def test_a_copy_that_completes_after_the_cancel_is_taken_back_out(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        original = fin.copy_s3_object_repeat_safe

        def copy_then_remove_the_asset(*args, **kwargs):
            version = original(*args, **kwargs)
            env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
            us.set_head_status(env.uploads, env.head(sid), "CANCELLED", ("OPEN",), {"cancelledReason": "assetRemoved"})
            return version

        monkeypatch.setattr(fin, "copy_s3_object_repeat_safe", copy_then_remove_the_asset)
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        item = env.file_item(sid, fid)
        assert item["state"] == "SKIPPED" and item["error"]["code"] == "assetRemoved"
        versions = env.s3.list_object_versions(Bucket=BUCKET, Prefix=FINAL)
        assert not versions.get("Versions") and not versions.get("DeleteMarkers"), "the written version is deleted"
        assert _staged_versions(env) == []

    def test_only_the_version_this_move_wrote_is_deleted(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        key = f"{FINAL}a.txt"
        env.s3.put_object(Bucket=BUCKET, Key=key, Body=b"older, not ours")
        original = fin.copy_s3_object_repeat_safe

        def copy_then_cancel(*args, **kwargs):
            version = original(*args, **kwargs)
            us.set_head_status(env.uploads, env.head(sid), "CANCELLED", ("OPEN",), {"cancelledReason": "assetRemoved"})
            return version

        monkeypatch.setattr(fin, "copy_s3_object_repeat_safe", copy_then_cancel)
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        versions = env.s3.list_object_versions(Bucket=BUCKET, Prefix=key)["Versions"]
        assert len(versions) == 1 and env.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"older, not ours"

    def _cancelled_with_a_leftover(self, env, age_seconds):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        item = env.file_item(sid, fid)
        token = "tok123"
        mine = env.s3.put_object(Bucket=BUCKET, Key=item["finalKey"], Body=b"mine",
                                 Metadata=fin.encode_metadata({fin.VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY: token}))
        env.files.update_item(Key={"uploadId": sid, "fileId": fid},
                              UpdateExpression="SET #s = :s, moveToken = :t, finalVersionId = :v",
                              ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":s": "SKIPPED", ":t": token, ":v": mine["VersionId"]})
        env.uploads.update_item(
            Key={"uploadId": sid, "assetId": ASSET_ID},
            UpdateExpression="SET #s = :c, cancelledReason = :r, cancelledEpoch = :e, cancelledAt = :a",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "CANCELLED", ":r": "assetRemoved", ":e": int(time.time()) - age_seconds,
                                       ":a": "2020-01-01T00:00:00+00:00"})
        return sid, item["finalKey"], mine["VersionId"]

    def test_a_leftover_is_swept_by_the_cleanup_pass_once_the_leases_ended(self, env):
        sid, key, mine = self._cancelled_with_a_leftover(env, age_seconds=3600)
        newer = env.s3.put_object(Bucket=BUCKET, Key=key, Body=b"somebody else's newer version")
        env.run(env.message("cleanupCheck", sid))
        versions = {v["VersionId"] for v in env.s3.list_object_versions(Bucket=BUCKET, Prefix=key)["Versions"]}
        assert versions == {newer["VersionId"]}, "our version is gone, the other one is left alone"
        assert env.head(sid).get("cleanupVerifiedAt")

    def test_a_foreign_object_at_a_file_key_is_not_swept(self, env):
        sid, key, mine = self._cancelled_with_a_leftover(env, age_seconds=3600)
        env.s3.delete_object(Bucket=BUCKET, Key=key, VersionId=mine)
        env.s3.put_object(Bucket=BUCKET, Key=key, Body=b"not ours")
        env.run(env.message("cleanupCheck", sid))
        assert env.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"not ours"

    def test_the_sweep_waits_for_the_lease_of_a_move_that_started_before_the_cancel(self, env):
        sid, key, mine = self._cancelled_with_a_leftover(env, age_seconds=10)
        env.run(env.message("cleanupCheck", sid))
        assert [v["VersionId"] for v in env.s3.list_object_versions(Bucket=BUCKET, Prefix=key)["Versions"]] == [mine]
        later = [m for m in env.sent() if m["type"] == "cleanupCheck"]
        assert len(later) == 1
        assert env.fin_queue.send_message.call_args.kwargs["DelaySeconds"] > 0
        assert not env.head(sid).get("cleanupVerifiedAt")

    def test_the_asset_record_is_read_once_per_batch_and_the_head_before_every_move(self, env, monkeypatch):
        sid, ids = env.session_with([f"f{i}.txt" for i in range(4)], completionMode="holdUntilComplete")
        env.complete_session(sid)
        reads = {"asset": 0, "head": 0}
        real_get = fin.asset_table.get_item
        real_head = fin.us.get_head
        monkeypatch.setattr(fin.asset_table, "get_item",
                            lambda **kw: (reads.__setitem__("asset", reads["asset"] + 1), real_get(**kw))[1],
                            raising=False)
        monkeypatch.setattr(fin.us, "get_head",
                            lambda *a, **kw: (reads.__setitem__("head", reads["head"] + 1), real_head(*a, **kw))[1])
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert reads["asset"] <= 3, "the asset record is cached for a few seconds, not read per file"
        assert reads["head"] >= 8, "the head is read before and after every file"

    def test_a_cancelled_session_moves_nothing_more(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID}, UpdateExpression="SET #s = :c",
                                ExpressionAttributeNames={"#s": "status"},
                                ExpressionAttributeValues={":c": "CANCELLED"})
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert _final_keys(env) == []


@pytest.mark.unit
class TestSessionService:
    def test_a_completing_session_that_nothing_moves_is_asked_to_move_again_once_per_window(self, env):
        sid, _ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.queue.reset_mock()
        env.call("GET", f"/uploads/sessions/{sid}")
        assert env.queue.send_message.call_count == 0, "a fresh COMPLETING session is not stuck"
        old = int(time.time()) - 20 * 60
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="SET movesRequestedEpoch = :t", ExpressionAttributeValues={":t": old})
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="SET moveCursor = :c", ExpressionAttributeValues={":c": "f00042"})
        env.call("GET", f"/uploads/sessions/{sid}")
        env.call("GET", f"/uploads/sessions/{sid}")
        assert env.queue.send_message.call_count == 1
        body = json.loads(env.queue.send_message.call_args.kwargs["MessageBody"])
        assert body["type"] == "moveRange" and body["afterFileId"] == "f00042", "resumes from the cursor"

    def test_an_expired_session_emits_one_expired_event_when_it_is_cleaned(self, env, monkeypatch):
        monkeypatch.setattr(svc, "events_client", env.events)
        monkeypatch.setattr(svc, "EVENT_BUS_NAME", "orchestration-bus")
        monkeypatch.setattr(svc, "EVENT_SOURCE_PREFIX", "vams-test")
        sid = env.create()
        env.upload_file(sid, "a.txt")
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="SET sessionExpiresAt = :t",
                                ExpressionAttributeValues={":t": int(time.time()) - 60})
        status, _, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 410
        env.call("GET", f"/uploads/sessions/{sid}")
        env.events.put_events.assert_called_once()
        entry = env.events.put_events.call_args.kwargs["Entries"][0]
        assert entry["DetailType"] == "uploadSession.expired" and '"EXPIRED"' in entry["Detail"]
        assert env.head(sid)["status"] == "EXPIRED"


@pytest.mark.unit
class TestEngineOutcome:
    def _moving(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        moves.claim_move(env.files, env.file_item(sid, fid))
        return sid, fid

    def test_a_copied_file_is_recorded_done_with_its_version(self, env):
        sid, fid = self._moving(env)
        assert moves.record_engine_outcome(env.files, sid, fid, True, version_id="v1")
        item = env.file_item(sid, fid)
        assert item["state"] == "DONE" and item["finalVersionId"] == "v1"
        assert moves.record_engine_outcome(env.files, sid, fid, True, version_id="v1"), "a repeat is a no-op"

    def test_a_failed_copy_is_recorded_failed_and_a_later_success_never_overwrites_a_landed_file(self, env):
        sid, fid = self._moving(env)
        assert moves.record_engine_outcome(env.files, sid, fid, False, "boom")
        item = env.file_item(sid, fid)
        assert item["state"] == "FAILED" and item["error"]["code"] == "copyFailed" and "boom" not in str(item["error"])
        assert not moves.record_engine_outcome(env.files, sid, fid, True)
        assert moves.record_engine_outcome(env.files, sid, fid, True, over_failed=True, version_id="v2")
        assert env.state(sid, fid) == "DONE"

    def test_a_done_file_is_not_turned_into_a_failure(self, env):
        sid, fid = self._moving(env)
        moves.record_engine_outcome(env.files, sid, fid, True)
        assert not moves.record_engine_outcome(env.files, sid, fid, False, "late failure")
        assert env.state(sid, fid) == "DONE"

    def test_the_legacy_outcome_writer_leaves_a_session_head_alone(self, env):
        from common import uploadStatus
        sid, fid = self._moving(env)
        before = env.head(sid)
        assert uploadStatus.record_async_file_outcome(env.uploads, sid, ASSET_ID, "/a.txt", True) is False
        assert env.head(sid)["status"] == before["status"] and "asyncFiles" not in env.head(sid)

    def test_the_copy_job_of_a_session_file_names_its_file_item(self):
        from common import largeObjectCopy as loc
        job = loc.build_job(kind=loc.KIND_UPLOAD, source={"bucket": "b", "key": "k"}, dest={"bucket": "b", "key": "d"},
                            metadata={}, content_headers={}, database_id="d", asset_id="a", upload_id="u",
                            upload_type="assetFile", relative_key="/a", change_user_id="alice", scope_id="u",
                            session_file_id="f" * 26)
        assert job["sessionFileId"] == "f" * 26
        plain = loc.build_job(kind=loc.KIND_UPLOAD, source={"bucket": "b", "key": "k"},
                              dest={"bucket": "b", "key": "d"},
                              metadata={}, content_headers={}, database_id="d", asset_id="a", upload_id="u",
                              upload_type="assetFile", relative_key="/a", change_user_id="alice", scope_id="u")
        assert "sessionFileId" not in plain


@pytest.mark.unit
class TestEngineHandOff:
    def test_a_file_over_the_engine_threshold_is_handed_to_the_engine_and_owned_by_it(self, env, monkeypatch):
        from common import largeObjectCopy as loc
        machine = "arn:aws:states:us-east-1:123456789012:stateMachine:x"
        monkeypatch.setattr(loc, "state_machine_arn", lambda environ=None: machine)
        monkeypatch.setattr(loc, "API_UPLOAD_ENGINE_THRESHOLD_BYTES", 3)
        started = []
        monkeypatch.setattr(loc, "start_copy_job", lambda table, sfn, arn, job, **kw: started.append(job) or "exec")
        monkeypatch.setattr(fin, "_copy_jobs", lambda: MagicMock())
        sid = env.create()
        fid = env.upload_file(sid, "big.bin", b"0123456789")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        item = env.file_item(sid, fid)
        assert item["state"] == "MOVING" and item["copyJobId"] and "moveClaimedAt" not in item
        assert started and started[0]["sessionFileId"] == fid and started[0]["uploadId"] == sid
        assert started[0]["changeUserId"] == "alice" and env.copies == []
        # A redelivery leaves the file to the engine.
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert len(started) == 1 and env.state(sid, fid) == "MOVING"
        # The engine records the outcome; a settle message then ends the session.
        moves.record_engine_outcome(env.files, sid, fid, True, version_id="v1")
        env.complete_session(sid)
        env.run(env.message("settle", sid))
        assert env.head(sid)["status"] == "COMPLETED"


@pytest.mark.unit
class TestSubscriberEmail:
    def _mails(self, env):
        return [call for call in env.mailer.invoke.call_args_list]

    def test_a_settled_session_asks_for_one_subscription_email_not_one_per_file(self, env):
        sid, _ids = env.session_with(["a.txt", "b.txt", "c.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        mails = self._mails(env)
        assert len(mails) == 1
        call = mails[0].kwargs
        assert call["FunctionName"] == "send-email-function" and call["InvocationType"] == "Event"
        assert json.loads(call["Payload"]) == {"databaseId": DATABASE_ID, "assetId": ASSET_ID}

    def test_a_repeated_settle_sends_nothing_more(self, env):
        sid, _ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        env.run(env.message("settle", sid), env.message("moveRange", sid, afterFileId="", limit=50))
        assert len(self._mails(env)) == 1

    def test_autoMove_files_that_landed_before_the_session_was_completed_still_notify_once_at_settle(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert self._mails(env) == [], "no email while the session is open"
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert len(self._mails(env)) == 1

    def test_a_session_where_no_file_landed_sends_no_email(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.executable_keys.add(env.file_item(sid, ids["a.txt"])["stagedKey"])
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.head(sid)["status"] == "FAILED" and self._mails(env) == []

    def test_a_failed_email_request_does_not_fail_the_settle(self, env):
        env.mailer.invoke.side_effect = RuntimeError("throttled")
        sid, _ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        assert env.run(env.message("moveRange", sid, afterFileId="", limit=50)) == {"batchItemFailures": []}
        assert env.head(sid)["status"] == "COMPLETED"

    def test_no_function_configured_sends_nothing(self, env, monkeypatch):
        monkeypatch.setattr(fin, "SEND_EMAIL_FUNCTION_NAME", "")
        sid, _ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert self._mails(env) == []


@pytest.mark.unit
class TestSettleRace:
    """S3-D1: a session completed while its last file is moving must settle without waiting for a read."""

    def test_the_move_that_finishes_after_the_session_was_completed_settles_it(self, env, monkeypatch):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        real_finish = moves.finish_move
        seen = {}

        def finish_after_complete(files_table, item):
            if not seen:
                seen["done"] = True
                # While the file is MOVING (the worker read the session as OPEN): the user completes the session
                # and the range finds the file busy.
                env.complete_session(sid)
                env.run(env.message("moveRange", sid, afterFileId="", limit=50))
                assert env.head(sid)["status"] == "COMPLETING"
            return real_finish(files_table, item)

        monkeypatch.setattr(fin.moves, "finish_move", finish_after_complete)
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.state(sid, fid) == "DONE"
        assert env.head(sid)["status"] == "COMPLETED", "the moveFiles worker settles it; no GET nudge is needed"
        env.events.put_events.assert_called_once()

    def test_a_move_that_finishes_before_the_session_is_completed_leaves_the_settle_to_the_range(self, env):
        sid = env.create()
        fid = env.upload_file(sid, "a.txt")
        env.run(env.message("moveFiles", sid, fileIds=[fid]))
        assert env.head(sid)["status"] == "OPEN"
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.head(sid)["status"] == "COMPLETED"


@pytest.mark.unit
class TestEventDelivery:
    """S3-D4: an event claimed before publish is not lost when the writer dies."""

    def _settled(self, env):
        sid, _ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        return sid

    def test_a_published_event_is_confirmed(self, env):
        sid = self._settled(env)
        head = env.head(sid)
        assert head["eventEmittedAt"] and head["eventClaimedAt"]
        env.events.put_events.assert_called_once()

    def test_a_stale_claim_without_confirmation_is_published_again_by_the_next_read(self, env):
        sid = self._settled(env)
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="REMOVE eventEmittedAt SET eventClaimedAt = :old",
                                ExpressionAttributeValues={":old": int(time.time()) - 3600})
        env.events.put_events.reset_mock()
        assert env.run(env.message("settle", sid)) == {"batchItemFailures": []}
        env.events.put_events.assert_called_once()
        assert env.head(sid)["eventEmittedAt"]

    def test_a_fresh_claim_is_left_to_its_writer(self, env):
        sid = self._settled(env)
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="REMOVE eventEmittedAt SET eventClaimedAt = :now",
                                ExpressionAttributeValues={":now": int(time.time())})
        env.events.put_events.reset_mock()
        env.run(env.message("settle", sid))
        env.events.put_events.assert_not_called()

    def test_a_confirmed_event_is_never_published_again(self, env):
        sid = self._settled(env)
        env.events.put_events.reset_mock()
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="SET eventClaimedAt = :old",
                                ExpressionAttributeValues={":old": int(time.time()) - 3600})
        env.run(env.message("settle", sid), env.message("moveRange", sid, afterFileId="", limit=50))
        env.events.put_events.assert_not_called()


@pytest.mark.unit
class TestSkipFailedAtMoveTime:
    """A file refused at move time is SKIPPED when the session was completed with skipFailed."""

    def _refuse_b(self, env, sid, ids):
        env.databases.put_item(Item={"databaseId": DATABASE_ID, "restrictFileUploadsToExtensions": ".txt"})
        env.files.update_item(Key={"uploadId": sid, "fileId": ids["b.txt"]},
                              UpdateExpression="SET relativeKey = :k", ExpressionAttributeValues={":k": "/b.glb"})

    def test_with_skipFailed_a_refused_file_is_skipped_and_the_session_completes(self, env):
        sid, ids = env.session_with(["a.txt", "b.txt"], completionMode="holdUntilComplete")
        self._refuse_b(env, sid, ids)
        env.complete_session(sid, skipFailed=True)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        skipped = env.file_item(sid, ids["b.txt"])
        assert skipped["state"] == "SKIPPED" and skipped["error"]["code"] == "extensionNotAllowed"
        assert env.state(sid, ids["a.txt"]) == "DONE"
        assert env.head(sid)["status"] == "COMPLETED"
        leftover = [v for v in _staged_versions(env) if skipped["stagedKey"] == v["Key"]]
        assert not leftover, "its staged object is removed"

    def test_without_skipFailed_the_same_refusal_ends_with_errors(self, env):
        sid, ids = env.session_with(["a.txt", "b.txt"], completionMode="holdUntilComplete")
        self._refuse_b(env, sid, ids)
        env.complete_session(sid)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.state(sid, ids["b.txt"]) == "FAILED"
        assert env.head(sid)["status"] == "COMPLETED_WITH_ERRORS"

    def test_with_skipFailed_and_nothing_landed_the_session_still_completes(self, env):
        sid, ids = env.session_with(["a.txt"], completionMode="holdUntilComplete")
        env.executable_keys.add(env.file_item(sid, ids["a.txt"])["stagedKey"])
        env.complete_session(sid, skipFailed=True)
        env.run(env.message("moveRange", sid, afterFileId="", limit=50))
        assert env.state(sid, ids["a.txt"]) == "SKIPPED" and env.head(sid)["status"] == "COMPLETED"
        assert env.mailer.invoke.call_count == 0, "no file landed, so no subscriber email"
