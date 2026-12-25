# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may do what with a session: requester binding, the two authorization tiers, the one 404 body,
listing and paging, rate limits and the advisory flags (#1528, R2 R10 R14 R16)."""

import json
import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import (  # noqa: E402
    ALICE, ASSET_ID, BOB, DATABASE_ID, FakeEnforcer, SessionEnv, small_file)

MIB = 1024 * 1024
us = svc.us
ZERO_FILE_ID = "a" * 26
OTHER_SESSION = "11111111-2222-4333-8444-555555555555"


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _routes(sid, fid):
    return [
        ("GET", f"/uploads/sessions/{sid}", None),
        ("POST", f"/uploads/sessions/{sid}/cancel", None),
        ("POST", f"/uploads/sessions/{sid}/complete", {}),
        ("GET", f"/uploads/sessions/{sid}/files", None),
        ("POST", f"/uploads/sessions/{sid}/files", {"files": [small_file()]}),
        ("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": [fid]}),
        ("POST", f"/uploads/sessions/{sid}/files/{fid}/skip", None),
        ("POST", f"/uploads/sessions/{sid}/files/{fid}/complete", None),
        ("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"partNumbers": [1]}),
        ("POST", f"/uploads/sessions/{sid}/parts/urls", {"files": [{"fileId": fid, "partNumbers": [1]}]}),
    ]


@pytest.mark.unit
class TestRequesterBinding:
    def test_another_user_a_missing_session_and_a_malformed_id_get_the_same_404(self, env):
        sid = env.create()
        fid = env.register(sid, [small_file("a.txt", 5)])[0]["fileId"]
        answers = set()
        for method, path, body in _routes(sid, fid):
            env.claims = BOB
            other = env.call(method, path, body)
            env.claims = ALICE
            missing = env.call(method, path.replace(sid, OTHER_SESSION), body)
            malformed = env.call(method, path.replace(sid, "not-a-session"), body)
            assert other[0] == missing[0] == malformed[0] == 404, path
            assert other[1] == missing[1] == malformed[1], path
            answers.add(json.dumps(other[1], sort_keys=True))
        assert len(answers) == 1

    def test_another_user_changes_nothing(self, env):
        sid = env.create()
        fid = env.register(sid, [small_file("a.txt", 5)])[0]["fileId"]
        before = env.head(sid)
        env.claims = BOB
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        env.call("POST", f"/uploads/sessions/{sid}/files", {"files": [small_file("x.txt")]})
        env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")
        assert env.head(sid) == before and env.file_item(sid, fid)["state"] == "PENDING"

    def test_a_legacy_upload_record_is_not_a_session(self, env):
        env.uploads.put_item(Item={"uploadId": OTHER_SESSION, "assetId": ASSET_ID, "databaseId": DATABASE_ID,
                                   "UserId": "alice", "files": ["a"], "status": "initialized"})
        assert env.call("GET", f"/uploads/sessions/{OTHER_SESSION}")[0] == 404

    def test_the_user_id_comes_from_the_verified_identity_not_the_request(self, env):
        status, body, _ = env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID,
                                                                 "UserId": "bob", "userId": "bob"})
        assert env.head(body["sessionId"])["UserId"] == "alice"


