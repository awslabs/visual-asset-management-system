#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

""" On moto, one case per row: new file, new version, rename or move, copy from another catalogued asset,
unarchive inside and after the grace window, file and asset version revert, and a restored schema.json. Archive and
delete (prune) are the prune function's rows; lifecycle expiration is the coverage diff's."""

import io
import json

import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_pipeline_driver import AUX, BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit

SCHEMA = (b'{"schemaVersion": 1, "tables": [{"name": "d", "source": "extract", "format": "csv", "location": "d/", '
          b'"match": ["d/*.csv"], "columns": [{"name": "v", "type": "bigint"}]}]}')
STAMP = ("vams-changedatabaseidfrom", "vams-changeassetidfrom", "vams-changeassetfilepathfrom",
         "vams-changeassetfileversionfrom")


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        p = Pipeline()
        p.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
        yield p


def put(pipeline, relative, body, stamp=None, root=ROOT):
    metadata = dict(zip(STAMP, stamp)) if stamp else {}
    if stamp:
        metadata["vams-changesource"] = "fileRevert" if stamp[2] == relative else "fileCopy"
    return pipeline.raw.put_object(Bucket=BUCKET, Key=root + relative[1:], Body=body, Metadata=metadata,
                                   ChecksumAlgorithm="SHA256")["VersionId"]


def plan_items(pipeline, state):
    return {i["relativeFileKey"]: i for i in json.loads(pipeline.raw.get_object(Bucket=AUX, Key=state["planKey"])
                                                        ["Body"].read())}


def run_planned(pipeline, execution):
    state = pipeline.gate_and_resolve(execution)
    items = plan_items(pipeline, state) if state.get("itemCount") else {}
    pipeline.map(state)
    return pipeline.commit(state), items


def table_row(pipeline):
    return pipeline.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#d"},
                                    ConsistentRead=True)["Item"]


def current(pipeline):
    return {r["relativeFileKey"]: r for r in pipeline.rows("FILE#") if r.get("state", "current") == "current"}


def parts_for(pipeline, relative):
    row = table_row(pipeline)
    sk = pipeline.keys.source_key(relative)
    keys = [o["Key"] for o in pipeline.latest(ROOT + row["location"]) if f"part-{sk}-" in o["Key"]]
    return [pq.read_table(io.BytesIO(pipeline.raw.get_object(Bucket=BUCKET, Key=k)["Body"].read())) for k in keys]


def test_a_new_file_is_an_append(pipeline):
    for name in ("a", "b", "c"):
        put(pipeline, f"/d/{name}.csv", f"v\n{ord(name)}\n".encode())
    run_planned(pipeline, "exec-1")
    location = table_row(pipeline)["location"]
    put(pipeline, "/d/n.csv", b"v\n9\n")
    result, items = run_planned(pipeline, "exec-2")
    assert items["/d/n.csv"]["mode"] == "extract" and result["commit"]["outcome"] == "committed"
    assert table_row(pipeline)["location"] == location and int(table_row(pipeline)["partCount"]) == 4


def test_a_new_version_replaces_the_old_row_and_parts(pipeline):
    v1 = put(pipeline, "/d/a.csv", b"v\n1\n")
    run_planned(pipeline, "exec-1")
    v2 = put(pipeline, "/d/a.csv", b"v\n2\n")
    run_planned(pipeline, "exec-2")
    rows = [r for r in pipeline.rows("FILE#") if r["relativeFileKey"] == "/d/a.csv"]
    assert [r["versionId"] for r in rows] == [v2] and v1 != v2
    tables = parts_for(pipeline, "/d/a.csv")
    assert tables and {v for t in tables for v in t.column("version_id").to_pylist()} == {v2}


def test_a_rename_with_its_stamp_is_reused_under_the_new_key(pipeline):
    body = b"v\n7\n"
    va = put(pipeline, "/d/a.csv", body)
    run_planned(pipeline, "exec-1")
    put(pipeline, "/d/moved.csv", body, stamp=("db1", "a1", "/d/a.csv", va))
    result, items = run_planned(pipeline, "exec-2")
    assert items["/d/moved.csv"]["mode"] == "reuse" and result["commit"]["outcome"] == "committed"
    tables = parts_for(pipeline, "/d/moved.csv")
    assert tables and set(tables[0].column("relative_key").to_pylist()) == {"/d/moved.csv"}
    assert "/d/moved.csv" in current(pipeline)


def _catalogued_source_asset(pipeline, schema_hash, body):
    """Another catalogued asset in the same database: its row, its table row and its part."""
    pipeline.assets.put_item(Item={"databaseId": "db1", "assetId": "a2", "bucketId": "b1",
                                   "assetLocation": {"Key": "a2/"}, "assetCapabilities": ["dataCatalogued"]})
    version = put(pipeline, "/d/x.csv", body, root="a2/")
    identity = "SHA256:" + pipeline.raw.head_object(Bucket=BUCKET, Key="a2/d/x.csv", ChecksumMode="ENABLED")[
        "ChecksumSHA256"]
    folder = ".vams-catalog/tables/d/cccccccccccc/"
    sk = pipeline.keys.source_key("/d/x.csv")
    part = parts_bytes(pipeline)
    pipeline.raw.put_object(Bucket=BUCKET, Key=f"a2/{folder}part-{sk}-00000.parquet", Body=part)
    pipeline.states.put_item(Item={"databaseId:assetId": "db1:a2", "recordKey": pipeline.keys.file_record_key(
        "/d/x.csv", version), "relativeFileKey": "/d/x.csv", "versionId": version, "state": "current",
        "schemaHash": schema_hash, "contentIdentity": identity, "tableNames": ["d"]})
    pipeline.states.put_item(Item={"databaseId:assetId": "db1:a2", "recordKey": "TABLE#d", "source": "extract",
                                   "location": folder})
    return version


