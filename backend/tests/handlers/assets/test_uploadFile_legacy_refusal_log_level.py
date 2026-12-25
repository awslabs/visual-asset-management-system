# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The legacy POST /uploads logs a refused file type at WARNING (#1528 / #2926).

A refused file type is the caller's input, not a service fault. The session path already logs it at
WARNING; the legacy handler used to log it at ERROR with a traceback. The 400 answer is unchanged, and
other VAMS errors keep their ERROR log.
"""

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import uploadFile as _uploadFile  # noqa: E402

AUTHENTICATED = {"tokens": ["some-user"], "roles": ["database-user"], "mfaEnabled": False}
STORED_ASSET = {"databaseId": "db-a", "assetId": "xasset-1", "assetName": "asset one", "bucketId": "bucket-1"}


class _Enforcer:
    def __init__(self, claims_and_roles):
        pass

    def enforceAPI(self, event):
        return True

    def enforce(self, obj, act):
        return True


class _Logger:
    def __init__(self):
        self.calls = []

    def warning(self, message, *args, **kwargs):
        self.calls.append(("warning", str(message)))

    def error(self, message, *args, **kwargs):
        self.calls.append(("error", str(message)))

    def exception(self, message, *args, **kwargs):
        self.calls.append(("error", str(message)))

    def info(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass


@pytest.fixture
def run(monkeypatch):
    log = _Logger()
    monkeypatch.setattr(_uploadFile, "logger", log)
    monkeypatch.setattr(_uploadFile, "CasbinEnforcer", _Enforcer)
    monkeypatch.setattr(_uploadFile, "request_to_claims", lambda event: AUTHENTICATED)
    monkeypatch.setattr(_uploadFile, "get_asset_details", lambda database_id, asset_id: STORED_ASSET)
    monkeypatch.setattr(_uploadFile, "check_user_rate_limit", lambda user_id: True)
    monkeypatch.setattr(_uploadFile, "get_database_details", lambda database_id: {"databaseId": database_id})
    monkeypatch.setattr(_uploadFile, "get_default_bucket_details",
                        lambda bucket_id: {"bucketName": "bucket", "baseAssetsPrefix": "assets/"})

    def call(key):
        event = {
            "body": json.dumps({"assetId": "xasset-1", "databaseId": "db-a", "uploadType": "assetFile",
                                "files": [{"relativeKey": key, "file_size": 10}]}),
            "requestContext": {"http": {"path": "/uploads", "method": "POST"}},
            "headers": {},
        }
        return _uploadFile.lambda_handler(event, MagicMock())

    return call, log


@pytest.mark.unit
class TestRefusedFileTypeLogLevel:
    def test_a_refused_file_type_is_logged_at_warning_and_not_at_error(self, run, monkeypatch):
        call, log = run
        # common.s3 is a stub in this module's harness, so the blocklist lookup is supplied here
        monkeypatch.setattr(_uploadFile, "unallowedFileExtension",
                            lambda key: ".exe" if key.endswith(".exe") else "")

        response = call("tool.exe")

        assert response["statusCode"] == 400, log.calls
        body = json.loads(response["body"])
        assert body["message"].startswith("VAMS General Error: Files contain an unsupported file extension: 1 file uses .exe")
        # The refused file is named by its position, and the refusal offers no key
        assert body["refusedFileIndexes"] == [0]
        assert "tool.exe" not in body["message"]
        levels = [level for level, _ in log.calls]
        assert "warning" in levels, log.calls
        assert "error" not in levels, log.calls

    def test_another_vams_error_is_still_logged_at_error(self, run, monkeypatch):
        call, log = run
        def refuse(*args, **kwargs):
            raise _uploadFile.VAMSGeneralErrorResponse("Something else went wrong")

        monkeypatch.setattr(_uploadFile, "initialize_upload", refuse)

        response = call("/model.glb")

        assert response["statusCode"] == 400
        assert ("error", "VAMS error: VAMS General Error: Something else went wrong") in log.calls
