# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reviving a removed registration of the exact location (#1735 WP1.8, spec T4 and T10), on tables built
from the CDK definitions.

What each class pins:
- every row of the location (duplicates included) is revived in one TransactWriteItems call, each row on
  the condition that it is still in the state it was read in, so a revive changes all the rows or none;
- after the write the location is read again, and a live registration of an overlapping prefix written
  meanwhile (by a deployment or another request) makes the revive put every row back as read and answer
  409.
"""

from unittest.mock import patch

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, event, world

PRIMARY_ID = "11111111-1111-4111-8111-111111111111"
DUPLICATE_ID = "55555555-5555-4555-8555-555555555555"
OTHER_ID = "33333333-3333-4333-8333-333333333333"

REGISTER = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
            "defaultSyncDatabaseId": "team-db"}


def _retired_location():
    """A configuration registration removed by a deployment, stored as two rows (#1899)."""
    primary = bucket_row(PRIMARY_ID, "team-data", "projects/", source="static", retired=True,
                         retiredAt="2026-12-01T00:00:00Z", bucketRegion="us-east-1", assetLayout="{assetId}",
                         isDefault=False)
    duplicate = bucket_row(DUPLICATE_ID, "team-data", "projects", source="static", retired=True,
                           retiredAt="2026-12-01T00:00:00Z", bucketRegion="us-east-1", assetLayout="{assetId}",
                           duplicateOfBucketId=PRIMARY_ID, isDefault=False)
    return [primary, duplicate]


def _seed(doubles, rows):
    doubles["databaseStorage"].put_item(Item={"databaseId": "team-db", "description": "db"})
    for row in rows:
        doubles["s3AssetBucketsStorage"].put_item(Item=row)


def _items(doubles):
    return {item["bucketId"]: item for item in doubles["s3AssetBucketsStorage"].scan()["Items"]}


def _after_read(action):
    """Runs `action` once after the route read the location and authorized the fallback database, before
    it writes: as if a deployment or another request landed in between."""
    real = service._authorize_fallback_database

    def wrapped(*args, **kwargs):
        result = real(*args, **kwargs)
        action()
        return result

    return patch.object(service, "_authorize_fallback_database", wrapped)


@pytest.mark.unit
class TestReviveIsOneTransaction:
    def test_every_row_of_the_location_is_revived_in_one_transaction(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _seed(doubles, _retired_location())
            client = doubles["s3AssetBucketsStorage"].meta.client
            with patch.object(client, "transact_write_items", wraps=client.transact_write_items) as spy:
                status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert status == 200 and body["revived"] is True and body["bucket"]["bucketId"] == PRIMARY_ID
        assert spy.call_count == 1
        written = [entry["Update"]["Key"]["bucketId"] for entry in spy.call_args.kwargs["TransactItems"]]
        assert sorted(written) == sorted([PRIMARY_ID, DUPLICATE_ID])
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert items[bucket_id]["source"] == "runtime" and items[bucket_id]["status"] == "pending"
            assert "retired" not in items[bucket_id] and items[bucket_id]["assetLayout"] == "{assetId}"
        assert items[DUPLICATE_ID]["duplicateOfBucketId"] == PRIMARY_ID

    @pytest.mark.parametrize("changed", [PRIMARY_ID, DUPLICATE_ID], ids=["primaryChanged", "duplicateChanged"])
    def test_a_row_changed_after_it_was_read_fails_the_whole_revive(self, changed):
        # A deployment configured the pair again between the read and the write. Either row may be the one
        # that changed, so whichever order the rows are written in, the other must not be revived either.
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            stored = _retired_location()
            _seed(doubles, stored)
            table = doubles["s3AssetBucketsStorage"]
            changed_row = next(row for row in stored if row["bucketId"] == changed)

            def deployment_reactivates():
                table.update_item(Key={"bucketId": changed,
                                       "bucketName:baseAssetsPrefix": changed_row["bucketName:baseAssetsPrefix"]},
                                  UpdateExpression="REMOVE retired, retiredAt")

            with _after_read(deployment_reactivates):
                status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert (status, body["message"]) == (409, service.MSG_CONCURRENT)
        # Neither row was revived: each is still the configuration row it was (the unchanged one retired).
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert items[bucket_id]["source"] == "static" and "status" not in items[bucket_id]
        unchanged = DUPLICATE_ID if changed == PRIMARY_ID else PRIMARY_ID
        assert items[unchanged]["retired"] is True
        assert audit.call_count == 0


@pytest.mark.unit
class TestReviveRecheck:
    @pytest.mark.parametrize("prefix", ["projects/team1/", "/"], ids=["nested", "root"])
    def test_a_live_overlapping_registration_written_meanwhile_undoes_the_revive(self, prefix):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            stored = _retired_location()
            _seed(doubles, stored)
            table = doubles["s3AssetBucketsStorage"]

            def deployment_writes():
                table.put_item(Item=bucket_row(OTHER_ID, "team-data", prefix, source="static",
                                               bucketRegion="us-east-1", isDefault=False))

            with _after_read(deployment_writes):
                status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert (status, body["message"]) == (409, service.MSG_CONCURRENT)
        # Every revived row is back exactly as it was read.
        assert items[PRIMARY_ID] == stored[0]
        assert items[DUPLICATE_ID] == stored[1]
        assert OTHER_ID in items
        assert audit.call_count == 0

    def test_a_retired_overlapping_row_does_not_undo_the_revive(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _seed(doubles, _retired_location())
            table = doubles["s3AssetBucketsStorage"]

            def deployment_retires_another():
                table.put_item(Item=bucket_row(OTHER_ID, "team-data", "projects/team1/", source="static",
                                               retired=True, bucketRegion="us-east-1", isDefault=False))

            with _after_read(deployment_retires_another):
                status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert status == 200 and body["revived"] is True
        assert items[PRIMARY_ID]["status"] == "pending"
