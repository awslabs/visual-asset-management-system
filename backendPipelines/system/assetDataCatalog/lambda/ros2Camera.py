# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Camera topics of a ROS 2 bag to an image set: the ``camera`` kind of ``ros2Job``.

A thin handler over ``catalogCameraExtract`` (which holds the decoders, the bounds and the tests of the hostile
inputs). It downloads the source version, runs the extraction with the job's caps and writes through the job's
confined writer, so every object lands under ``.vams-catalog/ros2/<run>/``::

    <topic>-<hash>/frame_<time ns, 19 digits>_<ordinal>.png|jpg
    <topic>-<hash>/thumbnail.png
    camera-extraction-report.json

Request ``params`` (optional): ``topics``, up to 64 exact topic names (default every camera topic).

Mapping to the job's result: a bag that cannot be read is a refusal whose code is the catalog's reason
(``truncatedContainer``, ``unreadableFile``, ``unsupportedVariant``); a run that hit its frame, byte, time or
memory bound is ``capped`` with the cap's name; every other run ``succeeded``, with the counts of skipped frames by
reason in ``stats``. No pixel, message byte or topic name is logged.
"""

import os
from typing import Any, Dict, Optional

import catalogCameraExtract as camera
import catalogExtract
import ros2Job

_CAP_FOR_STOP = {camera.STOP_FRAME_LIMIT: "maxFramesPerRun", camera.STOP_BYTE_LIMIT: "maxBytesPerRun",
                 camera.STOP_TIME_LIMIT: "maxSecondsPerRun", camera.STOP_MEMORY_LIMIT: "memory"}


class _JobSink:
    """The extraction's sink over the job's writer. Every key is a name under the run's folder."""

    def __init__(self, ctx: ros2Job.JobContext) -> None:
        self.ctx = ctx

    def already_present(self, key: str, sha256: str) -> bool:
        return False  # each run writes into its own folder

    def put(self, key: str, data: bytes) -> None:
        try:
            self.ctx.put_output(key, data)
        except ros2Job.CapExceeded as cap:
            if cap.code == "maxSecondsPerRun":
                raise
            raise camera.SinkFull(cap.code) from cap


def _topics(params: Any) -> Optional[frozenset]:
    if params is None:
        return None
    if not isinstance(params, dict) or set(params) - {"topics"}:
        raise ros2Job.JobRefused("paramsInvalid")
    topics = params.get("topics")
    if topics is None:
        return None
    if (not isinstance(topics, list) or not 1 <= len(topics) <= camera.MAX_TOPIC_FILTER
            or any(not isinstance(t, str) or not t or len(t) > camera.TOPIC_NAME_LIMIT or "\x00" in t
                   for t in topics)):
        raise ros2Job.JobRefused("paramsInvalid")
    return frozenset(topics)


@ros2Job.register("camera")
def handler(ctx: ros2Job.JobContext) -> Dict[str, Any]:
    topics = _topics(ctx.request.params)
    lowered = ctx.request.source_key.lower()
    kind = "mcap" if lowered.endswith(".mcap") else "db3" if lowered.endswith((".db3", ".db3.zstd")) else ""
    if not kind:
        raise ros2Job.JobRefused("sourceNotABag")
    ctx.source_size()
    directory = ros2Job.scratch_directory()
    try:
        path, size = ctx.download_source(directory)
        if lowered.endswith(".db3.zstd"):
            # The compressed download and its decompressed copy are on disk at once, so they share one bound:
            # ``_decompress_db3`` lets the copy use only what ``SOURCE_DOWNLOAD_LIMIT`` leaves after the download
            # (at most 100 GiB for both, half the task's 200 GiB ephemeral storage).
            deadline = catalogExtract._Deadline(max(1.0, ctx.deadline.remaining()), catalogExtract.FARGATE_MEMORY_BYTES, 0)
            try:
                path, size = catalogExtract._decompress_db3(
                    path, size, directory, catalogExtract.Limits(max_file_bytes=ros2Job.SOURCE_DOWNLOAD_LIMIT), deadline)
            except (catalogExtract._Skip, catalogExtract._Timeout) as problem:
                raise ros2Job.JobRefused(getattr(problem, "reason", "extractTimeout")) from problem
        limits = camera.CameraLimits(
            max_frames=ctx.caps["maxFramesPerRun"], max_pixels=ctx.caps["maxPixelsPerFrame"],
            max_bytes=ctx.caps["maxBytesPerRun"], max_seconds=max(1.0, ctx.deadline.remaining()),
            memory_bytes=catalogExtract.FARGATE_MEMORY_BYTES, topics=topics)
        report = camera.extract_camera_images(path, size, kind, _JobSink(ctx), "", limits)
    finally:
        ros2Job.remove_directory(directory)
    if report["status"] == camera.STATUS_FAILED:
        raise ros2Job.JobRefused(report["failureReason"] or "unreadableFile")
    if report["stopReason"]:
        raise ros2Job.CapExceeded(_CAP_FOR_STOP[report["stopReason"]])
    return {"framesWritten": report["framesWritten"], "decodedBytes": report["decodedBytes"],
            "skipped": report["skipped"],
            "topics": [{"directory": t["directory"], "frames": t["frames"], "skipped": t["skipped"]}
                       for t in report["topics"]]}
