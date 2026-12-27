# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a bucket answer carries (#1735), on tables built from the CDK definitions: the KMS key a
registration validates against (`bucketKmsKeyArn`, stored on the row) and, on a second row of the same
location, the row it duplicates (`duplicateOfBucketId`), in `GET /buckets/{bucketId}` and the register
answer."""

import pytest

from backend.backend.common.bucketRegistrations import bucket_listing_fields
from backend.backend.handlers.buckets import bucketService as service
from backend.backend.models.databases import BucketModel
from backend.tests.handlers.buckets._world import (
    DEPLOYMENT_ACCOUNT, RuleEnforcer, allow_all, bucket_row, event, world)

PRIMARY_ID = "11111111-1111-4111-8111-111111111111"
DUPLICATE_ID = "55555555-5555-4555-8555-555555555555"
KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/0f1e2d3c-4b5a-4968-8776-655443322110"  # public-text: fixture


def _rows():
    primary = bucket_row(PRIMARY_ID, "team-data", "projects/", source="runtime", status="pending",
                         bucketRegion="us-east-1", isDefault=False, bucketKmsKeyArn=KEY_ARN)
    duplicate = bucket_row(DUPLICATE_ID, "team-data", "projects", source="runtime", status="pending",
                           bucketRegion="us-east-1", isDefault=False, bucketKmsKeyArn=KEY_ARN,
                           duplicateOfBucketId=PRIMARY_ID)
    return primary, duplicate


@pytest.mark.unit
class TestBucketAnswerFields:
    def test_get_answers_the_kms_key_and_the_duplicate_link(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            for row in _rows():
                doubles["s3AssetBucketsStorage"].put_item(Item=row)
            primary = call(event("GET", f"/buckets/{PRIMARY_ID}", PRIMARY_ID))
            duplicate = call(event("GET", f"/buckets/{DUPLICATE_ID}", DUPLICATE_ID))
        assert primary[0] == 200 and duplicate[0] == 200
        assert primary[1]["bucketKmsKeyArn"] == KEY_ARN and primary[1]["duplicateOfBucketId"] is None
        assert duplicate[1]["bucketKmsKeyArn"] == KEY_ARN and duplicate[1]["duplicateOfBucketId"] == PRIMARY_ID

    def test_register_answers_the_key_it_stored(self):
        body = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
                "defaultSyncDatabaseId": "team-db", "bucketKmsKeyArn": KEY_ARN}
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            status, answer = call(event("POST", "/buckets/register", body=body))
        assert status == 201, answer
        assert answer["bucket"]["bucketKmsKeyArn"] == KEY_ARN

    def test_the_listing_model_carries_both_and_none_without_them(self):
        primary, duplicate = _rows()
        assert BucketModel(**bucket_listing_fields(duplicate)).dict()["bucketKmsKeyArn"] == KEY_ARN
        assert BucketModel(**bucket_listing_fields(duplicate)).dict()["duplicateOfBucketId"] == PRIMARY_ID
        plain = bucket_row(PRIMARY_ID, "team-data", "/", isDefault=True)
        listed = BucketModel(**bucket_listing_fields(plain)).dict()
        assert listed["bucketKmsKeyArn"] is None and listed["duplicateOfBucketId"] is None


@pytest.mark.unit
class TestTheRegistrationAnswerHidesWhatTheCallerMayNotSee:
    """A `{bucketId}` answer carries `defaultSyncDatabaseId` only for a reader of that database (decided once,
    probe-marked), and `bucketAccountId` null for a run-time row (always the deployment account)."""

    def _get(self, rules):
        enforcer = RuleEnforcer(rules)
        row = bucket_row(PRIMARY_ID, "team-data", "projects/", source="runtime", status="pending",
                         bucketRegion="us-east-1", bucketAccountId=DEPLOYMENT_ACCOUNT, defaultSyncDatabaseId="team-db",
                         assetLayout="{databaseId}/{assetId}")
        with world(service, enforcer) as (call, doubles, _audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=row)
            status, answer = call(event("GET", f"/buckets/{PRIMARY_ID}", PRIMARY_ID))
        assert status == 200, answer
        return answer["bucket"] if "bucket" in answer else answer, enforcer

    def test_a_reader_of_the_database_gets_its_id(self):
        answer, enforcer = self._get(allow_all())
        assert answer["defaultSyncDatabaseId"] == "team-db" and answer["bucketAccountId"] is None
        assert [c[2] for c in enforcer.unaudited if c[0] == "database"] == [
            {"databaseId": "team-db", "object__type": "database"}]

    def test_another_reader_gets_null_and_the_refusal_is_probe_marked(self):
        rules = allow_all()
        rules[("database", "GET")] = lambda obj: False
        answer, enforcer = self._get(rules)
        assert answer["defaultSyncDatabaseId"] is None and answer["bucketAccountId"] is None
        # The route made its own (audited) decisions, and none of them was on the database.
        assert enforcer.calls
        assert [c for c in enforcer.calls if c[0] == "database"] == []
        assert [(c[0], c[1], c[3]) for c in enforcer.unaudited if c[0] == "database"] == [("database", "GET", False)]
