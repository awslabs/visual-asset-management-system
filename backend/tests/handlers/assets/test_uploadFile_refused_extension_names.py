# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An upload refused for a blocked file extension says which files and why, and echoes no file name (#1386).

The upload initialization refused a request with one blocked extension as "Files contain an unsupported
file extension", which named no file, so the person could not tell which one to remove. The refusal now
names the blocklist entries the files matched and how many files were refused, and the 400 body carries
``refusedFileIndexes``, the refused files' positions in the request's ``files`` list, from which a client
names its own files. Request input is never echoed (backend Critical Rule 11): the entries are the
server's own list, so a file name holding markup or a long unicode name reaches the response only as a
position.

These tests run the real ``lambda_handler`` for ``POST /uploads`` with the real ``unallowedFileExtension``
and the real blocklist (tests/conftest.py replaces ``common.s3`` with a stand-in and ``common.constants``
with a MagicMock, so the helper is loaded from source with the lists read by package path, as in
tests/common/test_s3_blocklist_trailing_dot.py).
"""

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.common.constants import (  # noqa: E402
    UNALLOWED_FILE_EXTENSION_LIST,
    UNALLOWED_MIME_LIST,
)
from backend.backend.common.assetUploads import (  # noqa: E402
    UNSUPPORTED_FILE_EXTENSION_REFUSAL,
    unsupported_file_extension_refusal,
)
from backend.backend.handlers.assets import uploadFile as _uploadFile  # noqa: E402

_S3_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "common", "s3.py")

DATABASE_ID = "db-one"
ASSET_ID = "xasset-one"
CLAIMS = {"tokens": ["u1"], "roles": ["asset-writer"], "mfaEnabled": False}

MARKUP_NAMES = [
    "/<script>alert(1)</script>.exe",
    '/"><img src=x onerror=alert(1)>.bat',
]
# A long name in several scripts, under the 1024-byte key limit.
LONG_UNICODE_NAME = "/" + "Ünïcødé-файл-模型-" * 30 + ".exe"


def _load_blocklist_helpers():
    """The real validator and unallowedFileExtension, read from source with the real lists."""
    with open(_S3_PATH, encoding="utf-8") as f:
        source = f.read()
    start = source.index("def validateUnallowedFileExtensionAndContentType(")
    end = source.index("\ndef validateS3AssetExtensionsAndContentType(", start)
    namespace = {
        "os": os,
        "logger": MagicMock(),
        "UNALLOWED_MIME_LIST": UNALLOWED_MIME_LIST,
        "UNALLOWED_FILE_EXTENSION_LIST": UNALLOWED_FILE_EXTENSION_LIST,
    }
    exec(compile(source[start:end], _S3_PATH, "exec"), namespace)
    return namespace["validateUnallowedFileExtensionAndContentType"], namespace["unallowedFileExtension"]


VALIDATE, UNALLOWED_EXTENSION = _load_blocklist_helpers()


class _Allow:
    def __init__(self, claims_and_roles):
        pass

    def enforce(self, obj, act):
        return True

    def enforceAPI(self, event):
        return True


@pytest.fixture
def upload(monkeypatch):
    """POST /uploads through the real handler; returns (status, body, s3 mock)."""
    s3 = MagicMock()
    s3.create_multipart_upload.return_value = {"UploadId": "s3-up"}
    monkeypatch.setattr(_uploadFile, "CasbinEnforcer", _Allow)
    monkeypatch.setattr(_uploadFile, "request_to_claims", lambda event: CLAIMS)
    monkeypatch.setattr(_uploadFile, "get_asset_details", lambda database_id, asset_id: {
        "databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucketId": "bucket-1",
        "assetLocation": {"Key": f"{ASSET_ID}/"}})
    monkeypatch.setattr(_uploadFile, "get_database_details", lambda database_id: {"databaseId": DATABASE_ID})
    monkeypatch.setattr(_uploadFile, "check_user_rate_limit", lambda user_id: True)
    monkeypatch.setattr(_uploadFile, "get_default_bucket_details",
                        lambda bucket_id: {"bucketName": "b", "baseAssetsPrefix": ""})
    monkeypatch.setattr(_uploadFile, "validateUnallowedFileExtensionAndContentType", VALIDATE)
    monkeypatch.setattr(_uploadFile, "unallowedFileExtension", UNALLOWED_EXTENSION)
    monkeypatch.setattr(_uploadFile, "save_upload_details", lambda record: None)
    monkeypatch.setattr(_uploadFile, "generate_presigned_url", lambda *args, **kwargs: "https://s3.example/part")
    monkeypatch.setattr(_uploadFile, "s3", s3)
    monkeypatch.setattr(_uploadFile, "log_file_upload", lambda *args, **kwargs: None)

    def run(keys, upload_type="assetFile"):
        event = {
            "requestContext": {"http": {"method": "POST", "path": "/uploads"},
                               "authorizer": {"jwt": {"claims": {"sub": "u1"}}}},
            "pathParameters": None, "queryStringParameters": None,
            "body": json.dumps({
                "assetId": ASSET_ID, "databaseId": DATABASE_ID, "uploadType": upload_type,
                "files": [{"relativeKey": key, "file_size": 1024} for key in keys],
            }),
        }
        response = _uploadFile.lambda_handler(event, MagicMock())
        return response["statusCode"], json.loads(response["body"]), s3

    return run


def _assert_echoes_no_key(body, keys):
    """No submitted key, file name or name stem appears anywhere in the response body."""
    text = json.dumps(body, ensure_ascii=False)
    for key in keys:
        name = key.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0]
        for value in (key, name, stem):
            assert value not in text, value


@pytest.mark.unit
class TestTheRefusalNamesTheFilesByPosition:
    def test_mixed_allowed_and_refused_files(self, upload):
        keys = ["/model.glb", "/setup.exe", "/notes.txt", "/run.bat", "/scene.usdz"]

        status, body, s3 = upload(keys)

        assert status == 400, body
        assert set(body) == {"message", "refusedFileIndexes"}
        assert body["refusedFileIndexes"] == [1, 3]
        assert body["message"].startswith(f"VAMS General Error: {UNSUPPORTED_FILE_EXTENSION_REFUSAL}: ")
        assert "2 files use .bat, .exe" in body["message"]
        assert "Remove these files from the upload" in body["message"]
        _assert_echoes_no_key(body, keys)
        s3.create_multipart_upload.assert_not_called()

    def test_one_refused_file(self, upload):
        status, body, _s3 = upload(["/a.glb", "/b.glb", "/tool.exe"])

        assert status == 400, body
        assert body["refusedFileIndexes"] == [2]
        assert "1 file uses .exe" in body["message"]

    def test_markup_in_a_name_never_reaches_the_body(self, upload):
        keys = ["/ok.glb"] + MARKUP_NAMES

        status, body, _s3 = upload(keys)

        assert status == 400, body
        assert body["refusedFileIndexes"] == [1, 2]
        text = json.dumps(body)
        for fragment in ("<", ">", "script", "img", "onerror", "alert", '">'):
            assert fragment not in body["message"], fragment
        assert "<" not in text
        _assert_echoes_no_key(body, keys)

    def test_a_long_unicode_name_never_reaches_the_body(self, upload):
        keys = [LONG_UNICODE_NAME, "/ok.glb"]

        status, body, _s3 = upload(keys)

        assert status == 400, body
        assert body["refusedFileIndexes"] == [0]
        for fragment in ("Ünïcødé", "файл", "模型"):
            assert fragment not in json.dumps(body, ensure_ascii=False), fragment
        assert len(body["message"]) < 300

    def test_an_extension_in_another_case_is_named_by_the_list_entry(self, upload):
        # The blocklist compares case-insensitively, so the entry the message names is the list's own
        # ".exe", never the caller's spelling of it. (A trailing dot or a ':' never reaches this check
        # on a new upload: the request model refuses those keys first.)
        keys = ["/Payload.EXE", "/tool.Exe"]

        status, body, _s3 = upload(keys)

        assert status == 400, body
        assert body["refusedFileIndexes"] == [0, 1]
        assert "2 files use .exe," in body["message"]
        assert ".EXE" not in body["message"] and ".Exe" not in body["message"]

    def test_a_preview_upload_with_a_blocked_extension(self, upload):
        status, body, _s3 = upload(["/thumb.exe"], upload_type="assetPreview")

        assert status == 400, body
        assert body["refusedFileIndexes"] == [0]
        assert "1 file uses .exe" in body["message"]

    def test_a_preview_file_with_a_blocked_extension(self, upload):
        status, body, _s3 = upload(["/model.glb", "/model.glb.previewFile.exe"])

        assert status == 400, body
        assert body["refusedFileIndexes"] == [1]

    def test_every_file_allowed_initializes(self, upload):
        # POSITIVE CONTROL: the same harness with no blocked extension reaches the multipart uploads.
        status, body, s3 = upload(["/model.glb", "/notes.txt", "/model.glb.previewFile.png"])

        assert status == 200, body
        assert "refusedFileIndexes" not in body
        assert s3.create_multipart_upload.call_count == 3

    def test_another_refusal_keeps_its_body_shape(self, upload):
        # A preview with a non-image extension is a different 400: message only, as before.
        status, body, _s3 = upload(["/thumb.pdf"], upload_type="assetPreview")

        assert status == 400, body
        assert set(body) == {"message"}

    def test_the_server_log_names_positions_and_entries_not_keys(self, upload, monkeypatch):
        logger = MagicMock()
        monkeypatch.setattr(_uploadFile, "logger", logger)
        keys = ["/model.glb", "/setup.exe"] + MARKUP_NAMES

        status, _body, _s3 = upload(keys)

        assert status == 400
        warnings = [call.args[0] for call in logger.warning.call_args_list]
        refusal_lines = [line for line in warnings if "blocked extensions" in line]
        assert len(refusal_lines) == 1, warnings
        line = refusal_lines[0]
        assert "refused 3 of 4 files" in line
        assert "['.bat', '.exe']" in line and "[1, 2, 3]" in line
        assert ASSET_ID in line and DATABASE_ID in line
        for fragment in keys + ["model", "setup", "script", "onerror", "<", ">"]:
            assert fragment not in line, fragment


@pytest.mark.unit
class TestTheSharedRefusal:
    def test_names_each_entry_once_in_order(self):
        message, indexes, extensions = unsupported_file_extension_refusal(
            ["/b.exe", "/a.glb", "/c.bat", "/d.exe"], UNALLOWED_EXTENSION)

        assert indexes == [0, 2, 3]
        assert extensions == [".bat", ".exe"]
        assert "3 files use .bat, .exe," in message

    def test_no_refused_file_is_none(self):
        assert unsupported_file_extension_refusal(["/a.glb", "/b.txt"], UNALLOWED_EXTENSION) is None

    def test_the_entry_named_is_the_lists_own(self):
        for key in ("/Payload.EXE", "/a:b.exe", "/x.exe ", "/builds.exe/"):
            entry = UNALLOWED_EXTENSION(key)
            assert entry in UNALLOWED_FILE_EXTENSION_LIST, key
            assert entry == entry.lower()
        assert UNALLOWED_EXTENSION("/notes.txt") == ""
