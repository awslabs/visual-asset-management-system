# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The per-user upload initialization limit is one atomic counter and fails closed.

check_user_rate_limit adds one to a per-user, per-UTC-minute counter item in the upload table with a
conditional UpdateItem. These tests run it against a moto table: concurrent callers share exactly
the limit, users and minutes are independent, and a counter that cannot be updated refuses the
request (503 with Retry-After) instead of skipping the limit.
"""

import json
import os
import threading
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import uploadFile as uf  # noqa: E402

LIMIT = uf.MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        t = ddb.create_table(
            TableName="t-rate",
            KeySchema=[{"AttributeName": "uploadId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "uploadId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        with patch.object(uf, "asset_upload_table", t):
            yield t


def _at(minute):
    return patch.object(uf, "utc_now", return_value=datetime(2026, 12, 20, 10, minute, 5, tzinfo=timezone.utc))


@pytest.mark.unit
class TestAtomicCounter:
    def test_limit_passes_then_refuses(self, table):
        with _at(1):
            results = [uf.check_user_rate_limit("alice") for _ in range(LIMIT + 5)]
        assert results == [True] * LIMIT + [False] * 5

    def test_concurrent_initializations_pass_exactly_the_limit(self, table):
        results, lock = [], threading.Lock()
        barrier = threading.Barrier(LIMIT * 3)

        def worker():
            barrier.wait()
            r = uf.check_user_rate_limit("alice")
            with lock:
                results.append(r)

        # moto applies a conditional update as read-then-write without the per-item atomicity DynamoDB
        # guarantees, so the table call is serialized to model that guarantee; the callers still race.
        real_update, item_lock = table.update_item, threading.Lock()

        def atomic_update(**kwargs):
            with item_lock:
                return real_update(**kwargs)

        with _at(2), patch.object(uf, "asset_upload_table", MagicMock(update_item=atomic_update)):
            threads = [threading.Thread(target=worker) for _ in range(LIMIT * 3)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        assert results.count(True) == LIMIT
        assert results.count(False) == LIMIT * 2

    def test_users_are_independent(self, table):
        with _at(3):
            assert [uf.check_user_rate_limit("alice") for _ in range(LIMIT)] == [True] * LIMIT
            assert uf.check_user_rate_limit("alice") is False
            assert uf.check_user_rate_limit("bob") is True

    def test_next_minute_starts_a_new_budget(self, table):
        with _at(4):
            [uf.check_user_rate_limit("alice") for _ in range(LIMIT)]
            assert uf.check_user_rate_limit("alice") is False
        with _at(5):
            assert uf.check_user_rate_limit("alice") is True

    def test_counter_item_has_ttl_and_a_reserved_sort_key(self, table):
        with _at(6):
            uf.check_user_rate_limit("alice")
        items = table.scan()["Items"]
        assert len(items) == 1
        assert items[0]["assetId"] == uf.RATE_LIMIT_ITEM_SORT_KEY
        expires = int(items[0]["expiresAt"])
        now = int(datetime(2026, 12, 20, 10, 6, 5, tzinfo=timezone.utc).timestamp())
        assert now < expires <= now + uf.RATE_LIMIT_ITEM_TTL_SECONDS

    def test_refused_calls_are_not_counted(self, table):
        with _at(7):
            [uf.check_user_rate_limit("alice") for _ in range(LIMIT + 10)]
        assert int(table.scan()["Items"][0]["requestCount"]) == LIMIT


@pytest.mark.unit
class TestFailClosed:
    @pytest.mark.parametrize("code", ["ProvisionedThroughputExceededException", "AccessDeniedException",
                                      "ResourceNotFoundException", "InternalServerError"])
    def test_a_failed_update_raises_never_returns_true(self, code):
        broken = MagicMock()
        broken.update_item.side_effect = ClientError({"Error": {"Code": code, "Message": "x"}}, "UpdateItem")
        with patch.object(uf, "asset_upload_table", broken), pytest.raises(uf.UploadRateLimitUnavailable):
            uf.check_user_rate_limit("alice")

    def test_a_non_client_error_raises(self):
        broken = MagicMock()
        broken.update_item.side_effect = RuntimeError("boom")
        with patch.object(uf, "asset_upload_table", broken), pytest.raises(uf.UploadRateLimitUnavailable):
            uf.check_user_rate_limit("alice")

    def test_the_log_names_the_error_class_only_with_an_alarm_marker(self):
        broken = MagicMock()
        broken.update_item.side_effect = RuntimeError("secret-detail")
        with patch.object(uf, "asset_upload_table", broken), patch.object(uf, "logger") as log:
            with pytest.raises(uf.UploadRateLimitUnavailable):
                uf.check_user_rate_limit("alice")
        logged = str(log.error.call_args)
        assert "UPLOAD_RATE_LIMIT_UNAVAILABLE" in logged and "RuntimeError" in logged
        assert "secret-detail" not in logged

    def test_handler_answers_503_with_retry_after(self):
        event = {"requestContext": {"http": {"path": "/uploads", "method": "POST"}}, "body": {"x": 1}}
        model = MagicMock(databaseId="db-1", assetId="asset-1")
        with patch.object(uf, "request_to_claims", return_value={"tokens": ["alice"], "roles": []}), \
                patch.object(uf, "CasbinEnforcer") as enf, \
                patch.object(uf, "parse", return_value=model), \
                patch.object(uf, "get_asset_details", return_value={"assetId": "asset-1"}), \
                patch.object(uf, "upload_authorization_object", return_value={}), \
                patch.object(uf, "initialize_upload",
                             side_effect=uf.UploadRateLimitUnavailable(uf.RATE_LIMIT_UNAVAILABLE_MESSAGE)):
            enf.return_value.enforce.return_value = True
            enf.return_value.enforceAPI.return_value = True
            r = uf.lambda_handler(event, None)
        assert r["statusCode"] == 503
        assert r["headers"]["Retry-After"] == "60"
        assert uf.RATE_LIMIT_UNAVAILABLE_MESSAGE in json.loads(r["body"])["message"]
