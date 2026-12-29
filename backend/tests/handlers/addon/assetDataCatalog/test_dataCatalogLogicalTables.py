# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The database schema route's logical tables (review Q1): bounds, budget and the merge rules, pure."""

import threading

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogLogicalTables as lt

pytestmark = pytest.mark.unit

COLS = [("relative_key", "string"), ("log_time_ns", "bigint"), ("ax", "double")]


def row(name, source="extract", columns_hash="h1", glue=None):
    return {"recordKey": f"TABLE#{name}", "glueTableName": glue or f"g_{name}_{columns_hash}", "source": source,
            "columnsHash": columns_hash}


def test_counts_holders_and_lists_extract_tables_only():
    rows = {"a1": [row("imu"), row("file_index")], "a2": [row("imu", source="inPlace")],
            "a3": [row("frames", "inPlace")]}
    out = lt.logical_tables(list(rows), read_table_rows=rows.get, read_glue_columns=lambda name: COLS)
    assert [(t.table, t.asset_count) for t in out.tables] == [("imu", 2)]
    assert not out.truncated


def test_the_budget_stops_reading_and_says_so():
    release = threading.Event()

    def slow(asset_id):
        if asset_id == "slow":
            release.wait(5)
        return [row("imu")]

    ticks = iter([0.0] + [0.0] * 3 + [10.0] * 100)
    out = lt.logical_tables(["a1", "slow", "a2"], read_table_rows=slow, read_glue_columns=lambda name: COLS,
                            clock=lambda: next(ticks), budget_seconds=1.0)
    release.set()
    assert out.truncated and all(t.count_truncated for t in out.tables)


def test_a_cut_id_list_marks_every_count_as_a_lower_bound():
    out = lt.logical_tables(["a1"], read_table_rows=lambda a: [row("imu")], read_glue_columns=lambda name: COLS,
                            ids_truncated=True)
    assert out.truncated and out.tables[0].count_truncated


def test_at_most_64_tables_and_32_layout_reads(monkeypatch):
    reads = []
    rows = {f"a{i}": [row(f"t{i:03d}", columns_hash=f"h{i}")] for i in range(70)}
    out = lt.logical_tables(list(rows), read_table_rows=rows.get,
                            read_glue_columns=lambda name: reads.append(name) or COLS)
    assert len(reads) == lt.MAX_LAYOUT_READS
    assert len(out.tables) == lt.MAX_LAYOUT_READS and out.truncated


def test_merge_keeps_struct_types_as_held_and_widens_numbers():
    layouts = [(3, [("pose", "struct<x:double>"), ("n", "int")]), (1, [("pose", "struct<x:double>"), ("n", "bigint")])]
    assert dict(lt._merge(layouts)) == {"pose": "struct<x:double>", "n": "bigint"}


def test_a_read_failure_propagates():
    def failing(asset_id):
        raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        lt.logical_tables(["a1"], read_table_rows=failing, read_glue_columns=lambda name: COLS)
