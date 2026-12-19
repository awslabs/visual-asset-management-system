#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Shared fixtures of the analysis/pointCloudLabeling lambda tests.

Every pipeline ships modules named openPipeline, constructPipeline and manifestHelper, and each pipeline's
tests put their own lambda directory on sys.path, so a plain import in one pytest process can resolve to
another pipeline's file. ``load`` executes this pipeline's file by path under a name only this suite uses,
and every helper module the file imports is checked to come from this directory too."""

import datetime
import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock, patch

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPELINE_DIR = os.path.dirname(LAMBDA_DIR)
VAMS_SCHEMA_DIR = os.path.join(PIPELINE_DIR, "vamsSchema")
BACKEND_PIPELINES_DIR = os.path.dirname(os.path.dirname(PIPELINE_DIR))

# The helper modules a lambda of this pipeline imports by their plain names.
HELPER_MODULES = ("customLogging", "customLogging.logger", "manifestHelper", "pclLaunchOptions")

BASE_ENV = {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "OPEN_PIPELINE_FUNCTION_NAME": "test-open-pipeline",
    "STATE_MACHINE_ARN": "arn:aws:states:us-east-1:111111111111:stateMachine:PointCloudLabeling",
    "ALLOWED_INPUT_FILEEXTENSIONS": ".e57,.las,.laz,.ply",
    "ORCHESTRATION_BUS_NAME": "vams-orchestration",
    "STATE_MACHINE_LOG_GROUP_NAME": "/aws/vendedlogs/PointCloudLabeling",
    "STATE_MACHINE_LOG_GROUP_ARN": "arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/PointCloudLabeling:*",
    "BATCH_JOB_LOG_GROUP_NAME": "/aws/batch/job",
    "BATCH_JOB_LOG_GROUP_ARN": "arn:aws:logs:us-east-1:111111111111:log-group:/aws/batch/job",
    "BATCH_JOB_DEFINITION_NAME": "PointCloudLabelingGpuJob-vams_vams-test",
    "PCL_WEIGHTS_JSON": "",
    "PCL_ALLOW_NONCOMMERCIAL": "false",
    "PCL_MAX_INPUT_BYTES": "",
}

WEIGHTS_SHA256 = "ab" * 32
WEIGHTS_JSON = json.dumps({
    "fcaf3d_scannet": {"bucket": "weights-bkt", "key": "models/fcaf3d/model.pth", "sha256": WEIGHTS_SHA256,
                       "versionId": ""},
})


def _prepare_path():
    if LAMBDA_DIR in sys.path:
        sys.path.remove(LAMBDA_DIR)
    sys.path.insert(0, LAMBDA_DIR)
    for name in HELPER_MODULES:
        module = sys.modules.get(name)
        origin = getattr(module, "__file__", None)
        if module is not None and origin and not os.path.abspath(origin).startswith(LAMBDA_DIR):
            del sys.modules[name]


def load(filename, env=None):
    """Execute ``<lambda dir>/<filename>`` fresh under a suite-private module name, with the base
    environment (and ``env`` on top) in place while it imports."""
    _prepare_path()
    path = os.path.join(LAMBDA_DIR, filename)
    name = "pcl_" + os.path.splitext(filename)[0] + "_undertest"
    with patch.dict(os.environ, {**BASE_ENV, **(env or {})}):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    assert os.path.normpath(module.__file__) == os.path.normpath(path), f"module shadow: {module.__file__}"
    for helper in HELPER_MODULES[2:]:
        origin = getattr(sys.modules.get(helper), "__file__", "")
        assert not origin or os.path.abspath(origin).startswith(LAMBDA_DIR), f"{helper} from {origin}"
    return module


def manifest_s3(manifest, configuration=None):
    """An S3 client stub that serves the manifest and, for a second read, the input configuration."""
    s3 = MagicMock()

    def get_object(Bucket, Key, **_):
        body = configuration if (configuration is not None and Key.endswith("config.json")) else manifest
        return {"Body": MagicMock(read=lambda: json.dumps(body).encode("utf-8"))}

    s3.get_object.side_effect = get_object
    return s3


def head_client(size=1024, error=None):
    """An S3 client stub for the HeadObject size check."""
    client = MagicMock()
    if error is not None:
        client.head_object.side_effect = error
    else:
        client.head_object.return_value = {"ContentLength": size}
    return client


def manifest(relative_path="/scans/north/scan.laz", **overrides):
    entry = {"bucket": "abkt", "key": "xidM" + relative_path, "assetId": "xidM", "databaseId": "dbM",
             "assetRootS3Key": "xidM/", "assetRootBucket": "abkt", "relativePath": relative_path,
             "auxPreviewPrefix": "dbM/xidM/scan/preview"}
    entry.update(overrides)
    return {
        "inputFiles": [entry],
        "outputs": {"bucket": "abkt", "files": "pipelines/p1/MJOB/output/E1/files/",
                    "metadata": "pipelines/p1/MJOB/output/E1/metadata/",
                    "results": "pipelines/p1/MJOB/output/E1/results/"},
        "auxBucket": "aux",
        "auxTempPrefix": "pipelines/pcl/E1/",
        "inputMetadataS3Location": "s3://abkt/pipelines/workflowExecutionInputs/E1/metadata.json",
        "systemConfig": {"orchestrationBusArn": "arn:aws:events:us-east-1:111111111111:event-bus/vams",
                         "orchestrationEventPrefix": "vams.prod.execution.E1.pipeline.P1"},
    }


def body(**overrides):
    data = {
        "TaskToken": "tok-123",
        "inputManifestS3Location": "s3://abkt/pipelines/workflowExecutionInputs/E1/pipeline1/manifest.json",
        "inputConfigurationS3Location": "s3://abkt/pipelines/workflowExecutionInputs/E1/pipeline1/config.json",
        "executingUserName": "someone",
    }
    data.update(overrides)
    return data


def run_vams_execute(mod, manifest_doc=None, configuration=None, data=None, env=None,
                     head=None, invoke=None, send_failure=None):
    """Run the vamsExecute handler against stubs. Returns (response, invoke mock, send_task_failure mock,
    head client)."""
    manifest_doc = manifest_doc if manifest_doc is not None else manifest()
    configuration = {} if configuration is None else configuration
    invoke = invoke or MagicMock(return_value={"StatusCode": 200})
    send_failure = send_failure or MagicMock()
    head = head or head_client()
    environment = {"PCL_WEIGHTS_JSON": WEIGHTS_JSON}
    environment.update(env or {})
    with patch.dict(os.environ, environment), \
            patch.object(mod, "s3_client", manifest_s3(manifest_doc, configuration)), \
            patch.object(mod.manifestHelper, "s3_client_for_region", MagicMock(return_value=head)), \
            patch.object(mod.lambda_client, "invoke", invoke), \
            patch.object(mod.sfn_client, "send_task_failure", send_failure):
        response = mod.lambda_handler({"body": json.dumps(data if data is not None else body())}, MagicMock())
    return response, invoke, send_failure, head


def invoked_payload(invoke):
    return json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))


def open_event(**overrides):
    event = {
        "inputS3AssetFilePath": "s3://abkt/xidM/scans/north/scan.laz",
        "outputS3AssetFilesPath": "s3://abkt/pipelines/p1/MJOB/output/E1/files/",
        "outputS3AssetPreviewPath": "s3://abkt/pipelines/p1/MJOB/output/E1/previews/",
        "outputS3AssetMetadataPath": "s3://abkt/pipelines/p1/MJOB/output/E1/metadata/",
        "outputS3AssetResultsPath": "s3://abkt/pipelines/p1/MJOB/output/E1/results/",
        "inputOutputS3AssetAuxiliaryFilesPath": "s3://aux/pipelines/pcl/E1/",
        "inputMetadataS3Location": "s3://abkt/.../metadata.json",
        "inputConfigurationS3Location": "s3://abkt/.../config.json",
        "assetId": "xidM",
        "databaseId": "dbM",
        "sfnExternalTaskToken": "tok-123",
        "orchestrationEventPrefix": "vams.prod.execution.E1.pipeline.P1",
    }
    event.update(overrides)
    return event


def run_open_pipeline(mod, event, start=None, put_events=None, send_failure=None):
    """Run openPipeline against stubs. Returns (response, start_execution mock, put_events mock,
    send_task_failure mock)."""
    start = start or MagicMock(return_value={
        "executionArn": "arn:aws:states:us-east-1:111111111111:execution:PointCloudLabeling:PipelineJob_x",
        "startDate": datetime.datetime(2026, 1, 1, 0, 0, 0),
    })
    put_events = put_events or MagicMock()
    send_failure = send_failure or MagicMock()
    with patch.object(mod.sfn, "start_execution", start), \
            patch.object(mod.sfn, "send_task_failure", send_failure), \
            patch.object(mod.events_client, "put_events", put_events):
        response = mod.lambda_handler(event, MagicMock())
    return response, start, put_events, send_failure


def construct_event(**overrides):
    event = {
        "jobName": "PipelineJob_x",
        "inputS3AssetFilePath": "s3://in-bkt/xidM/scans/north/scan.laz",
        "outputS3AssetFilesPath": "s3://out-bkt/pipelines/p1/MJOB/output/E1/files/",
        "outputS3AssetMetadataPath": "s3://out-bkt/pipelines/p1/MJOB/output/E1/metadata/",
        "outputS3AssetResultsPath": "s3://out-bkt/pipelines/p1/MJOB/output/E1/results/",
        "inputOutputS3AssetAuxiliaryFilesPath": "s3://aux-bkt/pipelines/pcl/E1/",
        "inputMetadataS3Location": "s3://abkt/.../metadata.json",
        "inputConfigurationS3Location": "s3://abkt/.../config.json",
        "assetId": "xidM",
        "databaseId": "dbM",
        "externalSfnTaskToken": "tok",
        "orchestrationEventPrefix": "vams.prod.execution.E1.pipeline.P1",
        "runOptions": {},
    }
    event.update(overrides)
    return event


def run_construct(mod, event, env=None, send_failure=None):
    """Run constructPipeline. Returns (output, definition dict, send_task_failure mock)."""
    send_failure = send_failure or MagicMock()
    environment = {"PCL_WEIGHTS_JSON": WEIGHTS_JSON}
    environment.update(env or {})
    with patch.dict(os.environ, environment), patch.object(mod.sfn, "send_task_failure", send_failure):
        output = mod.lambda_handler(event, MagicMock())
    return output, json.loads(output["definition"][-1]), send_failure
