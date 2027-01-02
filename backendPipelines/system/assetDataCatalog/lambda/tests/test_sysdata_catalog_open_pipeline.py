#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""openPipeline of the catalog pipeline: the state-machine input, the log registration, and its failure routes."""

import datetime
import json
import os
import re

import pytest
from botocore.exceptions import ClientError
from unittest.mock import MagicMock

from sysdata_catalog_harness import LAMBDA_DIR, load_handler

pytestmark = pytest.mark.unit

PREFIX = "vams.execution.exec-1.pipeline.pe-9"
SM_ARN = "arn:aws:states:us-east-1:111111111111:stateMachine:catalog"
LOG_ARN = "arn:aws:logs:us-east-1:111111111111:log-group:/vams/catalog-sm"
FUNCTIONS = {"CatalogGateTask": "gate-fn", "ResolveSchemaTask": "resolve-fn", "CommitTask": "commit-fn",
             "WriteReportTask": "report-fn", "PipelineEndTask": "end-fn", "ExtractFile": "extract-fn",
             "PlanTask": "plan-fn"}
ENV = {"CATALOG_STATE_MACHINE_ARN": SM_ARN, "ORCHESTRATION_BUS_NAME": "bus",
       "STATE_MACHINE_LOG_GROUP_NAME": "/vams/catalog-sm", "STATE_MACHINE_LOG_GROUP_ARN": LOG_ARN,
       "CATALOG_FUNCTION_NAMES": json.dumps(FUNCTIONS)}
ENV_BATCH = dict(ENV, BATCH_JOB_LOG_GROUP_NAME="/vams/batch", BATCH_JOB_LOG_GROUP_ARN="arn:x:log-group:/vams/batch",
                 BATCH_JOB_DEFINITION_NAME="catalog-job")
KEYS = {"externalSfnTaskToken", "workflowExecutionId", "pipelineExecutionId", "orchestrationEventPrefix",
        "databaseId", "assetId", "bucketId", "relativeFileKey", "inputVersionId", "assetRootS3Key",
        "excludeLocations", "changeUserId", "inputConfigurationS3Location", "outputS3AssetResultsPath",
        "auxRunPrefix", "startedAt", "systemExecutionContext"}


def make(env=ENV):
    m = load_handler("openPipeline", env)
    m.sfn = MagicMock()
    m.events_client = MagicMock()
    m.sfn.start_execution.return_value = {"executionArn": "arn:exec", "startDate": datetime.datetime(2027, 1, 2)}
    return m


def event(**extra):
    body = {"sfnExternalTaskToken": "tok", "orchestrationEventPrefix": PREFIX, "workflowExecutionId": "exec-1",
            "pipelineExecutionId": "pe-9", "databaseId": "db", "assetId": "a1", "bucketId": "b1",
            "relativeFileKey": "/", "inputVersionId": "", "assetRootS3Key": "a1/", "excludeLocations": [],
            "changeUserId": "SYSTEM_USER", "inputConfigurationS3Location": "s3://x/c.json",
            "outputS3AssetResultsPath": "s3://x/r/", "auxRunPrefix": "s3://x/aux/",
            "systemExecutionContext": {"v": 1, "reason": "upload", "runId": "r-1", "chunk": 0}}
    body.update(extra)
    return body


def test_state_machine_input_keys():
    m = make()
    response = m.lambda_handler(event(), None)
    assert response["statusCode"] == 200
    call = m.sfn.start_execution.call_args.kwargs
    sfn_input = json.loads(call["input"])
    assert set(sfn_input) == KEYS
    assert isinstance(sfn_input["startedAt"], int)
    assert sfn_input["systemExecutionContext"] == event()["systemExecutionContext"]
    assert call["stateMachineArn"] == SM_ARN and call["name"].startswith("CatalogJob_")
    m.sfn.start_execution.reset_mock()
    m.lambda_handler(event(systemExecutionContext=None), None)
    assert json.loads(m.sfn.start_execution.call_args.kwargs["input"])["systemExecutionContext"] is None


