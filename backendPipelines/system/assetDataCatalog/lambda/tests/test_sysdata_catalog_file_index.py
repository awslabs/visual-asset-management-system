#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The file_index part (step 5; moto S3) and its parity with the infra column list."""

import io
import os
import re

import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_world import BUCKET, NEW, OLD, CommitWorld
from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield CommitWorld()


def row(key, **values):
    base = {"database_id": "db1", "asset_id": "a1", "relative_key": key, "version_id": "v1",
            "file_name": key.rsplit("/", 1)[-1], "extension": ".csv", "format": "csv", "size_bytes": 3,
            "last_modified": "2026-01-02T03:04:05.000Z", "content_identity": "sha256:00", "table_names": ["t"],
            "record_count": 1, "start_time_ns": None, "end_time_ns": None, "topics": None, "message_count": None,
            "schema_hash": "cd" * 32, "cataloged_at": "2026-01-02T03:04:05.000Z"}
    base.update(values)
    return base


def test_the_merge_drops_replaced_and_removed_keys_and_adds_new_rows():
    module = load_local("fileIndex")
    previous = [row("/a.csv"), row("/b.csv"), row("/c.csv"), row("/d.csv")]
    merged = module.merge_file_index_rows(previous, ["/b.csv"], ["/c.csv"], [row("/c.csv", version_id="v2"),
                                                                             row("/e.csv")])
    assert [(r["relative_key"], r["version_id"]) for r in merged] == [
        ("/a.csv", "v1"), ("/c.csv", "v2"), ("/d.csv", "v1"), ("/e.csv", "v1")]


def test_one_part_with_the_declared_columns(world):
    module = load_local("fileIndex")
    location = world.folder("file_index", NEW)
    record = module.write_file_index_part(world.s3, BUCKET, location, [row("/a.csv")], world.stamp, root="a1/")
    assert record["key"] == f"a1/.vams-catalog/tables/file_index/{NEW}/part-all-00000.parquet"
    body = world.raw.get_object(Bucket=BUCKET, Key=record["key"])["Body"].read()
    table = pq.read_table(io.BytesIO(body))
    assert table.schema.names == [name for name, _ in module.FILE_INDEX_COLUMNS]
    assert str(table.schema.field("last_modified").type) == "timestamp[ms]"
    assert str(table.schema.field("table_names").type).startswith("list<")
    assert table.to_pylist()[0]["relative_key"] == "/a.csv"
    assert world.s3.named("put_object")[0]["ACL"] == "bucket-owner-full-control"


def test_zero_rows_still_write_the_part(world):
    module = load_local("fileIndex")
    record = module.write_file_index_part(world.s3, BUCKET, world.folder("file_index", NEW), [], world.stamp, root="a1/")
    assert world.latest(world.folder("file_index", NEW)) == [record["key"]]


def test_read_back_and_missing_part(world):
    module = load_local("fileIndex")
    old = world.folder("file_index", OLD)
    module.write_file_index_part(world.s3, BUCKET, old, [row("/a.csv"), row("/b.csv")], world.stamp, root="a1/")
    assert [r["relative_key"] for r in module.read_file_index_rows(world.s3, BUCKET, old)] == ["/a.csv", "/b.csv"]
    assert module.read_file_index_rows(world.s3, BUCKET, world.folder("file_index", NEW)) == []
    assert module.read_file_index_rows(world.s3, BUCKET, None) == []


def test_an_oversized_previous_part_raises(world, monkeypatch):
    module = load_local("fileIndex")
    old = world.folder("file_index", OLD)
    module.write_file_index_part(world.s3, BUCKET, old, [row("/a.csv")], world.stamp, root="a1/")
    monkeypatch.setattr(module, "FILE_INDEX_READ_BYTES_LIMIT", 10)
    with pytest.raises(module.FileIndexTooLarge):
        module.read_file_index_rows(world.s3, BUCKET, old)


def test_file_index_columns_match_the_infra_list():
    text = open(os.path.join(REPO_ROOT, "infra", "lib", "nestedStacks", "addon", "assetDataCatalog",
                             "fileIndexColumns.ts"), encoding="utf-8").read()
    body = text.split("export const FILE_INDEX_COLUMNS")[1].split("];")[0]
    pairs = re.findall(r'\{\s*name:\s*"([^"]+)",\s*type:\s*"([^"]+)"\s*\}', body)
    assert pairs and ("relative_key", "string") in pairs and ("version_id", "string") in pairs
    assert tuple(pairs) == load_local("fileIndex").FILE_INDEX_COLUMNS


# ---------------------------------------------------------------------------------------------------------------
# Upgrade: a file_index written before the topic_stats column existed (the 18 columns of 2.8.0 before this change).
# ---------------------------------------------------------------------------------------------------------------

