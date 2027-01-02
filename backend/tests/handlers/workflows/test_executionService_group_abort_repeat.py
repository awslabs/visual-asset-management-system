# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A group abort repeated while ``moreRemaining`` is true answers only what each call did.

A group of about 1,100 queued runs took 21 calls to abort, and every call listed every member an earlier
call had finished, so the answers grew with each repeat. Each call now lists only the members it aborted
(or failed to), counts finished members in ``alreadyTerminalCount``, and the group query leaves finished
rows out on the DynamoDB side (``FilterExpression``), so neither the answer nor the per-call work grows
with the rows earlier calls finished. The 200-run cap stays.

The rows are real: a moto table with the group index, rows built by the production row writer
(``build_workflow_execution_record``: RUNNING and QUEUED rows hold ``executionStopDate`` as the EMPTY STRING,
the attribute exists) and finished by the production finisher (``finalize_main_row``). An earlier version of
these tests used an in-memory fake that read an empty stop date as "not stopped"; the real filter
(``attribute_not_exists``) matched no active row, and a live 1,097-run group answered ``abortedThisCall 0``.
"""

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.backend.common.workflows import executionOutputs as eo
from backend.backend.common.workflows import executionRecords as er
from backend.tests.handlers.workflows import test_executionService_wb53 as base

le = base.le
MOD = base.MOD
GROUP_SIZE = 1100
REGION = "us-east-1"
SK = "workflowDatabaseId:workflowId"


def _create_main_table(resource):
    return resource.create_table(
        TableName=le.workflow_execution_database_v2, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                   {"AttributeName": SK, "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "workflowExecutionId", "AttributeType": "S"},
                              {"AttributeName": SK, "AttributeType": "S"},
                              {"AttributeName": "executionGroupId", "AttributeType": "S"},
                              {"AttributeName": "executionStartDate", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[{
            "IndexName": "WorkflowExecutionsByGroupGSI",
            "KeySchema": [{"AttributeName": "executionGroupId", "KeyType": "HASH"},
                          {"AttributeName": "executionStartDate", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "ALL"}}])


def _row(index, status, group="g1"):
    """A main row exactly as the launch path writes it."""
    return er.build_workflow_execution_record(
        execution_id=f"e{index:031d}", workflow_database_id="db", workflow_id="wf", workflow_arn="arn:wf",
        workflow_execution_arn="" if status == "QUEUED" else f"arn:exec:{index}",
        execution_start_date=f"2026-12-27T00:{index // 60 % 60:02d}:{index % 60:02d}.{index:06d}Z",
        execution_status=status, triggered_by_user_id="u1", trigger_type="manual",
        execution_log_group_arn="", execution_group_id=group)


def _finish(resource, row, status="SUCCEEDED"):
    assert eo.finalize_main_row(resource, le.workflow_execution_database_v2, row["workflowExecutionId"],
                                "db", "wf", status, "2026-12-27T01:00:00.000Z")


@pytest.fixture
def main_table(monkeypatch):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        table = _create_main_table(resource)
        monkeypatch.setattr(le, "dynamodb", resource)
        yield resource, table


def _load(resource, table, statuses):
    rows = []
    for index, status in enumerate(statuses):
        row = _row(index, "RUNNING" if status == "RUNNING" else "QUEUED" if status == "QUEUED" else "RUNNING")
        table.put_item(Item=row)
        if status not in ("RUNNING", "QUEUED"):
            _finish(resource, row, status)
        rows.append(row)
    return rows


def _group_statuses():
    # Shaped like the live group: mostly waiting, some running, some finished.
    return ["QUEUED"] * 700 + ["RUNNING"] * 99 + ["SUCCEEDED"] * 301


def _run_until_done(resource, table):
    """Call abort_group until moreRemaining is gone; each member abort finishes the row through the real
    finisher (ABORTED + a stop date)."""
    def _abort(_event, execution_id):
        assert eo.finalize_main_row(resource, le.workflow_execution_database_v2, execution_id, "db", "wf",
                                    "ABORTED", "2026-12-27T02:00:00.000Z")
        return {"statusCode": 200, "body": json.dumps({"message": "Execution aborted"})}

    answers = []
    le.claims_and_roles = {"tokens": ["u1"]}
    with patch(f"{MOD}.authorize_abort", return_value=(True, "")), \
            patch(f"{MOD}.abort_execution", side_effect=_abort), \
            patch(f"{MOD}.log_actions", MagicMock()):
        for _ in range(20):
            response = le.abort_group({}, "g1")
            assert response["statusCode"] == 200
            answers.append(response["body"])
            if not json.loads(response["body"])["message"].get("moreRemaining"):
                break
    return answers


@pytest.mark.unit
class TestTheGroupQueryReadsRealRows:

    def test_the_row_writer_stores_an_empty_stop_date_on_active_rows(self):
        # The shape the filter must cope with: the attribute exists and is empty.
        for status in ("RUNNING", "QUEUED"):
            row = _row(1, status)
            assert row["executionStopDate"] == "" and "executionStopDate" in row

    def test_active_rows_are_found_and_finished_rows_are_counted(self, main_table):
        resource, table = main_table
        _load(resource, table, ["QUEUED"] * 3 + ["RUNNING"] * 2 + ["SUCCEEDED", "FAILED", "ABORTED"])
        counts = {}
        found = le._executions_in_group("g1", counts=counts)
        assert sorted(r["executionStatus"] for r in found) == ["QUEUED"] * 3 + ["RUNNING"] * 2
        assert counts["terminal"] == 3

    @pytest.mark.parametrize("stop_date", [None, "", "missing"])
    def test_a_missing_null_or_empty_stop_date_counts_as_not_stopped(self, main_table, stop_date):
        _resource, table = main_table
        row = _row(1, "RUNNING")
        if stop_date == "missing":
            del row["executionStopDate"]
        else:
            row["executionStopDate"] = stop_date
        table.put_item(Item=row)
        assert len(le._executions_in_group("g1", counts={})) == 1

    def test_a_real_stop_date_with_a_terminal_status_is_finished(self, main_table):
        resource, table = main_table
        row = _row(1, "RUNNING")
        table.put_item(Item=row)
        _finish(resource, row)
        counts = {}
        assert le._executions_in_group("g1", counts=counts) == []
        assert counts["terminal"] == 1


@pytest.mark.unit
class TestARepeatedGroupAbortStaysBounded:

    def test_a_group_of_real_rows_is_aborted_not_reported_terminal(self, main_table):
        resource, table = main_table
        _load(resource, table, ["QUEUED"] * 5 + ["RUNNING"] * 2)
        answers = _run_until_done(resource, table)
        message = json.loads(answers[0])["message"]
        assert message["abortedThisCall"] == 7 and message["alreadyTerminalCount"] == 0
        assert {r["status"] for r in message["results"]} == {"aborted"}
        stored = table.scan()["Items"]
        assert {r["executionStatus"] for r in stored} == {"ABORTED"}
        assert all(r["executionStopDate"] for r in stored)

    def test_a_later_answer_lists_none_of_the_members_an_earlier_call_aborted(self, main_table):
        resource, table = main_table
        _load(resource, table, _group_statuses())
        answers = _run_until_done(resource, table)
        assert len(answers) == 4  # 799 active at 200 per call
        first = {r["executionId"] for r in json.loads(answers[0])["message"]["results"]}
        second = json.loads(answers[1])["message"]
        assert len(first) == 200
        assert first.isdisjoint({r["executionId"] for r in second["results"]})
        assert second["alreadyTerminalCount"] == 301 + 200
        assert second["abortedThisCall"] == 200

    def test_no_answer_outgrows_one_call_of_work_and_every_active_row_ends_aborted(self, main_table):
        resource, table = main_table
        statuses = ["QUEUED"] * (GROUP_SIZE - 150) + ["RUNNING"] * 100 + ["SUCCEEDED"] * 50
        _load(resource, table, statuses)
        answers = _run_until_done(resource, table)
        assert len(answers) == 6  # 1,050 active at 200 per call
        sizes = [len(a) for a in answers]
        assert max(sizes) <= sizes[0] * 1.05
        per_row = sizes[0] / 200
        assert sum(sizes) < per_row * (GROUP_SIZE + 200)
        last = json.loads(answers[-1])["message"]
        assert last["alreadyTerminalCount"] == GROUP_SIZE - len(last["results"])
        assert "moreRemaining" not in last
        assert sorted(r["executionStatus"] for r in table.scan()["Items"]).count("ABORTED") == 1050
        # A further call finds nothing active and aborts nothing.
        again = _run_until_done(resource, table)
        message = json.loads(again[0])["message"]
        assert message["abortedThisCall"] == 0 and message["alreadyTerminalCount"] == GROUP_SIZE

    def test_a_cut_answer_counts_what_is_left(self, main_table):
        resource, table = main_table
        _load(resource, table, ["QUEUED"] * GROUP_SIZE)
        first = json.loads(_run_until_done(resource, table)[0])["message"]
        assert first["moreRemaining"] is True
        assert first["remainingCount"] == GROUP_SIZE - 200

    def test_a_group_whose_members_all_finished_is_found_not_404(self, main_table):
        resource, table = main_table
        _load(resource, table, ["SUCCEEDED"] * 3)
        message = json.loads(_run_until_done(resource, table)[0])["message"]
        assert message["results"] == [] and message["alreadyTerminalCount"] == 3
