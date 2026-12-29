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


def _listing(query, rows=ROWS, readable=lambda obj: True, deployment_account_id="", enforcer=None):
    enforcer = enforcer or MagicMock()
    enforcer.enforce.side_effect = lambda obj, action: readable(obj)
    # The advisory decisions (row permissions, the fallback database) go through the unaudited service object.
    enforcer.service_object.enforce.side_effect = lambda obj, action: readable(obj)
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
                result = databaseService.get_buckets(params, READER, deployment_account_id)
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


DEPLOYMENT = "123456789012"  # public-text: fixture
OTHER_ACCOUNT = "210987654321"  # public-text: fixture


@pytest.mark.unit
class TestTheFallbackDatabaseIsAnsweredToItsReadersOnly:
    """`defaultSyncDatabaseId` is answered only when the caller may read that database (one advisory decision
    per distinct id of a page, through the unaudited service object, so its refusal is a probe-marked denial),
    else null; a reader of the registrations is not told other teams' database ids."""

    ROWS = [{**row, "defaultSyncDatabaseId": "team-db"} for row in ROWS]

    def test_a_reader_of_the_database_gets_the_id_and_another_reader_gets_null(self):
        for may_read, expected in ((True, "team-db"), (False, None)):
            pages = _listing({"showInactive": "true"}, rows=self.ROWS,
                             readable=lambda obj, may_read=may_read: obj.get("object__type") != "database" or may_read)
            answers = {item.defaultSyncDatabaseId for page in pages for item in page.Items}
            assert answers == {expected}

    def test_one_unaudited_decision_per_distinct_id_of_a_page(self):
        enforcer = MagicMock()
        rows = self.ROWS + [{"bucketId": "a0000000-0000-4000-8000-000000000006", "bucketName": "other",
                             "baseAssetsPrefix": "/", "defaultSyncDatabaseId": "other-db"}]
        _listing({"showInactive": "true"}, rows=rows, enforcer=enforcer)
        database_decisions = [c.args for c in enforcer.service_object.enforce.call_args_list
                              if c.args[0].get("object__type") == "database"]
        assert database_decisions
        assert sorted(d[0]["databaseId"] for d in database_decisions) == ["other-db", "team-db"]
        assert all(d == ({"databaseId": d[0]["databaseId"], "object__type": "database"}, "GET")
                   for d in database_decisions)
        # Never an ordinary (audited) decision: the rows' bucket reads were, the database decisions were not.
        assert enforcer.enforce.call_args_list
        assert not [c for c in enforcer.enforce.call_args_list if c.args[0].get("object__type") == "database"]


@pytest.mark.unit
class TestTheOwningAccountIsAnsweredOnlyForAnotherAccount:
    def test_a_runtime_row_and_a_row_of_the_deployment_account_answer_null(self):
        rows = [
            {**ROWS[0], "bucketAccountId": OTHER_ACCOUNT},
            {**ROWS[4], "bucketAccountId": DEPLOYMENT},
            {"bucketId": "a0000000-0000-4000-8000-000000000007", "bucketName": "own", "baseAssetsPrefix": "/",
             "bucketAccountId": DEPLOYMENT},
        ]
        items = {item.bucketId[-1]: item for page in _listing({}, rows=rows, deployment_account_id=DEPLOYMENT)
                 for item in page.Items}
        assert (items["1"].bucketAccountId, items["5"].bucketAccountId, items["7"].bucketAccountId) == (
            OTHER_ACCOUNT, None, None)

    def test_without_the_deployment_account_a_runtime_row_still_answers_null(self):
        rows = [{**ROWS[4], "bucketAccountId": DEPLOYMENT}, {**ROWS[0], "bucketAccountId": OTHER_ACCOUNT}]
        items = {item.bucketId[-1]: item for page in _listing({}, rows=rows) for item in page.Items}
        assert (items["5"].bucketAccountId, items["1"].bucketAccountId) == (None, OTHER_ACCOUNT)

    def test_the_route_reads_the_deployment_account_from_its_own_function_arn(self):
        context = MagicMock()
        context.invoked_function_arn = f"arn:aws:lambda:us-east-1:{DEPLOYMENT}:function:vams-databaseService"
        assert databaseService._account_of_function(context) == DEPLOYMENT
        for arn in (None, "", "not-an-arn", MagicMock()):
            context.invoked_function_arn = arn
            assert databaseService._account_of_function(context) == ""