def parts_bytes(pipeline):
    import pyarrow as pa
    sink = io.BytesIO()
    pq.write_table(pa.table({"v": pa.array([5], pa.int64()), "relative_key": ["/d/x.csv"], "version_id": ["x"],
                             "log_time_ns": pa.array([None], pa.int64()),
                             "publish_time_ns": pa.array([None], pa.int64()),
                             "sequence": pa.array([None], pa.int64())}), sink)
    return sink.getvalue()


@pytest.mark.parametrize("same_schema, mode", [(True, "reuse"), (False, "extract")])
def test_a_copy_from_a_catalogued_asset(pipeline, same_schema, mode):
    put(pipeline, "/d/a.csv", b"v\n1\n")
    first, _ = run_planned(pipeline, "exec-1")
    schema_hash = first["schema"]["schemaHash"] if same_schema else "ee" * 32
    body = b"v\n5\n"
    source_version = _catalogued_source_asset(pipeline, schema_hash, body)
    put(pipeline, "/d/copied.csv", body, stamp=("db1", "a2", "/d/x.csv", source_version))
    result, items = run_planned(pipeline, "exec-2")
    assert items["/d/copied.csv"]["mode"] == mode and result["commit"]["outcome"] == "committed"
    assert "/d/copied.csv" in current(pipeline)


@pytest.mark.parametrize("folder_deleted, mode", [(False, "reuse"), (True, "extract")])
def test_an_unarchive_reuses_inside_the_grace_window(pipeline, folder_deleted, mode):
    body = b"v\n3\n"
    put(pipeline, "/d/a.csv", body)
    run_planned(pipeline, "exec-1")
    row = current(pipeline)["/d/a.csv"]
    location = table_row(pipeline)["location"]
    pipeline.states.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": row["recordKey"]},
                                UpdateExpression="SET #s = :a, retainedLocations = :r",
                                ExpressionAttributeNames={"#s": "state"},
                                ExpressionAttributeValues={":a": "archived", ":r": {"d": location}})
    if folder_deleted:
        page = pipeline.raw.list_object_versions(Bucket=BUCKET, Prefix=ROOT + location)
        for version in page.get("Versions") or []:
            pipeline.raw.delete_object(Bucket=BUCKET, Key=version["Key"], VersionId=version["VersionId"])
    put(pipeline, "/d/a.csv", body)  # unarchive copies the content forward as a new version
    result, items = run_planned(pipeline, "exec-2")
    assert items["/d/a.csv"]["mode"] == mode and result["commit"]["outcome"] == "committed"


def test_a_revert_to_a_catalogued_version_extracts_nothing(pipeline):
    """A file revert and an asset version revert are the one change source fileRevert (the asset version revert
    stamps every file it copies). Reverting to the version the catalog holds is a content-identity skip: the row's
    hints are refreshed and no part is written or copied."""
    body = b"v\n4\n"
    v1 = put(pipeline, "/d/a.csv", body)
    run_planned(pipeline, "exec-1")
    parts_before = [o["Key"] for o in pipeline.latest(ROOT + ".vams-catalog/tables/d/")]
    v3 = put(pipeline, "/d/a.csv", body, stamp=("db1", "a1", "/d/a.csv", v1))
    state = pipeline.gate_and_resolve("exec-2")
    assert state["itemCount"] == 0 and state["counts"]["skippedAlreadyCatalogued"] == 1
    pipeline.map(state)
    result = pipeline.commit(state)
    assert result["commit"]["outcome"] == "committed"
    row = current(pipeline)["/d/a.csv"]
    assert row["versionId"] == v1 and row.get("sourceETag") is not None and v3 != v1
    assert [o["Key"] for o in pipeline.latest(ROOT + ".vams-catalog/tables/d/")] == parts_before


def test_a_revert_to_a_superseded_version_is_extracted_again(pipeline):
    """An asset version revert re-extracts or reuses. The row of a superseded version is deleted at the
    commit that replaced it, so the from-keys name no row and the file is extracted."""
    v1 = put(pipeline, "/d/a.csv", b"v\n1\n")
    run_planned(pipeline, "exec-1")
    put(pipeline, "/d/a.csv", b"v\n2\n")
    run_planned(pipeline, "exec-2")
    v3 = put(pipeline, "/d/a.csv", b"v\n1\n", stamp=("db1", "a1", "/d/a.csv", v1))
    result, items = run_planned(pipeline, "exec-3")
    assert items["/d/a.csv"]["mode"] == "extract" and current(pipeline)["/d/a.csv"]["versionId"] == v3
    assert result["commit"]["outcome"] == "committed"


def test_a_restored_schema_without_provenance_is_the_user_s(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        pipeline = Pipeline()
        put(pipeline, "/d/a.csv", b"v\n1\n")
        first, _ = run_planned(pipeline, "exec-1")
        assert first["schema"]["schemaSource"] == "inferred"
        inferred = pipeline.raw.get_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json")["Body"].read()
        restored = pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=inferred)["VersionId"]
        put(pipeline, "/d/b.csv", b"v\n2\n")
        second, _ = run_planned(pipeline, "exec-2")
        assert second["schema"]["schemaSource"] == "user" and second["schema"].get("schemaWrite") is None
        latest = pipeline.raw.head_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json")["VersionId"]
        assert latest == restored and pipeline.record()["schemaSource"] == "user"