COLUMNS_BEFORE_TOPIC_STATS = (
    ("database_id", "string"), ("asset_id", "string"), ("relative_key", "string"), ("version_id", "string"),
    ("file_name", "string"), ("extension", "string"), ("format", "string"), ("size_bytes", "bigint"),
    ("last_modified", "timestamp"), ("content_identity", "string"), ("table_names", "array<string>"),
    ("record_count", "bigint"), ("start_time_ns", "bigint"), ("end_time_ns", "bigint"),
    ("topics", "array<string>"), ("message_count", "bigint"), ("schema_hash", "string"),
    ("cataloged_at", "timestamp"),
)


def write_old_part(world, module, location, rows):
    """A part as the previous release wrote it: the old column list only."""
    table = module.to_table(rows).drop_columns(["topic_stats"])
    assert table.schema.names == [name for name, _ in COLUMNS_BEFORE_TOPIC_STATS]
    sink = io.BytesIO()
    pq.write_table(table, sink)
    key = location + module.FILE_INDEX_PART
    world.raw.put_object(Bucket=BUCKET, Key=key, Body=sink.getvalue())
    return key


def test_topic_stats_is_appended_after_every_earlier_column():
    """Athena reads Parquet by name and a partition with fewer columns than its table reads the extras as null, so
    the new column must be last: the earlier list stays an exact prefix."""
    module = load_local("fileIndex")
    assert module.FILE_INDEX_COLUMNS[:len(COLUMNS_BEFORE_TOPIC_STATS)] == COLUMNS_BEFORE_TOPIC_STATS
    assert module.FILE_INDEX_COLUMNS[len(COLUMNS_BEFORE_TOPIC_STATS):] == (("topic_stats", "string"),)


def test_an_old_part_reads_with_a_null_topic_stats_and_is_not_refused(world):
    module = load_local("fileIndex")
    old = world.folder("file_index", OLD)
    write_old_part(world, module, old, [row("/a.mcap", format="mcap"), row("/b.csv")])
    table = module.read_file_index_table(world.s3, BUCKET, old)
    assert table.schema.names == [name for name, _ in module.FILE_INDEX_COLUMNS]
    assert table.column("topic_stats").to_pylist() == [None, None]
    assert [r["relative_key"] for r in module.read_file_index_rows(world.s3, BUCKET, old)] == ["/a.mcap", "/b.csv"]


def test_the_next_commit_rewrites_the_old_rows_with_the_new_column_and_keeps_them(world):
    module = load_local("fileIndex")
    old = world.folder("file_index", OLD)
    write_old_part(world, module, old, [row("/a.mcap", format="mcap"), row("/b.csv")])
    previous = module.read_file_index_table(world.s3, BUCKET, old)
    stats = '{"version":1,"truncated":false,"topics":[]}'
    merged = module.merge_file_index_table(previous, [], ["/a.mcap"], [row("/a.mcap", topic_stats=stats,
                                                                          version_id="v2")])
    assert merged.schema.names == [name for name, _ in module.FILE_INDEX_COLUMNS]
    by_key = {r["relative_key"]: r for r in merged.to_pylist()}
    assert by_key["/a.mcap"]["topic_stats"] == stats and by_key["/a.mcap"]["version_id"] == "v2"
    assert by_key["/b.csv"]["topic_stats"] is None and by_key["/b.csv"]["version_id"] == "v1"


def test_a_reader_by_column_name_gets_null_from_an_old_part_under_the_new_table_schema(world, tmp_path):
    """What Athena does for a partition written before the column: the table schema names it, the file lacks it."""
    import pyarrow.dataset as ds
    module = load_local("fileIndex")
    old = world.folder("file_index", OLD)
    key = write_old_part(world, module, old, [row("/a.mcap", format="mcap")])
    body = world.raw.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    new = module.write_file_index_part(world.s3, BUCKET, world.folder("file_index", NEW),
                                       [row("/c.mcap", format="mcap", topic_stats="{}")], world.stamp, root="a1/")
    new_body = world.raw.get_object(Bucket=BUCKET, Key=new["key"])["Body"].read()
    for name, data, expected in (("old", body, [None]), ("new", new_body, ["{}"])):
        path = tmp_path / (name + ".parquet")
        path.write_bytes(data)
        table = ds.dataset(str(path), format="parquet", schema=module.SCHEMA).to_table()
        assert table.column("topic_stats").to_pylist() == expected, name


def test_the_partition_input_lists_the_new_column_and_names_no_other_change():
    glue = load_local("glueRegistration")
    columns = glue._partition_input(["a" * 32, "b" * 32], "s3://bucket/a1/.vams-catalog/tables/file_index/x/")[
        "StorageDescriptor"]["Columns"]
    assert [c["Name"] for c in columns][-1] == "topic_stats"
    assert [(c["Name"], c["Type"]) for c in columns][:len(COLUMNS_BEFORE_TOPIC_STATS)] == list(
        COLUMNS_BEFORE_TOPIC_STATS)
