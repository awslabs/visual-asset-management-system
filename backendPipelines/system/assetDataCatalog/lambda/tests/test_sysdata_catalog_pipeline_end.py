#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""pipelineEnd of the catalog pipeline: a caught error fails the task token; every other end, a recorded failure
included, succeeds it."""

import re
import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit


def make():
    m = load_handler("pipelineEnd")
    m.sfn = MagicMock()
    return m


def test_a_caught_error_sends_task_failure():
    m = make()
    m.lambda_handler({"externalSfnTaskToken": "tok", "error": {"Error": "States.TaskFailed",
                                                                "Cause": "x" * 5000}}, None)
    m.sfn.send_task_failure.assert_called_once_with(
        taskToken="tok", error="Pipeline Failure: States.TaskFailed",
        cause="See AWS cloudwatch logs for error cause.")
    m.sfn.send_task_success.assert_not_called()


def test_a_recorded_failure_sends_task_success():
    m = make()
    m.lambda_handler({"externalSfnTaskToken": "tok",
                      "outcome": {"status": "failed", "error": "DataCatalogFolderConflict",
                                  "cause": "The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json."}},
                     None)
    m.sfn.send_task_success.assert_called_once()
    m.sfn.send_task_failure.assert_not_called()


def test_success_sends_task_success():
    m = make()
    m.lambda_handler({"externalSfnTaskToken": "tok", "outcome": {"status": "committed"}}, None)
    m.sfn.send_task_success.assert_called_once_with(taskToken="tok",
                                                    output=json.dumps({"status": "Pipeline Success"}))
    m.sfn.send_task_failure.assert_not_called()


def test_a_token_the_workflow_already_ended_is_not_an_error():
    for code in ("TaskDoesNotExist", "InvalidToken", "TaskTimedOut"):
        m = make()
        m.sfn.send_task_success.side_effect = ClientError({"Error": {"Code": code, "Message": "x"}}, "x")
        m.lambda_handler({"externalSfnTaskToken": "tok", "outcome": {"status": "committed"}}, None)


def test_any_other_report_failure_is_raised_so_the_state_fails():
    m = make()
    m.sfn.send_task_success.side_effect = ClientError({"Error": {"Code": "ThrottlingException",
                                                                  "Message": "x"}}, "x")
    with pytest.raises(ClientError):
        m.lambda_handler({"externalSfnTaskToken": "tok", "outcome": {"status": "committed"}}, None)


def test_a_state_without_a_token_reports_nothing():
    m = make()
    m.lambda_handler({"outcome": {"status": "committed"}}, None)
    m.sfn.send_task_success.assert_not_called()
    m.sfn.send_task_failure.assert_not_called()


def test_the_token_is_never_logged():
    m = make()
    m.logger = MagicMock()
    m.lambda_handler({"externalSfnTaskToken": "tok-secret", "error": {"Error": "E", "Cause": "c"}}, None)
    m.lambda_handler({"externalSfnTaskToken": "tok-secret", "outcome": {"status": "committed"}}, None)
    assert "tok-secret" not in " ".join(str(c) for c in m.logger.method_calls)


def test_a_caught_error_releases_the_claims_before_the_token():
    m = load_handler("pipelineEnd", {"ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"})
    order = []
    m.sfn = MagicMock()
    m.sfn.send_task_failure.side_effect = lambda **k: order.append("token")
    m.catalogClaims = MagicMock()
    m.catalogClaims.release_run_claims.side_effect = lambda *a: order.append(("release",) + a[1:]) or 2
    m.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1",
                      "workflowExecutionId": "exec-1", "error": {"Error": "E", "Cause": "c"}}, None)
    assert order == [("release", "db1", "a1", "exec-1"), "token"]


def test_a_failed_release_still_reports_the_token():
    m = load_handler("pipelineEnd", {"ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"})
    m.sfn = MagicMock()
    m.catalogClaims = MagicMock()
    m.catalogClaims.release_run_claims.side_effect = ClientError({"Error": {"Code": "ProvisionedThroughputExceeded",
                                                                           "Message": "x"}}, "Query")
    m.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1",
                      "workflowExecutionId": "exec-1", "error": {"Error": "E", "Cause": "c"}}, None)
    m.sfn.send_task_failure.assert_called_once()


def test_a_recorded_outcome_releases_nothing():
    m = load_handler("pipelineEnd", {"ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"})
    m.sfn = MagicMock()
    m.catalogClaims = MagicMock()
    m.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1",
                      "workflowExecutionId": "exec-1", "outcome": {"status": "failed", "error": "x"}}, None)
    m.catalogClaims.release_run_claims.assert_not_called()
    m.sfn.send_task_success.assert_called_once()


def _end_with_state_table():
    m = load_handler("pipelineEnd", {"ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"})
    m.sfn = MagicMock()
    m.catalogClaims = MagicMock()
    m.catalogState = MagicMock()
    return m


ERROR_STATE = {"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1", "workflowExecutionId": "exec-1",
               "error": {"Error": "States.TaskFailed", "Cause": "x"}}


def test_a_caught_error_records_the_generic_failure_code_and_ends_the_run():
    # The record stayed `enabling` with no failureReason, so the status route showed `building` for good.
    m = _end_with_state_table()
    m.lambda_handler(dict(ERROR_STATE), None)
    args, kwargs = m.catalogState.set_failure_reason.call_args
    assert args == (m.state_table, "db1", "a1", "DataCatalogRunFailed") and kwargs["keep_existing"] is True
    # The time of the failure, which asset sync's cool-down reads (UTC ISO 8601 with a Z).
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", kwargs["failed_at"])
    m.catalogState.stamp_open_run_ended.assert_called_once_with(m.state_table, "db1", "a1", "exec-1")
    m.sfn.send_task_failure.assert_called_once()


def test_a_failure_to_record_the_code_still_reports_the_token():
    m = _end_with_state_table()
    m.catalogState.set_failure_reason.side_effect = ClientError({"Error": {"Code": "Throttling", "Message": "x"}},
                                                                "UpdateItem")
    m.lambda_handler(dict(ERROR_STATE), None)
    m.sfn.send_task_failure.assert_called_once()
    m.catalogState.stamp_open_run_ended.assert_called_once()


def test_no_error_records_no_failure_code():
    m = _end_with_state_table()
    m.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1",
                      "outcome": {"status": "failed", "error": "DataCatalogFolderConflict"}}, None)
    m.catalogState.set_failure_reason.assert_not_called()


def test_the_generic_code_is_a_catalog_code():
    assert load_handler("pipelineEnd").ERROR_CATALOG_RUN_FAILED in load_handler("executionStatus").CATALOG_ERROR_CODES


RUN_STATE = dict(ERROR_STATE, run={"runId": "run-9", "executionId": "exec-1"})


def test_a_caught_error_removes_the_pending_markers_of_its_run():
    # The marker stayed, so the status route said building and the next enable event believed a run was on its way.
    m = _end_with_state_table()
    m.lambda_handler(dict(RUN_STATE), None)
    m.catalogState.clear_pending_whole_asset_run.assert_called_once_with(m.state_table, "db1", "a1", "run-9")


def test_a_recorded_failure_removes_the_pending_markers_of_its_run():
    m = _end_with_state_table()
    m.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1",
                      "run": {"runId": "run-9"}, "outcome": {"status": "failed", "error": "DataCatalogFolderConflict"}},
                     None)
    m.catalogState.clear_pending_whole_asset_run.assert_called_once_with(m.state_table, "db1", "a1", "run-9")


def test_a_run_that_did_not_fail_keeps_its_pending_markers():
    m = _end_with_state_table()
    m.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1", "run": {"runId": "run-9"},
                      "outcome": {"status": "committed"}}, None)
    m.catalogState.clear_pending_whole_asset_run.assert_not_called()


def test_the_run_id_can_come_from_the_system_execution_context():
    m = _end_with_state_table()
    m.lambda_handler(dict(ERROR_STATE, systemExecutionContext={"runId": "run-7"}), None)
    m.catalogState.clear_pending_whole_asset_run.assert_called_once_with(m.state_table, "db1", "a1", "run-7")


def test_a_failure_to_clear_the_pending_markers_still_reports_the_token():
    m = _end_with_state_table()
    m.catalogState.clear_pending_whole_asset_run.side_effect = ClientError(
        {"Error": {"Code": "Throttling", "Message": "x"}}, "UpdateItem")
    m.lambda_handler(dict(RUN_STATE), None)
    m.sfn.send_task_failure.assert_called_once()
    m.catalogState.stamp_open_run_ended.assert_called_once()


DENIED_CAUSE = json.dumps({
    "errorMessage": "An error occurred (AccessDenied) when calling the PutObject operation: User: arn:aws:sts::"
                    "123456789012:assumed-role/r/s is not authorized to perform: s3:PutObject on resource: "
                    "\"arn:aws:s3:::bucket-x/asset/.vams-catalog/schema.json\" because no identity-based policy "
                    "allows the s3:PutObject action",
    "errorType": "ClientError"})


def test_a_denied_catalog_write_records_an_operator_hint_without_the_error_text():
    m = _end_with_state_table()
    m.lambda_handler(dict(ERROR_STATE, error={"Error": "ClientError", "Cause": DENIED_CAUSE}), None)
    detail = m.catalogState.set_failure_reason.call_args.kwargs["detail"]
    assert detail == m.S3_WRITE_DENIED_DETAIL
    assert "bucketPolicy" in detail and "regenerated bucket policy" in detail
    # Nothing of the error text (account, role, bucket, key) reaches the stored detail.
    for fragment in ("123456789012", "bucket-x", "assumed-role", "schema.json"):
        assert fragment not in detail


@pytest.mark.parametrize("cause", [
    "x",
    json.dumps({"errorMessage": "An error occurred (AccessDenied) when calling the GetObject operation: no",
                "errorType": "ClientError"}),
    json.dumps({"errorMessage": "An error occurred (SlowDown) when calling the PutObject operation: busy"}),
    None,
])
def test_any_other_cause_records_no_detail(cause):
    m = _end_with_state_table()
    m.lambda_handler(dict(ERROR_STATE, error={"Error": "States.TaskFailed", "Cause": cause}), None)
    assert m.catalogState.set_failure_reason.call_args.kwargs["detail"] is None
