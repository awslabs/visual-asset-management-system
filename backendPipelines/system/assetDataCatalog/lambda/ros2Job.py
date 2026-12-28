# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AWS Batch (Fargate) entry of the ROS 2 compute sub-features (``CATALOG_RUN_MODE=ros2``).

One job runs one *kind* of work on one source file version: ``camera`` (camera topics to an image set),
``pointCloud`` (PointCloud2 topics to a point cloud), ``conversion`` (``.db3`` and ``.mcap`` conversion, split and
merge) or ``rangeRead`` (a bag above the whole-file bound, read by S3 range). This module is the shared frame. It
validates the request, bounds the work and confines every write; a kind's code is a *handler* registered for it.

Contract (the submitter and the handlers rely on it):

* ``CATALOG_ROS2_JOB_S3_URI``: the job request, JSON, under the auxiliary bucket's ``pipelines/`` prefix::

      {"kind": "camera", "run": "r-1", "databaseId": "db", "assetId": "a1",
       "source": {"bucket": "b", "key": "base/a1/bag.mcap", "versionId": "v"},
       "outputBucket": "b", "outputPrefix": "base/a1/catalog/ros2/r-1/",
       "caps": {"maxFramesPerRun": 100}, "params": {...}}

  ``params`` is the kind's own options; the handler validates them (``ros2Camera``: ``topics``; ``ros2PointCloud``: ``topics`` and
  ``intervalSeconds``; ``ros2Conversion``: ``operation`` and its options). A refusal may carry ``detail`` in the result.

  ``source.key`` must lie in the same asset folder as ``outputPrefix``, whose last three segments are
  ``catalog``, ``ros2`` and the run id. ``source.versionId`` is required: a read names the version it was planned
  on. ``caps`` may only lower the deployment's caps.
* ``CATALOG_RESULT_S3_URI``: the result, JSON, same prefix: ``{"status": "succeeded" | "failed" | "capped",
  "reason": <code>, "kind", "run", "outputs": [{"key", "bytes"}], "stats": {...}}``. The job exits 0 for every
  outcome it records, including ``failed`` and ``capped``; it exits 1 only when it could not read the request or
  write the result, so the submitter's error path (Batch state ``FAILED``) sees a job with no result.
* The deployment's caps and the kinds that are on come from ``CATALOG_ROS2_*`` variables
  (``infra/config/addon/assetDataCatalogRos2Config.ts``, ``ROS2_JOB_ENVIRONMENT``). A kind with no variables is
  off and is refused with ``kindNotEnabled``.
* A handler is ``handler(ctx) -> dict`` (stats), registered with ``register(kind)`` in a module listed in
  ``HANDLER_MODULES``. ``ctx.deadline.check()`` must be called between units of work; ``ctx.put_output(name, body)``
  and ``ctx.put_output_file(name, path)`` are the only ways to write; ``ctx.open_source()`` and
  ``ctx.download_source(directory)`` (whole version, at most ``SOURCE_DOWNLOAD_LIMIT``) are the only ways to read
  the source. A cap that is hit raises ``CapExceeded`` and the job records ``capped``.
* No payload byte, topic name or file name is logged: logs carry the kind, the run id and a reason code.
"""

import importlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import catalogClients
import manifestHelper
from customLogging.logger import safeLogger

logger = safeLogger(service="Ros2Job")

KINDS = ("camera", "pointCloud", "conversion", "rangeRead")

# Per kind: the cap names the job takes, with the environment variable each deployment cap is read from. Kept in
# step with ROS2_JOB_ENVIRONMENT in assetDataCatalogRos2Config.ts (a test compares them).
CAP_ENVIRONMENT: Dict[str, Dict[str, str]] = {
    "camera": {
        "maxFramesPerRun": "CATALOG_ROS2_CAMERA_MAX_FRAMES",
        "maxPixelsPerFrame": "CATALOG_ROS2_CAMERA_MAX_PIXELS",
        "maxBytesPerRun": "CATALOG_ROS2_CAMERA_MAX_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_CAMERA_MAX_SECONDS",
    },
    "pointCloud": {
        "maxPointsPerCloud": "CATALOG_ROS2_POINTCLOUD_MAX_POINTS",
        "maxCloudsPerRun": "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS",
        "maxBytesPerRun": "CATALOG_ROS2_POINTCLOUD_MAX_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS",
    },
    "conversion": {
        "maxBytesPerRun": "CATALOG_ROS2_CONVERSION_MAX_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_CONVERSION_MAX_SECONDS",
    },
    "rangeRead": {
        "maxBagBytes": "CATALOG_ROS2_RANGEREADS_MAX_BAG_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_RANGEREADS_MAX_SECONDS",
    },
}

# The modules that register a kind's handler, imported once at start. A kind whose module is absent has no handler.
HANDLER_MODULES: Tuple[str, ...] = ("ros2Camera", "ros2PointCloud", "ros2Conversion")

RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
OUTPUT_NAME = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,3}\Z")
MAX_REQUEST_BYTES = 64 * 1024
MAX_OUTPUTS = 200_000
# The largest source a job downloads whole: Fargate's ephemeral storage (200 GiB) less room for the output and the
# decompressed copy a handler may make. A larger bag is the range reader's work, not a whole download.
SOURCE_DOWNLOAD_LIMIT = 100 * 1024 ** 3
DOWNLOAD_CHUNK = 8 * 1024 * 1024


class JobRefused(Exception):
    """The request is not acceptable. ``code`` is the reason recorded in the result."""

    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class CapExceeded(Exception):
    """A deployment or request cap was reached. ``code`` names it (for example ``maxFramesPerRun``)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Deadline:
    """The wall-clock cap of one run, from ``maxSecondsPerRun``. ``check()`` raises ``CapExceeded``."""

    seconds: int
    started: float = field(default_factory=time.monotonic)

    def remaining(self) -> float:
        return self.seconds - (time.monotonic() - self.started)

    def check(self) -> None:
        if self.remaining() <= 0:
            raise CapExceeded("maxSecondsPerRun")


