#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A table's recorded time span on its TABLE# row (``timeColumn``, ``timeFirstNs``, ``timeLastNs``), which a query
across assets uses to leave out assets outside a time range. The span must never be narrower than the rows: a file
without a span, a mix of columns or an append over a row without one leaves the span unknown (absent)."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import RunWorld
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def with_span(item, column="log_time_ns", low=10, high=20):
    item["tables"][0].update(timeColumn=column, timeMin=low, timeMax=high)
    return item


def span_of(world, name="imu"):
    row = world.row(f"TABLE#{name}") or {}
    if "timeColumn" not in row:
        return None
    return row["timeColumn"], int(row["timeFirstNs"]), int(row["timeLastNs"])


def test_the_span_covers_every_file_of_the_run(make):
    world = make()
    with_span(world.item("/imu/a.csv"), low=10, high=20)
    with_span(world.item("/imu/b.csv"), low=5, high=15)
    world.commit()
    assert span_of(world) == ("log_time_ns", 5, 20)


def test_a_file_without_a_span_makes_the_span_unknown(make):
    world = make()
    with_span(world.item("/imu/a.csv"))
    world.item("/imu/b.csv")
    world.commit()
    assert span_of(world) is None
    assert world.row("TABLE#imu") is not None


def test_two_time_columns_make_the_span_unknown(make):
    world = make()
    with_span(world.item("/imu/a.csv"), column="log_time_ns")
    with_span(world.item("/imu/b.csv"), column="publish_time_ns")
    world.commit()
    assert span_of(world) is None


@pytest.mark.parametrize("mutate", [
    lambda t: t.update(timeColumn="x; DROP", timeMin=1, timeMax=2),
    lambda t: t.update(timeColumn="log_time_ns", timeMin=3, timeMax=2),
    lambda t: t.update(timeColumn="log_time_ns", timeMin="1", timeMax=2),
    lambda t: t.update(timeColumn="log_time_ns", timeMin=True, timeMax=2),
    lambda t: t.update(timeColumn="log_time_ns", timeMin=1),
    lambda t: t.update(timeMin=1, timeMax=2),
    lambda t: t.update(timeColumn="log_time_ns", timeMin=2 ** 70, timeMax=2 ** 71),
])
def test_a_hostile_span_fails_the_item(make, mutate):
    world = make()
    item = world.item("/imu/a.csv")
    mutate(item["tables"][0])
    result = world.commit()
    assert result["commit"]["counts"]["failed"] == 1


def test_merge_rules(make):
    commit = load_local("tableTimeSpan")
    assert commit.merge_time_span(("c", 1, 5), ("c", 3, 9)) == ("c", 1, 9)
    assert commit.merge_time_span(("c", 1, 5), ("d", 3, 9)) is None
    assert commit.merge_time_span(None, ("c", 3, 9)) is None


def test_an_append_keeps_the_committed_span_when_no_row_was_added(make):
    commit = load_local("tableTimeSpan")
    committed = {"timeColumn": "log_time_ns", "timeFirstNs": 1, "timeLastNs": 9}
    assert commit.appended_span(committed, {}, "imu") == ("log_time_ns", 1, 9)
    assert commit.appended_span(committed, {"imu": ("log_time_ns", 20, 30)}, "imu") == ("log_time_ns", 1, 30)
    # a committed row without a span (an older catalog) cannot be widened safely
    assert commit.appended_span({}, {"imu": ("log_time_ns", 20, 30)}, "imu") is None
    assert commit.appended_span(committed, {"imu": None}, "imu") is None


def test_files_with_no_rows_do_not_void_the_span(make):
    commit = load_local("tableTimeSpan")
    kept = [{"tables": [{"table": "imu", "rows": 2, "parts": [], "timeColumn": "log_time_ns", "timeMin": 1,
                         "timeMax": 4}]},
            {"tables": [{"table": "imu", "rows": 0, "parts": []}]}]
    assert commit.spans_by_table(kept) == {"imu": ("log_time_ns", 1, 4)}


def test_the_extractor_reports_the_span_of_its_time_column():
    extract = load_local("catalogExtract")

    class Writer:
        time_column, time_min, time_max = "log_time_ns", 3, 7

    assert extract._time_span(Writer()) == {"timeColumn": "log_time_ns", "timeMin": 3, "timeMax": 7}
    Writer.time_min = None
    assert extract._time_span(Writer()) == {}
    Writer.time_column, Writer.time_min = None, 3
    assert extract._time_span(Writer()) == {}
