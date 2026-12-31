#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""CatalogGateTask: one test per row of the gate table, the order of the rows, and the open-run entry
(moto S3 and DynamoDB)."""

import json
import os
import re
import time
from unittest import mock

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import (ASSET_LOCATION_INDEX, aws_environment, create_asset_table, create_buckets_table,
                                 create_state_table, create_versioned_bucket)
from sysdata_catalog_harness import REPO_ROOT, load_handler, load_local

pytestmark = pytest.mark.unit

BUCKET = "vams-asset-bucket-test"
KEY_ARN = "arn:aws:kms:us-east-1:111122223333:key/cmk"
VALID_SCHEMA = b'{"schemaVersion": 1, "tables": []}'
ENV = {"ASSET_STORAGE_TABLE_NAME": "asset-table", "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME": "buckets-table",
       "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"}
CONFIG_KEY = "pipelines/system-asset-data-catalog/exec-1/config.json"
CONFIG_URI = f"s3://{BUCKET}/{CONFIG_KEY}"


class SpyS3:
    """Delegates to the moto client and records the name of every method called."""

    def __init__(self, client):
        self._client = client
        self.calls = []

    def __getattr__(self, name):
        target = getattr(self._client, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self.calls.append(name)
            return target(*args, **kwargs)
        return call


class World:
    def __init__(self, module, s3, assets, buckets, states):
        self.module, self.s3, self.assets, self.buckets, self.states = module, s3, assets, buckets, states
        self.raw = s3._client

    def put_template(self, body=None):
        body = body or {"schemaVersion": 1, "reason": "direct", "runId": ""}
        self.raw.put_object(Bucket=BUCKET, Key=CONFIG_KEY, Body=json.dumps(body).encode())

    def asset(self, **overrides):
        row = {"databaseId": "db1", "assetId": "a1", "bucketId": "b1", "assetLocation": {"Key": "a1/"},
               "assetCapabilities": ["dataCatalogued"]}
        row.update(overrides)
        self.assets.put_item(Item=row)
        return row

    def state(self, **overrides):
        value = {"databaseId": "db1", "assetId": "a1", "bucketId": "b1", "assetRootS3Key": "a1/",
                 "workflowExecutionId": "exec-1", "excludeLocations": [],
                 "inputConfigurationS3Location": CONFIG_URI, "systemExecutionContext": None,
                 "externalSfnTaskToken": "tok"}
        value.update(overrides)
        return value

    def asset_record(self):
        return self.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"}).get("Item")

    def put_asset_record(self, **attributes):
        item = {"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1", "assetId": "a1",
                "state": "enabled", "generation": 4}
        item.update(attributes)
        self.states.put_item(Item=item)

    def run(self, state=None):
        return self.module.lambda_handler(state or self.state(), None)

    def register_key(self, key_arn=KEY_ARN):
        """The registration row carries the key the deployment holds for the bucket (``bucketKmsKeyArn``)."""
        row = {"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/", "bucketName": BUCKET,
               "baseAssetsPrefix": "/"}
        if key_arn:
            row["bucketKmsKeyArn"] = key_arn
        self.buckets.put_item(Item=row)

    def encrypt(self, algorithm, key=None):
        rule = {"SSEAlgorithm": algorithm}
        if key:
            rule["KMSMasterKeyID"] = key
        self.raw.put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": rule}]})


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        module = load_handler("catalogGate", ENV)
        raw = create_versioned_bucket(BUCKET)
        s3 = SpyS3(raw)
        assets, buckets, states = create_asset_table("asset-table"), create_buckets_table("buckets-table"), \
            create_state_table("state-table")
        module.s3, module.asset_table, module.buckets_table, module.state_table = s3, assets, buckets, states
        w = World(module, s3, assets, buckets, states)
        buckets.put_item(Item={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/", "bucketName": BUCKET,
                               "baseAssetsPrefix": "/"})
        w.asset()
        w.put_template()
        yield w


def refused(result, code):
    assert result["outcome"]["status"] == "failed", result.get("outcome")
    assert result["outcome"]["error"] == code, result["outcome"]
    assert "run" not in result
    return result["outcome"]


# ---------------------------------------------------------------------------------------------------------------
# The registration
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("row", [{"source": "runtime", "status": "disabled"}, {"source": "runtime", "status": "pending"},
                                 {"retired": True}])
def test_registration_not_active_is_a_recorded_skip(world, row):
    world.buckets.put_item(Item={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/", "bucketName": BUCKET,
                                 **row})
    result = world.run()
    assert result["outcome"] == {"status": "skipped", "reason": "bucketNotConnected"}
    assert load_local("catalogOutcome").is_recorded_failure(result) is False
    assert world.s3.calls == []
    assert world.asset_record() is None


@pytest.mark.parametrize("row", [{"source": "runtime", "status": "active"}, {}])
def test_an_active_registration_proceeds(world, row):
    world.buckets.put_item(Item={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/", "bucketName": BUCKET,
                                 **row})
    assert "run" in world.run()


def test_a_missing_bucket_record_uses_the_asset_row_and_proceeds(world):
    world.buckets.delete_item(Key={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/"})
    world.asset(locationBucket=BUCKET, locationKey="a1/")
    assert "run" in world.run()


def test_no_bucket_at_all_is_an_error_not_a_skip(world):
    world.buckets.delete_item(Key={"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/"})
    with pytest.raises(world.module.BucketNotResolved):
        world.run()


def test_registration_rule_table():
    """The pipeline-side rule (the backend agreement is tested in the backend suite, which holds the backend
    dependencies: backend/tests/handlers/addon/assetDataCatalog/test_catalog_layout_root_agreement.py)."""
    layout = load_local("catalogLayout")
    rows = [({}, True), ({"source": "runtime", "status": "active"}, True),
            ({"source": "runtime", "status": "pending"}, False), ({"source": "runtime", "status": "disabled"}, False),
            ({"source": "runtime"}, False), ({"retired": True}, False),
            ({"retired": True, "source": "runtime", "status": "active"}, False), ({"status": "disabled"}, True)]
    for row, active in rows:
        assert layout.registration_is_active(row) is active, row
    assert layout.registration_is_active(None) is True


# ---------------------------------------------------------------------------------------------------------------
# One test per row
# ---------------------------------------------------------------------------------------------------------------

def test_unversioned_bucket(world):
    world.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"})
    refused(world.run(), "DataCatalogAssetBucketNotVersioned")
    assert world.asset_record() is None
    world.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    assert "run" in world.run()


def test_a_registration_in_another_region_is_refused_before_any_bucket_call(world):
    """A run-time registration outside the deployment Region ends the run with the cross-Region code (#3315)."""
    row = {"bucketId": "b1", "bucketName:baseAssetsPrefix": f"{BUCKET}:/", "bucketName": BUCKET,
           "baseAssetsPrefix": "/", "bucketRegion": "eu-west-1"}
    world.buckets.put_item(Item=row)
    outcome = refused(world.run(), "DataCatalogAssetBucketCrossRegion")
    assert outcome["cause"] == "This asset's bucket is in another AWS Region, which Data Catalog does not support."
    assert world.s3.calls == [] and world.asset_record() is None
    # the deployment's own Region, or no Region on the row, passes the check
    for region in ("us-east-1", ""):
        world.buckets.put_item(Item={**row, "bucketRegion": region})
        assert "run" in world.run()
        world.states.delete_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})


