# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The download counting rules (`common/usageMetricsDownloads.count_download`).

The event sender is replaced, so each test reads what the rules decided to send: the metric, the action
count (`delta`), the file rows and the file count.
"""

import pytest

from backend.tests import usageMetricsHarness

_MODULES = usageMetricsHarness.load()
dl = _MODULES["common.usageMetricsDownloads"]


class Sent:
    def __init__(self):
        self.calls = []

    def __call__(self, metric_id, database_id, asset_id, user_id, file_paths=None, file_count=None,
                 delta=1, variant=None, event_time=None):
        self.calls.append({"metric": metric_id, "db": database_id, "asset": asset_id, "user": user_id,
                           "paths": list(file_paths or []), "fileCount": file_count, "delta": delta})
        return True


@pytest.fixture
def sent(monkeypatch):
    recorder = Sent()
    monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
    monkeypatch.delenv(dl.ENV_VIEWER_WINDOW_SECONDS, raising=False)
    monkeypatch.delenv(dl.ENV_MAX_VIEWER_FILE_ROWS, raising=False)
    monkeypatch.setattr(dl, "record_event", recorder)
    dl.reset_dedupe_state()
    return recorder


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 1000.0}
    monkeypatch.setattr(dl.time, "monotonic", lambda: state["now"])
    return state


@pytest.mark.unit
class TestStandardDownloads:
    def test_a_single_file_is_one_action_and_one_delivery(self, sent):
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb"]) is True
        assert sent.calls == [{"metric": "dl", "db": "db1", "asset": "a1", "user": "u1",
                               "paths": ["/m.glb"], "fileCount": 1, "delta": 1}]

    def test_a_bulk_request_is_one_action_with_every_file_delivered(self, sent):
        dl.count_download("db1", "a1", "u1", file_paths=["/a", "/b", "/c"])
        assert len(sent.calls) == 1
        assert sent.calls[0]["delta"] == 1 and sent.calls[0]["fileCount"] == 3

    def test_a_file_count_larger_than_the_list_is_kept(self, sent):
        dl.count_download("db1", "a1", "u1", file_paths=["/a", "/b"], file_count=500)
        assert sent.calls[0]["fileCount"] == 500

    def test_standard_downloads_are_not_deduplicated(self, sent):
        for _ in range(3):
            dl.count_download("db1", "a1", "u1", file_paths=["/m.glb"])
        assert len(sent.calls) == 3

    def test_an_action_without_a_path_delivers_one_file(self, sent):
        dl.count_download("db1", "a1", "u1", file_paths=[])
        assert sent.calls[0]["fileCount"] == 1 and sent.calls[0]["paths"] == []


@pytest.mark.unit
class TestWhatNeverCounts:
    def test_the_preview_context_is_not_counted(self, sent):
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb"], context="preview") is False
        assert sent.calls == []

    def test_a_preview_file_key_is_not_counted_whatever_the_context(self, sent):
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb.previewFile.png"]) is False
        assert sent.calls == []

    def test_preview_keys_in_a_bulk_request_are_dropped_and_the_rest_counted(self, sent):
        dl.count_download("db1", "a1", "u1", file_paths=["/m.glb", "/m.glb.previewFile.png", "/n.glb"])
        assert sent.calls[0]["paths"] == ["/m.glb", "/n.glb"]
        assert sent.calls[0]["fileCount"] == 2

    def test_a_resumed_request_is_not_counted_again(self, sent):
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb"], is_resume=True) is False
        assert sent.calls == []

    def test_the_system_identity_never_counts(self, sent):
        assert dl.count_download("db1", "a1", "SYSTEM_USER", file_paths=["/m.glb"]) is False
        assert sent.calls == []

    def test_no_caller_never_counts(self, sent):
        assert dl.count_download("db1", "a1", "", file_paths=["/m.glb"]) is False
        assert dl.count_download("db1", "a1", None, file_paths=["/m.glb"]) is False
        assert sent.calls == []

    def test_the_switch_off_counts_nothing(self, sent, monkeypatch):
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "false")
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb"]) is False
        assert sent.calls == []

    def test_a_failure_in_the_sender_never_reaches_the_caller(self, sent, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("queue gone")
        monkeypatch.setattr(dl, "record_event", boom)
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb"]) is False


@pytest.mark.unit
class TestViewerReads:
    def test_a_viewer_read_counts_as_dlViewer_with_a_session(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin", "/t2.bin"], context="viewer")
        assert len(sent.calls) == 1
        call = sent.calls[0]
        assert call["metric"] == "dlViewer" and call["delta"] == 1 and call["fileCount"] == 2
        assert call["paths"] == ["/t1.bin", "/t2.bin"]

    def test_the_same_file_again_inside_the_window_counts_nothing(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer")
        clock["now"] += 60
        assert dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer") is False
        assert len(sent.calls) == 1

    def test_the_same_file_after_the_window_counts_again(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer")
        clock["now"] += 601
        assert dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer") is True
        assert len(sent.calls) == 2 and sent.calls[1]["delta"] == 1

    def test_a_new_file_of_the_same_session_adds_files_but_no_session(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer")
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin", "/t2.bin"], context="viewer")
        assert len(sent.calls) == 2
        second = sent.calls[1]
        assert second["paths"] == ["/t2.bin"] and second["fileCount"] == 1 and second["delta"] == 0

    def test_another_user_has_their_own_window(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer")
        assert dl.count_download("db1", "a1", "u2", file_paths=["/t1.bin"], context="viewer") is True
        assert sent.calls[1]["delta"] == 1

    def test_the_window_is_configurable(self, sent, clock, monkeypatch):
        monkeypatch.setenv(dl.ENV_VIEWER_WINDOW_SECONDS, "30")
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer")
        clock["now"] += 31
        assert dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer") is True

    def test_file_rows_stop_at_the_cap_but_the_file_count_keeps_growing(self, sent, clock, monkeypatch):
        monkeypatch.setenv(dl.ENV_MAX_VIEWER_FILE_ROWS, "3")
        dl.count_download("db1", "a1", "u1", file_paths=[f"/t{i}.bin" for i in range(5)], context="viewer")
        dl.count_download("db1", "a1", "u1", file_paths=[f"/t{i}.bin" for i in range(5, 8)], context="viewer")
        first, second = sent.calls
        assert first["paths"] == ["/t0.bin", "/t1.bin", "/t2.bin"] and first["fileCount"] == 5
        assert second["paths"] == [] and second["fileCount"] == 3

    def test_the_default_cap_is_fifty_rows(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=[f"/t{i}.bin" for i in range(80)], context="viewer")
        assert len(sent.calls[0]["paths"]) == 50 and sent.calls[0]["fileCount"] == 80

    def test_a_viewer_read_of_a_preview_file_is_not_counted(self, sent, clock):
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.glb.previewFile.png"],
                                 context="viewer") is False

    def test_a_resumed_viewer_read_is_not_counted_and_not_remembered(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer", is_resume=True)
        assert dl.count_download("db1", "a1", "u1", file_paths=["/t1.bin"], context="viewer") is True


@pytest.mark.unit
class TestStreamReads:
    def test_a_standard_stream_read_is_deduplicated_per_file(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/m.e57"], dedupe=True)
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.e57"], dedupe=True) is False
        assert dl.count_download("db1", "a1", "u1", file_paths=["/n.e57"], dedupe=True) is True
        assert [c["metric"] for c in sent.calls] == ["dl", "dl"]
        assert all(c["delta"] == 1 for c in sent.calls)

    def test_a_standard_download_does_not_use_the_stream_window(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/m.e57"], dedupe=True)
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.e57"]) is True

    def test_viewer_and_standard_windows_are_separate(self, sent, clock):
        dl.count_download("db1", "a1", "u1", file_paths=["/m.e57"], context="viewer")
        assert dl.count_download("db1", "a1", "u1", file_paths=["/m.e57"], dedupe=True) is True


@pytest.mark.unit
class TestTheDedupeMapIsBounded:
    def test_the_map_never_grows_past_its_bound(self, sent, clock, monkeypatch):
        monkeypatch.setattr(dl, "MAX_DEDUPE_ENTRIES", 50)
        for index in range(500):
            dl.count_download("db1", "a1", "u1", file_paths=[f"/t{index}.bin"], context="viewer")
        assert len(dl._file_window._entries) <= 50

    def test_expired_entries_go_before_live_ones(self, sent, clock, monkeypatch):
        monkeypatch.setattr(dl, "MAX_DEDUPE_ENTRIES", 4)
        for index in range(4):
            dl.count_download("db1", "a1", "u1", file_paths=[f"/old{index}.bin"], context="viewer")
        clock["now"] += 700
        dl.count_download("db1", "a1", "u1", file_paths=["/live.bin"], context="viewer")
        assert dl._file_window.seen(("dlViewer", "u1", "db1", "a1", "/live.bin"), clock["now"])
        assert len(dl._file_window._entries) == 1
