# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The history a registration answers (`transitions`, newest first, and the timestamps) through a removal
from the deployment configuration and a revive at run time (#1735), on moto tables built from the CDK
storage stack's definitions, with the table populator and the registration routes on one buckets table.

What each case pins:
- a deployment that creates a configuration row records the creation (`none` to `static:active` by the
  deployment), once: a later deployment adds nothing, and a row an earlier version created stays undated;
  the rollback of the deployment that created it removes it from the configuration again, so its latest
  entry is that removal;
- a configuration row the deployment created, then removed from the configuration, then brought back at
  run time answers the three steps in `transitions`, in order: the creation, `static:active` to
  `static:disconnected` by the deployment at the removal, then `static:disconnected` to `runtime:pending`
  by the caller at the revive (`registeredAt`); the revive still removes `retiredAt` and every adoption
  attribute;
- a configuration row removed and then named by the configuration again records its return, so the
  latest entry matches its state; so does the rollback of the deployment that removed it; a row an earlier
  version removed (`retiredAt`, no entry) gets the removal from `retiredAt` before its return, once;
- a configuration row an earlier version removed (`retiredAt`, no entry) gets the removal entry from
  `retiredAt` when it is brought back, older entries kept after it;
- a run-time row deleted and brought back reads as before: one disconnection entry, the delete's.
"""

from datetime import datetime, timezone
from typing import Any, Dict

import boto3
import pytest

from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator
from backend.tests.handlers.buckets._world import bucket_row, event
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_adoption import (
    BUCKET, REGION, REGISTER, RUNTIME_ID, _configured, _items, routes_and_deployment)
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_rollback import Deployments

DEFAULT_ID = "44444444-4444-4444-8444-444444444444"
ADOPTION_FIELDS = ("adoptedAt", populator.ADOPTED_BY_DEPLOYMENT_FIELD, populator.ADOPTION_UNDO_FIELD)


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


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _chain(transitions):
    """The states the entries walk through, oldest first."""
    oldest_first = list(reversed(transitions))
    return [oldest_first[0]["from"]] + [entry["to"] for entry in oldest_first]


def _creation(entry):
    return (entry["from"], entry["to"], entry["by"]) == ("none", "static:active", "deployment")


@pytest.mark.unit
class TestAConfigurationRowTheDeploymentCreates:
    def test_the_creation_is_recorded_once_by_the_deployment(self):
        with routes_and_deployment([_default_row()]) as (call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            before = datetime.now(timezone.utc)
            created = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            after = datetime.now(timezone.utc)
            configured = _projects_row(table)
            again = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            still = _projects_row(table)
            default = _items(table)[DEFAULT_ID]
            answer_status, answer = call(event("GET", f"/buckets/{configured['bucketId']}", configured["bucketId"]))
        assert created["ok"] and again["ok"], (created, again)
        assert len(configured["transitions"]) == 1 and _creation(configured["transitions"][0])
        assert before.replace(microsecond=0) <= _at(configured["transitions"][0]["at"]) <= after
        assert configured["transitions"][0]["at"].endswith("Z")
        # A later deployment that names the row again changes nothing about its history.
        assert still["transitions"] == configured["transitions"]
        # The row an earlier version created keeps no history: no date is made up for it.
        assert "transitions" not in default
        assert answer_status == 200 and answer["transitions"] == configured["transitions"]
        assert answer["registeredAt"] is None and answer["retiredAt"] is None

    def test_the_rollback_of_the_deployment_that_created_it_records_its_removal_last(self):
        """The failed deployment created the row; its rollback (the previous configuration, which does not
        name it) removes it from the configuration again, so the latest entry is the removal, not the
        creation, and no other row gains an entry."""
        with routes_and_deployment([_default_row()]) as (_call, _deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            deploys = Deployments(table.name)
            assert deploys.forward([DEFAULT_ENTRY], "2026-12-20T00:00:00Z")["ok"]
            assert deploys.forward([DEFAULT_ENTRY, _projects_entry()], "2026-12-21T00:00:00Z")["ok"]
            created = _projects_row(table)
            rolled_back = deploys.roll_back()
            after = _projects_row(table)
            default = _items(table)[DEFAULT_ID]
        assert rolled_back["ok"], rolled_back
        assert after["bucketId"] == created["bucketId"] and after["retired"] is True
        assert _chain(after["transitions"]) == ["none", "static:active", "static:disconnected"]
        latest = after["transitions"][0]
        assert (latest["from"], latest["to"], latest["by"]) == ("static:active", "static:disconnected", "deployment")
        assert latest["at"] == after["retiredAt"]
        assert after["transitions"][1:] == created["transitions"]
        assert sum(1 for entry in after["transitions"] if _creation(entry)) == 1
        assert "transitions" not in default


@pytest.mark.unit
class TestAConfigurationRowRemovedAndBroughtBack:
    def test_the_answer_keeps_the_creation_the_removal_and_the_revive_in_order(self):
        with routes_and_deployment([_default_row()]) as (call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            deployed = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            configured = _projects_row(table)
            removed = deploy.run([DEFAULT_ENTRY])
            retired = _projects_row(table)
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _projects_row(table)
            bucket_id = revived["bucketId"]
            answer_status, answer = call(event("GET", f"/buckets/{bucket_id}", bucket_id))
        assert deployed["ok"] and removed["ok"], (deployed, removed)
        assert configured["source"] == "static"
        assert len(configured["transitions"]) == 1 and _creation(configured["transitions"][0])
        # The removal is recorded by the deployment, at retiredAt, after the creation.
        assert retired["retired"] is True
        assert retired["transitions"] == [{"at": retired["retiredAt"], "from": "static:active",
                                           "to": "static:disconnected", "by": "deployment"}] + configured["transitions"]
        assert status == 200 and body["revived"] is True and body["bucket"]["bucketId"] == configured["bucketId"]
        # The revive removes retiredAt (and every adoption attribute) and keeps the removal entry.
        assert "retiredAt" not in revived and "retired" not in revived
        for field in ADOPTION_FIELDS:
            assert field not in revived, field
        assert answer_status == 200, answer
        assert answer["retiredAt"] is None and answer["adoptedAt"] is None
        transitions = answer["transitions"]
        assert [(entry["from"], entry["to"], entry["by"] == "deployment") for entry in transitions] == [
            ("static:disconnected", "runtime:pending", False),
            ("static:active", "static:disconnected", True),
            ("none", "static:active", True),
        ]
        assert _chain(transitions) == ["none", "static:active", "static:disconnected", "runtime:pending"]
        assert transitions[0]["at"] == answer["registeredAt"]
        assert transitions[1]["at"] == retired["retiredAt"]
        assert transitions[2] == configured["transitions"][0]
        assert _at(transitions[2]["at"]) <= _at(transitions[1]["at"]) <= _at(transitions[0]["at"])

    def test_a_registration_adopted_removed_and_brought_back_keeps_every_step(self):
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="active", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, registeredAt="2026-12-01T00:00:00+00:00",
                             activatedAt="2026-12-02T00:00:00+00:00",
                             transitions=[{"at": "2026-12-02T00:00:00+00:00", "from": "runtime:pending",
                                           "to": "runtime:active", "by": "bucket-admin"},
                                          {"at": "2026-12-01T00:00:00+00:00", "from": "none",
                                           "to": "runtime:pending", "by": "bucket-admin"}])
        with routes_and_deployment([_default_row(), runtime]) as (call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            adopting = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            adopted = _items(table)[RUNTIME_ID]
            removing = deploy.run([DEFAULT_ENTRY])
            status, _body = call(event("POST", "/buckets/register", body=REGISTER))
            answer_status, answer = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert adopting["ok"] and removing["ok"], (adopting, removing)
        assert status == 200 and answer_status == 200, answer
        assert answer["adoptedAt"] is None and answer["retiredAt"] is None
        assert answer["activatedAt"] == "2026-12-02T00:00:00+00:00"
        assert _chain(answer["transitions"]) == ["none", "runtime:pending", "runtime:active", "static:active",
                                                 "static:disconnected", "runtime:pending"]
        assert answer["transitions"][2]["at"] == adopted["adoptedAt"]


@pytest.mark.unit
class TestAConfigurationRowNamedAgain:
    def test_a_later_deployment_records_the_return(self):
        with routes_and_deployment([_default_row()]) as (_call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            assert deploy.run([DEFAULT_ENTRY, _projects_entry()])["ok"]
            assert deploy.run([DEFAULT_ENTRY])["ok"]
            retired = _projects_row(table)
            again = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            returned = _projects_row(table)
            unchanged = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            still = _projects_row(table)
        assert again["ok"] and unchanged["ok"], (again, unchanged)
        assert returned["bucketId"] == retired["bucketId"]
        assert "retired" not in returned and "retiredAt" not in returned
        assert returned["transitions"][1:] == retired["transitions"]
        latest = returned["transitions"][0]
        assert (latest["from"], latest["to"], latest["by"]) == ("static:disconnected", "static:active", "deployment")
        assert _at(latest["at"]) >= _at(retired["retiredAt"])
        # A deployment that changes nothing about the row records nothing.
        assert still["transitions"] == returned["transitions"]

    @pytest.mark.parametrize("earlier", [None, [{"at": "2026-10-01T00:00:00+00:00", "from": "runtime:active",
                                                  "to": "static:active", "by": "deployment"}]],
                             ids=["noAttribute", "adopted"])
    def test_a_row_an_earlier_version_removed_gets_its_removal_before_the_return(self, earlier):
        """The deployment that names the row again removes `retiredAt`, so it first records the removal an
        earlier version left unrecorded, from `retiredAt`, as a revive at run time does."""
        extra = {} if earlier is None else {"transitions": earlier}
        stored = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="static", isDefault=False, bucketRegion=REGION,
                            assetLayout="{assetId}", retired=True, retiredAt="2026-11-01T00:00:00Z", **extra)
        with routes_and_deployment([_default_row(), stored]) as (call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            named = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            returned = _items(table)[RUNTIME_ID]
            answer_status, answer = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert named["ok"], named
        assert "retired" not in returned and "retiredAt" not in returned
        transitions = returned["transitions"]
        assert (transitions[0]["from"], transitions[0]["to"], transitions[0]["by"]) == (
            "static:disconnected", "static:active", "deployment")
        assert transitions[1] == {"at": "2026-11-01T00:00:00Z", "from": "static:active",
                                  "to": "static:disconnected", "by": "deployment"}
        assert transitions[2:] == (earlier or [])
        assert answer_status == 200 and answer["transitions"] == transitions

    def test_a_row_whose_removal_is_recorded_gets_no_second_entry_on_its_return(self):
        recorded = [{"at": "2026-11-01T00:00:00Z", "from": "static:active", "to": "static:disconnected",
                     "by": "deployment"}]
        stored = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="static", isDefault=False, bucketRegion=REGION,
                            assetLayout="{assetId}", retired=True, retiredAt="2026-11-01T00:00:00Z",
                            transitions=recorded)
        with routes_and_deployment([_default_row(), stored]) as (_call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            assert deploy.run([DEFAULT_ENTRY, _projects_entry()])["ok"]
            returned = _items(table)[RUNTIME_ID]
        assert _chain(returned["transitions"]) == ["static:active", "static:disconnected", "static:active"]
        assert returned["transitions"][1:] == recorded

    def test_the_rollback_of_the_deployment_that_removed_it_records_the_return(self):
        with routes_and_deployment([_default_row()]) as (_call, _deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            deploys = Deployments(table.name)
            assert deploys.forward([DEFAULT_ENTRY, _projects_entry()], "2026-12-20T00:00:00Z")["ok"]
            assert deploys.forward([DEFAULT_ENTRY], "2026-12-21T00:00:00Z")["ok"]
            retired = _projects_row(table)
            rolled_back = deploys.roll_back()
            after = _projects_row(table)
        assert rolled_back["ok"], rolled_back
        assert "retired" not in after
        assert _chain(after["transitions"]) == ["none", "static:active", "static:disconnected", "static:active"]
        assert after["transitions"][1:] == retired["transitions"]


@pytest.mark.unit
class TestARowRemovedByAnEarlierVersion:
    @pytest.mark.parametrize("earlier", [None, [], [{"at": "2026-10-01T00:00:00+00:00", "from": "runtime:active",
                                                     "to": "static:active", "by": "deployment"}]],
                             ids=["noAttribute", "empty", "adopted"])
    def test_the_revive_records_the_removal_from_retired_at(self, earlier):
        extra = {} if earlier is None else {"transitions": earlier}
        stored = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="static", isDefault=False, bucketRegion=REGION,
                            assetLayout="{assetId}", retired=True, retiredAt="2026-11-01T00:00:00Z", **extra)
        with routes_and_deployment([_default_row(), stored]) as (call, _deploy, table):
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _items(table)[RUNTIME_ID]
        assert status == 200 and body["revived"] is True, body
        assert "retiredAt" not in revived
        transitions = revived["transitions"]
        assert (transitions[0]["from"], transitions[0]["to"]) == ("static:disconnected", "runtime:pending")
        assert transitions[1] == {"at": "2026-11-01T00:00:00Z", "from": "static:active",
                                  "to": "static:disconnected", "by": "deployment"}
        assert transitions[2:] == (earlier or [])

    def test_a_row_whose_removal_is_recorded_gets_no_second_entry(self):
        recorded = [{"at": "2026-11-01T00:00:00Z", "from": "static:active", "to": "static:disconnected",
                     "by": "deployment"}]
        stored = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="static", isDefault=False, bucketRegion=REGION,
                            assetLayout="{assetId}", retired=True, retiredAt="2026-11-01T00:00:00Z",
                            transitions=recorded)
        with routes_and_deployment([_default_row(), stored]) as (call, _deploy, table):
            status, _body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _items(table)[RUNTIME_ID]
        assert status == 200
        assert revived["transitions"][1:] == recorded


@pytest.mark.unit
class TestARuntimeRowDeletedAndBroughtBack:
    def test_reads_as_before_with_the_deletes_entry_only(self):
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="disabled", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, registeredAt="2026-12-01T00:00:00+00:00",
                             activatedAt="2026-12-02T00:00:00+00:00",
                             transitions=[{"at": "2026-12-03T00:00:00+00:00", "from": "runtime:active",
                                           "to": "runtime:disabled", "by": "bucket-admin"}])
        with routes_and_deployment([_default_row(), runtime]) as (call, _deploy, table):
            delete_status, deleted = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
            disconnected = _items(table)[RUNTIME_ID]
            status, _body = call(event("POST", "/buckets/register", body=REGISTER))
            revived = _items(table)[RUNTIME_ID]
        assert delete_status == 200 and deleted["action"] == "disconnected", deleted
        assert status == 200
        assert _chain(revived["transitions"]) == ["runtime:active", "runtime:disabled", "runtime:disconnected",
                                                  "runtime:pending"]
        assert revived["transitions"][1:] == disconnected["transitions"]
        assert revived["transitions"][1]["at"] == disconnected["retiredAt"]
        assert sum(1 for entry in revived["transitions"] if entry["to"].endswith(":disconnected")) == 1