def deployment_caps(kind: str, environ: Optional[Dict[str, str]] = None) -> Optional[Dict[str, int]]:
    """The deployment's caps for ``kind``, or None when the kind is off. A kind that is listed but has a missing or
    non-numeric cap variable is off too: a half-configured job must not run unbounded."""
    environ = os.environ if environ is None else environ
    enabled = [part for part in environ.get("CATALOG_ROS2_ENABLED_KINDS", "").split(",") if part]
    if kind not in KINDS or kind not in enabled:
        return None
    caps: Dict[str, int] = {}
    for name, variable in CAP_ENVIRONMENT[kind].items():
        raw = environ.get(variable, "")
        if not re.fullmatch(r"[0-9]{1,18}", raw) or int(raw) < 1:
            return None
        caps[name] = int(raw)
    return caps


def effective_caps(deployment: Dict[str, int], requested: Any) -> Dict[str, int]:
    """The deployment's caps, lowered by the request's. A request can only lower a cap; a larger, unknown,
    non-integer or boolean value is refused."""
    if requested is None:
        return dict(deployment)
    if not isinstance(requested, dict):
        raise JobRefused("capsInvalid")
    caps = dict(deployment)
    for name, value in requested.items():
        if name not in deployment or isinstance(value, bool) or not isinstance(value, int):
            raise JobRefused("capsInvalid")
        if value < 1 or value > deployment[name]:
            raise JobRefused("capAboveDeployment")
        caps[name] = value
    return caps


@dataclass(frozen=True)
class JobRequest:
    kind: str
    run: str
    database_id: str
    asset_id: str
    source_bucket: str
    source_key: str
    source_version: str
    output_bucket: str
    output_prefix: str
    requested_caps: Any
    params: Any = None


def _text(value: Any, limit: int = 1024) -> str:
    if not isinstance(value, str) or not value or len(value) > limit or "\x00" in value:
        raise JobRefused("requestInvalid")
    return value


def _clean_key(value: Any) -> str:
    """An S3 key with no empty, ``.`` or ``..`` segment, no leading slash and no control character."""
    key = _text(value)
    if key.startswith("/") or any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise JobRefused("keyInvalid")
    if any(part in ("", ".", "..") for part in key.rstrip("/").split("/")):
        raise JobRefused("keyInvalid")
    return key


def parse_request(document: Any) -> JobRequest:
    """Validates the request document. Everything that can place a read or a write is checked here."""
    if not isinstance(document, dict):
        raise JobRefused("requestInvalid")
    kind = document.get("kind")
    if kind not in KINDS:
        raise JobRefused("kindUnknown")
    run = document.get("run")
    if not isinstance(run, str) or not RUN_ID.match(run):
        raise JobRefused("runInvalid")
    source = document.get("source")
    if not isinstance(source, dict):
        raise JobRefused("requestInvalid")
    source_key = _clean_key(source.get("key"))
    version = _text(source.get("versionId"), 256)
    if version == "null":
        raise JobRefused("versionRequired")
    output_prefix = _clean_key(document.get("outputPrefix"))
    parts = output_prefix.rstrip("/").split("/")
    if not output_prefix.endswith("/") or len(parts) < 4 or parts[-3:-1] != ["catalog", "ros2"] or parts[-1] != run:
        raise JobRefused("outputPrefixInvalid")
    asset_folder = "/".join(parts[:-3]) + "/"
    if not source_key.startswith(asset_folder) or source_key.startswith(output_prefix):
        raise JobRefused("sourceOutsideAsset")
    return JobRequest(
        kind=kind, run=run, database_id=_text(document.get("databaseId"), 256),
        asset_id=_text(document.get("assetId"), 256), source_bucket=_text(source.get("bucket"), 256),
        source_key=source_key, source_version=version, output_bucket=_text(document.get("outputBucket"), 256),
        output_prefix=output_prefix, requested_caps=document.get("caps"), params=document.get("params"))