def test_template_value_invalid_before_any_write(world):
    """A launch context that is not valid is refused before any write."""
    for context in ({"v": 1, "reason": "direct", "runId": "r-1", "chunk": 0},
                    {"v": 1, "reason": "bogus", "runId": "r-1"}, {"v": 2, "reason": "upload", "runId": "r"},
                    {"v": 1, "reason": "upload", "runId": "bad id!"}, []):
        outcome = refused(world.run(world.state(systemExecutionContext=context)), "DataCatalogTemplateValueInvalid")
        assert outcome["cause"] == "The Data Catalog system template holds an invalid value. Contact your administrator."
        assert world.asset_record() is None


def test_launch_context_is_the_only_source_of_reason_and_run_id(world):
    context = {"v": 1, "reason": "schemaChange", "runId": "r-9", "chunk": 0}
    result = world.run(world.state(systemExecutionContext=context))
    assert result["run"]["reason"] == "schemaChange" and result["run"]["runId"] == "r-9"
    world.put_asset_record()


def test_a_hand_started_run_ignores_the_template_tags(world):
    """A user who edits the template (or sets its tags) cannot start a reprocess or take a launcher's run id."""
    world.put_template({"schemaVersion": 1, "reason": "reprocess", "runId": "run-123"})
    world.put_asset_record(pendingWholeAssetRunId="run-123")
    result = world.run(world.state(systemExecutionContext=None))
    assert result["run"]["reason"] == "direct" and result["run"]["runId"] == "direct"
    # a template body that is not even valid JSON, or that smuggles a second key, changes nothing and is not read
    world.raw.put_object(Bucket=BUCKET, Key=CONFIG_KEY,
                         Body=b'{"schemaVersion":1,"reason":"direct","runId":"x","reason":"reprocess"}')
    again = world.run(world.state(workflowExecutionId="exec-2"))
    assert again["run"]["reason"] == "direct" and again["run"]["runId"] == "direct"
    assert "plannedAt" not in world.asset_record()


