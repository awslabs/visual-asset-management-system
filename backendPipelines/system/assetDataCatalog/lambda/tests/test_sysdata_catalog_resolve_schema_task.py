#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""ResolveSchemaTask: listing, planning and the objects it writes under the run's auxiliary prefix (moto)."""

import json
from unittest import mock

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_asset_table, create_state_table, create_versioned_bucket
from sysdata_catalog_fixtures import csv_bytes
from sysdata_catalog_harness import load_handler, load_local

pytestmark = pytest.mark.unit

BUCKET = "vams-asset-bucket-test"
AUX = "aux-bucket"
AUX_RUN = f"s3://{AUX}/pipelines/system-asset-data-catalog/exec-1/"
PLAN = "pipelines/system-asset-data-catalog/exec-1/catalog-plan/"
ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX, "ASSET_STORAGE_TABLE_NAME": "asset-table",
       "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"}
CSV = csv_bytes(["a", "b"], [["1", "2"], ["3", "4"]])


class Calls:
    """Records the order of the S3 and DynamoDB calls the handler makes."""

    def __init__(self, client, events, prefix):
        self._client, self._events, self._prefix = client, events, prefix

    def __getattr__(self, name):
        target = getattr(self._client, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self._events.append((self._prefix, name, kwargs))
            return target(*args, **kwargs)
        return call


class World:
    def __init__(self, module, raw, assets, states, events):
        self.module, self.raw, self.assets, self.states, self.events = module, raw, assets, states, events
        self.versions = {}

    def put(self, key, body):
        response = self.raw.put_object(Bucket=BUCKET, Key=key, Body=body)
        self.versions[key] = response["VersionId"]
        return response["VersionId"]

    def state(self, relative_key="/", **overrides):
        value = {"databaseId": "db1", "assetId": "a1", "bucketId": "b1", "relativeFileKey": relative_key,
                 "inputVersionId": "", "assetRootS3Key": "a1/", "excludeLocations": [], "auxRunPrefix": AUX_RUN,
                 "workflowExecutionId": "exec-1", "externalSfnTaskToken": "tok",
                 "run": {"runId": "run-1", "runKey": "k" * 12, "reason": "upload", "generationAtStart": 1,
                         "assetRoot": "a1/", "bucketName": BUCKET, "startedAt": 1730000000,
                         "executionId": "exec-1"}}
        run_overrides = overrides.pop("run", None)
        value.update(overrides)
        if run_overrides:
            value["run"] = dict(value["run"], **run_overrides)
        return value

    def asset_record(self, **attributes):
        item = {"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1", "assetId": "a1",
                "state": "enabled", "generation": 1}
        item.update(attributes)
        self.states.put_item(Item=item)

    def file_row(self, key, version, schema_hash, **attributes):
        keys = load_local("dataCatalogKeys")
        item = {"databaseId:assetId": "db1:a1", "recordKey": keys.file_record_key(key, version),
                "relativeFileKey": key, "versionId": version, "schemaHash": schema_hash, "state": "current",
                "tableNames": [], "contentIdentity": "SHA256:aaa"}
        item.update(attributes)
        self.states.put_item(Item=item)

    def read_json(self, key):
        return json.loads(self.raw.get_object(Bucket=AUX, Key=key)["Body"].read())

    def run(self, state=None):
        return self.module.lambda_handler(state or self.state(), None)

    def items(self):
        return self.read_json(PLAN + "items.json")


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        module = load_handler("resolveSchema", ENV)
        raw = create_versioned_bucket(BUCKET)
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=AUX)
        assets, states = create_asset_table("asset-table"), create_state_table("state-table")
        events = []
        module.s3 = Calls(raw, events, "s3")
        module.asset_table, module.state_table = assets, states
        yield World(module, raw, assets, states, events)


def written(world):
    return [call for call in world.events if call[1] in ("put_object",)]


