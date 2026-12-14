# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""No test sends a CloudWatch Logs request (tests/cloudWatchLogsGuard.py, installed by backend/conftest.py).

The guard refuses a Logs request at the transport, so it never leaves the host, and the conftest fails the
test that sent it. These tests show it refusing one, show which requests it guards, and pin the cause of
the requests it was added for: models.common writing its error records through the real audit module.
"""

import importlib
from types import SimpleNamespace
from urllib.parse import urlsplit

import boto3
import pytest

from tests import cloudWatchLogsGuard


def _request(url, target=None):
    return SimpleNamespace(url=url, headers={"X-Amz-Target": target} if target else {})


def test_an_unstubbed_logs_request_is_refused_and_recorded():
    first = len(cloudWatchLogsGuard.refused_requests)
    client = boto3.client("logs", region_name="us-east-1")
    try:
        with pytest.raises(cloudWatchLogsGuard.RealRequestRefused):
            client.describe_log_groups()
        refused = [entry.split(" ", 1) for entry in cloudWatchLogsGuard.refused_requests[first:]]
        assert [operation for operation, _url in refused] == ["DescribeLogGroups"]
        assert urlsplit(refused[0][1]).hostname == "logs.us-east-1.amazonaws.com"
    finally:
        # This test sends one on purpose; take it back so the conftest does not fail the test for it.
        del cloudWatchLogsGuard.refused_requests[first:]


@pytest.mark.parametrize("request_, guarded", [
    (_request("https://logs.us-east-1.amazonaws.com/", b"Logs_20140328.CreateLogStream"), True),
    (_request("http://127.0.0.1:4566/", "Logs_20140328.FilterLogEvents"), True),
    (_request("https://logs.eusc-de-east-1.amazonaws.eu/"), True),
    (_request("https://dynamodb.us-east-1.amazonaws.com/", "DynamoDB_20120810.GetItem"), False),
    (_request("https://s3.us-east-1.amazonaws.com/bucket/logs/key"), False),
    (_request("https://logstash.example.com/logs.us-east-1.amazonaws.com/"), False),
    (_request("http://127.0.0.1:8080/2015-03-31/functions/f/invocations"), False),
], ids=["logs-target", "logs-target-local-endpoint", "logs-host", "dynamodb", "s3-logs-prefix",
        "logs-host-in-path", "loopback"])
def test_only_cloudwatch_logs_requests_are_guarded(request_, guarded):
    assert cloudWatchLogsGuard.is_guarded_request(request_) is guarded


def test_models_common_writes_error_records_through_the_mock_audit_module():
    log_errors = importlib.import_module("models.common").log_errors
    assert log_errors.__code__.co_filename.endswith("tests/mocks/customLogging/auditLogging.py")
