# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The favorites cleanup consumer: which queue records it acts on, and how it fails."""

import importlib.util
import json
import os
import types
from unittest.mock import MagicMock, patch

import pytest

from backend.tests import usageMetricsHarness

usageMetricsHarness.load_common()
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")

_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "usageMetrics",
                     "favoritesCleanup.py")
_cached = None


def _load():
    global _cached
    if _cached is None:
        with patch("boto3.client", return_value=MagicMock()), patch("boto3.resource", return_value=MagicMock()):
            spec = importlib.util.spec_from_file_location("favoritesCleanup_under_test", os.path.abspath(_PATH))
            _cached = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_cached)
    return _cached


def _stream(event_name="REMOVE", database="db1", asset="asset1", extra_keys=None):
    keys = {"databaseId": {"S": database}, "assetId": {"S": asset}}
    keys.update(extra_keys or {})
    return {"eventName": event_name, "eventSource": "aws:dynamodb", "dynamodb": {"Keys": keys}}


def _record(message, message_id="m1", envelope=True):
    body = {"Type": "Notification", "Message": json.dumps(message)} if envelope else message
    return {"messageId": message_id, "body": json.dumps(body)}


@pytest.fixture
def mod(monkeypatch):
    module = _load()
    state = types.SimpleNamespace(m=module, rows=set(), cleaned=[])
    monkeypatch.setattr(module, "_row_exists", lambda db, asset: (db, asset) in state.rows)
    monkeypatch.setattr(module, "cleanup_asset",
                        lambda db, asset, deadline, *rest: state.cleaned.append((db, asset)) or
                        {"favoritesRemoved": 1, "counterRowsDeleted": 2})
    return state


def _run(state, *records):
    context = MagicMock()
    context.get_remaining_time_in_millis.return_value = 120000
    return state.m.lambda_handler({"Records": list(records)}, context)


@pytest.mark.unit
class TestRecreatedAsset:
    def test_the_removal_time_and_a_live_check_reach_the_cleanup(self, mod, monkeypatch):
        seen = {}
        monkeypatch.setattr(mod.m, "cleanup_asset", lambda db, asset, deadline, removed_at, still_gone:
                            seen.update(removed_at=removed_at, still_gone=still_gone) or
                            {"favoritesRemoved": 0, "counterRowsDeleted": 0})
        message = _stream()
        message["dynamodb"]["ApproximateCreationDateTime"] = 1798462800  # 2026-12-28T13:00:00Z
        _run(mod, _record(message))
        assert seen["removed_at"] == "2026-12-28T13:00:00.000Z"
        assert seen["still_gone"]() is True
        mod.rows.add(("db1", "asset1"))  # created again while the cleanup runs
        assert seen["still_gone"]() is False

    def test_a_record_without_a_stream_time_cleans_without_a_cutoff(self, mod):
        assert mod.m.removal_time(_stream()) is None
        assert mod.m.removal_time({"dynamodb": {"ApproximateCreationDateTime": "x"}}) is None


@pytest.mark.unit
class TestWhichRecordsAct:
    def test_a_permanent_delete_cleans_the_asset(self, mod):
        assert _run(mod, _record(_stream())) == {"batchItemFailures": []}
        assert mod.cleaned == [("db1", "asset1")]

    def test_an_archive_leaves_everything_in_place(self, mod):
        mod.rows = {("db1#deleted", "asset1")}  # the row moved to the archived partition
        _run(mod, _record(_stream()))
        assert mod.cleaned == []

    def test_an_unarchive_leaves_everything_in_place(self, mod):
        mod.rows = {("db1", "asset1")}  # the row is back in the live partition
        _run(mod, _record(_stream(database="db1#deleted")))
        assert mod.cleaned == []

    def test_the_archived_partitions_remove_names_the_live_database(self, mod):
        _run(mod, _record(_stream(database="db1#deleted")))
        assert mod.cleaned == [("db1", "asset1")]

    def test_the_live_and_the_archived_removals_of_one_asset_clean_it_once(self, mod):
        _run(mod, _record(_stream(), "m1"), _record(_stream(database="db1#deleted"), "m2"))
        assert mod.cleaned == [("db1", "asset1")]

    def test_a_redelivered_delete_event_cleans_again_and_the_cleanup_finds_nothing_left(self, mod):
        """SQS delivers at least once: a second delivery of the same REMOVE runs the (idempotent) cleanup
        again; the counts stay exact because the cleanup only acts on rows that still exist."""
        _run(mod, _record(_stream(), "m1"))
        _run(mod, _record(_stream(), "m1"))
        assert mod.cleaned == [("db1", "asset1"), ("db1", "asset1")]

    def test_a_permanent_delete_of_an_archived_asset_cleans_it(self, mod):
        """Archive moves the row to `<db>#deleted` (the live REMOVE is ignored because the archived row
        exists); the later permanent delete removes the archived row and that REMOVE cleans the asset."""
        mod.rows = {("db1#deleted", "asset1")}
        _run(mod, _record(_stream(), "archive"))
        assert mod.cleaned == []
        mod.rows = set()
        _run(mod, _record(_stream(database="db1#deleted"), "delete"))
        assert mod.cleaned == [("db1", "asset1")]

    def test_a_late_archive_event_after_the_delete_only_repeats_the_cleanup(self, mod):
        """A delete during an archive: the archive's REMOVE of the live row is delivered after the permanent
        delete. Neither partition holds a row, so it runs the idempotent cleanup once more."""
        _run(mod, _record(_stream(database="db1#deleted"), "delete"), _record(_stream(), "archive"))
        assert mod.cleaned == [("db1", "asset1")]  # both events in one batch clean once
        _run(mod, _record(_stream(), "archive-late"))
        assert mod.cleaned == [("db1", "asset1"), ("db1", "asset1")]

    def test_other_events_and_other_tables_are_dropped(self, mod):
        records = [
            _record(_stream("INSERT")), _record(_stream("MODIFY"), "m2"),
            _record(_stream(extra_keys={"metadataKey": {"S": "k"}}), "m3"),
            _record(_stream(extra_keys={"assetLinkId": {"S": "k"}}), "m4"),
            _record(_stream(extra_keys={"attributeKey": {"S": "k"}}), "m5"),
            _record({"databaseId": "db1", "assetId": "asset1"}, "m6"),
            {"messageId": "m7", "body": "not json"}, {"messageId": "m8", "body": json.dumps([1])},
        ]
        assert _run(mod, *records) == {"batchItemFailures": []}
        assert mod.cleaned == []

    def test_a_raw_delivery_body_is_read_as_the_message(self, mod):
        _run(mod, _record(_stream(), envelope=False))
        assert mod.cleaned == [("db1", "asset1")]

    def test_a_record_without_both_ids_is_dropped(self, mod):
        message = _stream()
        del message["dynamodb"]["Keys"]["assetId"]
        _run(mod, _record(message))
        assert mod.cleaned == []


