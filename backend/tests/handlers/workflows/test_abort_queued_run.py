# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Abort of a QUEUED run: the conditional delete of the queued row decides between the abort and the promoter."""

import os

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


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setenv(eq.ENV_ENABLED, "true")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        yield ddb.create_table(
            TableName="queue", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "lane", "KeyType": "HASH"}, {"AttributeName": "sortKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "lane", "AttributeType": "S"},
                                  {"AttributeName": "sortKey", "AttributeType": "S"}])


def _take(queue, execution_id):
    if eq.try_acquire_slot(queue, eq.LANE_USER, 2, execution_id, 3600):
        return ""
    return eq.enqueue(queue, eq.LANE_USER, "A", execution_id, 10, {}, "2026-12-23T00:00:00Z", 3600)


@pytest.mark.unit
class TestAbortOfAQueuedRun:
    MAIN = {"workflowExecutionId": "E1", "workflowDatabaseId:workflowId": "db:wf", "executionStatus": "QUEUED",
            "workflow_execution_arn": "", "queueLane": eq.LANE_USER}

    def test_abort_that_wins_the_row_removes_the_run_from_the_queue(self, queue, monkeypatch):
        monkeypatch.setattr(svc, "dynamodb", boto3.resource("dynamodb", region_name=REGION))
        monkeypatch.setattr(svc, "get_table_name", lambda key: "queue")
        _take(queue, "E1"), _take(queue, "E2")
        key = _take(queue, "E3")
        assert svc._remove_queued_run("E1", dict(self.MAIN, queueKey=key)) == svc.QUEUED_ABORT_REMOVED
        assert eq.get_counter(queue, eq.LANE_USER)["queued"] == 0

    def test_abort_that_lost_the_row_before_the_arn_sets_the_flag(self, queue, monkeypatch):
        resource = boto3.resource("dynamodb", region_name=REGION)
        main = resource.create_table(
            TableName=svc.workflow_execution_database_v2, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                       {"AttributeName": "workflowDatabaseId:workflowId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "workflowExecutionId", "AttributeType": "S"},
                                  {"AttributeName": "workflowDatabaseId:workflowId", "AttributeType": "S"}])
        monkeypatch.setattr(svc, "dynamodb", resource)
        monkeypatch.setattr(svc, "get_table_name", lambda key: "queue")
        main.put_item(Item=dict(self.MAIN, queueKey="Q#gone"))
        assert svc._remove_queued_run("E1", dict(self.MAIN, queueKey="Q#gone")) == svc.QUEUED_ABORT_REQUESTED
        assert main.get_item(Key={"workflowExecutionId": "E1", "workflowDatabaseId:workflowId": "db:wf"})[
            "Item"]["abortRequested"] is True

    def test_abort_that_lost_the_row_after_the_arn_aborts_the_running_execution(self, queue, monkeypatch):
        resource = boto3.resource("dynamodb", region_name=REGION)
        main = resource.create_table(
            TableName=svc.workflow_execution_database_v2, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                       {"AttributeName": "workflowDatabaseId:workflowId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "workflowExecutionId", "AttributeType": "S"},
                                  {"AttributeName": "workflowDatabaseId:workflowId", "AttributeType": "S"}])
        monkeypatch.setattr(svc, "dynamodb", resource)
        monkeypatch.setattr(svc, "get_table_name", lambda key: "queue")
        main.put_item(Item=dict(self.MAIN, executionStatus="RUNNING", workflow_execution_arn="arn:x"))
        assert svc._remove_queued_run("E1", dict(self.MAIN, queueKey="Q#gone")) == svc.QUEUED_ABORT_STARTED


@pytest.mark.unit
class TestAbortWithTheQueueOff:
    """The queue was turned off while runs were QUEUED: the table and its name stay, so the abort still takes a run
    out of the queue; one whose queued row is gone ends here, because no promoter is deployed to start it."""
    MAIN = {"workflowExecutionId": "E1", "workflowDatabaseId:workflowId": "db:wf", "executionStatus": "QUEUED",
            "workflow_execution_arn": "", "queueLane": eq.LANE_USER}

    def test_the_queued_row_is_removed(self, queue, monkeypatch):
        monkeypatch.setattr(svc, "dynamodb", boto3.resource("dynamodb", region_name=REGION))
        monkeypatch.setattr(svc, "get_table_name", lambda key: "queue")
        _take(queue, "E1"), _take(queue, "E2")
        key = _take(queue, "E3")
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        assert svc._remove_queued_run("E3", dict(self.MAIN, queueKey=key)) == svc.QUEUED_ABORT_REMOVED
        assert eq.get_counter(queue, eq.LANE_USER)["queued"] == 0

    def test_a_run_whose_row_is_gone_ends_instead_of_waiting_for_a_promoter(self, queue, monkeypatch):
        monkeypatch.setattr(svc, "dynamodb", boto3.resource("dynamodb", region_name=REGION))
        monkeypatch.setattr(svc, "get_table_name", lambda key: "queue")
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        assert svc._remove_queued_run("E1", dict(self.MAIN, queueKey="Q#expired")) == svc.QUEUED_ABORT_REMOVED


@pytest.mark.unit
class TestPermanentDeleteOfAQueuedRun:
    @pytest.mark.parametrize("enabled", ["true", "false"])
    def test_a_queued_run_is_refused_as_in_progress(self, monkeypatch, enabled):
        monkeypatch.setenv(eq.ENV_ENABLED, enabled)
        from unittest.mock import patch
        main = {"workflowExecutionId": "E1", "workflowDatabaseId:workflowId": "db:wf", "workflowDatabaseId": "db",
                "workflowId": "wf", "executionStatus": "QUEUED", "executionStopDate": "", "workflow_execution_arn": ""}
        with patch.object(svc, "get_execution_main_row", return_value=main), \
             patch.object(svc, "get_workflow_execution_configuration_row", return_value={}), \
             patch.object(svc, "authorize_abort", return_value=(True, "")), \
             patch.object(svc, "get_pipeline_execution_rows", side_effect=AssertionError("nothing is deleted")):
            response = svc.permanent_delete_execution({"requestContext": {"http": {"method": "DELETE"}}}, "E1")
        status = response["statusCode"] if isinstance(response, dict) else response.statusCode
        body = response["body"] if isinstance(response, dict) else response.body
        assert status == 400 and "in progress" in body

    def test_with_the_queue_off_an_aborted_run_that_was_queued_is_deleted(self, monkeypatch):
        """Abort first, then permanent delete: the delete passes its in-progress guard with the switch off."""
        from unittest.mock import patch
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        main = {"workflowExecutionId": "E1", "workflowDatabaseId:workflowId": "db:wf", "workflowDatabaseId": "db",
                "workflowId": "wf", "executionStatus": "ABORTED", "executionStopDate": "2026-12-23T10:00:00Z",
                "workflow_execution_arn": "", "queueLane": eq.LANE_USER, "queueKey": "Q#1"}

        class _PastTheGuard(Exception):
            pass

        with patch.object(svc, "get_execution_main_row", return_value=main), \
             patch.object(svc, "get_workflow_execution_configuration_row", return_value={}), \
             patch.object(svc, "authorize_abort", return_value=(True, "")), \
             patch.object(svc, "get_pipeline_execution_rows", side_effect=_PastTheGuard):
            with pytest.raises(_PastTheGuard):
                svc.permanent_delete_execution({"requestContext": {"http": {"method": "DELETE"}}}, "E1")
