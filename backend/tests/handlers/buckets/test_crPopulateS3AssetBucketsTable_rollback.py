# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A deployment that adopted a run-time registration and then failed on another resource (#1735: the
rollback gives the registration back to run time), on moto tables built from the CDK storage stack's
definitions.

CloudFormation rolls the custom resource back with an Update whose ResourceProperties are the last
successful deployment's and whose OldResourceProperties are the failed one's. What each case pins:
- the rollback puts every row the failed deployment adopted back as it was at run time, with the same
  bucketId (source, status, validation, fallback database and KMS key restored; the adoption's own
  attributes removed; a `transitions` entry and a system audit record written), instead of retiring it;
- only the failed deployment's adoptions are reverted: a row adopted by an earlier deployment, one whose
  location the restored configuration names, and one changed after its adoption are left alone;
- a forward deployment records what the rollback needs, and keeps working as before;
- a registration adopted, then removed from the configuration and brought back at run time carries no
  attribute of that adoption: a rollback of another deployment leaves it alone, and the rollback of a later
  adoption puts it back as it was revived, not as the first adoption found it;
- a registration that was in use stays in use through the retire and the revive (the validation's layout
  check keeps its stored layout), and an adoption that was undone does not put a registration that was
  never enabled in use (its layout check still needs an empty prefix).
