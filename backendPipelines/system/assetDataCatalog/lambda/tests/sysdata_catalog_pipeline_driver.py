#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Drives the catalog state machine's handlers in sequence on moto, the way the machine does: CatalogGateTask,
ResolveSchemaTask, then for each planned item ClaimAndRouteTask and ExtractFileTask (or the record pass the route
names), the item results written in ResultWriter form, CommitTask through its envelope and WriteReportTask. A fake
Glue (``sysdata_catalog_commit_run_world.FakeGlue``) answers the commit's Glue calls."""

import json
import os
import uuid
from typing import Any, Dict, List, Optional
from unittest import mock

import boto3

from sysdata_catalog_aws import (create_asset_table, create_buckets_table, create_state_table,
                                 create_versioned_bucket)
from sysdata_catalog_commit_run_world import FakeGlue
from sysdata_catalog_extract_world import SpyS3
from sysdata_catalog_harness import load_handler, load_local

BUCKET = "vams-asset-bucket-test"
AUX = "aux-bucket"
ROOT = "a1/"
ENV = {"ASSET_STORAGE_TABLE_NAME": "asset-table", "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME": "buckets-table",
       "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table", "ASSET_AUXILIARY_BUCKET_NAME": AUX,
       "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME": "executions",
       "DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB": "64",
       "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR": "false",
       "ASSET_DATA_CATALOG_GLUE_DATABASE": "vams_data_catalog_test", "ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL": "",
       "DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS": "600", "DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED": "true"}