def test_ids_with_unusual_characters_are_cataloged(world):
    for asset_id in ("a 1", "a,1", "o'brien", "caf\u00e9-\u30c7\u30fc\u30bf", "a.b_c-d"):
        root = asset_id + "/"
        world.assets.put_item(Item={"databaseId": "db1", "assetId": asset_id, "bucketId": "b1",
                                    "assetLocation": {"Key": root}, "assetCapabilities": ["dataCatalogued"]})
        result = world.run(world.state(assetId=asset_id, assetRootS3Key=root))
        assert result["run"]["assetRoot"] == root, asset_id


def test_an_id_with_a_hash_is_refused_not_raised(world):
    for database_id, asset_id in (("db1", "legacy#"), ("db#1", "a1"), ("db1", "#")):
        world.assets.put_item(Item={"databaseId": database_id, "assetId": asset_id, "bucketId": "b1",
                                    "assetLocation": {"Key": "legacy/"}, "assetCapabilities": ["dataCatalogued"]})
        result = world.run(world.state(databaseId=database_id, assetId=asset_id, assetRootS3Key="legacy/"))
        outcome = refused(result, "AssetNotSetForDataCatalog")
        assert "legacy" not in outcome["cause"]
    assert world.states.scan()["Items"] == []
    assert "get_bucket_versioning" not in world.s3.calls


def test_the_preflight_read_denied_on_an_unconfigured_kms_bucket_reports_the_key_row(world):
    from botocore.exceptions import ClientError
    world.encrypt("aws:kms", KEY_ARN)
    denied = ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "GetObject")
    with mock.patch.object(world.module.dataCatalogPreflight, "run_preflight", side_effect=denied):
        refused(world.run(), "DataCatalogBucketKeyNotConfigured")
        world.register_key()
        with pytest.raises(ClientError):
            world.run()


def test_capability_absent(world):
    world.asset(assetCapabilities=[])
    outcome = refused(world.run(), "AssetNotSetForDataCatalog")
    assert outcome["cause"] == "Asset is not set for Data Catalog"
    world.assets.delete_item(Key={"databaseId": "db1", "assetId": "a1"})
    world.assets.put_item(Item={"databaseId": "db1#deleted", "assetId": "a1", "bucketId": "b1",
                                "assetLocation": {"Key": "a1/"}, "assetCapabilities": ["dataCatalogued"]})
    refused(world.run(), "AssetNotSetForDataCatalog")
    assert world.asset_record() is None


def test_absent_record_is_created_enabling(world):
    result = world.run()
    assert "run" in result
    record = world.asset_record()
    assert record["state"] == "enabling" and record["catalogedDatabaseId"] == "db1"


