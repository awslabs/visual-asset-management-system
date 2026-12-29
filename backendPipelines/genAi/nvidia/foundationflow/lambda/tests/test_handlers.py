#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""vamsExecute, constructPipeline and pipelineEnd: every output path forwarded, every failure route
reports the task, and the container definition carries the run's options and no task token."""

import io
import json
from unittest.mock import MagicMock

import pytest

from conftest import load_handler

pytestmark = pytest.mark.unit

MANIFEST_KEY = "pipelines/workflowExecutionInputs/E1/manifest.json"
CONFIG_KEY = "pipelines/workflowExecutionInputs/E1/config.json"


def manifest(files):
    return {
        "inputFiles": [{"bucket": "asset-bkt", "key": key, "assetId": "xasset", "databaseId": "db1",
                        "versionId": f"v-{i}", "relativePath": "/" + key.split("/", 1)[1],
                        "assetRootS3Key": "xasset/", "assetRootBucket": "asset-bkt"}
                       for i, key in enumerate(files)],
        "outputs": {"bucket": "run-bkt", "files": "out/files/", "previews": "out/previews/",
                    "metadata": "out/metadata/", "results": "out/results/"},
        "auxBucket": "aux-bkt", "auxTempPrefix": "xasset/tmp/",
        "systemConfig": {"orchestrationEventPrefix": "vams.test.execution.E1.pipeline.P1"},
    }


def s3_stub(objects):
    client = MagicMock(name="s3")

    def get_object(Bucket, Key, **_kwargs):
        return {"Body": io.BytesIO(json.dumps(objects.get(Key, {})).encode()), "ContentLength": 10}

    client.get_object.side_effect = get_object
    client.head_object.return_value = {"ContentLength": 10}
    return client


def run_vams_execute(files, config, invoke_response=None):
    objects = {MANIFEST_KEY: manifest(files), CONFIG_KEY: config}
    clients = {"s3": s3_stub(objects)}
    lambda_client = MagicMock(name="lambda")
    lambda_client.invoke.return_value = invoke_response or {"StatusCode": 200, "Payload": io.BytesIO(b"{}")}
    clients["lambda"] = lambda_client
    module, clients = load_handler("vamsExecuteFoundationFlowPipeline.py", clients)
    body = {"TaskToken": "tok-1", "inputManifestS3Location": f"s3://run-bkt/{MANIFEST_KEY}",
            "inputConfigurationS3Location": f"s3://run-bkt/{CONFIG_KEY}"}
    response = module.lambda_handler({"body": json.dumps(body)}, MagicMock())
    return response, clients


class TestVamsExecute:
    def test_a_bundle_run_forwards_every_output_path_and_the_input_location(self):
        response, clients = run_vams_execute(["xasset/scans/pair.zip"], {"INPUT_FORM": "pairBundle",
                                                                          "DEPTH_SCALE": 0.19})
        assert response["statusCode"] == 200
        payload = json.loads(clients["lambda"].invoke.call_args.kwargs["Payload"])
        assert payload["outputS3AssetFilesPath"] == "s3://run-bkt/out/files/"
        assert payload["outputS3AssetMetadataPath"] == "s3://run-bkt/out/metadata/"
        assert payload["outputS3AssetResultsPath"] == "s3://run-bkt/out/results/"
        assert payload["inputS3AssetFilePath"] == "s3://asset-bkt/xasset/scans/pair.zip"
        assert payload["inputRelativePath"] == "/scans/pair.zip"
        assert payload["inputVersionId"] == "v-0"
        assert payload["options"]["DEPTH_SCALE"] == pytest.approx(0.19)
        assert payload["inputForm"] == "pairBundle" and payload["inputFiles"] == []

    def test_five_files_are_allowed_only_for_the_five_file_template(self):
        files = [f"xasset/{n}" for n in ("rgb1.png", "rgb2.png", "depth1.png", "depth2.png", "K.txt")]
        response, clients = run_vams_execute(files, {"INPUT_FORM": "pairFiles"})
        assert response["statusCode"] == 200
        payload = json.loads(clients["lambda"].invoke.call_args.kwargs["Payload"])
        assert [f["versionId"] for f in payload["inputFiles"]] == [f"v-{i}" for i in range(5)]
        response, clients = run_vams_execute(files, {"INPUT_FORM": "pairBundle"})
        assert response["statusCode"] == 500
        clients["stepfunctions"].send_task_failure.assert_called_once()

    def test_a_bad_option_fails_the_task_before_any_invoke(self):
        response, clients = run_vams_execute(["xasset/pair.zip"], {"MAX_PAIRS": 9999})
        assert response["statusCode"] == 500
        assert "MAX_PAIRS" in clients["stepfunctions"].send_task_failure.call_args.kwargs["cause"]
        clients["lambda"].invoke.assert_not_called()

    def test_an_open_pipeline_function_error_fails_the_task(self):
        response, clients = run_vams_execute(
            ["xasset/pair.zip"], {}, {"StatusCode": 200, "FunctionError": "Unhandled", "Payload": io.BytesIO(b"{}")})
        assert response["statusCode"] == 500
        assert clients["stepfunctions"].send_task_failure.call_args.kwargs["taskToken"] == "tok-1"

    def test_no_task_token_is_refused(self):
        module, clients = load_handler("vamsExecuteFoundationFlowPipeline.py")
        response = module.lambda_handler({"body": json.dumps({})}, MagicMock())
        assert response["statusCode"] == 500
        clients["stepfunctions"].send_task_failure.assert_not_called()


