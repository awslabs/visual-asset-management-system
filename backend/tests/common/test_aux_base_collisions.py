# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Auxiliary base overlap across the buckets of one database (#2355): the predicate, the shared check, the
migration report that finds the pairs which already exist, and the copy of the predicate the report carries."""

import importlib.util
import json
import pathlib
import random
import sys
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from backend.backend.common import assetLocations as backend

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"

aux = sys.modules['common.auxBaseCollisions']
al = sys.modules['common.assetLocations']


def _load_report():
    spec = importlib.util.spec_from_file_location("aux_base_collisions_report_under_test",
                                                  UPGRADE_DIR / "aux_base_collisions_report.py")
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


REPORT = _load_report()


@pytest.mark.unit
class TestAuxBasesOverlap:
    @pytest.mark.parametrize("first, second, expected", [
        ("shared/x/", "shared/x/", True),             # equal
        ("shared/", "shared/x/", True),               # a folder holding a nested folder
        ("shared/x/", "shared/", True),
        ("a/", "a/b.glb", True),                      # a folder holding a single file
        ("a/b.glb", "a/", True),
        ("x.glb", "x.glb/", True),                    # a single file against a folder of its own name
        ("x.glb/", "x.glb", True),
        ("x.glb", "x.glb/inner/y.glb", True),         # a single file against a file inside its companion folder
        ("x/", "x.bak/", False),                      # a longer name is not a nested path
        ("a/x.glb", "a/y.glb", False),
        ("a/x.glb", "a/x.glb.previewFile.png", False),
        ("shared/x/", "other/x/", False),
        ("", "a/", True),                             # the bucket root holds everything
        ("/a/b/", "a/b", True),                       # a leading slash is the same location
        ("//a/", "a/", True),
        ("a//b/", "a//b/", True),                     # literal keys: the equal pair overlaps
        ("a//b/", "a/b/c/", False),                   # repeated slashes are not collapsed, the aux keys differ
        ("a//b/", "a/b/", False),
        ("a//", "a/b/", False),                       # a base keeps its stored trailing slashes
        ("a//", "a/", True),                          # the longer base starts with the shorter one
        ("a//", "a//", True),
        ("a//", "a", True),
        ("//", "a/", True),                           # only slashes is the bucket root
    ])
    def test_truth_table(self, first, second, expected):
        assert backend.aux_bases_overlap(first, second) is expected
        assert backend.aux_bases_overlap(second, first) is expected

    def test_every_overlap_is_a_pair_that_shares_a_key(self):
        """The location index answers `locations_share_key` and the check filters its rows with the overlap
        predicate, so no overlap may be a pair the index would not return."""
        rng = random.Random(2355)
        pieces = ["a", "b", "x", "/", ".", "glb", "x/", "a/", ".previewFile."]
        for _ in range(4000):
            first = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 6)))
            second = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 6)))
            # A key with `//` is compared as stored; the location index does not return it for the
            # single-slash form, and no API path stores one.
            if "//" in first or "//" in second:
                continue
            if backend.aux_bases_overlap(first, second) and backend.normalize_location(first).strip("/") \
                    and backend.normalize_location(second).strip("/"):
                assert backend.locations_share_key(first, second), (first, second)


@pytest.mark.unit
def test_the_migration_report_copy_of_the_predicate_equals_the_backend():
    rng = random.Random(2356)
    pieces = ["a", "b", "x", "/", "//", ".", "glb", "x/", " ", "é", ".previewFile."]
    values = ["", "/", "a", "a/", "/a/", "a//b", "x.glb", "x.glb/", None]
    values += ["".join(rng.choice(pieces) for _ in range(rng.randint(0, 6))) for _ in range(1500)]
    differing = [(a, b) for a in values[:200] for b in values if REPORT.aux_bases_overlap(a, b)
                 != backend.aux_bases_overlap(a, b)]
    assert not differing, differing[:5]
    assert [REPORT.aux_base(v) for v in values] == [
        ((backend.normalize_location(v) if backend.normalize_location(v).endswith("/")
          else backend.normalize_location(v) + "/") if backend.normalize_location(v) else "")
        for v in values]


def _entry(database_id="db1", location="shared/x/", asset_id="holder-1"):
    return al.LocationEntry(database_id=database_id, asset_id=asset_id, bucket_id="b2", location=location)


class _Wire:
    def __init__(self, monkeypatch, ready=True, by_bucket=None, buckets=("main", "bucket-two")):
        self.asset_table = MagicMock()
        self.buckets_table = MagicMock()
        self.buckets_table.scan.return_value = {"Items": [{"bucketName": n} for n in buckets]}
        self.find = MagicMock(side_effect=lambda table, bucket, key: list((by_bucket or {}).get(bucket, [])))
        monkeypatch.setattr(aux, "find_conflicts", self.find)
        monkeypatch.setattr(aux, "index_ready", MagicMock(return_value=ready))

    def check(self, location="shared/x/", database="db1", **kwargs):
        aux.assert_no_cross_bucket_aux_overlap(self.asset_table, self.buckets_table, "asset-table", database,
                                               "main", location, **kwargs)


@pytest.mark.unit
class TestSharedCheck:
    def test_a_same_database_overlap_in_another_bucket_is_refused_without_naming_the_holder(self, monkeypatch):
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry()]})
        with pytest.raises(aux.AssetLocationInUseError) as raised:
            wire.check()
        assert raised.value.reason == aux.SHARED_AUX_REASON
        assert raised.value.status_code == 400
        assert raised.value.user_message == aux.AUX_OVERLAP_MESSAGE
        for secret in ("holder-1", "bucket-two", "db1:"):
            assert secret not in raised.value.user_message
        assert "holder-1" in raised.value.owner  # for logs only

    def test_an_archived_holder_counts_for_a_create_and_not_for_an_unarchive(self, monkeypatch):
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry(database_id="db1#deleted")]})
        with pytest.raises(aux.AssetLocationInUseError):
            wire.check()
        wire.check(include_archived=False)

    def test_a_requested_location_with_repeated_slashes_is_looked_up_literally(self, monkeypatch):
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry(location="shared//x/")]})
        with pytest.raises(aux.AssetLocationInUseError):
            wire.check(location="shared//x/")
        assert wire.find.call_args.args[2] == "shared//x/"

    def test_a_pair_that_shares_a_key_but_has_apart_bases_passes(self, monkeypatch):
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry(location="a/x.previewFile")]})
        wire.check(location="a/x")

    def test_another_database_passes_and_the_own_bucket_is_not_read(self, monkeypatch):
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry(database_id="db2")], "main": [_entry()]})
        wire.check()
        assert [c.args[1] for c in wire.find.call_args_list] == ["bucket-two"]

    def test_nothing_is_read_before_the_index_is_ready_or_without_a_location(self, monkeypatch):
        wire = _Wire(monkeypatch, ready=False, by_bucket={"bucket-two": [_entry()]})
        wire.check()
        wire.find.assert_not_called()
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry()]})
        wire.check(location="")
        wire.find.assert_not_called()

    def test_a_location_the_index_cannot_answer_for_is_skipped_with_a_warning(self, monkeypatch):
        wire = _Wire(monkeypatch, by_bucket={"bucket-two": [_entry()]})
        wire.find.side_effect = al.LocationTooDeepError("too deep")
        wire.check()
        wire.find.side_effect = RuntimeError("page limit")
        wire.check()

    def test_an_unreadable_index_is_a_generic_error_that_writes_nothing(self, monkeypatch):
        wire = _Wire(monkeypatch)
        wire.find.side_effect = Exception("boom: table arn:aws:dynamodb:...")
        with pytest.raises(aux.VAMSGeneralErrorResponse) as raised:
            wire.check()
        assert "boom" not in str(raised.value)

    def test_the_registration_scan_is_paged(self, monkeypatch):
        wire = _Wire(monkeypatch)
        wire.buckets_table.scan.side_effect = [
            {"Items": [{"bucketName": "main"}, {"bucketName": "b1"}], "LastEvaluatedKey": {"k": 1}},
            {"Items": [{"bucketName": "b2"}, {"bucketName": "b1"}]}]
        assert aux.other_bucket_names(wire.buckets_table, "main") == ["b1", "b2"]


# ---------------------------------------------------------------- the migration report

def _s(value):
    return {"S": value}


def _bucket(bucket_id, name):
    return {"bucketId": _s(bucket_id), "bucketName": _s(name)}


def _asset(database_id, asset_id, bucket_id, location):
    return {"databaseId": _s(database_id), "assetId": _s(asset_id), "bucketId": _s(bucket_id),
            "assetLocation": {"M": {"Key": _s(location)}}}


class FakeDynamo:
    """A Scan over fixed tables, in pages of `page` items, that records every scan."""

    def __init__(self, tables, page=2):
        self.tables, self.page, self.scans = tables, page, []

    def scan(self, TableName, ProjectionExpression=None, ExclusiveStartKey=None, **_):
        self.scans.append((TableName, ProjectionExpression, ExclusiveStartKey))
        start = int((ExclusiveStartKey or {}).get("i", 0))
        rows = self.tables[TableName]
        response = {"Items": rows[start:start + self.page]}
        if start + self.page < len(rows):
            response["LastEvaluatedKey"] = {"i": start + self.page}
        return response


TABLES = {"buckets": "B", "assets": "A"}
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def _run(tmp_path, assets, **kwargs):
    dynamo = FakeDynamo({"B": [_bucket("id-a", "main"), _bucket("id-b", "other")], "A": assets})
    result = REPORT.run_report(dynamo, TABLES, str(tmp_path), log=lambda _m: None, now=NOW, **kwargs)
    lines = [json.loads(line) for line in pathlib.Path(result["report"]).read_text().splitlines()]
    return result, lines, dynamo


@pytest.mark.unit
class TestAuxBaseCollisionsReport:
    def test_it_reports_the_seeded_pair_and_nothing_else(self, tmp_path):
        assets = [
            _asset("db1", "a1", "id-a", "shared/x/"),
            _asset("db1", "a2", "id-b", "shared/x/"),            # the pair
            _asset("db1", "a3", "id-a", "solo/one/"),
            _asset("db2", "c1", "id-a", "shared/x/"),            # another database: its own aux keys
            _asset("db2", "c2", "id-a", "shared/y/"),
            _asset("db3", "d1", "id-a", "z/"),
            _asset("db3", "d2", "id-a", "z/inner/"),             # nested but one bucket: the ownership check's job
        ]
        result, lines, _ = _run(tmp_path, assets)
        assert result["counts"] == {"auxBaseCollision": 1} and result["errors"] == 0
        assert REPORT.exit_status(result) == 0
        assert len(lines) == 1 and lines[0]["kind"] == "auxBaseCollision" and lines[0]["databaseId"] == "db1"
        assert {lines[0]["first"]["assetId"], lines[0]["second"]["assetId"]} == {"a1", "a2"}
        assert {lines[0]["first"]["bucketName"], lines[0]["second"]["bucketName"]} == {"main", "other"}

    def test_a_clean_deployment_reports_nothing(self, tmp_path):
        assets = [_asset("db1", "a1", "id-a", "one/"), _asset("db1", "a2", "id-b", "two/"),
                  _asset("db1", "a3", "id-b", "two.bak/")]
        result, lines, dynamo = _run(tmp_path, assets)
        assert result["counts"] == {"auxBaseCollision": 0} and lines == []
        # no database spans a bucket pair with overlap; the second asset scan still ran only because db1 spans two
        assert sum(1 for t, p, _ in dynamo.scans if t == "A" and "assetLocation" in p) >= 1

    def test_a_location_ending_in_repeated_slashes_is_compared_as_stored(self, tmp_path):
        assets = [_asset("db1", "a1", "id-a", "a//"), _asset("db1", "a2", "id-b", "a/b/")]
        result, lines, _ = _run(tmp_path, assets)
        assert result["counts"]["auxBaseCollision"] == 0

    def test_a_stored_location_with_repeated_slashes_is_compared_literally(self, tmp_path):
        assets = [_asset("db1", "a1", "id-a", "a//b/"), _asset("db1", "a2", "id-b", "a/b/c/")]
        result, lines, _ = _run(tmp_path, assets)
        assert result["counts"]["auxBaseCollision"] == 0
        assets = [_asset("db1", "a1", "id-a", "a//b/"), _asset("db1", "a2", "id-b", "a//b/")]
        result, lines, _ = _run(tmp_path, assets)
        assert result["counts"]["auxBaseCollision"] == 1

    def test_nested_file_and_folder_and_archived_pairs_are_found(self, tmp_path):
        assets = [
            _asset("db1", "folder", "id-a", "shared/"),
            _asset("db1", "nested", "id-b", "shared/x/"),
            _asset("db1", "file", "id-a", "obj.glb"),
            _asset("db1", "companion", "id-b", "obj.glb/"),
            _asset("db1#deleted", "gone", "id-b", "shared/y.glb"),
        ]
        result, lines, _ = _run(tmp_path, assets)
        pairs = {frozenset((l["first"]["assetId"], l["second"]["assetId"])) for l in lines}
        assert pairs == {frozenset(("folder", "nested")), frozenset(("file", "companion")),
                         frozenset(("folder", "gone"))}
        gone = [l for l in lines if "gone" in (l["first"]["assetId"], l["second"]["assetId"])][0]
        side = gone["first"] if gone["first"]["assetId"] == "gone" else gone["second"]
        assert side["archived"] is True and side["bucketName"] == "other"

    def test_the_scans_are_paged_and_a_repeat_gives_the_same_report(self, tmp_path):
        assets = [_asset("db1", f"a{i}", "id-a", f"p{i}/") for i in range(9)] + [
            _asset("db1", "b1", "id-b", "p4/"), _asset("db1", "b2", "id-b", "p8/z/")]
        first, first_lines, dynamo = _run(tmp_path, assets)
        assert [t for t, _, token in dynamo.scans if t == "A" and token], "the asset scan did not continue past page 1"
        second, second_lines, _ = _run(tmp_path, assets)
        assert first["counts"] == second["counts"] == {"auxBaseCollision": 2}
        assert first_lines == second_lines

    def test_it_reads_only(self, tmp_path):
        class ReadOnly(FakeDynamo):
            def __getattr__(self, name):  # any write call fails the test
                raise AssertionError(f"the report called {name}")
        dynamo = ReadOnly({"B": [_bucket("id-a", "main"), _bucket("id-b", "other")],
                           "A": [_asset("db1", "a1", "id-a", "s/"), _asset("db1", "a2", "id-b", "s/")]})
        result = REPORT.run_report(dynamo, TABLES, str(tmp_path), log=lambda _m: None, now=NOW)
        assert result["counts"]["auxBaseCollision"] == 1

    def test_a_cut_report_is_an_error(self, tmp_path):
        assets = [_asset("db1", f"a{i}", "id-a", "s/") for i in range(3)] + [
            _asset("db1", f"b{i}", "id-b", "s/") for i in range(3)]
        result, lines, _ = _run(tmp_path, assets, max_pairs=4)
        assert result["counts"]["auxBaseCollision"] == 4 and result["errors"] == 1
        assert REPORT.exit_status(result) == 1
        assert lines[-1]["kind"] == "error"

    def test_a_database_with_many_assets_is_walked_in_near_linear_time(self):
        rows = [(f"d{i // 3}/p{i}/", f"d{i // 3}/p{i}/", "main" if i % 2 else "other", f"a{i}", False)
                for i in range(30000)]
        # no row is a prefix of another: no pair, and the stack never grows
        assert list(REPORT.colliding_pairs(rows)) == []
