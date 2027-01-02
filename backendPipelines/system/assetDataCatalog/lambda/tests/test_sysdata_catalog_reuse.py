#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Reuse items: rows copied from a catalogued source version without decoding, and the fallback (moto)."""

from unittest import mock

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_extract_world import ExtractWorld, document, table
from sysdata_catalog_fixtures import csv_bytes

pytestmark = pytest.mark.unit

DOC = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def _source(world):
    """Extract /data/src.csv into an older run folder, as a previous commit would have."""
    version = world.put("/data/src.csv", csv_bytes(["id"], [["7"], ["8"]]))
    run = world.run()
    run["runKey"] = "o" * 12
    context = {"databaseId": "db1", "assetId": "a1", "schemaHash": "cd" * 32}
    workdir = world.tmp / "src"
    workdir.mkdir()
    world.extract.extract_item(world.s3, world.item("/data/src.csv", version, tables=["runs"]), run, world.stamp,
                               str(workdir), world.extract.LAMBDA_LIMITS, document=DOC, context=context)
    return version, "a1/.vams-catalog/tables/runs/" + "o" * 12 + "/"


def _reuse_item(world, source_version, folder):
    copy_version = world.put("/data/copy.csv", csv_bytes(["id"], [["7"], ["8"]]))
    return world.item("/data/copy.csv", copy_version, mode="reuse", tables=["runs"],
                      reuseFrom={"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/data/src.csv",
                                 "versionId": source_version, "locations": {"runs": folder}}), copy_version


def test_reuse_rewrites_the_identity_columns_without_decoding(world):
    source_version, folder = _source(world)
    item, copy_version = _reuse_item(world, source_version, folder)
    world.s3.calls.clear()
    with mock.patch.object(world.extract, "_read_csv", side_effect=AssertionError("decoded")):
        result = world.extract_one(item, DOC)
    assert result["status"] == "ok"
    rows = world.read_part(world.part_keys("runs")[0]).read().to_pylist()
    assert [r["id"] for r in rows] == [7, 8]
    assert {(r["relative_key"], r["version_id"]) for r in rows} == {("/data/copy.csv", copy_version)}
    assert not any(c.get("Key") == "a1/data/copy.csv" for c in world.s3.named("get_object"))


@pytest.mark.parametrize("code", ["NoSuchKey", "NoSuchVersion"])
def test_a_source_part_gone_after_planning_falls_back_to_extraction(world, code):
    source_version, folder = _source(world)
    item, copy_version = _reuse_item(world, source_version, folder)
    real_get = world.s3.client.get_object

    def get(**kwargs):
        if kwargs["Key"].startswith(folder):
            raise ClientError({"Error": {"Code": code, "Message": "x"}}, "GetObject")
        return real_get(**kwargs)
    world.s3.client.get_object = get
    result = world.extract_one(item, DOC)
    assert result["status"] == "ok"
    gets = [c for c in world.s3.named("get_object") if c["Key"] == "a1/data/copy.csv"]
    assert gets and gets[0]["VersionId"] == copy_version
    rows = world.read_part(world.part_keys("runs")[0]).read().to_pylist()
    assert [r["id"] for r in rows] == [7, 8]