def test_whole_asset_lists_versions_and_pins_latest(world):
    world.put("a1/data/x.csv", CSV)
    latest = world.put("a1/data/x.csv", CSV + b"5,6\n")
    world.put("a1/data/y.csv", CSV)
    world.raw.delete_object(Bucket=BUCKET, Key="a1/data/y.csv")  # a delete marker: the key is gone
    result = world.run()
    names = [call[1] for call in world.events]
    assert "list_object_versions" in names
    assert "list_objects_v2" not in names and "list_objects" not in names
    items = world.items()
    assert [(i["relativeFileKey"], i["versionId"]) for i in items] == [("/data/x.csv", latest)]
    assert result["itemCount"] == 1 and result["counts"]["considered"] == 1


def test_planned_at_precedes_the_listing(world):
    world.put("a1/data/x.csv", CSV)
    world.asset_record(pendingWholeAssetRunId="run-1")
    order = []
    real = world.module.catalogState.set_planned_at

    def spy(*args, **kwargs):
        order.append("planned")
        return real(*args, **kwargs)

    original = world.module._list_latest_versions

    def listing(*args, **kwargs):
        order.append("list")
        return original(*args, **kwargs)

    with mock.patch.object(world.module.catalogState, "set_planned_at", side_effect=spy), \
            mock.patch.object(world.module, "_list_latest_versions", side_effect=listing):
        world.run()
    assert order == ["planned", "list"]
    assert world.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"]["plannedAt"]


def test_planned_at_is_not_set_for_another_run(world):
    world.put("a1/data/x.csv", CSV)
    world.asset_record(pendingWholeAssetRunId="run-other")
    world.run()
    item = world.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"]
    assert "plannedAt" not in item


def test_single_file_reads_only_the_pinned_version(world):
    pinned = world.put("a1/data/x.csv", CSV)
    world.put("a1/data/x.csv", CSV + b"5,6\n")
    result = world.run(world.state("/data/x.csv", inputVersionId=pinned))
    heads = [call for call in world.events if call[1] == "head_object"]
    assert len(heads) == 1 and heads[0][2]["VersionId"] == pinned and heads[0][2]["Key"] == "a1/data/x.csv"
    assert not [c for c in world.events if c[1] in ("list_object_versions", "list_objects_v2")]
    assert result["itemCount"] == 1 and world.items()[0]["versionId"] == pinned


def test_whole_asset_drops_nested_assets_and_empty_segments(world):
    for key in ("a1/x.csv", "a1//x.csv", "a1/sub/b2/z.csv", "a1/sub/y.csv"):
        world.put(key, CSV)
    seen = []
    real = world.module.infer_schema

    def spy(files, *args, **kwargs):
        seen.append([f.relative_key for f in files])
        return real(files, *args, **kwargs)

    with mock.patch.object(world.module, "infer_schema", side_effect=spy):
        result = world.run(world.state(excludeLocations=["a1/sub/b2/"]))
    assert [i["relativeFileKey"] for i in world.items()] == ["/sub/y.csv", "/x.csv"]
    assert result["counts"] == {"considered": 2, "skippedAlreadyCatalogued": 0, "skippedPreviouslyFailed": 0, "emptySegment": 1,
                                "inferenceSkipped": 0, "unmatched": 1, "leftForLaterRun": 0}
    assert world.read_json(PLAN + "listing-skips.json") == [{"relativeFileKey": "//x.csv", "reason": "emptySegment"}]
    assert seen == [["/sub/y.csv", "/x.csv"]] or sorted(seen[0]) == ["/sub/y.csv", "/x.csv"]
    assert all("b2" not in key and "//" not in key for key in seen[0])


def test_listing_skips_are_capped(world):
    for n in range(1001):
        world.put(f"a1/d{n}//x.csv", b"x")
    result = world.run()
    assert len(world.read_json(PLAN + "listing-skips.json")) == 1000
    assert result["counts"]["emptySegment"] == 1001 and result["itemCount"] == 0


def test_single_file_with_an_empty_segment_plans_nothing(world):
    world.put("a1//x.csv", CSV)
    result = world.run(world.state("//x.csv"))
    assert not [c for c in world.events if c[1] == "head_object"]
    assert result["itemCount"] == 0 and result["counts"]["emptySegment"] == 1 and "outcome" not in result
    assert world.read_json(PLAN + "listing-skips.json") == [{"relativeFileKey": "//x.csv", "reason": "emptySegment"}]


