# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Part URLs, file complete, session complete, cancel, skip and expiry (#1528, R5 R6 R7 R8 R10)."""

import json
import os
import threading
from urllib.parse import parse_qs, urlparse

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import BOB, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024
us = svc.us


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _setup(env, size=12 * MIB, **session):
    sid = env.create(partSizeBytes=5 * MIB, **session)
    fid = env.register(sid, [small_file("a.bin", size)])[0]["fileId"]
    return sid, fid


def _urls(env, sid, fid, body):
    return env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", body)


@pytest.mark.unit
class TestPartUrls:
    def test_urls_for_named_parts_sign_the_content_length_and_create_the_upload_once(self, env):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1, 3]})
        assert status == 200
        rows = {r["partNumber"]: r for r in body["urls"]}
        assert rows[1]["contentLength"] == 5 * MIB and rows[3]["contentLength"] == 2 * MIB
        query = parse_qs(urlparse(rows[1]["url"]).query)
        assert "content-length" in query["X-Amz-SignedHeaders"][0]
        assert len(env.multipart_uploads()) == 1
        _urls(env, sid, fid, {"fromPart": 1, "count": 3})
        assert len(env.multipart_uploads()) == 1
        item = env.file_item(sid, fid)
        assert item["s3Creation"] == "created" and item["s3UploadId"]

    def test_the_s3_upload_id_is_never_returned_to_a_client(self, env):
        sid, fid = _setup(env)
        _, body, _ = _urls(env, sid, fid, {"fromPart": 1})
        upload_id = env.file_item(sid, fid)["s3UploadId"]
        assert len(body["urls"]) == 3
        listing = env.call("GET", f"/uploads/sessions/{sid}/files")[1]
        assert "s3UploadId" not in json.dumps(listing) and "stagedKey" not in json.dumps(listing)
        assert upload_id not in json.dumps(env.call("GET", f"/uploads/sessions/{sid}")[1])

    def test_a_part_outside_the_file_is_refused(self, env):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [4]})
        assert status == 400

    def test_exactly_one_selection_mode_is_required(self, env):
        sid, fid = _setup(env)
        assert _urls(env, sid, fid, {})[0] == 400
        assert _urls(env, sid, fid, {"partNumbers": [1], "missing": True})[0] == 400

    def test_missing_mode_lists_only_the_parts_s3_lacks(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        item = env.file_item(sid, fid)
        env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                           PartNumber=1, Body=b"x" * 5 * MIB)
        env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                           PartNumber=3, Body=b"x" * 2 * MIB)
        status, body, _ = _urls(env, sid, fid, {"missing": True})
        assert status == 200 and [r["partNumber"] for r in body["urls"]] == [2]
        assert body["partsPresent"] == 2

    def test_a_part_stored_at_the_wrong_size_counts_as_missing(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        item = env.file_item(sid, fid)
        env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                           PartNumber=2, Body=b"x" * 6 * MIB)
        _, body, _ = _urls(env, sid, fid, {"missing": True})
        assert [r["partNumber"] for r in body["urls"]] == [1, 2, 3]

    def test_missing_mode_pages_with_a_token_when_there_are_more_than_one_call_allows(self, env):
        sid, fid = _setup(env, size=12 * MIB)
        _, first, _ = _urls(env, sid, fid, {"missing": True, "count": 2})
        assert [r["partNumber"] for r in first["urls"]] == [1, 2] and first["nextToken"]
        _, second, _ = _urls(env, sid, fid, {"missing": True, "count": 2, "nextToken": first["nextToken"]})
        assert [r["partNumber"] for r in second["urls"]] == [3] and "nextToken" not in second

    def test_a_token_from_another_caller_is_refused(self, env):
        sid, fid = _setup(env)
        _, first, _ = _urls(env, sid, fid, {"missing": True, "count": 1})
        env.claims = BOB
        status, _, _ = _urls(env, sid, fid, {"missing": True, "count": 1, "nextToken": first["nextToken"]})
        assert status == 404

    def test_a_vanished_multipart_upload_is_created_again(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        item = env.file_item(sid, fid)
        env.s3.abort_multipart_upload(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"])
        status, body, _ = _urls(env, sid, fid, {"missing": True})
        assert status == 200 and [r["partNumber"] for r in body["urls"]] == [1, 2, 3]
        fresh = env.file_item(sid, fid)
        assert fresh["s3UploadId"] != item["s3UploadId"] and fresh["attempts"] == 1

    def test_concurrent_first_requests_create_exactly_one_multipart_upload(self, env):
        sid, fid = _setup(env)
        results = []

        def go():
            results.append(_urls(env, sid, fid, {"partNumbers": [1]})[0])

        threads = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert set(results) <= {200, 409}
        assert 200 in results
        assert len(env.multipart_uploads()) == 1

    def test_a_lost_claim_aborts_the_upload_the_loser_made(self, env, monkeypatch):
        sid, fid = _setup(env)
        monkeypatch.setattr(us, "store_multipart_id", lambda *a, **k: False)
        monkeypatch.setattr(svc.time, "sleep", lambda s: None)
        status, _, _ = _urls(env, sid, fid, {"partNumbers": [1]})
        assert status == 409
        assert env.multipart_uploads() == []

    def test_an_empty_file_has_no_parts(self, env):
        sid = env.create()
        fid = env.register(sid, [small_file("e.txt", 0)])[0]["fileId"]
        assert _urls(env, sid, fid, {"fromPart": 1})[0] == 400

    def test_a_failed_file_is_reopened_by_an_explicit_request_up_to_a_limit(self, env):
        sid, fid = _setup(env)
        env.files.update_item(Key={"uploadId": sid, "fileId": fid}, UpdateExpression="SET #s = :f, attempts = :a",
                              ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":f": "FAILED", ":a": 1})
        assert _urls(env, sid, fid, {"partNumbers": [1]})[0] == 200
        assert env.file_item(sid, fid)["state"] == "PENDING"
        env.files.update_item(Key={"uploadId": sid, "fileId": fid}, UpdateExpression="SET #s = :f, attempts = :a",
                              ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":f": "FAILED", ":a": 5})
        assert _urls(env, sid, fid, {"partNumbers": [1]})[0] == 409

    def test_the_multi_file_route_issues_urls_and_reports_what_it_could_not(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        registered = env.register(sid, [small_file("a.txt", 10), small_file("b.txt", 20), small_file("c.txt", 0)])
        ids = [r["fileId"] for r in registered]
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/parts/urls", {"files": [
            {"fileId": ids[0], "partNumbers": [1]}, {"fileId": ids[1], "partNumbers": [1, 2]},
            {"fileId": ids[2], "partNumbers": [1]}]})
        assert status == 200
        by_id = {f["fileId"]: f for f in body["files"]}
        assert [r["partNumber"] for r in by_id[ids[0]]["urls"]] == [1]
        assert by_id[ids[1]].get("error") == "partOutOfRange"
        assert by_id[ids[2]].get("error") == "noParts"
        assert len(env.multipart_uploads()) == 1

    def test_no_url_or_signature_reaches_a_log_or_an_audit_record(self, env, monkeypatch):
        records = []
        monkeypatch.setattr(svc.logger, "info", lambda *a, **k: records.append((a, k)))
        monkeypatch.setattr(svc.logger, "warning", lambda *a, **k: records.append((a, k)))
        monkeypatch.setattr(svc.logger, "exception", lambda *a, **k: records.append((a, k)))
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"fromPart": 1})
        assert status == 200
        env.call("POST", f"/uploads/sessions/{sid}/parts/urls", {"files": [{"fileId": fid, "partNumbers": [1]}]})
        blob = json.dumps(records, default=str) + json.dumps([c.kwargs for c in env.audit.call_args_list], default=str)
        assert "X-Amz" not in blob and "Signature" not in blob
        audited = [c for c in env.audit.call_args_list if c.args[1:2] == ("uploadSessionPartUrls",)]
        assert audited and audited[0].kwargs["item_count"] == 3

    def test_a_session_that_is_not_open_issues_no_urls(self, env):
        sid, fid = _setup(env)
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert _urls(env, sid, fid, {"partNumbers": [1]})[0] == 409


