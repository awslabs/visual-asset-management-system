# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A group abort reports and counts only the members it stopped (issue #1970).

``DELETE /workflows/executions/{executionId}?groupId=...`` reads the group's members from
WorkflowExecutionsByGroupGSI, which is eventually consistent. A member can finish on its own between that
read and its own abort; the single abort then leaves its status alone and answers 200 with the
not-running message (issue #344). That member is reported ``skipped-terminal``, like a member the GSI
already showed as finished, and is not counted in the ``abortedCount`` of the
``workflowExecutionGroupAbort`` audit record. Every abort attempt still counts toward the per-request
cap.

The group read, the row reads, the state-machine stop and the DynamoDB tables are stubbed; each member
goes through the real abort_execution and its guarded main-row write.

executionService resolves its table names at import (mirrors test_abort_finished_execution_message.py).
"""

import json
import os

import pytest
from unittest.mock import MagicMock, patch
from botocore.exceptions import ClientError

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

from backend.backend.handlers.workflows import executionService as le  # noqa: E402

MOD = "backend.backend.handlers.workflows.executionService"

CONDITIONAL_CHECK_FAILED = ClientError(
    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "The conditional request failed"}},
    "UpdateItem")

STOPPED = "e1970000000000000000000000000001"         # RUNNING, this call writes ABORTED
FINISHED = "e1970000000000000000000000000002"        # RUNNING in the GSI, SUCCEEDED before its abort
TERMINAL = "e1970000000000000000000000000003"        # already SUCCEEDED in the GSI
ABORTED_FIRST = "e1970000000000000000000000000004"   # RUNNING, another writer recorded ABORTED first


def _row(execution_id, status):
    return {"workflowExecutionId": execution_id, "workflowDatabaseId:workflowId": "wf-db:wf",
            "workflowDatabaseId": "wf-db", "workflowId": "wf",
            "workflow_execution_arn": "arn:ex:" + execution_id, "executionStatus": status,
            "executionStopDate": "" if status == "RUNNING" else "2026-11-25T10:00:00.000000Z",
            "executionGroupId": "g1"}


def _group_abort(gsi_rows, main_reads, rejected=()):
    """Run abort_group over `gsi_rows` (what the group read returns). `main_reads` maps an execution id
    to its successive main-row reads (the abort's own read, then the read-back after a rejected write);
    the guarded ABORTED write of each id in `rejected` loses to another writer. Returns (response body,
    the group audit record)."""
    reads = {eid: [dict(r) for r in rows] for eid, rows in main_reads.items()}

    def _read(execution_id, consistent_read=False):
        return reads[execution_id].pop(0)

    def _update_item(Key, **_kwargs):
        if Key["workflowExecutionId"] in rejected:
            raise CONDITIONAL_CHECK_FAILED
        return {}

    main_table = MagicMock()
    main_table.update_item.side_effect = _update_item
    log_actions = MagicMock()
    with patch(f"{MOD}._executions_in_group", return_value=[dict(r) for r in gsi_rows]), \
            patch(f"{MOD}.get_execution_main_row", side_effect=_read), \
            patch(f"{MOD}.authorize_abort", return_value=(True, "")), \
            patch(f"{MOD}.get_pipeline_execution_rows", return_value=[]), \
            patch(f"{MOD}._cancel_output_copies", return_value=[]), \
            patch.object(le.sfn, "stop_execution", return_value={}), \
            patch.object(le.el, "release_locks_for_execution"), \
            patch(f"{MOD}.emit_workflow_execution_completed"), \
            patch(f"{MOD}.log_actions", log_actions), \
            patch.object(le.eo, "set_pipeline_status"), \
            patch.object(le.dynamodb, "Table", return_value=main_table):
        response = le.abort_group({}, "g1")
    assert response["statusCode"] == 200
    group_records = [c.args[2] for c in log_actions.call_args_list
                     if c.args[1] == "workflowExecutionGroupAbort"]
    assert len(group_records) == 1
    return json.loads(response["body"]), group_records[0]


def _statuses(body):
    return {r["executionId"]: r["status"] for r in body["message"]["results"]}


@pytest.mark.unit
class TestAMemberThatFinishedBeforeItsAbortIsNotReportedAborted:
    def test_a_member_finished_between_the_group_read_and_its_abort_is_skipped_terminal(self):
        body, record = _group_abort(
            [_row(FINISHED, "RUNNING")],
            {FINISHED: [_row(FINISHED, "RUNNING"), _row(FINISHED, "SUCCEEDED")]},
            rejected={FINISHED})
        assert _statuses(body) == {FINISHED: "skipped-terminal"}
        assert record["abortedCount"] == 0

    def test_a_member_already_terminal_when_its_abort_reads_it_is_skipped_terminal(self):
        body, record = _group_abort(
            [_row(FINISHED, "RUNNING")], {FINISHED: [_row(FINISHED, "FAILED")]})
        assert _statuses(body) == {FINISHED: "skipped-terminal"}
        assert record["abortedCount"] == 0

    def test_a_mixed_group_counts_only_the_member_this_call_stopped(self):
        body, record = _group_abort(
            [_row(STOPPED, "RUNNING"), _row(FINISHED, "RUNNING"), _row(TERMINAL, "SUCCEEDED")],
            {STOPPED: [_row(STOPPED, "RUNNING")],
             FINISHED: [_row(FINISHED, "RUNNING"), _row(FINISHED, "SUCCEEDED")]},
            rejected={FINISHED})
        assert _statuses(body) == {STOPPED: "aborted", FINISHED: "skipped-terminal",
                                   TERMINAL: "skipped-terminal"}
        assert record["abortedCount"] == 1
        assert record["moreRemaining"] is False

    def test_a_member_stopped_by_this_call_whose_aborted_status_another_writer_recorded_is_aborted(self):
        body, record = _group_abort(
            [_row(ABORTED_FIRST, "RUNNING")],
            {ABORTED_FIRST: [_row(ABORTED_FIRST, "RUNNING"), _row(ABORTED_FIRST, "ABORTED")]},
            rejected={ABORTED_FIRST})
        assert _statuses(body) == {ABORTED_FIRST: "aborted"}
        assert record["abortedCount"] == 1

    def test_a_member_that_finished_on_its_own_still_counts_toward_the_request_cap(self):
        with patch(f"{MOD}.MAX_GROUP_ABORT_PER_REQUEST", 1):
            body, record = _group_abort(
                [_row(FINISHED, "RUNNING"), _row(STOPPED, "RUNNING")],
                {FINISHED: [_row(FINISHED, "RUNNING"), _row(FINISHED, "SUCCEEDED")],
                 STOPPED: [_row(STOPPED, "RUNNING")]},
                rejected={FINISHED})
        assert _statuses(body) == {FINISHED: "skipped-terminal"}
        assert body["message"]["moreRemaining"] is True
        assert record["abortedCount"] == 0
        assert record["moreRemaining"] is True
