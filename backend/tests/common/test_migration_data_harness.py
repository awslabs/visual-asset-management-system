# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The v2.6 to v2.7 data migration run end to end against a moto copy of a 2.6.7-shaped deployment (#2387 to #2394).

The migration tree carries no committed tests (infra Development Rule 6), so its steps are tested here from the
backend's side, where the code they must agree with lives. The harness builds the DynamoDB tables the steps read
(key schemas and global secondary indexes as the storage stack declares them), the SSM parameters that name them,
and an Amazon S3 bucket, seeds rows as 2.6.7 wrote them, and calls the script's own ``main()``.
"""

import importlib.util
import json
import logging
import pathlib
import sys

import boto3
import pytest
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from moto import mock_aws

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
MIGRATION_DIR = REPO_ROOT / "infra" / "deploymentDataMigration"
UPGRADE_DIR = MIGRATION_DIR / "v2.6_to_v2.7" / "upgrade"
PREFIX = "/t-vams-us-east-1/resourceNames"
MARKER = PREFIX + "/dataMigrations/assetLocationIndex"
BUCKET = "bucket-one"
ACCOUNT = "123456789012"


def _load(name, path):
    sys.path.insert(0, str(MIGRATION_DIR / "tools"))
    sys.path.insert(0, str(UPGRADE_DIR))
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in the migration tree
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous
        sys.path.remove(str(UPGRADE_DIR))
        sys.path.remove(str(MIGRATION_DIR / "tools"))


M = _load("migration_under_test", UPGRADE_DIR / "v2.6_to_v2.7_migration.py")
K = M.ResourceParamKeys

# table key -> (partition key, sort key, [(index, index partition key, index sort key)])
SCHEMAS = {
    K.ASSET_STORAGE_TABLE: ("databaseId", "assetId", [
        ("BucketIdGSI", "bucketId", "assetId"), ("AssetLocationGSI", "locationBucket", "locationKey"),
        ("assetIdGSI", "assetId", "databaseId")]),
    K.S3_ASSET_BUCKETS_STORAGE_TABLE: ("bucketId", "bucketName:baseAssetsPrefix", []),
    K.COMMENT_STORAGE_TABLE: ("databaseId:assetId", "commentId", []),
    K.LEGACY_COMMENT_STORAGE_TABLE_V1: ("assetId", "assetVersionId:commentId", []),
    K.SUBSCRIPTIONS_STORAGE_TABLE: ("eventName", "entityName:databaseId:entityId", []),
    K.LEGACY_SUBSCRIPTIONS_STORAGE_TABLE_V1: ("eventName", "entityName_entityId", []),
    K.CONSTRAINTS_STORAGE_TABLE: ("constraintId", None, [("ObjectTypeIndex", "objectType", "constraintId")]),
    K.DATABASE_STORAGE_TABLE: ("databaseId", None, []),
    K.WORKFLOW_TRIGGERS_STORAGE_TABLE: ("workflowDatabaseId:workflowId", "triggerType", [
        ("TriggersByBaseTypeGSI", "triggerBaseType", "workflowDatabaseId:workflowId")]),
    K.WORKFLOW_STORAGE_TABLE_V2: ("databaseId", "workflowId", []),
    K.PIPELINE_STORAGE_TABLE_V2: ("databaseId", "pipelineId", []),
    K.USER_STORAGE_TABLE: ("userId", None, []),
    K.APP_FEATURE_ENABLED_STORAGE_TABLE: ("featureName", None, []),
    K.ASSET_FILE_METADATA_STORAGE_TABLE: ("metadataKey", "databaseId:assetId:filePath", [
        ("DatabaseIdAssetIdFilePathIndex", "databaseId:assetId:filePath", "metadataKey"),
        ("DatabaseIdAssetIdIndex", "databaseId:assetId", "metadataKey")]),
    K.FILE_ATTRIBUTE_STORAGE_TABLE: ("attributeKey", "databaseId:assetId:filePath", [
        ("DatabaseIdAssetIdFilePathIndex", "databaseId:assetId:filePath", "attributeKey"),
        ("DatabaseIdAssetIdIndex", "databaseId:assetId", "attributeKey")]),
    K.ASSET_VERSIONS_STORAGE_TABLE: ("databaseId:assetId", "assetVersionId", []),
    K.ASSET_FILE_VERSIONS_STORAGE_TABLE: ("databaseId:assetId:assetVersionId", "fileKey", [
        ("databaseIdAssetIdIndex", "databaseId:assetId", None)]),
    K.LEGACY_ASSET_FILE_VERSIONS_STORAGE_TABLE_V1: ("assetId:assetVersionId", "fileKey", []),
    K.ASSET_FILE_METADATA_VERSIONS_STORAGE_TABLE: ("databaseId:assetId:assetVersionId", "type:filePath:metadataKey", [
        ("databaseIdAssetIdIndex", "databaseId:assetId", None)]),
    K.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE: ("databaseId:assetId:filePath", "versionId", [
        ("DatabaseIdAssetIdIndex", "databaseId:assetId", "versionId")]),
    K.ASSET_HISTORY_STORAGE_TABLE: ("databaseId:assetId", "historyRecordId", []),
    K.VECTOR_EMBEDDINGS_STORAGE_TABLE: ("databaseId:assetId", "fileVersionKey", []),
    K.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2: ("workflowExecutionId", "workflowDatabaseId:workflowId", [
        ("WorkflowExecutionsByWorkflowGSI", "workflowDatabaseId:workflowId", "executionStartDate")]),
}


def table_name(key):
    return "T-" + key.split("/")[-1]


class Deployment:
    """A moto copy of the tables, SSM parameters and bucket the migration reads."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.ddb = boto3.client("dynamodb")
        self.ssm = boto3.client("ssm")
        self.s3 = boto3.client("s3")
        for key in [v for v in vars(K).values() if isinstance(v, str) and "/" in v]:
            self.ssm.put_parameter(Name=f"{PREFIX}/{key}", Value=table_name(key), Type="String")
        for key, (pk, sk, gsis) in SCHEMAS.items():
            attrs, schema, indexes = {pk}, [{"AttributeName": pk, "KeyType": "HASH"}], []
            if sk:
                attrs.add(sk)
                schema.append({"AttributeName": sk, "KeyType": "RANGE"})
            for name, gsi_pk, gsi_sk in gsis:
                attrs.add(gsi_pk)
                gsi_schema = [{"AttributeName": gsi_pk, "KeyType": "HASH"}]
                if gsi_sk:
                    attrs.add(gsi_sk)
                    gsi_schema.append({"AttributeName": gsi_sk, "KeyType": "RANGE"})
                indexes.append({"IndexName": name, "KeySchema": gsi_schema, "Projection": {"ProjectionType": "ALL"}})
            kwargs = dict(TableName=table_name(key), KeySchema=schema, BillingMode="PAY_PER_REQUEST",
                          AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in sorted(attrs)])
            if indexes:
                kwargs["GlobalSecondaryIndexes"] = indexes
            self.ddb.create_table(**kwargs)
        self.s3.create_bucket(Bucket=BUCKET)
        self.s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})

    def put(self, key, item):
        ser = TypeSerializer()
        self.ddb.put_item(TableName=table_name(key), Item={k: ser.serialize(v) for k, v in item.items()})

    def rows(self, key):
        des = TypeDeserializer()
        return [{k: des.deserialize(v) for k, v in item.items()}
                for item in self.ddb.scan(TableName=table_name(key))["Items"]]

    def register_bucket(self, prefix="/"):
        self.put(K.S3_ASSET_BUCKETS_STORAGE_TABLE, {
            "bucketId": "B1", "bucketName:baseAssetsPrefix": f"{BUCKET}:{prefix}", "bucketName": BUCKET,
            "baseAssetsPrefix": prefix})

    def asset(self, database_id, asset_id, location):
        row = {"databaseId": database_id, "assetId": asset_id, "bucketId": "B1"}
        if location is not None:
            row["assetLocation"] = {"Key": location}
        self.put(K.ASSET_STORAGE_TABLE, row)

    def object(self, key):
        self.s3.put_object(Bucket=BUCKET, Key=key, Body=b"x")

    def metadata(self, database_id, asset_id, file_path, value="v", table=K.ASSET_FILE_METADATA_STORAGE_TABLE):
        name = "metadataKey" if table == K.ASSET_FILE_METADATA_STORAGE_TABLE else "attributeKey"
        self.put(table, {name: "description", "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{file_path}",
                         "databaseId:assetId": f"{database_id}:{asset_id}", "databaseId": database_id,
                         "assetId": asset_id, "filePath": file_path, "metadataValue": value})

    def paths(self, table=K.ASSET_FILE_METADATA_STORAGE_TABLE):
        return sorted(row["filePath"] for row in self.rows(table))

    def run(self, steps, execute=True, extra=(), config=None):
        out = str(self.tmp_path)
        cfg = {"resource_names_ssm_param_prefix": PREFIX, "aws_region": "us-east-1", "dry_run": not execute,
               "asset_location_output_dir": out, "asset_location_pace_seconds": 0,
               "file_version_history_output_dir": out, "bucket_registration_layouts_output_dir": out,
               "bucket_read_constraints_output_dir": out, "workflow_state_machine_logging_output_dir": out,
               "buckets_asset_lifecycle_report_output_dir": out, "comment_subscription_output_dir": out,
               "file_record_paths_output_dir": out, "file_record_paths_pace_seconds": 0,
               "asset_location_checkpoint_file": out + "/chk.json", "asset_location_report_file": out + "/rep.json",
               "asset_location_writes_per_second": 0}
        cfg.update(config or {})
        path = self.tmp_path / "cfg.json"
        path.write_text(json.dumps(cfg))
        argv = ["--config", str(path), "--steps", steps]
        if execute:
            argv += ["--execute", "--confirm-account", ACCOUNT]
        return M.main(argv + list(extra))


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    for name, value in (("AWS_ACCESS_KEY_ID", "x"), ("AWS_SECRET_ACCESS_KEY", "x"), ("AWS_SESSION_TOKEN", "x"),
                        ("AWS_DEFAULT_REGION", "us-east-1")):
        monkeypatch.setenv(name, value)
    with mock_aws():
        yield Deployment(tmp_path)


