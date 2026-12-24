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

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from backend.backend.common.bucketRegistrations import find_registration, require_connected, validation_settings_hash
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


#######################
# The {bucketId} routes act on the whole location (spec 3.1: duplicate rows follow their primary)
#######################

def _pass_validation(doubles, bucket_ids=None):
    """What a passed validation run writes on the run-time rows of the location (all of them unless named)."""
    table = doubles["s3AssetBucketsStorage"]
    for item in _items(doubles).values():
        if bucket_ids is not None and item["bucketId"] not in bucket_ids:
            continue
        table.update_item(
            Key={"bucketId": item["bucketId"], "bucketName:baseAssetsPrefix": item["bucketName:baseAssetsPrefix"]},
            UpdateExpression="SET validation = :v",
            ExpressionAttributeValues={":v": {
                "runId": "r", "state": "passed", "settingsHash": validation_settings_hash(item),
                "startedAt": datetime.now(timezone.utc).isoformat(),
                "finishedAt": datetime.now(timezone.utc).isoformat(), "checks": []}})


def _revived(call, doubles):
    _seed(doubles, _retired_location())
    status, body = call(event("POST", "/buckets/register", body=REGISTER))
    assert status == 200 and body["revived"] is True


def _put(call, bucket_id, body):
    return call(event("PUT", f"/buckets/{bucket_id}", bucket_id, body=body))


