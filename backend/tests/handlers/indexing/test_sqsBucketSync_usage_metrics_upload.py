# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync counts a file written straight into a registered bucket as one upload (#3103, slice 2b).

A file VAMS stamped (an upload, copy, move, revert, archive or pipeline output) is counted by the action
that wrote it, so bucket sync counts only an object that carries no change source or the direct one.
Folder markers carry no content and count nothing.
"""

import sys
from unittest.mock import MagicMock

import pytest

from tests.handlers.indexing.test_sqsBucketSync_asset_id_in_use import _handle  # noqa: F401
from tests.handlers.indexing.test_sqsBucketSync_location_attribution import (  # noqa: F401
    _restore_module_attrs, _row, _wire,
)
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load


def _wired(monkeypatch, metadata, database_id="db1"):
    m = _load()
    _wire(m, live=_row(database_id=database_id))
    monkeypatch.setattr(m, "_log_sync", MagicMock())
    producer = sys.modules[m.record_upload.__module__]
    events = MagicMock(return_value=True)
    monkeypatch.setattr(producer, "record_event", events)
    m.s3_client.head_object.side_effect = lambda **kw: {
        "VersionId": kw.get("VersionId", "v-current"), "Metadata": metadata, "LastModified": None,
        "ETag": '"etag-1"', "ContentLength": 12}
    return m, events


@pytest.mark.unit
class TestBucketSyncUploadCount:
    def test_a_direct_write_counts_one_upload(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, events = _wired(monkeypatch, {})
        _handle(m, "a1/model.glb")
        events.assert_called_once_with("ul", "db1", "a1", "bucket-sync")

    def test_a_write_marked_direct_counts(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, events = _wired(monkeypatch, {"vams-changesource": "direct"})
        _handle(m, "a1/model.glb")
        events.assert_called_once()

    @pytest.mark.parametrize("source", ["upload", "workflowExecution", "copy", "move", "revert"])
    def test_a_file_vams_stamped_counts_nothing_here(self, monkeypatch, _restore_module_attrs, source):  # noqa: F811
        m, events = _wired(monkeypatch, {"vams-changesource": source})
        _handle(m, "a1/model.glb")
        events.assert_not_called()

    def test_a_folder_marker_counts_nothing(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, events = _wired(monkeypatch, {})
        _handle(m, "a1/sub/")
        events.assert_not_called()

    def test_an_archived_database_partition_counts_nothing(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, events = _wired(monkeypatch, {}, database_id="db1#deleted")
        _handle(m, "a1/model.glb")
        events.assert_not_called()

    def test_a_failing_counter_never_fails_the_sync(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, events = _wired(monkeypatch, {})
        events.side_effect = RuntimeError("queue down")
        _handle(m, "a1/model.glb")
        assert m.sns_client.publish.called


    def test_an_unreadable_object_is_not_counted(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        # Unknown origin: a VAMS-written file would count twice (its own action and bucket sync).
        m, events = _wired(monkeypatch, {})
        m.s3_client.head_object.side_effect = RuntimeError("head failed")
        _handle(m, "a1/model.glb")
        events.assert_not_called()
        assert m.sns_client.publish.called


@pytest.mark.unit
class TestBucketSyncRevivesArchivedRows:
    """Every created object (any write path) collects the clearing of an archive flag on its usage row."""

    def _revive(self, monkeypatch, m):
        revive = MagicMock(return_value=True)
        monkeypatch.setattr(m, "buffer_revive", revive)
        return revive

    @pytest.mark.parametrize("metadata", [{}, {"vams-changesource": "upload"}, {"vams-changesource": "copy"}])
    def test_a_created_file_queues_a_revive_whoever_wrote_it(self, monkeypatch, _restore_module_attrs, metadata):  # noqa: F811
        m, _events = _wired(monkeypatch, metadata)
        revive = self._revive(monkeypatch, m)
        _handle(m, "a1/dir/model.glb")
        revive.assert_called_once()
        args = revive.call_args.args
        assert args[0] == "db1" and args[1] == "a1" and args[2].endswith("model.glb")

    def test_a_folder_marker_and_an_archived_partition_queue_nothing(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, _events = _wired(monkeypatch, {})
        revive = self._revive(monkeypatch, m)
        _handle(m, "a1/sub/")
        revive.assert_not_called()
        m2, _ = _wired(monkeypatch, {}, database_id="db1#deleted")
        revive2 = self._revive(monkeypatch, m2)
        _handle(m2, "a1/model.glb")
        revive2.assert_not_called()

    def test_a_failing_revive_never_fails_the_sync(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m, _events = _wired(monkeypatch, {})
        self._revive(monkeypatch, m).side_effect = RuntimeError("queue down")
        _handle(m, "a1/model.glb")
        assert m.sns_client.publish.called


@pytest.mark.unit
class TestBucketSyncFlushesRevives:
    def test_the_created_handler_flushes_once_after_the_batch(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        from tests.handlers.indexing.test_indexer_event_logging import _load_bucket_sync, _sqs_s3_event
        from unittest.mock import patch
        sbs = _load_bucket_sync()
        flush = MagicMock(return_value=0)
        monkeypatch.setattr(sbs, "flush_revives", flush)
        with patch.object(sbs, "process_s3_record", return_value=(True, False, "skipped for test")):
            sbs.lambda_handler_created(_sqs_s3_event("x-asset1/part.glb"), MagicMock())
        flush.assert_called_once_with()
