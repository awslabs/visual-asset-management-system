# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Moving a registration between run time and the deployment configuration (#1735 WP1.7, WP1.8), on
moto tables built from the CDK storage stack's definitions, with the table populator
(`crPopulateS3AssetBucketsTable.lambda_handler`) and the registration routes (`bucketService`) on the
same buckets table.

What each class pins:
- a configured bucket and prefix adopts the run-time registration of that location in any state: one
  row, the same bucketId, `source` static, the run-time attributes removed, `adoptedAt` and a
  `transitions` entry set, the stored layout kept, one system audit record, the report output;
- a configuration registration removed by a deployment and registered at run time keeps its bucketId,
  and so does the run-time registration adopted back;
- an overlap that is not the same location is refused both ways (deployment and route);
- a deployment and a route acting on one location at the same time: the conditional writes let exactly
  one of them win;
- with run-time registration turned off, a deployment is refused while a run-time registration that the
  configuration does not name is active (read only; not on a rollback or a Delete).
"""

import contextlib
import json
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, event, world
from backend.tests.handlers.compliance import _cdkTables

REGION = "us-east-1"
ACCOUNT = "123456789012"  # public-text: fixture
BUCKET = "team-data"
ASSET_TABLE = "populator-asset-table"
RUNTIME_ID = "22222222-2222-4222-8222-222222222222"
OTHER_ID = "33333333-3333-4333-8333-333333333333"
SWITCH_OFF_TEXT = "run-time bucket registration"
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


@pytest.mark.unit
class TestAdoption:
    def test_a_configured_location_adopts_the_runtime_registration_with_its_bucket_id(self):
        # Files are already under the prefix: the adopted pair is a stored registration, so the non-empty
        # prefix check does not refuse it and its stored layout is kept.
        with deployment([_runtime_row()], objects=["projects/asset-1/model.glb"]) as (deploy, table):
            result = deploy.run([_configured("projects/")])
            items = _items(table)
        assert result["ok"] is True, result
        assert list(items) == [RUNTIME_ID]
        row = items[RUNTIME_ID]
        assert row["source"] == "static" and row["isDefault"] is True
        for removed in ("status", "validation", "retired", "retiredAt", "retiredBy"):
            assert removed not in row
        assert row["assetLayout"] == "{assetId}"
        assert row["defaultSyncDatabaseId"] == "configured-db"
        assert row["adoptedAt"]
        assert row["transitions"][0] == {"at": row["adoptedAt"], "from": "runtime:active", "to": "static:active",
                                         "by": "deployment"}
        assert row["transitions"][1]["to"] == "runtime:pending"
        assert row["createdBy"] == "bucket-admin" and row["registeredAt"]
        assert result["data"]["AdoptedRegistrations"] == (
            f"{RUNTIME_ID} ({BUCKET} prefix projects/, was runtime:active, fallback database runtime-db replaced "
            "by configured-db)")
        records = deploy.adoption_records()
        assert len(records) == 1
        assert records[0].kwargs["entity_type"] == "bucket" and records[0].kwargs["entity_id"] == RUNTIME_ID
        assert records[0].kwargs["previous"]["state"] == "active"
        assert records[0].kwargs["changes"]["source"] == "static"

    def test_a_configured_prefix_with_a_leading_slash_is_the_same_location(self):
        with deployment([_runtime_row()]) as (deploy, table):
            result = deploy.run([_configured("/projects/")])
            items = _items(table)
        assert result["ok"] is True, result
        assert list(items) == [RUNTIME_ID]
        assert items[RUNTIME_ID]["source"] == "static"

    @pytest.mark.parametrize("state", [
        {"status": "pending"},
        {"status": "disabled"},
        {"status": "disabled", "retired": True, "retiredAt": "2026-12-02T00:00:00+00:00", "retiredBy": "bucket-admin"},
    ], ids=["pending", "disabled", "deleted"])
    def test_a_registration_is_adopted_in_any_state_and_answers_lookups_again(self, state):
        with deployment([_runtime_row(**state)]) as (deploy, table):
            result = deploy.run([_configured("projects/")])
            row = _items(table)[RUNTIME_ID]
        assert result["ok"] is True, result
        assert row["source"] == "static"
        for removed in ("status", "retired", "retiredAt", "retiredBy"):
            assert removed not in row
        expected_from = "runtime:disconnected" if state.get("retired") else "runtime:" + state["status"]
        assert row["transitions"][0]["from"] == expected_from

    def test_every_runtime_row_of_the_location_is_adopted_into_one_group(self):
        # A run-time row made at the same time as a deployment that wrote the configuration's row: the next
        # deployment keeps both rows, one answering lookups, the other naming it (#1899).
        static = bucket_row(OTHER_ID, BUCKET, "projects/", source="static", isDefault=True, bucketRegion=REGION,
                            assetLayout="{assetId}")
        with deployment([static, _runtime_row(status="pending")]) as (deploy, table):
            result = deploy.run([_configured("projects/")])
            items = _items(table)
        assert result["ok"] is True, result
        assert sorted(items) == sorted([RUNTIME_ID, OTHER_ID])
        assert all(item["source"] == "static" for item in items.values())
        primaries = [item for item in items.values() if not item.get("duplicateOfBucketId")]
        assert len(primaries) == 1
        assert sum(1 for item in items.values() if item["isDefault"]) == 1
        assert len(deploy.adoption_records()) == 1

    def test_a_rollback_adopts_nothing(self):
        with deployment([_runtime_row()]) as (deploy, table):
            result = deploy.run([_configured("projects/")], stack_status="UPDATE_ROLLBACK_IN_PROGRESS")
            runtime = _items(table)[RUNTIME_ID]
        assert result["ok"] is True, result
        assert runtime["source"] == "runtime" and runtime["status"] == "active"
        assert deploy.adoption_records() == []

    def test_a_delete_leaves_the_runtime_registration_as_it_is(self):
        with deployment([_runtime_row()]) as (deploy, table):
            result = deploy.run([_configured("projects/")], request_type="Delete", enabled="false")
            runtime = _items(table)[RUNTIME_ID]
        assert result["ok"] is True
        assert result["data"]["AdoptedRegistrations"] == ""
        assert runtime["source"] == "runtime" and runtime["status"] == "active"


@pytest.mark.unit
class TestOverlapAcrossKinds:
    @pytest.mark.parametrize("configured,stored", [
        ("/projects/team1/", "projects/"),
        ("projects/", "projects/team1/"),
        ("/", "projects/"),
    ], ids=["nestedInRuntime", "containsRuntime", "rootOverRuntime"])
    def test_a_configured_prefix_that_overlaps_a_runtime_registration_fails_the_deployment(self, configured, stored):
        with deployment([_runtime_row(prefix=stored)]) as (deploy, table):
            result = deploy.run([_configured(configured)])
            items = _items(table)
        assert result["ok"] is False
        assert f"of the stored registration {RUNTIME_ID} (added at run time)" in result["error"]
        assert items[RUNTIME_ID]["source"] == "runtime" and len(items) == 1
        assert deploy.adoption_records() == []


@contextlib.contextmanager
def routes_and_deployment(rows: List[Dict[str, Any]]):
    """The registration routes and the table populator on one moto buckets table."""
    enforcer = RuleEnforcer(allow_all())
    with world(service, enforcer) as (call, doubles, audit):
        doubles["databaseStorage"].put_item(Item={"databaseId": "team-db", "description": "db"})
        table = doubles["s3AssetBucketsStorage"]
        for row in rows:
            table.put_item(Item=row)
        _prepare_aws()
        yield call, Populator(table.name), table


REGISTER = {"bucketName": BUCKET, "baseAssetsPrefix": "projects/", "bucketRegion": REGION,
            "defaultSyncDatabaseId": "team-db"}


@pytest.mark.unit
class TestBothDirections:
    def test_a_static_registration_removed_registered_at_run_time_and_configured_again_keeps_its_bucket_id(self):
        default = bucket_row(OTHER_ID, "vams-default", "/", source="static", isDefault=True, bucketRegion=REGION)
        static = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="static", isDefault=False,
                            bucketRegion=REGION, assetLayout="{assetId}")
        with routes_and_deployment([default, static]) as (call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            default_entry = {"bucketName": "vams-default", "prefix": "/", "bucketRegion": REGION, "isDefault": True,
                             "defaultSyncDatabaseId": "team-db", "assetLayout": "{assetId}", "layoutExplicit": True}
            removed = deploy.run([default_entry])
            retired = _items(table)[RUNTIME_ID]
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _items(table)[RUNTIME_ID]
            adopted_back = deploy.run([default_entry, _configured("projects/", isDefault=False)])
            final = _items(table)
            # A route on the adopted row now refuses: it is a configuration row again.
            refused_status, refused = call(event("POST", "/buckets/register",
                                                 body={**REGISTER, "baseAssetsPrefix": "projects/team1/"}))
        assert removed["ok"] is True and retired["retired"] is True
        assert status == 200 and body["revived"] is True and body["bucket"]["bucketId"] == RUNTIME_ID
        assert revived["source"] == "runtime" and revived["status"] == "pending" and "retired" not in revived
        assert adopted_back["ok"] is True, adopted_back
        assert sorted(final) == sorted([OTHER_ID, RUNTIME_ID])
        assert final[RUNTIME_ID]["source"] == "static" and "status" not in final[RUNTIME_ID]
        assert final[RUNTIME_ID]["assetLayout"] == "{assetId}"
        assert [entry["to"] for entry in final[RUNTIME_ID]["transitions"][:2]] == ["static:active", "runtime:pending"]
        assert (refused_status, refused["message"]) == (400, service.MSG_STATIC)


class _Interleaved:
    """A buckets table whose first write of a given kind lets another actor act first (`hook`), as if that
    actor's request landed between this one's read and its write."""

    def __init__(self, table, method: str, hook, when=lambda kwargs: True):
        self._table = table
        self._method = method
        self._hook = hook
        self._when = when
        self._done = False

    def __getattr__(self, name):
        target = getattr(self._table, name)
        if name != self._method:
            return target

        def wrapped(**kwargs):
            if not self._done and self._when(kwargs):
                self._done = True
                self._hook()
            return target(**kwargs)

        return wrapped


@pytest.mark.unit
class TestDeploymentAndRouteAtTheSameTime:
    def test_a_pending_registration_removed_while_the_deployment_adopts_it_leaves_one_new_row(self):
        with deployment([_runtime_row(status="pending")]) as (deploy, table):
            resource = boto3.resource("dynamodb", region_name=REGION)
            real = resource.Table(table.name)

            def route_removes():
                real.delete_item(Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": f"{BUCKET}:projects/"})

            resource_double = MagicMock(name="dynamodb")
            resource_double.Table.side_effect = lambda name: (
                _Interleaved(real, "update_item", route_removes,
                             lambda kwargs: kwargs.get("ConditionExpression") == "attribute_exists(bucketId)")
                if name == table.name else resource.Table(name))
            with patch.object(populator, "dynamodb", resource_double), \
                    patch.object(populator, "s3_clients_by_region", {}), \
                    patch.object(populator, "is_rollback", lambda _event: False), \
                    patch.dict("os.environ", {SWITCH_ENV: "true"}), \
                    patch.object(populator, "log_action", deploy.audit, create=True):
                data = populator.lambda_handler(
                    {"RequestType": "Update", "ResourceProperties": {
                        "tableName": table.name, "buckets": json.dumps([_configured("projects/")]),
                        "deploymentAccountId": ACCOUNT}}, None)["Data"]
            items = _items(table)
        # The adoption's condition failed, so the pair was written as new: exactly one row, a new bucketId.
        assert len(items) == 1 and RUNTIME_ID not in items
        row = next(iter(items.values()))
        assert row["source"] == "static" and row["assetLayout"] == "{databaseId}/{assetId}"
        # The new row's history starts with its creation by the deployment (no adoption entry).
        assert [(entry["from"], entry["to"], entry["by"]) for entry in row["transitions"]] == [
            ("none", "static:active", "deployment")]
        assert data["AdoptedRegistrations"] == ""
        assert deploy.adoption_records() == []

    def test_a_route_write_on_a_row_the_deployment_adopted_meanwhile_is_refused(self):
        with routes_and_deployment([_runtime_row(status="active")]) as (call, deploy, table):
            read_row = _items(table)[RUNTIME_ID]
            assert deploy.run([_configured("projects/")])["ok"] is True
            # The route's write as it would send it for the row it read: conditional on run time and the
            # status read, so the adopted row is not changed.
            with pytest.raises(ClientError) as raised:
                table.update_item(Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": f"{BUCKET}:projects/"},
                                  UpdateExpression="SET #status = :disabled",
                                  ConditionExpression=service._runtime_condition(read_row),
                                  ExpressionAttributeNames={"#status": "status"},
                                  ExpressionAttributeValues={":disabled": "disabled"})
            row = _items(table)[RUNTIME_ID]
        assert raised.value.response["Error"]["Code"] == "ConditionalCheckFailedException"
        assert row["source"] == "static" and "status" not in row

    def test_a_registration_made_while_the_deployment_writes_the_same_pair_undoes_itself(self):
        static = bucket_row(OTHER_ID, BUCKET, "projects/", source="static", isDefault=True, bucketRegion=REGION)
        with routes_and_deployment([]) as (call, deploy, table):
            real_table = service.buckets_table

            def deployment_writes():
                real_table.put_item(Item=static)

            with patch.object(service, "buckets_table", _Interleaved(real_table, "put_item", deployment_writes)):
                status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(table)
        assert (status, body["message"]) == (409, service.MSG_CONCURRENT)
        assert list(items) == [OTHER_ID]


@pytest.mark.unit
class TestSwitchOffGuard:
    def test_a_deployment_with_the_switch_off_is_refused_while_a_runtime_registration_is_active(self):
        other = _runtime_row(OTHER_ID, prefix="other/", status="active")
        with deployment([_runtime_row(), other]) as (deploy, table):
            before = _items(table)
            result = deploy.run([_configured("configured/")], enabled="false")
            after = _items(table)
        assert result["ok"] is False
        assert result["error"].startswith("Configuration Error: 2 run-time bucket registrations are active")
        assert "Disable or delete the run-time registrations first" in result["error"]
        assert "keep app.assetBuckets.runtimeRegistration.enabled true" in result["error"]
        # Read only: nothing was written.
        assert after == before

    def test_an_adopted_registration_does_not_count(self):
        with deployment([_runtime_row()]) as (deploy, table):
            result = deploy.run([_configured("projects/")], enabled="false")
            row = _items(table)[RUNTIME_ID]
        assert result["ok"] is True, result
        assert row["source"] == "static"

    @pytest.mark.parametrize("state", [
        {"status": "pending"}, {"status": "disabled"},
        {"status": "disabled", "retired": True, "retiredAt": "2026-12-02T00:00:00+00:00"},
    ], ids=["pending", "disabled", "deleted"])
    def test_a_runtime_registration_that_is_not_active_does_not_block(self, state):
        with deployment([_runtime_row(prefix="other/", **state)]) as (deploy, _table):
            result = deploy.run([_configured("configured/")], enabled="false")
        assert result["ok"] is True, result

    @pytest.mark.parametrize("options", [
        {"enabled": "true"}, {"enabled": "false", "stack_status": "UPDATE_ROLLBACK_IN_PROGRESS"},
        {"enabled": "false", "request_type": "Delete"},
    ], ids=["switchOn", "rollback", "delete"])
    def test_the_guard_applies_only_to_a_forward_deployment_with_the_switch_off(self, options):
        with deployment([_runtime_row(prefix="other/")]) as (deploy, _table):
            result = deploy.run([_configured("configured/")], **options)
        assert result["ok"] is True, result
        assert SWITCH_OFF_TEXT not in json.dumps(result)

    def test_a_deployment_without_runtime_registrations_is_not_affected(self):
        with deployment([]) as (deploy, _table):
            result = deploy.run([_configured("configured/")], enabled=None)
        assert result["ok"] is True, result
