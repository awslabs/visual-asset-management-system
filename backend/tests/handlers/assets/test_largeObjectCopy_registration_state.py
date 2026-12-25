# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A large object copy into a bucket registration that is no longer connected (#3018).

The copy engine checks the destination asset's registration before it creates the destination upload:
a registration a deployment removed (`retired`), or a run-time one that is pending or disabled, refuses
the copy with the answer every other upload path gives (`BUCKET_NOT_CONNECTED_MESSAGE`), as a refusal
(not an operational failure), and nothing lands. An active registration copies as before.
"""

import json

import boto3
import pytest

from backend.backend.common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE
from backend.tests.handlers.assets.test_largeObjectCopy_engine import REGION, _job, engine, env, loc  # noqa: F401
from unittest.mock import patch

BUCKET_ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def registration(env):  # noqa: F811 -- the engine test's fixture, extended
    """The buckets table on moto, the asset placed on BUCKET_ID; yields a function that stores the row."""
    ddb = boto3.resource("dynamodb", region_name=REGION)
    table = ddb.create_table(
        TableName="t-buckets",
        KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                   {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "bucketId", "AttributeType": "S"},
                              {"AttributeName": "bucketName:baseAssetsPrefix", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    env["assets"].update_item(Key={"databaseId": "db", "assetId": "a1"}, UpdateExpression="SET bucketId = :b",
                              ExpressionAttributeValues={":b": BUCKET_ID})

    def store(**attributes):
        row = {"bucketId": BUCKET_ID, "bucketName:baseAssetsPrefix": "asset-bucket:/", "bucketName": "asset-bucket",
               "baseAssetsPrefix": "/"}
        row.update(attributes)
        table.put_item(Item=row)

    with patch.object(engine, "buckets_table", table, create=True):
        yield store


@pytest.mark.parametrize("state", [
    {"retired": True, "retiredAt": "2026-12-22T00:00:00Z"},
    {"source": "runtime", "status": "pending"},
    {"source": "runtime", "status": "disabled"},
    {"source": "runtime", "status": "disabled", "retired": True},
], ids=["removedByADeployment", "runtimePending", "runtimeDisabled", "runtimeDeleted"])
def test_a_copy_into_a_registration_that_is_not_connected_is_refused_before_anything_lands(env, registration,
                                                                                           state):
    registration(**state)
    with pytest.raises(loc.CopyRefused) as refused:
        engine.prepare(_job())
    assert str(refused.value) == BUCKET_NOT_CONNECTED_MESSAGE
    assert env["s3"].list_multipart_uploads(Bucket="asset-bucket").get("Uploads", []) == []


@pytest.mark.parametrize("state", [{}, {"source": "static"}, {"source": "runtime", "status": "active"}],
                         ids=["earlierRelease", "static", "runtimeActive"])
def test_a_copy_into_an_active_registration_is_prepared_as_before(env, registration, state):
    registration(**state)
    prepared = engine.prepare(_job())
    assert prepared["job"]["uploadIdS3"]


def test_the_refusal_is_recorded_as_a_refusal_with_the_not_connected_text():
    cause = json.dumps({"errorMessage": BUCKET_NOT_CONNECTED_MESSAGE, "errorType": "CopyRefused"})
    reason = engine._failure_reason({"Error": "CopyRefused", "Cause": cause})
    assert reason == BUCKET_NOT_CONNECTED_MESSAGE
    assert reason in loc.REFUSAL_REASONS
