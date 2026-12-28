#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""openPipeline refuses what it can before any GPU instance starts, and registers the run it starts."""

import datetime
import json
import os
from unittest.mock import MagicMock, patch

import pytest

import sceneflow_rules
from conftest import LAMBDA_DIR, PAIR_MEMBERS, FakeS3, load_handler, make_zip

pytestmark = pytest.mark.unit

INPUT_URI = "s3://asset-bkt/xasset/scans/cell-a/pair.zip"


def event(**extra):
    base = {
        "inputS3AssetFilePath": INPUT_URI,
        "inputVersionId": "ver-1",
        "inputForm": sceneflow_rules.INPUT_FORM_PAIR_BUNDLE,
        "options": dict(sceneflow_rules.DEFAULT_OPTIONS),
        "outputS3AssetFilesPath": "s3://run-bkt/out/files/",
        "outputS3AssetMetadataPath": "s3://run-bkt/out/metadata/",
        "outputS3AssetResultsPath": "s3://run-bkt/out/results/",
        "inputOutputS3AssetAuxiliaryFilesPath": "s3://aux-bkt/x/",
        "assetId": "xasset", "databaseId": "db1",
        "inputRelativePath": "/scans/cell-a/pair.zip",
        "sfnExternalTaskToken": "tok-1",
        "orchestrationEventPrefix": "vams.test.execution.E1.pipeline.P1",
    }
    base.update(extra)
    return base


def run(handler_event, archive=None):
    module, clients = load_handler("openPipeline.py")
    sfn = clients["stepfunctions"]
    sfn.start_execution.return_value = {"executionArn": "arn:aws:states:us-east-1:123456789012:execution:x:y",
                                        "startDate": datetime.datetime(2026, 1, 1)}
    s3 = FakeS3({"xasset/scans/cell-a/pair.zip": archive if archive is not None else make_zip(PAIR_MEMBERS)})
    with patch.object(module.manifestHelper, "s3_client_for_region", lambda region="": s3):
        response = module.lambda_handler(handler_event, MagicMock())
    return response, clients, s3


def test_a_valid_bundle_starts_the_state_machine_with_every_field():
    response, clients, s3 = run(event())
    assert response["statusCode"] == 200
    sfn_input = json.loads(clients["stepfunctions"].start_execution.call_args.kwargs["input"])
    for field in ("inputForm", "options", "outputS3AssetResultsPath", "inputVersionId", "inputRelativePath",
                  "assetId", "externalSfnTaskToken"):
        assert field in sfn_input
    assert sfn_input["jobName"] == "foundationflow-P1"
    assert all(version == "ver-1" for _k, _r, version in s3.gets), "the directory is read at the run's version"
    clients["stepfunctions"].send_task_failure.assert_not_called()


def test_the_sub_execution_and_both_log_sources_are_registered():
    _response, clients, _s3 = run(event())
    detail = json.loads(clients["events"].put_events.call_args.kwargs["Entries"][0]["Detail"])
    assert detail["pipelineExecutionId"] == "P1"
    batch = [log for log in detail["logs"] if log["sourceType"] == "batch"][0]
    assert batch["stageName"] == "FoundationFlowBatchJob-foundationFlowV1"
    assert batch["logStreamPrefix"] == "BatchJobDeffoundationFlowV1-abc/default/"


@pytest.mark.parametrize("members,match", [
    ({**PAIR_MEMBERS, "../escape.png": b"x"}, "'..'"),
    ({k: v for k, v in PAIR_MEMBERS.items() if k != "K.txt"}, "no intrinsics"),
    ({**{f"x{i}.txt": b"" for i in range(20)}, **PAIR_MEMBERS}, "members"),
])
def test_a_refused_bundle_fails_the_task_and_starts_nothing(members, match):
    response, clients, _s3 = run(event(), archive=make_zip(members))
    assert response["statusCode"] == 400
    assert match in response["body"]["message"]
    clients["stepfunctions"].start_execution.assert_not_called()
    failure = clients["stepfunctions"].send_task_failure.call_args.kwargs
    assert failure["taskToken"] == "tok-1" and match in failure["cause"]


def test_an_empty_zip_and_a_non_zip_are_refused():
    for archive, match in ((make_zip({}), "empty archive"), (b"PNG not a zip" * 20, "not a ZIP")):
        response, clients, _s3 = run(event(), archive=archive)
        assert response["statusCode"] == 400 and match in response["body"]["message"]
        clients["stepfunctions"].start_execution.assert_not_called()


def test_a_loose_file_on_a_bundle_template_is_refused():
    response, clients, _s3 = run(event(inputS3AssetFilePath="s3://asset-bkt/xasset/rgb1.png"))
    assert response["statusCode"] == 400 and "not a bundle" in response["body"]["message"]


def test_an_unknown_extension_is_refused():
    response, _clients, _s3 = run(event(inputS3AssetFilePath="s3://asset-bkt/xasset/clip.mp4"))
    assert response["statusCode"] == 400 and "file type" in response["body"]["message"]


def test_an_out_of_range_option_is_refused_before_any_read():
    response, _clients, s3 = run(event(options={"DEPTH_SCALE": 0}))
    assert response["statusCode"] == 400 and "DEPTH_SCALE" in response["body"]["message"]
    assert s3.gets == []


class TestFiveFiles:
    files = [{"uri": f"s3://asset-bkt/xasset/{name}", "versionId": "v", "relativePath": f"/{name}"}
             for name in ("K.txt", "depth2.png", "rgb2.png", "depth1.npy", "rgb1.png")]

    def test_five_named_files_start_the_run(self):
        response, clients, _s3 = run(event(inputForm="pairFiles", inputFiles=self.files,
                                           inputS3AssetFilePath=self.files[0]["uri"]))
        assert response["statusCode"] == 200
        sfn_input = json.loads(clients["stepfunctions"].start_execution.call_args.kwargs["input"])
        assert len(sfn_input["inputFiles"]) == 5

    def test_a_wrong_role_name_is_refused_with_no_batch_job(self):
        files = self.files[:4] + [{"uri": "s3://asset-bkt/xasset/left.png", "versionId": "", "relativePath": ""}]
        response, clients, _s3 = run(event(inputForm="pairFiles", inputFiles=files))
        assert response["statusCode"] == 400 and "left.png does not name a role" in response["body"]["message"]
        clients["stepfunctions"].start_execution.assert_not_called()

    def test_four_files_are_refused(self):
        response, _clients, _s3 = run(event(inputForm="pairFiles", inputFiles=self.files[:4]))
        assert response["statusCode"] == 400 and "exactly 5" in response["body"]["message"]


def test_the_module_default_extensions_match_the_construct_and_the_bundle():
    repo = os.path.abspath(os.path.join(LAMBDA_DIR, "..", "..", "..", "..", ".."))
    construct = open(os.path.join(repo, "infra/lib/nestedStacks/pipelines/genAi/nvidia/foundationflow/constructs/"
                                        "foundationFlow-construct.ts")).read()
    defaults = '".zip,.png,.jpg,.jpeg,.npy,.txt,.json"'
    assert f"FOUNDATIONFLOW_ALLOWED_INPUT_EXTENSIONS = {defaults}" in construct
    assert defaults in open(os.path.join(LAMBDA_DIR, "openPipeline.py")).read()
    pipeline = json.load(open(os.path.join(LAMBDA_DIR, "..", "vamsSchema", "foundationflow-v1", "pipeline.json")))
    allowed = sorted(p[1:] for p in pipeline["systemConfig"]["inputFileFilters"]["allow"])
    assert allowed == sorted(defaults.strip('"').split(","))
