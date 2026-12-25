# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ListParts rate tokens at file completion: one per batch call, a session budget from config (#2926, S2-D7)."""

import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import SessionEnv, small_file  # noqa: E402

us = svc.us


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _uploaded_files(env, count):
    sid = env.create()
    ids = [r["fileId"] for r in env.register(sid, [small_file(f"f{i}.txt", 10) for i in range(count)])]
    status, _, _ = env.call("POST", f"/uploads/sessions/{sid}/parts/urls",
                            {"files": [{"fileId": f, "partNumbers": [1]} for f in ids]})
    assert status == 200
    for fid in ids:
        env.put_all_parts(env.file_item(sid, fid))
    return sid, ids


def _spy_charges(monkeypatch):
    seen = []
    real = us.check_rate

    def spy(table, scope, key, limit, period, *args, **kwargs):
        seen.append((scope, limit))
        return real(table, scope, key, limit, period, *args, **kwargs)

    monkeypatch.setattr(us, "check_rate", spy)
    return seen


@pytest.mark.unit
class TestListPartsBudget:
    def test_a_batch_complete_charges_one_user_token_and_one_session_token(self, env, monkeypatch):
        sid, ids = _uploaded_files(env, 6)
        seen = _spy_charges(monkeypatch)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": ids})
        assert status == 200
        assert [f["state"] for f in body["files"]] == ["UPLOADED"] * 6
        charged = [s for s, _ in seen]
        assert {"listparts", "listparts-session"} <= set(charged)
        assert charged.count("listparts") <= 1
        assert charged.count("listparts-session") <= 1

    def test_a_batch_larger_than_the_per_user_budget_still_completes(self, env, monkeypatch):
        sid, ids = _uploaded_files(env, 6)
        monkeypatch.setattr(svc, "LIST_PARTS_CALLS_PER_MINUTE", 2)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": ids})
        assert status == 200
        assert {f["status"] for f in body["files"]} == {"completed"}

    def test_a_throttled_batch_answers_429_before_any_file_is_touched(self, env, monkeypatch):
        sid, ids = _uploaded_files(env, 3)
        monkeypatch.setattr(svc, "LIST_PARTS_CALLS_PER_MINUTE", 1)
        path = f"/uploads/sessions/{sid}/files/complete"
        assert env.call("POST", path, {"fileIds": ids[:1]})[0] == 200
        status, _, response = env.call("POST", path, {"fileIds": ids[1:]})
        assert status == 429 and response["headers"]["Retry-After"]
        assert {env.file_item(sid, f)["state"] for f in ids[1:]} == {"PENDING"}

    def test_a_single_file_complete_charges_one_token_each(self, env, monkeypatch):
        sid, ids = _uploaded_files(env, 2)
        seen = _spy_charges(monkeypatch)
        for fid in ids:
            assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")[0] == 200
        charged = [s for s, _ in seen]
        assert "listparts" in charged and charged.count("listparts") <= 2

    def test_a_batch_that_cannot_charge_fails_closed(self, env, monkeypatch):
        sid, ids = _uploaded_files(env, 2)

        def broken(*args, **kwargs):
            raise us.RateLimitUnavailable()

        monkeypatch.setattr(us, "check_rate", broken)
        assert env.call("POST", f"/uploads/sessions/{sid}/files/complete", {"fileIds": ids})[0] == 503

    def test_the_session_budget_follows_the_configured_file_cap(self, monkeypatch):
        per_batch = us.BATCH_COMPLETE_DEFAULT
        default = svc._list_parts_session_limit()
        assert default >= 2 * (svc.LIMITS.max_files_per_session // per_batch) + svc.LIST_PARTS_SESSION_HEADROOM
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(max_files_per_session=50000))
        assert svc._list_parts_session_limit() == svc.LIST_PARTS_SESSION_HEADROOM + 2 * (50000 // per_batch)

    def test_the_default_budget_covers_a_full_session_of_batch_completes(self):
        calls = -(-svc.LIMITS.max_files_per_session // us.BATCH_COMPLETE_DEFAULT)
        assert svc._list_parts_session_limit() >= calls + svc.LIST_PARTS_SESSION_HEADROOM
