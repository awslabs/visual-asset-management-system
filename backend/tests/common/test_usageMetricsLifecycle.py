# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file's usage row follows the file: move re-keys it, archive flags it, permanent delete removes it (#3103).
Every step is best effort and never raises."""

import json
import time
import types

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
        marker = _get(table, "/a.glb")
        assert marker["movedTo"] == "F#/sub/b.glb" and not any(k in marker for k in ROW)
        assert marker["expiresAt"] > time.time() and marker["movedAt"]

    def test_asset_and_database_rows_are_not_touched(self, table):
        table.put_item(Item={"pk": PK, "sk": "#A", "dlCount": 7})
        table.put_item(Item={"pk": f"D#{DB}", "sk": "#D", "dlCount": 7})
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert table.get_item(Key={"pk": PK, "sk": "#A"})["Item"]["dlCount"] == 7
        assert table.get_item(Key={"pk": f"D#{DB}", "sk": "#D"})["Item"]["dlCount"] == 7

    def test_a_file_without_a_row_leaves_a_marker_only(self, table):
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")]) == 0
        assert [i["sk"] for i in table.scan()["Items"]] == ["F#/a.glb"]
        assert _get(table, "/a.glb")["movedTo"] == "F#/b.glb" and _get(table, "/b.glb") is None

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
        assert _get(table, long_new)["dlCount"] == 7
        assert _get(table, long_old)["movedTo"] == metrics.file_key(DB, ASSET, long_new)[1]

    def test_many_rows_move_in_one_call(self, table):
        for i in range(120):
            _put(table, f"/d/f{i}.bin", dlCount=i)
        moves = [(f"/d/f{i}.bin", f"/e/f{i}.bin") for i in range(120)]
        assert life.rekey_file_rows(DB, ASSET, moves) == 120
        assert [_get(table, f"/e/f{i}.bin")["dlCount"] for i in (0, 77, 119)] == [0, 77, 119]
        assert len(table.scan()["Items"]) == 240  # the rows and their markers

    def test_a_failure_is_swallowed_and_the_next_file_is_still_tried(self, table, monkeypatch):
        _put(table, "/a.glb")
        _put(table, "/c.glb")
        real = life._move_row_once
        calls = []

        def flaky(*args):
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("throttled")
            return real(*args)

        monkeypatch.setattr(life, "_move_row_once", flaky)
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb"), ("/c.glb", "/d.glb")]) == 1
        assert "dlCount" in _get(table, "/a.glb")  # still the full row when its copy failed
        assert _get(table, "/d.glb") is not None

    def test_a_table_that_cannot_be_opened_is_swallowed(self, monkeypatch):
        def broken():
            raise RuntimeError("no table")
        monkeypatch.setattr(life, "metrics_table", broken)
        assert life.rekey_file_rows(DB, ASSET, [("/a", "/b")]) == 0
        assert life.delete_file_rows(DB, ASSET, ["/a"]) == 0
        assert life.set_archived(DB, ASSET, ["/a"], True) == 0


@pytest.mark.unit
class TestMoveIsATransaction:
    def test_a_counter_event_between_the_read_and_the_write_is_not_lost(self, table, monkeypatch):
        _put(table, "/a.glb")
        real = life._move_row_once
        state = {"first": True}

        def racing(tbl, old_key, new_key):
            if state["first"]:
                state["first"] = False
                original_get = tbl.get_item

                def get_then_bump(**kwargs):
                    result = original_get(**kwargs)
                    monkeypatch.setattr(tbl, "get_item", original_get)  # bump once only
                    tbl.update_item(Key=old_key, UpdateExpression="ADD dlCount :one",
                                    ExpressionAttributeValues={":one": 1})
                    return result
                monkeypatch.setattr(tbl, "get_item", get_then_bump)
            return real(tbl, old_key, new_key)

        monkeypatch.setattr(life, "_move_row_once", racing)
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")]) == 1
        assert _get(table, "/b.glb")["dlCount"] == 8  # the bump made after the first read is kept
        assert _get(table, "/a.glb")["movedTo"] == "F#/b.glb" and "dlCount" not in _get(table, "/a.glb")

    def test_a_row_that_keeps_changing_is_left_in_place_not_half_moved(self, table, monkeypatch):
        _put(table, "/a.glb")
        monkeypatch.setattr(life, "MOVE_ATTEMPTS", 2)
        original_get = table.get_item

        def always_stale(**kwargs):
            result = original_get(**kwargs)
            table.update_item(Key=kwargs["Key"], UpdateExpression="ADD dlCount :one",
                              ExpressionAttributeValues={":one": 1})
            return result

        monkeypatch.setattr(table, "get_item", always_stale)
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")]) == 0
        assert _get(table, "/b.glb") is None and _get(table, "/a.glb") is not None


@pytest.mark.unit
class TestRevive:
    AT_OLD, AT_NEW = "2026-12-28T10:00:00.000Z", "2026-12-28T11:00:00.000Z"

    def _archived(self, table, path="/a.glb", at=AT_OLD):
        _put(table, path)
        life.set_archived(DB, ASSET, [path], True)
        pk, sk = metrics.file_key(DB, ASSET, path)
        table.update_item(Key={"pk": pk, "sk": sk}, UpdateExpression="SET archAt = :t",
                          ExpressionAttributeValues={":t": at})

    def test_a_file_written_again_shows_again_with_its_counters(self, table):
        self._archived(table)
        assert life.apply_revive(DB, ASSET, "/a.glb", self.AT_NEW) is True
        row = _get(table, "/a.glb")
        assert row["archived"] is False and {k: row[k] for k in ROW} == ROW

    def test_a_file_in_an_archived_folder_shows_again_and_its_neighbours_stay_flagged(self, table):
        self._archived(table, "/dir/a.glb")
        self._archived(table, "/dir/b.glb")
        life.apply_revive(DB, ASSET, "/dir/a.glb", self.AT_NEW)
        assert _get(table, "/dir/a.glb")["archived"] is False and _get(table, "/dir/b.glb")["archived"] is True

    def test_a_late_message_does_not_undo_a_newer_archive(self, table):
        self._archived(table, at=self.AT_NEW)
        assert life.apply_revive(DB, ASSET, "/a.glb", self.AT_OLD) is False
        assert _get(table, "/a.glb")["archived"] is True

    def test_a_row_that_was_never_archived_is_not_written(self, table):
        _put(table, "/a.glb")
        assert life.apply_revive(DB, ASSET, "/a.glb", self.AT_NEW) is False
        assert "archAt" not in _get(table, "/a.glb")

    def test_no_row_gets_none(self, table):
        assert life.apply_revive(DB, ASSET, "/nothing", self.AT_NEW) is False
        assert table.scan()["Items"] == []

    def test_the_sync_hook_queues_one_message_and_is_a_noop_with_the_switch_off(self, monkeypatch):
        sent = []
        monkeypatch.setattr(life, "send_file_op", lambda *args: sent.append(args) or True)
        monkeypatch.delenv("USAGE_METRICS_ENABLED", raising=False)
        assert life.revive_file_row(DB, ASSET, "a.glb", self.AT_NEW) is False and sent == []
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
        assert life.revive_file_row(DB, ASSET, "a.glb", self.AT_NEW) is True
        assert sent == [("revive", DB, ASSET, "/a.glb", self.AT_NEW, None)]
        assert life.revive_file_row(DB, ASSET, "folder/", self.AT_NEW) is False

    def test_the_message_shape_is_validated(self):
        ok = life.file_op_body("revive", DB, ASSET, "/a.glb", self.AT_NEW, None)
        assert _MODULES["models.usageMetrics"].UsageMetricFileOpMessage.parse_obj(json.loads(ok)).fileOp.op == "revive"
        for op, prefix in (("revive", "/dir/"), ("delete", "/dir"), ("archive", "dir/")):
            body = life.file_op_body(op, DB, ASSET, prefix, self.AT_NEW, None)
            with pytest.raises(Exception):
                _MODULES["models.usageMetrics"].UsageMetricFileOpMessage.parse_obj(json.loads(body))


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
        assert row["archived"] is False and {k: row[k] for k in ROW} == ROW

    def test_a_file_without_a_row_gets_none(self, table):
        assert life.set_archived(DB, ASSET, ["/a.glb"], True) == 0
        assert table.scan()["Items"] == []

    def test_the_flags_are_bounded(self, table, monkeypatch):
        monkeypatch.setattr(life, "MAX_PATH_FLAGS_PER_REQUEST", 3)
        for i in range(5):
            _put(table, f"/f{i}")
        assert life.set_archived(DB, ASSET, [f"/f{i}" for i in range(5)], True) == 3


# ---------------------------------------------------------------------------
# Folder-wide operations: the first rows in the request, the rest through the queue
# ---------------------------------------------------------------------------

models = _MODULES["models.usageMetrics"]
BIG = 10000


def _fill(table, count, folder="/big/"):
    with table.batch_writer() as batch:
        for i in range(count):
            pk, sk = metrics.file_key(DB, ASSET, f"{folder}f{i:05d}.bin")
            batch.put_item(Item={"pk": pk, "sk": sk, "dlCount": i})
    _put(table, "/other/keep.bin")
    table.put_item(Item={"pk": PK, "sk": "#A", "dlCount": 99})


def _rows(table, folder="/big/"):
    from boto3.dynamodb.conditions import Key
    items, kwargs = [], {"KeyConditionExpression": Key("pk").eq(PK) & Key("sk").begins_with("F#" + folder)}
    while True:
        response = table.query(**kwargs)
        items += response["Items"]
        if "LastEvaluatedKey" not in response:
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


@pytest.fixture
def queue(monkeypatch):
    """The queue as the aggregator sees it: every sent message is kept, and `drain` applies each one, a
    page at a time (a small page budget, like an aggregator invocation that runs out of time)."""
    monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
    sent = []
    monkeypatch.setattr(life, "send_file_op", lambda *args: sent.append(args) or True)

    def drain(pages_of=1500):
        passes = 0
        while sent:
            op, db, asset, prefix, at, cursor = sent.pop(0)
            message = models.UsageMetricFileOpMessage.parse_obj(json.loads(life.file_op_body(
                op, db, asset, prefix, at, cursor)))
            nxt = life.apply_prefix_page(op, db, asset, prefix, at, message.fileOp.cursor, max_rows=pages_of)
            passes += 1
            assert passes < 200, "the cursor does not advance"
            if nxt is not None:
                sent.append((op, db, asset, prefix, at, nxt))
        return passes
    return types.SimpleNamespace(sent=sent, drain=drain)


@pytest.mark.unit
class TestFolderWide:
    def test_a_delete_of_ten_thousand_rows_completes_through_the_queue(self, table, queue):
        _fill(table, BIG)
        assert life.sweep_prefix("delete", DB, ASSET, "/big/") == life.RESULT_QUEUED
        assert 0 < len(_rows(table)) < BIG  # only the first rows went in the request
        assert queue.drain() >= 2
        assert _rows(table) == []
        assert _get(table, "/other/keep.bin") is not None  # a sibling folder is untouched
        assert table.get_item(Key={"pk": PK, "sk": "#A"})["Item"]["dlCount"] == 99  # totals stay

    def test_an_archive_of_ten_thousand_rows_flags_every_row_and_unarchive_clears_them(self, table, queue):
        _fill(table, BIG)
        assert life.sweep_prefix("archive", DB, ASSET, "/big/") == life.RESULT_QUEUED
        queue.drain()
        rows = _rows(table)
        assert len(rows) == BIG and all(r["archived"] is True for r in rows)
        assert "archived" not in (_get(table, "/other/keep.bin") or {})
        assert life.sweep_prefix("unarchive", DB, ASSET, "/big/") == life.RESULT_QUEUED
        queue.drain()
        assert all(r["archived"] is False for r in _rows(table))
        assert sorted(int(r["dlCount"]) for r in _rows(table))[:3] == [0, 1, 2]  # counters unchanged

    def test_a_small_folder_is_done_in_the_request_with_nothing_queued(self, table, queue):
        _fill(table, 40)
        assert life.sweep_prefix("archive", DB, ASSET, "/big/") == life.RESULT_DONE
        assert queue.sent == [] and all(r["archived"] is True for r in _rows(table))

    def test_a_message_run_twice_changes_nothing_more(self, table, queue):
        _fill(table, 300)
        at = life._now()
        for _ in range(2):
            assert life.apply_prefix_page("archive", DB, ASSET, "/big/", at) is None
        assert all(r["archived"] is True for r in _rows(table))
        life.apply_prefix_page("delete", DB, ASSET, "/big/", at)
        assert life.apply_prefix_page("delete", DB, ASSET, "/big/", at) is None and _rows(table) == []

    def test_a_late_archive_message_does_not_undo_a_newer_unarchive(self, table, queue):
        _fill(table, 30)
        older, newer = "2026-12-28T10:00:00.000Z", "2026-12-28T10:00:05.000Z"
        life.apply_prefix_page("unarchive", DB, ASSET, "/big/", newer)
        life.apply_prefix_page("archive", DB, ASSET, "/big/", older)  # delivered late
        assert all(r["archived"] is False for r in _rows(table))
        life.apply_prefix_page("archive", DB, ASSET, "/big/", "2026-12-28T10:00:09.000Z")
        assert all(r["archived"] is True for r in _rows(table))

    def test_the_cursor_resumes_after_the_last_row_done(self, table, queue):
        _fill(table, 350)
        cursor = life.apply_prefix_page("delete", DB, ASSET, "/big/", life._now(), None, max_rows=100)
        assert cursor and len(_rows(table)) == 350 - 100
        assert life.apply_prefix_page("delete", DB, ASSET, "/big/", life._now(), cursor) is None
        assert _rows(table) == []

    def test_with_the_switch_off_the_rest_is_left_for_the_reconcile_tool(self, table, monkeypatch):
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "false")
        sent = []
        monkeypatch.setattr(life, "send_file_op", lambda *args: sent.append(args) or True)
        _fill(table, 1500)
        assert life.sweep_prefix("archive", DB, ASSET, "/big/") == life.RESULT_LEFT and sent == []

    def test_a_failed_send_leaves_the_rest_and_never_raises(self, table, monkeypatch):
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
        monkeypatch.setattr(life, "send_file_op", lambda *args: False)
        _fill(table, 1500)
        assert life.sweep_prefix("delete", DB, ASSET, "/big/") == life.RESULT_LEFT

    def test_a_failed_page_never_raises(self, table, monkeypatch):
        monkeypatch.setattr(table, "query", lambda **kw: (_ for _ in ()).throw(RuntimeError("down")))
        assert life.sweep_prefix("delete", DB, ASSET, "/big/") == life.RESULT_LEFT

    def test_the_message_shape_is_validated(self):
        good = life.file_op_body("archive", DB, ASSET, "/big/", "2026-12-28T10:00:00.000Z", "F#/big/a")
        models.UsageMetricFileOpMessage.parse_obj(json.loads(good))
        for bad in ({"op": "explode"}, {"prefix": "big"}, {"cursor": "x"}, {"assetId": "a"}, {"at": "yesterday"}):
            body = json.loads(good)
            body["fileOp"].update(bad)
            with pytest.raises(Exception):
                models.UsageMetricFileOpMessage.parse_obj(body)


@pytest.mark.unit
class TestDatabaseReset:
    def test_only_the_database_row_is_removed(self, table):
        table.put_item(Item={"pk": "D#db1", "sk": "#D", "dlCount": 40})
        table.put_item(Item={"pk": "D#db2", "sk": "#D", "dlCount": 1})
        _put(table, "/a.glb")
        assert life.reset_database_row("db1") is True
        assert table.get_item(Key={"pk": "D#db1", "sk": "#D"}).get("Item") is None
        assert table.get_item(Key={"pk": "D#db2", "sk": "#D"})["Item"]["dlCount"] == 1
        assert _get(table, "/a.glb") is not None
        assert life.reset_database_row("db1") is True  # nothing left: still fine


@pytest.mark.unit
class TestRedirectMarkers:
    def test_moving_back_replaces_the_marker_with_the_row(self, table):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        life.rekey_file_rows(DB, ASSET, [("/b.glb", "/a.glb")])
        back = _get(table, "/a.glb")
        assert {k: back[k] for k in ROW} == ROW and "movedTo" not in back
        assert _get(table, "/b.glb")["movedTo"] == "F#/a.glb"

    def test_a_marker_is_not_moved_again(self, table):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert life.rekey_file_rows(DB, ASSET, [("/a.glb", "/c.glb")]) == 0
        assert _get(table, "/c.glb") is None and _get(table, "/a.glb")["movedTo"] == "F#/b.glb"

    def test_archive_does_not_flag_a_marker(self, table):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert life.set_archived(DB, ASSET, ["/a.glb", "/b.glb"], True) == 1
        assert "archived" not in _get(table, "/a.glb") and _get(table, "/b.glb")["archived"] is True

    def test_a_file_written_again_at_the_old_path_clears_the_marker(self, table):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert life.apply_revive(DB, ASSET, "/a.glb", life._now()) is True
        cleared = _get(table, "/a.glb")
        assert not any(k in cleared for k in ("movedTo", "movedAt", "expiresAt")) and not metrics.is_redirect_row(cleared)
        assert _get(table, "/b.glb")["dlCount"] == 7

    def test_the_cleared_row_takes_counts_again(self, table):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        life.apply_revive(DB, ASSET, "/a.glb", life._now())
        pk, sk = metrics.file_key(DB, ASSET, "/a.glb")
        table.update_item(Key={"pk": pk, "sk": sk}, UpdateExpression="ADD dlCount :one",
                          ExpressionAttributeValues={":one": 1})
        assert _get(table, "/a.glb")["dlCount"] == 1

    def test_the_revive_never_calls_delete_item(self, table, monkeypatch):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        def refuse(*args, **kwargs):
            raise AssertionError("delete_item is not granted to the aggregator")
        monkeypatch.setattr(table, "delete_item", refuse, raising=False)
        assert life.apply_revive(DB, ASSET, "/a.glb", life._now()) is True

    def test_a_revive_older_than_the_move_leaves_the_marker(self, table):
        _put(table, "/a.glb")
        life.rekey_file_rows(DB, ASSET, [("/a.glb", "/b.glb")])
        assert life.apply_revive(DB, ASSET, "/a.glb", "2020-01-01T00:00:00.000Z") is False
        assert _get(table, "/a.glb")["movedTo"] == "F#/b.glb"

    def test_a_revive_for_a_path_without_a_row_changes_nothing(self, table):
        assert life.apply_revive(DB, ASSET, "/none.glb", life._now()) is False
        assert table.scan()["Items"] == []


class _BatchQueue:
    def __init__(self, fail_calls=(), failed_entries=0, refuse_always=False):
        self.calls, self.fail_calls, self.failed_entries = [], set(fail_calls), failed_entries
        self.refuse_always = refuse_always

    def send_message_batch(self, QueueUrl, Entries):
        self.calls.append([json.loads(e["MessageBody"]) for e in Entries])
        if len(self.calls) in self.fail_calls:
            raise RuntimeError("unreachable")
        # The first call refuses the first `failed_entries` entries; a retry takes them unless `refuse_always`.
        if len(self.calls) == 1 or self.refuse_always:
            return {"Failed": [{"Id": str(i)} for i in range(min(self.failed_entries, len(Entries)))]}
        return {"Failed": []}


@pytest.fixture
def batch_queue(monkeypatch):
    fake = _BatchQueue()
    monkeypatch.setattr(life, "_get_client_and_queue", lambda: (fake, "url"))
    monkeypatch.setattr(life, "usage_metrics_enabled", lambda: True)
    life._REVIVE_BUFFER.clear()
    yield fake
    life._REVIVE_BUFFER.clear()


@pytest.mark.unit
class TestReviveBatching:
    def test_twenty_five_created_files_are_three_batch_calls(self, batch_queue):
        for i in range(25):
            assert life.buffer_revive(DB, ASSET, f"/d/f{i}.bin", "2026-12-29T01:00:00.000Z")
        assert batch_queue.calls == []  # nothing is sent until the flush
        assert life.flush_revives() == 25
        assert [len(c) for c in batch_queue.calls] == [10, 10, 5]
        op = batch_queue.calls[0][0]["fileOp"]
        assert op["op"] == "revive" and op["databaseId"] == DB and op["assetId"] == ASSET and op["at"]

    def test_a_path_created_twice_is_one_message_with_the_newest_time(self, batch_queue):
        life.buffer_revive(DB, ASSET, "/a.bin", "2026-12-29T01:00:00.000Z")
        life.buffer_revive(DB, ASSET, "/a.bin", "2026-12-29T01:00:05.000Z")
        life.buffer_revive(DB, ASSET, "/a.bin", "2026-12-29T01:00:02.000Z")
        assert life.flush_revives() == 1
        assert batch_queue.calls[0][0]["fileOp"]["at"] == "2026-12-29T01:00:05.000Z"

    def test_folder_markers_and_the_switch_off_collect_nothing(self, batch_queue, monkeypatch):
        assert life.buffer_revive(DB, ASSET, "/dir/") is False
        monkeypatch.setattr(life, "usage_metrics_enabled", lambda: False)
        assert life.buffer_revive(DB, ASSET, "/a.bin") is False
        assert life.flush_revives() == 0 and batch_queue.calls == []

    def test_an_unreachable_queue_stops_the_flush_and_never_raises(self, batch_queue):
        batch_queue.fail_calls = {1}
        for i in range(25):
            life.buffer_revive(DB, ASSET, f"/f{i}.bin")
        assert life.flush_revives() == 0
        assert len(batch_queue.calls) == 1 and life._REVIVE_BUFFER == {}

    def test_refused_entries_are_sent_once_more_and_counted_when_taken(self, batch_queue):
        batch_queue.failed_entries = 2
        for i in range(10):
            life.buffer_revive(DB, ASSET, f"/f{i}.bin")
        assert life.flush_revives() == 10
        assert [len(call) for call in batch_queue.calls] == [10, 2]

    def test_entries_refused_again_are_not_counted_as_sent_and_not_retried_twice(self, batch_queue):
        batch_queue.failed_entries = 2
        batch_queue.refuse_always = True
        for i in range(10):
            life.buffer_revive(DB, ASSET, f"/f{i}.bin")
        assert life.flush_revives() == 8
        assert len(batch_queue.calls) == 2

    def test_the_flush_stops_at_its_time_budget(self, batch_queue, monkeypatch):
        for i in range(30):
            life.buffer_revive(DB, ASSET, f"/f{i}.bin")
        monkeypatch.setattr(life, "REVIVE_FLUSH_BUDGET_SECONDS", -1.0)
        assert life.flush_revives() == 0 and batch_queue.calls == []
