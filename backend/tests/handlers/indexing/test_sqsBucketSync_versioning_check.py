# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``is_versioning_enabled``: the versioning status of a bucket registration, answered from the
registration row.

The S3 asset buckets table's key is ``bucketId`` (partition) plus ``bucketName:baseAssetsPrefix``
(sort), so a ``GetItem`` whose key names only ``bucketId`` is refused with a ``ValidationException``.
``is_versioning_enabled`` read the row that way, so whenever its cache entry had expired (the cache
lives 60 seconds) the read failed and the function answered ``False`` for every bucket, versioned or
not (#1994). On the ``init`` import-marker path that turns the marker's removal into a plain
``DeleteObject``, which leaves the marker's version behind as a noncurrent version on a versioned
bucket. The marker path itself is covered by ``test_sqsBucketSync_init_marker.py``.

The table fake here enforces the two-part key, so a read without the sort key fails as it would in
DynamoDB.
"""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

_BUCKET_ID = "reg-1"
_SORT_KEY = "assets:db/"
# The handler's cache key for a registration's versioning status.
_CACHE_KEY = _BUCKET_ID + ":versioning"

# _load() caches the module across test files, so every attribute replaced here is restored.
_PATCHED_ATTRS = ("dynamodb", "s3_asset_buckets_table")

_REGISTRATION = {"bucketId": _BUCKET_ID, "bucketName:baseAssetsPrefix": _SORT_KEY,
                 "bucketName": "assets", "baseAssetsPrefix": "db/", "isVersioningEnabled": True}


def _validation_exception(message):
    return ClientError({"Error": {"Code": "ValidationException", "Message": message}}, "GetItem")


class _TwoKeyTable:
    """``get_item`` and ``query`` of a table whose key is a partition key plus a sort key, served
    from ``rows``. A ``get_item`` key that lacks the sort key raises ``ValidationException``."""

    def __init__(self, rows):
        self.rows = rows
        self.get_item_keys = []
        self.queried_bucket_ids = []

    def get_item(self, Key):
        self.get_item_keys.append(dict(Key))
        if set(Key) != {"bucketId", "bucketName:baseAssetsPrefix"}:
            raise _validation_exception("The provided key element does not match the schema")
        for registration in self.rows:
            if all(registration.get(k) == v for k, v in Key.items()):
                return {"Item": dict(registration)}
        return {}

    def query(self, KeyConditionExpression, **_):
        # The handler's expression is Key('bucketId').eq(<id>), which boto3 keeps as (attribute, value);
        # only that shape answers, so a query on any other attribute fails the test instead of passing.
        attribute, bucket_id = KeyConditionExpression._values
        assert attribute.name == "bucketId"
        self.queried_bucket_ids.append(bucket_id)
        items = []
        for registration in self.rows:
            if registration["bucketId"] == bucket_id:
                items.append(dict(registration))
        return {"Items": items}


@pytest.fixture
def table():
    m = _load()
    saved = {name: getattr(m, name) for name in _PATCHED_ATTRS}
    table = _TwoKeyTable([dict(_REGISTRATION)])
    dynamodb = MagicMock()
    dynamodb.Table.return_value = table
    m.dynamodb = dynamodb
    m.s3_asset_buckets_table = "s3AssetBuckets"
    m.s3_buckets_cache.clear()
    yield table
    m.s3_buckets_cache.clear()
    for name, value in saved.items():
        setattr(m, name, value)


@pytest.mark.unit
class TestReadsTheRegistrationByItsPartitionKey:
    def test_a_versioned_bucket_answers_true(self, table):
        assert _load().is_versioning_enabled(_BUCKET_ID) is True

    def test_the_row_is_read_with_a_query_on_bucket_id_and_no_get_item(self, table):
        _load().is_versioning_enabled(_BUCKET_ID)
        # A get_item without the sort key is the read that failed; none is issued.
        assert table.get_item_keys == []
        assert table.queried_bucket_ids == [_BUCKET_ID]

    def test_a_non_versioned_bucket_answers_false(self, table):
        table.rows = [{**_REGISTRATION, "isVersioningEnabled": False}]
        assert _load().is_versioning_enabled(_BUCKET_ID) is False

    def test_an_unknown_registration_answers_false(self, table):
        table.rows = []
        assert _load().is_versioning_enabled("reg-none") is False


@pytest.mark.unit
class TestCache:
    def test_a_cached_answer_is_returned_without_a_read(self, table):
        m = _load()
        m.s3_buckets_cache.set(_CACHE_KEY, False)
        assert m.is_versioning_enabled(_BUCKET_ID) is False
        assert table.queried_bucket_ids == [] and table.get_item_keys == []

    def test_the_answer_is_cached_after_a_read(self, table):
        m = _load()
        assert m.is_versioning_enabled(_BUCKET_ID) is True
        assert m.s3_buckets_cache.get(_CACHE_KEY) is True
        assert m.is_versioning_enabled(_BUCKET_ID) is True
        assert len(table.queried_bucket_ids) == 1

    def test_an_expired_entry_is_read_again_and_the_versioned_answer_survives(self, table):
        # The reported case: the entry an earlier lookup wrote has expired by the time the init marker
        # is handled, so the status is read from the table, and must be the row's.
        m = _load()
        m.s3_buckets_cache.set(_CACHE_KEY, False, ttl=-1)
        assert m.s3_buckets_cache.get(_CACHE_KEY) is None
        assert m.is_versioning_enabled(_BUCKET_ID) is True
