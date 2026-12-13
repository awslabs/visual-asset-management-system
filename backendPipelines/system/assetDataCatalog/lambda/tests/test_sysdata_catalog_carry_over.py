#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Rebuild carry-over (step 2) and the purge of unwritten versions (step 3); moto S3 with versioning and moto
DynamoDB."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_world import BUCKET, NEW, OLD, CommitWorld
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield CommitWorld()


def test_only_parts_with_a_current_row_are_carried(world):
    old = world.folder("t", OLD)
    for key in ("/a.csv", "/b.csv", "/c.csv", "/d.csv"):
        world.put_part(old, key)
    world.current_row("/a.csv")
    world.current_row("/b.csv")
    world.current_row("/c.csv", state="failed")  # not current: never carried
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "REPROCESS#" + "0" * 40})
    commit = load_local("catalogCommit")
    current = commit.current_source_keys(world.states, "db1", "a1")
    assert current == {world.sk("/a.csv"), world.sk("/b.csv")}
    queries = []
    real = world.states.query

    def spy(**kwargs):
        queries.append(kwargs)
        return real(**kwargs)
    world.states.query = spy
    commit.current_source_keys(world.states, "db1", "a1")
    assert queries and all(q["ConsistentRead"] is True for q in queries)
    # /b.csv is written by this run, so it is not carried either.
    keep = current - {world.sk("/b.csv")}
    records = load_local("compaction").rebuild_table(world.s3, BUCKET, old, world.folder("t", NEW), keep,
                                                     world.stamp, max_workers=1)
    assert [r["key"].rsplit("/", 1)[-1] for r in records] == [f"part-{world.sk('/a.csv')}-00000.parquet"]
    assert world.latest(world.folder("t", NEW)) == [records[0]["key"]]
    copy = world.s3.named("copy_object")[0]
    assert copy["MetadataDirective"] == "REPLACE" and copy["ACL"] == "bucket-owner-full-control"
    assert copy["Metadata"] == world.stamp and copy["CopySource"]["VersionId"]
    listed = world.raw.head_object(Bucket=BUCKET, Key=old + f"part-{world.sk('/a.csv')}-00000.parquet")
    assert records[0]["unchangedCopy"] is True and records[0]["bytes"] == listed["ContentLength"]


def test_step3_deletes_unwritten_versions(world):
    new = world.folder("t", NEW)
    earlier = world.put_part(new, "/a.csv")
    mine = world.put_part(new, "/a.csv")          # the same key again: the earlier version is not written
    foreign = world.put_part(new, "/zz.csv")     # a foreign object written into the unregistered folder
    other = world.put_part(new, "/b.csv")
    world.raw.delete_object(Bucket=BUCKET, Key=other["key"])  # a delete marker
    deleted = load_local("compaction").purge_unwritten_versions(world.s3, BUCKET, new, [mine])
    assert deleted == 4
    versions, markers = world.versions(new)
    assert [(v["Key"], v["VersionId"]) for v in versions] == [(mine["key"], mine["versionId"])]
    assert markers == []
    deletes = world.s3.named("delete_object")
    assert all(d.get("VersionId") for d in deletes)
    assert {(d["Key"], d["VersionId"]) for d in deletes} >= {(earlier["key"], earlier["versionId"]),
                                                             (foreign["key"], foreign["versionId"])}


def test_part_names_parse_only_the_catalog_form():
    module = load_local("compaction")
    assert module.part_source_key("x/part-0123456789ab-00007.parquet") == "0123456789ab"
    assert module.part_number("x/part-0123456789ab-00007.parquet") == 7
    assert module.part_source_key("x/part-all-00000.parquet") == "all"
    for bad in ("x/part-XYZ-00000.parquet", "x/notes.txt", "x/part-0123456789ab-0.parquet"):
        assert module.part_source_key(bad) is None