@pytest.mark.unit
class TestFailures:
    def test_a_failed_cleanup_fails_only_its_record(self, mod, monkeypatch):
        def cleanup(db, asset, deadline, *rest):
            if asset == "asset2":
                raise RuntimeError("throttled")
            mod.cleaned.append((db, asset))
            return {"favoritesRemoved": 0, "counterRowsDeleted": 0}
        monkeypatch.setattr(mod.m, "cleanup_asset", cleanup)
        result = _run(mod, _record(_stream(asset="asset1"), "m1"), _record(_stream(asset="asset2"), "m2"),
                      _record(_stream(asset="asset3"), "m3"))
        assert result == {"batchItemFailures": [{"itemIdentifier": "m2"}]}
        assert mod.cleaned == [("db1", "asset1"), ("db1", "asset3")]

    def test_running_out_of_time_fails_the_record_so_the_queue_delivers_it_again(self, mod, monkeypatch):
        def out_of_time(db, asset, deadline, *rest):
            raise mod.m.OutOfTime()
        monkeypatch.setattr(mod.m, "cleanup_asset", out_of_time)
        assert _run(mod, _record(_stream())) == {"batchItemFailures": [{"itemIdentifier": "m1"}]}

    def test_a_failed_asset_read_fails_the_record_and_cleans_nothing(self, mod, monkeypatch):
        def broken(db, asset):
            raise RuntimeError("table unavailable")
        monkeypatch.setattr(mod.m, "_row_exists", broken)
        assert _run(mod, _record(_stream())) == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        assert mod.cleaned == []

    def test_the_asset_is_read_strongly_consistent_in_both_partitions(self):
        module = _load()
        table = MagicMock()
        table.get_item.return_value = {}
        with patch.object(module, "asset_table", table):
            assert module.asset_is_gone("db1", "asset1") is True
        calls = table.get_item.call_args_list
        assert len(calls) == 2
        assert calls[0].kwargs["Key"] == {"databaseId": "db1", "assetId": "asset1"}
        assert calls[1].kwargs["Key"] == {"databaseId": "db1#deleted", "assetId": "asset1"}
        assert calls[0].kwargs["ConsistentRead"] is True and calls[1].kwargs["ConsistentRead"] is True


@pytest.mark.unit
class TestContinuation:
    def test_a_run_out_of_time_shortens_the_visibility_of_its_own_message(self, mod, monkeypatch):
        def out_of_time(db, asset, deadline, *rest):
            raise mod.m.OutOfTime()
        monkeypatch.setattr(mod.m, "cleanup_asset", out_of_time)
        client = MagicMock()
        monkeypatch.setattr(mod.m, "sqs_client", client)
        monkeypatch.setenv("FAVORITES_CLEANUP_QUEUE_URL", "https://queue.example/cleanup")
        record = _record(_stream())
        record["receiptHandle"] = "handle-1"
        assert _run(mod, record) == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        kwargs = client.change_message_visibility.call_args.kwargs
        assert kwargs["ReceiptHandle"] == "handle-1" and kwargs["VisibilityTimeout"] == mod.m.CONTINUE_VISIBILITY_SECONDS <= 10

    def test_a_failed_visibility_change_still_reports_the_record(self, mod, monkeypatch):
        def out_of_time(db, asset, deadline, *rest):
            raise mod.m.OutOfTime()
        monkeypatch.setattr(mod.m, "cleanup_asset", out_of_time)
        client = MagicMock()
        client.change_message_visibility.side_effect = RuntimeError("expired handle")
        monkeypatch.setattr(mod.m, "sqs_client", client)
        monkeypatch.setenv("FAVORITES_CLEANUP_QUEUE_URL", "https://queue.example/cleanup")
        record = _record(_stream())
        record["receiptHandle"] = "handle-1"
        assert _run(mod, record) == {"batchItemFailures": [{"itemIdentifier": "m1"}]}

    def test_a_record_that_did_not_run_out_of_time_keeps_its_visibility(self, mod, monkeypatch):
        client = MagicMock()
        monkeypatch.setattr(mod.m, "sqs_client", client)
        monkeypatch.setenv("FAVORITES_CLEANUP_QUEUE_URL", "https://queue.example/cleanup")
        record = _record(_stream())
        record["receiptHandle"] = "handle-1"
        _run(mod, record)
        client.change_message_visibility.assert_not_called()
