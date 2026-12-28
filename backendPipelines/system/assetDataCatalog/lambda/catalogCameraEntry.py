# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AWS Batch (Fargate) entry of the camera extractor: a thin wrapper around ``catalogCameraExtract``.

The Batch job definition and its wiring belong to the isolated batch compute (#3184). This module fixes only the
contract the job runs to:

- ``CATALOG_CAMERA_REQUEST_S3_URI``: a JSON object in the auxiliary bucket under ``pipelines/``::
  ``{"bucketName", "objectKey", "versionId", "relativeFileKey", "outputPrefix"}``. ``objectKey`` is the bag's key,
  ``outputPrefix`` the asset's root key prefix (ending in ``/``) under which ``ros2-camera/...`` is written.
- ``CATALOG_CAMERA_RESULT_S3_URI``: where the report is also written (auxiliary bucket, ``pipelines/``).
- the caps, from the ``ros2.cameraExtraction`` configuration (``assetDataCatalogRos2CameraEnvironment``):
  ``CATALOG_CAMERA_MAX_FRAMES``, ``CATALOG_CAMERA_MAX_PIXELS``, ``CATALOG_CAMERA_MAX_BYTES``,
  ``CATALOG_CAMERA_MAX_SECONDS``; and ``CATALOG_CAMERA_MAX_BAG_BYTES`` (the largest bag downloaded).

The job exits 0 when a report was written, whatever its status, and 1 on an error (a transient read or write error
included), so Batch retries it. Logs carry counts and reason codes only.
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
from typing import Any, Dict

import catalogClients
import catalogCameraExtract as camera
import catalogExtract
import manifestHelper
from customLogging.logger import safeLogger

logger = safeLogger(service="CatalogCameraEntry")

AUXILIARY_BUCKET_NAME = os.environ.get("ASSET_AUXILIARY_BUCKET_NAME", "")
SHA256_METADATA = "vams-sha256"
DEFAULT_MAX_BAG_BYTES = 64 * 1024 ** 3


class RequestInvalid(Exception):
    pass


class S3Sink:
    """Writes the image set into the asset's bucket. An object that already holds the same bytes (its SHA-256 is kept
    in the object's metadata) is not written again, so a rerun adds no version."""

    def __init__(self, s3: Any, bucket: str) -> None:
        self.s3, self.bucket = s3, bucket

    def already_present(self, key: str, sha256: str) -> bool:
        try:
            head = self.s3.head_object(Bucket=self.bucket, Key=key)
        except Exception:  # noqa: BLE001 - a missing key (404) and any read error both mean "write it"
            return False
        return (head.get("Metadata") or {}).get(SHA256_METADATA) == sha256

    def put(self, key: str, data: bytes) -> None:
        content_type = "application/json" if key.endswith(".json") else (
            "image/jpeg" if key.endswith(".jpg") else "image/png")
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type,
                           Metadata={SHA256_METADATA: hashlib.sha256(data).hexdigest()})


def limits_from_environment(environ: Dict[str, str]) -> camera.CameraLimits:
    defaults = camera.CameraLimits()

    def number(name: str, default):
        raw = environ.get(name)
        if raw in (None, ""):
            return default
        try:
            value = int(raw)
        except ValueError:
            raise RequestInvalid("a camera cap is not a whole number") from None
        if value < 1:
            raise RequestInvalid("a camera cap is below 1")
        return value

    return camera.CameraLimits(
        max_frames=number("CATALOG_CAMERA_MAX_FRAMES", defaults.max_frames),
        max_pixels=number("CATALOG_CAMERA_MAX_PIXELS", defaults.max_pixels),
        max_bytes=number("CATALOG_CAMERA_MAX_BYTES", defaults.max_bytes),
        max_seconds=float(number("CATALOG_CAMERA_MAX_SECONDS", int(defaults.max_seconds))),
        memory_bytes=catalogExtract.FARGATE_MEMORY_BYTES)


def _aux_location(uri: str):
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if not AUXILIARY_BUCKET_NAME or bucket != AUXILIARY_BUCKET_NAME or not key.startswith("pipelines/"):
        raise RequestInvalid("the job's object is not under the auxiliary bucket")
    return bucket, key


def run_request(s3: Any, request: Dict[str, Any], limits: camera.CameraLimits, max_bag_bytes: int,
                workdir: str) -> Dict[str, Any]:
    """Download the bag, extract its camera topics into the asset and return the report."""
    for name in ("bucketName", "objectKey", "versionId", "relativeFileKey", "outputPrefix"):
        if not isinstance(request.get(name), str) or not request[name]:
            raise RequestInvalid("the request lacks " + name)
    prefix = request["outputPrefix"]
    if not prefix.endswith("/") or ".." in prefix.split("/"):
        raise RequestInvalid("the output prefix is not a folder key")
    relative = request["relativeFileKey"]
    lowered = relative.lower()
    kind = "mcap" if lowered.endswith(".mcap") else "db3" if lowered.endswith((".db3", ".db3.zstd")) else ""
    if not kind:
        raise RequestInvalid("the file is not an MCAP or ROS 2 bag")
    deadline = catalogExtract._Deadline(limits.max_seconds, limits.memory_bytes, 0)
    path = os.path.join(workdir, "source")
    try:
        size, _digest = catalogExtract._download(s3, request["bucketName"], request["objectKey"],
                                                 request["versionId"], path, max_bag_bytes, deadline,
                                                 catalogExtract.REASON_FILE_TOO_LARGE_FOR_EXTRACTOR)
        if lowered.endswith(".db3.zstd"):
            path, size = catalogExtract._decompress_db3(
                path, size, workdir, catalogExtract.Limits(max_file_bytes=max_bag_bytes), deadline)
    except (catalogExtract._Skip, catalogExtract._Timeout) as problem:
        reason = getattr(problem, "reason", "extractTimeout")
        return {"version": camera.REPORT_VERSION, "status": camera.STATUS_FAILED, "stopReason": None,
                "failureReason": reason, "framesWritten": 0, "topics": []}
    sink = S3Sink(s3, request["bucketName"])
    return camera.extract_camera_images(path, size, kind, sink, prefix + camera.output_root_for(relative),
                                        limits)


def main() -> int:
    try:
        s3 = catalogClients.client("s3")
        request_bucket, request_key = _aux_location(os.environ["CATALOG_CAMERA_REQUEST_S3_URI"])
        result_bucket, result_key = _aux_location(os.environ["CATALOG_CAMERA_RESULT_S3_URI"])
        request = json.loads(s3.get_object(Bucket=request_bucket, Key=request_key)["Body"].read())
        limits = limits_from_environment(dict(os.environ))
        max_bag = int(os.environ.get("CATALOG_CAMERA_MAX_BAG_BYTES") or DEFAULT_MAX_BAG_BYTES)
        workdir = tempfile.mkdtemp(prefix="catalog-camera-", dir=os.environ.get("CATALOG_WORK_ROOT") or None)
        try:
            report = run_request(s3, request, limits, max_bag, workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        s3.put_object(Bucket=result_bucket, Key=result_key, ContentType="application/json",
                      Body=json.dumps(report, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        logger.info("Extracted camera topics", status=report["status"], stopReason=report.get("stopReason") or "",
                    failureReason=report.get("failureReason") or "", frames=report.get("framesWritten", 0),
                    topics=len(report.get("topics") or []))
        return 0
    except Exception:  # noqa: BLE001 - every failure ends the job with status 1; the type is logged
        logger.exception("The camera extraction failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
