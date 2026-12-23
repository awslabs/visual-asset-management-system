# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Runs the REAL bucketsAndAssetLifecycleReport step of the v2.6 to v2.7 migration
# (buckets_asset_lifecycle_report.py) against fake tables, S3, Lambda and CloudFormation, for its
# stagingPrefixAsset finding (assets located under temp-uploads/ in the bucket the deployment created), and
# prints one JSON object. migrationBucketsAssetLifecycleReportStaging.test.ts reads it. Every attribute read on
# a fake client is logged, so the test can show that the step only reads. botocore is replaced by a small
# ClientError, so the harness needs only the Python standard library.
#
# Usage: bucketsAssetLifecycleReportStagingHarness.py <v2.6_to_v2.7/upgrade directory> <scratch directory>
import json
import os
import sys
import types
from datetime import datetime, timezone

upgrade_dir, scratch = sys.argv[1], sys.argv[2]


class ClientError(Exception):
    def __init__(self, response, operation):
        super().__init__(f"{operation}: {response}")
        self.response = response


botocore = types.ModuleType("botocore")
exceptions = types.ModuleType("botocore.exceptions")
exceptions.ClientError = ClientError
botocore.exceptions = exceptions
sys.modules["botocore"] = botocore
sys.modules["botocore.exceptions"] = exceptions
sys.path.insert(0, upgrade_dir)
import buckets_asset_lifecycle_report as step  # noqa: E402

CREATED = "vams-assets"
EXTERNAL = "ext-bucket"
AUXILIARY = "vams-aux"


def s(value):
    return {"S": value}


def bucket_row(bucket_id, name, prefix, **extra):
    item = {"bucketId": s(bucket_id), "bucketName": s(name), "baseAssetsPrefix": s(prefix)}
    for key, value in extra.items():
        item[key] = s(value)
    return item


def asset_row(database_id, asset_id, bucket_id, location):
    row = {"databaseId": s(database_id), "assetId": s(asset_id)}
    if bucket_id is not None:
        row["bucketId"] = s(bucket_id)
    if location is not None:
        row["assetLocation"] = {"M": {"Key": s(location)}}
    return row


TABLES = {"buckets": "b", "databases": "d", "assets": "a", "pipelines": "p"}

# The registration of the bucket the deployment created ({assetId}, as every registration from before 2.7.0),
# an external bucket registered at its root, and the auxiliary bucket imported as an external one.
REGISTRATIONS = [
    bucket_row("id-created", CREATED, "/"),
    bucket_row("id-ext", EXTERNAL, "/"),
    bucket_row("id-aux", AUXILIARY, "/"),
]
ASSETS = [
    # Listed: their files sit under temp-uploads/ in the created bucket
    asset_row("db1", "temp-uploads", "id-created", "temp-uploads"),
    asset_row("db1", "legacy-x", "id-created", "temp-uploads/x/"),
    asset_row("db1#deleted", "gone", "id-created", "temp-uploads/gone/"),
    asset_row("db1", "lead", "id-created", "/temp-uploads/lead/"),
    asset_row("db1", "lead2", "id-created", "//temp-uploads/lead2/"),
    asset_row("db2", "temp-uploads", "id-created", None),
    asset_row("db2#deleted", "temp-uploads", "id-created", None),
    # Not listed: the rule's prefix is exactly temp-uploads/ at the bucket root, case-sensitive
    asset_row("db1", "x1", "id-created", "temp-uploadsX/"),
    asset_row("db1", "x2", "id-created", "Temp-Uploads/x/"),
    asset_row("db1", "x3", "id-created", "projects/temp-uploads/x/"),
    asset_row("db1", "x4", "id-created", "temp-uploads.glb"),
    asset_row("db1", "Temp-Uploads", "id-created", None),
    asset_row("db1", "plain", "id-created", "plain/"),
    # Not listed: an external bucket and the auxiliary bucket get no staging rule
    asset_row("db3", "ext-a", "id-ext", "temp-uploads/ext-a/"),
    asset_row("db3", "temp-uploads", "id-ext", None),
    asset_row("db3", "aux-a", "id-aux", "temp-uploads/aux-a/"),
    # Listed with bucketName and createdBucket null: no registration, so it may be in the created bucket. A
    # bucketId that names no registration, and a row the v2.1 to v2.2 migration left without one (its asset ID
    # temp-uploads and no stored location is the folder temp-uploads/ at the bucket root)
    asset_row("db3", "lost", "id-missing", "temp-uploads/lost/"),
    asset_row("db4", "temp-uploads", None, None),
    # Not listed: no registration, and the location is elsewhere
    asset_row("db4", "elsewhere", "id-missing", "projects/x/"),
    asset_row("db4", "no-location", None, None),
]
REGISTERED = {"id-created", "id-ext", "id-aux"}
REGISTERED_ASSETS = [row for row in ASSETS if row.get("bucketId", {}).get("S") in REGISTERED]
# No asset under temp-uploads/ anywhere: the step lists none, reads no CloudFormation and exits 0
CLEAN_ASSETS = [asset_row("db1", "plain", "id-created", "plain/"), asset_row("db4", "no-location", None, None)]
# Only a row with no registration under temp-uploads/: listed, and no CloudFormation read is needed for it
UNREGISTERED_ONLY_ASSETS = [asset_row("db1", "plain", "id-created", "plain/"),
                            asset_row("db3", "lost", "id-missing", "temp-uploads/lost/")]

