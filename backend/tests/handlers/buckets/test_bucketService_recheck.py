# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The check `POST /buckets/register` makes after its write against concurrent writers (#1735, spec 3.3
case 6 and 11), on tables built from the CDK definitions.

What each class pins:
- after its write, a new or revived registration reads the table again with a strongly consistent scan of
  the base table, never bucketNameGSI (a global secondary index answers eventually consistent reads only,
  and moto's index is consistent, so the tests record the calls and serve a stale index answer);
- a live row of an overlapping prefix that another writer stored between this request's write and its
  re-read makes this request undo its own write and answer 409;
- the registration limit counts locations (a #1899 duplicate row is one registration with its primary),
  and is checked again in the same consistent re-read: a registration another writer stored meanwhile
  that takes the count past the limit makes this request undo its write and answer the limit message.
"""

from unittest.mock import patch

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, event, world

PRIMARY_ID = "11111111-1111-4111-8111-111111111111"
DUPLICATE_ID = "55555555-5555-4555-8555-555555555555"
OTHER_ID = "33333333-3333-4333-8333-333333333333"
THIRD_ID = "44444444-4444-4444-8444-444444444444"

NEW = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
       "defaultSyncDatabaseId": "team-db"}


def _retired_location():
    primary = bucket_row(PRIMARY_ID, "team-data", "projects/", source="static", retired=True,
                         retiredAt="2026-12-01T00:00:00Z", bucketRegion="us-east-1", assetLayout="{assetId}",
                         isDefault=False)
    duplicate = bucket_row(DUPLICATE_ID, "team-data", "projects", source="static", retired=True,
                           retiredAt="2026-12-01T00:00:00Z", bucketRegion="us-east-1", assetLayout="{assetId}",
                           duplicateOfBucketId=PRIMARY_ID, isDefault=False)
    return [primary, duplicate]


def _runtime_row(bucket_id, bucket_name, prefix, **attributes):
    return bucket_row(bucket_id, bucket_name, prefix, source="runtime", status="pending", bucketRegion="us-east-1",
                      isDefault=False, **attributes)


def _seed(doubles, rows=()):
    doubles["databaseStorage"].put_item(Item={"databaseId": "team-db", "description": "db"})
    for row in rows:
        doubles["s3AssetBucketsStorage"].put_item(Item=row)


def _items(doubles):
    return {item["bucketId"]: item for item in doubles["s3AssetBucketsStorage"].scan()["Items"]}


class _Recorder:
    """Records the table calls of one request in order: put_item, the transaction and every read."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def __enter__(self):
        client = self.table.meta.client
        self._patches = []
        for target, name in ((self.table, "put_item"), (self.table, "scan"), (self.table, "query"),
                             (client, "transact_write_items")):
            real = getattr(target, name)

            def recorded(*args, _real=real, _name=name, **kwargs):
                self.calls.append((_name, kwargs))
                return _real(*args, **kwargs)

            active = patch.object(target, name, recorded)
            active.start()
            self._patches.append(active)
        return self

    def __exit__(self, *exc):
        for active in reversed(self._patches):
            active.stop()

    def after_write(self):
        index = next(position for position, (name, _) in enumerate(self.calls)
                     if name in ("put_item", "transact_write_items"))
        return self.calls[index + 1:]


def _after_write(table, action):
    """Runs `action` once right after the request's own write (a put or the revive transaction): another
    writer that stored its row in between."""
    state = {"done": False}
    client = table.meta.client
    real_put, real_transact = table.put_item, client.transact_write_items

    def put(*args, **kwargs):
        result = real_put(*args, **kwargs)
        if not state["done"]:
            state["done"] = True
            action()
        return result

    def transact(*args, **kwargs):
        result = real_transact(*args, **kwargs)
        if not state["done"]:
            state["done"] = True
            action()
        return result

    return patch.object(table, "put_item", put), patch.object(client, "transact_write_items", transact)


def _stale_index(doubles):
    """bucketNameGSI as an eventually consistent index can answer: the rows as they were before the request."""
    snapshot = list(doubles["s3AssetBucketsStorage"].scan()["Items"])
    return patch.object(service, "_bucket_rows",
                        lambda name: [row for row in snapshot if row.get("bucketName") == name])


@pytest.mark.unit
class TestRecheckIsAConsistentTableRead:
    @pytest.mark.parametrize("revive", [False, True], ids=["create", "revive"])
    def test_the_read_after_the_write_is_a_consistent_scan_of_the_table(self, revive):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _seed(doubles, _retired_location() if revive else ())
            with _Recorder(doubles["s3AssetBucketsStorage"]) as recorder:
                status, body = call(event("POST", "/buckets/register", body=NEW))
        assert status == (200 if revive else 201), body
        reads = recorder.after_write()
        assert reads, "no read after the write"
        for name, kwargs in reads:
            assert name == "scan" and kwargs.get("ConsistentRead") is True and "IndexName" not in kwargs

    @pytest.mark.parametrize("revive", [False, True], ids=["create", "revive"])
    def test_a_row_another_writer_stored_after_this_write_undoes_it_even_when_the_index_lags(self, revive):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            stored = _retired_location() if revive else []
            _seed(doubles, stored)
            table = doubles["s3AssetBucketsStorage"]

            def other_writer():
                table.put_item(Item=_runtime_row(OTHER_ID, "team-data", "projects/sub/"))

            put_patch, transact_patch = _after_write(table, other_writer)
            with _stale_index(doubles), put_patch, transact_patch:
                status, body = call(event("POST", "/buckets/register", body=NEW))
            items = _items(doubles)
        assert (status, body["message"]) == (409, service.MSG_CONCURRENT)
        # The other writer's row stays; this request left nothing of its own behind.
        assert OTHER_ID in items
        if revive:
            assert items[PRIMARY_ID] == stored[0] and items[DUPLICATE_ID] == stored[1]
        else:
            assert set(items) == {OTHER_ID}
        assert audit.call_count == 0


@pytest.mark.unit
class TestRegistrationLimit:
    def test_a_location_with_a_duplicate_row_counts_once(self):
        # A revived location stored as two rows is one registration: with a limit of two, one more fits.
        with world(service, RuleEnforcer(allow_all()), max_count=2) as (call, doubles, audit):
            _seed(doubles, [_runtime_row(PRIMARY_ID, "team-data", "projects/"),
                            _runtime_row(DUPLICATE_ID, "team-data", "projects", duplicateOfBucketId=PRIMARY_ID)])
            status, body = call(event("POST", "/buckets/register", body={**NEW, "bucketName": "more-data"}))
        assert status == 201, body

    def test_deleted_and_configuration_rows_do_not_count(self):
        with world(service, RuleEnforcer(allow_all()), max_count=1) as (call, doubles, audit):
            _seed(doubles, [_runtime_row(OTHER_ID, "old-data", "a/", retired=True),
                            bucket_row(THIRD_ID, "config-data", "/", source="static", isDefault=False)])
            status, body = call(event("POST", "/buckets/register", body=NEW))
        assert status == 201, body

    def test_the_limit_is_refused_before_the_write(self):
        with world(service, RuleEnforcer(allow_all()), max_count=1) as (call, doubles, audit):
            _seed(doubles, [_runtime_row(OTHER_ID, "other-data", "a/")])
            status, body = call(event("POST", "/buckets/register", body=NEW))
            items = _items(doubles)
        assert (status, body["message"]) == (400, service.MSG_LIMIT)
        assert set(items) == {OTHER_ID}

    @pytest.mark.parametrize("revive", [False, True], ids=["create", "revive"])
    def test_a_registration_another_writer_stored_meanwhile_past_the_limit_undoes_this_one(self, revive):
        with world(service, RuleEnforcer(allow_all()), max_count=1) as (call, doubles, audit):
            stored = _retired_location() if revive else []
            _seed(doubles, stored)
            table = doubles["s3AssetBucketsStorage"]

            def other_writer():
                table.put_item(Item=_runtime_row(OTHER_ID, "other-data", "a/"))

            put_patch, transact_patch = _after_write(table, other_writer)
            with put_patch, transact_patch:
                status, body = call(event("POST", "/buckets/register", body=NEW))
            items = _items(doubles)
        assert (status, body["message"]) == (400, service.MSG_LIMIT)
        assert OTHER_ID in items
        if revive:
            assert items[PRIMARY_ID] == stored[0] and items[DUPLICATE_ID] == stored[1]
        else:
            assert set(items) == {OTHER_ID}
        assert audit.call_count == 0
