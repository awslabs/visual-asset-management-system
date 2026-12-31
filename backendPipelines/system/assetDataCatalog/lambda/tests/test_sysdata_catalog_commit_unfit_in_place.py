#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""An ``inPlace`` file overwritten by a version its table no longer reads (a CSV with another
header, a JSON Lines file without the declared keys, a Parquet file with another schema) leaves the older
version's ``FILE#`` row ``current``, and it stays so after that version is deleted. The run now supersedes that
row (design 4.2: a ``FILE#`` row is never left ``current`` for a version the table does not hold) and drops the
file's ``file_index`` row. Each test fails on the code before the fix."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import BUCKET, DATA, IMU, ROOT, SH, RunWorld

pytestmark = pytest.mark.unit


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def failed_check(world, key, reason):
    result = world.item(key, table=None, mode="inPlaceCheck", status="failed", reason=reason)
    result["fileRow"], result["fileIndexRow"] = None, None
    return result


@pytest.mark.parametrize("extension, reason", [(".csv", "inPlaceHeaderMismatch"), (".jsonl", "schemaIncompatible"),
                                               (".parquet", "schemaIncompatible")])
def test_an_unreadable_new_version_supersedes_the_older_versions_row(make, extension, reason):
    world = make(tables=(IMU, DATA))
    key = f"/data/a{extension}"
    world.current_row(key, version="v1", tables=("data",))
    failed_check(world, key, reason)
    assert world.commit()["commit"]["outcome"] == "committed"
    assert world.rows("FILE#") == []
    assert [r["relativeFileKey"] for r in world.rows("FAILED#")] == [key]


def test_a_readable_in_place_file_and_an_extract_failure_keep_the_older_row(make):
    world = make(tables=(IMU, DATA))
    world.current_row("/imu/a.csv", version="v1")
    world.item("/imu/a.csv", status="failed", reason="schemaIncompatible", version="v2")
    world.current_row("/data/b.csv", version="v1", tables=("data",))
    failed_check(world, "/data/b.csv", "extractTimeout")
    world.commit()
    assert {(r["relativeFileKey"], r["versionId"]) for r in world.rows("FILE#")} == {("/imu/a.csv", "v1"),
                                                                                    ("/data/b.csv", "v1")}


def test_an_unreadable_version_with_an_archived_older_row_changes_nothing_there(make):
    world = make(tables=(IMU, DATA))
    world.current_row("/data/a.csv", version="v1", state="archived", tables=("data",))
    failed_check(world, "/data/a.csv", "inPlaceHeaderMismatch")
    world.commit()
    assert [r["state"] for r in world.rows("FILE#")] == ["archived"]


def test_the_older_versions_file_index_row_is_dropped(make):
    world = make(tables=(IMU, DATA))
    relative = world.committed_file_index()
    index = world.module.fileIndex
    old = {"database_id": "db1", "asset_id": "a1", "relative_key": "/data/a.csv", "version_id": "v1",
           "file_name": "a.csv", "extension": ".csv", "format": "csv", "size_bytes": 8, "table_names": ["data"],
           "schema_hash": SH, "record_count": 1}
    index.write_file_index_part(world.raw, BUCKET, ROOT + relative, [old], world.stamp, root=ROOT)
    world.current_row("/data/a.csv", version="v1", tables=("data",))
    failed_check(world, "/data/a.csv", "inPlaceHeaderMismatch")
    world.commit()
    location = ROOT + world.row("TABLE#file_index")["location"]
    assert [r["relative_key"] for r in index.read_file_index_rows(world.raw, BUCKET, location)] == []


@pytest.mark.parametrize("location", ["a1/.vams-catalog/", "a1/.vams-catalog/tables/b2/"])
def test_the_commit_refuses_a_nested_asset_inside_the_catalog_folder_before_it_writes(make, location):
    world = make(tables=(IMU, DATA))
    world.current_row("/data/a.csv", version="v1", tables=("data",))
    result = world.commit(world.state(excludeLocations=[location]))
    assert result["outcome"]["error"] == "DataCatalogFolderConflict"
    assert result["outcome"]["cause"] == "Another asset is stored inside this asset's .vams-catalog/ folder."
    assert result["commit"]["outcome"] == "failed"


def test_the_commit_accepts_a_nested_asset_outside_the_catalog_folder(make):
    world = make(tables=(IMU, DATA))
    result = world.commit(world.state(excludeLocations=["a1/other/"]))
    assert result["commit"]["outcome"] == "committed"
