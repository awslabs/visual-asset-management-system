#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""prepare_commit: the write list, rebuild versus append Locations, rename cases and the conditional-copy flag (moto
S3 with versioning and moto DynamoDB)."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_world import BUCKET, NEW, OLD, ROOT, CommitWorld, part_bytes
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield CommitWorld()


def item(world, key, table="t", parts=None):
    index = {"database_id": "db1", "asset_id": "a1", "relative_key": key, "version_id": "v9",
             "table_names": [table], "schema_hash": "cd" * 32}
    return {"status": "ok", "relativeFileKey": key, "versionId": "v9", "mode": "extract",
            "fileIndexRow": index, "tables": [{"table": table, "rows": 2, "parts": parts or []}]}


def prepare(world, items, table_rows, schema=None, supported=True, file_rows=None, repeat=False):
    module = load_local("catalogCommit")
    return module.prepare_commit({"s3": world.s3, "state": world.states}, world.run(), schema or {}, items,
                                 {"databaseId": "db1", "assetId": "a1"}, file_rows or {}, table_rows,
                                 repeat=repeat, conditional_copy_supported=supported, max_workers=1)


def existing_table(world, name="t", keys=("/a.csv", "/b.csv", "/c.csv")):
    old = world.folder(name, OLD)
    for key in keys:
        world.put_part(old, key, body=part_bytes(1))
        world.current_row(key, tables=(name,))
    return {"location": old[len("a1/"):], "source": "extract", "partCount": len(keys)}


def keys_of(records):
    return sorted(r["key"] for r in records)


def test_a_rebuild_write_list(world):
    table_rows = {"t": existing_table(world)}
    new = world.folder("t", NEW)
    # /a.csv is replaced (a current row exists) with two small parts: compaction merges them.
    staged = [world.put_part(new, "/a.csv", n) for n in range(2)]
    plan = prepare(world, [item(world, "/a.csv", parts=staged)], table_rows,
                   file_rows={"/a.csv": [{"state": "current", "versionId": "v1"}]})
    entry = plan.tables[0]
    assert entry["path"] == "rebuild" and entry["newLocation"] == new
    assert entry["previousLocation"] == world.folder("t", OLD)
    merged = new + f"part-{world.sk('/a.csv')}-00002.parquet"
    carried = [new + f"part-{world.sk(k)}-00000.parquet" for k in ("/b.csv", "/c.csv")]
    index_key = world.folder("file_index", NEW) + "part-all-00000.parquet"
    assert keys_of(plan.write_list) == sorted([merged] + carried + [index_key])
    assert all(r["unchangedCopy"] for r in plan.write_list if r["key"] in carried)
    assert not any(r["key"] in {s["key"] for s in staged} for r in plan.write_list)
    # Nothing but the write list is left in the new folder (step 3).
    assert world.latest(new) == sorted([merged] + carried)
    versions, markers = world.versions(new)
    assert {(v["Key"], v["VersionId"]) for v in versions} == {(r["key"], r["versionId"]) for r in entry["writes"]}
    assert markers == []
    assert plan.file_index["write"]["key"] == index_key


def test_append_keeps_the_location(world):
    table_rows = {"t": existing_table(world), "u": existing_table(world, "u", ("/x.csv",))}
    one = [world.put_part(world.folder("t", NEW), "/d.csv", 0)]
    other = [world.put_part(world.folder("u", NEW), "/y.csv", 0)]
    plan = prepare(world, [item(world, "/d.csv", "t", one), item(world, "/y.csv", "u", other)], table_rows)
    by = {e["table"]: e for e in plan.tables}
    assert by["t"]["path"] == "append" and by["t"]["newLocation"] == by["t"]["previousLocation"]
    assert by["u"]["path"] == "rebuild" and by["u"]["newLocation"] != by["u"]["previousLocation"]
    copy_key = world.folder("t", OLD) + f"part-{world.sk('/d.csv')}-00000.parquet"
    assert copy_key in [r["key"] for r in plan.write_list]
    assert one[0]["key"] not in [r["key"] for r in plan.write_list]
    assert plan.appended_tables == ["t"] and plan.first_append_done is True
    asset = world.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"]
    assert asset["appendPendingRunIds"] == {"run-1"}
    assert world.latest(world.folder("t", NEW)) == []  # staging deleted