@pytest.mark.unit
class TestFileRecordPaths:
    """#2387: records the 2.6.7 web wrote under a file's full S3 key move to the file's listed path."""

    def _seed(self, d):
        d.register_bucket("/")
        d.asset("db1", "one", "projects/model.glb")      # a single-file asset away from {assetId}/
        d.object("projects/model.glb")
        for table in (K.ASSET_FILE_METADATA_STORAGE_TABLE, K.FILE_ATTRIBUTE_STORAGE_TABLE):
            d.metadata("db1", "one", "/projects/model.glb", "web", table)   # the 2.6.7 web's row
            d.metadata("db1", "one", "/model.glb", "cli", table)           # the CLI's row of the same file
        d.asset("db1", "folder", "projects/site-a/")
        d.object("projects/site-a/x.obj")
        d.metadata("db1", "folder", "/projects/site-a/x.obj", "web")        # web row of a folder asset's file
        d.asset("db1", "std", "std/")                                       # a default location asset
        d.object("std/a.txt")
        d.metadata("db1", "std", "/a.txt", "cli")
        d.asset("db1", "twin", "twin/")                                     # `/twin/x` is the listed path of twin/twin/x
        d.object("twin/twin/x")
        d.object("twin/x")
        d.metadata("db1", "twin", "/twin/x", "listed-form-of-twin/twin/x")

    def test_a_dry_run_changes_nothing_and_reports(self, deployment):
        self._seed(deployment)
        before = {t: deployment.paths(t) for t in (K.ASSET_FILE_METADATA_STORAGE_TABLE, K.FILE_ATTRIBUTE_STORAGE_TABLE)}
        assert deployment.run("fileRecordPaths", execute=False) == 0
        assert {t: deployment.paths(t) for t in before} == before
        report = [json.loads(line) for f in deployment.tmp_path.glob("fileRecordPaths-dryrun-*.jsonl")
                  for line in f.read_text().splitlines()]
        assert {(r["asset_id"], r["from"], r["to"], r["action"]) for r in report} == {
            ("one", "/projects/model.glb", "/model.glb", "clash"),
            ("folder", "/projects/site-a/x.obj", "/x.obj", "would move")}

    def test_a_real_run_moves_the_full_key_rows_and_a_repeat_changes_nothing(self, deployment):
        self._seed(deployment)
        # The clash (the web row's target is the CLI's row) stays; so does everything that is already listed form.
        assert deployment.run("fileRecordPaths") == 0
        assert deployment.paths() == ["/a.txt", "/model.glb", "/projects/model.glb", "/twin/x", "/x.obj"]
        assert deployment.paths(K.FILE_ATTRIBUTE_STORAGE_TABLE) == ["/model.glb", "/projects/model.glb"]
        moved = next(r for r in deployment.rows(K.ASSET_FILE_METADATA_STORAGE_TABLE) if r["filePath"] == "/x.obj")
        assert moved["databaseId:assetId:filePath"] == "db1:folder:/x.obj"
        assert moved["metadataValue"] == "web"
        again = deployment.rows(K.ASSET_FILE_METADATA_STORAGE_TABLE)
        assert deployment.run("fileRecordPaths") == 0
        assert deployment.rows(K.ASSET_FILE_METADATA_STORAGE_TABLE) == again

    def test_a_row_whose_file_does_not_exist_is_left(self, deployment):
        deployment.register_bucket("/")
        deployment.asset("db1", "one", "projects/")
        deployment.metadata("db1", "one", "/projects/gone.glb")
        assert deployment.run("fileRecordPaths") == 0
        assert deployment.paths() == ["/projects/gone.glb"]

    def test_a_row_without_a_leading_slash_moves_to_the_listed_path(self, deployment):
        deployment.register_bucket("/")
        deployment.asset("db1", "one", "projects/")
        deployment.object("projects/model.glb")
        deployment.metadata("db1", "one", "projects/model.glb")
        assert deployment.run("fileRecordPaths") == 0
        assert deployment.paths() == ["/model.glb"]


