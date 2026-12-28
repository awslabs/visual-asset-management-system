# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file's usage row follows the file: move re-keys it, archive flags it, permanent delete removes it (#3103).
Every step is best effort and never raises."""

import boto3
import pytest
from moto import mock_aws

from backend.tests import usageMetricsHarness

_MODULES = usageMetricsHarness.load()
life = _MODULES["common.usageMetricsLifecycle"]
metrics = _MODULES["common.usageMetrics"]

DB, ASSET = "db1", "asset1"
PK = f"A#{DB}#{ASSET}"
ROW = {"dlCount": 7, "dlViewerCount": 2, "lastDlAt": "2026-12-26T00:00:00.000Z", "lastDlBy": "alice"}


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        created = resource.create_table(
            TableName="usage", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}])
        monkeypatch.setattr(life, "metrics_table", lambda: created)
        yield created


def _put(table, path, **extra):
    pk, sk = metrics.file_key(DB, ASSET, path)
    table.put_item(Item={"pk": pk, "sk": sk, **ROW, **extra})


def _get(table, path):
    pk, sk = metrics.file_key(DB, ASSET, path)
    return table.get_item(Key={"pk": pk, "sk": sk}).get("Item")


@pytest.mark.unit
class TestMove:
    def test_the_row_moves_with_every_attribute_and_the_old_row_is_gone(self, table):
        _put(table, "/a.glb")
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/sub/b.glb")]) == 1
        moved = _get(table, "/sub/b.glb")
        assert {k: moved[k] for k in ROW} == ROW
        assert _get(table, "/a.glb") is None

    def test_asset_and_database_rows_are_not_touched(self, table):
        table.put_item(Item={"pk": PK, "sk": "#A", "dlCount": 7})
        table.put_item(Item={"pk": f"D#{DB}", "sk": "#D", "dlCount": 7})
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert table.get_item(Key={"pk": PK, "sk": "#A"})["Item"]["dlCount"] == 7
        assert table.get_item(Key={"pk": f"D#{DB}", "sk": "#D"})["Item"]["dlCount"] == 7

    def test_a_file_without_a_row_creates_none(self, table):
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")]) == 0
        assert table.scan()["Items"] == []

    def test_an_orphan_row_at_the_new_path_is_replaced(self, table):
        _put(table, "/a.glb")
        pk, sk = metrics.file_key(DB, ASSET, "/b.glb")
        table.put_item(Item={"pk": pk, "sk": sk, "dlCount": 99})
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert _get(table, "/b.glb")["dlCount"] == 7

    def test_a_long_path_row_moves_under_its_hash_key(self, table):
        long_old, long_new = "/" + "o" * 1100, "/" + "n" * 1100
        _put(table, long_old)
        assert life.rekey_file_rows(DB, ASSET, [(long_old, long_new)]) == 1
        assert _get(table, long_new)["dlCount"] == 7 and _get(table, long_old) is None

    def test_many_rows_move_in_one_call(self, table):
        for i in range(120):
            _put(table, f"/d/f{i}.bin", dlCount=i)
        moves = [(f"/d/f{i}.bin", f"/e/f{i}.bin") for i in range(120)]
        assert life.rekey_file_rows(DB, ASSET, moves) == 120
        assert [_get(table, f"/e/f{i}.bin")["dlCount"] for i in (0, 77, 119)] == [0, 77, 119]
        assert len(table.scan()["Items"]) == 120

    def test_a_failure_is_swallowed_and_the_next_file_is_still_tried(self, table, monkeypatch):
        _put(table, "/a.glb")
        _put(table, "/c.glb")
        real = table.put_item
        calls = []

        def flaky(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("throttled")
            return real(**kwargs)

        monkeypatch.setattr(table, "put_item", flaky)
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb"), ("/c.glb", "/d.glb")]) == 1
        assert _get(table, "/a.glb") is not None  # not deleted when its copy failed
        assert _get(table, "/d.glb") is not None

    def test_a_table_that_cannot_be_opened_is_swallowed(self, monkeypatch):
        def broken():
            raise RuntimeError("no table")
        monkeypatch.setattr(life, "metrics_table", broken)
        assert life.rekey_file_rows(DB, ASSET, [("/a", "/b")]) == 0
        assert life.delete_file_rows(DB, ASSET, ["/a"]) == 0
        assert life.set_archived(DB, ASSET, ["/a"], True) == 0


@pytest.mark.unit
class TestDelete:
    def test_the_rows_of_deleted_files_are_removed_and_totals_stay(self, table):
        table.put_item(Item={"pk": PK, "sk": "#A", "dlCount": 9})
        _put(table, "/a.glb")
        _put(table, "/keep.glb")
        life.delete_file_rows(DB, ASSET, ["/a.glb", "//a.glb", "/a.glb", "/folder/"])
        assert _get(table, "/a.glb") is None and _get(table, "/keep.glb") is not None
        assert table.get_item(Key={"pk": PK, "sk": "#A"})["Item"]["dlCount"] == 9

    def test_a_file_recreated_at_the_path_starts_at_zero(self, table):
        _put(table, "/a.glb")
        life.delete_file_rows(DB, ASSET, ["/a.glb"])
        assert _get(table, "/a.glb") is None

    def test_a_failure_is_swallowed(self, table, monkeypatch):
        monkeypatch.setattr(table, "batch_writer", lambda: (_ for _ in ()).throw(RuntimeError("x")))
        assert life.delete_file_rows(DB, ASSET, ["/a.glb"]) == 0


@pytest.mark.unit
class TestArchive:
    def test_archive_flags_the_row_and_unarchive_brings_it_back_unchanged(self, table):
        _put(table, "/a.glb")
        assert life.set_archived(DB, ASSET, ["/a.glb"], True) == 1
        assert _get(table, "/a.glb")["archived"] is True
        assert life.set_archived(DB, ASSET, ["/a.glb"], False) == 1
        row = _get(table, "/a.glb")
        assert "archived" not in row and {k: row[k] for k in ROW} == ROW

    def test_a_file_without_a_row_gets_none(self, table):
        assert life.set_archived(DB, ASSET, ["/a.glb"], True) == 0
        assert table.scan()["Items"] == []

    def test_the_flags_are_bounded(self, table, monkeypatch):
        monkeypatch.setattr(life, "MAX_ARCHIVE_FLAGS_PER_REQUEST", 3)
        for i in range(5):
            _put(table, f"/f{i}")
        assert life.set_archived(DB, ASSET, [f"/f{i}" for i in range(5)], True) == 3
