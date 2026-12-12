#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""vamsExecute of the catalog pipeline: the task token is captured first, every pre-start failure fails the token,
and the openPipeline payload carries the manifest's values unchanged."""

import json
import os
import re
from unittest import mock
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from sysdata_catalog_harness import LAMBDA_DIR, load_handler, load_local

pytestmark = pytest.mark.unit

PREFIX = "vams.execution.exec-1.pipeline.pe-9"
MANIFEST_URI = "s3://aux-bucket/manifests/run.json"
TOKEN = "AQC-test-token-value"


@pytest.fixture()
def module():
    m = load_handler("vamsExecuteAssetDataCatalogPipeline", {"OPEN_PIPELINE_FUNCTION_NAME": "open-fn"})
    m.sfn_client = MagicMock()
    m.s3_client = MagicMock()
    m.lambda_client = MagicMock()
    m.lambda_client.invoke.return_value = {"StatusCode": 200}
    return m


def manifest(files=None, **extra):
    files = [{"bucket": "assets", "key": "a1/bag/a.mcap", "relativePath": "/bag/a.mcap", "assetId": "a1",
              "databaseId": "db", "bucketId": "b1", "versionId": "v-2"}] if files is None else files
    body = {"inputFiles": files, "outputs": {"bucket": "assets", "results": "a1/results/",
                                             "bucketRegion": ""},
            "auxBucket": "aux-bucket", "auxTempPrefix": "tmp/run/",
            "systemConfig": {"orchestrationEventPrefix": PREFIX},
            "outputTarget": {"assetRootS3Key": "a1/"}}
    body.update(extra)
    return body


def serve(m, body):
    m.s3_client.get_object.return_value = {"Body": MagicMock(read=lambda: json.dumps(body).encode())}


def event(**data):
    body = {"TaskToken": TOKEN, "inputManifestS3Location": MANIFEST_URI, "executingUserName": "alice"}
    body.update(data)
    return {"body": json.dumps(body)}


def payload_of(m):
    return json.loads(m.lambda_client.invoke.call_args.kwargs["Payload"])


def run(m, body, **data):
    serve(m, body)
    return m.lambda_handler(event(**data), None)


def test_task_token_is_captured_before_the_manifest_is_read(module):
    module.s3_client.get_object.side_effect = RuntimeError("boom")
    response = module.lambda_handler(event(), None)
    module.sfn_client.send_task_failure.assert_called_once()
    assert module.sfn_client.send_task_failure.call_args.kwargs["taskToken"] == TOKEN
    module.lambda_client.invoke.assert_not_called()
    assert response["statusCode"] == 500


def test_a_body_without_a_token_reports_nothing_to_fail(module):
    response = module.lambda_handler({"body": json.dumps({"inputManifestS3Location": MANIFEST_URI})}, None)
    assert response["statusCode"] == 500
    module.sfn_client.send_task_failure.assert_not_called()
    module.lambda_client.invoke.assert_not_called()


def test_cross_region_bucket_reports_the_add_on_code(module):
    constants = load_local("catalogConstants")
    files = [dict(manifest()["inputFiles"][0], bucketRegion="eu-west-1")]
    response = run(module, manifest(files))
    module.sfn_client.send_task_failure.assert_called_once_with(
        taskToken=TOKEN, error="DataCatalogAssetBucketCrossRegion", cause=constants.CROSS_REGION_CAUSE)
    module.lambda_client.invoke.assert_not_called()
    assert response["statusCode"] == 400


def test_two_input_files_fail_fast(module):
    one = manifest()["inputFiles"][0]
    response = run(module, manifest([one, dict(one, relativePath="/b.mcap")]))
    module.sfn_client.send_task_failure.assert_called_once()
    kwargs = module.sfn_client.send_task_failure.call_args.kwargs
    assert kwargs["taskToken"] == TOKEN and kwargs["error"] == "AssetDataCatalogPipelineError"
    assert kwargs["cause"].startswith("This pipeline processes a single input file per execution")
    module.lambda_client.invoke.assert_not_called()
    assert response["statusCode"] == 500


def test_forwards_version_and_relative_key(module):
    run(module, manifest())
    payload = payload_of(module)
    assert payload["relativeFileKey"] == "/bag/a.mcap" and payload["inputVersionId"] == "v-2"
    assert payload["assetId"] == "a1" and payload["databaseId"] == "db" and payload["bucketId"] == "b1"
    assert payload["sfnExternalTaskToken"] == TOKEN
    assert payload["workflowExecutionId"] == "exec-1" and payload["pipelineExecutionId"] == "pe-9"
    assert payload["outputS3AssetResultsPath"] == "s3://assets/a1/results/"
    assert payload["auxRunPrefix"] == "s3://aux-bucket/tmp/run/"

    module.lambda_client.invoke.reset_mock()
    whole = [{"bucket": "assets", "key": "a1/", "relativePath": "/", "assetId": "a1", "databaseId": "db",
              "bucketId": "b1"}]
    run(module, manifest(whole))
    payload = payload_of(module)
    assert payload["relativeFileKey"] == "/" and payload["inputVersionId"] == ""

    module.lambda_client.invoke.reset_mock()
    existing = [{"bucket": "assets", "key": "ops/site-a/bag/a.mcap", "relativePath": "/bag/a.mcap",
                 "assetId": "a1", "databaseId": "db", "bucketId": "b1"}]
    run(module, manifest(existing))
    assert payload_of(module)["relativeFileKey"] == "/bag/a.mcap"


