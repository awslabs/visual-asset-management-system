# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reserved folder names as database ids on a `{databaseId}/{assetId}` registration (#1979, requirement 8).

On such a registration a database's id is the first folder of its assets' keys, and bucket sync skips every
key with a reserved folder segment (`pipeline`, `previews`, `temp-uploads`, ...). A new database cannot take a
reserved name on any registration (the create model refuses it), so the layout adds the refusal for a database
from before that rule moving onto such a registration: 400 with a fixed message, after authorization. Onto an
`{assetId}` registration (or a row from an earlier version, which carries no layout) the move is allowed.
"""

import json
from unittest.mock import MagicMock

import pytest

from backend.backend.common.bucketRegistrations import RESERVED_DATABASE_ID_MESSAGE, database_id_reserved_on
from backend.backend.common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS
from backend.backend.handlers.databases import createDatabase as create_handler
from backend.backend.handlers.databases import databaseService as svc
from backend.tests.handlers.databases import test_database_bucket_choice as choice
from backend.tests.handlers.databases.test_database_bucket_choice import (  # noqa: F401 - fixtures
    ALL_BUCKETS,
    ALL_DATABASES,
    ALL_ROUTES,
    CLAIMS,
    role,
)
from backend.tests.handlers.databases.test_databaseService_targeted_update import (  # noqa: F401 - fixtures
    FakeDatabaseTable,
    _stored_database,
    wire,
)

DATABASE_LAYOUT = "11aa22bb-c092-475f-978a-d39e5d5a2657"
ASSET_LAYOUT = "22bb33cc-c092-475f-978a-d39e5d5a2657"
EARLIER = "33cc44dd-c092-475f-978a-d39e5d5a2657"
ROWS = {
    DATABASE_LAYOUT: {"bucketId": DATABASE_LAYOUT, "bucketName": "team-a-assets", "baseAssetsPrefix": "team1/",
                      "assetLayout": "{databaseId}/{assetId}"},
    ASSET_LAYOUT: {"bucketId": ASSET_LAYOUT, "bucketName": "team-a-assets", "baseAssetsPrefix": "team2/",
                   "assetLayout": "{assetId}"},
    EARLIER: {"bucketId": EARLIER, "bucketName": "team-a-assets", "baseAssetsPrefix": "/"},
}


@pytest.fixture
def create_tables(monkeypatch):
    """The database table (a mock) and the buckets table answering from ROWS by bucketId."""
    database_table = MagicMock()
    buckets_table = MagicMock()
    buckets_table.query.side_effect = lambda **kwargs: {
        "Items": [ROWS[v] for v in [kwargs["KeyConditionExpression"].get_expression()["values"][1]]
                  if v in ROWS]}
    resource = MagicMock()
    resource.Table.side_effect = lambda name: buckets_table if name == create_handler.s3_asset_buckets_table \
        else database_table
    monkeypatch.setattr(create_handler, "dynamodb", resource)
    monkeypatch.setattr(create_handler, "request_to_claims", lambda event: CLAIMS)
    monkeypatch.setattr(create_handler, "log_action", MagicMock())
    return database_table


def _create(database_id, bucket_id):
    event = choice._create_event(bucket_id)
    body = json.loads(event["body"])
    body["databaseId"] = database_id
    event["body"] = json.dumps(body)
    return create_handler.lambda_handler(event, None)


@pytest.mark.unit
class TestTheRule:
    @pytest.mark.parametrize("name", sorted(RESERVED_S3_PREFIX_FOLDERS))
    def test_every_reserved_name_is_refused_on_a_database_layout(self, name):
        assert database_id_reserved_on(ROWS[DATABASE_LAYOUT], name)
        assert not database_id_reserved_on(ROWS[ASSET_LAYOUT], name)
        assert not database_id_reserved_on(ROWS[EARLIER], name)

    def test_case_does_not_matter_and_other_names_are_not_reserved(self):
        assert database_id_reserved_on(ROWS[DATABASE_LAYOUT], "Previews")
        assert not database_id_reserved_on(ROWS[DATABASE_LAYOUT], "previews-team")


@pytest.mark.unit
class TestDatabaseCreate:
    @pytest.mark.parametrize("bucket_id", [DATABASE_LAYOUT, ASSET_LAYOUT, EARLIER])
    def test_a_reserved_name_is_refused_on_every_registration(self, role, create_tables, bucket_id):
        role(ALL_ROUTES, ALL_DATABASES, ALL_BUCKETS)
        response = _create("previews", bucket_id)
        assert response["statusCode"] == 400
        create_tables.put_item.assert_not_called()

    def test_an_ordinary_name_is_accepted_on_a_database_layout_registration(self, role, create_tables):
        role(ALL_ROUTES, ALL_DATABASES, ALL_BUCKETS)
        assert _create("team-a-db", DATABASE_LAYOUT)["statusCode"] == 200


@pytest.mark.unit
class TestDatabaseUpdate:
    def _handler(self, wire_fn, database_id, bucket_id, stored_bucket=ASSET_LAYOUT):  # noqa: F811
        table = FakeDatabaseTable(_stored_database(databaseId=database_id, defaultBucketId=stored_bucket))
        wire_fn(table, bucket_items=[ROWS[bucket_id]])
        return table, svc.update_database_handler({}, {"databaseId": database_id},
                                                  {"defaultBucketId": bucket_id}, CLAIMS)

    def test_a_reserved_database_cannot_move_onto_a_database_layout_registration(self, role, wire):  # noqa: F811
        role(ALL_DATABASES, ALL_BUCKETS)
        table, response = self._handler(wire, "workspace", DATABASE_LAYOUT)
        assert response["statusCode"] == 400
        assert json.loads(response["body"]) == {"message": RESERVED_DATABASE_ID_MESSAGE}
        assert table.update_item_calls == []

    def test_a_reserved_database_moves_onto_an_asset_id_registration(self, role, wire):  # noqa: F811
        role(ALL_DATABASES, ALL_BUCKETS)
        table, response = self._handler(wire, "workspace", EARLIER)
        assert response["statusCode"] == 200
        assert table.items["workspace"]["defaultBucketId"] == EARLIER

    def test_authorization_is_decided_first(self, role, wire):  # noqa: F811
        # A caller who may not read the bucket gets the bucket answer, never the reserved-name one.
        role(ALL_DATABASES)
        _, response = self._handler(wire, "workspace", DATABASE_LAYOUT)
        assert json.loads(response["body"]) == {"message": choice.REFUSAL}


@pytest.mark.unit
class TestBucketListingFields:
    """`GET /buckets` items carry the layout and the direct-write settings (#1979, requirement 10): a row
    from an earlier version reads as `{assetId}`, creating assets and not databases."""

    def test_the_stored_settings_and_the_defaults(self, role):
        role(ALL_BUCKETS)
        rows = [{**ROWS[DATABASE_LAYOUT], "autoCreateAssets": False, "autoCreateDatabases": True}, ROWS[EARLIER]]
        items = {item.bucketId: item.dict() for item in choice._list(rows)}
        assert {k: items[DATABASE_LAYOUT][k] for k in ("assetLayout", "autoCreateAssets", "autoCreateDatabases")} \
            == {"assetLayout": "{databaseId}/{assetId}", "autoCreateAssets": False, "autoCreateDatabases": True}
        assert {k: items[EARLIER][k] for k in ("assetLayout", "autoCreateAssets", "autoCreateDatabases")} \
            == {"assetLayout": "{assetId}", "autoCreateAssets": True, "autoCreateDatabases": False}
