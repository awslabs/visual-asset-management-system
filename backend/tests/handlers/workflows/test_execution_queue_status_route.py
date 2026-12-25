# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /workflows/executions/queue (#3000): deny by default, aggregate figures only, enabled false with the queue
off, and a generic 503 when the queue cannot be read."""

import json
import os
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "t-exec-v2")
os.environ.setdefault("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "t-wf-inputs")
os.environ.setdefault("PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME", "t-pexec")
os.environ.setdefault("WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME", "t-wf-cfg")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_FILES_STORAGE_TABLE_NAME", "t-pin-files")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE_NAME", "t-pin-md")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE_NAME", "t-pin-cfg")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE_NAME", "t-of")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE_NAME", "t-om")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME", "t-or")
os.environ.setdefault("PIPELINE_EXECUTION_LOGS_STORAGE_TABLE_NAME", "t-logs")
os.environ.setdefault("WORKFLOW_STORAGE_TABLE_NAME", "t-workflows")
os.environ.setdefault("PIPELINE_STORAGE_TABLE_NAME", "t-pipelines")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")

os.environ.setdefault("WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE_NAME", "queue")

from backend.backend.common.workflows import executionQueue as eq  # noqa: E402
from backend.backend.handlers.workflows import executionService as svc  # noqa: E402

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
EVENT = {"requestContext": {"http": {"method": "GET", "path": "/workflows/executions/queue"}}}


def _body(response):
    return json.loads(response["body"] if isinstance(response, dict) else response.body)["message"]


def _status(response):
    return response["statusCode"] if isinstance(response, dict) else response.statusCode


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setenv(eq.ENV_ENABLED, "true")
    monkeypatch.setenv(eq.ENV_MAX_IN_FLIGHT, "5")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(
            TableName="queue", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "lane", "KeyType": "HASH"}, {"AttributeName": "sortKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "lane", "AttributeType": "S"},
                                  {"AttributeName": "sortKey", "AttributeType": "S"}])
        monkeypatch.setattr(svc, "dynamodb", ddb)
        monkeypatch.setattr(svc, "get_table_name", lambda key: "queue")
        yield table


@pytest.mark.unit
class TestQueueStatusRoute:
    def test_a_caller_without_the_route_gets_a_generic_403_and_no_figures(self, queue):
        with patch.object(svc, "_enforce_api", return_value=False):
            response = svc.handle_queue_status_request(dict(EVENT))
        assert _status(response) == 403
        assert "inFlight" not in json.dumps(json.loads(response["body"] if isinstance(response, dict) else response.body))

    def test_the_figures_are_aggregates_per_lane(self, queue):
        for i in range(3):
            assert eq.try_acquire_slot(queue, eq.LANE_USER, 5, f"E{i}", 3600)
        eq.enqueue(queue, eq.LANE_USER, "db:asset", "Q1", 50, {"workflowId": "secret-wf"}, "2026-12-23T00:00:00Z", 3600)
        with patch.object(svc, "_enforce_api", return_value=True):
            response = svc.handle_queue_status_request(dict(EVENT))
        assert _status(response) == 200
        body = _body(response)
        user = next(lane for lane in body["lanes"] if lane["lane"] == "user")
        assert (user["inFlight"], user["queued"], user["maxInFlight"]) == (3, 1, 5)
        text = json.dumps(body)
        # No run, workflow or asset of anyone is named.
        for leaked in ("E0", "Q1", "secret-wf", "db:asset"):
            assert leaked not in text

    def test_with_the_queue_off_it_says_so_and_reads_nothing(self, queue, monkeypatch):
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        with patch.object(svc, "_enforce_api", return_value=True), \
             patch.object(svc, "get_table_name", side_effect=AssertionError("no read")):
            response = svc.handle_queue_status_request(dict(EVENT))
        assert _status(response) == 200 and _body(response) == {"enabled": False, "lanes": []}

    def test_a_queue_read_failure_is_a_generic_503(self, queue):
        with patch.object(svc, "_enforce_api", return_value=True), \
             patch.object(svc.eqm, "status_summary", side_effect=RuntimeError("boom table-name")):
            response = svc.handle_queue_status_request(dict(EVENT))
        assert _status(response) == 503
        assert "boom" not in json.dumps(_body(response))

    def test_the_route_is_served_by_the_service_function(self):
        assert svc._route_set_of(dict(EVENT)) == svc.ROUTE_SET_SERVICE
