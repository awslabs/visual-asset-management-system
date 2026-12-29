# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog launcher: one executeWorkflowV2 cross-call per launch message, and what each answer does
to the message (launched, deferred, dropped, rejected, waited, dead-lettered, retried)."""

import importlib
import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl
from common import bucketRegistrations
from common.workflows import executionLocks as el

pytestmark = pytest.mark.unit

MODULE = "backend.backend.handlers.addon.assetDataCatalog.catalogLauncher"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/launch-queue"
DLQ_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/launch-dlq"
ENVIRONMENT = {
    "EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME": "vams-execute-fn",
    "LAUNCHER_WORKFLOW_ID": "system-asset-data-catalog",
    "LAUNCHER_WORKFLOW_DATABASE_ID": "GLOBAL",
    "LAUNCHER_PIPELINE_ID": "system-asset-data-catalog",
    "LAUNCHER_TEMPLATE_ID": "system-asset-data-catalog-default",
    "LAUNCHER_CONFLICT_POLICY_FILE_VERSION": "drop",
    "LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET": "defer",
    "LAUNCHER_REQUIRED_ASSET_CAPABILITIES": "dataCatalogued",
    "LAUNCHER_SLOT_COUNT": "5",
    "LAUNCHER_QUEUE_URL": QUEUE_URL,
    "LAUNCHER_DLQ_URL": DLQ_URL,
}
BODY = {"schemaVersion": 1, "databaseId": "db1", "assetId": "ast1", "relativeFileKey": "/bag/run1.mcap",
        "versionId": "v1", "runId": "run1", "chunk": 0, "deferCount": 0, "slotWaits": 0, "reason": "upload"}


def _load(monkeypatch, **overrides):
    for name, value in {**ENVIRONMENT, **overrides}.items():
        monkeypatch.setenv(name, value)
    sys.modules.pop(MODULE, None)
    with patch("boto3.client", side_effect=lambda *a, **k: MagicMock()), \
            patch("boto3.resource", return_value=MagicMock()):
        module = importlib.import_module(MODULE)
    module.lambda_client = MagicMock()
    module.sqs_client = MagicMock()
    module.log_action = MagicMock()
    module.current_audit_context = lambda: SimpleNamespace(event={"Records": []})
    if module.asset_table is not None:
        module.asset_table = MagicMock()
        module.asset_table.get_item.return_value = {
            "Item": {"databaseId": "db1", "assetId": "ast1", "assetCapabilities": ["dataCatalogued"]}}
    # No catalog-state record and no slot row held: the gate and the slot read let every launch through.
    module.state_table = MagicMock()
    module.state_table.get_item.return_value = {}
    module.dynamodb = MagicMock()
    module.dynamodb.batch_get_item.return_value = {"Responses": {module.locks_table_name: []}}
    return module


@pytest.fixture
def launcher(monkeypatch):
    module = _load(monkeypatch)
    module.lambda_client.invoke.return_value = _answer(200)
    return module


def _answer(status, body=None, function_error=None):
    payload = {"statusCode": status}
    if body is not None:
        payload["body"] = json.dumps(body)
    response = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(payload).encode("utf-8"))}
    if function_error:
        response["FunctionError"] = function_error
    return response


def _record(message_id="m1", body=None):
    return {"messageId": message_id, "eventSource": "aws:sqs",
            "body": body if isinstance(body, str) else json.dumps(BODY if body is None else body)}


def _failures(response):
    assert "batchItemFailures" in response
    return [item["itemIdentifier"] for item in response["batchItemFailures"]]


def _result(launcher):
    return launcher.log_action.call_args.kwargs["details"]["result"]


def _sent(launcher):
    return [c.kwargs for c in launcher.sqs_client.send_message.call_args_list]


def _run(launcher, record):
    return launcher.lambda_handler({"Records": [record]}, MagicMock())


class TestLaunch:
    def test_a_200_is_launched(self, launcher):
        response = _run(launcher, _record())
        assert _failures(response) == []
        launcher.lambda_client.invoke.assert_called_once()
        kwargs = launcher.lambda_client.invoke.call_args.kwargs
        assert kwargs["InvocationType"] == "RequestResponse"
        assert kwargs["FunctionName"] == "vams-execute-fn"
        event = json.loads(kwargs["Payload"])
        assert event["systemExecution"]["triggerType"] == "System-AssetDataCatalog"
        # The launcher read every slot as free and names them as the candidates.
        assert event["systemExecution"]["concurrencySlots"] == {"count": 5, "candidates": [0, 1, 2, 3, 4]}
        assert _sent(launcher) == []
        assert launcher.log_action.call_args.args[1] == "assetDataCatalogLaunch"
        assert _result(launcher) == "launched"
        assert launcher.log_action.call_args.kwargs["outcome"] == "success"

    def test_the_invoke_client_delivers_exactly_one_attempt(self, launcher):
        assert launcher.invoke_config.retries == {"total_max_attempts": 1}
        assert launcher.invoke_config.read_timeout == 900

    def test_ids_come_from_the_environment_never_the_message(self, launcher):
        _run(launcher, _record())
        event = json.loads(launcher.lambda_client.invoke.call_args.kwargs["Payload"])
        assert event["pathParameters"] == {"workflowDatabaseId": "GLOBAL", "workflowId": "system-asset-data-catalog"}

    def test_a_message_that_names_an_id_is_refused_not_obeyed(self, launcher):
        body = json.dumps(dict(BODY, workflowId="evil", pipelineId="evil", templateId="evil"))
        response = _run(launcher, _record(body=body))
        assert _failures(response) == []
        launcher.lambda_client.invoke.assert_not_called()
        assert _sent(launcher)[0]["MessageAttributes"]["reason"]["StringValue"] == "invalidMessage"

    def test_a_real_validation_refusal_is_rejected_not_retried(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(
            400, {"message": {"executionValidationErrors": [{"field": "x"}]}})
        response = _run(launcher, _record())
        assert _failures(response) == [] and _sent(launcher) == []
        assert _result(launcher) == "rejected"

    def test_a_records_less_event_is_not_a_batch(self, launcher):
        response = launcher.lambda_handler({}, MagicMock())
        assert response["statusCode"] == 200 and "batchItemFailures" not in response


class TestConflict:
    CONFLICT = {"code": "EXECUTION_LOCK_CONFLICT", "message": el.LOCK_CONFLICT_MESSAGE}

    def test_a_whole_asset_conflict_is_deferred(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(400, self.CONFLICT)
        response = _run(launcher, _record(body=dict(BODY, relativeFileKey="/", versionId="")))
        assert _failures(response) == []
        sent = _sent(launcher)
        assert len(sent) == 1
        assert sent[0]["QueueUrl"] == QUEUE_URL and 15 <= sent[0]["DelaySeconds"] <= 30   # jittered 30 s
        assert json.loads(sent[0]["MessageBody"])["deferCount"] == 1
        assert _result(launcher) == "deferred"

    def test_the_defer_limit_goes_to_the_dlq(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(400, self.CONFLICT)
        response = _run(launcher, _record(body=dict(BODY, relativeFileKey="/", versionId="", deferCount=cl.MAX_DEFERS)))
        assert _failures(response) == []
        sent = _sent(launcher)
        assert sent == [{"QueueUrl": DLQ_URL, "MessageBody": sent[0]["MessageBody"],
                         "MessageAttributes": {"reason": {"DataType": "String", "StringValue": "deferLimit"}}}]
        assert _result(launcher) == "deadLettered"
        assert launcher.log_action.call_args.kwargs["outcome"] == "failed"
        assert launcher.log_action.call_args.kwargs["reason"] == "internal"

    def test_a_file_version_conflict_is_dropped(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(400, self.CONFLICT)
        response = _run(launcher, _record())
        assert _failures(response) == [] and _sent(launcher) == []
        assert _result(launcher) == "dropped"

    def test_a_policy_follows_the_environment(self, monkeypatch):
        module = _load(monkeypatch, LAUNCHER_CONFLICT_POLICY_FILE_VERSION="defer",
                       LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET="drop")
        module.lambda_client.invoke.return_value = _answer(400, self.CONFLICT)
        _run(module, _record())
        assert len(_sent(module)) == 1 and _result(module) == "deferred"
        module.sqs_client.send_message.reset_mock()
        module.lambda_client.invoke.return_value = _answer(400, self.CONFLICT)
        _run(module, _record(body=dict(BODY, relativeFileKey="/", versionId="")))
        assert _sent(module) == [] and _result(module) == "dropped"

    def test_an_unknown_policy_fails_the_load(self, monkeypatch):
        with pytest.raises(ValueError):
            _load(monkeypatch, LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET="always")


class TestRejected:
    def test_a_400_before_any_run_is_dropped(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(400, {"message": "Workflow is disabled and cannot be executed."})
        response = _run(launcher, _record())
        assert _failures(response) == [] and _sent(launcher) == []
        assert _result(launcher) == "rejected"

    def test_a_disconnected_bucket_is_dropped_and_never_queued(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(
            409, {"message": bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE})
        response = _run(launcher, _record())
        assert _failures(response) == [] and _sent(launcher) == []
        assert _result(launcher) == "rejected"
        assert launcher.log_action.call_args.kwargs["outcome"] == "success"


class TestSlotWait:
    BUSY = {"message": el.SYSTEM_SLOTS_BUSY_MESSAGE}

    def test_a_busy_answer_is_sent_again_and_the_original_deleted(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(429, self.BUSY)
        response = _run(launcher, _record())
        assert _failures(response) == []
        sent = _sent(launcher)
        assert len(sent) == 1 and sent[0]["QueueUrl"] == QUEUE_URL and 15 <= sent[0]["DelaySeconds"] <= 30
        assert json.loads(sent[0]["MessageBody"])["slotWaits"] == 1
        assert _result(launcher) == "waited"

    def test_past_the_wait_limit_it_goes_to_the_dlq_with_a_reason(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(429, self.BUSY)
        response = _run(launcher, _record(body=dict(BODY, slotWaits=cl.MAX_SLOT_WAITS)))
        assert _failures(response) == []
        assert [(m["QueueUrl"], m["MessageAttributes"]["reason"]["StringValue"]) for m in _sent(launcher)] == [
            (DLQ_URL, "slotWaitLimit")]
        assert _result(launcher) == "deadLettered"

    def test_the_send_again_failing_is_a_batch_item_failure(self, launcher):
        launcher.lambda_client.invoke.return_value = _answer(429, self.BUSY)
        launcher.sqs_client.send_message.side_effect = ClientError(
            {"Error": {"Code": "ServiceUnavailable", "Message": "x"}}, "SendMessage")
        assert _failures(_run(launcher, _record())) == ["m1"]


class TestRetry:
    @pytest.mark.parametrize("answer", [
        lambda: _answer(200, None, function_error="Unhandled"),
        lambda: _answer(500, {"message": "boom"}),
        lambda: _answer(409, {"message": "stale"}),
        lambda: _answer(403, {"message": "no"}),
        lambda: _answer(404, {"message": "no"}),
        lambda: _answer(400, {"message": "Some other text"}),
    ])
    def test_these_answers_are_batch_item_failures(self, launcher, answer):
        launcher.lambda_client.invoke.return_value = answer()
        response = _run(launcher, _record())
        assert _failures(response) == ["m1"] and _sent(launcher) == []
        assert launcher.log_action.call_args.kwargs["outcome"] == "failed"
        assert _result(launcher) == "retried"

    def test_a_throttled_invoke_is_a_batch_item_failure(self, launcher):
        launcher.lambda_client.invoke.side_effect = ClientError(
            {"Error": {"Code": "TooManyRequestsException", "Message": "x"}}, "Invoke")
        assert _failures(_run(launcher, _record())) == ["m1"]

    def test_a_recursion_refusal_is_dead_lettered_at_once_for_the_sweep(self, launcher):
        launcher.lambda_client.invoke.side_effect = ClientError(
            {"Error": {"Code": "RecursiveInvocationException", "Message": "x"}}, "Invoke")
        with patch.object(launcher, "_release") as release:
            assert _failures(_run(launcher, _record())) == []
        sent = _sent(launcher)
        assert [s["QueueUrl"] for s in sent] == [DLQ_URL]
        assert sent[0]["MessageAttributes"]["reason"]["StringValue"] == "recursionRefused"
        assert release.called  # the marker is released and the asset marked for the sweep's coverage diff
        assert _result(launcher) == "deadLettered"


class TestInvalidMessages:
    @pytest.mark.parametrize("body", ["not json", json.dumps({"schemaVersion": 2}),
                                      json.dumps(dict(BODY, reason="other"))])
    def test_goes_to_the_dlq_without_an_invoke(self, launcher, body):
        response = _run(launcher, _record(body=body))
        assert _failures(response) == []
        launcher.lambda_client.invoke.assert_not_called()
        sent = _sent(launcher)
        assert sent == [{"QueueUrl": DLQ_URL, "MessageBody": body,
                         "MessageAttributes": {"reason": {"DataType": "String", "StringValue": "invalidMessage"}}}]

    def test_a_failing_dlq_send_is_a_batch_item_failure(self, launcher):
        launcher.sqs_client.send_message.side_effect = ClientError(
            {"Error": {"Code": "ServiceUnavailable", "Message": "x"}}, "SendMessage")
        assert _failures(_run(launcher, _record(body="not json"))) == ["m1"]


class TestCapabilityPredicate:
    def test_an_asset_without_the_capability_is_dropped(self, launcher):
        launcher.asset_table.get_item.return_value = {"Item": {"databaseId": "db1", "assetId": "ast1"}}
        assert _failures(_run(launcher, _record())) == []
        launcher.lambda_client.invoke.assert_not_called()
        assert _result(launcher) == "dropped"

    def test_an_archived_status_row_is_dropped(self, launcher):
        launcher.asset_table.get_item.return_value = {
            "Item": {"databaseId": "db1", "assetId": "ast1", "status": "archived",
                     "assetCapabilities": ["dataCatalogued"]}}
        assert _failures(_run(launcher, _record())) == []
        launcher.lambda_client.invoke.assert_not_called()

    def test_a_failed_row_read_is_redelivered_not_dropped(self, launcher):
        launcher.asset_table.get_item.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "GetItem")
        assert _failures(_run(launcher, _record())) == ["m1"]
        launcher.lambda_client.invoke.assert_not_called()

    def test_a_missing_row_is_dropped(self, launcher):
        launcher.asset_table.get_item.return_value = {}
        assert _failures(_run(launcher, _record())) == []
        launcher.lambda_client.invoke.assert_not_called()

    def test_the_row_is_read_by_the_live_key(self, launcher):
        _run(launcher, _record())
        launcher.asset_table.get_item.assert_called_once_with(
            Key={"databaseId": "db1", "assetId": "ast1"}, ConsistentRead=True)

    def test_a_launcher_with_no_required_capability_reads_no_table(self, monkeypatch):
        module = _load(monkeypatch, LAUNCHER_REQUIRED_ASSET_CAPABILITIES="")
        module.lambda_client.invoke.return_value = _answer(200)
        assert module.asset_table is None
        assert _failures(_run(module, _record())) == []
        module.lambda_client.invoke.assert_called_once()


class TestBatches:
    def test_each_record_is_decided_alone(self, launcher):
        launcher.lambda_client.invoke.side_effect = [_answer(200), _answer(500, {"message": "x"}), _answer(200)]
        response = launcher.lambda_handler(
            {"Records": [_record("m1"), _record("m2"), _record("m3")]}, MagicMock())
        assert _failures(response) == ["m2"]
        assert launcher.lambda_client.invoke.call_count == 3


@pytest.mark.parametrize("run_id", ["run1\n", "run1\n\n", "\n", "run 1", "", "r" * 65])
def test_a_run_id_with_a_trailing_newline_or_bad_text_is_refused(run_id):
    with pytest.raises(Exception):
        cl.CatalogLaunchMessageModel(**{**BODY, "runId": run_id})


@pytest.mark.parametrize("run_id", ["run1", "a-b_C9", "r" * 64])
def test_a_well_formed_run_id_is_accepted(run_id):
    assert cl.CatalogLaunchMessageModel(**{**BODY, "runId": run_id}).runId == run_id