"""

import json
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import boto3
import pytest

from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_adoption import (
    ACCOUNT, ASSET_TABLE, REGION, REGISTER, RUNTIME_ID, SWITCH_ENV, _configured, _items, _runtime_row, deployment,
    routes_and_deployment)
from backend.tests.handlers.buckets._world import bucket_row, event
from backend.backend.common.bucketRegistrations import ever_active
from backend.backend.handlers.buckets import bucketValidation as validation
from backend.tests.handlers.buckets.test_bucketValidation import FakeS3

CONFIG_ID = "66666666-6666-4666-8666-666666666666"
OTHER_RUNTIME_ID = "77777777-7777-4777-8777-777777777777"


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


def _config_row(bucket_id: str = CONFIG_ID, bucket_name: str = "config-data") -> Dict[str, Any]:
    return bucket_row(bucket_id, bucket_name, "/", source="static", isDefault=True, bucketRegion=REGION,
                      assetLayout="{assetId}")


def _config_entry(bucket_name: str = "config-data") -> Dict[str, Any]:
    return {"bucketName": bucket_name, "prefix": "/", "bucketRegion": REGION, "isDefault": True,
            "tagSyncedObjects": True, "defaultSyncDatabaseId": "configured-db", "assetLayout": "{assetId}",
            "layoutExplicit": True}


def _prepare_config_bucket():
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket="config-data")
    s3.put_bucket_versioning(Bucket="config-data", VersioningConfiguration={"Status": "Enabled"})


def _runtime_entry(**extra):
    return _configured("projects/", isDefault=False, **extra)


@pytest.mark.unit
class TestRollbackRevertsTheFailedDeploymentsAdoptions:
    @pytest.mark.parametrize("status", ["active", "disabled", "pending"])
    def test_the_rollback_restores_the_runtime_registration_with_its_bucket_id(self, status):
        with deployment([_config_row(), _runtime_row(status=status)]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            assert deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")["ok"]
            before = _items(table)[RUNTIME_ID]
            adopted = deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            assert adopted["ok"], adopted
            assert _items(table)[RUNTIME_ID]["source"] == "static"
            result = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert result["data"]["RevertedAdoptions"] == RUNTIME_ID
        assert result["data"]["RetiredRegistrations"] == ""
        # The run-time registration is as it was before the failed deployment, apart from its history.
        for field in set(before) | set(after):
            if field == "transitions":
                continue
            assert after.get(field) == before.get(field), field
        assert after["transitions"][0]["from"] == "static:active"
        assert after["transitions"][0]["to"] == f"runtime:{status}"
        assert after["transitions"][1]["to"] == "static:active"
        assert after["transitions"][2:] == before["transitions"]
        records = deploys.records("bucketAdoptionRolledBack")
        assert len(records) == 1 and records[0].kwargs["entity_id"] == RUNTIME_ID

    def test_a_deleted_runtime_registration_returns_to_deleted(self):
        runtime = _runtime_row(status="disabled", retired=True, retiredAt="2026-12-02T00:00:00+00:00",
                               retiredBy="bucket-admin")
        with deployment([_config_row(), runtime]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            result = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert after["source"] == "runtime" and after["retired"] is True and after["retiredBy"] == "bucket-admin"
        assert after["transitions"][0]["to"] == "runtime:disconnected"

    def test_the_adoption_records_what_the_rollback_needs(self):
        with deployment([_config_row(), _runtime_row()]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            row = _items(table)[RUNTIME_ID]
        assert row[populator.ADOPTED_BY_DEPLOYMENT_FIELD] == populator.deployment_identity(deploys.history[-1])
        undo = row[populator.ADOPTION_UNDO_FIELD]
        assert undo["values"]["source"] == "runtime" and undo["values"]["status"] == "active"
        assert undo["values"]["defaultSyncDatabaseId"] == "runtime-db"
        assert "adoptedAt" in undo["absent"]


@pytest.mark.unit
class TestRollbackLeavesOtherRowsAlone:
    def test_a_registration_adopted_by_an_earlier_deployment_stays_adopted(self):
        with deployment([_config_row(), _runtime_row()]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            # A later deployment that changes something else fails and rolls back to the adopting one.
            deploys.forward([_config_entry(), _runtime_entry(tagSyncedObjects=False)], "2026-12-22T00:00:00Z")
            result = deploys.roll_back()
            row = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert result["data"]["RevertedAdoptions"] == ""
        assert row["source"] == "static" and "retired" not in row

    def test_a_row_changed_after_its_adoption_is_left_as_it_is(self):
        with deployment([_config_row(), _runtime_row()]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            row = _items(table)[RUNTIME_ID]
            # Something else wrote the row after the adoption: it is no longer as the adoption wrote it.
            table.update_item(Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": row["bucketName:baseAssetsPrefix"]},
                              UpdateExpression="SET retired = :t, retiredAt = :at",
                              ExpressionAttributeValues={":t": True, ":at": "2026-12-22T00:00:00Z"})
            result = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert result["data"]["RevertedAdoptions"] == ""
        assert after["source"] == "static" and after["retired"] is True

    def test_a_location_the_restored_configuration_names_is_not_reverted(self):
        # The failed deployment's adoption of a location the configuration being restored also names
        # (written by hand into the row here; a deployment adopts only a location the last one did not name).
        with deployment([_config_row(), _runtime_row()]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry(tagSyncedObjects=False)], "2026-12-21T00:00:00Z")
            row = _items(table)[RUNTIME_ID]
            table.update_item(Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": row["bucketName:baseAssetsPrefix"]},
                              UpdateExpression="SET adoptedByDeployment = :d",
                              ExpressionAttributeValues={":d": populator.deployment_identity(deploys.history[-1])})
            result = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert result["data"]["RevertedAdoptions"] == ""
        assert after["source"] == "static"

    def test_a_runtime_registration_the_failed_deployment_did_not_adopt_is_untouched(self):
        other = _runtime_row(OTHER_RUNTIME_ID, prefix="other/")
        with deployment([_config_row(), _runtime_row(), other]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            before = _items(table)[OTHER_RUNTIME_ID]
            result = deploys.roll_back()
            after = _items(table)
        assert result["ok"], result
        assert after[OTHER_RUNTIME_ID] == before
        assert after[RUNTIME_ID]["source"] == "runtime"


ADOPTION_FIELDS = ("adoptedAt", populator.ADOPTED_BY_DEPLOYMENT_FIELD, populator.ADOPTION_UNDO_FIELD)


@pytest.mark.unit
class TestRetireAndReviveDropTheAdoption:
    def test_adopted_retired_and_revived_then_rollbacks_act_only_on_their_own_adoption(self):
        with routes_and_deployment([_config_row(), _runtime_row()]) as (call, _unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            assert deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")["ok"]
            adopting = deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            adopted = _items(table)[RUNTIME_ID]
            retiring = deploys.forward([_config_entry()], "2026-12-22T00:00:00Z")
            retired = _items(table)[RUNTIME_ID]
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _items(table)[RUNTIME_ID]
            # A deployment that changes nothing about the registration fails and rolls back.
            assert deploys.forward([_config_entry()], "2026-12-23T00:00:00Z")["ok"]
            unrelated = deploys.roll_back()
            after_unrelated = _items(table)[RUNTIME_ID]
            # The location is configured again, and that deployment fails and rolls back.
            readopting = deploys.forward([_config_entry(), _runtime_entry()], "2026-12-24T00:00:00Z")
            readopted = _items(table)[RUNTIME_ID]
            readopting_identity = populator.deployment_identity(deploys.history[-1])
            rolled_back = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert adopting["ok"] and retiring["ok"], (adopting, retiring)
        assert adopted["source"] == "static" and all(field in adopted for field in ADOPTION_FIELDS)
        # Retired: the adopting deployment's rollback record is gone; when it was adopted stays as history.
        assert retired["retired"] is True
        assert populator.ADOPTED_BY_DEPLOYMENT_FIELD not in retired
        assert populator.ADOPTION_UNDO_FIELD not in retired
        assert retired["adoptedAt"] == adopted["adoptedAt"]
        # Revived: a run-time registration again, with no attribute of the adoption, and still in use.
        assert status == 200 and body["revived"] is True and body["bucket"]["adoptedAt"] is None
        assert ever_active(adopted) and ever_active(retired) and ever_active(revived)
        assert revived["source"] == "runtime" and revived["status"] == "pending"
        for field in ADOPTION_FIELDS:
            assert field not in revived, field
        # The unrelated deployment's rollback reverts nothing and leaves the row as revived.
        assert unrelated["ok"], unrelated
        assert unrelated["data"]["RevertedAdoptions"] == ""
        assert after_unrelated == revived
        # The new adoption's snapshot is of the revived row; its rollback restores exactly that.
        assert readopting["ok"], readopting
        assert "adoptedAt" in readopted[populator.ADOPTION_UNDO_FIELD]["absent"]
        assert readopted[populator.ADOPTED_BY_DEPLOYMENT_FIELD] == readopting_identity
        assert rolled_back["ok"], rolled_back
        assert rolled_back["data"]["RevertedAdoptions"] == RUNTIME_ID
        for field in set(revived) | set(after):
            if field == "transitions":
                continue
            assert after.get(field) == revived.get(field), field
        for field in ADOPTION_FIELDS:
            assert field not in after, field
        assert ever_active(after)
        assert after["transitions"][0]["to"] == "runtime:pending"
        assert after["transitions"][1]["to"] == "static:active"
        assert after["transitions"][2:] == revived["transitions"]

    def test_a_rollback_of_the_adopting_deployment_still_reverts_it(self):
        with deployment([_config_row(), _runtime_row()]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            before = _items(table)[RUNTIME_ID]
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            result = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert result["data"]["RevertedAdoptions"] == RUNTIME_ID
        for field in ADOPTION_FIELDS:
            assert field not in after, field
        assert after["source"] == "runtime" and after["status"] == before["status"]

    def test_an_undone_adoption_does_not_put_a_registration_never_enabled_in_use(self):
        pending = _runtime_row(status="pending", layoutExplicit=False, assetLayout="{databaseId}/{assetId}",
                               validation={"runId": "run-1", "state": "failed"})
        with deployment([_config_row(), pending]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")
            deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")
            adopted = _items(table)[RUNTIME_ID]
            result = deploys.roll_back()
            after = _items(table)[RUNTIME_ID]
        assert result["ok"], result
        assert result["data"]["RevertedAdoptions"] == RUNTIME_ID
        assert "adoptedAt" in adopted and ever_active(adopted)
        assert after["source"] == "runtime" and after["status"] == "pending"
        assert not ever_active(after)
        s3 = FakeS3()
        s3.seed(after["baseAssetsPrefix"] + "asset-1/model.glb")
        assert validation.check_layout(s3, after["bucketName"], after) == {
            "check": "layout", "result": "fail", "reason": validation.LAYOUT_NOT_EMPTY}



class _RewritesAdoptedAtAfterTheScan:
    """The populator's table, on which another write changes the adopted row's `adoptedAt` after the rollback's
    scan read it and before its conditional write (`rewrite` None: no such write)."""

    def __init__(self, table, rewrite):
        self._table, self._rewrite = table, rewrite

    def scan(self, **kwargs):
        response = self._table.scan(**kwargs)
        if self._rewrite is not None:
            self._rewrite()
        return response

    def __getattr__(self, name):
        return getattr(self._table, name)


@pytest.mark.unit
class TestTheRollbackRevertsOnlyTheAdoptionItMade:
    @pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "adoptedAt rewritten"])
    def test_an_adopted_row_whose_adoptedAt_changed_after_the_scan_is_left_alone(self, changed):
        with deployment([_config_row(), _runtime_row(status="active")]) as (_unused, table):
            _prepare_config_bucket()
            deploys = Deployments(table.name)
            assert deploys.forward([_config_entry()], "2026-12-20T00:00:00Z")["ok"]
            assert deploys.forward([_config_entry(), _runtime_entry()], "2026-12-21T00:00:00Z")["ok"]
            adopted = _items(table)[RUNTIME_ID]
            assert adopted["source"] == "static" and adopted["adoptedAt"]
            key = {"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": adopted["bucketName:baseAssetsPrefix"]}

            def rewrite():
                table.update_item(Key=key, UpdateExpression="SET adoptedAt = :at",
                                  ExpressionAttributeValues={":at": "2026-12-21T09:09:09Z"})

            proxy = _RewritesAdoptedAtAfterTheScan(table, rewrite if changed else None)
            with patch.object(populator, "dynamodb", MagicMock(Table=lambda _name: proxy)):
                reverted = populator.revert_adoptions(table.name, adopted["adoptedByDeployment"],
                                                      [("config-data", "/")], "2026-12-21T10:00:00Z")
            after = _items(table)[RUNTIME_ID]
        if changed:
            assert reverted == []
            assert after["source"] == "static" and after["adoptedAt"] == "2026-12-21T09:09:09Z"
            assert after["adoptedByDeployment"] == adopted["adoptedByDeployment"]
        else:
            assert [row["bucketId"] for row in reverted] == [RUNTIME_ID]
            assert after["source"] == "runtime"