@pytest.mark.unit
class TestAuthorizationTiers:
    def test_tier_one_denial_answers_403_before_anything_is_read(self, env):
        sid = env.create()
        FakeEnforcer.api_allowed = False
        for method, path, body in _routes(sid, ZERO_FILE_ID):
            assert env.call(method, path, body)[0] == 403, path
        assert env.call("GET", "/uploads/sessions")[0] == 403

    def test_tier_two_is_checked_on_the_stored_asset_not_a_request_field(self, env):
        sid = env.create()
        env.assets.put_item(Item={"databaseId": DATABASE_ID, "assetId": "other-asset", "bucketId": "bucket-1"})
        FakeEnforcer.checks = []
        env.call("POST", f"/uploads/sessions/{sid}/files",
                 {"files": [small_file()], "assetId": "other-asset", "databaseId": "other-db"})
        asset_checks = [c for c in FakeEnforcer.checks if c[0] == "asset"]
        assert asset_checks and {c[1] for c in asset_checks} == {ASSET_ID}

    def test_tier_two_runs_once_per_asset_per_action_in_a_call(self, env):
        env.create()
        env.create()
        FakeEnforcer.checks = []
        env.call("GET", "/uploads/sessions")
        gets = [c for c in FakeEnforcer.checks if c[0] == "asset" and c[2] == "GET"]
        assert len(gets) == 1

    def test_a_lost_asset_permission_stops_url_issue_and_completion_with_the_one_404(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("a.txt", 5)])[0]["fileId"]
        FakeEnforcer.deny_asset_actions = {"POST"}
        for method, path, body in _routes(sid, fid):
            if method == "GET" or path.endswith("/cancel"):
                continue
            status, data, _ = env.call(method, path, body)
            assert status == 404 and data["message"] == us.MSG_NOT_FOUND, path

    def test_create_on_a_denied_asset_is_403_and_the_same_for_a_missing_asset(self, env):
        FakeEnforcer.deny_asset_actions = {"POST"}
        denied = env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        missing = env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": "no-such"})
        assert denied[0] == missing[0] == 403 and denied[1] == missing[1]

    def test_create_on_a_missing_asset_for_a_permitted_caller_is_a_validation_error(self, env):
        status, body, _ = env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": "no-such"})
        assert status == 400 and body["message"] == "Asset not found"

    def test_no_identity_is_refused(self, env):
        env.claims = {"tokens": [], "roles": []}
        assert env.call("GET", "/uploads/sessions")[0] == 403


