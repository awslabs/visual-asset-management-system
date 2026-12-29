# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Continuation tokens of the asset, database, bucket and metadata schema listings are opaque and tied to the caller and the request (common.pagingToken).

Each listing runs through its Lambda handler over a small in-memory table and a stand-in
authorization that lists some rows to the caller and not others. For every listing:

- every NextToken is opaque: none of the table's key values can be read from it;
- a token is refused (400 "Invalid pagination token") when another user presents it, on another
  path or with another scope parameter, in the format listings used to issue (base64 JSON of the
  key), or after it expired;
- walking the listing one row per page returns every row the caller can read exactly once, in
  table order, and every token on the way is opaque.
"""
import json
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

from common import pagingToken
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing, legacy_token
from backend.tests.handlers.assets.test_assetService_history import _load as _load_asset_service
from backend.backend.handlers.databases import databaseService
from backend.backend.handlers.metadataschema import metadataSchemaService

HIDDEN = "hidden"
OPEN_DB = "db-open"
HIDDEN_DB = "db-hidden"
ENTITY = metadataSchemaService.MetadataSchemaEntityType.ASSET_METADATA.value


def _typed(value):
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, int):
        return {"N": str(value)}
    return {"S": str(value)}


class _Table:
    """A DynamoDB table double for scan and query: Limit, ExclusiveStartKey, LastEvaluatedKey."""

    def __init__(self, rows, key_attrs, partition_attr=None):
        self.rows = [{k: _typed(v) for k, v in row.items()} for row in rows]
        self.key_attrs = key_attrs
        self.partition_attr = partition_attr

    def _key(self, row):
        return {k: row[k] for k in self.key_attrs}

    def _page(self, rows, kwargs):
        start = 0
        esk = kwargs.get("ExclusiveStartKey")
        if esk is not None:
            keys = [self._key(r) for r in rows]
            assert esk in keys, f"start key not in this read: {esk}"
            start = keys.index(esk) + 1
        limit = kwargs.get("Limit", len(rows))
        page = rows[start:start + limit]
        response = {"Items": page}
        if start + limit < len(rows):
            response["LastEvaluatedKey"] = self._key(page[-1])
        return response

    def scan(self, **kwargs):
        return self._page(self.rows, kwargs)

    def query(self, **kwargs):
        value = next(iter(kwargs["ExpressionAttributeValues"].values()))
        return self._page([r for r in self.rows if r[self.partition_attr] == value], kwargs)


class _Enforcer:
    """Allows the API route, and a row only when no attribute value is marked hidden."""

    def __init__(self, claims_and_roles=None):
        pass

    def enforceAPI(self, event, *args, **kwargs):
        return True

    def enforce(self, obj, action, *args, **kwargs):
        return not any(isinstance(v, str) and HIDDEN in v for v in obj.values())


def _event(user, path, path_parameters=None, query=None, method="GET"):
    return {
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {"lambda": {"vams:tokens": json.dumps([user])}},
            "requestId": "req",
        },
        "pathParameters": path_parameters or {},
        "queryStringParameters": dict(query or {}),
        "headers": {},
    }


def _claims(event):
    return {"tokens": json.loads(event["requestContext"]["authorizer"]["lambda"]["vams:tokens"]),
            "roles": [], "externalAttributes": [], "mfaEnabled": True}


class _Listing:
    """One listing: its handler, its table, the request, and a variant request it must not resume."""

    name = ""
    item_id = ""

    def rows(self):
        raise NotImplementedError

    def table(self):
        raise NotImplementedError

    def request(self):
        """(path, path parameters, query)"""
        raise NotImplementedError

    def other_request(self):
        raise NotImplementedError

    def patches(self, stack, table):
        raise NotImplementedError

    def handler(self):
        raise NotImplementedError

    def items(self, body):
        return body["Items"]

    def call(self, user, token=None, page_size=1, request=None):
        path, path_parameters, query = request or self.request()
        query = dict(query)
        query["pageSize"] = str(page_size)
        if token is not None:
            query["startingToken"] = token
        event = _event(user, path, path_parameters, query)
        table = self.table()
        with ExitStack() as stack:
            self.patches(stack, table)
            response = self.handler()(event, MagicMock())
        body = json.loads(response["body"])
        return response["statusCode"], body

    def visible_ids(self):
        return [r[self.item_id] for r in self.rows() if not any(HIDDEN in str(v) for v in r.values())]

    def hidden_values(self):
        values = set()
        for row in self.rows():
            if any(HIDDEN in str(v) for v in row.values()):
                values |= {str(row[k]) for k in self.table().key_attrs}
        return values


class _AllAssets(_Listing):
    name = "H1 GET /assets"
    item_id = "assetId"

    def rows(self):
        return [
            {"databaseId": HIDDEN_DB, "assetId": "asset-hidden-1", "assetName": "n"},
            {"databaseId": OPEN_DB, "assetId": "a1", "assetName": "n"},
            {"databaseId": HIDDEN_DB, "assetId": "asset-hidden-2", "assetName": "n"},
            {"databaseId": OPEN_DB, "assetId": "a2", "assetName": "n"},
        ]

    def table(self):
        return _Table(self.rows(), ["databaseId", "assetId"], "databaseId")

    def request(self):
        return "/assets", {}, {}

    def other_request(self):
        return f"/database/{OPEN_DB}/assets", {"databaseId": OPEN_DB}, {}

    def patches(self, stack, table):
        m = _load_asset_service()
        client = MagicMock()
        client.scan.side_effect = table.scan
        client.query.side_effect = table.query
        stack.enter_context(patch.object(m, "dynamodb_client", client))
        stack.enter_context(patch.object(m, "CasbinEnforcer", _Enforcer))
        stack.enter_context(patch.object(m, "request_to_claims", side_effect=_claims))
        stack.enter_context(patch.object(m, "enrich_asset_listing_page", side_effect=lambda items: items))
        stack.enter_context(patch.object(m, "format_asset_response", side_effect=lambda item: item))

    def handler(self):
        return _load_asset_service().lambda_handler


class _DatabaseAssets(_AllAssets):
    name = "H2 GET /database/{databaseId}/assets"

    def rows(self):
        return [
            {"databaseId": OPEN_DB, "assetId": "asset-hidden-1", "assetName": "n"},
            {"databaseId": OPEN_DB, "assetId": "a1", "assetName": "n"},
            {"databaseId": OPEN_DB, "assetId": "asset-hidden-2", "assetName": "n"},
            {"databaseId": OPEN_DB, "assetId": "a2", "assetName": "n"},
        ]

    def request(self):
        return f"/database/{OPEN_DB}/assets", {"databaseId": OPEN_DB}, {}

    def other_request(self):
        return "/database/db-other/assets", {"databaseId": "db-other"}, {}

    def hidden_values(self):
        return {"asset-hidden-1", "asset-hidden-2"}


class _Databases(_Listing):
    name = "H3 GET /database"
    item_id = "databaseId"

    def rows(self):
        return [
            {"databaseId": "db-hidden-1", "description": "d", "dateCreated": "2026"},
            {"databaseId": "db-a", "description": "d", "dateCreated": "2026"},
            {"databaseId": "db-hidden-2", "description": "d", "dateCreated": "2026"},
            {"databaseId": "db-b", "description": "d", "dateCreated": "2026"},
        ]

    def table(self):
        return _Table(self.rows(), ["databaseId"])

    def request(self):
        return "/database", {}, {}

    def other_request(self):
        return "/database", {}, {"showDeleted": "true"}

    def patches(self, stack, table):
        client = MagicMock()
        client.scan.side_effect = table.scan
        stack.enter_context(patch.object(databaseService, "dbClient", client))
        stack.enter_context(patch.object(databaseService, "CasbinEnforcer", _Enforcer))
        stack.enter_context(patch.object(databaseService, "request_to_claims", side_effect=_claims))

    def handler(self):
        return databaseService.lambda_handler


class _Buckets(_Listing):
    name = "H4 GET /buckets"
    item_id = "bucketId"

    def rows(self):
        rows = [
            {"bucketId": "bucket-hidden-1", "bucketName": "vams-bucket-hidden-1", "baseAssetsPrefix": "/team-hidden-1/"},
            {"bucketId": "bucket-one", "bucketName": "vams-bucket-one", "baseAssetsPrefix": "/"},
            {"bucketId": "bucket-hidden-2", "bucketName": "vams-bucket-hidden-2", "baseAssetsPrefix": "/team-hidden-2/"},
            {"bucketId": "bucket-two", "bucketName": "vams-bucket-two", "baseAssetsPrefix": "/team-b/"},
        ]
        # Every row carries the table's sort key, as stored rows do.
        return [{**row, "bucketName:baseAssetsPrefix": f"{row['bucketName']}:{row['baseAssetsPrefix']}"}
                for row in rows]

    def table(self):
        # The S3AssetBucketsStorageTable key schema: partition key bucketId, sort key bucketName:baseAssetsPrefix.
        return _Table(self.rows(), ["bucketId", "bucketName:baseAssetsPrefix"])

    def request(self):
        return "/buckets", {}, {}

    def other_request(self):
        return "/buckets", {}, {"showDisconnected": "true"}

    def patches(self, stack, table):
        _Databases.patches(self, stack, table)
        # Each scan reads at least BUCKETS_FILL_SCAN_ROWS rows; at 1 a scan of this four-row table reads one
        # row per page as the other listings do, so the first token's cursor is a row the caller may not
        # read, and a page that fills before the table's end issues its token from the row that filled it.
        stack.enter_context(patch.object(databaseService, "BUCKETS_FILL_SCAN_ROWS", 1))

    handler = _Databases.handler


def _schema(schema_id, database_id):
    return {
        "metadataSchemaId": schema_id,
        "databaseId:metadataEntityType": f"{database_id}:{ENTITY}",
        "databaseId": database_id,
        "metadataSchemaEntityType": ENTITY,
        "schemaName": f"name-{schema_id}",
        "fields": json.dumps({"fields": []}),
        "enabled": True,
    }


class _AllSchemas(_Listing):
    name = "H5 GET /metadataschema"
    item_id = "metadataSchemaId"

    def rows(self):
        return [_schema("schema-hidden-1", HIDDEN_DB), _schema("s1", OPEN_DB),
                _schema("schema-hidden-2", HIDDEN_DB), _schema("s2", OPEN_DB)]

    def table(self):
        return _Table(self.rows(), ["metadataSchemaId", "databaseId:metadataEntityType"], "databaseId")

    def request(self):
        return "/metadataschema", {}, {}

    def other_request(self):
        return "/metadataschema", {}, {"databaseId": OPEN_DB}

    def patches(self, stack, table):
        client = MagicMock()
        client.scan.side_effect = table.scan
        client.query.side_effect = table.query
        stack.enter_context(patch.object(metadataSchemaService, "dynamodb_client", client))
        stack.enter_context(patch.object(metadataSchemaService, "CasbinEnforcer", _Enforcer))
        stack.enter_context(patch.object(metadataSchemaService, "request_to_claims", side_effect=_claims))

    def handler(self):
        return metadataSchemaService.lambda_handler

    def items(self, body):
        return body["Items"]


class _DatabaseSchemas(_AllSchemas):
    name = "H6 GET /metadataschema?databaseId="

    def rows(self):
        return [_schema("schema-hidden-1", OPEN_DB), _schema("s1", OPEN_DB),
                _schema("schema-hidden-2", OPEN_DB), _schema("s2", OPEN_DB)]

    def table(self):
        return _Table(self.rows(), ["databaseId", "metadataSchemaId", "databaseId:metadataEntityType"],
                      "databaseId")

    def request(self):
        return "/metadataschema", {}, {"databaseId": OPEN_DB}

    def other_request(self):
        return "/metadataschema", {}, {"databaseId": "db-other"}

    def hidden_values(self):
        return {"schema-hidden-1", "schema-hidden-2"}


class _DatabaseTypeSchemas(_DatabaseSchemas):
    name = "H7 GET /metadataschema?databaseId=&metadataEntityType="

    def table(self):
        return _Table(self.rows(), ["metadataSchemaId", "databaseId:metadataEntityType"],
                      "databaseId:metadataEntityType")

    def request(self):
        return "/metadataschema", {}, {"databaseId": OPEN_DB, "metadataEntityType": ENTITY}

    def other_request(self):
        return "/metadataschema", {}, {"databaseId": OPEN_DB,
                                       "metadataEntityType": metadataSchemaService.MetadataSchemaEntityType.FILE_METADATA.value}


LISTINGS = [_AllAssets(), _DatabaseAssets(), _Databases(), _Buckets(), _AllSchemas(), _DatabaseSchemas(),
            _DatabaseTypeSchemas()]


def _first_token(listing, user="alice"):
    status, body = listing.call(user)
    assert status == 200, body
    assert body.get("NextToken"), body
    return body["NextToken"]


@pytest.mark.unit
@pytest.mark.parametrize("listing", LISTINGS, ids=lambda listing: listing.name.split()[0])
class TestListingTokens:
    def test_every_token_is_opaque(self, listing):
        status, body = listing.call("alice")
        assert status == 200, body
        assert listing.items(body) == [], "the first row is not listed for this caller"
        assert_token_reveals_nothing(body["NextToken"], *listing.hidden_values())

    def test_another_user_cannot_resume_the_listing(self, listing):
        status, body = listing.call("bob", token=_first_token(listing))
        assert status == 400, body
        assert "Invalid pagination token" in body["message"]

    def test_the_token_does_not_resume_another_request(self, listing):
        status, body = listing.call("alice", token=_first_token(listing), request=listing.other_request())
        assert status == 400, body
        assert "Invalid pagination token" in body["message"]

    def test_a_start_key_in_the_earlier_format_is_refused(self, listing):
        key = listing.table()._key(listing.table().rows[1])
        status, body = listing.call("alice", token=legacy_token(key))
        assert status == 400, body
        assert "Invalid pagination token" in body["message"]

    def test_an_expired_token_is_refused(self, listing):
        token = _first_token(listing)
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS + 5
        with patch.object(pagingToken.time, "time", return_value=later):
            status, body = listing.call("alice", token=token)
        assert status == 400, body

    def test_walking_the_pages_returns_each_readable_row_once(self, listing):
        seen, token, pages = [], None, 0
        while True:
            status, body = listing.call("alice", token=token)
            assert status == 200, body
            seen += [item[listing.item_id] for item in listing.items(body)]
            token = body.get("NextToken")
            pages += 1
            if not token:
                break
            assert_token_reveals_nothing(token, *listing.hidden_values())
            assert pages < 20
        assert seen == listing.visible_ids()

    def test_a_large_page_returns_the_same_rows(self, listing):
        status, body = listing.call("alice", page_size=100)
        assert status == 200, body
        assert [item[listing.item_id] for item in listing.items(body)] == listing.visible_ids()
        assert not body.get("NextToken")


SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:paging-test"  # placeholder, tests only  # pragma: allowlist secret - test fixture, a placeholder secret ARN in the all-zero account, not a credential


@pytest.fixture
def secret_client(monkeypatch):
    """The process reads its key from this Secrets Manager stand-in, as a cold Lambda would."""
    pagingToken._state.update(key=None, aead=None, aead_key=None, client=None, failure=None)
    monkeypatch.setattr(pagingToken, "KEY_FAILURE_RETRY_SECONDS", 0.0)
    monkeypatch.setenv(pagingToken.SECRET_ARN_ENV, SECRET_ARN)
    client = MagicMock()
    client.get_secret_value.return_value = {"SecretString": "k" * 64}
    with patch("boto3.client", return_value=client):
        yield client


@pytest.mark.unit
@pytest.mark.parametrize("listing", LISTINGS, ids=lambda listing: listing.name.split()[0])
class TestListingKeyReads:
    def test_a_listing_on_one_page_reads_no_key(self, listing, secret_client):
        status, body = listing.call("alice", page_size=100)
        assert status == 200 and not body.get("NextToken"), body
        assert secret_client.get_secret_value.call_count == 0

    def test_walking_every_page_reads_the_key_once(self, listing, secret_client):
        token, pages = None, 0
        while True:
            status, body = listing.call("alice", token=token)
            assert status == 200, body
            pages += 1
            token = body.get("NextToken")
            if not token:
                break
        assert pages > 2
        assert secret_client.get_secret_value.call_count == 1

    def test_an_unreadable_key_is_a_500_naming_nothing_and_the_next_request_tries_again(self, listing,
                                                                                       secret_client):
        secret_client.get_secret_value.side_effect = [RuntimeError(f"AccessDeniedException on {SECRET_ARN}"),
                                                      {"SecretString": "k" * 64}]
        status, body = listing.call("alice")
        assert status == 500, body
        text = json.dumps(body)
        assert SECRET_ARN not in text and "AccessDenied" not in text and "secret" not in text.lower()
        assert pagingToken._state["key"] is None
        status, body = listing.call("alice")
        assert status == 200 and body.get("NextToken"), body
        assert secret_client.get_secret_value.call_count == 2
