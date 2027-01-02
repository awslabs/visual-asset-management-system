# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A group abort lists as ``aborted`` only the members its call stopped.

The single abort answers a 200 for a run that was not running ("Execution was not running (status
SUCCEEDED), so it was not aborted."). The group loop used to map every 200 to ``"status": "aborted"``, so
a live 300-run group listed 137 members as aborted while 68 of them had finished on their own.

These tests call the real single abort (``abort_execution``) against a moto main table holding rows built
by the production row writer, and map its real answers: RUNNING and QUEUED rows are aborted; SUCCEEDED and
FAILED rows are counted in ``alreadyTerminalCount`` and not listed; a member whose abort errors is listed
as ``error`` with the reason. Only what is not the code under test (authorization, Step Functions, the
queue table, pipeline rows, locks, events) is stubbed.
"""

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# The repeat test module sets the table-name environment the service reads at import; import it first.
from backend.tests.handlers.workflows.test_executionService_group_abort_repeat import (  # isort: skip
    _create_main_table, _row, REGION)
from backend.backend.common.workflows import executionOutputs as eo
from backend.backend.handlers.workflows import executionService as le

MOD = le.__name__


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        main = _create_main_table(resource)
        monkeypatch.setattr(le, "dynamodb", resource)
        yield resource, main


def _put(resource, main, index, status):
    """RUNNING and QUEUED rows as launched; SUCCEEDED and FAILED rows finished by the production writer."""
    row = _row(index, "QUEUED" if status == "QUEUED" else "RUNNING")
    if status == "QUEUED":
        row["queueKey"] = f"Q#{index}"
        row["queueLane"] = "user"
    main.put_item(Item=row)
    if status in ("SUCCEEDED", "FAILED"):
        assert eo.finalize_main_row(resource, le.workflow_execution_database_v2, row["workflowExecutionId"],
                                    "db", "wf", status, "2026-12-27T01:00:00.000000Z")
    return row["workflowExecutionId"]


def _group_abort(group_rows):
    """Run abort_group over the given main rows, but with the group query returning them as READ (stale), so a
    SUCCEEDED/FAILED row is reached by the member abort the way a run that finished after the query is."""
    le.claims_and_roles = {"tokens": ["u1"]}
    with patch(f"{MOD}._executions_in_group", return_value=group_rows), \
            patch(f"{MOD}.authorize_abort", return_value=(True, "")), \
            patch(f"{MOD}.get_pipeline_execution_rows", return_value=[]), \
            patch(f"{MOD}._cancel_output_copies", return_value=[]), \
            patch(f"{MOD}._remove_queued_run", return_value=le.QUEUED_ABORT_REMOVED), \
            patch.object(le.sfn, "stop_execution", return_value={}), \
            patch.object(le.el, "release_locks_for_execution"), \
            patch(f"{MOD}.emit_workflow_execution_completed", MagicMock()), \
            patch(f"{MOD}.log_actions", MagicMock()), \
            patch.object(le.eo, "set_pipeline_status"):
        response = le.abort_group({}, "g1")
    assert response["statusCode"] == 200
    return json.loads(response["body"])["message"]


def _stale_active(row):
    """The row as the group query read it, before the run finished."""
    return dict(row, executionStatus="RUNNING", executionStopDate="")


@pytest.mark.unit
class TestTheGroupAnswerTellsWhatTheCallDid:

    def test_members_that_finished_before_the_call_reached_them_are_not_listed_as_aborted(self, table):
        resource, main = table
        ids = {s: _put(resource, main, i, s) for i, s in enumerate(["RUNNING", "QUEUED", "SUCCEEDED", "FAILED"])}
        stale = [_stale_active(main.get_item(Key={"workflowExecutionId": ids[s],
                                                  "workflowDatabaseId:workflowId": "db:wf"})["Item"])
                 for s in ("RUNNING", "QUEUED", "SUCCEEDED", "FAILED")]
        message = _group_abort(stale)
        listed = {r["executionId"]: r["status"] for r in message["results"]}
        assert listed == {ids["RUNNING"]: "aborted", ids["QUEUED"]: "aborted"}
        assert message["abortedThisCall"] == 2
        assert message["alreadyTerminalCount"] == 2
        # The rows say the same: the two that finished on their own kept their status.
        status = {s: main.get_item(Key={"workflowExecutionId": i, "workflowDatabaseId:workflowId": "db:wf"})
                  ["Item"]["executionStatus"] for s, i in ids.items()}
        assert status == {"RUNNING": "ABORTED", "QUEUED": "ABORTED", "SUCCEEDED": "SUCCEEDED", "FAILED": "FAILED"}

    def test_a_group_where_all_finished_aborts_nothing(self, table):
        resource, main = table
        ids = [_put(resource, main, i, "SUCCEEDED") for i in range(5)]
        stale = [_stale_active(main.get_item(Key={"workflowExecutionId": i,
                                                  "workflowDatabaseId:workflowId": "db:wf"})["Item"])
                 for i in ids]
        message = _group_abort(stale)
        assert message["results"] == [] and message["abortedThisCall"] == 0
        assert message["alreadyTerminalCount"] == 5

    def test_a_member_whose_abort_fails_is_listed_as_error_with_the_reason(self, table):
        resource, main = table
        ids = [_put(resource, main, i, "RUNNING") for i in range(2)]
        rows = [main.get_item(Key={"workflowExecutionId": i, "workflowDatabaseId:workflowId": "db:wf"})["Item"]
                for i in ids]
        real = le.abort_execution

        def _abort(event, execution_id):
            if execution_id == ids[0]:
                return {"statusCode": 400, "body": json.dumps({"message": "Abort refused for this run"})}
            return real(event, execution_id)

        with patch(f"{MOD}.abort_execution", side_effect=_abort):
            message = _group_abort(rows)
        listed = {r["executionId"]: r for r in message["results"]}
        assert listed[ids[0]] == {"executionId": ids[0], "status": "error", "message": "Abort refused for this run"}
        assert listed[ids[1]]["status"] == "aborted"
        assert message["abortedThisCall"] == 1

    def test_a_member_that_finished_does_not_use_the_per_call_cap_for_an_abort_that_never_happened(self, table):
        """The cap bounds the work done, so members found finished still count toward it."""
        resource, main = table
        ids = [_put(resource, main, i, "SUCCEEDED") for i in range(3)]
        stale = [_stale_active(main.get_item(Key={"workflowExecutionId": i,
                                                  "workflowDatabaseId:workflowId": "db:wf"})["Item"])
                 for i in ids]
        with patch.object(le, "MAX_GROUP_ABORT_PER_REQUEST", 2):
            message = _group_abort(stale)
        assert message["moreRemaining"] is True and message["remainingCount"] == 1
        assert message["alreadyTerminalCount"] == 2


@pytest.mark.unit
class TestTheSingleAbortAnswersWhetherItStopped:

    @pytest.mark.parametrize("status,stopped", [("RUNNING", True), ("QUEUED", True),
                                                ("SUCCEEDED", False), ("FAILED", False)])
    def test_the_single_abort_body_carries_aborted_and_the_status_when_not_running(self, table, status, stopped):
        resource, main = table
        execution_id = _put(resource, main, 1, status)
        with patch(f"{MOD}.authorize_abort", return_value=(True, "")), \
                patch(f"{MOD}.get_pipeline_execution_rows", return_value=[]), \
                patch(f"{MOD}._cancel_output_copies", return_value=[]), \
                patch(f"{MOD}._remove_queued_run", return_value=le.QUEUED_ABORT_REMOVED), \
                patch.object(le.sfn, "stop_execution", return_value={}), \
                patch.object(le.el, "release_locks_for_execution"), \
                patch(f"{MOD}.emit_workflow_execution_completed", MagicMock()), \
                patch(f"{MOD}.log_actions", MagicMock()), \
                patch.object(le.eo, "set_pipeline_status"):
            body = json.loads(le.abort_execution({}, execution_id)["body"])
        assert body["aborted"] is stopped
        if stopped:
            assert body["message"] == "Execution aborted" and "status" not in body
        else:
            assert body["status"] == status
            assert body["message"].startswith(f"Execution was not running (status {status})")