@pytest.mark.unit
class TestFileComplete:
    def _upload(self, env, sid, fid):
        _urls(env, sid, fid, {"fromPart": 1})
        item = env.file_item(sid, fid)
        env.put_all_parts(item)
        return item

    def test_complete_assembles_the_staged_object_and_marks_the_file_uploaded(self, env):
        sid, fid = _setup(env)
        item = self._upload(env, sid, fid)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 200 and body["state"] == "UPLOADED"
        head = env.s3.head_object(Bucket=item["stagedBucket"], Key=item["stagedKey"])
        assert head["ContentLength"] == 12 * MIB
        assert env.file_item(sid, fid)["state"] == "UPLOADED"
        assert env.head(sid)["filesUploaded"] == 1

    def test_complete_is_idempotent(self, env):
        sid, fid = _setup(env)
        self._upload(env, sid, fid)
        path = f"/uploads/sessions/{sid}/files/{fid}/complete"
        assert env.call("POST", path)[0] == 200
        status, body, _ = env.call("POST", path)
        assert status == 200 and body["state"] == "UPLOADED"
        assert env.head(sid)["filesUploaded"] == 1

    def test_missing_parts_keep_the_upload_and_report_how_many(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        item = env.file_item(sid, fid)
        env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                           PartNumber=1, Body=b"x" * 5 * MIB)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 409 and body["missingParts"] == 2
        assert env.file_item(sid, fid)["state"] == "PENDING" and len(env.multipart_uploads()) == 1

    def test_a_part_of_the_wrong_size_aborts_the_upload_and_fails_the_file(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        item = env.file_item(sid, fid)
        for number, size in ((1, 5 * MIB), (2, 6 * MIB), (3, 2 * MIB)):
            env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                               PartNumber=number, Body=b"x" * size)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 422
        assert env.file_item(sid, fid)["state"] == "FAILED" and env.multipart_uploads() == []

    def test_a_file_that_never_had_an_upload_is_incomplete(self, env):
        sid, fid = _setup(env)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 409 and body["missingParts"] == 3

    def test_an_empty_file_completes_without_s3(self, env):
        sid = env.create()
        fid = env.register(sid, [small_file("e.txt", 0)])[0]["fileId"]
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 200 and body["state"] == "UPLOADED"

    def test_a_large_file_is_queued_with_202(self, env, monkeypatch):
        monkeypatch.setattr(us, "SYNC_COMPLETE_MAX_PARTS", 2)
        sid, fid = _setup(env)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 202 and body["status"] == "queued"
        message = json.loads(env.queue.send_message.call_args.kwargs["MessageBody"])
        assert message == {"v": 1, "type": "completeFile", "uploadId": sid, "fileId": fid}

    def test_no_such_upload_after_the_object_landed_counts_as_success(self, env, monkeypatch):
        sid, fid = _setup(env)
        item = self._upload(env, sid, fid)
        parts = env.s3.list_parts(Bucket=item["stagedBucket"], Key=item["stagedKey"],
                                  UploadId=item["s3UploadId"])["Parts"]
        env.s3.complete_multipart_upload(Bucket=item["stagedBucket"], Key=item["stagedKey"],
                                         UploadId=item["s3UploadId"],
                                         MultipartUpload={"Parts": [{"PartNumber": p["PartNumber"], "ETag": p["ETag"]}
                                                                    for p in parts]})
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 200 and body["state"] == "UPLOADED"

    def test_autoMove_enqueues_the_file_for_the_finaliser(self, env):
        sid, fid = _setup(env, completionMode="autoMove")
        self._upload(env, sid, fid)
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        message = json.loads(env.queue.send_message.call_args.kwargs["MessageBody"])
        assert message["type"] == "moveFiles" and message["fileIds"] == [fid]

    def test_hold_mode_enqueues_nothing_until_the_session_completes(self, env):
        sid, fid = _setup(env, completionMode="holdUntilComplete")
        self._upload(env, sid, fid)
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        env.queue.send_message.assert_not_called()

    def test_batch_complete_returns_a_result_per_file(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        registered = env.register(sid, [small_file("a.txt", 0), small_file("b.txt", 0)])
        ids = [r["fileId"] for r in registered]
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": ids + [ids[0]]})
        assert status == 200
        assert [f["state"] for f in body["files"]] == ["UPLOADED", "UPLOADED"]
        unknown = env.call("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": ["a" * 26]})[1]
        assert unknown["files"][0]["status"] == "notFound"


