# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Camera topics of one ROS 2 bag to an image set: one PNG or JPEG per camera message, named by message time, and
one thumbnail per camera topic.

This module is the whole extraction and knows nothing of AWS: it reads a bag in the work directory, hands each
output object to a sink (``put(key, data)``, ``already_present(key, sha256)``), and returns a report. The ``camera``
handler of the ROS 2 batch job (``ros2Camera.py``) is the thin wrapper that downloads the bag, builds the sink over
the job's confined writer and calls ``extract_camera_images``.

Layout under ``output_root`` (a folder of the asset; empty means the sink's own root)::

    <topic>-<hash>/frame_<time ns, 19 digits>_<ordinal in the topic, 6 digits>.png|jpg
    <topic>-<hash>/thumbnail.png
    camera-extraction-report.json

The names depend only on the bag, so a rerun writes the same keys; a sink skips an object that is already there with
the same SHA-256. The report holds no time or other value that changes between runs, so a rerun leaves it as it is. The original bag is never touched.

Bounds (``CameraLimits``): frames written, pixels per frame, decoded bytes and wall-clock seconds of the run, and
the number of camera topics. A frame over the pixel cap, or one that fails a check, is skipped and counted by
reason; the frame, byte and time caps end the run with ``stopReason`` and keep what was written. The report names
counts and reason codes only: no payload byte, and logs of the caller must follow the same rule.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import catalogCameraCdr as cdr
import catalogCameraImages as images
import catalogContainerMessages
import catalogExtract

REPORT_NAME = "camera-extraction-report.json"
REPORT_VERSION = 1
TOPIC_LIMIT = 256
TOPIC_NAME_LIMIT = 512

STATUS_COMPLETE = "complete"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STOP_FRAME_LIMIT = "frameLimit"
STOP_BYTE_LIMIT = "byteLimit"
STOP_TIME_LIMIT = "timeLimit"
STOP_MEMORY_LIMIT = "memoryLimit"
REASON_TOPIC_LIMIT = "topicLimit"
MAX_TOPIC_FILTER = 64
REASON_BAD_TIMESTAMP = "badTimestamp"

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True)
class CameraLimits:
    max_frames: int = 10_000
    max_pixels: int = 33_177_600
    max_bytes: int = 10 * 1024 ** 3
    max_seconds: float = 3600.0
    max_topics: int = TOPIC_LIMIT
    # A ceiling on the process's resident memory, checked between messages; 0 turns it off.
    memory_bytes: int = 0
    # Only these topics (exact names) are extracted; None means every camera topic.
    topics: Optional[frozenset] = None


class SinkFull(Exception):
    """Raised by a sink that cannot take another object because its own byte cap is reached. The run ends
    ``partial`` with ``stopReason`` ``byteLimit`` and keeps what was written."""


def _join(*parts: str) -> str:
    return "/".join(part for part in parts if part)