@pytest.mark.unit
class TestOrderAndMarker:
    """#2388: under `--steps all` the location index is built before the steps that enumerate files, and those
    steps refuse (a real run) or warn (a dry run) while its completion marker is missing."""

    @pytest.fixture
    def reindex_calls(self, monkeypatch):
        calls = []
        monkeypatch.setattr(M, "read_search_value_copies_plan",
                            lambda *a, **k: M.search_value_copies.ValueCopiesPlan("run", function_name="reindexer"))

        def fake(config, args, base_param_prefix, profile, region, dry_run, plan=None):
            calls.append("searchValueCopies")
            return M.StepResult(0, "completed")
        monkeypatch.setattr(M, "run_search_value_copies_step", fake)
        return calls

    def _seed(self, d):
        d.register_bucket("/")
        d.asset("db1", "custom", "projects/site-a/")
        d.object("projects/site-a/x.obj")

    def test_all_runs_the_index_before_the_reindex_steps(self, deployment, reindex_calls, caplog):
        self._seed(deployment)
        caplog.set_level(logging.INFO)
        assert deployment.run("all") == 0
        order = [r.message.strip("# ").replace("STEP: ", "") for r in caplog.records if "##### STEP:" in r.message]
        assert order.index("Asset location index backfill") < order.index(
            "Search value copies (re-index existing documents)")
        assert reindex_calls == ["searchValueCopies"]
        assert M.STEP_CHOICES.index("assetLocationIndex") < M.STEP_CHOICES.index("searchValueCopies")

    def test_a_real_run_refuses_the_reindex_without_the_marker(self, deployment, reindex_calls, caplog):
        self._seed(deployment)
        assert deployment.run("searchValueCopies") == 1
        assert reindex_calls == []
        assert "the asset location index is not complete" in caplog.text
        assert deployment.run("assetLocationIndex") == 0
        assert deployment.run("searchValueCopies") == 0
        assert reindex_calls == ["searchValueCopies"]

    def test_a_dry_run_warns_and_goes_on(self, deployment, reindex_calls, caplog):
        self._seed(deployment)
        assert deployment.run("searchValueCopies", execute=False) == 0
        assert reindex_calls == ["searchValueCopies"]
        assert "The asset location index is not complete" in caplog.text

    def test_a_marker_that_names_another_table_does_not_count(self, deployment):
        self._seed(deployment)
        deployment.ssm.put_parameter(Name=MARKER, Type="String", Value=json.dumps(
            {"version": 1, "status": "complete", "assetTable": "some-other-table"}))
        problem = M.asset_location_index_problem(
            {"resource_names_ssm_param_prefix": PREFIX}, PREFIX, None, "us-east-1")
        assert problem and "does not record a completed index" in problem

    def test_a_failed_index_holds_the_reindex(self, deployment, reindex_calls, monkeypatch):
        self._seed(deployment)
        monkeypatch.setattr(M, "run_asset_location_index_step", lambda *a, **k: 1)
        assert deployment.run("all") == 1
        assert reindex_calls == []


