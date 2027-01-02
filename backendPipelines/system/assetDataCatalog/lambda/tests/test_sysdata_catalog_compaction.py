#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Per-source-file compaction (step 4; moto S3 with versioning)."""

import io

import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_world import BUCKET, NEW, CommitWorld, part_bytes
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield CommitWorld()


def compact(world, folder, written, below=10 ** 6, part_max=10 ** 8):
    return load_local("compaction").compact_source_parts(world.s3, BUCKET, folder, written, world.stamp,
                                                         below=below, part_max=part_max, root="a1/")


def test_small_parts_of_one_source_merge_into_the_next_free_index(world):
    folder = world.folder("t", NEW)
    parts = [world.put_part(folder, "/a.csv", n, body=part_bytes(2, n)) for n in range(3)]
    out = compact(world, folder, parts)
    merged_key = folder + f"part-{world.sk('/a.csv')}-00003.parquet"
    assert [r["key"] for r in out] == [merged_key]
    rows = pq.read_table(io.BytesIO(world.raw.get_object(Bucket=BUCKET, Key=merged_key)["Body"].read()))
    assert rows.num_rows == 6
    assert world.latest(folder) == [merged_key]
    deletes = world.s3.named("delete_object")
    assert {(d["Key"], d["VersionId"]) for d in deletes} == {(p["key"], p["versionId"]) for p in parts}
    assert world.versions(folder)[1] == []  # no delete marker
    head = world.raw.head_object(Bucket=BUCKET, Key=merged_key)
    assert head["Metadata"] == world.stamp


def test_two_sources_are_never_merged_and_large_parts_stay(world):
    folder = world.folder("t", NEW)
    a = [world.put_part(folder, "/a.csv", n) for n in range(2)]
    b = [world.put_part(folder, "/b.csv", 0)]
    out = compact(world, folder, a + b, below=10 ** 6)
    names = sorted(r["key"].rsplit("/", 1)[-1] for r in out)
    assert names == sorted([f"part-{world.sk('/a.csv')}-00002.parquet", f"part-{world.sk('/b.csv')}-00000.parquet"])
    big = [world.put_part(world.folder("u", NEW), "/c.csv", n) for n in range(2)]
    assert compact(world, world.folder("u", NEW), big, below=1) == big


def test_merges_stay_within_the_part_bound(world):
    folder = world.folder("t", NEW)
    parts = [world.put_part(folder, "/a.csv", n) for n in range(4)]
    out = compact(world, folder, parts, part_max=parts[0]["bytes"] * 2)
    assert len(out) == 2


def test_a_repeat_finds_the_merged_part(world):
    folder = world.folder("t", NEW)
    parts = [world.put_part(folder, "/a.csv", n) for n in range(2)]
    first = compact(world, folder, parts)
    again = compact(world, folder, parts)
    assert [r["key"] for r in again] == [r["key"] for r in first]
    assert again[0]["versionId"] == first[0]["versionId"]


def test_records_outside_the_folder_pass_through(world):
    folder = world.folder("t", NEW)
    other = {"key": "a1/.vams-catalog/tables/x/y/part-0123456789ab-00000.parquet", "versionId": "v", "bytes": 1,
             "unchangedCopy": False}
    assert compact(world, folder, [other]) == [other]


def test_the_compaction_bounds_are_the_spec_values():
    module = load_local("compaction")
    assert module.COMPACT_BELOW_BYTES == 16777216 and module.COPY_CONCURRENCY == 32
    assert load_local("catalogExtract").PART_MAX_BYTES == 134217728


def test_a_repeat_after_the_staging_folder_was_deleted_names_the_merged_part(world):
    folder = world.folder("t", NEW)
    parts = [world.put_part(folder, "/a.csv", n) for n in range(2)]
    first = compact(world, folder, parts)
    world.raw.delete_object(Bucket=BUCKET, Key=first[0]["key"], VersionId=first[0]["versionId"])
    again = compact(world, folder, parts)
    assert [r["key"] for r in again] == [first[0]["key"]] and again[0]["versionId"] == ""