def test_a_record_written_by_the_reconciler_between_read_and_create_is_used(world):
    real_create = world.module.catalogState.create_enabling_record

    def reconciler_wins(table, database_id, asset_id, now_iso):
        world.put_asset_record(state="enabled")
        return real_create(table, database_id, asset_id, now_iso)

    with mock.patch.object(world.module.catalogState, "create_enabling_record", side_effect=reconciler_wins):
        result = world.run()
    assert "run" in result and world.asset_record()["state"] == "enabled"


@pytest.mark.parametrize("state", ["deregistering", "deregistered"])
def test_deregistering_and_deregistered(world, state):
    world.put_asset_record(state=state)
    refused(world.run(), "AssetNotSetForDataCatalog")


def test_preflight_conflict(world):
    world.raw.put_object(Bucket=BUCKET, Key="a1/.vams-catalog/schema.json", Body=b"not json")
    outcome = refused(world.run(), "DataCatalogFolderConflict")
    assert ".vams-catalog/schema.json is not a valid schema" in outcome["cause"]
    assert "Fix or remove .vams-catalog/schema.json" in outcome["cause"]
    world.raw.put_object(Bucket=BUCKET, Key="a1/.vams-catalog/schema.json", Body=VALID_SCHEMA)
    assert "run" in world.run()


def test_a_foreign_file_in_catalog_is_counted_not_named_and_removing_it_recovers(world):
    world.raw.put_object(Bucket=BUCKET, Key="a1/.vams-catalog/schema.json", Body=VALID_SCHEMA)
    version = world.raw.put_object(Bucket=BUCKET, Key="a1/.vams-catalog/notes/readme.txt", Body=b"x")["VersionId"]
    outcome = refused(world.run(), "DataCatalogFolderConflict")
    assert outcome["cause"].startswith("1 object in the asset's .vams-catalog/ folder is not a catalog file. Remove it;")
    assert "notes" not in outcome["cause"] and "readme" not in outcome["cause"]
    assert "next run or a reprocess recovers" in outcome["cause"]
    world.raw.delete_object(Bucket=BUCKET, Key="a1/.vams-catalog/notes/readme.txt", VersionId=version)
    assert "run" in world.run()


@pytest.mark.parametrize("location", ["a1/.vams-catalog/", "a1/.vams-catalog/tables/b2/"])
def test_nested_asset_in_the_catalog_folder(world, location):
    result = world.run(world.state(excludeLocations=[location]))
    outcome = refused(result, "DataCatalogFolderConflict")
    assert outcome["cause"] == "Another asset is stored inside this asset's .vams-catalog/ folder."
    assert "list_objects_v2" not in world.s3.calls


@pytest.mark.parametrize("location", ["a1/sub/b2/", "a1/catalogs/b2/"])
def test_a_nested_asset_elsewhere_proceeds(world, location):
    assert "run" in world.run(world.state(excludeLocations=[location]))


def test_bucket_key_not_configured(world):
    world.encrypt("aws:kms", KEY_ARN)
    refused(world.run(), "DataCatalogBucketKeyNotConfigured")
    world.encrypt("aws:kms:dsse", KEY_ARN)
    refused(world.run(), "DataCatalogBucketKeyNotConfigured")
    world.register_key()
    world.encrypt("aws:kms", KEY_ARN)
    assert "run" in world.run()
    world.register_key(None)
    world.encrypt("AES256")
    assert "run" in world.run()


def test_no_key_map_is_read_from_the_environment_or_the_state(world):
    """The registration row is the one source: a map in the state or the module changes nothing."""
    world.encrypt("aws:kms", KEY_ARN)
    refused(world.run(world.state(bucketKmsKeyArns={BUCKET: KEY_ARN})), "DataCatalogBucketKeyNotConfigured")
    assert not hasattr(world.module, "BUCKET_KMS_KEY_ARNS")


def test_vams_bucket_under_the_shared_cmk_proceeds(world):
    world.register_key()
    world.encrypt("aws:kms", KEY_ARN)
    assert "run" in world.run()


