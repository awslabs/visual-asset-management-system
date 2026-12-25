# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lane L D3: the details view never reports a step of a QUEUED run as running (the CLI, MCP and web show it)."""

import os

import pytest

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

from backend.backend.handlers.workflows import executionService as svc  # noqa: E402

QUEUED = {"executionStatus": "QUEUED", "workflow_execution_arn": ""}


@pytest.mark.unit
class TestQueuedRunSteps:
    def test_a_step_stored_running_by_an_earlier_launch_is_presented_new(self):
        rows = [{"pipelineExecutionId": "P0", "executionStatus": "RUNNING",
                 "executionStartDate": "2026-12-23T00:00:00Z"},
                {"pipelineExecutionId": "P1", "executionStatus": "NEW", "executionStartDate": ""}]
        presented = svc._present_queued_pipeline_rows(QUEUED, rows)
        assert [r["executionStatus"] for r in presented] == ["NEW", "NEW"]
        assert presented[0]["executionStartDate"] == ""
        assert rows[0]["executionStatus"] == "RUNNING"  # the stored row is not changed

    def test_a_started_run_keeps_its_step_status(self):
        rows = [{"pipelineExecutionId": "P0", "executionStatus": "RUNNING"}]
        for main in ({"executionStatus": "RUNNING", "workflow_execution_arn": "arn:x"},
                     {"executionStatus": "QUEUED", "workflow_execution_arn": "arn:x"}):
            assert svc._present_queued_pipeline_rows(main, rows)[0]["executionStatus"] == "RUNNING"

    def test_the_details_view_reads_its_steps_through_the_queued_presentation(self):
        import inspect
        source = inspect.getsource(svc)
        assert "_present_queued_pipeline_rows(main_item, get_pipeline_execution_rows(execution_id))" in source
