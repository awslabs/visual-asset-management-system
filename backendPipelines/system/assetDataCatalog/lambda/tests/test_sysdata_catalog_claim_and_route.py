#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""ClaimAndRouteTask: the claim row, takeovers of terminal holders, routing and the Fargate item object (moto)."""

import json
import time
from unittest import mock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_state_table
from sysdata_catalog_harness import load_handler, load_local

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
AUX_RUN = f"s3://{AUX}/pipelines/system-asset-data-catalog/exec-1/"
SH = "ab" * 32
VER = "3HL4kqtJlcpXroDTDmJ.rmSpXd3dIbrHY"
ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX, "DATASET_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table",
       "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME": "executions",
       "DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB": "1",
       "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR": "false"}
MB = 1024 * 1024


def child_input(item=None, **overrides):
    base_item = {"relativeFileKey": "/bag/a.csv", "versionId": VER, "size": 10, "mode": "extract",
                 "sourceKey": "x", "tableNames": ["t"], "plannedRoute": "lambda"}
    base_item.update(item or {})
    value = {"item": base_item, "run": {"runId": "r1", "runKey": "k" * 12, "assetRoot": "a1/", "bucketName": "b",
                                         "executionId": "exec-1"},
             "databaseId": "db1", "assetId": "a1", "changeUserId": "u1", "workflowExecutionId": "exec-1",
             "auxRunPrefix": AUX_RUN, "schema": {"schemaHash": SH, "documentS3Key": AUX_RUN + "catalog-plan/s.json"}}
    value.update(overrides)
    return value


def create_executions_table():
    client = boto3.client("dynamodb", region_name="us-east-1")
    client.create_table(
        TableName="executions", BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "workflowExecutionId", "AttributeType": "S"},
                              {"AttributeName": "workflowDatabaseId:workflowId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                   {"AttributeName": "workflowDatabaseId:workflowId", "KeyType": "RANGE"}])
    return boto3.resource("dynamodb", region_name="us-east-1").Table("executions")


class World:
    def __init__(self, module, states, executions, s3):
        self.module, self.states, self.executions, self.s3 = module, states, executions, s3

    def claim_key(self, key="/bag/a.csv", version=VER):
        return load_local("dataCatalogKeys").claim_record_key(key, version, SH)

    def claim(self, key="/bag/a.csv"):
        return self.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": self.claim_key(key)},
                                    ConsistentRead=True).get("Item")

    def hold(self, holder, expires_in=10000, key="/bag/a.csv"):
        self.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": self.claim_key(key),
                                   "executionId": holder, "expiresAt": int(time.time()) + expires_in})

    def execution(self, execution_id, status):
        self.executions.put_item(Item={"workflowExecutionId": execution_id,
                                       "workflowDatabaseId:workflowId": "GLOBAL:system-asset-data-catalog",
                                       "executionStatus": status})

    def aux_keys(self):
        return [o["Key"] for o in self.s3.list_objects_v2(Bucket=AUX).get("Contents") or []]


def make_world(monkeypatch, **env):
    aws_environment(monkeypatch)
    for name, value in dict(ENV, **env).items():
        monkeypatch.setenv(name, value)
    module = load_handler("claimAndRoute", dict(ENV, **env))
    states = create_state_table()
    executions = create_executions_table()
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=AUX)
    module.state_table, module.executions_table, module.s3 = states, executions, s3
    return World(module, states, executions, s3)


@pytest.fixture()
def world(monkeypatch):
    with mock_aws():
        yield make_world(monkeypatch)


@pytest.fixture()
def fargate_world(monkeypatch):
    with mock_aws():
        yield make_world(monkeypatch, DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR="true")


def test_the_claim_key_is_the_golden_form(world):
    assert world.claim_key() == "CLAIM#" + load_local("dataCatalogKeys")._sha1_hex("/bag/a.csv") + "#" + VER + \
        "#" + SH


def test_the_first_claim_writes_the_row_with_the_claim_ttl(world):
    constants = load_local("catalogConstants")
    with mock.patch("time.time", return_value=1_000_000):
        out = world.module.lambda_handler(child_input())
    assert out["route"] == "lambda"
    row = world.claim()
    assert row["executionId"] == "exec-1"
    assert row["expiresAt"] == 1_000_000 + constants.CLAIM_TTL_SECONDS == 1_000_000 + 21600


def test_no_claim_outlives_the_ttl_constant():
    constants = load_local("catalogConstants")
    assert constants.CLAIM_TTL_SECONDS == constants.CATALOG_STATE_MACHINE_TIMEOUT_SECONDS + 900


def test_a_retried_claim_by_the_same_run_succeeds(world):
    assert world.module.lambda_handler(child_input())["route"] == "lambda"
    assert world.module.lambda_handler(child_input())["route"] == "lambda"


@pytest.mark.parametrize("status", ["RUNNING", None])
def test_a_live_or_unknown_holder_skips(world, status):
    world.hold("exec-0")
    if status:
        world.execution("exec-0", status)
    assert world.module.lambda_handler(child_input())["route"] == "skippedClaimed"
    assert world.claim()["executionId"] == "exec-0"


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", "SKIPPED"])
def test_a_terminal_holder_is_taken_over(world, status):
    assert status in load_local("catalogConstants").TERMINAL_EXECUTION_STATUSES
    world.hold("exec-0")
    world.execution("exec-0", status)
    assert world.module.lambda_handler(child_input())["route"] == "lambda"
    assert world.claim()["executionId"] == "exec-1"