def test_forwards_the_asset_root_from_the_manifest(module):
    run(module, manifest(outputTarget={"assetRootS3Key": "team1/dbA/a9/"}))
    assert payload_of(module)["assetRootS3Key"] == "team1/dbA/a9/"
    module.lambda_client.invoke.reset_mock()
    body = manifest()
    del body["outputTarget"]
    run(module, body)
    assert payload_of(module)["assetRootS3Key"] == ""


def test_forwards_the_nested_locations(module):
    one = dict(manifest()["inputFiles"][0], excludeLocations=["a1/sub/b2/", "a1/z/"])
    run(module, manifest([one]))
    assert payload_of(module)["excludeLocations"] == ["a1/sub/b2/", "a1/z/"]
    module.lambda_client.invoke.reset_mock()
    run(module, manifest())
    assert payload_of(module)["excludeLocations"] == []


def test_an_empty_first_segment_is_forwarded_unchanged(module):
    one = dict(manifest()["inputFiles"][0], relativePath="//x.csv")
    run(module, manifest([one]))
    assert payload_of(module)["relativeFileKey"] == "//x.csv"


def test_no_handler_searches_a_key_for_the_asset_id():
    pattern = re.compile(r"\.index\(\s*asset|assetId\s+in\b|asset_id\s+in\b")

    def scan(source):
        return [n for n, line in enumerate(source.splitlines(), 1) if pattern.search(line)]

    for root, dirs, files in os.walk(LAMBDA_DIR):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
        for name in files:
            if name.endswith(".py") and name != "manifestHelper.py":
                with open(os.path.join(root, name), encoding="utf-8") as handle:
                    assert scan(handle.read()) == [], name
    probe = "parts = key.split('/')\ni = parts.index(assetId)\nif assetId in key:\n    pass\n"
    assert len(scan(probe)) == 2


def test_change_user_is_the_executing_user(module):
    run(module, manifest(), executingUserName="alice")
    assert payload_of(module)["changeUserId"] == "alice"
    module.lambda_client.invoke.reset_mock()
    run(module, manifest(), executingUserName="SYSTEM_USER")
    assert payload_of(module)["changeUserId"] == "SYSTEM_USER"


def test_forwards_the_system_execution_context(module):
    context = {"v": 1, "reason": "upload", "runId": "r-1", "chunk": 0}
    run(module, manifest(systemExecutionContext=context))
    assert payload_of(module)["systemExecutionContext"] == context
    module.lambda_client.invoke.reset_mock()
    run(module, manifest())
    assert payload_of(module)["systemExecutionContext"] is None


def test_an_open_pipeline_function_error_reports_failure(module):
    module.lambda_client.invoke.return_value = {"StatusCode": 200, "FunctionError": "Unhandled"}
    response = run(module, manifest())
    module.sfn_client.send_task_failure.assert_called_once()
    kwargs = module.sfn_client.send_task_failure.call_args.kwargs
    assert kwargs["taskToken"] == TOKEN
    assert kwargs["cause"].startswith("Invoke Open Pipeline Lambda Failed: Unhandled")
    assert response["statusCode"] == 500


def test_a_successful_start_reports_nothing_on_the_token(module):
    response = run(module, manifest())
    assert response["statusCode"] == 200
    module.sfn_client.send_task_failure.assert_not_called()
    module.lambda_client.invoke.assert_called_once()
    assert module.lambda_client.invoke.call_args.kwargs["FunctionName"] == "open-fn"


def test_a_timed_out_invoke_is_not_repeated(module):
    module.lambda_client.invoke.side_effect = ReadTimeoutError(endpoint_url="https://lambda")
    with pytest.raises(ReadTimeoutError):
        module.invoke_open_pipeline({})
    assert module.lambda_client.invoke.call_count == 1
    assert module.lambda_client.invoke.call_args.kwargs["InvocationType"] == "RequestResponse"


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Invoke")


def test_a_throttle_is_retried_within_the_bound(module):
    module.lambda_client.invoke.side_effect = [_client_error("TooManyRequestsException"), {"StatusCode": 200}]
    with mock.patch.object(module.time, "sleep"):
        assert module.invoke_open_pipeline({}) == {"StatusCode": 200}
    assert module.lambda_client.invoke.call_count == 2

    module.lambda_client.invoke.reset_mock()
    module.lambda_client.invoke.side_effect = _client_error("TooManyRequestsException")
    with mock.patch.object(module.time, "sleep") as sleep:
        with pytest.raises(ClientError):
            module.invoke_open_pipeline({})
    assert module.lambda_client.invoke.call_count == module.OPEN_PIPELINE_THROTTLE_ATTEMPTS == 4
    assert [c.args[0] for c in sleep.call_args_list] == [1, 2, 4]

    module.lambda_client.invoke.reset_mock()
    module.lambda_client.invoke.side_effect = _client_error("ServiceException")
    with mock.patch.object(module.time, "sleep"):
        with pytest.raises(ClientError):
            module.invoke_open_pipeline({})
    assert module.lambda_client.invoke.call_count == 1


def test_the_token_is_never_logged(module):
    module.logger = MagicMock()
    run(module, manifest())
    module.lambda_client.invoke.side_effect = RuntimeError("down")
    module.lambda_client.invoke.reset_mock()
    run(module, manifest())
    rendered = " ".join(str(c) for c in module.logger.method_calls)
    assert TOKEN not in rendered
