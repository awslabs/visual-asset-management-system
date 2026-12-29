# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs the asset buckets table populator (`handlers/buckets/crPopulateS3AssetBucketsTable.py`) against
recording fakes of the buckets table, the asset table, AWS CloudFormation and Amazon S3, and returns what
it did: the rows after the run, every table call, every DescribeStacks and ListObjectVersions call, and
the handler's answer or the text of the exception it raised.

The fakes record call shapes a moto table does not expose (a merge write rather than a whole-item put, a
scan per page, no scan of the asset table). The cases that need DynamoDB's own condition handling run on
moto tables instead (`test_crPopulateS3AssetBucketsTable_adoption.py`).
"""

import json
import re
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator

SORT_KEY = "bucketName:baseAssetsPrefix"
STACK_ID = "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-storage/aaaa"  # public-text: fixture
PARENT_ID = "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core/bbbb"  # public-text: fixture


def client_error(code: str, operation: str, status: Optional[int] = None, message: str = "") -> ClientError:
    response: Dict[str, Any] = {"Error": {"Code": code, "Message": message}}
    if status is not None:
        response["ResponseMetadata"] = {"HTTPStatusCode": status}
    return ClientError(response, operation)


def apply_update(item, expression, names, values):
    """Apply a `SET #a = :a, ... [REMOVE #b, ...]` update expression to an item, as DynamoDB does."""
    set_part, _, remove_part = expression.partition(" REMOVE ")
    if not set_part.startswith("SET "):
        raise AssertionError(f"unexpected update expression: {expression}")
    # Split on the commas between assignments, not the one inside if_not_exists(...).
    for assignment in re.split(r", (?![^()]*\))", set_part[len("SET "):]):
        name, value = assignment.split(" = ")
        if value.startswith("if_not_exists("):
            # `#a = if_not_exists(#a, :a)`: the stored value wins.
            placeholder = value[len("if_not_exists("):-1].split(" ")[-1]
            if names[name] not in item:
                item[names[name]] = values[placeholder]
            continue
        item[names[name]] = values[value]
    for name in remove_part.split(", ") if remove_part else []:
        item.pop(names.get(name, name), None)


class FakeBucketsTable:
    """The buckets table: items keyed (bucketId, sort key), a scan served in pages of `page_size`."""

    def __init__(self, items, page_size=100):
        self.items = {(item["bucketId"], item[SORT_KEY]): dict(item) for item in items}
        self.page_size = page_size
        self.calls: List[Dict[str, Any]] = []

    def scan(self, **kwargs):
        self.calls.append({"op": "scan", "start": kwargs.get("ExclusiveStartKey")})
        ordered = sorted(self.items)
        start = 0
        if kwargs.get("ExclusiveStartKey"):
            start_key = kwargs["ExclusiveStartKey"]
            start = ordered.index((start_key["bucketId"], start_key[SORT_KEY])) + 1
        page = ordered[start:start + self.page_size]
        response = {"Items": [dict(self.items[key]) for key in page]}
        if start + self.page_size < len(ordered):
            last = page[-1]
            response["LastEvaluatedKey"] = {"bucketId": last[0], SORT_KEY: last[1]}
        return response

    def put_item(self, Item, **kwargs):
        # Recorded so a case can tell a whole-item replace from a merge of the owned fields.
        self.calls.append({"op": "put", "bucketId": Item["bucketId"], "sortKey": Item[SORT_KEY]})
        self.items[(Item["bucketId"], Item[SORT_KEY])] = dict(Item)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues,
                    ConditionExpression=None):
        # A conditional update is the retire update (the row must still exist); an unconditional one is
        # the merge write of a configured row, which creates the row when it is missing.
        op = "retire" if ConditionExpression else "write"
        self.calls.append({"op": op, "bucketId": Key["bucketId"], "sortKey": Key[SORT_KEY]})
        key = (Key["bucketId"], Key[SORT_KEY])
        if key not in self.items:
            if ConditionExpression:
                raise client_error("ConditionalCheckFailedException", "UpdateItem")
            self.items[key] = {"bucketId": Key["bucketId"], SORT_KEY: Key[SORT_KEY]}
        apply_update(self.items[key], UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)

    def delete_item(self, **kwargs):
        self.calls.append({"op": "delete"})
        raise AssertionError("the populator never deletes a registration row")


class FakeAssetTable:
    """The asset table: only Query on the bucketId index is served; anything else fails the case."""

    def __init__(self, referenced, fail=False):
        self.referenced = set(referenced)
        self.fail = fail
        self.calls: List[Dict[str, Any]] = []

    def query(self, IndexName, KeyConditionExpression, Limit=None):
        key, value = KeyConditionExpression.get_expression()["values"]
        self.calls.append({"index": IndexName, "key": key.name, "value": value, "limit": Limit})
        if self.fail:
            raise client_error("AccessDeniedException", "Query")
        return {"Items": [{"bucketId": value, "assetId": "a1"}] if value in self.referenced else []}

    def scan(self, **kwargs):
        raise AssertionError("the populator never scans the asset table")


class FakeCloudFormation:
    """DescribeStacks of the stack holding the resource (nested, its ParentId the core stack) and of its
    parent. `statuses` maps a stack id to its status; `error` makes every call raise."""

    def __init__(self, statuses, error=None, nested=True):
        self.statuses = statuses
        self.error = error
        self.nested = nested
        self.calls: List[str] = []

    def describe_stacks(self, StackName):
        self.calls.append(StackName)
        if self.error:
            raise client_error(self.error, "DescribeStacks")
        stack = {"StackId": StackName, "StackStatus": self.statuses[StackName]}
        if StackName == STACK_ID and self.nested:
            stack.update({"ParentId": PARENT_ID, "RootId": PARENT_ID})
        return {"Stacks": [stack]}


class FakeS3:
    """`listing` maps a bucket name to the keys of its stored object versions and delete markers
    ({"versions": [...], "deleteMarkers": [...]}); `list_errors` maps a bucket name to the error code
    ListObjectVersions raises for it. `accelerate` is the GetBucketAccelerateConfiguration answer (or the
    exception it raises). The call lists are shared by every client the harness hands out."""

    def __init__(self, region, listing, list_errors, list_calls, versioning_error, accelerate,
                 accelerate_calls):
        self.region = region
        self.listing = listing or {}
        self.list_errors = list_errors or {}
        self.list_calls = list_calls
        self.versioning_error = versioning_error
        self.accelerate = accelerate
        self.accelerate_calls = accelerate_calls

    def get_bucket_versioning(self, Bucket):
        if self.versioning_error:
            raise client_error(self.versioning_error, "GetBucketVersioning")
        return {"Status": "Enabled"}

    def get_bucket_accelerate_configuration(self, Bucket):
        self.accelerate_calls.append({"region": self.region, "bucket": Bucket})
        if isinstance(self.accelerate, Exception):
            raise self.accelerate
        return self.accelerate

    def list_object_versions(self, **kwargs):
        self.list_calls.append(dict(kwargs))
        bucket_name = kwargs["Bucket"]
        if bucket_name in self.list_errors:
            raise client_error(self.list_errors[bucket_name], "ListObjectVersions")
        prefix = kwargs.get("Prefix", "")
        stored = self.listing.get(bucket_name, {})
        versions = [{"Key": key} for key in stored.get("versions", []) if key.startswith(prefix)]
        markers = [{"Key": key} for key in stored.get("deleteMarkers", []) if key.startswith(prefix)]
        limit = kwargs.get("MaxKeys", 1000)
        response = {"Versions": versions[:limit]} if versions else {}
        if markers and len(versions) < limit:
            response["DeleteMarkers"] = markers[:limit - len(versions)]
        return response


def row(bucket_id, name, prefix, sort_prefix=None, **extra):
    item = {
        "bucketId": bucket_id,
        SORT_KEY: f"{name}:{prefix if sort_prefix is None else sort_prefix}",
        "bucketName": name,
        "baseAssetsPrefix": prefix,
        "isDefault": False,
    }
    item.update(extra)
    return item


def bucket(name, prefix, default=False, **extra):
    entry = {"bucketName": name, "prefix": prefix, "bucketRegion": "us-east-1", "isDefault": default,
             "tagSyncedObjects": True}
    entry.update(extra)
    return entry


ROW_FIELDS = ("baseAssetsPrefix", "isDefault", "retired", "retiredAt", "duplicateOfBucketId", "source",
              "defaultSyncDatabaseId", "bucketKmsKeyArn", "isAccelerated", "assetLayout", "layoutExplicit",
              "autoCreateAssets", "autoCreateDatabases", "tagSyncedObjects")


def run_case(stored, buckets, request_type="Update", referenced=(), asset_fail=False, page_size=100,
             with_asset_table=True, timestamp=None, old_timestamp=None, stack_status="UPDATE_IN_PROGRESS",
             parent_status="UPDATE_IN_PROGRESS", stack_error=None, nested=True, with_stack_id=True,
             listing=None, list_errors=None, deployment_account="111111111111", versioning_error=None,
             accelerate=None, runtime_registration_enabled=None):
    """Run `lambda_handler` once. `versioning_error`: the error code GetBucketVersioning raises.
    `timestamp` / `old_timestamp`: the synth timestamps of ResourceProperties and OldResourceProperties.
    `stack_status` / `parent_status`: what DescribeStacks answers for the stack holding the resource and
    for its parent; `stack_error`: the error code every DescribeStacks call raises instead. `listing` and
    `list_errors`: what ListObjectVersions answers per bucket. `accelerate`: the acceleration answer.
    `runtime_registration_enabled`: the function's switch variable (None leaves it unset)."""
    buckets_table = FakeBucketsTable(stored, page_size)
    asset_table = FakeAssetTable(referenced, asset_fail)
    cloudformation = FakeCloudFormation({STACK_ID: stack_status, PARENT_ID: parent_status}, stack_error, nested)
    client_configs: List[Dict[str, Any]] = []
    list_calls: List[Dict[str, Any]] = []
    accelerate_calls: List[Dict[str, Any]] = []
    audit = MagicMock(name="log_action")

    def make_client(service, region_name=None, config=None, **kwargs):
        if service == "cloudformation":
            client_configs.append({"service": service, "config": {"retries": config.retries} if config else None})
            return cloudformation
        return FakeS3(region_name, listing, list_errors, list_calls, versioning_error,
                      {"Status": "Enabled"} if accelerate is None else accelerate, accelerate_calls)

    resource = MagicMock(name="dynamodb")
    resource.Table.side_effect = lambda name: asset_table if name == "assets" else buckets_table
    boto3_double = MagicMock(name="boto3")
    boto3_double.client.side_effect = make_client

    properties = {"tableName": "buckets", "buckets": json.dumps(buckets)}
    if deployment_account:
        properties["deploymentAccountId"] = deployment_account
    if with_asset_table:
        properties.update({"assetTableName": "assets", "assetTableBucketIdIndex": "BucketIdGSI"})
    if timestamp:
        properties["timestamp"] = timestamp
    event = {"RequestType": request_type, "ResourceProperties": properties}
    if with_stack_id:
        event["StackId"] = STACK_ID
    if old_timestamp:
        event["OldResourceProperties"] = {"timestamp": old_timestamp}

    environment = {}
    if runtime_registration_enabled is not None:
        environment["RUNTIME_BUCKET_REGISTRATION_ENABLED"] = runtime_registration_enabled
    outcome: Dict[str, Any] = {"ok": True, "error": None, "errorType": None, "data": None}
    with patch.object(populator, "dynamodb", resource), patch.object(populator, "boto3", boto3_double), \
            patch.object(populator, "s3_clients_by_region", {}), \
            patch.dict("os.environ", environment), \
            patch.object(populator, "log_action", audit, create=True):
        try:
            outcome["data"] = populator.lambda_handler(event, None).get("Data")
        except Exception as error:  # noqa: BLE001 - the harness reports whatever the handler raised
            outcome = {"ok": False, "error": str(error), "errorType": type(error).__name__, "data": None}
    outcome["rows"] = sorted(
        ({"bucketId": item["bucketId"], "sortKey": item[SORT_KEY],
          **{field: item.get(field) for field in ROW_FIELDS}}
         for item in buckets_table.items.values()),
        key=lambda r: (r["bucketId"], r["sortKey"]),
    )
    # Every stored item as it is after the run, for the cases that check an attribute the populator
    # does not own is left in place.
    outcome["items"] = {item["bucketId"] + "|" + item[SORT_KEY]: item for item in buckets_table.items.values()}
    outcome["calls"] = buckets_table.calls
    outcome["assetCalls"] = asset_table.calls
    outcome["describeStacks"] = cloudformation.calls
    outcome["cloudformationClients"] = client_configs
    outcome["listCalls"] = list_calls
    outcome["accelerateCalls"] = accelerate_calls
    outcome["audit"] = audit
    return outcome


def writes(result):
    """The merge writes of configured rows."""
    return [call for call in result["calls"] if call["op"] == "write"]


def retires(result):
    """The retire updates."""
    return [call for call in result["calls"] if call["op"] == "retire"]


def puts(result):
    """Whole-item puts (never expected)."""
    return [call for call in result["calls"] if call["op"] == "put"]


def non_scan_calls(result):
    return [call for call in result["calls"] if call["op"] != "scan"]


def row_of(result, bucket_id):
    found = [entry for entry in result["rows"] if entry["bucketId"] == bucket_id]
    assert len(found) == 1, found
    return found[0]
