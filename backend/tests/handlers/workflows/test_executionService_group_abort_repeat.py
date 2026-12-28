# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A group abort repeated while ``moreRemaining`` is true answers only what each call did.

A group of about 1,100 queued runs took 21 calls to abort, and every call listed every member an earlier
call had finished, so the answers grew with each repeat. Each call now lists only the members it aborted
(or failed to), counts finished members in ``alreadyTerminalCount``, and the group query leaves finished
rows out on the DynamoDB side (``FilterExpression``), so neither the answer nor the per-call work grows
with the rows earlier calls finished. The 200-run cap stays.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.tests.handlers.workflows import test_executionService_wb53 as base

le = base.le
MOD = base.MOD
GROUP_SIZE = 1100


class FakeGroupTable:
    """The group GSI over in-memory rows: honours the FilterExpression's intent (active rows only) and
    reports ``Count`` and ``ScannedCount`` the way DynamoDB does, one page per call."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def query(self, **kwargs):
        self.calls.append(kwargs)
        scanned = list(self.rows)
        if "FilterExpression" in kwargs:
            returned = [r for r in scanned if not r.get("executionStopDate")
                        and r.get("executionStatus") not in le.TERMINAL_STATUSES]
        else:
            returned = scanned
        return {"Items": [dict(r) for r in returned], "Count": len(returned), "ScannedCount": len(scanned)}


def _group():
    return [{"workflowExecutionId": f"e{i:031d}", "executionStatus": "QUEUED", "executionStopDate": ""}
            for i in range(GROUP_SIZE)]


def _run_until_done(table):
    """Call abort_group until moreRemaining is gone; each member abort marks the row ABORTED."""
    rows = {r["workflowExecutionId"]: r for r in table.rows}

    def _abort(_event, execution_id):
        rows[execution_id].update(executionStatus="ABORTED", executionStopDate="2026-12-27T00:00:00Z")
        return {"statusCode": 200, "body": json.dumps({"message": "Execution aborted"})}

    answers = []
    le.claims_and_roles = {"tokens": ["u1"]}
    with patch(f"{MOD}.dynamodb") as ddb, \
            patch(f"{MOD}.authorize_abort", return_value=(True, "")), \
            patch(f"{MOD}.abort_execution", side_effect=_abort), \
            patch(f"{MOD}.log_actions", MagicMock()):
        ddb.Table.return_value = table
        for _ in range(20):
            response = le.abort_group({}, "g1")
            assert response["statusCode"] == 200
            answers.append(response["body"])
            if not json.loads(response["body"])["message"].get("moreRemaining"):
                break
    return answers


@pytest.mark.unit
class TestARepeatedGroupAbortStaysBounded:

    def test_a_later_answer_lists_none_of_the_members_an_earlier_call_aborted(self):
        answers = _run_until_done(FakeGroupTable(_group()))
        assert len(answers) == 6  # 1,100 at 200 per call
        first = {r["executionId"] for r in json.loads(answers[0])["message"]["results"]}
        second = json.loads(answers[1])["message"]
        assert len(first) == 200
        assert first.isdisjoint({r["executionId"] for r in second["results"]})
        assert second["alreadyTerminalCount"] == 200
        assert second["abortedThisCall"] == 200

    def test_no_answer_outgrows_one_call_of_work_and_the_total_stays_linear(self):
        answers = _run_until_done(FakeGroupTable(_group()))
        sizes = [len(a) for a in answers]
        # Each answer holds at most the cap's rows; the old behaviour grew to every member by the last call.
        assert max(sizes) <= sizes[0] * 1.05
        per_row = sizes[0] / 200
        assert sum(sizes) < per_row * (GROUP_SIZE + 200)
        last = json.loads(answers[-1])["message"]
        assert last["alreadyTerminalCount"] == GROUP_SIZE - len(last["results"])
        assert "moreRemaining" not in last

    def test_the_query_leaves_finished_rows_out_and_counts_them(self):
        table = FakeGroupTable(_group())
        _run_until_done(table)
        assert table.calls
        assert all("FilterExpression" in call for call in table.calls)

    def test_a_cut_answer_counts_what_is_left(self):
        answers = _run_until_done(FakeGroupTable(_group()))
        first = json.loads(answers[0])["message"]
        assert first["moreRemaining"] is True
        assert first["remainingCount"] == GROUP_SIZE - 200

    def test_a_group_whose_members_all_finished_is_found_not_404(self):
        rows = [dict(r, executionStatus="SUCCEEDED", executionStopDate="x") for r in _group()[:3]]
        answers = _run_until_done(FakeGroupTable(rows))
        message = json.loads(answers[0])["message"]
        assert message["results"] == [] and message["alreadyTerminalCount"] == 3
