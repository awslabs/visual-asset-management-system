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
