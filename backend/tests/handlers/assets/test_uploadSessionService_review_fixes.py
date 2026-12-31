# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixes from the S2 review (#2926): the cancel path frees its cap slot, the rate counters spread over
the asset index, a cancelled file never keeps a new multipart upload, a refused file type is not an error
log, the 422 mismatch paths, and nextToken paging walked to the end on every paginated route."""

import importlib.util
import os
import pathlib
from unittest.mock import MagicMock

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import uploadFile as uf  # noqa: E402
from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ALICE, ASSET_ID, BOB, DATABASE_ID, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024
us = svc.us


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _setup(env, size=12 * MIB):
    sid = env.create(partSizeBytes=5 * MIB)
    fid = env.register(sid, [small_file("a.bin", size)])[0]["fileId"]
    return sid, fid


def _urls(env, sid, fid, body):
    return env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/parts/urls", body)


def _create_body():
    return {"databaseId": DATABASE_ID, "assetId": ASSET_ID}


@pytest.mark.unit
class TestD1CancelFreesTheSlot:
    def test_a_clean_cancel_frees_the_slot_at_once(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(max_open_sessions_per_user=1))
        sid, fid = _setup(env)
        _urls(env, sid, fid, {"partNumbers": [1]})
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 202 and body["cleanup"] == "complete"
        assert env.head(sid).get("cleanupVerifiedAt")
        assert env.multipart_uploads() == []
        assert env.call("POST", "/uploads/sessions", _create_body())[0] == 201

    def test_a_cancel_that_did_not_finish_keeps_the_slot(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", us.SessionLimits(max_open_sessions_per_user=1))
        sid, _fid = _setup(env)
        monkeypatch.setattr(us, "cleanup_files", lambda *a, **k: (0, 1, False))
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 202 and body["cleanup"] == "continuing"
        assert not env.head(sid).get("cleanupVerifiedAt")
        assert env.call("POST", "/uploads/sessions", _create_body())[0] == 409

    def test_a_repeated_cancel_does_not_rewrite_the_verification_time(self, env):
        sid, _fid = _setup(env)
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        first = env.head(sid)["cleanupVerifiedAt"]
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert env.head(sid)["cleanupVerifiedAt"] == first

    def test_only_a_cancelled_head_is_marked(self, env):
        sid, _fid = _setup(env)
        assert us.mark_cleanup_verified(env.uploads, env.head(sid)) is False
        assert "cleanupVerifiedAt" not in env.head(sid)

    def test_the_delayed_second_pass_is_still_queued(self, env):
        sid, _fid = _setup(env)
        env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert env.queue.send_message.call_args.kwargs["DelaySeconds"] == 900


@pytest.mark.unit
class TestD3RateCounterSpread:
    def test_counters_spread_over_sixteen_sort_keys_and_stay_stable(self):
        keys = {us.rate_limit_item_key("api", f"user-{i}", 5)["assetId"] for i in range(400)}
        assert len(keys) == us.RATE_LIMIT_SHARDS == 16
        assert all(k.startswith("VAMS#RATELIMIT#") for k in keys)
        assert us.rate_limit_item_key("api", "alice", 5) == us.rate_limit_item_key("api", "alice", 5)
        assert us.rate_limit_item_key("api", "alice", 5)["uploadId"] == "RATE#UPLOADSESSION#api#alice#5"

    def test_no_single_value_takes_more_than_a_fair_share(self):
        counts = {}
        for i in range(3200):
            key = us.rate_limit_item_key("api", f"user-{i}", 7)["assetId"]
            counts[key] = counts.get(key, 0) + 1
        assert max(counts.values()) < 3200 / 16 * 1.5

    def test_the_legacy_limiter_keeps_its_one_sort_key(self):
        assert uf.RATE_LIMIT_ITEM_SORT_KEY == "VAMS#RATELIMIT" == us.RATE_LIMIT_SORT_KEY

    def test_the_counter_is_written_under_its_shard_and_counting_stays_atomic(self, env):
        # Calls run one after another: moto does not serialise concurrent conditional updates, so
        # threads here made the test flaky. Atomicity is the single conditional UpdateItem, checked below.
        results = [us.check_rate(env.uploads, "api", "alice", 5, 60, now=600) for _ in range(12)]
        assert results.count(True) == 5 and results.count(False) == 7
        item_key = us.rate_limit_item_key("api", "alice", 10)
        stored = env.uploads.get_item(Key=item_key).get("Item")
        assert stored and int(stored["requestCount"]) == 5
        counter_key = {"uploadId": item_key["uploadId"], "assetId": "VAMS#RATELIMIT"}
        assert env.uploads.get_item(Key=counter_key).get("Item") is None

    def test_the_count_is_one_conditional_update(self):
        table = MagicMock()
        assert us.check_rate(table, "api", "alice", 5, 60, now=600) is True
        assert table.update_item.call_count == 1
        kwargs = table.update_item.call_args.kwargs
        assert kwargs["UpdateExpression"].startswith("ADD requestCount :one")
        assert "requestCount < :limit" in kwargs["ConditionExpression"]
        assert kwargs["ExpressionAttributeValues"][":limit"] == 5

    def test_a_counter_stored_before_the_spread_is_ignored_and_the_period_counts_from_zero(self, env):
        env.uploads.put_item(Item={"uploadId": "RATE#UPLOADSESSION#api#alice#10", "assetId": "VAMS#RATELIMIT",
                                   "requestCount": 999, "expiresAt": us.now_epoch() + 100})
        assert all(us.check_rate(env.uploads, "api", "alice", 3, 60, now=600) for _ in range(3))
        assert us.check_rate(env.uploads, "api", "alice", 3, 60, now=600) is False

    def test_a_counter_item_is_never_read_as_a_session_head(self, env):
        us.check_rate(env.uploads, "api", "alice", 3, 60)
        for item in env.uploads.scan()["Items"]:
            assert us.get_head(env.uploads, item["uploadId"]) is None


class _ProxyS3:
    """The moto client with one call wrapped, to run code between S3 answering and the caller storing the id."""

    def __init__(self, real, after_create):
        self._real = real
        self._after_create = after_create

    def create_multipart_upload(self, **kwargs):
        response = self._real.create_multipart_upload(**kwargs)
        self._after_create()
        return response

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.unit
class TestD4StoreIsConditional:
    def test_store_refuses_a_file_that_left_pending(self, env):
        sid, fid = _setup(env)
        item = env.file_item(sid, fid)
        claim = us.claim_multipart_creation(env.files, item)
        us.transition_file(env.files, sid, fid, ("PENDING",), "CANCELLED")
        assert us.store_multipart_id(env.files, item, "upload-x", claim) is False
        assert "s3UploadId" not in env.file_item(sid, fid)

    def test_store_still_works_for_a_pending_file_with_the_claim(self, env):
        sid, fid = _setup(env)
        item = env.file_item(sid, fid)
        claim = us.claim_multipart_creation(env.files, item)
        assert us.store_multipart_id(env.files, item, "upload-x", claim) is True
        assert env.file_item(sid, fid)["s3UploadId"] == "upload-x"

    def test_a_skip_between_claim_and_store_aborts_the_upload_just_made(self, env, monkeypatch):
        sid, fid = _setup(env)
        monkeypatch.setattr(svc, "time", MagicMock(sleep=lambda s: None, monotonic=svc.time.monotonic))
        monkeypatch.setattr(svc, "s3", _ProxyS3(env.s3, lambda: us.transition_file(
            env.files, sid, fid, ("PENDING",), "SKIPPED")))
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1]})
        assert status == 409 and body["state"] == "SKIPPED"
        assert env.multipart_uploads() == []
        assert "s3UploadId" not in env.file_item(sid, fid)

    def test_a_cancel_after_the_store_aborts_the_upload_and_hands_out_no_urls(self, env, monkeypatch):
        sid, fid = _setup(env)
        original = us.store_multipart_id

        def store_then_cancel(files_table, item, upload_id, claim):
            stored = original(files_table, item, upload_id, claim)
            us.set_head_status(env.uploads, env.head(sid), "CANCELLED", ("OPEN",))
            return stored

        monkeypatch.setattr(us, "store_multipart_id", store_then_cancel)
        status, body, _ = _urls(env, sid, fid, {"partNumbers": [1]})
        assert status == 409 and body["code"] == "SESSION_NOT_OPEN"
        assert env.multipart_uploads() == []
        assert "urls" not in body


@pytest.mark.unit
class TestD6BlockedTypeLogLevel:
    def _real_s3_module(self):
        path = pathlib.Path(us.__file__).parent / "s3.py"
        spec = importlib.util.spec_from_file_location("vams_real_common_s3_for_log_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_a_refused_type_logs_a_warning_and_never_an_error(self):
        module = self._real_s3_module()
        module.logger = MagicMock()
        assert module.validateUnallowedFileExtensionAndContentType("/a/malware.exe", "") is False
        assert module.validateUnallowedFileExtensionAndContentType("/a/b.txt", "application/x-msdownload") is False
        module.logger.error.assert_not_called()
        assert module.logger.warning.call_count == 2


@pytest.mark.unit
class TestD7MismatchPaths:
    def _upload(self, env, sid, fid):
        _urls(env, sid, fid, {"fromPart": 1})
        return env.file_item(sid, fid)

    def test_an_extra_part_aborts_the_upload_and_fails_the_file(self, env):
        sid, fid = _setup(env)
        item = self._upload(env, sid, fid)
        env.put_all_parts(item)
        env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                           PartNumber=4, Body=b"x" * 5 * MIB)
        status, body, _ = env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        assert status == 422 and body["status"] == "mismatch"
        assert env.file_item(sid, fid)["state"] == "FAILED" and env.multipart_uploads() == []

    def test_a_failed_file_can_be_uploaded_again(self, env):
        sid, fid = _setup(env)
        item = self._upload(env, sid, fid)
        for number, size in ((1, 5 * MIB), (2, 6 * MIB), (3, 2 * MIB)):
            env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                               PartNumber=number, Body=b"x" * size)
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")[0] == 422
        assert _urls(env, sid, fid, {"fromPart": 1})[0] == 200
        again = env.file_item(sid, fid)
        assert again["state"] == "PENDING" and again["s3UploadId"] != item["s3UploadId"]
        env.put_all_parts(again)
        assert env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")[0] == 200


def _walk(env, method, path, key, query=None, body=None, token_in_body=False):
    """Follow nextToken to the end; returns every page's rows."""
    pages = []
    token = None
    for _ in range(40):
        if token_in_body:
            status, data, _ = env.call(method, path, {**(body or {}), **({"nextToken": token} if token else {})})
        else:
            status, data, _ = env.call(method, path, query={**(query or {}), **({"nextToken": token} if token else {})})
        assert status == 200, data
        pages.append(data[key])
        token = data.get("nextToken")
        if not token:
            return pages
    raise AssertionError("paging did not end")


