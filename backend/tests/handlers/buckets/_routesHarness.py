# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The registration route helpers of the bucket route tests (#1735): the register body and call, a run-time row
seeded into the world's table, and a passed validation for a row's current settings. Shared by the route and
caller tests. A support module, not a test file: pytest does not collect it."""

from datetime import datetime, timezone

from backend.backend.common.bucketRegistrations import validation_settings_hash
from backend.tests.handlers.buckets._world import bucket_row, event

RUNTIME_ID = "22222222-2222-4222-8222-222222222222"
REGISTER = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
            "defaultSyncDatabaseId": "team-db"}


def _register(call, **overrides):
    body = {**REGISTER, **overrides}
    return call(event("POST", "/buckets/register", body=body))


def _passed_validation(row):
    return {"runId": "run-1", "state": "passed", "settingsHash": validation_settings_hash(row),
            "startedAt": datetime.now(timezone.utc).isoformat(),
            "finishedAt": datetime.now(timezone.utc).isoformat(), "checks": []}


def _runtime(doubles, status="pending", **attributes):
    row = bucket_row(RUNTIME_ID, "team-data", "projects/", source="runtime", status=status,
                     bucketRegion="us-east-1", defaultSyncDatabaseId="team-db",
                     assetLayout="{databaseId}/{assetId}", **attributes)
    doubles["s3AssetBucketsStorage"].put_item(Item=row)
    return row
