# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The upload session routes end to end against moto: create, register, part URLs, file complete,
session complete, cancel (#1528, R1 R3 R5 R6 R7 R8)."""

import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ALICE, ASSET_ID, DATABASE_ID, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


@pytest.mark.unit
class TestCreate:
    def test_create_returns_the_session_limits_and_a_head_with_the_rollback_guard(self, env):
        status, body, _ = env.call("POST", "/uploads/sessions", {"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        assert status == 201
        head = env.head(body["sessionId"])
        assert head["resumable"] is True and head["files"] == [] and head["status"] == "OPEN"
        assert head["UserId"] == "alice" and head["sessionVersion"] == 1
        assert body["limits"]["maxFilesPerRegisterCall"] == 100
        assert body["canResume"] is True and body["canAbort"] is True
        assert int(head["expiresAt"]) == int(head["sessionExpiresAt"]) + 7 * 86400

    def test_a_retried_create_with_the_same_client_request_id_returns_the_same_session(self, env):
        first = env.create(clientRequestId="req-1")
        second = env.create(clientRequestId="req-1")
        assert first == second
        assert len(env.uploads.scan()["Items"]) >= 1
        assert env.create(clientRequestId="req-2") != first
