# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Convert, split and merge ROS 2 bags: the ``conversion`` kind of ``ros2Job``. The output is always MCAP.

``params.operation`` is one of:

* ``convert``: every message of the source bag (MCAP or ``.db3``) to one MCAP file.
* ``split``: the messages that ``topics`` (up to 64 names), ``startNs`` and ``endNs`` (a half-open log-time range)
  select, to one MCAP file, or, with ``segmentSeconds``, to one file per window of that length counted from
  ``startNs`` (else from the first selected message), at most 64 files.
* ``merge``: the source and ``mergeWith`` (1 to 15 more bags of the same asset, each ``{"key", "versionId"}``) in log
  time order to one MCAP file. A topic that two bags describe differently (type, schema or message encoding) is a
  conflict: the job refuses and names the topics (``schemaConflict``), and writes nothing.

What the job guarantees:

* The original is never touched. Outputs are new objects under ``.vams-catalog/ros2/<run>/`` of the asset, which the job's
  grant limits to that folder.
* Message bytes are copied, never parsed or rewritten, so nothing a message says can reach a parser. Schemas are
  copied as bytes (at most 1 MiB each, 8 MiB in all, the catalog's bounds).
* Every output is read back before it is uploaded and its messages are compared with the selection by count and by an
  order-independent hash of topic, log time and data (``MessageDigest``); a mismatch ends the run with
  ``verificationFailed`` and uploads nothing.
* Bounds: input bytes (``maxBytesPerRun``, checked against the sizes before anything is downloaded and against the
  message bytes read), output bytes (the same cap, and 80 GiB so the work directory cannot fill), wall clock
  (``maxSecondsPerRun``), at most 64 segment files.

``.db3`` output is not offered: a SQLite file cannot be written without the native SQLite engine, which this job does
not run next to untrusted bytes. Files: ``converted/<stem>.mcap``, ``split/<stem>-selection.mcap`` or
``split/<stem>-seg<index>-<start ns>.mcap``, ``merged/<stem>-merged.mcap`` and ``index.json``.
"""

import heapq
import json
import os
import re
from typing import Any, Dict, Iterator, List, Optional, Tuple

import ros2BagIO
import ros2Job

OPERATIONS = ("convert", "split", "merge")
MAX_TOPICS = 64
MAX_MERGE_INPUTS = 15
MAX_SEGMENTS = 64
MAX_SEGMENT_SECONDS = 86_400
MAX_NS = 2 ** 63 - 1
OUTPUT_DISK_LIMIT = 80 * 1024 ** 3
CONFLICT_DETAIL_LIMIT = 20


class _Guard:
    """The catalog's deadline object over the job's caps: wall clock from the job's deadline, message bytes read from
    ``maxBytesPerRun``."""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.left = int(ctx.caps["maxBytesPerRun"])

    def check(self) -> None:
        self.ctx.deadline.check()

    def charge(self, size: int) -> None:
        self.left -= size
        if self.left < 0:
            raise ros2Job.CapExceeded("maxBytesPerRun")

    def reset(self) -> None:
        self.left = int(self.ctx.caps["maxBytesPerRun"])


def source_kind(key: str) -> str:
    lowered = key.lower()
    return "mcap" if lowered.endswith(".mcap") else "db3" if lowered.endswith(".db3") else ""


def stem_of(key: str) -> str:
    base = key.rsplit("/", 1)[-1]
    base = re.sub(r"\.(mcap|db3)$", "", base, flags=re.IGNORECASE)
    return re.sub(r"[^A-Za-z0-9_-]+", "-", base).strip("-")[:60] or "bag"


def parse_params(params: Any) -> Dict[str, Any]:
    """Validates ``params`` and returns it normalised. Raises ``JobRefused("paramsInvalid")``."""
    bad = ros2Job.JobRefused("paramsInvalid")
    if not isinstance(params, dict) or params.get("operation") not in OPERATIONS:
        raise bad
    operation = params["operation"]
    allowed = {"operation"}
    if operation == "split":
        allowed |= {"topics", "startNs", "endNs", "segmentSeconds"}
    if operation == "merge":
        allowed |= {"mergeWith"}
    if set(params) - allowed:
        raise bad

    def whole(name: str, low: int, high: int) -> Optional[int]:
        value = params.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise bad
        return value

    parsed: Dict[str, Any] = {"operation": operation, "topics": None, "start": None, "end": None, "segment": None,
                              "merge": []}
    topics = params.get("topics")
    if topics is not None:
        if (not isinstance(topics, list) or not topics or len(topics) > MAX_TOPICS
                or not all(isinstance(t, str) and 0 < len(t) <= 1024 for t in topics)):
            raise bad
        parsed["topics"] = set(topics)
    parsed["start"] = whole("startNs", 0, MAX_NS)
    parsed["end"] = whole("endNs", 1, MAX_NS)
    if parsed["start"] is not None and parsed["end"] is not None and parsed["start"] >= parsed["end"]:
        raise bad
    parsed["segment"] = whole("segmentSeconds", 1, MAX_SEGMENT_SECONDS)
    if operation == "merge":
        merge = params.get("mergeWith")
        if not isinstance(merge, list) or not 1 <= len(merge) <= MAX_MERGE_INPUTS:
            raise bad
        for item in merge:
            if not isinstance(item, dict) or set(item) != {"key", "versionId"}:
                raise bad
        parsed["merge"] = merge
    return parsed


def _selector(parsed: Dict[str, Any]):
    topics, start, end = parsed["topics"], parsed["start"], parsed["end"]

    def keep(topic: ros2BagIO.Topic, log_time: int) -> bool:
        return ((topics is None or topic.name in topics) and (start is None or log_time >= start)
                and (end is None or log_time < end))

    return keep


def _merge_digest(into: ros2BagIO.MessageDigest, other: ros2BagIO.MessageDigest) -> None:
    into.count += other.count
    into.total = (into.total + other.total) & ros2BagIO.MASK
    for name, count in other.per_topic.items():
        into.per_topic[name] = into.per_topic.get(name, 0) + count


class _Streams:
    """The selected messages of every input, in log-time order across inputs (each input in its own file order)."""

    def __init__(self, inputs: List[Tuple[str, int, str]], keep: Any, guard: _Guard, merge: bool):
        self.inputs, self.keep, self.guard, self.merge = inputs, keep, guard, merge
        self.identities: Dict[str, Tuple[Any, ...]] = {}
        self.conflicts: List[str] = []

    def _one(self, path: str, size: int, kind: str) -> Iterator[ros2BagIO.Message]:
        for message in ros2BagIO.iter_bag(path, size, kind, self.guard):
            topic, log_time = message[0], message[1]
            if not self.keep(topic, log_time):
                continue
            if self.merge:
                known = self.identities.setdefault(topic.name, topic.identity())
                if known != topic.identity() and topic.name not in self.conflicts:
                    if len(self.conflicts) < CONFLICT_DETAIL_LIMIT:
                        self.conflicts.append(topic.name[:200])
            yield message

    def __iter__(self) -> Iterator[ros2BagIO.Message]:
        streams = [self._one(*item) for item in self.inputs]
        if len(streams) == 1:
            yield from streams[0]
            return
        yield from heapq.merge(*streams, key=lambda message: message[1])


def _scan(inputs: List[Tuple[str, int, str]], keep: Any, guard: _Guard,
          merge: bool = False) -> Tuple[ros2BagIO.MessageDigest, int, int, List[str]]:
    """First pass: the digest of the selection, its log-time range and, for a merge, the topics two inputs describe
    differently (type, schema or message encoding), so a conflict ends the run before anything is written."""
    digest = ros2BagIO.MessageDigest()
    low, high = MAX_NS, 0
    identities: Dict[str, Tuple[Any, ...]] = {}
    conflicts: List[str] = []
    for path, size, kind in inputs:
        for topic, log_time, _publish, data in ros2BagIO.iter_bag(path, size, kind, guard):
            if keep(topic, log_time):
                if merge:
                    known = identities.setdefault(topic.name, topic.identity())
                    if known != topic.identity() and topic.name not in conflicts \
                            and len(conflicts) < CONFLICT_DETAIL_LIMIT:
                        conflicts.append(topic.name[:200])
                digest.add(topic.name, log_time, data)
                low, high = min(low, log_time), max(high, log_time)
    return digest, low, high, conflicts


@ros2Job.register("conversion")
def handle(ctx: Any) -> Dict[str, Any]:
    parsed = parse_params(ctx.request.params)
    operation = parsed["operation"]
    kinds = [source_kind(ctx.request.source_key)]
    keys: List[Tuple[str, str]] = [(ctx.request.source_key, ctx.request.source_version)]
    for item in parsed["merge"]:
        key, version = ctx.sibling_key(item["key"], item["versionId"])
        keys.append((key, version))
        kinds.append(source_kind(key))
    if not all(kinds):
        raise ros2Job.JobRefused("unsupportedSource")
    cap = int(ctx.caps["maxBytesPerRun"])
    sizes = [int(ctx.client.head_object(Bucket=ctx.request.source_bucket, Key=key, VersionId=version)
                 ["ContentLength"]) for key, version in keys]
    if sum(sizes) > cap:
        raise ros2Job.CapExceeded("maxBytesPerRun")
    if sum(sizes) > ros2Job.SOURCE_DOWNLOAD_LIMIT:
        raise ros2Job.JobRefused("sourceTooLarge")

    directory = ros2Job.scratch_directory()
    try:
        inputs: List[Tuple[str, int, str]] = []
        for index, ((key, version), kind) in enumerate(zip(keys, kinds)):
            path, size = ctx.download_object(key, version, os.path.join(directory, f"in{index}"))
            inputs.append((path, size, kind))
        guard = _Guard(ctx)
        keep = _selector(parsed)
        expected, low, high, conflicts = _scan(inputs, keep, guard, operation == "merge")
        if conflicts:
            raise ros2Job.JobRefused("schemaConflict", {"topics": conflicts})
        if expected.count == 0:
            raise ros2Job.JobRefused("noMessagesSelected")
        guard.reset()

        stem = stem_of(ctx.request.source_key)
        width = parsed["segment"] * 1_000_000_000 if parsed["segment"] else None
        origin = parsed["start"] if parsed["start"] is not None else low
        if width:
            segments = (high - origin) // width + 1
            if segments > MAX_SEGMENTS:
                raise ros2Job.JobRefused("tooManySegments", {"segments": segments, "limit": MAX_SEGMENTS})

        budget = ros2BagIO.Budget(min(cap, OUTPUT_DISK_LIMIT))
        sinks: Dict[int, ros2BagIO.McapSink] = {}
        names: Dict[int, str] = {}

        def sink_for(log_time: int) -> ros2BagIO.McapSink:
            index = (log_time - origin) // width if width else 0
            if index not in sinks:
                if operation == "convert":
                    name = f"converted/{stem}.mcap"
                elif operation == "merge":
                    name = f"merged/{stem}-merged.mcap"
                elif width:
                    name = f"split/{stem}-seg{index:04d}-{origin + index * width}.mcap"
                else:
                    name = f"split/{stem}-selection.mcap"
                names[index] = name
                sinks[index] = ros2BagIO.McapSink(os.path.join(directory, f"out{index}.mcap"), budget)
            return sinks[index]

        streams = _Streams(inputs, keep, guard, operation == "merge")
        try:
            for count, (topic, log_time, publish_time, data) in enumerate(streams):
                if count % 256 == 0:
                    ctx.deadline.check()
                sink_for(log_time).add(topic, log_time, publish_time, data)
            if streams.conflicts:
                raise ros2Job.JobRefused("schemaConflict", {"topics": streams.conflicts})
            sizes_out = {index: sink.close() for index, sink in sinks.items()}
        except ros2BagIO.OutputBudgetExceeded:
            raise ros2Job.CapExceeded("maxBytesPerRun")
        finally:
            for sink in sinks.values():
                sink.abort()

        actual = ros2BagIO.MessageDigest()
        for index in sorted(sinks):
            guard.reset()
            try:
                _merge_digest(actual, ros2BagIO.read_digest(sinks[index].path, sizes_out[index], "mcap", guard))
            except ros2BagIO.BagUnreadable:
                # Our own output: a file we just wrote that cannot be read back is a failed verification, not a
                # problem with the input.
                raise ros2Job.JobRefused("verificationFailed") from None
        if not expected.same_as(actual):
            raise ros2Job.JobRefused("verificationFailed")

        files = []
        for index in sorted(sinks):
            ctx.put_output_file(names[index], sinks[index].path)
            os.remove(sinks[index].path)
            files.append({"name": names[index], "bytes": sizes_out[index], "messages": sinks[index].messages})
        report = {"kind": "conversion", "operation": operation, "run": ctx.request.run,
                  "inputs": [key for key, _ in keys], "messages": expected.count,
                  "perTopic": expected.per_topic, "files": files, "verified": True}
        report_path = os.path.join(directory, "index.json")
        with open(report_path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, separators=(",", ":"))
        ctx.put_output_file("index.json", report_path)
        return {"operation": operation, "messages": expected.count, "files": len(files), "verified": True,
                "inputBytes": sum(sizes)}
    finally:
        ros2Job.remove_directory(directory)