def test_a_concurrent_takeover_that_loses_skips(world):
    world.hold("exec-0")
    world.execution("exec-0", "FAILED")
    real_put = world.states.put_item
    calls = {"n": 0}

    def put(**kwargs):
        calls["n"] += 1
        if kwargs.get("ConditionExpression") == "executionId = :holder":
            # Another run took the dead claim between the read and this write.
            world.hold("exec-2")
        return real_put(**kwargs)

    world.module.state_table = mock.MagicMock(wraps=world.states)
    world.module.state_table.put_item.side_effect = put
    assert world.module.lambda_handler(child_input())["route"] == "skippedClaimed"
    assert world.claim()["executionId"] == "exec-2"


def test_an_expired_claim_is_taken(world):
    world.hold("exec-0", expires_in=-5)
    world.execution("exec-0", "RUNNING")
    assert world.module.lambda_handler(child_input())["route"] == "lambda"
    assert world.claim()["executionId"] == "exec-1"


def test_a_service_error_on_the_claim_raises(world):
    world.module.state_table = mock.MagicMock()
    world.module.state_table.put_item.side_effect = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "PutItem")
    with pytest.raises(ClientError):
        world.module.lambda_handler(child_input())


def test_small_files_go_to_lambda(world):
    assert world.module.lambda_handler(child_input({"size": MB}))["route"] == "lambda"


def test_above_the_limit_without_the_extractor_is_too_large_and_takes_no_claim(world):
    out = world.module.lambda_handler(child_input({"size": MB + 1}))
    assert out["route"] == "tooLarge"
    assert world.claim() is None and world.aux_keys() == []


def test_fargate_route_writes_the_item_object(fargate_world):
    world = fargate_world
    event = child_input({"size": MB + 1, "plannedRoute": "fargate"})
    out = world.module.lambda_handler(event)
    keys = load_local("dataCatalogKeys")
    folder = f"{AUX_RUN}catalog-fargate/{keys.source_key('/bag/a.csv')}-{VER}/"
    assert out["route"] == "fargate"
    assert out["itemS3Uri"] == folder + "item.json" and out["resultS3Uri"] == folder + "result.json"
    key = (folder + "item.json")[len(f"s3://{AUX}/"):]
    assert json.loads(world.s3.get_object(Bucket=AUX, Key=key)["Body"].read()) == event
    assert world.aux_keys() == [key]


def test_a_lambda_counted_item_is_never_sent_to_fargate(fargate_world):
    out = fargate_world.module.lambda_handler(child_input({"size": MB + 1, "plannedRoute": "lambda"}))
    assert out["route"] == "tooLarge"
    assert fargate_world.aux_keys() == []


def test_no_other_route_writes_to_the_auxiliary_bucket(fargate_world):
    for item in ({"size": 1}, {"mode": "indexOnly", "size": MB * 5}, {"mode": "reuse", "size": MB * 5}):
        fargate_world.module.lambda_handler(child_input(item))
    assert fargate_world.aux_keys() == []


@pytest.mark.parametrize("mode", ["indexOnly", "inPlaceCheck", "reuse"])
def test_other_modes_go_to_lambda_and_only_reuse_claims(world, mode):
    out = world.module.lambda_handler(child_input({"mode": mode, "size": MB * 3}))
    assert out["route"] == "lambda"
    assert (world.claim() is not None) == (mode == "reuse")


def test_the_output_keeps_every_input_key(world):
    event = child_input()
    out = world.module.lambda_handler(event)
    assert {k: v for k, v in out.items() if k != "route"} == event


def test_a_bad_auxiliary_prefix_raises(fargate_world):
    event = child_input({"size": MB + 1, "plannedRoute": "fargate"}, auxRunPrefix="s3://other/pipelines/x/")
    with pytest.raises(fargate_world.module.AuxiliaryPrefixInvalid):
        fargate_world.module.lambda_handler(event)


def test_release_run_claims_deletes_only_this_runs_claims(world):
    claims = load_local("catalogClaims")
    world.hold("exec-1", key="/a.csv")
    world.hold("exec-1", key="/b.csv")
    world.hold("exec-9", key="/c.csv")
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "FILE#x#v", "executionId": "exec-1"})
    assert claims.release_run_claims(world.states, "db1", "a1", "exec-1") == 2
    assert world.claim("/a.csv") is None and world.claim("/b.csv") is None
    assert world.claim("/c.csv")["executionId"] == "exec-9"
    assert world.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "FILE#x#v"}).get("Item")
    with pytest.raises(ValueError):
        claims.release_run_claims(world.states, "db1", "a1", "")


@pytest.mark.xfail(strict=True, reason=(
    "Known gap, owned by plan Task 40 (live smoke, P10a round 3): pipelineEnd does not call "
    "catalogClaims.release_run_claims on $.error yet, so a failed run's claims stay until a later run takes them "
    "over (terminal holder) or CLAIM_TTL_SECONDS passes. Task 40 adds the call and dynamodb:Query/DeleteItem on "
    "the state table to pipelineEnd's role; this test then passes and the marker must go (strict)."))
def test_a_failed_run_releases_its_claims_at_pipeline_end(world, monkeypatch):
    from unittest.mock import MagicMock
    world.hold("exec-1", key="/a.csv")
    world.hold("exec-1", key="/b.csv")
    end = load_handler("pipelineEnd", ENV)
    end.sfn = MagicMock()
    if hasattr(end, "state_table"):
        end.state_table = world.states
    end.lambda_handler({"externalSfnTaskToken": "tok", "databaseId": "db1", "assetId": "a1",
                        "workflowExecutionId": "exec-1", "error": {"Error": "States.TaskFailed", "Cause": "x"}},
                       None)
    end.sfn.send_task_failure.assert_called_once()
    assert world.claim("/a.csv") is None and world.claim("/b.csv") is None