class TestConstructPipeline:
    def handler(self):
        module, _clients = load_handler("constructPipeline.py")
        return module

    def test_the_definition_carries_the_options_locations_and_no_token(self):
        event = {"inputForm": "sequenceBundle", "options": {"MAX_PAIRS": "10"},
                 "inputS3AssetFilePath": "s3://asset-bkt/xasset/seq.zip", "inputBucketRegion": "eu-west-1",
                 "outputS3AssetFilesPath": "s3://run-bkt/out/files/", "outputBucketRegion": "",
                 "outputS3AssetResultsPath": "s3://run-bkt/out/results/", "inputVersionId": "v1",
                 "inputRelativePath": "/seq.zip", "externalSfnTaskToken": "tok-1", "assetId": "xasset"}
        result = self.handler().lambda_handler(event, MagicMock())
        definition = json.loads(result["definition"][-1])
        assert definition["options"]["MAX_PAIRS"] == 10
        assert definition["inputVersionId"] == "v1"
        assert definition["bucketRegions"] == {"asset-bkt": "eu-west-1"}
        assert definition["outputS3AssetResultsPath"] == "s3://run-bkt/out/results/"
        assert "tok-1" not in result["definition"][-1]
        assert result["externalSfnTaskToken"] == "tok-1"

    def test_an_empty_version_leaves_it_off_the_definition(self):
        result = self.handler().lambda_handler({"inputVersionId": ""}, MagicMock())
        assert "inputVersionId" not in json.loads(result["definition"][-1])

    def test_options_are_checked_again(self):
        with pytest.raises(Exception, match="DEPTH_SCALE"):
            self.handler().lambda_handler({"options": {"DEPTH_SCALE": -1}}, MagicMock())


class TestPipelineEnd:
    def handler(self):
        return load_handler("pipelineEnd.py")

    def test_success_and_failure_resolve_the_token(self):
        module, clients = self.handler()
        module.lambda_handler({"externalSfnTaskToken": "tok-1"}, MagicMock())
        clients["stepfunctions"].send_task_success.assert_called_once()
        batch_cause = json.dumps({"JobId": "job-1", "Container": {"Reason": "OutOfMemoryError", "ExitCode": 137}})
        module.lambda_handler({"externalSfnTaskToken": "tok-1",
                               "error": {"Error": "States.TaskFailed", "Cause": batch_cause}}, MagicMock())
        cause = clients["stepfunctions"].send_task_failure.call_args.kwargs["cause"]
        assert cause.startswith("The NVIDIA FoundationFlow job failed: OutOfMemoryError (exit code 137)")
