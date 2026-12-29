# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-topic health statistics of a bag (``.db3``, ``.mcap``, ROS 1 ``.bag``), computed while the messages are read.

For each topic the tracker keeps a handful of integers, in file order of the topic's messages:

- ``message_count``, ``first_time_ns`` and ``last_time_ns`` (the smallest and largest message time);
- ``max_gap_ns``: the largest forward step between two consecutive messages;
- ``out_of_order_count``: messages whose time is earlier than the previous message's, by at most
  ``CLOCK_JUMP_NS``;
- ``clock_jump_count``: steps, forward or backward, larger than ``CLOCK_JUMP_NS`` (a clock reset, or a switch
  between wall-clock and simulation time). A backward jump counts here and not as out of order; a forward jump also
  sets ``max_gap_ns``;
- ``rate_hz``: ``(message_count - 1)`` over the span ``last_time_ns - first_time_ns``, or null for fewer than two
  messages or a zero span.

Nothing here keeps a payload byte or a message: a tracker is seven integers. The document the extraction stores
(``topic_stats`` of the ``file_index`` row) is bounded by ``DOCUMENT_BYTES_LIMIT`` and ``TOPIC_LIMIT``; a bag with
more topics than fit has ``truncated`` set and the rest are left out (the ``topics`` column still lists them).
"""

import json
import os
from typing import Any, Dict, List, Optional

# A step larger than this is a clock jump, not jitter or reordering.
CLOCK_JUMP_NS = 3600 * 1_000_000_000
# Entries in the document, the longest topic name kept, and the document's size.
TOPIC_LIMIT = 1024
TOPIC_NAME_LIMIT = 512
DOCUMENT_BYTES_LIMIT = 48 * 1024
DOCUMENT_VERSION = 1
# The deployment switch (``app.addons.useAssetDataCatalog.ros2.healthStats.enabled``). Absent means on, so a
# function that was not given it (a unit test, an older stack) keeps the statistics.
ENABLED_ENV = "DATA_CATALOG_ROS2_HEALTH_STATS_ENABLED"


def enabled() -> bool:
    return os.environ.get(ENABLED_ENV, "true").strip().lower() != "false"


class TopicTracker:
    __slots__ = ("count", "first", "last", "previous", "max_gap", "out_of_order", "clock_jumps", "transforms_cut")

    def __init__(self) -> None:
        self.count = 0
        self.first: Optional[int] = None
        self.last: Optional[int] = None
        self.previous: Optional[int] = None
        self.max_gap = 0
        self.out_of_order = 0
        self.clock_jumps = 0
        # Messages of a transform topic whose transforms the derived table cut (catalogTransforms).
        self.transforms_cut = 0

    def observe(self, time_ns: int) -> None:
        self.count += 1
        if self.previous is not None:
            step = time_ns - self.previous
            if abs(step) > CLOCK_JUMP_NS:
                self.clock_jumps += 1
                if step > 0 and step > self.max_gap:
                    self.max_gap = step
            elif step < 0:
                self.out_of_order += 1
            elif step > self.max_gap:
                self.max_gap = step
        self.previous = time_ns
        self.first = time_ns if self.first is None else min(self.first, time_ns)
        self.last = time_ns if self.last is None else max(self.last, time_ns)

    def entry(self, topic: str) -> Dict[str, Any]:
        span = (self.last - self.first) if self.first is not None and self.last is not None else 0
        rate = round((self.count - 1) * 1_000_000_000 / span, 6) if self.count > 1 and span > 0 else None
        entry = {"topic": topic, "message_count": self.count, "first_time_ns": self.first,
                 "last_time_ns": self.last, "max_gap_ns": self.max_gap, "out_of_order_count": self.out_of_order,
                 "clock_jump_count": self.clock_jumps, "rate_hz": rate}
        if self.transforms_cut:
            # Only on a transform topic with a cut message, so every other entry keeps its shape.
            entry["transforms_truncated_count"] = self.transforms_cut
        return entry


def document(trackers: Dict[str, TopicTracker]) -> Optional[str]:
    """The JSON text stored in ``file_index.topic_stats``, or None for a file with no tracked topic."""
    if not trackers:
        return None
    entries: List[Dict[str, Any]] = []
    truncated = False
    size = 64
    for topic in sorted(trackers):
        if len(topic) > TOPIC_NAME_LIMIT or len(entries) >= TOPIC_LIMIT:
            truncated = True
            continue
        entry = trackers[topic].entry(topic)
        size += len(json.dumps(entry, separators=(",", ":"))) + 1  # the comma
        if size > DOCUMENT_BYTES_LIMIT:
            truncated = True
            break
        entries.append(entry)
    return json.dumps({"version": DOCUMENT_VERSION, "truncated": truncated, "topics": entries},
                      separators=(",", ":"))