def create_executions_table():
    client = boto3.client("dynamodb", region_name="us-east-1")
    client.create_table(
        TableName="executions", BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "workflowExecutionId", "AttributeType": "S"},
                              {"AttributeName": "workflowDatabaseId:workflowId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                   {"AttributeName": "workflowDatabaseId:workflowId", "KeyType": "RANGE"}])
    return boto3.resource("dynamodb", region_name="us-east-1").Table("executions")


class Pipeline:
    """One moto world and the handlers wired to it. Create inside ``mock_aws``."""

    def __init__(self, env: Optional[Dict[str, str]] = None):
        self.env = dict(ENV, **(env or {}))
        self.raw = create_versioned_bucket(BUCKET)
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=AUX)
        self.assets = create_asset_table("asset-table")
        self.buckets = create_buckets_table("buckets-table")
        self.states = create_state_table("state-table")
        self.executions = create_executions_table()
        self.sqs_client = boto3.client("sqs", region_name="us-east-1")
        self.queue = self.sqs_client.create_queue(QueueName="asset-sync")["QueueUrl"]
        self.env["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"] = self.queue
        self.s3 = SpyS3(self.raw)
        self.glue = FakeGlue()
        self.keys = load_local("dataCatalogKeys")
        self.handlers: Dict[str, Any] = {}
        for stem in ("catalogGate", "resolveSchema", "claimAndRoute", "extractFile", "commitCatalog",
                     "writeReport", "pipelineEnd"):
            path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), f"{stem}.py")
            if os.path.isfile(path):
                self.handlers[stem] = self._wire(load_handler(stem, self.env))
        self.assets.put_item(Item={"databaseId": "db1", "assetId": "a1", "bucketId": "b1",
                                   "assetLocation": {"Key": ROOT}, "assetCapabilities": ["dataCatalogued"]})
        self.buckets.put_item(Item={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/",
                                    "bucketName": BUCKET, "baseAssetsPrefix": "/"})

    def _wire(self, module):
        for name, value in (("s3", self.s3), ("state_table", self.states), ("asset_table", self.assets),
                            ("assets_table", self.assets), ("buckets_table", self.buckets),
                            ("executions_table", self.executions), ("glue", self.glue),
                            ("sqs", self.sqs_client)):
            if hasattr(module, name):
                setattr(module, name, value)
        if hasattr(module, "sfn"):
            module.sfn = mock.MagicMock()
        return module

    def put(self, relative_key: str, body: bytes) -> str:
        return self.raw.put_object(Bucket=BUCKET, Key=self.keys.object_key(ROOT, relative_key), Body=body)["VersionId"]

    def initial_state(self, execution: str, relative_key: str = "/", version: str = "",
                      context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return {"databaseId": "db1", "assetId": "a1", "bucketId": "b1", "relativeFileKey": relative_key,
                "inputVersionId": version, "assetRootS3Key": ROOT, "excludeLocations": [],
                "auxRunPrefix": f"s3://{AUX}/pipelines/system-asset-data-catalog/{execution}/",
                "outputS3AssetResultsPath": f"s3://{AUX}/pipelines/system-asset-data-catalog/{execution}/results/",
                "workflowExecutionId": execution, "changeUserId": "u1", "externalSfnTaskToken": "tok",
                "inputConfigurationS3Location": "", "systemExecutionContext": context, "startedAt": 1}

    # -- the machine -----------------------------------------------------------------------------------------
    def gate_and_resolve(self, execution: str, **kwargs) -> Dict[str, Any]:
        state = self.handlers["catalogGate"].lambda_handler(self.initial_state(execution, **kwargs), None)
        if "outcome" in state:
            return state
        return self.handlers["resolveSchema"].lambda_handler(state, None)

    def map(self, state: Dict[str, Any], skip: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Each planned item through the Map child, with ``skip`` naming relative keys whose child the test leaves
        out (an aborted run)."""
        if not state.get("itemCount"):
            return []
        items = json.loads(self.raw.get_object(Bucket=AUX, Key=state["planKey"])["Body"].read())
        entries = []
        results = []
        for item in items:
            if skip and item["relativeFileKey"] in skip:
                continue
            child = {"item": item, "run": state["run"], "databaseId": state["databaseId"],
                     "assetId": state["assetId"], "changeUserId": state.get("changeUserId"),
                     "workflowExecutionId": state["workflowExecutionId"], "auxRunPrefix": state["auxRunPrefix"],
                     "schema": state["schema"]}
            routed = self.handlers["claimAndRoute"].lambda_handler(child, None)
            route = routed["route"]
            ids = {"relativeFileKey": item["relativeFileKey"], "versionId": item["versionId"]}
            if route == "lambda":
                result = self.handlers["extractFile"].lambda_handler(routed, None)
            elif route == "tooLarge":
                result = dict(ids, status="skipped", reason="fileTooLargeForLambda")
            elif route == "skippedClaimed":
                result = dict(ids, status="skipped", reason="skippedClaimed")
            else:
                result = dict(ids, status="failed", reason="extractRouteUnknown")
            results.append(result)
            entries.append({"Input": json.dumps({"item": item}), "Output": json.dumps(result, default=str),
                            "Status": "SUCCEEDED"})
        prefix = state["mapResultKeyPrefix"] + f"{uuid.uuid4()}/"
        self.raw.put_object(Bucket=AUX, Key=prefix + "SUCCEEDED_0.json", Body=json.dumps(entries))
        self.raw.put_object(Bucket=AUX, Key=prefix + "manifest.json", Body=json.dumps(
            {"DestinationBucket": AUX, "ResultFiles": {"SUCCEEDED": [{"Key": prefix + "SUCCEEDED_0.json", "Size": 1}],
                                                       "FAILED": [], "PENDING": []}}))
        return results

    def commit(self, state: Dict[str, Any], retry: int = 0) -> Dict[str, Any]:
        return self.handlers["commitCatalog"].lambda_handler({"state": state, "retryCount": retry}, None)

    def report(self, state: Dict[str, Any]) -> Dict[str, Any]:
        return self.handlers["writeReport"].lambda_handler(state, None)

    def run(self, execution: str, report: bool = False, **kwargs) -> Dict[str, Any]:
        state = self.gate_and_resolve(execution, **kwargs)
        if "outcome" not in state:
            self.map(state)
            state = self.commit(state)
        if report and "writeReport" in self.handlers:
            state = self.report(state)
        return state

    # -- reads -----------------------------------------------------------------------------------------------
    def record(self) -> Dict[str, Any]:
        return self.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                    ConsistentRead=True).get("Item")

    def rows(self, prefix: str) -> List[Dict[str, Any]]:
        from boto3.dynamodb.conditions import Key
        return self.states.query(KeyConditionExpression=Key("databaseId:assetId").eq("db1:a1")
                                 & Key("recordKey").begins_with(prefix), ConsistentRead=True)["Items"]

    def aux_json(self, uri: str):
        key = uri.split(f"s3://{AUX}/", 1)[1]
        return json.loads(self.raw.get_object(Bucket=AUX, Key=key)["Body"].read())

    def latest(self, prefix: str) -> List[Dict[str, Any]]:
        return self.raw.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents") or []