def test_plan_file_and_small_state(world):
    for n in range(50):
        world.put(f"a1/data/f{n}.csv", CSV)
    result = world.run()
    prefix = AUX_RUN + "catalog-plan/"
    assert result["planS3Key"] == prefix + "items.json" and result["mapResultPrefix"] == prefix + "map-results/"
    assert result["hintRefreshS3Key"] == prefix + "hint-refresh.json"
    assert result["listingSkipsS3Key"] == prefix + "listing-skips.json"
    assert result["schema"]["documentS3Key"] == prefix + "schema.json"
    assert (result["planBucket"], result["planKey"]) == (AUX, PLAN + "items.json")
    assert world.read_json(PLAN + "hint-refresh.json") == {}
    parse = load_local("catalogSchema").parse_catalog_schema
    document = world.read_json(PLAN + "schema.json")
    assert parse(json.dumps(document).encode()) is not None and document["tables"][0]["name"] == "data"
    assert result["itemCount"] == len(world.items()) == 50
    state_bytes = json.dumps(result).encode()
    assert len(state_bytes) < 8 * 1024
    big = dict(world.state(), filler="x")
    assert len(json.dumps(big)) < len(state_bytes) + 1


def test_an_aux_prefix_in_another_bucket_raises(world):
    with pytest.raises(world.module.AuxiliaryPrefixInvalid):
        world.run(world.state(auxRunPrefix="s3://other-bucket/pipelines/x/e/"))
    with pytest.raises(world.module.AuxiliaryPrefixInvalid):
        world.run(world.state(auxRunPrefix=f"s3://{AUX}/elsewhere/x/e/"))
    assert written(world) == []


def test_folder_conflict_is_recorded(world):
    world.put("a1/.vams-catalog/schema.json", b"not json")
    result = world.run()
    assert result["outcome"]["error"] == "DataCatalogFolderConflict"
    assert "itemCount" not in result and not [c for c in world.events if c[1] == "put_object"]


def test_schema_missing_plans_nothing(world):
    world.put("a1/data/x.csv", CSV)
    world.asset_record(schemaSource="user", schemaHash="u" * 64, schemaVersionId="vOld")
    result = world.run()
    assert result["itemCount"] == 0 and result["schema"]["writeRequired"] is False
    assert result["schema"]["status"] == "schemaMissing" and result["schema"]["schemaHash"] == "u" * 64
    assert world.items() == []
    reprocess = world.run(world.state(run={"reason": "reprocess"}))
    assert reprocess["itemCount"] == 1 and reprocess["schema"]["writeRequired"] is True


def test_write_required_is_written_once(world):
    world.put("a1/data/x.csv", CSV)
    result = world.run()
    assert result["schema"]["writeRequired"] is True
    puts = [c for c in world.events if c[1] == "put_object" and c[2].get("Bucket") == BUCKET]
    assert [c[2]["Key"] for c in puts] == ["a1/.vams-catalog/schema.json"]


def test_a_user_schema_is_used_and_not_rewritten(world):
    user = {"schemaVersion": 1, "tables": [{
        "name": "imu", "source": "extract", "format": "csv", "location": "data/", "match": ["data/*.csv"],
        "columns": [{"name": "a", "type": "string"}, {"name": "b", "type": "string"}]}]}
    version = world.put("a1/.vams-catalog/schema.json", json.dumps(user).encode())
    world.put("a1/data/x.csv", CSV)
    result = world.run()
    assert result["schema"]["schemaSource"] == "user" and result["schema"]["writeRequired"] is False
    assert result["schema"]["schemaVersionId"] == version
    assert world.items()[0]["mode"] == "extract" and world.items()[0]["tableNames"] == ["imu"]


