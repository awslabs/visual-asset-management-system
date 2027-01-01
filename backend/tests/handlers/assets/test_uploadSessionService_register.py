# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Register files: idempotency, per-file rejections, caps and the time budget (#1528, R3 R4)."""

import os
import sys
from unittest.mock import MagicMock

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, DATABASE_ID, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _session(env, **overrides):
    return env.create(partSizeBytes=5 * MIB, **overrides)


def _file_id(registered, index=0):
    return registered[index]["fileId"]


_S3_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "common", "s3.py")


def _real_blocklist_validator(logger):
    """The real blocklist validator, read from common/s3.py source, logging to the given logger."""
    from backend.backend.common.constants import UNALLOWED_FILE_EXTENSION_LIST, UNALLOWED_MIME_LIST
    with open(_S3_PATH, encoding="utf-8") as f:
        source = f.read()
    start = source.index("def validateUnallowedFileExtensionAndContentType(")
    end = source.index("\ndef validateS3AssetExtensionsAndContentType(", start)
    namespace = {"os": os, "logger": logger, "UNALLOWED_MIME_LIST": UNALLOWED_MIME_LIST,
                 "UNALLOWED_FILE_EXTENSION_LIST": UNALLOWED_FILE_EXTENSION_LIST}
    exec(compile(source[start:end], _S3_PATH, "exec"), namespace)
    return namespace["validateUnallowedFileExtensionAndContentType"]