@pytest.mark.unit
class TestIndexRowsWithoutLocation:
    """#2393: a row with no stored location is indexed at the folder the backend holds for it."""

    def test_a_row_without_a_location_is_indexed_at_its_derived_folder(self, deployment):
        deployment.register_bucket("assets/")
        deployment.asset("db1", "old", None)
        deployment.asset("db1#deleted", "gone", None)
        assert deployment.run("assetLocationIndex") == 0
        rows = {(r["databaseId"], r["assetId"]): r for r in deployment.rows(K.ASSET_STORAGE_TABLE)}
        assert rows[("db1", "old")]["locationKey"] == "assets/old/"
        assert rows[("db1", "old")]["locationBucket"] == BUCKET
        assert rows[("db1#deleted", "gone")]["locationKey"] == "assets/gone/"
        report = json.loads((deployment.tmp_path / "rep.json").read_text())
        assert sorted(e["assetId"] for e in report["review"]["derivedLocation"]) == ["gone", "old"]

    def test_the_database_layout_derives_the_database_folder(self):
        registration = {"bucketName": BUCKET, "baseAssetsPrefix": "/assets", "assetLayout": "{databaseId}/{assetId}"}
        assert M.derive_location(registration, "db1", "a1") == "assets/db1/a1/"
        assert M.derive_location(registration, "db1#deleted", "a1") == "assets/db1/a1/"
        assert M.derive_location({"baseAssetsPrefix": "assets//"}, "db1", "a1") == "assets/a1/"

    def test_an_empty_stored_location_stays_unindexed(self):
        row = {"databaseId": {"S": "db1"}, "assetId": {"S": "a"}, "bucketId": {"S": "B1"},
               "assetLocation": {"M": {"Key": {"S": ""}}}}
        _, reason, _ = M.plan_asset_location(row, {"bucketName": BUCKET, "baseAssetsPrefix": "/"})
        assert reason == M.NOT_INDEXED_NO_LOCATION


@pytest.mark.unit
class TestConfigLogLevel:
    """#2394: the config's `log_level` applies unless the flag is given."""

    def _level_after(self, deployment, config, extra=()):
        root = logging.getLogger()
        previous = root.level
        try:
            deployment.run("systemPipelineRetirement", execute=False, config=config, extra=extra)
            return root.level
        finally:
            root.setLevel(previous)

    def test_the_config_value_is_used(self, deployment):
        assert self._level_after(deployment, {"log_level": "DEBUG"}) == logging.DEBUG

    def test_the_flag_wins(self, deployment):
        assert self._level_after(deployment, {"log_level": "DEBUG"}, ("--log-level", "ERROR")) == logging.ERROR

    def test_the_default_is_info(self, deployment):
        assert self._level_after(deployment, {}) == logging.INFO