@pytest.mark.unit
class TestLocationGroupTransitions:
    def test_enable_of_a_revived_location_enables_every_row_of_the_group(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            status, body = _put(call, PRIMARY_ID, {"status": "active"})
            items = _items(doubles)
        assert status == 200, body
        assert body["bucket"]["bucketId"] == PRIMARY_ID and body["bucket"]["status"] == "active"
        # An asset that names the duplicate's bucketId resolves that row and is served only when it is active.
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert require_connected(items[bucket_id])["status"] == "active"
            assert items[bucket_id]["activatedAt"] and items[bucket_id]["transitions"][0]["to"] == "runtime:active"

    def test_disable_of_the_primary_stops_lookups_for_the_whole_location(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            assert _put(call, PRIMARY_ID, {"status": "active"})[0] == 200
            # Enabling the duplicate's id afterwards changes nothing: the location is already active.
            assert _put(call, DUPLICATE_ID, {"status": "active"})[1]["message"] == "No change"
            assert _put(call, PRIMARY_ID, {"status": "disabled"})[0] == 200
            rows = list(_items(doubles).values())
        assert find_registration("team-data", "projects/a/file.glb", rows) is None
        assert {row["status"] for row in rows} == {"disabled"}

    def test_the_duplicate_id_acts_on_the_whole_location_too(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            status, body = _put(call, DUPLICATE_ID, {"status": "active", "description": "Team data"})
            items = _items(doubles)
        assert status == 200 and body["bucket"]["bucketId"] == DUPLICATE_ID
        assert body["bucket"]["duplicateOfBucketId"] == PRIMARY_ID
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert items[bucket_id]["status"] == "active" and items[bucket_id]["description"] == "Team data"

    def test_every_row_is_written_in_one_transaction(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            client = doubles["s3AssetBucketsStorage"].meta.client
            with patch.object(client, "transact_write_items", wraps=client.transact_write_items) as spy:
                assert _put(call, PRIMARY_ID, {"status": "active"})[0] == 200
        assert spy.call_count == 1
        entries = spy.call_args.kwargs["TransactItems"]
        assert sorted(entry["Update"]["Key"]["bucketId"] for entry in entries) == sorted([PRIMARY_ID, DUPLICATE_ID])
        for entry in entries:
            assert "#cStatus = :cStatus" in entry["Update"]["ConditionExpression"]
            assert entry["Update"]["ExpressionAttributeValues"][":cStatus"] == "pending"

    def test_enable_needs_a_passed_validation_on_every_row(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles, bucket_ids={PRIMARY_ID})
            status, body = _put(call, PRIMARY_ID, {"status": "active"})
            items = _items(doubles)
        assert (status, body["message"]) == (409, service.MSG_NOT_VALIDATED)
        assert {items[PRIMARY_ID]["status"], items[DUPLICATE_ID]["status"]} == {"pending"}

    @pytest.mark.parametrize("method", ["PUT", "DELETE", "VALIDATE"])
    def test_rows_of_one_location_in_different_states_are_refused(self, method):
        # Something wrote one row of the location after the request read the other (or an earlier
        # version left them apart): the route changes neither.
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            table = doubles["s3AssetBucketsStorage"]
            table.update_item(Key={"bucketId": PRIMARY_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                              UpdateExpression="SET #s = :d", ExpressionAttributeNames={"#s": "status"},
                              ExpressionAttributeValues={":d": "disabled"})
            table.update_item(Key={"bucketId": DUPLICATE_ID, "bucketName:baseAssetsPrefix": "team-data:projects"},
                              UpdateExpression="SET #s = :a, activatedAt = :t", ExpressionAttributeNames={"#s": "status"},
                              ExpressionAttributeValues={":a": "active", ":t": "2026-12-20T00:00:00Z"})
            before = _items(doubles)
            if method == "PUT":
                status, body = _put(call, PRIMARY_ID, {"status": "active"})
            elif method == "DELETE":
                # "Disable first" read only on the disabled primary would disconnect the active duplicate.
                status, body = call(event("DELETE", f"/buckets/{PRIMARY_ID}", PRIMARY_ID))
            else:
                status, body = call(event("POST", f"/buckets/{PRIMARY_ID}/validate", PRIMARY_ID))
            after = _items(doubles)
        assert (status, body["message"]) == (409, service.MSG_CHANGED)
        assert after == before

    @pytest.mark.parametrize("method", ["PUT", "DELETE", "VALIDATE"])
    def test_a_caller_refused_on_one_row_of_the_location_changes_none(self, method):
        enforcer = RuleEnforcer(allow_all())
        with world(service, enforcer) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            # From here on the caller may read both rows but change only the primary.
            enforcer.rules.update({("bucket", "PUT"): lambda obj: obj.get("bucketId") != DUPLICATE_ID,
                                   ("bucket", "DELETE"): lambda obj: obj.get("bucketId") != DUPLICATE_ID})
            before = _items(doubles)
            if method == "PUT":
                status, body = _put(call, PRIMARY_ID, {"status": "active"})
            elif method == "DELETE":
                status, body = call(event("DELETE", f"/buckets/{PRIMARY_ID}", PRIMARY_ID))
            else:
                status, body = call(event("POST", f"/buckets/{PRIMARY_ID}/validate", PRIMARY_ID))
            after = _items(doubles)
        assert status == 403
        assert after == before

    def test_delete_disconnects_every_row_in_one_transaction(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            assert _put(call, PRIMARY_ID, {"status": "active"})[0] == 200
            assert _put(call, PRIMARY_ID, {"status": "disabled"})[0] == 200
            client = doubles["s3AssetBucketsStorage"].meta.client
            with patch.object(client, "transact_write_items", wraps=client.transact_write_items) as spy:
                status, body = call(event("DELETE", f"/buckets/{DUPLICATE_ID}", DUPLICATE_ID))
            items = _items(doubles)
        assert status == 200 and body["action"] == "disconnected"
        assert spy.call_count == 1
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert items[bucket_id]["retired"] is True

    def test_validate_marks_every_row_running_in_one_transaction(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            client = doubles["s3AssetBucketsStorage"].meta.client
            with patch.object(client, "transact_write_items", wraps=client.transact_write_items) as spy:
                status, body = call(event("POST", f"/buckets/{PRIMARY_ID}/validate", PRIMARY_ID))
            items = _items(doubles)
        assert status == 202
        assert spy.call_count == 1
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert items[bucket_id]["validation"]["runId"] == body["runId"]
            assert items[bucket_id]["validation"]["state"] == "running"

    def test_a_location_with_more_rows_than_one_transaction_is_refused(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _revived(call, doubles)
            _pass_validation(doubles)
            before = _items(doubles)
            with patch.object(service, "TRANSACT_MAX_ROWS", 1):
                status, body = _put(call, PRIMARY_ID, {"status": "active"})
            after = _items(doubles)
        assert (status, body["message"]) == (409, service.MSG_TOO_MANY_ROWS)
        assert after == before


#######################
# A revive is authorized on every stored row it rewrites
#######################

def _only(predicate):
    """allow_all, with every `bucket` action limited to the objects `predicate` accepts."""
    return {**allow_all(), **{("bucket", action): predicate for action in ("GET", "PUT", "POST", "DELETE")}}


@pytest.mark.unit
class TestReviveAuthorization:
    def test_a_caller_who_may_not_read_a_retired_configuration_row_cannot_revive_it(self):
        # A role allowed every action only on run-time registrations: the requested location (source
        # runtime) is allowed, the stored configuration rows (source static) are not readable.
        enforcer = RuleEnforcer(_only(lambda obj: obj.get("source") == "runtime"))
        with world(service, enforcer) as (call, doubles, audit):
            _seed(doubles, _retired_location())
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert (status, body["message"]) == (400, service.MSG_CANNOT_REGISTER)
        assert items[PRIMARY_ID]["source"] == "static" and items[DUPLICATE_ID]["source"] == "static"
        assert audit.call_count == 0

    def test_a_caller_denied_on_one_stored_row_cannot_revive_the_location(self):
        enforcer = RuleEnforcer(_only(lambda obj: obj.get("bucketId") != DUPLICATE_ID))
        with world(service, enforcer) as (call, doubles, audit):
            stored = _retired_location()
            _seed(doubles, stored)
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert (status, body["message"]) == (400, service.MSG_CANNOT_REGISTER)
        assert items[PRIMARY_ID] == stored[0] and items[DUPLICATE_ID] == stored[1]

    def test_a_caller_who_may_read_but_not_change_a_stored_row_gets_403(self):
        rules = {**allow_all(), ("bucket", "PUT"): lambda obj: obj.get("bucketId") != DUPLICATE_ID}
        enforcer = RuleEnforcer(rules)
        with world(service, enforcer) as (call, doubles, audit):
            stored = _retired_location()
            _seed(doubles, stored)
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert status == 403
        assert items[PRIMARY_ID] == stored[0] and items[DUPLICATE_ID] == stored[1]
        # The decision was taken on the stored row (its own bucketId and source), not the requested object.
        refused = [call for call in enforcer.denials() if call[0] == "bucket"]
        assert [(call[1], call[2]["bucketId"], call[2]["source"]) for call in refused] == [
            ("PUT", DUPLICATE_ID, "static")]

    def test_a_caller_allowed_on_every_stored_row_revives_it(self):
        enforcer = RuleEnforcer(allow_all())
        with world(service, enforcer) as (call, doubles, audit):
            _seed(doubles, _retired_location())
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
        assert status == 200 and body["revived"] is True
        checked = {(call[1], call[2]["bucketId"]) for call in enforcer.calls if call[0] == "bucket"}
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            assert ("GET", bucket_id) in checked and ("PUT", bucket_id) in checked


@pytest.mark.unit
class TestReviveDropsTheAdoption:
    def test_a_revived_row_keeps_no_attribute_of_an_earlier_adoption(self):
        # A configuration row that a deployment adopted from run time and a later one retired; written by a
        # build whose retire kept the adoption's rollback record.
        rows = _retired_location()
        for row in rows:
            row.update({"adoptedAt": "2026-11-20T00:00:00+00:00", "adoptedByDeployment": "deploy-hash",
                        "adoptionUndo": {"values": {"source": "runtime", "status": "active",
                                                    "defaultSyncDatabaseId": "old-db"},
                                         "absent": ["adoptedAt"]}})
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _seed(doubles, rows)
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            items = _items(doubles)
        assert status == 200 and body["revived"] is True
        assert body["bucket"]["adoptedAt"] is None
        for bucket_id in (PRIMARY_ID, DUPLICATE_ID):
            for field in ("adoptedAt", "adoptedByDeployment", "adoptionUndo"):
                assert field not in items[bucket_id], (bucket_id, field)
            assert items[bucket_id]["revivedFrom"] == "static"