@pytest.mark.unit
class TestRegister:
    def test_register_creates_one_item_per_file_and_computes_the_part_table(self, env):
        session = _session(env)
        registered = env.register(session, [small_file("a.txt", 12 * MIB), small_file("b.txt", 0)])
        assert [r["status"] for r in registered] == ["registered", "registered"]
        big = env.file_item(session, registered[0]["fileId"])
        assert big["partCount"] == 3 and big["partSizeBytes"] == 5 * MIB and big["state"] == "PENDING"
        assert big["stagedBucket"] == "asset-bucket" and big["stagedKey"].startswith("assets/temp-uploads/")
        assert big["finalKey"] == f"assets/{ASSET_ID}/a.txt"
        empty = env.file_item(session, registered[1]["fileId"])
        assert empty["partCount"] == 0 and empty["kind"] == "empty"
        head = env.head(session)
        assert head["fileCount"] == 2 and head["totalBytesDeclared"] == 12 * MIB

    def test_a_retried_batch_is_a_no_op_and_never_regresses_a_file(self, env):
        session = _session(env)
        first = env.register(session, [small_file("a.txt", 100)])
        env.files.update_item(Key={"uploadId": session, "fileId": _file_id(first)},
                              UpdateExpression="SET #s = :u", ExpressionAttributeNames={"#s": "state"},
                              ExpressionAttributeValues={":u": "UPLOADED"})
        again = env.register(session, [small_file("a.txt", 100)])
        assert again[0]["status"] == "exists" and again[0]["state"] == "UPLOADED"
        assert env.file_item(session, _file_id(first))["state"] == "UPLOADED"
        head = env.head(session)
        assert head["fileCount"] == 1 and head["totalBytesDeclared"] == 100

    def test_the_same_key_with_another_size_is_a_conflict(self, env):
        session = _session(env)
        env.register(session, [small_file("a.txt", 100)])
        again = env.register(session, [small_file("a.txt", 200)])
        assert again[0]["status"] == "conflict"
        assert env.head(session)["totalBytesDeclared"] == 100

    @pytest.mark.parametrize("key", [
        "/preview/x.txt",
        "/temp-uploads/x.txt",
        "/3dRecon/src/pipeline/pipeline.py",
        "/a/workspace/b.txt",
    ])
    def test_a_reserved_folder_name_inside_the_asset_is_ordinary_asset_data(self, env, key):
        """Inside an asset any folder name is fine (#1528, #650): registered, no notice, nothing else on the row."""
        session = _session(env)
        result = env.register(session, [{"relativeKey": key, "sizeBytes": 5}])
        assert result[0]["status"] == "registered"
        assert "notices" not in result[0]
        assert "notices" not in env.file_item(session, result[0]["fileId"])

    def test_a_refusal_for_a_system_folder_at_the_bucket_root_names_the_folder(self, env, monkeypatch):
        """The bucket's base prefix is ``assets/`` here: an asset located under ``assets/pipelines/`` is refused,
        and the result names the reserved folder, never the key."""
        monkeypatch.setattr(svc, "object_key_for_request", lambda base, rel: "assets/pipelines/x/a.txt")
        monkeypatch.setattr(svc, "check_session_file", lambda *a, **k: ("reservedPath", None))
        session = _session(env)
        result = env.register(session, [small_file("a.txt")])
        assert result[0]["status"] == "rejected" and result[0]["reason"] == "reservedPath"
        assert result[0]["segment"] == "pipelines"

    def test_a_plain_path_carries_no_notice(self, env):
        session = _session(env)
        result = env.register(session, [small_file("a.txt")])
        assert "notices" not in result[0]

    def test_a_blocked_file_type_is_rejected(self, env, monkeypatch):
        checks = sys.modules[svc.check_session_file.__module__]
        monkeypatch.setattr(checks, "validateUnallowedFileExtensionAndContentType", lambda key, ctype, label=None: False)
        session = _session(env)
        result = env.register(session, [small_file("a.txt")])
        assert result[0]["status"] == "rejected" and result[0]["reason"] == "blockedFileType"

    def test_a_blocked_register_logs_no_key_or_file_name(self, env, monkeypatch):
        logger = MagicMock()
        checks = sys.modules[svc.check_session_file.__module__]
        monkeypatch.setattr(checks, "validateUnallowedFileExtensionAndContentType", _real_blocklist_validator(logger))
        session = _session(env)
        result = env.register(session, [{"relativeKey": "/secret-dir/tool.exe", "sizeBytes": 5,
                                         "clientFileId": "cf-1"},
                                        {"relativeKey": "/other/run.bat", "sizeBytes": 5}])
        assert [r["reason"] for r in result] == ["blockedFileType", "blockedFileType"]
        lines = [str(call) for call in logger.method_calls]
        assert len(lines) == 2
        text = " ".join(lines)
        for fragment in ("secret-dir", "tool", "other", "run"):
            assert fragment not in text
        assert ".exe" in lines[0] and "cf-1" in lines[0]
        assert ".bat" in lines[1]

    def test_the_database_extension_restriction_applies(self, env):
        env.databases.put_item(Item={"databaseId": DATABASE_ID, "restrictFileUploadsToExtensions": ".glb"})
        session = _session(env)
        result = env.register(session, [small_file("a.txt"), small_file("b.glb")])
        assert [r["status"] for r in result] == ["rejected", "registered"]
        assert result[0]["reason"] == "extensionNotAllowed"

    def test_the_file_cap_is_never_exceeded(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", svc.us.SessionLimits(max_files_per_session=3))
        session = _session(env)
        result = env.register(session, [small_file(f"f{i}.txt") for i in range(5)])
        assert [r["status"] for r in result] == ["registered"] * 3 + ["limit"] * 2
        assert len(env.files.scan()["Items"]) == 3
        later = env.register(session, [small_file("late.txt")])
        assert later[0]["status"] == "limit"

    def test_the_byte_cap_is_never_exceeded(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", svc.us.SessionLimits(max_session_bytes=100))
        session = _session(env)
        result = env.register(session, [small_file("a.txt", 60), small_file("b.txt", 60)])
        assert [r["status"] for r in result] == ["registered", "limit"]
        assert env.head(session)["totalBytesDeclared"] == 60

    def test_the_per_user_byte_cap_counts_the_other_open_sessions(self, env, monkeypatch):
        monkeypatch.setattr(svc, "LIMITS", svc.us.SessionLimits(max_open_bytes_per_user=150))
        first = _session(env)
        env.register(first, [small_file("a.txt", 100)])
        second = _session(env)
        result = env.register(second, [small_file("b.txt", 100)])
        assert result[0]["status"] == "limit"

    def test_a_session_that_is_not_open_takes_no_files(self, env):
        session = _session(env)
        env.call("POST", f"/uploads/sessions/{session}/cancel")
        status, body, _ = env.call("POST", f"/uploads/sessions/{session}/files", {"files": [small_file()]})
        assert status == 409 and body["code"] == "SESSION_NOT_OPEN"

    def test_the_time_budget_reports_files_not_attempted_and_returns_their_room(self, env, monkeypatch):
        session = _session(env)
        monkeypatch.setattr(svc.us, "run_parallel",
                            lambda function, items, deadline, threads=16: [svc.us.NOT_ATTEMPTED for _ in items])
        result = env.register(session, [small_file("a.txt", 10), small_file("b.txt", 10)])
        assert [r["status"] for r in result] == ["notAttempted", "notAttempted"]
        head = env.head(session)
        assert head["fileCount"] == 0 and head["totalBytesDeclared"] == 0

    def test_part_size_grows_with_file_size(self, env):
        session = env.create(partSizeBytes=5 * MIB)
        size = 100 * 1024 * MIB
        result = env.register(session, [{"relativeKey": "/huge.bin", "sizeBytes": size}])
        item = env.file_item(session, result[0]["fileId"])
        assert item["partCount"] <= 9000 and item["partSizeBytes"] % MIB == 0
        assert item["partCount"] * item["partSizeBytes"] >= size

    def test_one_audit_record_per_file(self, env):
        session = _session(env)
        env.register(session, [small_file("a.txt"), small_file("b.txt"),
                               {"relativeKey": "/preview/c.txt", "sizeBytes": 1}])
        actions = [c.args[1] for c in env.audit.call_args_list if len(c.args) > 1]
        assert actions.count("uploadSessionFilesRegister") == 3