@pytest.mark.unit
class TestListAndGet:
    def test_list_returns_only_the_callers_sessions_with_advisory_flags(self, env):
        mine = env.create()
        env.claims = BOB
        theirs = env.create()
        env.claims = ALICE
        status, body, _ = env.call("GET", "/uploads/sessions")
        ids = [s["uploadId"] for s in body["sessions"]]
        assert status == 200 and mine in ids and theirs not in ids
        row = body["sessions"][0]
        assert row["canResume"] is True and row["canAbort"] is True and "s3UploadId" not in json.dumps(body)

    def test_list_filters_and_leaves_out_rows_whose_asset_the_caller_may_not_read(self, env):
        env.create()
        env.call("POST", f"/uploads/sessions/{env.create()}/cancel")
        cancelled = env.call("GET", "/uploads/sessions", query={"status": "CANCELLED"})[1]["sessions"]
        assert [s["status"] for s in cancelled] == ["CANCELLED"] and cancelled[0]["canResume"] is False
        FakeEnforcer.deny_asset_actions = {"GET"}
        assert env.call("GET", "/uploads/sessions")[1]["sessions"] == []

    def test_list_pages_with_an_opaque_token_bound_to_the_caller(self, env):
        ids = [env.create() for _ in range(3)]
        _, first, _ = env.call("GET", "/uploads/sessions", query={"pageSize": "2"})
        assert len(first["sessions"]) == 2 and first["nextToken"]
        _, second, _ = env.call("GET", "/uploads/sessions", query={"pageSize": "2", "nextToken": first["nextToken"]})
        seen = [s["uploadId"] for s in first["sessions"] + second["sessions"]]
        assert sorted(seen) == sorted(ids) and "nextToken" not in second
        env.claims = BOB
        assert env.call("GET", "/uploads/sessions", query={"nextToken": first["nextToken"]})[0] == 400

    def test_list_rejects_an_unknown_status_and_an_oversized_page(self, env):
        assert env.call("GET", "/uploads/sessions", query={"status": "bogus"})[0] == 400
        assert env.call("GET", "/uploads/sessions", query={"pageSize": "201"})[0] == 400

    def test_get_returns_the_head_without_internals(self, env):
        sid = env.create()
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 200 and body["uploadId"] == sid and body["status"] == "OPEN"
        assert "UserId" not in body and "files" not in body

    def test_resume_is_not_advised_without_the_post_permission(self, env):
        sid = env.create()
        FakeEnforcer.deny_asset_actions = {"POST"}
        body = env.call("GET", f"/uploads/sessions/{sid}")[1]
        assert body["canResume"] is False and body["canAbort"] is True

    def test_resume_is_not_advised_without_the_url_route(self, env):
        sid = env.create()
        FakeEnforcer.deny_api_paths = {f"/uploads/sessions/{sid}/parts/urls"}
        body = env.call("GET", f"/uploads/sessions/{sid}")[1]
        assert body["canResume"] is False and body["canAbort"] is True

    def test_abort_is_not_advised_without_the_cancel_route(self, env):
        sid = env.create()
        FakeEnforcer.deny_api_paths = {f"/uploads/sessions/{sid}/cancel"}
        body = env.call("GET", f"/uploads/sessions/{sid}")[1]
        assert body["canAbort"] is False and body["canResume"] is True
        assert env.call("POST", f"/uploads/sessions/{sid}/cancel")[0] == 403

    def test_cancel_and_skip_need_no_permission_on_the_asset_and_keep_the_one_404_for_others(self, env):
        sid = env.create(partSizeBytes=5 * 1024 * 1024)
        fid = env.register(sid, [small_file("a.txt", 5)])[0]["fileId"]
        env.claims = BOB
        assert env.call("POST", f"/uploads/sessions/{sid}/cancel")[1] == env.call(
            "POST", f"/uploads/sessions/{sid}x/cancel")[1]
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/skip")[0] == 404
        assert env.head(sid)["status"] == "OPEN"
        env.claims = ALICE
        FakeEnforcer.deny_asset_actions = {"GET", "POST"}
        assert env.call("POST", f"/uploads/sessions/{sid}/cancel")[0] == 202

    def test_the_handler_answers_an_old_delete_route_with_its_unknown_method_400(self, env):
        # Handler level only: API Gateway has no DELETE route here and answers 403 before the handler runs.
        sid = env.create()
        assert env.call("DELETE", f"/uploads/sessions/{sid}")[0] == 400
        assert env.call("DELETE", f"/uploads/sessions/{sid}/files/{'a' * 26}")[0] == 400
        assert env.head(sid)["status"] == "OPEN"

    def test_the_file_list_pages_filters_and_stays_in_budget(self, env):
        sid = env.create()
        env.register(sid, [small_file(f"f{i}.txt", 1) for i in range(5)])
        _, first, _ = env.call("GET", f"/uploads/sessions/{sid}/files", query={"pageSize": "2"})
        assert len(first["files"]) == 2 and first["nextToken"]
        _, second, _ = env.call("GET", f"/uploads/sessions/{sid}/files",
                                query={"pageSize": "10", "nextToken": first["nextToken"]})
        names = [f["relativeKey"] for f in first["files"] + second["files"]]
        assert len(names) == 5 and len(set(names)) == 5
        done = env.call("GET", f"/uploads/sessions/{sid}/files", query={"state": "DONE"})[1]
        assert done["files"] == []
        assert env.call("GET", f"/uploads/sessions/{sid}/files", query={"pageSize": "501"})[0] == 400
        assert env.call("GET", f"/uploads/sessions/{sid}/files", query={"state": "NOPE"})[0] == 400

    def test_a_file_list_token_of_one_session_is_refused_on_another(self, env):
        a, b = env.create(), env.create()
        env.register(a, [small_file(f"f{i}.txt", 1) for i in range(3)])
        token = env.call("GET", f"/uploads/sessions/{a}/files", query={"pageSize": "1"})[1]["nextToken"]
        assert env.call("GET", f"/uploads/sessions/{b}/files", query={"nextToken": token})[0] == 400