def test_single_file_inference_keeps_other_tables(world):
    stamped = {"schemaVersion": 1, "tables": [{
        "name": "imu", "source": "extract", "format": "csv", "location": "bag/", "match": ["bag/*.csv"],
        "columns": [{"name": "t", "type": "bigint"}]}]}
    world.raw.put_object(Bucket=BUCKET, Key="a1/.vams-catalog/schema.json", Body=json.dumps(stamped).encode(),
                         Metadata={"vams-changesource": "workflowExecution",
                                   "vams-changeworkflowid": "system-asset-data-catalog"})
    world.put("a1/bag/a.csv", csv_bytes(["t"], [["1"]]))
    new_version = world.put("a1/logs/new.csv", CSV)
    result = world.run(world.state("/logs/new.csv", inputVersionId=new_version))
    document = world.read_json(PLAN + "schema.json")
    assert [t["name"] for t in document["tables"]] == ["imu", "logs"]
    keys = load_local("dataCatalogKeys")
    assert keys.schema_hash({"schemaVersion": 1, "tables": [document["tables"][0]]}) == keys.schema_hash(stamped)
    assert result["schema"]["writeRequired"] is True


def test_exclusivity_and_column_changes_reach_the_state(world):
    keys = load_local("dataCatalogKeys")
    user = {"schemaVersion": 1, "tables": [{
        "name": "data", "source": "inPlace", "format": "csv", "location": "data/", "match": ["data/*.csv"],
        "columns": [{"name": "a", "type": "string"}, {"name": "b", "type": "string"}]}]}
    world.put("a1/.vams-catalog/schema.json", json.dumps(user).encode())
    world.put("a1/data/a.csv", CSV)
    world.put("a1/data/a.csv.previewFile.png", b"png")
    result = world.run()
    assert result["schema"]["tablesToDeregister"] == [{"table": "data", "reason": "inPlaceLocationNotExclusive"}]
    assert world.read_json(PLAN + "schema.json")["tables"] == []
    on_disk = json.loads(world.raw.get_object(Bucket=BUCKET, Key="a1/.vams-catalog/schema.json")["Body"].read())
    assert [t["name"] for t in on_disk["tables"]] == ["data"]
    assert keys is not None


def test_an_added_column_reaches_the_state_and_skips_extraction(world):
    keys = load_local("dataCatalogKeys")

    def schema(columns):
        return json.dumps({"schemaVersion": 1, "tables": [{
            "name": "imu", "source": "extract", "format": "csv", "location": "data/", "match": ["data/*.csv"],
            "columns": columns}]}).encode()

    old_columns = [{"name": "a", "type": "string"}]
    new_columns = old_columns + [{"name": "b", "type": "string"}]
    old_version = world.put("a1/.vams-catalog/schema.json", schema(old_columns))
    world.put("a1/.vams-catalog/schema.json", schema(new_columns))
    csv_version = world.put("a1/data/a.csv", CSV)
    old_hash = keys.schema_hash(json.loads(schema(old_columns)))
    world.asset_record(schemaVersionId=old_version, schemaHash=old_hash, schemaSource="user")
    world.file_row("/data/a.csv", csv_version, old_hash)
    result = world.run()
    assert result["schema"]["columnChanges"] == {"imu": "additive"} and result["itemCount"] == 0
    refresh = world.read_json(PLAN + "hint-refresh.json")["/data/a.csv"]
    assert refresh["schemaHash"] == result["schema"]["schemaHash"]
    versioned = [c for c in world.events if c[1] == "get_object" and c[2].get("VersionId") == old_version]
    assert len(versioned) == 1


def test_a_failed_read_fails_the_run(world):
    world.put("a1/data/x.csv", CSV)

    def broken(self, listed, byte_range):
        raise RuntimeError("down")

    with mock.patch.object(world.module.AssetReaders, "_get", broken):
        with pytest.raises(Exception) as raised:
            world.run()
    assert type(raised.value).__name__ == "InferenceReadError"
    assert not [c for c in world.events if c[1] == "put_object" and c[2].get("Key", "").endswith("items.json")]


