#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0
"""The nested-invoke failure channel of the Miris upload pipeline, in both directions.

A RequestResponse invoke of a function that raised still returns StatusCode 200; the failure is in
FunctionError. vamsExecute reads it after both of its nested invokes (the gate and openPipeline), and
openPipeline's abort lets a failing send_task_failure propagate so that FunctionError is set. Without
either half a failed launch is read as success, nothing reports the workflow's callback token, and
the task waits out its whole taskTimeout (backendPipelines/CLAUDE.md, "Reporting Failure on a
Task-Token Pipeline")."""
import json
import os
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit

os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

TOKEN = "tok-1"
FP = "f" * 64


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setenv("OPEN_PIPELINE_FUNCTION_NAME", "open-fn")
    monkeypatch.setenv("MIRIS_UPLOAD_GATE_FUNCTION_NAME", "gate-fn")
    monkeypatch.setenv("ASSET_STORAGE_TABLE_NAME", "asset-table")
    import importlib
    import vamsExecuteMirisUpload
    return importlib.reload(vamsExecuteMirisUpload)


@pytest.fixture
def open_pipeline(monkeypatch):
    monkeypatch.setenv("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123456789012:stateMachine:x")
    monkeypatch.setenv("ALLOWED_INPUT_FILEEXTENSIONS", ".usd")
    monkeypatch.setenv("ORCHESTRATION_BUS_NAME", "")
    import importlib
    import openPipeline
    return importlib.reload(openPipeline)


def _resolved():
    return {
        "assetId": "a1",
        "databaseId": "db1",
        "inputS3AssetFilePath": "s3://b/vams/data/a1/model.usd",
        "outputS3AssetFilesPath": "s3://b/vams/data/a1/",
        "outputS3AssetPreviewPath": "",
        "outputS3AssetMetadataPath": "",
        "inputOutputS3AssetAuxiliaryFilesPath":
            "s3://vams-aux-bucket/pipelines/miris-upload/exec-aaaa1111/",
        "inputMetadataS3Location": "",
        "inputConfigurationS3Location": "s3://b/cfg.json",
        "orchestrationEventPrefix": "",
        "inputFiles": [{"assetId": "a1", "bucket": "b", "assetRootS3Key": "vams/data/a1"}],
        "manifestUsed": True,
        "inputVersionId": "",
    }


def _asset_table():
    table = MagicMock()
    table.get_item.return_value = {"Item": {"assetName": "Pump", "isDistributable": True}}
    table.query.return_value = {"Items": []}
    return table


def _raised(function_error="Unhandled"):
    """The invoke result of a function that raised: StatusCode 200, the error in FunctionError, and
    Lambda's error document as the payload."""
    return {"StatusCode": 200, "FunctionError": function_error, "Payload": MagicMock(read=lambda: json.dumps(
        {"errorMessage": "boom", "errorType": "ClientError"}).encode())}


def _gate_proceeds():
    return {"StatusCode": 200, "Payload": MagicMock(read=lambda: json.dumps(
        {"gate": "proceed", "claimFingerprint": FP}).encode())}


def _run(handler, invokes):
    """Run vamsExecute with the nested invokes answering `invokes` in order.

    Returns (response, sfn mock, invoke mock, release_claim mock)."""
    s3 = MagicMock()
    s3.get_object.side_effect = Exception("NoSuchKey")
    with patch.object(handler.manifestHelper, "resolve_pipeline_inputs", return_value=_resolved()), \
         patch.object(handler, "_asset_table", return_value=_asset_table()), \
         patch.object(handler, "s3_client", s3), \
         patch.object(handler, "sfn_client") as sfn, \
         patch.object(handler.mirisClaim, "release_claim") as release, \
         patch.object(handler, "lambda_client") as lc:
        lc.invoke.side_effect = invokes
        response = handler.lambda_handler({"body": json.dumps(
            {"TaskToken": TOKEN, "executingUserName": "SYSTEM_USER"})}, None)
    return response, sfn, lc.invoke, release


class TestOpenPipelineFunctionError:
    @pytest.mark.parametrize("function_error", ["Unhandled", "Handled"])
    def test_a_raised_open_pipeline_fails_the_task_and_releases_the_claim(self, handler, function_error):
        response, sfn, invoke, release = _run(
            handler, [_gate_proceeds(), _raised(function_error)])
        assert invoke.call_count == 2
        assert response["statusCode"] == 500
        sfn.send_task_failure.assert_called_once()
        assert sfn.send_task_failure.call_args.kwargs["taskToken"] == TOKEN
        assert function_error in sfn.send_task_failure.call_args.kwargs["cause"]
        # The pipeline never started, so the gate's claim must not skip the next trigger.
        release.assert_called_once()
        assert FP in release.call_args.args

    def test_a_clean_invoke_still_succeeds(self, handler):
        # Control: the check must not turn every launch into a failure.
        response, sfn, invoke, release = _run(handler, [_gate_proceeds(), {"StatusCode": 200}])
        assert invoke.call_count == 2
        assert response["statusCode"] == 200
        sfn.send_task_failure.assert_not_called()
        release.assert_not_called()


class TestGateFunctionError:
    def test_a_raised_gate_fails_the_task_and_never_starts_the_pipeline(self, handler):
        # Read as a proceed, the error payload would run the upload without its dedup claim.
        # A second answer is queued so a run that ignored the error would reach openPipeline.
        response, sfn, invoke, release = _run(handler, [_raised(), {"StatusCode": 200}])
        assert invoke.call_count == 1
        assert invoke.call_args.kwargs["FunctionName"] == "gate-fn"
        assert response["statusCode"] == 500
        sfn.send_task_failure.assert_called_once()
        assert sfn.send_task_failure.call_args.kwargs["taskToken"] == TOKEN
        # No claim was taken by this run, so none is released.
        release.assert_not_called()


class TestOpenPipelineAbortPropagates:
    """openPipeline's abort does not wrap send_task_failure: the raise is what sets FunctionError on
    vamsExecute's invoke, so vamsExecute can report the token under its own role."""

    def test_the_abort_propagates_a_failed_send(self, open_pipeline):
        sfn = MagicMock()
        sfn.send_task_failure.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "SendTaskFailure")
        with patch.object(open_pipeline, "sfn", sfn), \
             patch.object(open_pipeline.mirisClaim, "release_claim"):
            with pytest.raises(ClientError):
                open_pipeline._abort_external_workflow("Pipeline cannot process file", TOKEN)
        sfn.send_task_failure.assert_called_once()

    def test_a_rejected_input_raises_out_of_the_handler(self, open_pipeline):
        sfn = MagicMock()
        sfn.send_task_failure.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "SendTaskFailure")
        event = {
            "inputS3AssetFilePath": "s3://b/vams/data/a1/model.obj",
            "inputOutputS3AssetAuxiliaryFilesPath": "s3://aux/t/",
            "sfnExternalTaskToken": TOKEN,
        }
        with patch.object(open_pipeline, "sfn", sfn), \
             patch.object(open_pipeline.mirisClaim, "release_claim"):
            with pytest.raises(ClientError):
                open_pipeline.lambda_handler(event, MagicMock())
        sfn.send_task_failure.assert_called_once()

    def test_without_a_token_the_abort_calls_nothing(self, open_pipeline):
        sfn = MagicMock()
        with patch.object(open_pipeline, "sfn", sfn), \
             patch.object(open_pipeline.mirisClaim, "release_claim"):
            open_pipeline._abort_external_workflow("x", "")
        sfn.send_task_failure.assert_not_called()