# A {databaseId}/{assetId} registration on the created bucket (the 2.7.0 default for a new deployment): a row
# with no stored location derives db/asset, outside temp-uploads/; a stored location there is still listed.
DATABASE_LAYOUT_REGISTRATIONS = [bucket_row("id-created", CREATED, "/", assetLayout="{databaseId}/{assetId}")]
DATABASE_LAYOUT_ASSETS = [
    asset_row("db1", "temp-uploads", "id-created", None),
    asset_row("db1", "onboarded", "id-created", "temp-uploads/onboarded/"),
]

STORAGE_STACK = "arn:aws:cloudformation:us-east-1:123456789012:stack/vams-storage/abc"
# The storage stack's resources, in two pages: only the AWS::S3::Bucket with the AssetBucket logical id counts
STACK_PAGES = [
    [
        {"LogicalResourceId": "AccessLogsBucket83982689", "ResourceType": "AWS::S3::Bucket",
         "PhysicalResourceId": "vams-logs"},
        {"LogicalResourceId": "AssetAuxiliaryBucket81B76230", "ResourceType": "AWS::S3::Bucket",
         "PhysicalResourceId": AUXILIARY},
        {"LogicalResourceId": "S3AssetBucketsStorageTable237D6353", "ResourceType": "AWS::DynamoDB::Table",
         "PhysicalResourceId": "b"},
    ],
    [
        {"LogicalResourceId": "AssetBucketPolicy5C6F4D1A", "ResourceType": "AWS::S3::BucketPolicy",
         "PhysicalResourceId": EXTERNAL},
        {"LogicalResourceId": "AssetBucket1D025086", "ResourceType": "AWS::S3::Bucket",
         "PhysicalResourceId": CREATED},
    ],
]


class Recorded:
    """Logs every attribute read on the wrapped client, so a call the fake does not define still shows."""

    def __init__(self, name, target, log):
        self._name, self._target, self._log = name, target, log

    def __getattr__(self, attr):
        self._log.append(f"{self._name}.{attr}")
        return getattr(self._target, attr)


class FakeDynamo:
    def __init__(self, rows):
        self.rows = rows

    def scan(self, **kwargs):
        rows = self.rows[kwargs["TableName"]]
        start = int(kwargs.get("ExclusiveStartKey", {}).get("n", 0))
        response = {"Items": rows[start:start + 3]}
        if start + 3 < len(rows):
            response["LastEvaluatedKey"] = {"n": start + 3}
        return response