class JobContext:
    """What a handler gets: the request, the effective caps, the deadline, a bounded reader and a confined writer."""

    def __init__(self, client: Any, request: JobRequest, caps: Dict[str, int], deadline: Deadline):
        self.client = client
        self.request = request
        self.caps = caps
        self.deadline = deadline
        self.outputs: List[Dict[str, Any]] = []
        self.bytes_written = 0

    def source_size(self) -> int:
        """The size of the source version, from a head request; a source above a cap is refused before any read."""
        head = self.client.head_object(Bucket=self.request.source_bucket, Key=self.request.source_key,
                                       VersionId=self.request.source_version)
        size = int(head["ContentLength"])
        for name in ("maxBagBytes",):
            if name in self.caps and size > self.caps[name]:
                raise CapExceeded(name)
        return size

    def open_source(self, start: Optional[int] = None, end: Optional[int] = None) -> Any:
        """The streaming body of the source version, optionally a byte range (inclusive ``end``)."""
        self.deadline.check()
        args: Dict[str, Any] = {"Bucket": self.request.source_bucket, "Key": self.request.source_key,
                                "VersionId": self.request.source_version}
        if start is not None:
            args["Range"] = f"bytes={int(start)}-{'' if end is None else int(end)}"
        return self.client.get_object(**args)["Body"]

    def download_source(self, directory: str, limit: int = SOURCE_DOWNLOAD_LIMIT) -> Tuple[str, int]:
        """Downloads the source version into ``directory`` and returns ``(path, size)``. A source above ``limit`` is
        refused (``sourceTooLarge``) before the first byte is read, and the stream is cut at ``limit`` whatever the
        head request said. The file name is fixed, never taken from the key."""
        return self.download_object(self.request.source_key, self.request.source_version,
                                    os.path.join(directory, "source"), limit)

    def sibling_key(self, key: Any, version: Any) -> Tuple[str, str]:
        """A further source of the same asset (a merge input), validated like the main source: a clean key inside the
        asset's folder and outside the run's output folder, with a version."""
        key = _clean_key(key)
        version = _text(version, 256)
        folder = "/".join(self.request.output_prefix.rstrip("/").split("/")[:-3]) + "/"
        if version == "null":
            raise JobRefused("versionRequired")
        if not key.startswith(folder) or key.startswith(self.request.output_prefix):
            raise JobRefused("sourceOutsideAsset")
        return key, version

    def download_object(self, key: str, version: str, path: str, limit: int = SOURCE_DOWNLOAD_LIMIT) -> Tuple[str, int]:
        """Downloads one version of an object of the source bucket to ``path`` (see ``download_source``)."""
        self.deadline.check()
        head = self.client.head_object(Bucket=self.request.source_bucket, Key=key, VersionId=version)
        size = int(head["ContentLength"])
        if size > limit:
            raise JobRefused("sourceTooLarge")
        written = 0
        body = self.client.get_object(Bucket=self.request.source_bucket, Key=key, VersionId=version)["Body"]
        try:
            with open(path, "wb") as handle:
                while True:
                    self.deadline.check()
                    chunk = body.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > min(size, limit):
                        raise JobRefused("sourceChanged")
                    handle.write(chunk)
        finally:
            body.close()
        if written != size:
            raise JobRefused("sourceChanged")
        return path, size

    def put_output_file(self, name: str, path: str) -> str:
        """Writes the file at ``path`` under the run's output folder (multipart for a large one), with the same
        name rules and byte cap as ``put_output``."""
        self.deadline.check()
        self._check_output_name(name)
        size = os.path.getsize(path)
        self._count_output(size)
        key = self.request.output_prefix + name
        self.client.upload_file(path, self.request.output_bucket, key, ExtraArgs={"ACL": "bucket-owner-full-control"})
        self.bytes_written += size
        self.outputs.append({"key": key, "bytes": size})
        return key

    @staticmethod
    def _check_output_name(name: str) -> None:
        if not isinstance(name, str) or not OUTPUT_NAME.match(name) or any(p in (".", "..") for p in name.split("/")):
            raise JobRefused("outputNameInvalid")

    def _count_output(self, size: int) -> None:
        if len(self.outputs) >= MAX_OUTPUTS:
            raise CapExceeded("maxOutputs")
        cap = self.caps.get("maxBytesPerRun")
        if cap is not None and self.bytes_written + size > cap:
            raise CapExceeded("maxBytesPerRun")

    def put_output(self, name: str, body: bytes) -> str:
        """Writes one object under the run's output folder and counts it against the byte cap. ``name`` is one to
        four ``/``-separated segments of letters, digits, ``.``, ``_`` and ``-``, none of them ``.`` or ``..``."""
        self.deadline.check()
        self._check_output_name(name)
        self._count_output(len(body))
        key = self.request.output_prefix + name
        self.client.put_object(Bucket=self.request.output_bucket, Key=key, Body=body,
                               ACL="bucket-owner-full-control")
        self.bytes_written += len(body)
        self.outputs.append({"key": key, "bytes": len(body)})
        return key