@pytest.mark.parametrize("location", [None, {"Key": ""}, {"Key": "a1"}, {"Key": "ops/site-a/scan.e57"}])
def test_row_without_a_folder_location(world, location):
    row = {"assetLocation": location} if location is not None else {}
    world.asset(**row)
    if location is None:
        world.assets.update_item(Key={"databaseId": "db1", "assetId": "a1"}, UpdateExpression="REMOVE assetLocation")
    outcome = refused(world.run(), "DataCatalogAssetLocationNotSupported")
    assert "a1" not in outcome["cause"]
    assert "list_objects_v2" not in world.s3.calls


def test_a_leading_slash_location_proceeds(world):
    world.asset(assetLocation={"Key": "/scans/"})
    assert "run" in world.run(world.state(assetRootS3Key="scans/"))


@pytest.mark.parametrize("launched", ["a1/", ""])
def test_root_differs_from_the_launch(world, launched):
    world.asset(assetLocation={"Key": "moved/a1/"})
    outcome = refused(world.run(world.state(assetRootS3Key=launched)), "DataCatalogAssetLocationNotSupported")
    assert "moved" not in outcome["cause"] and "a1/" not in outcome["cause"]


def shared_row(**overrides):
    row = {"databaseId": "db2", "assetId": "a2", "bucketId": "b1", "locationBucket": BUCKET, "locationKey": "a1/"}
    row.update(overrides)
    return row


def test_shared_location(world):
    world.asset(locationBucket=BUCKET, locationKey="a1/")
    assert "run" in world.run()  # only the asset's own row
    world.assets.put_item(Item=shared_row())
    refused(world.run(), "DataCatalogAssetLocationShared")
    world.assets.delete_item(Key={"databaseId": "db2", "assetId": "a2"})
    world.assets.put_item(Item=shared_row(databaseId="db2#deleted"))
    assert "run" in world.run()
    world.assets.delete_item(Key={"databaseId": "db2#deleted", "assetId": "a2"})
    world.assets.put_item(Item=shared_row(locationKey="a1/sub/"))
    assert "run" in world.run()


def test_a_row_without_location_attributes_is_accepted_and_the_index_is_not_queried(world):
    world.assets.put_item(Item=shared_row())
    calls = []
    real = world.assets.query
    world.assets = mock.MagicMock(wraps=world.assets)
    world.module.asset_table = world.assets
    world.assets.query.side_effect = lambda **kw: calls.append(kw) or real(**kw)
    assert "run" in world.run()
    assert [kw for kw in calls if kw.get("IndexName") == ASSET_LOCATION_INDEX] == []


def test_the_hidden_segment_rule_is_lifted_with_the_s0a_record(world):
    for location, root in (("assets/_tmp/a1/", "assets/_tmp/a1/"), ("assets/.x/a1/", "assets/.x/a1/"),
                           ("assets/a_1/", "assets/a_1/")):
        world.asset(assetLocation={"Key": location})
        assert "run" in world.run(world.state(assetRootS3Key=root)), location
    world.assets.put_item(Item={"databaseId": "db1", "assetId": "a1", "bucketId": "b1",
                                "assetLocation": {"Key": "team1/_db/a1/"}, "assetCapabilities": ["dataCatalogued"]})
    assert "run" in world.run(world.state(assetRootS3Key="team1/_db/a1/"))


def test_a_hidden_segment_is_refused_when_the_rule_is_switched_back(world):
    with mock.patch.object(world.module, "HIDDEN_ROOT_SEGMENTS_SUPPORTED", False):
        for location in ("assets/_tmp/a1/", "assets/.x/a1/", "team1/_db/a1/"):
            world.asset(assetLocation={"Key": location})
            refused(world.run(world.state(assetRootS3Key=location)), "DataCatalogAssetLocationNotSupported")
        world.asset(assetLocation={"Key": "assets/a_1/"})
        assert "run" in world.run(world.state(assetRootS3Key="assets/a_1/"))


