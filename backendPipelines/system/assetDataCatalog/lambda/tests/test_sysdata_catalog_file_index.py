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