@pytest.mark.unit
class TestLimitsAndRates:
    def test_the_open_session_cap_rejects_at_the_cap(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(max_open_sessions_per_user=2))
        env.create()
        env.create()
        status, body, _ = env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        assert status == 409 and body["code"] == "SESSION_LIMIT_REACHED"
        env.claims = BOB
        assert env.create()

    def test_a_cancelled_session_holds_its_slot_until_cleanup_is_verified(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(max_open_sessions_per_user=1))
        sid = env.create()
        monkeypatch.setattr(us, "cleanup_files", lambda *a, **k: (0, 1, False))  # a cancel that did not finish
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID})[0] == 409
        env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                                UpdateExpression="SET cleanupVerifiedAt = :t", ExpressionAttributeValues={":t": "x"})
        assert env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID})[0] == 201

    def test_the_per_user_rate_limit_answers_429_with_retry_after(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(client_requests_per_second=1))
        monkeypatch.setattr(us.SessionLimits, "api_calls_per_minute", property(lambda self: 3))
        statuses = [env.call("GET", "/uploads/sessions")[0] for _ in range(5)]
        assert statuses[:3] == [200, 200, 200] and statuses[3:] == [429, 429]
        _, _, response = env.call("GET", "/uploads/sessions")
        assert int(response["headers"]["Retry-After"]) >= 1
        env.claims = BOB
        assert env.call("GET", "/uploads/sessions")[0] == 200

    def test_the_create_rate_limit_is_separate_and_low(self, env):
        results = [env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID,
                                                          "clientRequestId": f"r{i}"})[0] for i in range(22)]
        assert results.count(201) + results.count(409) >= 20 and 429 in results

    def test_a_rate_counter_that_cannot_be_written_fails_closed(self, env, monkeypatch):
        def broken(*args, **kwargs):
            raise RuntimeError("table unavailable")
        monkeypatch.setattr(env.uploads, "update_item", broken)
        status, _, response = env.call("GET", "/uploads/sessions")
        assert status == 503 and response["headers"]["Retry-After"]

    def test_listparts_calls_per_session_are_bounded(self, env, monkeypatch):
        monkeypatch.setattr(svc, "_list_parts_session_limit", lambda: 1)
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("a.bin", 12 * MIB)])[0]["fileId"]
        path = f"/uploads/sessions/{sid}/files/{fid}/parts/urls"
        env.call("POST", path, {"partNumbers": [1]})
        assert env.call("POST", path, {"missing": True})[0] == 200
        assert env.call("POST", path, {"missing": True})[0] == 429


@pytest.mark.unit
class TestRequestValidation:
    def test_create_rejects_bad_values(self, env):
        base = {"databaseId": DATABASE_ID, "assetId": ASSET_ID}
        for extra in ({"completionMode": "nope"}, {"partSizeBytes": 1}, {"checksumAlgorithm": "MD5"},
                      {"clientRequestId": "a b"}, {"groupId": "a b"}):
            assert env.call("POST", "/uploads/sessions", {**base, **extra})[0] == 400, extra

    def test_register_rejects_bad_batches(self, env):
        sid = env.create()
        path = f"/uploads/sessions/{sid}/files"
        assert env.call("POST", path, {"files": []})[0] == 400
        assert env.call("POST", path, {"files": [small_file(f"f{i}.txt") for i in range(201)]})[0] == 400
        assert env.call("POST", path, {"files": [{"relativeKey": "/../x", "sizeBytes": 1}]})[0] == 400
        assert env.call("POST", path, {"files": [{"relativeKey": "/a.txt", "sizeBytes": -1}]})[0] == 400
        body = {"files": [{"relativeKey": "/a.txt", "sizeBytes": 1, "clientFileId": "a b"}]}
        assert env.call("POST", path, body)[0] == 400

    def test_a_client_file_id_is_kept_for_correlation_only(self, env):
        sid = env.create()
        result = env.register(sid, [{"relativeKey": "/a.txt", "sizeBytes": 1, "clientFileId": "mine-1"}])
        assert result[0]["clientFileId"] == "mine-1" and result[0]["fileId"] != "mine-1"
        assert env.file_item(sid, result[0]["fileId"])["clientFileId"] == "mine-1"

    def test_the_file_id_is_derived_from_the_final_key_so_two_spellings_collide(self, env):
        sid = env.create()
        result = env.register(sid, [{"relativeKey": "/a.txt", "sizeBytes": 1},
                                    {"relativeKey": "a.txt", "sizeBytes": 1}])
        assert result[0]["fileId"] == result[1]["fileId"] and result[1]["status"] in ("exists", "registered")

    def test_unknown_methods_and_bodies_are_refused(self, env):
        sid = env.create()
        assert env.call("PUT", f"/uploads/sessions/{sid}", {})[0] == 400
        status, _, _ = env.call("POST", "/uploads/sessions", None)
        assert status == 400
