# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file's usage row follows the file through move, rename, copy, archive, unarchive and permanent delete
(#3103). Same asset layout as test_assetFiles_top_level_move_revert.py (asset `A` at `A/`, files `/x.txt` and
`/sub/x`); the usage row table is a moto table with the real row keys.

Rules: move or rename re-keys the row (counters and last fields unchanged, old row gone); a copy is a new file
that starts at zero and the source keeps its counters; archive flags the row and unarchive removes the flag;
a permanent delete (one file or a folder) removes the rows while the asset and database totals stay; a failing
metrics step never fails the file operation.
"""

import sys

import boto3
import pytest

from tests.handlers.assets.test_assetFiles_top_level_move_revert import (  # noqa: F401
    CLAIMS, af,
)

life = sys.modules["common.usageMetricsLifecycle"]
usage = sys.modules["common.usageMetrics"]

DB, ASSET = "db1", "A"
PK = f"A#{DB}#{ASSET}"
COUNTERS = {"dlCount": 7, "dlViewerCount": 2, "lastDlAt": "2026-12-26T00:00:00.000Z", "lastDlBy": "alice"}


@pytest.fixture
def table(af, monkeypatch):
    resource = boto3.resource("dynamodb", region_name="us-east-1")
    created = resource.create_table(
        TableName="usage-lifecycle", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                              {"AttributeName": "sk", "AttributeType": "S"}])
    monkeypatch.setattr(life, "metrics_table", lambda: created)
    created.put_item(Item={"pk": PK, "sk": "#A", "dlCount": 9})
    created.put_item(Item={"pk": f"D#{DB}", "sk": "#D", "dlCount": 9})
    for path in ("/x.txt", "/sub/x"):
        _put(created, path)
    return created


def _put(table, path, **extra):
    pk, sk = usage.file_key(DB, ASSET, path)
    table.put_item(Item={"pk": pk, "sk": sk, **COUNTERS, **extra})


def _get(table, path):
    pk, sk = usage.file_key(DB, ASSET, path)
    return table.get_item(Key={"pk": pk, "sk": sk}).get("Item")


def _totals_unchanged(table):
    return (table.get_item(Key={"pk": PK, "sk": "#A"})["Item"]["dlCount"] == 9
            and table.get_item(Key={"pk": f"D#{DB}", "sk": "#D"})["Item"]["dlCount"] == 9)


@pytest.mark.unit
class TestMoveAndRename:
    def test_a_move_carries_the_counters_to_the_new_path(self, af, table):
        af.move_file(DB, ASSET, "/x.txt", "/sub/y.txt", CLAIMS)
        moved = _get(table, "/sub/y.txt")
        assert {k: moved[k] for k in COUNTERS} == COUNTERS
        marker = _get(table, "/x.txt")
        assert marker["movedTo"] == "F#/sub/y.txt" and "dlCount" not in marker  # redirect marker, no counters
        assert _get(table, "/sub/x") is not None and _totals_unchanged(table)

    def test_a_rename_in_place_carries_the_counters(self, af, table):
        af.move_file(DB, ASSET, "/sub/x", "/sub/renamed", CLAIMS)
        assert _get(table, "/sub/renamed")["dlCount"] == 7
        assert _get(table, "/sub/x")["movedTo"] == "F#/sub/renamed"

    def test_a_moved_file_without_a_row_creates_none(self, af, table):
        table.delete_item(Key=dict(zip(("pk", "sk"), usage.file_key(DB, ASSET, "/x.txt"))))
        af.move_file(DB, ASSET, "/x.txt", "/z.txt", CLAIMS)
        assert _get(table, "/z.txt") is None

    def test_a_failing_metrics_step_does_not_fail_the_move(self, af, table, monkeypatch):
        def broken():
            raise RuntimeError("metrics table unavailable")
        monkeypatch.setattr(life, "metrics_table", broken)
        af.move_file(DB, ASSET, "/x.txt", "/z.txt", CLAIMS)
        live = [o["Key"] for o in af.test_client.list_objects_v2(Bucket="vams-guard").get("Contents", [])]
        assert "A/z.txt" in live and "A/x.txt" not in live
        # The row stays at the old path for the reconcile tool.
        assert _get(table, "/x.txt") is not None


@pytest.mark.unit
class TestCopy:
    def test_a_copy_starts_at_zero_and_the_source_keeps_its_counters(self, af, table):
        af.copy_file(DB, ASSET, "/x.txt", "/copy.txt", None, None, CLAIMS)
        assert _get(table, "/copy.txt") is None
        assert _get(table, "/x.txt")["dlCount"] == 7
        assert _totals_unchanged(table)


@pytest.mark.unit
class TestArchive:
    def test_archive_flags_the_row_and_unarchive_restores_it_unchanged(self, af, table):
        af.archive_file(DB, ASSET, "/x.txt", False, CLAIMS)
        row = _get(table, "/x.txt")
        assert row["archived"] is True and row["dlCount"] == 7
        af.unarchive_file(DB, ASSET, "/x.txt", CLAIMS)
        row = _get(table, "/x.txt")
        assert row["archived"] is False and {k: row[k] for k in COUNTERS} == COUNTERS

    def test_a_folder_archive_flags_every_file_row_under_it(self, af, table):
        _put(table, "/sub/other")
        af.archive_file(DB, ASSET, "/sub/", True, CLAIMS)
        assert _get(table, "/sub/x")["archived"] is True
        assert "archived" not in _get(table, "/x.txt")

    def test_a_failing_metrics_step_does_not_fail_the_archive(self, af, table, monkeypatch):
        monkeypatch.setattr(life, "metrics_table", lambda: (_ for _ in ()).throw(RuntimeError("down")))
        response = af.archive_file(DB, ASSET, "/x.txt", False, CLAIMS)
        assert response.success is True


@pytest.mark.unit
class TestFolderWideWithTheQueue:
    """A folder operation does the first rows in the request and queues the rest as a cursor message."""

    def _many(self, table, monkeypatch, count=250):
        for i in range(count):
            _put(table, f"/sub/many{i:04d}")
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
        monkeypatch.setattr(life, "INLINE_ROWS", 100)
        sent = []
        monkeypatch.setattr(life, "send_file_op", lambda *args: sent.append(args) or True)
        return sent

    def test_a_folder_archive_queues_the_rest_of_the_rows(self, af, table, monkeypatch):
        sent = self._many(table, monkeypatch)
        af.archive_file(DB, ASSET, "/sub/", True, CLAIMS)
        assert len(sent) == 1 and sent[0][0] == "archive" and sent[0][3] == "/sub/" and sent[0][5]
        op, db, asset, prefix, at, cursor = sent[0]
        life.apply_prefix_page(op, db, asset, prefix, at, cursor)  # what the aggregator does with it
        assert _get(table, "/sub/many0249")["archived"] is True and _get(table, "/sub/x")["archived"] is True
        assert "archived" not in _get(table, "/x.txt")

    def test_a_folder_delete_queues_the_rest_of_the_rows(self, af, table, monkeypatch):
        sent = self._many(table, monkeypatch)
        af.delete_file(DB, ASSET, "/sub/", True, True, CLAIMS)
        assert len(sent) == 1 and sent[0][0] == "delete"
        life.apply_prefix_page(*sent[0][:5], sent[0][5])
        assert _get(table, "/sub/many0249") is None and _get(table, "/sub/x") is None
        assert _get(table, "/x.txt") is not None and _totals_unchanged(table)

    def test_a_failed_queue_send_does_not_fail_the_folder_operation(self, af, table, monkeypatch):
        self._many(table, monkeypatch)
        monkeypatch.setattr(life, "send_file_op", lambda *args: False)
        assert af.archive_file(DB, ASSET, "/sub/", True, CLAIMS).success is True


@pytest.mark.unit
class TestPermanentDelete:
    def test_one_file_delete_removes_its_row_and_keeps_the_totals(self, af, table):
        af.delete_file(DB, ASSET, "/x.txt", False, True, CLAIMS)
        assert _get(table, "/x.txt") is None and _get(table, "/sub/x") is not None
        assert _totals_unchanged(table)

    def test_a_folder_delete_removes_the_rows_under_it(self, af, table):
        af.delete_file(DB, ASSET, "/sub/", True, True, CLAIMS)
        assert _get(table, "/sub/x") is None and _get(table, "/x.txt") is not None
        assert _totals_unchanged(table)

    def test_a_file_recreated_at_the_same_path_starts_at_zero(self, af, table):
        af.delete_file(DB, ASSET, "/x.txt", False, True, CLAIMS)
        af.s3_client.put_object(Bucket="vams-guard", Key="A/x.txt", Body=b"again")
        assert _get(table, "/x.txt") is None

    def test_a_failing_metrics_step_does_not_fail_the_delete(self, af, table, monkeypatch):
        monkeypatch.setattr(life, "metrics_table", lambda: (_ for _ in ()).throw(RuntimeError("down")))
        assert af.delete_file(DB, ASSET, "/x.txt", False, True, CLAIMS).success is True

    def test_a_delete_that_is_refused_keeps_the_row(self, af, table):
        with pytest.raises(af.VAMSGeneralErrorResponse):
            af.delete_file(DB, ASSET, "/x.txt", False, False, CLAIMS)  # no confirmation
        assert _get(table, "/x.txt") is not None
