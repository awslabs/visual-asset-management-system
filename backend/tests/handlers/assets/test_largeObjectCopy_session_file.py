# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file of a resumable upload session that the copy engine landed sends no email of its own (#2927).

The finaliser sends one subscription email for the whole session when it settles; the engine's per-job
email would make a session with a file over 5 GiB notify its subscribers twice."""

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE_NAME", "t-copy-jobs")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "assetStorageTable")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "t-uploads")
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "t-executions")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "sendEmailFunction")
os.environ.setdefault("PROCESS_WORKFLOW_OUTPUT_LAMBDA_FUNCTION_NAME", "processOutput")

from backend.backend.handlers.assets import largeObjectCopy as engine  # noqa: E402


def _job(**extra):
    return {"jobId": "j1", "databaseId": "db", "assetId": "a1", "dest": {"bucket": "b", "key": "p/a.bin"}, **extra}


@pytest.fixture
def mocks(monkeypatch):
    mailer = MagicMock()
    table = MagicMock()
    table.get_item.return_value = {}
    monkeypatch.setattr(engine, "lambda_client", mailer)
    monkeypatch.setattr(engine, "asset_table", table)
    return mailer


@pytest.mark.unit
class TestEngineEmail:
    def test_an_upload_job_emails_the_subscribers(self, mocks):
        engine._after_landing(_job())
        mocks.invoke.assert_called_once()
        assert json.loads(mocks.invoke.call_args.kwargs["Payload"]) == {"databaseId": "db", "assetId": "a1"}

    def test_a_session_file_job_sends_no_email(self, mocks):
        engine._after_landing(_job(sessionFileId="f" * 26))
        mocks.invoke.assert_not_called()
