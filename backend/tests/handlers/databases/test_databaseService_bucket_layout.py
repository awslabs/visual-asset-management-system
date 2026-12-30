# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`GET /database/{databaseId}` and `GET /database` answer `bucketLayout`, the folder layout of the database's
bucket registration (#1735), beside the `bucketName` and `baseAssetsPrefix` they already read from that row:
the row's stored `assetLayout` (`{assetId}` or `{databaseId}/{assetId}`), `{assetId}` for a row that stores
none (a configured bucket of an earlier release) or an unknown value, and null when the database has no
bucket or no registration row answers its `defaultBucketId`. The field is additive: every other field
answers as before."""

from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.types import TypeSerializer

from backend.backend.handlers.databases import databaseService as svc

DATABASE_ID = "survey"
BUCKET_ID = "11111111-2222-4333-8444-555555555555"
AUTHENTICATED = {"tokens": ["some-user"], "roles": ["admin"], "mfaEnabled": False}


class _AllowingEnforcer:
    def __init__(self, claims_and_roles):
        pass

    def enforce(self, obj, act):
        return True


@pytest.fixture
def allow(monkeypatch):
    monkeypatch.setattr(svc, "CasbinEnforcer", _AllowingEnforcer)


@pytest.fixture
def tables(monkeypatch):
    """The database table (`get_item`), the asset buckets table (`query` by bucketId, the row the handler
    reads) and the low-level client the listing scans with."""
    database_table = MagicMock(name="database_table")
    buckets_table = MagicMock(name="buckets_table")
    resource = MagicMock(name="dynamodb")
    resource.Table.side_effect = lambda name: buckets_table if name == svc.s3_asset_buckets_table \
        else database_table
    monkeypatch.setattr(svc, "dynamodb", resource)
    client = MagicMock(name="dbClient")
    monkeypatch.setattr(svc, "dbClient", client)
    return database_table, buckets_table, client


def _database(**fields):
    return {"databaseId": DATABASE_ID, "description": "a database", "dateCreated": "2026-01-01",
            "defaultBucketId": BUCKET_ID, **fields}


def _registration(**fields):
    return {"bucketId": BUCKET_ID, "bucketName:baseAssetsPrefix": "scans:lidar/", "bucketName": "scans",
            "baseAssetsPrefix": "lidar/", **fields}


def _serialize(row):
    serializer = TypeSerializer()
    return {k: serializer.serialize(v) for k, v in row.items()}


# (registration row fields, expected bucketLayout)
CASES = [
    ({"source": "runtime", "assetLayout": "{databaseId}/{assetId}"}, "{databaseId}/{assetId}"),
    ({"source": "runtime", "assetLayout": "{assetId}"}, "{assetId}"),
    ({"source": "static", "assetLayout": "{databaseId}/{assetId}"}, "{databaseId}/{assetId}"),
    # A configured row that stores no layout (written by an earlier release) reads {assetId}.
    ({}, "{assetId}"),
    ({"assetLayout": "something-else"}, "{assetId}"),
]


@pytest.mark.unit
class TestGetDatabase:

    @pytest.mark.parametrize("row, layout", CASES)
    def test_answers_the_layout_of_the_registration_row(self, allow, tables, row, layout):
        database_table, buckets_table, _ = tables
        database_table.get_item.return_value = {"Item": _database()}
        buckets_table.query.return_value = {"Items": [_registration(**row)]}
        body = svc.get_database(DATABASE_ID, claims_and_roles=AUTHENTICATED).dict()
        assert body["bucketLayout"] == layout
        assert body["bucketName"] == "scans" and body["baseAssetsPrefix"] == "lidar/"

    def test_is_null_without_a_registration_row(self, allow, tables):
        database_table, buckets_table, _ = tables
        database_table.get_item.return_value = {"Item": _database()}
        buckets_table.query.return_value = {"Items": []}
        body = svc.get_database(DATABASE_ID, claims_and_roles=AUTHENTICATED).dict()
        assert "bucketLayout" in body and body["bucketLayout"] is None
        assert body["bucketName"] is None

    def test_is_null_for_a_database_without_a_bucket(self, allow, tables):
        database_table, buckets_table, _ = tables
        database_table.get_item.return_value = {"Item": _database(defaultBucketId=None)}
        body = svc.get_database(DATABASE_ID, claims_and_roles=AUTHENTICATED).dict()
        assert body["bucketLayout"] is None
        buckets_table.query.assert_not_called()


@pytest.mark.unit
class TestListDatabases:

    def test_answers_each_rows_layout_and_null_without_a_registration(self, allow, tables):
        _, buckets_table, client = tables
        other_bucket = "99999999-2222-4333-8444-555555555555"
        client.scan.return_value = {"Items": [
            _serialize(_database()),
            _serialize(_database(databaseId="plant", defaultBucketId=other_bucket)),
            _serialize({"databaseId": "loose", "description": "", "dateCreated": "2026-01-01"}),
        ]}
        rows = {BUCKET_ID: [_registration(source="runtime", assetLayout="{databaseId}/{assetId}")], other_bucket: []}

        def query(**kwargs):
            bucket_id = kwargs["KeyConditionExpression"].get_expression()["values"][1]
            return {"Items": rows[bucket_id]}

        buckets_table.query.side_effect = query
        body = svc.get_databases({}, claims_and_roles=AUTHENTICATED).dict()
        layouts = {item["databaseId"]: item["bucketLayout"] for item in body["Items"]}
        assert layouts == {DATABASE_ID: "{databaseId}/{assetId}", "plant": None, "loose": None}
