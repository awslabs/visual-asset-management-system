#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A commit whose schema no longer declares a committed table (a re-inference that kept fewer tables, the table
limit, a folder that left the schema) removes that table's TABLE# row and its Glue table, and does not mark the run
failed. Without it the state could hold more TABLE# rows than the status route can answer (moto)."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import IMU, LOGS, RunWorld
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def _table_names(world):
    return sorted(row["recordKey"][len("TABLE#"):] for row in world.rows("TABLE#"))


def test_a_table_that_left_the_schema_loses_its_row_and_its_glue_table(make):
    world = make(tables=(IMU,))
    world.committed_file_index()
    world.committed_table("imu")
    # `logs` was committed by an earlier run but the schema of this run no longer declares it.
    world.tables = [IMU, LOGS]
    world.committed_table("logs", keys=("/logs/old.csv",))
    world.tables = [IMU]
    glue_logs = load_local("glueRegistration").glue_table_name(world.asset_key, "logs")
    assert glue_logs in world.glue.tables
    world.item("/imu/a.csv")
    result = world.commit()
    assert (result.get("outcome") or {}).get("error") is None
    assert _table_names(world) == ["file_index", "imu"]
    assert glue_logs not in world.glue.tables
    assert "failureReason" not in world.record()


def test_many_tables_that_left_the_schema_leave_at_most_the_declared_rows(make):
    world = make(tables=(IMU,))
    world.committed_file_index()
    world.committed_table("imu")
    stale = []
    for index in range(70):
        name = f"c{index:02d}"
        decl = dict(LOGS, name=name, location=f"{name}/", match=[f"{name}/*.csv"])
        world.tables = [IMU, decl]
        world.committed_table(name, keys=(f"/{name}/x.csv",), decl=decl)
        stale.append(name)
    world.tables = [IMU]
    assert len(world.rows("TABLE#")) == 72
    world.item("/imu/a.csv")
    world.commit()
    assert _table_names(world) == ["file_index", "imu"]


def test_a_run_without_a_planning_document_removes_no_row(make):
    module = make().module
    # The selection itself: nothing is removed when the document was not read (no declared set to compare).
    assert module.tables_left_schema({"imu": {}, "file_index": {}}, {"imu"}, set()) == []
    assert module.tables_left_schema({"imu": {}, "old": {}, "file_index": {}}, {"imu"}, set()) == ["old"]
    assert module.tables_left_schema({"old": {}}, set(), {"old"}) == []