def registered(m):
    entries = m.events_client.put_events.call_args.kwargs["Entries"]
    assert len(entries) == 1
    return entries[0], json.loads(entries[0]["Detail"])


def test_registers_the_machine_its_lambdas_and_the_container():
    m = make(ENV_BATCH)
    m.lambda_handler(event(), None)
    entry, detail = registered(m)
    assert entry["DetailType"] == "pipeline.execution.register" and entry["Source"].endswith(".pipeline.pe-9")
    assert detail["pipelineExecutionId"] == "pe-9"
    logs = detail["logs"]
    machine = [log for log in logs if log["sourceType"] == "stateMachine"]
    assert machine[0]["logGroupName"] == "/vams/catalog-sm" and machine[0]["logGroupArn"] == LOG_ARN
    lambdas = {log["logGroupName"]: log for log in logs if log["sourceType"] == "lambda"}
    assert set(lambdas) == {"/aws/lambda/" + name for name in FUNCTIONS.values()}
    assert lambdas["/aws/lambda/extract-fn"]["stageName"] == "ExtractMap"
    assert lambdas["/aws/lambda/plan-fn"]["stageName"] == "ExtractMap"
    assert lambdas["/aws/lambda/gate-fn"]["stageName"] == "CatalogGateTask"
    assert lambdas["/aws/lambda/gate-fn"]["logGroupArn"] == "arn:aws:logs:us-east-1:111111111111:log-group:/aws/lambda/gate-fn"
    container = [log for log in logs if log["sourceType"] == "batch"]
    assert len(container) == 1
    assert container[0]["stageName"] == "ExtractMap" and container[0]["logStreamPrefix"] == "catalog-job/default/"


def test_no_container_log_without_the_batch_group():
    m = make(ENV)
    m.lambda_handler(event(), None)
    _, detail = registered(m)
    assert not [log for log in detail["logs"] if log["sourceType"] == "batch"]


def test_no_stage_literal_names_a_map_child_state():
    with open(os.path.join(LAMBDA_DIR, "openPipeline.py"), encoding="utf-8") as handle:
        source = handle.read()
    names = re.findall(r'^[A-Z0-9_]*STATE_NAME = "([^"]+)"', source, re.M)
    assert names == ["CatalogGateTask", "ResolveSchemaTask", "ExtractMap", "CommitTask", "WriteReportTask",
                     "PipelineEndTask"]
    assert "FargateExtractJob" not in names and 'FARGATE_EXTRACT_CHILD_STATE = "FargateExtractJob"' in source


def test_a_registration_failure_does_not_fail_the_run():
    m = make()
    m.events_client.put_events.side_effect = ClientError({"Error": {"Code": "X", "Message": "x"}}, "PutEvents")
    response = m.lambda_handler(event(), None)
    assert response["statusCode"] == 200
    m.sfn.start_execution.assert_called_once()
    m.sfn.send_task_failure.assert_not_called()


def test_a_start_failure_fails_the_token_once():
    m = make()
    m.sfn.start_execution.side_effect = ClientError({"Error": {"Code": "X", "Message": "x"}}, "StartExecution")
    response = m.lambda_handler(event(), None)
    assert response["statusCode"] == 500
    m.sfn.send_task_failure.assert_called_once()
    assert m.sfn.send_task_failure.call_args.kwargs["taskToken"] == "tok"


def test_every_handler_binds_the_execution_ids():
    for name in ("openPipeline.py", "pipelineEnd.py", "vamsExecuteAssetDataCatalogPipeline.py"):
        with open(os.path.join(LAMBDA_DIR, name), encoding="utf-8") as handle:
            source = handle.read()
        handler = source[source.index("def lambda_handler"):]
        bind = handler.index("executionLogKeys.bind_execution_ids")
        assert "logger." not in handler[:bind], name
