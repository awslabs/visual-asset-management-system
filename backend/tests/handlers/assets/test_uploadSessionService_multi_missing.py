# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Missing mode on the several-files part URL route: one ListParts charge per call (#2926, S4-D8)."""

import base64
import hashlib
import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import SessionEnv, small_file  # noqa: E402

us = svc.us
MIB = 1024 * 1024


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _session(env, count, **session):
    sid = env.create(partSizeBytes=5 * MIB, **session)
    ids = [r["fileId"] for r in env.register(sid, [small_file(f"f{i}.txt", 10) for i in range(count)])]
    return sid, ids


def _spy_charges(monkeypatch):
    seen = []
    real = us.check_rate

    def spy(table, scope, key, limit, period, *args, **kwargs):
        seen.append(scope)
        return real(table, scope, key, limit, period, *args, **kwargs)

    monkeypatch.setattr(us, "check_rate", spy)
    return seen


def _call(env, sid, files):
    return env.call("POST", f"/uploads/sessions/{sid}/parts/urls", {"files": files})


@pytest.mark.unit
class TestMultiFileMissingMode:
    def test_missing_mode_lists_only_the_parts_s3_lacks_for_each_file(self, env):
        sid, ids = _session(env, 5)
        status, body, _ = _call(env, sid, [{"fileId": ids[0], "partNumbers": [1]}])
        assert status == 200
        for fid in ids[:2]:
            _call(env, sid, [{"fileId": fid, "partNumbers": [1]}])
            env.put_all_parts(env.file_item(sid, fid))
        status, body, _ = _call(env, sid, [{"fileId": f, "missing": True} for f in ids])
        assert status == 200
        rows = {f["fileId"]: f for f in body["files"]}
        assert [len(rows[f]["urls"]) for f in ids] == [0, 0, 1, 1, 1]
        assert rows[ids[2]]["urls"][0]["partNumber"] == 1 and rows[ids[2]]["partCount"] == 1

    def test_a_call_charges_one_user_and_one_session_listparts_token_however_many_files(self, env, monkeypatch):
        sid, ids = _session(env, 8)
        seen = _spy_charges(monkeypatch)
        status, body, _ = _call(env, sid, [{"fileId": f, "missing": True} for f in ids])
        assert status == 200 and all(len(f["urls"]) == 1 for f in body["files"])
        assert seen.count("listparts") == 1 and seen.count("listparts-session") == 1

    def test_more_files_than_the_per_user_budget_still_get_urls(self, env, monkeypatch):
        sid, ids = _session(env, 8)
        monkeypatch.setattr(svc, "LIST_PARTS_CALLS_PER_MINUTE", 2)
        status, body, _ = _call(env, sid, [{"fileId": f, "missing": True} for f in ids])
        assert status == 200 and not body["pending"]

    def test_the_explicit_mode_charges_no_listparts_token(self, env, monkeypatch):
        sid, ids = _session(env, 3)
        seen = _spy_charges(monkeypatch)
        assert _call(env, sid, [{"fileId": f, "partNumbers": [1]} for f in ids])[0] == 200
        assert "listparts" not in seen

    def test_a_throttled_call_answers_429_before_any_upload_is_created(self, env, monkeypatch):
        sid, ids = _session(env, 3)
        monkeypatch.setattr(svc, "LIST_PARTS_CALLS_PER_MINUTE", 1)
        assert _call(env, sid, [{"fileId": ids[0], "missing": True}])[0] == 200
        status, _, response = _call(env, sid, [{"fileId": f, "missing": True} for f in ids[1:]])
        assert status == 429 and response["headers"]["Retry-After"]
        assert len(env.multipart_uploads()) == 1

    def test_the_single_file_route_keeps_one_charge_per_call(self, env, monkeypatch):
        sid, ids = _session(env, 2)
        assert _call(env, sid, [{"fileId": f, "partNumbers": [1]} for f in ids])[0] == 200  # creates the uploads
        seen = _spy_charges(monkeypatch)
        for fid in ids:
            assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", {"missing": True})[0] == 200
        assert seen.count("listparts") == 2

    @pytest.mark.parametrize("entry", [{}, {"partNumbers": [1], "missing": True}, {"missing": False}])
    def test_each_file_names_exactly_one_mode(self, env, entry):
        sid, ids = _session(env, 1)
        assert _call(env, sid, [{"fileId": ids[0], **entry}])[0] == 400

    def test_a_file_with_more_missing_parts_than_the_cap_lists_the_first_ones(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("big.bin", 200 * 5 * MIB)])[0]["fileId"]
        status, body, _ = _call(env, sid, [{"fileId": fid, "missing": True}])
        assert status == 200
        numbers = [u["partNumber"] for u in body["files"][0]["urls"]]
        assert numbers == list(range(1, us.MULTI_MISSING_PARTS_PER_FILE + 1))

    def test_an_entry_reports_parts_present_and_a_token_that_continues_it(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("big.bin", 60 * 5 * MIB)])[0]["fileId"]
        assert _call(env, sid, [{"fileId": fid, "partNumbers": [1]}])[0] == 200  # creates the upload
        status, body, _ = _call(env, sid, [{"fileId": fid, "missing": True}])
        entry = body["files"][0]
        assert status == 200 and entry["partsPresent"] == 0 and entry["nextToken"]
        assert [u["partNumber"] for u in entry["urls"]] == list(range(1, us.MULTI_MISSING_PARTS_PER_FILE + 1))
        status, body, _ = _call(env, sid, [{"fileId": fid, "missing": True, "nextToken": entry["nextToken"]}])
        nxt = [u["partNumber"] for u in body["files"][0]["urls"]]
        assert status == 200 and nxt[0] == us.MULTI_MISSING_PARTS_PER_FILE + 1

    def test_an_invalid_token_fails_that_entry_only(self, env):
        sid, ids = _session(env, 2)
        status, body, _ = _call(env, sid, [{"fileId": ids[0], "missing": True, "nextToken": "garbage"},
                                           {"fileId": ids[1], "missing": True}])
        rows = {f["fileId"]: f for f in body["files"]}
        assert status == 200 and rows[ids[0]]["error"] == "invalidToken" and len(rows[ids[1]]["urls"]) == 1

    def test_a_checksum_session_names_the_parts_it_has_no_checksum_for(self, env):
        sid, ids = _session(env, 2, checksumAlgorithm="SHA-256")
        good = base64.b64encode(hashlib.sha256(b"x").digest()).decode()
        status, body, _ = _call(env, sid, [{"fileId": ids[0], "missing": True, "partChecksums": {"1": good}},
                                           {"fileId": ids[1], "missing": True}])
        assert status == 200
        rows = {f["fileId"]: f for f in body["files"]}
        assert len(rows[ids[0]]["urls"]) == 1 and "checksumNeeded" not in rows[ids[0]]
        assert rows[ids[1]]["urls"] == [] and rows[ids[1]]["checksumNeeded"] == [1]

    def test_a_malformed_checksum_in_a_missing_entry_is_refused(self, env):
        sid, ids = _session(env, 1, checksumAlgorithm="SHA-256")
        assert _call(env, sid, [{"fileId": ids[0], "missing": True, "partChecksums": {"1": "bad"}}])[0] == 400