@pytest.mark.unit
class TestSessionComplete:
    def test_unfinished_files_block_with_counts(self, env):
        sid, fid = _setup(env)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/complete", {})
        assert status == 409 and body["counts"]["pending"] == 1
        assert env.head(sid)["status"] == "OPEN"

    def test_an_empty_session_cannot_complete(self, env):
        sid = env.create()
        assert env.call("POST", f"/uploads/sessions/{sid}/complete", {})[0] == 409

    def test_complete_returns_202_and_enqueues_the_first_move_range(self, env):
        sid = env.create()
        fid = env.register(sid, [small_file("e.txt", 0)])[0]["fileId"]
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/complete", {})
        assert status == 202 and body["status"] == "COMPLETING"
        assert env.head(sid)["status"] == "COMPLETING"
        sent = [json.loads(c.kwargs["MessageBody"]) for c in env.queue.send_message.call_args_list]
        assert {"v": 1, "type": "moveRange", "uploadId": sid, "afterFileId": "", "limit": 50} in sent
        # And a delayed look that re-drives the moves if this message is lost.
        assert {"v": 1, "type": "settle", "uploadId": sid, "recheck": True} in sent
        assert env.queue.send_message.call_args.kwargs["DelaySeconds"] == us.SETTLE_RECHECK_DELAY_SECONDS
        again = env.call("POST", f"/uploads/sessions/{sid}/complete", {})
        assert again[0] == 202

    def test_skip_failed_skips_the_unfinished_files_and_aborts_their_uploads(self, env):
        sid, fid = _setup(env)
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"partNumbers": [1]})
        ok = env.register(sid, [small_file("e.txt", 0)])[0]["fileId"]
        env.call("POST", f"/uploads/sessions/{sid}/files/{ok}/complete")
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/complete", {"skipFailed": True})
        assert status == 202
        assert env.file_item(sid, fid)["state"] == "SKIPPED" and env.multipart_uploads() == []

    def test_a_queue_that_cannot_be_reached_gives_the_session_back(self, env, monkeypatch):
        sid = env.create()
        fid = env.register(sid, [small_file("e.txt", 0)])[0]["fileId"]
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        env.queue.send_message.side_effect = RuntimeError("down")
        status, _, _ = env.call("POST", f"/uploads/sessions/{sid}/complete", {})
        assert status == 503 and env.head(sid)["status"] == "OPEN"


