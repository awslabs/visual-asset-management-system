# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Runs the REAL bucketsAndAssetLifecycleReport step of the v2.6 to v2.7 migration
# (buckets_asset_lifecycle_report.py) against fake tables, S3 and Lambda and prints one JSON object.
# migrationBucketsAssetLifecycleReport.test.ts reads it. botocore is replaced by a small ClientError, so the
# harness needs only the Python standard library.
#
# Usage: bucketsAssetLifecycleReportHarness.py <v2.6_to_v2.7/upgrade directory> <scratch directory>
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


def s(value):
    return {"S": value}


def bucket_row(bucket_id, name, prefix, **extra):
    item = {"bucketId": s(bucket_id), "bucketName": s(name), "baseAssetsPrefix": s(prefix)}
    for key, value in extra.items():
        item[key] = {"BOOL": value} if isinstance(value, bool) else s(value)
    return item


def asset_row(database_id, asset_id, bucket_id, location):
    return {"databaseId": s(database_id), "assetId": s(asset_id), "bucketId": s(bucket_id),
            "assetLocation": {"M": {"Key": s(location)}}}


def pipeline_row(pipeline_id, database_id, function, provided):
    lam = {"resourceId": s(function)}
    if provided is not None:
        lam["isProvided"] = {"BOOL": provided}
    return {"pipelineId": s(pipeline_id), "databaseId": s(database_id),
            "executionConfig": {"M": {"lambda": {"M": lam}}}}


TABLES = {"buckets": "b", "databases": "d", "assets": "a", "pipelines": "p"}
ROWS = {
    "b": [
        bucket_row("id-live", "ext", "team/"),
        bucket_row("id-gone", "ext", "old/", retired=True),
        bucket_row("id-db-layout", "ext", "dbl/", assetLayout="{databaseId}/{assetId}"),
    ],
    "d": [{"databaseId": s("db1"), "defaultBucketId": s("id-gone")},
          {"databaseId": s("db2"), "defaultBucketId": s("id-live")}],
    "a": [
        asset_row("db1", "gone-a", "id-gone", "old/gone-a/"),
        asset_row("db1#deleted", "gone-b", "id-gone", "old/gone-b/"),
        asset_row("db2", "ok", "id-live", "team/ok/"),
        asset_row("db2", "root.glb", "id-live", "team/root.glb/"),
        asset_row("db2", "tab\tname", "id-live", "team/tab\tname/"),
        asset_row("db2", "slashes", "id-live", "team/slashes//"),
    ],
    "p": [
        pipeline_row("pipe-made", "db1", "vams-fn-made", False),
        pipeline_row("pipe-gone", "db1#deleted", "vams-fn-gone", False),
        pipeline_row("pipe-own", "db1", "customer-fn", True),
        pipeline_row("pipe-builtin", "GLOBAL", "builtin-fn", None),
    ],
}


class FakeDynamo:
    def __init__(self, page_size=2):
        self.page_size = page_size
        self.calls = []

    def scan(self, **kwargs):
        self.calls.append(kwargs["TableName"])
        rows = ROWS[kwargs["TableName"]]
        start = int(kwargs.get("ExclusiveStartKey", {}).get("n", 0))
        page = rows[start:start + self.page_size]
        response = {"Items": page}
        if start + self.page_size < len(rows):
            response["LastEvaluatedKey"] = {"n": start + self.page_size}
        return response


OBJECTS = {
    "ext": {
        "team/root.glb": 1,            # the file placed directly under the prefix
        "team/root.glb/": 0,           # the empty asset's folder marker
        "team/ok/": 0, "team/ok/a.glb": 1,
        "team/orphan/": 0,             # a failed create: marker only, no asset names it
        "team/ok.glb": 1,
        "team/slashes": 1,             # an object whose key is the location minus all its trailing slashes
        "team/slashes/": 1,            # the stored location with one trailing slash removed
        "team/slashes//": 0,           # the stored location's marker
    }
}


class FakeS3:
    def __init__(self):
        self.calls = []

    def head_object(self, Bucket, Key):
        self.calls.append(("head", Key))
        if Key in OBJECTS[Bucket]:
            return {}
        raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, **kwargs):
        self.calls.append(("list", Prefix))
        keys = sorted(k for k in OBJECTS[Bucket] if k.startswith(Prefix))[:MaxKeys]
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}


class FakeLambda:
    def __init__(self):
        self.calls = []

    def get_function(self, FunctionName):
        self.calls.append(FunctionName)
        if FunctionName == "vams-fn-gone":
            raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetFunction")
        return {"Tags": {"VAMS:pipelineId": "x"} if FunctionName == "vams-fn-made" else {}}


class FakeCloudFormation:
    """No asset row here is under temp-uploads/, so the step must not read CloudFormation at all."""

    def __init__(self):
        self.calls = []

    def describe_stack_resources(self, **kwargs):
        self.calls.append("describe_stack_resources")
        raise AssertionError("CloudFormation read with no location under temp-uploads/")

    def list_stack_resources(self, **kwargs):
        self.calls.append("list_stack_resources")
        raise AssertionError("CloudFormation read with no location under temp-uploads/")


def run(orphans, name):
    out = os.path.join(scratch, name)
    dynamo, s3, lam, cfn = FakeDynamo(), FakeS3(), FakeLambda(), FakeCloudFormation()
    result = step.run_report(dynamo, lambda region: s3, lam, TABLES, out, report_orphan_folders=orphans,
                             log=lambda m: None, now=datetime(2026, 12, 1, tzinfo=timezone.utc),
                             cloudformation_client=cfn)
    with open(result["report"]) as f:
        lines = [json.loads(line) for line in f]
    return {"counts": result["counts"], "errors": result["errors"], "lines": lines,
            "exit": step.exit_status(result), "summary": step.summary_lines(result),
            "s3Writes": [c for c in s3.calls if c[0] not in ("head", "list")],
            "scans": dynamo.calls, "cloudFormationCalls": cfn.calls}


first = run(False, "first")
second = run(False, "second")
with_orphans = run(True, "orphans")
print(json.dumps({"first": first, "second": second, "withOrphans": with_orphans}))