@pytest.mark.unit
class TestNextTokenPaging:
    @pytest.mark.parametrize("page_size", [1, 2, 3, 5, 7])
    def test_the_session_list_walks_every_session_once(self, env, page_size):
        ids = [env.create() for _ in range(5)]
        pages = _walk(env, "GET", "/uploads/sessions", "sessions", query={"pageSize": str(page_size)})
        seen = [s["uploadId"] for page in pages for s in page]
        assert sorted(seen) == sorted(ids) and len(seen) == len(set(seen))
        assert all(len(page) <= page_size for page in pages)

    def test_the_session_list_pages_a_filtered_view(self, env):
        keep = [env.create() for _ in range(3)]
        for sid in [env.create(), env.create()]:
            env.call("POST", f"/uploads/sessions/{sid}/cancel")
        pages = _walk(env, "GET", "/uploads/sessions", "sessions", query={"pageSize": "1", "status": "OPEN"})
        assert sorted(s["uploadId"] for page in pages for s in page) == sorted(keep)

    @pytest.mark.parametrize("page_size", [1, 2, 4, 6, 9])
    def test_the_file_list_walks_every_file_once(self, env, page_size):
        sid = env.create()
        registered = env.register(sid, [small_file(f"f{i}.txt", 1) for i in range(6)])
        pages = _walk(env, "GET", f"/uploads/sessions/{sid}/files", "files", query={"pageSize": str(page_size)})
        seen = [f["fileId"] for page in pages for f in page]
        assert sorted(seen) == sorted(r["fileId"] for r in registered) and len(seen) == len(set(seen))

    def test_the_file_list_pages_a_state_filter(self, env):
        sid = env.create()
        registered = env.register(sid, [small_file(f"f{i}.txt", 0) for i in range(6)])
        done = [r["fileId"] for r in registered[:4]]
        for fid in done:
            env.call("POST", f"/uploads/sessions/{sid}/files/{fid}/complete")
        pages = _walk(env, "GET", f"/uploads/sessions/{sid}/files", "files",
                      query={"pageSize": "1", "state": "UPLOADED"})
        assert sorted(f["fileId"] for page in pages for f in page) == sorted(done)

    def test_missing_mode_walks_every_missing_part_once_across_listparts_pages(self, env, monkeypatch):
        monkeypatch.setattr(us, "LIST_PARTS_PAGE_SIZE", 2)
        sid = env.create(partSizeBytes=5 * MIB)
        fid = env.register(sid, [small_file("a.bin", 33 * MIB)])[0]["fileId"]  # 7 parts of 5 MiB
        _urls(env, sid, fid, {"partNumbers": [1]})
        item = env.file_item(sid, fid)
        assert item["partCount"] == 7
        # Parts 1 to 3 are held (a dense prefix: moto treats PartNumberMarker as a list position, so a sparse
        # set cannot be paged with it; the sparse case is a live check).
        for number in (1, 2, 3):
            env.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                               PartNumber=number, Body=b"x" * 5 * MIB)
        path = f"/uploads/sessions/{sid}/files/{fid}/parts/urls"
        pages = _walk(env, "POST", path, "urls", body={"missing": True, "count": 2}, token_in_body=True)
        numbers = [u["partNumber"] for page in pages for u in page]
        assert numbers == [4, 5, 6, 7]
        assert [len(page) for page in pages] == [2, 2]

    def test_an_explicit_part_list_has_no_token_and_stays_in_one_page(self, env):
        sid, fid = _setup(env)
        status, body, _ = _urls(env, sid, fid, {"fromPart": 1, "count": 3})
        assert status == 200 and "nextToken" not in body and len(body["urls"]) == 3

    def test_a_token_is_bound_to_its_route_and_its_caller(self, env):
        sid = env.create()
        env.register(sid, [small_file(f"f{i}.txt", 1) for i in range(3)])
        files_token = env.call("GET", f"/uploads/sessions/{sid}/files", query={"pageSize": "1"})[1]["nextToken"]
        sessions_token = None
        for _ in range(3):
            env.create()
        sessions_token = env.call("GET", "/uploads/sessions", query={"pageSize": "1"})[1]["nextToken"]
        assert env.call("GET", "/uploads/sessions", query={"nextToken": files_token})[0] == 400
        assert env.call("GET", f"/uploads/sessions/{sid}/files", query={"nextToken": sessions_token})[0] == 400
        env.claims = BOB
        assert env.call("GET", "/uploads/sessions", query={"nextToken": sessions_token})[0] == 400
        env.claims = ALICE
        assert env.call("GET", "/uploads/sessions", query={"nextToken": "v1.garbage"})[0] == 400

    def test_a_missing_mode_token_of_one_file_is_refused_on_another(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        ids = [r["fileId"] for r in env.register(sid, [small_file("a.bin", 33 * MIB), small_file("b.bin", 33 * MIB)])]
        token = _urls(env, sid, ids[0], {"missing": True, "count": 2})[1]["nextToken"]
        status, _, _ = _urls(env, sid, ids[1], {"missing": True, "count": 2, "nextToken": token})
        assert status == 400


@pytest.mark.unit
class TestOrphanedSessionReadsAsEnded:
    """A session whose head counts files but whose file rows are gone is never reported as resumable."""

    def test_a_session_with_its_file_rows_is_open_and_resumable(self, env):
        sid, _fid = _setup(env)
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 200 and body["status"] == "OPEN" and body["canResume"] is True

    def test_a_session_whose_file_rows_are_gone_reads_as_expired_and_not_resumable(self, env):
        sid, fid = _setup(env)
        env.files.delete_item(Key={"uploadId": sid, "fileId": fid})
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 200
        assert body["status"] == "EXPIRED" and body["canResume"] is False
        # The caller can still cancel it to free the open-session slot.
        assert body["canAbort"] is True

    def test_an_empty_open_session_is_unchanged(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        assert status == 200 and body["status"] == "OPEN"