def test_unsupported_location_character(world):
    world.asset(assetLocation={"Key": "assets/day 1/a1/"})
    state = world.state(assetRootS3Key="assets/day 1/a1/")
    assert "run" in world.run(state)  # the Athena probe found no unreadable character
    with mock.patch.object(world.module.catalogLayout, "UNSUPPORTED_LOCATION_CHARACTERS", (" ",)):
        refused(world.run(state), "DataCatalogAssetLocationNotSupported")


def test_the_flags_agree_with_the_eligibility_lane():
    path = os.path.join(REPO_ROOT, "backend", "backend", "common", "addonAssetCapabilities.py")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    found = re.findall(r"^HIDDEN_ROOT_SEGMENTS_SUPPORTED = (True|False)$", text, re.M)
    assert found == [str(load_local("catalogConstants").HIDDEN_ROOT_SEGMENTS_SUPPORTED)]
    assert "UNSUPPORTED_LOCATION_CHARACTERS: Tuple[str, ...] = ()" in text
    assert load_local("catalogLayout").UNSUPPORTED_LOCATION_CHARACTERS == ()


# ---------------------------------------------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------------------------------------------

def test_open_run_entry(world):
    world.put_asset_record(generation=7)
    real_append = world.module.catalogState.append_open_run
    appended = []

    def spy(table, database_id, asset_id, entry):
        appended.append(entry)
        return real_append(table, database_id, asset_id, entry)

    with mock.patch.object(world.module.catalogState, "append_open_run", side_effect=spy):
        with mock.patch.object(world.module.time, "time", return_value=1730000000.75):
            result = world.run()
    run = result["run"]
    entry = appended[0]
    assert world.asset_record()["openRuns"][0]["runId"] == entry["runId"]
    assert set(entry) == {"runId", "runKey", "executionId", "startedAt"}
    assert entry["runKey"] == load_local("dataCatalogKeys").run_key("exec-1")
    assert isinstance(entry["startedAt"], int) and isinstance(run["startedAt"], int)
    assert int(entry["startedAt"]) == run["startedAt"] == 1730000000
    assert run["runId"] == entry["runId"] == "direct"
    assert run["generationAtStart"] == 7
    assert run["assetRoot"] == "a1/" and run["bucketName"] == BUCKET and run["executionId"] == "exec-1"
    assert result["externalSfnTaskToken"] == "tok"


def test_a_retried_gate_takes_one_open_run_slot(world):
    first = world.run()
    second = world.run()
    assert second["run"]["generationAtStart"] == first["run"]["generationAtStart"]
    assert len(world.asset_record()["openRuns"]) == 1
    other = world.run(world.state(workflowExecutionId="exec-2"))
    assert other["run"]["runKey"] != first["run"]["runKey"]
    assert len(world.asset_record()["openRuns"]) == 2


