# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one time format of a registration's history (#1735): every writer of `transitions` (the
registration routes, the deploy-time table populator and its rollback of an adoption) records an entry, and
the row timestamp of the same change, at `common.bucketRegistrations.transition_time`: UTC, to the second,
with `Z`. On moto tables built from the CDK storage stack's definitions, with the registration routes and
the table populator on one buckets table.

What each case pins:
- `transition_time` drops the fraction of a second and writes `Z`;
- the register, enable, disable and delete routes write their entries to the second, and the row
  timestamps of the same change (`createdAt`, `registeredAt`, `activatedAt`, `modifiedAt`, `retiredAt`) at
  the entry's instant;
- the populator's creation, removal and return of a configuration row, its adoption of a run-time row
  (`adoptedAt` the entry's time) and the rollback of that adoption write to the second too.
"""

from datetime import datetime, timezone

import boto3
import pytest

from backend.backend.common import bucketRegistrations as registrations
from backend.backend.common.bucketRegistrations import validation_settings_hash
from backend.tests.handlers.buckets._world import bucket_row, event
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_adoption import (
    BUCKET, REGION, REGISTER, RUNTIME_ID, _items, routes_and_deployment)
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_rollback import Deployments
from backend.tests.handlers.buckets.test_registrationHistory import (
    DEFAULT_ENTRY, _chain, _default_row, _projects_entry, _projects_row)

SORT = f"{BUCKET}:projects/"
WHOLE_SECOND = "%Y-%m-%dT%H:%M:%SZ"


def _whole_second(value: str) -> bool:
    try:
        datetime.strptime(value, WHOLE_SECOND)
    except (TypeError, ValueError):
        return False
    return True


def _set_passed_validation(table, bucket_id: str) -> None:
    row = table.get_item(Key={"bucketId": bucket_id, "bucketName:baseAssetsPrefix": SORT})["Item"]
    validation = {"runId": "run-1", "state": "passed", "settingsHash": validation_settings_hash(row),
                  "startedAt": datetime.now(timezone.utc).isoformat(),
                  "finishedAt": datetime.now(timezone.utc).isoformat(), "checks": []}
    table.update_item(Key={"bucketId": bucket_id, "bucketName:baseAssetsPrefix": SORT},
                      UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": validation})


def _status(call, bucket_id: str, status: str) -> int:
    return call(event("PUT", f"/buckets/{bucket_id}", bucket_id, body={"status": status}))[0]


@pytest.mark.unit
class TestTheFormat:
    def test_the_transition_time_is_to_the_second_with_z(self):
        moment = datetime(2026, 12, 24, 19, 45, 20, 862467, tzinfo=timezone.utc)
        assert registrations.transition_time(moment) == "2026-12-24T19:45:20Z"
        assert _whole_second(registrations.transition_time())


@pytest.mark.unit
class TestTheRoutes:
    def test_every_route_records_its_change_to_the_second(self):
        with routes_and_deployment([_default_row()]) as (call, _deploy, table):
            _status_code, body = call(event("POST", "/buckets/register", body=REGISTER))
            bucket_id = body["bucket"]["bucketId"]
            _set_passed_validation(table, bucket_id)
            assert _status(call, bucket_id, "active") == 200
            assert _status(call, bucket_id, "disabled") == 200
            assert call(event("DELETE", f"/buckets/{bucket_id}", bucket_id))[0] == 200
            row = _items(table)[bucket_id]
        assert [entry["to"] for entry in row["transitions"]] == [
            "runtime:disconnected", "runtime:disabled", "runtime:active", "runtime:pending"]
        assert all(_whole_second(entry["at"]) for entry in row["transitions"]), row["transitions"]
        # The row timestamps of each change are the entry's.
        assert row["transitions"][3]["at"] == row["createdAt"] == row["registeredAt"]
        assert row["transitions"][2]["at"] == row["activatedAt"]
        assert row["transitions"][1]["at"] == row["modifiedAt"]
        assert row["transitions"][0]["at"] == row["retiredAt"]

    def test_a_revive_records_its_change_to_the_second(self):
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="disabled", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, registeredAt="2026-12-01T00:00:00Z",
                             activatedAt="2026-12-02T00:00:00Z", retired=True, retiredAt="2026-12-03T00:00:00Z",
                             transitions=[{"at": "2026-12-03T00:00:00Z", "from": "runtime:disabled",
                                           "to": "runtime:disconnected", "by": "bucket-admin"}])
        with routes_and_deployment([_default_row(), runtime]) as (call, _deploy, table):
            status, _body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _items(table)[RUNTIME_ID]
        assert status == 200
        latest = revived["transitions"][0]
        assert (latest["from"], latest["to"]) == ("runtime:disconnected", "runtime:pending")
        assert _whole_second(latest["at"]) and latest["at"] == revived["registeredAt"]


@pytest.mark.unit
class TestTheDeployment:
    def test_the_creation_removal_and_return_of_a_configuration_row_are_recorded_to_the_second(self):
        with routes_and_deployment([_default_row()]) as (_call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            assert deploy.run([DEFAULT_ENTRY, _projects_entry()])["ok"]
            assert deploy.run([DEFAULT_ENTRY])["ok"]
            removed = _projects_row(table)
            assert deploy.run([DEFAULT_ENTRY, _projects_entry()])["ok"]
            returned = _projects_row(table)
        assert removed["transitions"][0]["at"] == removed["retiredAt"]
        assert _chain(returned["transitions"]) == ["none", "static:active", "static:disconnected", "static:active"]
        assert all(_whole_second(entry["at"]) for entry in returned["transitions"]), returned["transitions"]

    def test_an_adoption_and_its_rollback_are_recorded_to_the_second(self):
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="active", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, registeredAt="2026-12-01T00:00:00Z",
                             activatedAt="2026-12-02T00:00:00Z",
                             transitions=[{"at": "2026-12-02T00:00:00Z", "from": "runtime:pending",
                                           "to": "runtime:active", "by": "bucket-admin"},
                                          {"at": "2026-12-01T00:00:00Z", "from": "none",
                                           "to": "runtime:pending", "by": "bucket-admin"}])
        with routes_and_deployment([_default_row(), runtime]) as (_call, _deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            deploys = Deployments(table.name)
            assert deploys.forward([DEFAULT_ENTRY], "2026-12-20T00:00:00Z")["ok"]
            assert deploys.forward([DEFAULT_ENTRY, _projects_entry()], "2026-12-21T00:00:00Z")["ok"]
            adopted = _items(table)[RUNTIME_ID]
            rolled_back = deploys.roll_back()
            reverted = _items(table)[RUNTIME_ID]
        assert rolled_back["ok"], rolled_back
        assert adopted["transitions"][0]["to"] == "static:active"
        assert _whole_second(adopted["transitions"][0]["at"])
        assert adopted["transitions"][0]["at"] == adopted["adoptedAt"]
        assert (reverted["transitions"][0]["from"], reverted["transitions"][0]["to"]) == ("static:active",
                                                                                          "runtime:active")
        assert _whole_second(reverted["transitions"][0]["at"])
        assert reverted["transitions"][1:] == adopted["transitions"]
