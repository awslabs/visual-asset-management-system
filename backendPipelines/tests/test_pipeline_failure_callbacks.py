# SPDX-License-Identifier: Apache-2.0
"""Step Functions limits the complete error name, including the pipeline prefix."""

import importlib
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import ClientError, ParamValidationError


@pytest.fixture(params=[
    ("conversion/coordinateTransform", "coord_transform_pipeline.utils.aws.sfn"),
    ("3dRecon/splatToolbox", "vams_utils.aws.sfn"),
    ("preview/3dThumbnail", "preview_pipeline.utils.pipeline.sfn"),
])
def callback(request, monkeypatch):
    pipeline, module = request.param
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / pipeline / "container"))
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    # Other containers also ship top-level packages such as vams_utils.
    package = module.split(".", 1)[0]
    with patch.dict(sys.modules), patch("boto3.client"):
        for name in list(sys.modules):
            if name == package or name.startswith(package + "."):
                del sys.modules[name]
        sfn = importlib.import_module(module)
    monkeypatch.setattr(sfn, "task_token", "test-task")
    monkeypatch.setattr(sfn, "client", Mock())
    return sfn


@pytest.mark.parametrize("length", [0, 238, 239, 10000])
def test_error_includes_prefix_within_limit(callback, length, caplog):
    message = "é" * length
    callback.send_task_failure(message)
    send = callback.client.send_task_failure
    send.assert_called_once()
    payload = send.call_args.kwargs
    assert payload["error"] == ("Pipeline Failure: " + message)[:256]
    assert len(payload["cause"]) <= 32768
    assert message in caplog.text


def test_rejected_callback_retries_only_once(callback):
    send = callback.client.send_task_failure
    rejected = ClientError({"Error": {"Code": "ValidationException"}}, "SendTaskFailure")
    send.side_effect = [rejected, ParamValidationError(report="still rejected")]
    with pytest.raises(ParamValidationError):
        callback.send_task_failure("bad input")
    assert send.call_count == 2
    fallback = send.call_args.kwargs
    assert fallback["taskToken"] == "test-task"
    assert fallback["error"] == "PipelineFailure"
    assert len(fallback["cause"]) <= 32768


def test_expired_task_is_not_retried(callback):
    send = callback.client.send_task_failure
    send.side_effect = ClientError({"Error": {"Code": "TaskTimedOut"}}, "SendTaskFailure")
    with pytest.raises(ClientError):
        callback.send_task_failure("bad input")
    send.assert_called_once()


def test_local_validation_failure_can_recover(callback):
    send = callback.client.send_task_failure
    send.side_effect = [ParamValidationError(report="invalid payload"), {}]
    callback.send_task_failure("bad input")
    assert send.call_count == 2
    assert send.call_args.kwargs["error"] == "PipelineFailure"
