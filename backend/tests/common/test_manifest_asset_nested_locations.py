# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A step's manifest lists, per input asset root, the stored locations of other assets nested in it.

`fileAttribution.manifest_asset_nested_locations` reads them from the location index (live and archived rows,
any database) for each distinct root among the manifest's entries, and `build_manifest_envelope` writes them
as `assetNestedLocations` only when given. A pipeline that reads a file of the run's asset named by a run
setting (the Cosmos control video) refuses one those locations hold, and refuses every such file when the
answer is not known: `locations` is None when the index is not ready, cannot be read, or would list more
than MAX_MANIFEST_NESTED_LOCATIONS.
"""

import sys
import threading
import time

import pytest

from tests.common.fileAttributionFakes import AttributionAssetTable, asset_row

al = sys.modules['common.assetLocations']
fa = sys.modules['common.fileAttribution']
er = sys.modules['common.workflows.executionRecords']

BUCKET = "abkt"
OUTER = asset_row("db-a", "outer", "reg-1", "p/outer/", BUCKET)
SAME_DB = asset_row("db-a", "inner", "reg-1", "p/outer/inner/", BUCKET)
OTHER_DB = asset_row("db-b", "other", "reg-1", "p/outer/elsewhere/clip.mp4", BUCKET)
ARCHIVED = asset_row("db-c", "gone", "reg-1", "p/outer/gone/", BUCKET, archived=True)
SIBLING = asset_row("db-a", "sibling", "reg-1", "p/outer2/", BUCKET)
SHARED = asset_row("db-d", "shared", "reg-1", "p/outer/", BUCKET)
OTHER_BUCKET = asset_row("db-a", "far", "reg-2", "p/outer/inner/", "otherbkt")
ROWS = [OUTER, SAME_DB, OTHER_DB, ARCHIVED, SIBLING, SHARED, OTHER_BUCKET]


def _entry(root, bucket=BUCKET, key=None):
    return er.build_manifest_entry("/a.mp4", bucket, key or f"{root}a.mp4", asset_root_s3_key=root,
                                   database_id="db-a", asset_id="outer")


@pytest.fixture(autouse=True)
def _ready(monkeypatch):
    al.clear_nested_locations_cache()
    monkeypatch.setattr(fa, "index_ready", lambda name: True)
    yield
    al.clear_nested_locations_cache()


@pytest.mark.unit
class TestTheLocationsOfEachRoot:
    def test_nested_assets_of_any_database_live_or_archived_are_listed(self):
        records = fa.manifest_asset_nested_locations(AttributionAssetTable(ROWS), [_entry("p/outer/")])
        assert records == [{"bucket": BUCKET, "assetRootS3Key": "p/outer/", "locations": [
            "p/outer/elsewhere/clip.mp4", "p/outer/gone/", "p/outer/inner/"]}]

    def test_a_root_with_none_nested_has_no_record(self):
        assert fa.manifest_asset_nested_locations(AttributionAssetTable(ROWS), [_entry("p/outer2/")]) == []

    def test_each_distinct_root_is_read_once(self):
        table = AttributionAssetTable(ROWS)
        entries = [_entry("p/outer/"), _entry("p/outer/", key="p/outer/b.mp4"), _entry("/p/outer/inner/")]
        records = fa.manifest_asset_nested_locations(table, entries)
        assert [r["assetRootS3Key"] for r in records] == ["p/outer/"]
        assert len(table.reads) == 2

    def test_a_single_file_root(self):
        rows = [asset_row("db-a", "scan", "reg-1", "p/scan.mp4", BUCKET),
                asset_row("db-b", "in", "reg-1", "p/scan.mp4/inner/", BUCKET)]
        records = fa.manifest_asset_nested_locations(AttributionAssetTable(rows), [_entry("p/scan.mp4")])
        assert records[0]["locations"] == ["p/scan.mp4/inner/"]

    def test_entries_without_an_asset_root_name_none_and_read_nothing(self):
        table = AttributionAssetTable(ROWS)
        new_output = er.build_manifest_entry("/new.mp4", "runbkt", "out/files/new.mp4")
        assert fa.manifest_asset_nested_locations(table, [new_output, {}]) == []
        assert table.reads == []


@pytest.mark.unit
class TestAnUnknownAnswerIsNone:
    def test_before_the_index_is_ready(self, monkeypatch):
        monkeypatch.setattr(fa, "index_ready", lambda name: False)
        table = AttributionAssetTable(ROWS)
        assert fa.manifest_asset_nested_locations(table, [_entry("p/outer/"), _entry("p/outer2/")]) == [
            {"bucket": BUCKET, "assetRootS3Key": "p/outer/", "locations": None},
            {"bucket": BUCKET, "assetRootS3Key": "p/outer2/", "locations": None}]
        assert table.reads == []

    def test_a_read_that_fails(self):
        table = AttributionAssetTable(ROWS)
        table.meta.client.query.side_effect = RuntimeError("throttled")
        assert fa.manifest_asset_nested_locations(table, [_entry("p/outer/")])[0]["locations"] is None

    def test_more_than_the_manifest_lists(self, monkeypatch):
        monkeypatch.setattr(fa, "MAX_MANIFEST_NESTED_LOCATIONS", 2)
        rows = ROWS + [asset_row("db-a", "o2", "reg-1", "q/outer/x/", BUCKET),
                       asset_row("db-a", "q", "reg-1", "q/outer/", BUCKET)]
        records = fa.manifest_asset_nested_locations(AttributionAssetTable(rows),
                                                     [_entry("q/outer/"), _entry("p/outer/")])
        assert records == [{"bucket": BUCKET, "assetRootS3Key": "q/outer/", "locations": ["q/outer/x/"]},
                           {"bucket": BUCKET, "assetRootS3Key": "p/outer/", "locations": None}]


@pytest.mark.unit
class TestManyRoots:
    """A cross-asset run names up to MAX_INPUT_FILES_PER_EXECUTION asset roots, read inside the launch request."""

    def _table(self, count):
        rows = []
        for i in range(count):
            rows += [asset_row("db-a", f"r{i:02d}", "reg-1", f"m/r{i:02d}/", BUCKET),
                     asset_row("db-b", f"n{i:02d}", "reg-1", f"m/r{i:02d}/in/", BUCKET)]
        table = AttributionAssetTable(rows)
        index_query = table.meta.client.query.side_effect
        state = {"now": 0, "most": 0}
        lock = threading.Lock()

        def slow_query(**kwargs):
            with lock:
                state["now"] += 1
                state["most"] = max(state["most"], state["now"])
            time.sleep(0.02)
            try:
                return index_query(**kwargs)
            finally:
                with lock:
                    state["now"] -= 1
        table.meta.client.query.side_effect = slow_query
        return table, state

    @staticmethod
    def _roots_read(table):
        prefixes = [kwargs["ExpressionAttributeValues"][":p"] for _, _, kwargs in table.reads]
        return sorted({prefix.split("/")[1] for prefix in prefixes})

    def test_reads_run_in_parallel_within_the_pool_bound_and_keep_the_roots_order(self):
        table, state = self._table(20)
        roots = [f"m/r{i:02d}/" for i in range(20)]
        records = fa.manifest_asset_nested_locations(table, [_entry(root) for root in roots])
        assert len(records) == 20
        assert [r["assetRootS3Key"] for r in records] == roots
        assert [r["locations"] for r in records] == [[f"{root}in/"] for root in roots]
        assert 1 < state["most"] <= al.LOOKUP_POOL_SIZE

    def test_no_root_is_read_after_the_batch_that_passes_the_bound(self, monkeypatch):
        monkeypatch.setattr(fa, "MAX_MANIFEST_NESTED_LOCATIONS", 10)
        table, _ = self._table(30)
        roots = [f"m/r{i:02d}/" for i in range(30)]
        records = fa.manifest_asset_nested_locations(table, [_entry(root) for root in roots])
        assert len(records) == 30
        assert [r["assetRootS3Key"] for r in records] == roots
        assert [r["locations"] for r in records[:10]] == [[f"{root}in/"] for root in roots[:10]]
        assert all(r["locations"] is None for r in records[10:])
        # Root 11 passes the bound in the second batch; no later batch is read.
        batches_read = -(-11 // al.LOOKUP_POOL_SIZE)
        assert self._roots_read(table) == [f"r{i:02d}" for i in range(batches_read * al.LOOKUP_POOL_SIZE)]


@pytest.mark.unit
class TestTheEnvelope:
    def test_written_only_when_given(self):
        assert "assetNestedLocations" not in er.build_manifest_envelope([], "", {}, "", "")
        assert er.build_manifest_envelope([], "", {}, "", "", asset_nested_locations=[])[
            "assetNestedLocations"] == []