def test_additive_change_alone_keeps_the_location(world):
    table_rows = {"imu": existing_table(world, "imu")}
    plan = prepare(world, [], table_rows, schema={"columnChanges": {"imu": "additive"}})
    entry = plan.tables[0]
    assert entry["table"] == "imu" and entry["path"] == "append"
    assert entry["newLocation"] == entry["previousLocation"] and entry["writes"] == []


def test_deregistered_table_is_left_out(world):
    table_rows = {"data": existing_table(world, "data"), "t": existing_table(world, "t", ("/q.csv",))}
    data_parts = [world.put_part(world.folder("data", NEW), "/z.csv", 0)]
    t_parts = [world.put_part(world.folder("t", NEW), "/w.csv", 0)]
    plan = prepare(world, [item(world, "/z.csv", "data", data_parts), item(world, "/w.csv", "t", t_parts)],
                   table_rows, schema={"tablesToDeregister": [{"table": "data",
                                                               "reason": "inPlaceLocationNotExclusive"}]})
    assert [e["table"] for e in plan.tables] == ["t"]
    assert not any("/tables/data/" in r["key"] for r in plan.write_list)


@pytest.mark.parametrize("supported,path", [(True, "append"), (False, "rebuild")])
def test_conditional_copy_flag_reaches_the_path_decision(world, supported, path):
    table_rows = {"t": existing_table(world)}
    parts = [world.put_part(world.folder("t", NEW), "/d.csv", 0)]
    plan = prepare(world, [item(world, "/d.csv", parts=parts)], table_rows, supported=supported)
    assert plan.tables[0]["path"] == path


def test_a_first_build_rebuilds_with_nothing_to_copy(world):
    parts = [world.put_part(world.folder("t", NEW), "/d.csv", 0, body=part_bytes(1))]
    plan = prepare(world, [item(world, "/d.csv", parts=parts)], {})
    assert plan.tables[0]["path"] == "rebuild" and plan.tables[0]["previousLocation"] is None
    assert world.s3.named("copy_object") == []


def test_the_file_index_keeps_previous_rows_and_adds_skipped_files(world):
    file_index = load_local("fileIndex")
    old = world.folder("file_index", OLD)
    file_index.write_file_index_part(world.s3, BUCKET, old, [{"relative_key": "/keep.csv"},
                                                             {"relative_key": "/d.csv"}], world.stamp, root=ROOT)
    skipped = {"status": "skipped", "reason": "emptyFile", "relativeFileKey": "/e.csv", "versionId": "v1",
               "fileIndexRow": {"relative_key": "/e.csv"}, "tables": []}
    parts = [world.put_part(world.folder("t", NEW), "/d.csv", 0)]
    plan = prepare(world, [item(world, "/d.csv", parts=parts), skipped],
                   {"file_index": {"location": old[len("a1/"):]}},
                   file_rows={"/d.csv": [{"state": "current"}]})
    rows = file_index.read_file_index_rows(world.s3, BUCKET, plan.file_index["location"])
    assert [r["relative_key"] for r in rows] == ["/d.csv", "/e.csv", "/keep.csv"]
    assert [r["version_id"] for r in rows if r["relative_key"] == "/d.csv"] == ["v9"]


def test_prepare_commit_never_calls_glue():
    import os
    from sysdata_catalog_harness import LAMBDA_DIR
    for name in ("catalogCommit.py", "compaction.py", "appendTables.py", "fileIndex.py", "commitLease.py"):
        text = open(os.path.join(LAMBDA_DIR, name), encoding="utf-8").read()
        assert '"glue"' not in text and "'glue'" not in text, name