@pytest.mark.unit
class TestCancelAndSkip:
    def test_cancel_aborts_uploads_deletes_staged_objects_and_marks_files(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 202 and body["status"] == "CANCELLED" and body["cleanup"] == "complete"
        assert env.multipart_uploads() == []
        item = env.file_item(sid, fid)
        assert item["state"] == "CANCELLED" and int(item["expiresAt"]) < int(env.head(sid)["expiresAt"])
        message = json.loads(env.queue.send_message.call_args.kwargs["MessageBody"])
        assert message["type"] == "cleanupCheck"
        assert env.queue.send_message.call_args.kwargs["DelaySeconds"] == 900

    def test_cancel_is_a_no_op_when_repeated(self, env):
        sid, _fid = _setup(env)
        assert env.call("POST", f"/uploads/sessions/{sid}/cancel")[0] == 202
        assert env.call("POST", f"/uploads/sessions/{sid}/cancel")[0] == 202

    def test_a_user_whose_asset_access_was_revoked_can_still_cancel(self, env):
        from backend.tests.uploadSessionHarness import FakeEnforcer
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        FakeEnforcer.deny_asset_actions = {"GET", "POST"}
        assert env.call("GET", f"/uploads/sessions/{sid}")[0] == 404
        assert env.call("POST", f"/uploads/sessions/{sid}/cancel")[0] == 202
        assert env.multipart_uploads() == []

    def test_a_cancelled_session_releases_its_cap_slot_after_cleanup_is_verified(self, env, monkeypatch):
        sid, _fid = _setup(env)
        monkeypatch.setattr(us, "cleanup_files", lambda *a, **k: (0, 1, False))  # a cancel that did not finish
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        head = env.head(sid)
        assert us.holds_cap_slot(head) is True
        head["cleanupVerifiedAt"] = "now"
        assert us.holds_cap_slot(head) is False
        head2 = dict(head, cleanupVerifiedAt=None, cancelledEpoch=us.now_epoch() - 3600)
        head2.pop("cleanupVerifiedAt")
        assert us.holds_cap_slot(head2) is False

    def test_skip_file_aborts_its_upload_and_is_idempotent(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")
        assert status == 202 and body["state"] == "SKIPPED" and env.multipart_uploads() == []
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")[0] == 202
        assert env.head(sid)["filesSkipped"] == 1

    def test_a_file_that_is_moving_cannot_be_skipped(self, env):
        sid, fid = _setup(env)
        env.files.update_item(Key={"uploadId": sid, "fileId": fid}, UpdateExpression="SET #s = :m",
                              ExpressionAttributeNames={"#s": "state"}, ExpressionAttributeValues={":m": "MOVING"})
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")[0] == 409


@pytest.mark.unit
class TestExpiry:
    def _expire(self, env, sid):
        env.uploads.update_item(Key={"uploadId": sid, "assetId": "asset-one"},
                                UpdateExpression="SET sessionExpiresAt = :t",
                                ExpressionAttributeValues={":t": us.now_epoch() - 10})

    def test_an_expired_session_answers_410_on_every_session_route_and_issues_nothing(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        self._expire(env, sid)
        for method, path, body in (("GET", f"/uploads/sessions/{sid}", None),
                                   ("GET", f"/uploads/sessions/{sid}/files", None),
                                   ("POST", f"/uploads/sessions/{sid}/files", {"files": [small_file("x.txt")]}),
                                   ("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"partNumbers": [1]}),
                                   ("POST", f"/uploads/sessions/{sid}/files/{fid}/complete", None),
                                   ("POST", f"/uploads/sessions/{sid}/complete", {})):
            status, data, _ = env.call(method, path, body)
            assert status == 410 and data["code"] == "SESSION_EXPIRED", path

    def test_the_call_that_notices_expiry_cleans_up_and_marks_the_session_expired(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        self._expire(env, sid)
        env.call("GET", f"/uploads/sessions/{sid}")
        assert env.multipart_uploads() == []
        assert env.head(sid)["status"] == "EXPIRED" and env.file_item(sid, fid)["state"] == "EXPIRED"
        assert any(c.args[1:2] == ("uploadSessionExpired",) for c in env.audit.call_args_list)

    def test_create_cleans_up_the_callers_own_expired_sessions(self, env):
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        self._expire(env, sid)
        env.create()
        assert env.multipart_uploads() == [] and env.head(sid)["status"] == "EXPIRED"

    def test_list_shows_an_expired_session_as_expired(self, env):
        sid, _fid = _setup(env)
        self._expire(env, sid)
        status, body, _ = env.call("GET", "/uploads/sessions")
        row = [s for s in body["sessions"] if s["uploadId"] == sid][0]
        assert status == 200 and row["status"] == "EXPIRED" and row["canResume"] is False

    def test_expiry_is_absolute_and_never_extended_by_activity(self, env):
        sid, fid = _setup(env)
        before = env.head(sid)["sessionExpiresAt"]
        env.register(sid, [small_file("b.txt")])
        _urls(env, sid, fid, {"partNumbers": [1]})
        assert env.head(sid)["sessionExpiresAt"] == before
