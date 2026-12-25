# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""D3: a group abort stops at its time budget and answers moreRemaining, instead of running past API Gateway's
29 second limit (a 504 although the abort completed)."""

import json
from unittest.mock import patch

import pytest

from backend.tests.handlers.workflows import test_executionService_wb53 as base

le = base.le
MOD = base.MOD


@pytest.mark.unit
def test_group_abort_stops_at_the_time_budget_and_reports_more_remaining():
    le.claims_and_roles = {"tokens": ["u1"]}
    members = [{"workflowExecutionId": f"e{i:03d}", "executionStatus": "RUNNING"} for i in range(30)]
    clock = {"now": 100.0}

    def _abort(_event, _execution_id):
        clock["now"] += 1.0
        return {"statusCode": 200}

    with patch(f"{MOD}._executions_in_group", return_value=members), \
         patch(f"{MOD}.authorize_abort", return_value=(True, "")), \
         patch(f"{MOD}.abort_execution", side_effect=_abort), \
         patch(f"{MOD}.GROUP_ABORT_TIME_BUDGET_SECONDS", 10.0), \
         patch(f"{MOD}.time.monotonic", side_effect=lambda: clock["now"]):
        resp = le.abort_group({}, "g1")
    assert resp["statusCode"] == 200
    message = json.loads(resp["body"])["message"]
    assert message["moreRemaining"] is True
    assert 0 < len(message["results"]) < 30
