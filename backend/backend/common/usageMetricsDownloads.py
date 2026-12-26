#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Counting rules of the download side of the usage metrics (the callers are the download handlers).

`count_download` turns one completed download action into the queue events of `common/usageMetrics.py`
and applies the rules that are not about one handler:

* Preview and thumbnail fetches never count: a request whose `downloadContext` is `preview`, and any key
  that is a preview companion file (the marker `.previewFile.` in the asset-relative path, the rule of
  `assetFiles.is_preview_file`), whichever context the client sent.
* A request flagged `isResume` is not counted again, and neither is a read made by the system identity
  (workflow and pipeline reads use their own roles and never reach a handler; this is the second guard).
* `viewer` reads (and stream-route reads) are deduplicated per user, file and window, so a tiled view
  that asks for one URL per tile counts each file once. The dedupe is an in-memory map of this Lambda
  container: bounded, with no I/O, and best effort across containers.
* Only `maxViewerFileRowsPerWindow` file rows are written per user and asset and window for viewer reads;
  further files only grow the asset and database file counts.

The user id of an event is a label for the last-actor fields, never an access decision. Nothing here
raises: a counting problem never fails or slows the download past the bound `record_event` documents.
"""

import os
import time
from typing import Dict, List, Optional, Tuple

from common.constants import SYSTEM_USER_ID
from common.s3PathPatterns import PREVIEW_FILE_PATTERN
from common.usageMetrics import record_event, usage_metrics_enabled
from customLogging.logger import safeLogger

logger = safeLogger()

CONTEXT_STANDARD = "standard"
CONTEXT_VIEWER = "viewer"
CONTEXT_PREVIEW = "preview"
DOWNLOAD_CONTEXTS = (CONTEXT_STANDARD, CONTEXT_VIEWER, CONTEXT_PREVIEW)

METRIC_DOWNLOAD = "dl"
METRIC_VIEWER_DOWNLOAD = "dlViewer"

ENV_VIEWER_WINDOW_SECONDS = "USAGE_METRICS_VIEWER_DEDUPE_WINDOW_SECONDS"
ENV_MAX_VIEWER_FILE_ROWS = "USAGE_METRICS_MAX_VIEWER_FILE_ROWS_PER_WINDOW"
DEFAULT_VIEWER_WINDOW_SECONDS = 600
DEFAULT_MAX_VIEWER_FILE_ROWS = 50

# Entries kept by the in-memory dedupe maps (each map). Past it, expired entries go first, then the
# oldest. A few thousand entries is a few hundred KB.
MAX_DEDUPE_ENTRIES = 4000


def is_preview_file_key(path: Optional[str]) -> bool:
    """True for a preview companion file (`<file>.previewFile.<ext>`), by the marker in the path."""
    return isinstance(path, str) and PREVIEW_FILE_PATTERN in path


def valid_download_context(value: Optional[str]) -> bool:
    return value in DOWNLOAD_CONTEXTS


def _int_env(name: str, default: int, minimum: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def _window_seconds() -> int:
    return _int_env(ENV_VIEWER_WINDOW_SECONDS, DEFAULT_VIEWER_WINDOW_SECONDS, 1)


def _max_viewer_rows() -> int:
    return _int_env(ENV_MAX_VIEWER_FILE_ROWS, DEFAULT_MAX_VIEWER_FILE_ROWS, 0)


class _Window:
    """Keys seen inside the current window, each with the time it expires. Insertion order is the
    order of first sight, so the oldest entry is the first one."""

    def __init__(self) -> None:
        self._entries: Dict[Tuple, float] = {}

    def seen(self, key: Tuple, now: float) -> bool:
        expires = self._entries.get(key)
        return expires is not None and expires > now

    def add(self, key: Tuple, now: float, window: float) -> None:
        if len(self._entries) >= MAX_DEDUPE_ENTRIES and key not in self._entries:
            self._evict(now)
        self._entries[key] = now + window

    def _evict(self, now: float) -> None:
        for stale in [k for k, expires in self._entries.items() if expires <= now]:
            del self._entries[stale]
        while len(self._entries) >= MAX_DEDUPE_ENTRIES:
            del self._entries[next(iter(self._entries))]

    def clear(self) -> None:
        self._entries.clear()


_file_window = _Window()      # (metric, user, database, asset, path)
_session_window = _Window()   # (metric, user, database, asset)
_rows_written: Dict[Tuple, Tuple[float, int]] = {}   # (user, database, asset) -> (expires, rows)


def reset_dedupe_state() -> None:
    """Forget every dedupe entry (tests)."""
    _file_window.clear()
    _session_window.clear()
    _rows_written.clear()


def _viewer_rows_left(user: str, database_id: str, asset_id: str, now: float, window: float) -> int:
    key = (user, database_id, asset_id)
    entry = _rows_written.get(key)
    if entry is None or entry[0] <= now:
        if len(_rows_written) >= MAX_DEDUPE_ENTRIES:
            for stale in [k for k, (expires, _) in _rows_written.items() if expires <= now]:
                del _rows_written[stale]
            while len(_rows_written) >= MAX_DEDUPE_ENTRIES:
                del _rows_written[next(iter(_rows_written))]
        _rows_written[key] = (now + window, 0)
        entry = _rows_written[key]
    return max(0, _max_viewer_rows() - entry[1])


def _note_rows_written(user: str, database_id: str, asset_id: str, count: int) -> None:
    key = (user, database_id, asset_id)
    expires, rows = _rows_written.get(key, (0.0, 0))
    _rows_written[key] = (expires, rows + count)


def count_download(database_id: str, asset_id: str, user_id: Optional[str],
                   file_paths: Optional[List[str]] = None, file_count: Optional[int] = None,
                   context: str = CONTEXT_STANDARD, is_resume: bool = False,
                   dedupe: bool = False) -> bool:
    """Record one download action. `file_paths` are the asset-relative paths of the files a URL was
    issued for (an empty list with a `file_count` records the counts alone); `file_count` is the true
    number of files when it is larger than the list. `dedupe` applies the per-user, file and window
    dedupe to a standard read (the stream route); a `viewer` context always does.

    Returns True when an event was sent. Never raises."""
    try:
        if not usage_metrics_enabled():
            return False
        if not user_id or user_id == SYSTEM_USER_ID:
            return False
        if is_resume or context == CONTEXT_PREVIEW:
            return False

        paths = [p for p in (file_paths or []) if isinstance(p, str)]
        skipped_previews = sum(1 for p in paths if is_preview_file_key(p))
        paths = [p for p in paths if not is_preview_file_key(p)]
        if file_paths and not paths:
            # Every file was a preview companion: nothing to count.
            return False
        total = file_count if file_count is not None else len(paths)
        total = max(0, total - skipped_previews)
        total = max(total, len(paths))
        if not paths and total == 0:
            total = 1  # an action on the asset itself (no file path) delivers one file

        viewer = context == CONTEXT_VIEWER
        metric = METRIC_VIEWER_DOWNLOAD if viewer else METRIC_DOWNLOAD
        if not (viewer or dedupe):
            return record_event(metric, database_id, asset_id, user_id,
                                file_paths=paths, file_count=total, delta=1)

        now = time.monotonic()
        window = float(_window_seconds())
        if paths:
            new_paths = [p for p in paths if not _file_window.seen((metric, user_id, database_id, asset_id, p), now)]
        else:
            new_paths = []
            marker = (metric, user_id, database_id, asset_id, "")
            if not _file_window.seen(marker, now):
                new_paths = [""]
        if not new_paths:
            return False
        for p in new_paths:
            _file_window.add((metric, user_id, database_id, asset_id, p), now, window)

        delta = 1
        rows = [p for p in new_paths if p]
        if viewer:
            session = (metric, user_id, database_id, asset_id)
            delta = 0 if _session_window.seen(session, now) else 1
            _session_window.add(session, now, window)
            rows = rows[:_viewer_rows_left(user_id, database_id, asset_id, now, window)]
            _note_rows_written(user_id, database_id, asset_id, len(rows))
        sent = record_event(metric, database_id, asset_id, user_id,
                            file_paths=rows, file_count=len(new_paths), delta=delta)
        return sent
    except Exception as error:
        logger.warning(f"Usage metric download not counted ({type(error).__name__})")
        return False
