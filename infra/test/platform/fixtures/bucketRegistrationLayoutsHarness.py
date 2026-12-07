# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Runs the REAL bucketRegistrationLayouts step of the v2.6 to v2.7 migration (bucket_registration_layouts.py,
# and the main script's main() for the wiring) against a fake S3 asset buckets table and prints one JSON object
# per scenario. migrationBucketRegistrationLayouts.test.ts reads it. boto3 and botocore are replaced by the small
# fakes of bucketReadConstraintsHarness.py, so the harness needs only the Python standard library.
#
# Usage: bucketRegistrationLayoutsHarness.py <v2.6_to_v2.7/upgrade directory> <scratch directory>
import copy
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bucketReadConstraintsHarness as fakes  # noqa: E402

TABLE = "vams-test-s3AssetBucketsStorageTable"
SORT_KEY = "bucketName:baseAssetsPrefix"


def row(bucket_id, name, prefix, **extra):
    item = {"bucketId": {"S": bucket_id}, SORT_KEY: {"S": f"{name}:{prefix}"}, "bucketName": {"S": name},
            "baseAssetsPrefix": {"S": prefix}}
    for key, value in extra.items():
        item[key] = {"BOOL": value} if isinstance(value, bool) else {"S": value}
    return item


def seed():
    return [
        # Rows an earlier version wrote: no layout.
        row("id-root", "vams-created", "/"),
        row("id-team1", "external", "team1/"),
        row("id-retired", "external", "old/", retired=True),
        # Rows that store a layout (a registration created by v2.7, and one documented explicitly).
        row("id-team2", "external", "team2/", assetLayout="{databaseId}/{assetId}"),
        row("id-team3", "external", "team3/", assetLayout="{assetId}"),
        # A value this release does not write.
        row("id-odd", "external", "odd/", assetLayout="projects/{assetId}"),
    ]


class FakeBucketsTable:
    """The S3 asset buckets table: a Scan served two rows a page (so the step must follow LastEvaluatedKey),
    UpdateItem honouring `attribute_exists(bucketId) AND attribute_not_exists(#l)`."""

    def __init__(self, items, page_size=2):
        self.items = [copy.deepcopy(item) for item in items]
        self.page_size = page_size
        self.stamp_meanwhile = set()  # bucketIds the deployment stamps between the scan and the write
        self.update_error = None
        self.calls = []

    def scan(self, **kwargs):
        assert kwargs["TableName"] == TABLE, kwargs["TableName"]
        start = int((kwargs.get("ExclusiveStartKey") or {}).get("offset", {}).get("N", 0))
        self.calls.append({"op": "scan", "start": start})
        page = self.items[start:start + self.page_size]
        response = {"Items": copy.deepcopy(page)}
        if start + self.page_size < len(self.items):
            response["LastEvaluatedKey"] = {"offset": {"N": str(start + self.page_size)}}
        return response

    def update_item(self, **kwargs):
        assert kwargs["TableName"] == TABLE, kwargs["TableName"]
        self.calls.append({"op": "update", "key": kwargs["Key"]["bucketId"]["S"],
                           "condition": kwargs["ConditionExpression"], "expression": kwargs["UpdateExpression"],
                           "value": kwargs["ExpressionAttributeValues"][":l"]["S"]})
        if self.update_error:
            raise fakes.ClientError({"Error": {"Code": self.update_error}}, "UpdateItem")
        bucket_id = kwargs["Key"]["bucketId"]["S"]
        item = next(i for i in self.items if i["bucketId"]["S"] == bucket_id)
        if bucket_id in self.stamp_meanwhile:
            item["assetLayout"] = {"S": "{assetId}"}
        if "assetLayout" in item:
            raise fakes.ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        item["assetLayout"] = kwargs["ExpressionAttributeValues"][":l"]

    def layouts(self):
        return {i["bucketId"]["S"]: (i.get("assetLayout") or {}).get("S") for i in self.items}


def run_step(step, table, dry_run, output_dir):
    result = step.run_bucket_registration_layouts(table, TABLE, dry_run, output_dir)
    with open(result["report"], encoding="utf-8") as report:
        lines = [json.loads(line) for line in report]
    return {"counts": result["counts"], "layouts": result["layouts"], "reportLines": lines,
            "updates": [c for c in table.calls if c["op"] == "update"],
            "scans": len([c for c in table.calls if c["op"] == "scan"]),
            "stored": table.layouts(), "exitStatus": step.exit_status(result),
            "summary": step.summary_lines(result, dry_run)}


def run_main(migration, scratch, name, argv_extra, dry_run_config):
    table = FakeBucketsTable(seed())
    fakes.CURRENT_TABLE["table"] = table
    output_dir = os.path.join(scratch, name)
    config_path = os.path.join(scratch, f"{name}-config.json")
    with open(config_path, "w", encoding="utf-8") as config:
        json.dump({"resource_names_ssm_param_prefix": None, "s3_asset_buckets_storage_table_name": TABLE,
                   "bucket_registration_layouts_output_dir": output_dir, "dry_run": dry_run_config}, config)
    collect = fakes._Collect()
    root = logging.getLogger()
    root.handlers = [collect]
    try:
        code = migration.main(["--config", config_path, "--steps", "bucketRegistrationLayouts"] + argv_extra)
    finally:
        root.handlers = []
    return {"exit": code, "stored": table.layouts(), "log": collect.lines}


def main():
    upgrade_dir, scratch = sys.argv[1], sys.argv[2]
    sys.dont_write_bytecode = True  # leave no __pycache__ in the migration tree
    fakes._install_fakes()
    step = fakes._load("bucket_registration_layouts", os.path.join(upgrade_dir, "bucket_registration_layouts.py"))
    results = {"moduleImports": sorted(name for name in sys.modules if name.startswith("backend"))}

    table = FakeBucketsTable(seed())
    results["dryRun"] = run_step(step, table, True, os.path.join(scratch, "dry"))
    results["execute"] = run_step(step, table, False, os.path.join(scratch, "execute"))
    table.calls = []
    results["rerun"] = run_step(step, table, False, os.path.join(scratch, "rerun"))

    racing = FakeBucketsTable(seed())
    racing.stamp_meanwhile = {"id-team1"}
    results["deploymentStampedMeanwhile"] = run_step(step, racing, False, os.path.join(scratch, "race"))

    failing = FakeBucketsTable(seed())
    failing.update_error = "AccessDeniedException"
    results["writeFails"] = run_step(step, failing, False, os.path.join(scratch, "fails"))

    migration = fakes._load("v2_6_to_v2_7_migration", os.path.join(upgrade_dir, "v2.6_to_v2.7_migration.py"))
    logging.getLogger().handlers = []
    results["mainDryRun"] = run_main(migration, scratch, "main-dry", [], True)
    results["mainExecute"] = run_main(migration, scratch, "main-exec",
                                      ["--execute", "--confirm-account", fakes.ACCOUNT], False)
    results["mainExecuteWrongAccount"] = run_main(migration, scratch, "main-wrong",
                                                  ["--execute", "--confirm-account", "999999999999"], False)
    print(json.dumps(results))


if __name__ == "__main__":
    main()
