# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The session view names why a CANCELLED session was cancelled, as a generic code only (#2926)."""

import json
import os
import time

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, DATABASE_ID, SessionEnv, small_file  # noqa: E402

MIB = 1024 * 1024
us = svc.us


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _get(env, sid):
    status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
    assert status == 200, body
    return body


@pytest.mark.unit
class TestCancelledReason:
    @pytest.mark.parametrize("removal", ["archived", "deleted"])
    def test_a_session_whose_asset_was_removed_answers_the_generic_404(self, env, removal):
        sid = env.create(partSizeBytes=5 * MIB)
        env.register(sid, [small_file("a.txt")])
        us.cancel_sessions_for_asset(env.uploads, env.files, env.s3, DATABASE_ID, ASSET_ID,
                                     time.monotonic() + 5, enqueue=lambda message: True)
        assert env.head(sid)["cancelledReason"] == "assetRemoved"
        asset = env.assets.get_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})["Item"]
        env.assets.delete_item(Key={"databaseId": DATABASE_ID, "assetId": ASSET_ID})
        if removal == "archived":
            env.assets.put_item(Item={**asset, "databaseId": f"{DATABASE_ID}#deleted"})
        status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
        missing_status, missing_body, _ = env.call("GET", "/uploads/sessions/00000000-0000-4000-8000-000000000000")
        assert status == 404 and body == {"message": us.MSG_NOT_FOUND}
        assert (missing_status, missing_body) == (status, body)
        assert "assetRemoved" not in json.dumps(body)

    def test_a_user_cancel_reads_user_cancelled(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        status, _body, _ = env.call("POST", f"/uploads/sessions/{sid}/cancel")
        assert status == 202
        assert env.head(sid)["cancelledReason"] == "userCancelled"
        body = _get(env, sid)
        assert body["status"] == "CANCELLED"
        assert body["cancelledReason"] == "userCancelled"

    def test_an_open_session_has_no_cancelled_reason(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        assert "cancelledReason" not in _get(env, sid)

    def test_only_a_cancelled_session_with_a_known_code_returns_it(self):
        base = {"uploadId": "u", "databaseId": "d", "assetId": "a", "sessionExpiresAt": int(time.time()) + 3600}
        assert "cancelledReason" not in us.head_view({**base, "status": "OPEN", "cancelledReason": "assetRemoved"})
        assert "cancelledReason" not in us.head_view({**base, "status": "CANCELLED",
                                                      "cancelledReason": "internal detail: table x"})
        assert "cancelledReason" not in us.head_view({**base, "status": "CANCELLED"})
        assert "cancelledReason" not in us.head_view({**base, "status": "CANCELLED",
                                                      "cancelledReason": "assetRemoved"})
        assert us.head_view({**base, "status": "CANCELLED",
                             "cancelledReason": "userCancelled"})["cancelledReason"] == "userCancelled"
