# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The moto world of the bucket table populator's adoption tests (#1735), shared by the adoption, rollback,
history and caller tests: the buckets table and the asset table from the CDK storage stack's definitions, the
populator run as CloudFormation runs it (`Populator` for one request, `Deployments` across forward deploys and
a rollback), the registration routes on the same table (`routes_and_deployment`), and the rows and entries
the cases start from. A support module, not a test file: pytest does not collect it."""

import contextlib
import json
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, world
from backend.tests.handlers.compliance import _cdkTables

REGION = "us-east-1"
ACCOUNT = "123456789012"  # public-text: fixture
BUCKET = "team-data"
ASSET_TABLE = "populator-asset-table"
RUNTIME_ID = "22222222-2222-4222-8222-222222222222"
# The function's switch variable (the construct sets it); named here so the cases also run against a
# handler from before the guard, which ignores it.
SWITCH_ENV = "RUNTIME_BUCKET_REGISTRATION_ENABLED"


def _configured(prefix: str, **extra) -> Dict[str, Any]:
    entry = {"bucketName": BUCKET, "prefix": prefix, "bucketRegion": REGION, "isDefault": True,
             "tagSyncedObjects": True, "defaultSyncDatabaseId": "configured-db",
             "assetLayout": "{databaseId}/{assetId}", "layoutExplicit": False}
    entry.update(extra)
    return entry


def _runtime_row(bucket_id: str = RUNTIME_ID, prefix: str = "projects/", status: str = "active",
                 **extra) -> Dict[str, Any]:
    row = bucket_row(bucket_id, BUCKET, prefix, source="runtime", status=status, bucketRegion=REGION,
                     bucketAccountId=ACCOUNT, defaultSyncDatabaseId="runtime-db", assetLayout="{assetId}",
                     layoutExplicit=True, isDefault=False, createdBy="bucket-admin",
                     registeredAt="2026-12-01T00:00:00+00:00",
                     validation={"runId": "run-1", "state": "passed"},
                     transitions=[{"at": "2026-12-01T00:00:00+00:00", "from": "none", "to": "runtime:pending",
                                   "by": "bucket-admin"}])
    row.update(extra)
    return row


class Populator:
    """Runs the table populator on the moto buckets table `table_name` (S3 and the asset table on moto)."""

    def __init__(self, table_name: str):
        self.table_name = table_name
        self.audit = MagicMock(name="log_action")

    def run(self, buckets: List[Dict[str, Any]], request_type: str = "Update", enabled: Optional[str] = "true",
            stack_status: Optional[str] = None) -> Dict[str, Any]:
        properties = {"tableName": self.table_name, "buckets": json.dumps(buckets), "deploymentAccountId": ACCOUNT,
                      "assetTableName": ASSET_TABLE, "assetTableBucketIdIndex": "BucketIdGSI"}
        request = {"RequestType": request_type, "ResourceProperties": properties}
        environment = {} if enabled is None else {SWITCH_ENV: enabled}
        rollback = patch.object(populator, "is_rollback", lambda _event: stack_status == "UPDATE_ROLLBACK_IN_PROGRESS")
        with patch.object(populator, "dynamodb", boto3.resource("dynamodb", region_name=REGION)), \
                patch.object(populator, "s3_clients_by_region", {}), rollback, \
                patch.dict("os.environ", environment), patch.object(populator, "log_action", self.audit, create=True):
            try:
                return {"ok": True, "data": populator.lambda_handler(request, None)["Data"]}
            except Exception as error:  # noqa: BLE001 - the case reports what the handler raised
                return {"ok": False, "error": str(error)}

    def adoption_records(self):
        return [call for call in self.audit.call_args_list if call.args[1] == "bucketAdoptedByDeployment"]


def _prepare_aws(objects: Optional[List[str]] = None):
    """The asset table (with its bucketId index) and the bucket, versioned, holding `objects`."""
    resource = boto3.resource("dynamodb", region_name=REGION)
    resource.create_table(**_cdkTables.storage_tables()["dynamoTables/assetStorage"].create_table_kwargs(ASSET_TABLE))
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    for key in objects or []:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"x")


@contextlib.contextmanager
def deployment(rows: List[Dict[str, Any]], objects: Optional[List[str]] = None):
    """Yields (populator runner, buckets table): a moto buckets table from the CDK definition holding `rows`."""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        table_name = "populator-buckets-table"
        resource.create_table(
            **_cdkTables.storage_tables()["dynamoTables/s3AssetBucketsStorage"].create_table_kwargs(table_name))
        table = resource.Table(table_name)
        for row in rows:
            table.put_item(Item=row)
        _prepare_aws(objects)
        yield Populator(table_name), table


def _items(table) -> Dict[str, Dict[str, Any]]:
    return {item["bucketId"]: item for item in table.scan()["Items"]}


@contextlib.contextmanager
def routes_and_deployment(rows: List[Dict[str, Any]]):
    """The registration routes and the table populator on one moto buckets table."""
    enforcer = RuleEnforcer(allow_all())
    with world(service, enforcer) as (call, doubles, audit):
        table = doubles["s3AssetBucketsStorage"]
        for row in rows:
            table.put_item(Item=row)
        _prepare_aws()
        yield call, Populator(table.name), table


REGISTER = {"bucketName": BUCKET, "baseAssetsPrefix": "projects/", "bucketRegion": REGION,
            "defaultSyncDatabaseId": "team-db"}


def _properties(table_name: str, buckets: List[Dict[str, Any]], timestamp: str) -> Dict[str, Any]:
    return {"ServiceToken": "token", "tableName": table_name, "buckets": json.dumps(buckets),
            "deploymentAccountId": ACCOUNT, "assetTableName": ASSET_TABLE, "assetTableBucketIdIndex": "BucketIdGSI",
            "timestamp": timestamp}


class Deployments:
    """Runs the populator as CloudFormation does across deployments: each forward Update with its own
    timestamp, and the rollback of the last one with the previous properties as ResourceProperties."""

    def __init__(self, table_name: str):
        self.table_name = table_name
        self.audit = MagicMock(name="log_action")
        self.history: List[Dict[str, Any]] = []

    def _run(self, request: Dict[str, Any], rolling_back: bool) -> Dict[str, Any]:
        with patch.object(populator, "dynamodb", boto3.resource("dynamodb", region_name=REGION)), \
                patch.object(populator, "s3_clients_by_region", {}), \
                patch.object(populator, "is_rollback", lambda _event: rolling_back), \
                patch.dict("os.environ", {SWITCH_ENV: "true"}), \
                patch.object(populator, "log_action", self.audit, create=True):
            try:
                return {"ok": True, "data": populator.lambda_handler(request, None)["Data"]}
            except Exception as error:  # noqa: BLE001 - the case reports what the handler raised
                return {"ok": False, "error": str(error)}

    def forward(self, buckets: List[Dict[str, Any]], timestamp: str) -> Dict[str, Any]:
        properties = _properties(self.table_name, buckets, timestamp)
        request = {"RequestType": "Update", "ResourceProperties": properties,
                   "OldResourceProperties": self.history[-1] if self.history else {}}
        self.history.append(properties)
        return self._run(request, rolling_back=False)

    def roll_back(self) -> Dict[str, Any]:
        failed = self.history.pop()
        request = {"RequestType": "Update", "ResourceProperties": self.history[-1] if self.history else {},
                   "OldResourceProperties": failed}
        return self._run(request, rolling_back=True)

    def records(self, action: str):
        return [call for call in self.audit.call_args_list if call.args[1] == action]


DEFAULT_ID = "44444444-4444-4444-8444-444444444444"


def _default_row() -> Dict[str, Any]:
    return bucket_row(DEFAULT_ID, "vams-default", "/", source="static", isDefault=True, bucketRegion=REGION,
                      assetLayout="{assetId}")


DEFAULT_ENTRY = {"bucketName": "vams-default", "prefix": "/", "bucketRegion": REGION, "isDefault": True,
                 "defaultSyncDatabaseId": "team-db", "assetLayout": "{assetId}", "layoutExplicit": True}


def _projects_entry() -> Dict[str, Any]:
    return _configured("projects/", isDefault=False)


def _projects_row(table) -> Dict[str, Any]:
    rows = [row for row in _items(table).values() if row["bucketName"] == BUCKET]
    assert len(rows) == 1, rows
    return rows[0]


def _chain(transitions):
    """The states the entries walk through, oldest first."""
    oldest_first = list(reversed(transitions))
    return [oldest_first[0]["from"]] + [entry["to"] for entry in oldest_first]
