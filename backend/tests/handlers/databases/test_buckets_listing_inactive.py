# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /buckets with showInactive (#1735): every registration that is not active is listed too
(disconnected, and run-time ones that are pending or disabled), each under the same per-row `bucket` GET,
with the registration's source, state and history. The default listing is unchanged: active rows only.
Read on a table built from the CDK definition, paged with the listing's own token."""

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.databases import databaseService
from backend.tests.handlers.compliance import _cdkTables

READER = {"tokens": ["reader"]}

ROWS = [
    {"bucketId": "a0000000-0000-4000-8000-000000000001", "bucketName": "configured", "baseAssetsPrefix": "/"},
    {"bucketId": "a0000000-0000-4000-8000-000000000002", "bucketName": "gone", "baseAssetsPrefix": "/",
     "retired": True, "retiredAt": "2026-01-01T00:00:00+00:00"},
    {"bucketId": "a0000000-0000-4000-8000-000000000003", "bucketName": "team-data", "baseAssetsPrefix": "a/",
     "source": "runtime", "status": "pending", "defaultSyncDatabaseId": "team-db",
     "registeredAt": "2026-02-01T00:00:00+00:00", "description": "Team data",
     "transitions": [{"at": "2026-02-01T00:00:00+00:00", "from": "none", "to": "runtime:pending", "by": "u"}]},
    {"bucketId": "a0000000-0000-4000-8000-000000000004", "bucketName": "team-data", "baseAssetsPrefix": "b/",
     "source": "runtime", "status": "disabled", "activatedAt": "2026-02-02T00:00:00+00:00"},
    {"bucketId": "a0000000-0000-4000-8000-000000000005", "bucketName": "team-data", "baseAssetsPrefix": "c/",
     "source": "runtime", "status": "active", "tagSyncedObjects": False},
]


def _listing(query, rows=ROWS, readable=lambda obj: True):
    enforcer = MagicMock()
    enforcer.enforce.side_effect = lambda obj, action: readable(obj)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table_name = databaseService.s3_asset_buckets_table
        cdk_table = _cdkTables.storage_tables()["dynamoTables/s3AssetBucketsStorage"]
        resource.create_table(**cdk_table.create_table_kwargs(table_name))
        table = resource.Table(table_name)
        for row in rows:
            table.put_item(Item={**row, "bucketName:baseAssetsPrefix": f"{row['bucketName']}:{row['baseAssetsPrefix']}"})
        with patch.object(databaseService, "dbClient", client), \
                patch.object(databaseService, "CasbinEnforcer", return_value=enforcer):
            pages, token = [], None
            while True:
                params = dict(query)
                if token:
                    params["startingToken"] = token
                result = databaseService.get_buckets(params, READER)
                pages.append(result)
                token = result.NextToken
                if not token:
                    return pages


def _ids(pages):
    return sorted(item.bucketId[-1] for page in pages for item in page.Items)


@pytest.mark.unit
class TestBucketsListingInactive:
    def test_the_default_listing_offers_active_registrations_only(self):
        assert _ids(_listing({})) == ["1", "5"]

    def test_show_disconnected_adds_only_the_disconnected_ones(self):
        assert _ids(_listing({"showDisconnected": "true"})) == ["1", "2", "5"]

    def test_show_inactive_lists_every_registration(self):
        pages = _listing({"showInactive": "true"})
        items = {item.bucketId[-1]: item for page in pages for item in page.Items}
        assert sorted(items) == ["1", "2", "3", "4", "5"]
        assert items["2"].status == "disconnected" and items["2"].retiredAt
        assert items["3"].status == "pending" and items["3"].source == "runtime"
        assert items["3"].defaultSyncDatabaseId == "team-db" and items["3"].description == "Team data"
        assert items["3"].registeredAt and items["3"].transitions[0]["to"] == "runtime:pending"
        assert items["4"].status == "disabled" and items["4"].activatedAt
        assert items["5"].tagSyncedObjects is False and items["1"].tagSyncedObjects is True

    def test_each_row_still_needs_a_bucket_read(self):
        pages = _listing({"showInactive": "true"},
                         readable=lambda obj: obj["bucketName"] != "team-data")
        assert _ids(pages) == ["1", "2"]

    def test_the_listing_pages_past_one_page(self):
        pages = _listing({"showInactive": "true", "pageSize": 2})
        assert len(pages) >= 3
        assert _ids(pages) == ["1", "2", "3", "4", "5"]