def test_gate_order(world):
    """A fixture that fails every check reports the first row's code; fixing each row in turn reveals the next."""
    world.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"})
    world.asset(assetCapabilities=[], assetLocation={"Key": "moved/a1/"}, locationBucket=BUCKET,
                locationKey="moved/a1/")
    world.assets.put_item(Item=shared_row(locationKey="moved/a1/"))
    world.raw.put_object(Bucket=BUCKET, Key="moved/a1/.vams-catalog/schema.json", Body=b"bad")
    world.encrypt("aws:kms", KEY_ARN)
    state = world.state(assetRootS3Key="a1/", excludeLocations=["moved/a1/.vams-catalog/"],
                        systemExecutionContext={"v": 1, "reason": "direct", "runId": "r"})
    expected = []

    def step(code, fix):
        assert world.run(state)["outcome"]["error"] == code
        expected.append(code)
        fix()

    step("DataCatalogAssetBucketNotVersioned", lambda: world.raw.put_bucket_versioning(
        Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"}))
    step("DataCatalogTemplateValueInvalid", lambda: state.update(systemExecutionContext=None))
    step("AssetNotSetForDataCatalog", lambda: world.asset(assetLocation={"Key": "moved/a1/"},
                                                           locationBucket=BUCKET, locationKey="moved/a1/"))
    world.put_asset_record(state="deregistered")
    step("AssetNotSetForDataCatalog", lambda: world.put_asset_record(state="enabled"))
    step("DataCatalogFolderConflict", lambda: None)
    state["excludeLocations"] = []
    step("DataCatalogFolderConflict", lambda: world.raw.put_object(Bucket=BUCKET, Key="moved/a1/.vams-catalog/schema.json",
                                                                   Body=VALID_SCHEMA))
    step("DataCatalogBucketKeyNotConfigured", lambda: world.encrypt("AES256"))
    step("DataCatalogAssetLocationNotSupported", lambda: state.update(assetRootS3Key="moved/a1/"))
    step("DataCatalogAssetLocationShared", lambda: world.assets.delete_item(Key={"databaseId": "db2",
                                                                                  "assetId": "a2"}))
    assert "run" in world.run(state)
    assert len(expected) == 9


def test_open_runs_full_raises(world):
    # Amended with (2026-12-14): the cap counts runs still running; 20 of them refuse the gate.
    now = int(time.time())
    runs = [{"runId": f"r{n}", "runKey": f"k{n}", "executionId": f"e{n}", "startedAt": now - 100 + n}
            for n in range(20)]
    world.put_asset_record(openRuns=runs)
    with pytest.raises(world.module.catalogState.OpenRunsFull):
        world.run()
    assert [r["runId"] for r in world.asset_record()["openRuns"]] == [f"r{n}" for n in range(20)]
    assert "failureReason" not in world.asset_record()


def test_ended_runs_do_not_refuse_the_gate(world):
    now = int(time.time())
    runs = [{"runId": f"r{n}", "runKey": f"k{n}", "executionId": f"e{n}", "startedAt": now - 100,
             "endedAt": now - 50} for n in range(25)]
    world.put_asset_record(openRuns=runs)
    assert "run" in world.run()
    assert len(world.asset_record()["openRuns"]) == 26


def test_no_log_line_holds_the_task_token(world):
    world.module.logger = mock.MagicMock()
    world.run()
    refused(world.run(world.state(assetRootS3Key="elsewhere/")), "DataCatalogAssetLocationNotSupported")
    assert "tok" not in " ".join(str(call) for call in world.module.logger.method_calls).replace("stateKeys", "")


# ---------------------------------------------------------------------------------------------------------------
# A single-file launch for a version that is already catalogued runs nothing
# ---------------------------------------------------------------------------------------------------------------

def file_row(world, key="/a.csv", version="v1", state="current", schema_hash="h1"):
    record_key = load_local("dataCatalogKeys").file_record_key(key, version)
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": record_key, "relativeFileKey": key,
                                "versionId": version, "state": state, "schemaHash": schema_hash})


def file_launch(world, reason="upload", key="/a.csv", version="v1"):
    context = {"v": 1, "reason": reason, "runId": "r-1", "chunk": 0}
    return world.run(world.state(systemExecutionContext=context, relativeFileKey=key, inputVersionId=version))


def test_a_launch_for_a_catalogued_version_is_a_recorded_skip_without_an_open_run(world):
    world.put_asset_record(schemaHash="h1")
    file_row(world)
    for reason in ("upload", "coalesced"):
        result = file_launch(world, reason)
        assert result["outcome"] == {"status": "skipped", "reason": "alreadyCatalogued"}
        assert "run" not in result
    assert not world.asset_record().get("openRuns")


@pytest.mark.parametrize("reason, key, version, row", [
    ("reprocess", "/a.csv", "v1", {}), ("schemaChange", "/a.csv", "v1", {}), ("catalogEdit", "/a.csv", "v1", {}),
    ("upload", "/a.csv", "v2", {}), ("upload", "/a.csv", "", {}), ("upload", "/", "v1", {}),
    ("upload", "/a.csv", "v1", {"state": "archived"}), ("upload", "/a.csv", "v1", {"schema_hash": "old"})])
def test_a_launch_that_has_work_to_do_still_runs(world, reason, key, version, row):
    world.put_asset_record(schemaHash="h1")
    file_row(world, **row)
    result = file_launch(world, reason, key, version)
    assert "outcome" not in result and result["run"]["reason"] == reason
