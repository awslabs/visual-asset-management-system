#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``pipelineEnd`` reports the reason the container left for a run its input file failed (#3178), and the
AWS Batch reason when there is none. Reuses the fixtures of ``test_cosmos3_bucket_regions`` and
``test_manifest_refactor``."""

import importlib.util
import io
import json
import os
import sys
from unittest.mock import MagicMock

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_cosmos3_bucket_regions as regions  # noqa: E402
import test_manifest_refactor as refactor  # noqa: E402

FOLDER = "s3://aux-bucket/tmp/E1/"
MESSAGE = "The .png input image could not be read: the file is damaged or is not a valid .png file."
BATCH_ERROR = {"Error": "States.TaskFailed", "Cause": json.dumps(
    {"JobId": "j-1", "StatusReason": "Essential container in task exited", "Container": {"ExitCode": 1}})}
BATCH_CAUSE = ("The Cosmos 3 job failed: Essential container in task exited (exit code 1). "
               "See the execution logs for job j-1.")


def _cause(monkeypatch, stored, **event):
    """The cause sent for a failed run whose failure document is `stored` (bytes, or an exception), and
    the S3 client it was read with."""
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    spec = importlib.util.spec_from_file_location(
        "cosmos3_pipeline_end_input_failure", os.path.join(_LAMBDA_DIR, "pipelineEnd.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    s3 = MagicMock()
    if isinstance(stored, Exception):
        s3.get_object.side_effect = stored
    else:
        s3.get_object.return_value = {"Body": io.BytesIO(stored)}
    module.sfn = MagicMock()
    monkeypatch.setattr(module.boto3, "client", lambda *a, **k: s3)
    module.lambda_handler({"externalSfnTaskToken": "tok", "jobName": "job-1", "error": BATCH_ERROR,
                           "inputOutputS3AssetAuxiliaryFilesPath": FOLDER, **event}, None)
    return module.sfn.send_task_failure.call_args.kwargs["cause"], s3


def _document(**fields):
    return json.dumps({"failed": True, "message": MESSAGE, **fields}).encode()


@pytest.mark.unit
class TestTheReportedCause:
    def test_the_containers_reason(self, monkeypatch):
        cause, s3 = _cause(monkeypatch, _document())
        assert cause == MESSAGE
        s3.get_object.assert_called_once_with(Bucket="aux-bucket", Key="tmp/E1/job-1-failure.json")

    @pytest.mark.parametrize("stored", [
        RuntimeError("NoSuchKey"), b"not json", b"[]", _document(failed=False), _document(message=""),
        _document(message=7),
    ])
    def test_the_batch_reason_without_a_usable_document(self, monkeypatch, stored):
        assert _cause(monkeypatch, stored)[0] == BATCH_CAUSE

    @pytest.mark.parametrize("event", [{"inputOutputS3AssetAuxiliaryFilesPath": ""}, {"jobName": ""}])
    def test_a_run_without_the_folder_or_job_name_reads_nothing(self, monkeypatch, event):
        cause, s3 = _cause(monkeypatch, _document(), **event)
        assert cause == BATCH_CAUSE
        s3.get_object.assert_not_called()

    def test_the_reason_is_bounded_and_holds_no_arn(self, monkeypatch):
        cause, _ = _cause(monkeypatch, _document(message="arn:aws:s3:::bucket/key " + "x" * 1000))
        assert cause == "x" * 256


@pytest.mark.unit
def test_construct_pipeline_hands_pipeline_end_the_folder_and_job_name_the_container_uses():
    event = regions.TestConstructPipelineMapsBucketsToRegions()._event(inputOutputS3AssetAuxiliaryFilesPath=FOLDER)
    state = refactor.TestConstructPipeline()._load().lambda_handler(event, MagicMock())
    definition = json.loads(state["definition"][2])
    assert state["inputOutputS3AssetAuxiliaryFilesPath"] == definition["inputOutputS3AssetAuxiliaryFilesPath"] == FOLDER
    assert state["jobName"] == definition["jobName"] != ""