Handler = Callable[[JobContext], Dict[str, Any]]
HANDLERS: Dict[str, Handler] = {}


def register(kind: str) -> Callable[[Handler], Handler]:
    """Registers the handler of ``kind``; a module of ``HANDLER_MODULES`` calls it at import."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind}")

    def wrap(handler: Handler) -> Handler:
        HANDLERS[kind] = handler
        return handler

    return wrap


def run_request(client: Any, document: Any, environ: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Runs one request and returns the result document. Refusals and caps are recorded, never raised."""
    kind = document.get("kind") if isinstance(document, dict) else None
    run = document.get("run") if isinstance(document, dict) else None
    result: Dict[str, Any] = {"kind": kind if kind in KINDS else None, "run": run if isinstance(run, str)
                              and RUN_ID.match(run) else None, "outputs": [], "stats": {}}
    ctx: Optional[JobContext] = None
    try:
        request = parse_request(document)
        deployment = deployment_caps(request.kind, environ)
        if deployment is None:
            raise JobRefused("kindNotEnabled")
        handler = HANDLERS.get(request.kind)
        if handler is None:
            raise JobRefused("handlerNotAvailable")
        caps = effective_caps(deployment, request.requested_caps)
        ctx = JobContext(client, request, caps, Deadline(caps["maxSecondsPerRun"]))
        result["stats"] = handler(ctx) or {}
        result.update(status="succeeded", reason="")
    except JobRefused as refusal:
        result.update(status="failed", reason=refusal.code)
        if refusal.detail is not None:
            result["detail"] = refusal.detail
    except CapExceeded as cap:
        result.update(status="capped", reason=cap.code)
    except Exception as error:  # noqa: BLE001 - a handler fault is recorded by type only, never by message
        result.update(status="failed", reason="handlerError", errorType=type(error).__name__)
    if ctx is not None:
        result["outputs"] = ctx.outputs
    return result


def _aux_location(uri: str) -> Tuple[str, str]:
    """The auxiliary bucket and key of a job object; it must lie under the bucket's ``pipelines/`` prefix. This
    module does not import ``extractFile``: it needs none of the tabular libraries that module loads."""
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if not bucket or bucket != os.environ.get("ASSET_AUXILIARY_BUCKET_NAME") or not key.startswith("pipelines/"):
        raise ValueError("the job's object is not under the auxiliary bucket")
    return bucket, key


def scratch_directory() -> str:
    """A private work directory under ``CATALOG_WORK_ROOT`` (default ``/tmp``); the caller removes it."""
    root = os.environ.get("CATALOG_WORK_ROOT") or tempfile.gettempdir()
    return tempfile.mkdtemp(prefix="ros2job-", dir=root)


def remove_directory(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def load_handlers() -> None:
    for module in HANDLER_MODULES:
        importlib.import_module(module)


def main() -> int:
    try:
        client = catalogClients.client("s3")
        job_bucket, job_key = _aux_location(os.environ["CATALOG_ROS2_JOB_S3_URI"])
        result_bucket, result_key = _aux_location(os.environ["CATALOG_RESULT_S3_URI"])
        body = client.get_object(Bucket=job_bucket, Key=job_key)["Body"].read(MAX_REQUEST_BYTES + 1)
        if len(body) > MAX_REQUEST_BYTES:
            raise ValueError("request too large")
        try:
            document = json.loads(body)
        except ValueError:
            document = None
        load_handlers()
        result = run_request(client, document)
        client.put_object(Bucket=result_bucket, Key=result_key,
                          Body=json.dumps(result, separators=(",", ":")).encode("utf-8"),
                          ContentType="application/json")
        logger.info("Ran one ROS 2 job", kind=result.get("kind"), run=result.get("run"),
                    status=result["status"], reason=result.get("reason", ""))
        return 0
    except Exception:  # noqa: BLE001 - no result could be written: the job fails and the submitter's error path runs
        logger.exception("The ROS 2 job failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