class FakeS3:
    def head_object(self, Bucket, Key):
        raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, **kwargs):
        return {"Contents": [], "IsTruncated": False}


class FakeLambda:
    def get_function(self, FunctionName):
        raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetFunction")


class FakeCloudFormation:
    def __init__(self, fail=None, pages=None):
        self.fail = fail
        self.pages = pages or STACK_PAGES

    def describe_stack_resources(self, PhysicalResourceId):
        if self.fail:
            raise ClientError({"Error": {"Code": self.fail}}, "DescribeStackResources")
        assert PhysicalResourceId == "b", PhysicalResourceId
        return {"StackResources": [{"StackId": STORAGE_STACK, "PhysicalResourceId": "b",
                                    "LogicalResourceId": "S3AssetBucketsStorageTable237D6353"}]}

    def list_stack_resources(self, StackName, NextToken=None):
        assert StackName == STORAGE_STACK, StackName
        page = int(NextToken or 0)
        response = {"StackResourceSummaries": self.pages[page]}
        if page + 1 < len(self.pages):
            response["NextToken"] = str(page + 1)
        return response


# The storage stack of a variant whose created bucket has another logical id: the lookup works and finds no
# AssetBucket<8 hex> bucket
NO_CREATED_BUCKET_PAGES = [STACK_PAGES[0], [{"LogicalResourceId": "AssetsBucketA1B2C3D4", "ResourceType":
                                             "AWS::S3::Bucket", "PhysicalResourceId": CREATED}]]


def run(name, registrations, assets, cloudformation):
    out = os.path.join(scratch, name)
    log = []
    messages = []
    rows = {"b": registrations, "d": [], "a": assets, "p": []}
    result = step.run_report(
        Recorded("dynamodb", FakeDynamo(rows), log), lambda region: Recorded("s3", FakeS3(), log),
        Recorded("lambda", FakeLambda(), log), TABLES, out, log=messages.append,
        now=datetime(2026, 12, 20, tzinfo=timezone.utc),
        cloudformation_client=Recorded("cloudformation", cloudformation, log) if cloudformation else None)
    with open(result["report"]) as f:
        lines = [json.loads(line) for line in f]
    return {"counts": result["counts"], "errors": result["errors"], "lines": lines,
            "exit": step.exit_status(result), "summary": step.summary_lines(result), "calls": sorted(set(log)),
            "messages": messages}


print(json.dumps({
    "found": run("found", REGISTRATIONS, ASSETS, FakeCloudFormation()),
    "repeat": run("repeat", REGISTRATIONS, ASSETS, FakeCloudFormation()),
    "lookupFails": run("lookup-fails", REGISTRATIONS, ASSETS, FakeCloudFormation(fail="AccessDenied")),
    "noClient": run("no-client", REGISTRATIONS, ASSETS, None),
    "databaseLayout": run("database-layout", DATABASE_LAYOUT_REGISTRATIONS, DATABASE_LAYOUT_ASSETS,
                          FakeCloudFormation()),
    "clean": run("clean", REGISTRATIONS, CLEAN_ASSETS, FakeCloudFormation()),
    "unregisteredOnly": run("unregistered-only", REGISTRATIONS, UNREGISTERED_ONLY_ASSETS, FakeCloudFormation()),
    "noCreatedBucket": run("no-created-bucket", REGISTRATIONS, REGISTERED_ASSETS,
                           FakeCloudFormation(pages=NO_CREATED_BUCKET_PAGES)),
    "predicate": {key: step.under_staging_prefix(key) for key in (
        "temp-uploads", "temp-uploads/", "temp-uploads/x", "/temp-uploads/x", "temp-uploadsX", "temp-uploads.glb",
        "Temp-Uploads/x", "TEMP-UPLOADS/x", "a/temp-uploads/x", "", "/", " temp-uploads/x", "temp-uploads\\x")},
}))