def topic_directory(topic: str) -> str:
    """A folder name for a topic: its characters outside ``A-Za-z0-9_-`` become ``_``, at most 48 of them, and the
    first eight hex digits of the topic's SHA-256 keep two topics that sanitise alike apart. Never empty, never a
    path segment such as ``..``."""
    base = _UNSAFE.sub("_", topic.strip("/")).strip("_")[:48] or "topic"
    return base + "-" + hashlib.sha256(topic.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def frame_name(time_ns: int, ordinal: int, extension: str) -> str:
    return "frame_%019d_%06d.%s" % (time_ns, ordinal, extension)


class MemorySink:
    """A sink that keeps objects in a dict (tests, and a dry run)."""

    def __init__(self) -> None:
        self.objects: Dict[str, bytes] = {}

    def already_present(self, key: str, sha256: str) -> bool:
        data = self.objects.get(key)
        return data is not None and hashlib.sha256(data).hexdigest() == sha256

    def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data


@dataclass
class _Topic:
    directory: str
    type: str
    messages: int = 0
    frames: int = 0
    skipped: Dict[str, int] = field(default_factory=dict)
    thumbnail: bool = False
    first_time_ns: Optional[int] = None
    last_time_ns: Optional[int] = None


def _count(table: Dict[str, int], reason: str) -> None:
    table[reason] = table.get(reason, 0) + 1


def extract_camera_images(path: str, size: int, kind: str, sink: Any, output_root: str, limits: CameraLimits
                          ) -> Dict[str, Any]:
    """Extract the camera topics of the bag at ``path`` (``kind`` ``mcap`` or ``db3``). Returns the report, which is
    also written to the sink as ``<output_root>/camera-extraction-report.json``."""
    deadline = catalogExtract._Deadline(limits.max_seconds, limits.memory_bytes, 0)
    topics: Dict[str, _Topic] = {}
    skipped: Dict[str, int] = {}
    written = 0
    decoded_bytes = 0
    status, stop, failure = STATUS_COMPLETE, None, None
    try:
        for topic, camera_type, time_ns, data in catalogContainerMessages.iter_camera_messages(
                path, size, kind, deadline):
            if limits.topics is not None and topic not in limits.topics:
                continue
            state = topics.get(topic)
            if state is None:
                if len(topics) >= limits.max_topics or len(topic) > TOPIC_NAME_LIMIT:
                    _count(skipped, REASON_TOPIC_LIMIT)
                    continue
                state = topics[topic] = _Topic(topic_directory(topic), camera_type)
            ordinal = state.messages
            state.messages += 1
            if written >= limits.max_frames:
                status, stop = STATUS_PARTIAL, STOP_FRAME_LIMIT
                break
            deadline.check()
            if time_ns < 0:
                _count(state.skipped, REASON_BAD_TIMESTAMP)
                continue
            try:
                frame = _decode(data, camera_type, limits.max_pixels)
            except (cdr.CameraMessageError, images.FrameSkipped) as skip:
                _count(state.skipped, skip.reason)
                continue
            if decoded_bytes + frame.charged_bytes > limits.max_bytes:
                status, stop = STATUS_PARTIAL, STOP_BYTE_LIMIT
                break
            decoded_bytes += frame.charged_bytes
            _write(sink, _join(output_root, state.directory, frame_name(time_ns, ordinal, frame.extension)),
                   images.encode(frame))
            written += 1
            state.frames += 1
            state.first_time_ns = time_ns if state.first_time_ns is None else min(state.first_time_ns, time_ns)
            state.last_time_ns = time_ns if state.last_time_ns is None else max(state.last_time_ns, time_ns)
            if not state.thumbnail:
                _write(sink, _join(output_root, state.directory, "thumbnail.png"),
                       images.thumbnail_png(frame.image))
                state.thumbnail = True
    except catalogExtract._Timeout:
        status, stop = STATUS_PARTIAL, STOP_TIME_LIMIT
    except SinkFull:
        status, stop = STATUS_PARTIAL, STOP_BYTE_LIMIT
    except (catalogExtract._Skip, catalogContainerMessages.ContainerUnreadable) as error:
        # The deadline's memory ceiling raises the catalog's limit reason; every other reason is a bag problem.
        if error.reason == catalogExtract.REASON_EXTRACT_LIMIT_EXCEEDED and limits.memory_bytes:
            status, stop = STATUS_PARTIAL, STOP_MEMORY_LIMIT
        else:
            status, failure = STATUS_FAILED, error.reason
    report = _report(status, stop, failure, topics, skipped, written, decoded_bytes, limits)
    try:
        _write(sink, _join(output_root, REPORT_NAME),
               json.dumps(report, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    except SinkFull:
        pass  # the caller still has the report this function returns
    return report


def _decode(data: bytes, camera_type: str, max_pixels: int) -> "images.Frame":
    if camera_type == cdr.TYPE_IMAGE:
        return images.decode_raw(data, cdr.parse_image(data), max_pixels)
    return images.decode_compressed(data, cdr.parse_compressed_image(data), max_pixels)


def _write(sink: Any, key: str, data: bytes) -> None:
    digest = hashlib.sha256(data).hexdigest()
    if not sink.already_present(key, digest):
        sink.put(key, data)


def _report(status: str, stop: Optional[str], failure: Optional[str], topics: Dict[str, _Topic],
            skipped: Dict[str, int], written: int, decoded_bytes: int, limits: CameraLimits
            ) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = [
        {"topic": name, "directory": state.directory, "type": state.type, "messages": state.messages,
         "frames": state.frames, "skipped": dict(sorted(state.skipped.items())), "thumbnail": state.thumbnail,
         "firstTimeNs": state.first_time_ns, "lastTimeNs": state.last_time_ns}
        for name, state in sorted(topics.items())]
    return {"version": REPORT_VERSION, "status": status, "stopReason": stop, "failureReason": failure,
            "framesWritten": written, "decodedBytes": decoded_bytes,
            "skipped": dict(sorted(skipped.items())),
            "limits": {"maxFrames": limits.max_frames, "maxPixels": limits.max_pixels,
                       "maxBytes": limits.max_bytes, "maxSeconds": limits.max_seconds},
            "topics": entries}