def test_content_identity_uses_a_full_object_checksum_only(world):
    identity = world.module.content_identity
    assert identity({"ChecksumSHA256": "abc="}) == "SHA256:abc="
    assert identity({"ChecksumType": "COMPOSITE", "ChecksumSHA256": "abc="}) is None
    assert identity({"ChecksumSHA256": "abc=-3"}) is None
    assert identity({"ETag": '"x"'}) is None
    assert identity({"ChecksumCRC32C": "q"}) == "CRC32C:q"


def test_the_reuse_lookup_reads_stamps_rows_and_parts(world):
    keys = load_local("dataCatalogKeys")
    world.raw.put_object(Bucket=BUCKET, Key="a1/bag/a.mcap", Body=b"x", Metadata={
        "vams-changedatabaseidfrom": "db0", "vams-changeassetidfrom": "a0",
        "vams-changeassetfilepathfrom": "/bag/src.mcap", "vams-changeassetfileversionfrom": "vs"})
    world.raw.put_object(Bucket=BUCKET, Key="a1/bag/plain.mcap", Body=b"x")
    world.assets.put_item(Item={"databaseId": "db0", "assetId": "a0", "assetLocation": {"Key": "a0/"},
                                "locationBucket": BUCKET})
    source_key = keys.source_key("/bag/src.mcap")
    world.raw.put_object(Bucket=BUCKET, Key=f"a0/.vams-catalog/tables/imu/run0/part-{source_key}-00000.parquet", Body=b"p")
    world.states.put_item(Item={"databaseId:assetId": "db0:a0", "recordKey": "TABLE#imu", "source": "extract",
                                "location": ".vams-catalog/tables/imu/run0/"})
    world.states.put_item(Item={"databaseId:assetId": "db0:a0", "recordKey": "TABLE#ref", "source": "catalog",
                                "location": ".vams-catalog/tables/ref/"})
    row = {"databaseId:assetId": "db0:a0", "recordKey": keys.file_record_key("/bag/src.mcap", "vs"),
           "relativeFileKey": "/bag/src.mcap", "versionId": "vs", "tableNames": ["imu", "ref"]}
    world.states.put_item(Item=row)
    lookup = world.module.S3ReuseLookup(world.module.s3, BUCKET, "a1/", world.states, world.assets)
    assert world.module.S3ReuseLookup.source_stamp(lookup, "/bag/plain.mcap", "") is None
    stamp = lookup.source_stamp("/bag/a.mcap", "")
    assert stamp == {"databaseId": "db0", "assetId": "a0", "relativeFileKey": "/bag/src.mcap", "versionId": "vs"}
    found = lookup.source_row("db0", "a0", "/bag/src.mcap", "vs")
    assert found["tableNames"] == ["imu", "ref"]
    assert lookup.part_locations(found, stamp) == {"imu": "a0/.vams-catalog/tables/imu/run0/"}
    listing = [c for c in world.events if c[1] == "list_objects_v2"]
    assert listing[0][2]["Prefix"] == f"a0/.vams-catalog/tables/imu/run0/part-{source_key}-" and listing[0][2]["MaxKeys"] == 1
    # the parts are gone: not readable, so not reusable
    world.raw.delete_object(Bucket=BUCKET, Key=f"a0/.vams-catalog/tables/imu/run0/part-{source_key}-00000.parquet",
                            VersionId=world.raw.list_object_versions(Bucket=BUCKET, Prefix="a0/.vams-catalog/")[
                                "Versions"][0]["VersionId"])
    assert lookup.part_locations(found, stamp) is None
    # retained locations answer when the current Location holds nothing
    world.raw.put_object(Bucket=BUCKET, Key=f"a0/.vams-catalog/tables/imu/old/part-{source_key}-00000.parquet", Body=b"p")
    retained = dict(found, retainedLocations={"imu": ".vams-catalog/tables/imu/old/"})
    assert lookup.part_locations(retained, stamp) == {"imu": "a0/.vams-catalog/tables/imu/old/"}
    # a source asset in another bucket is not reusable
    world.assets.put_item(Item={"databaseId": "db0", "assetId": "a0", "assetLocation": {"Key": "a0/"},
                                "locationBucket": "another-bucket"})
    assert lookup.part_locations(retained, stamp) is None
