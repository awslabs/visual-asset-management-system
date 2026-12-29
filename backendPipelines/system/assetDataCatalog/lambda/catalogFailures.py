#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Failed-file markers : when a planned file is not catalogued,
the commit records a ``FAILED#{sha1(path)}#{version}`` marker so the plan stops planning an unchanged file that
keeps failing, without making a failure permanent when the environment, not the file, caused it.

A marker records the failure's reason and kind, the attempts, how many retries failed on a fresh invocation, the
schema hash, the content identity, the extractor's code version and the active limits, and an ``expiresAt``
(the catalog-state table's TTL attribute) seven days out. The plan treats a marker as **stale** (the file is
planned again) when it expired, when the extractor code or the limits changed since, or when the same version was
catalogued after it. A fresh marker is **final** (the file is left out as ``previouslyFailed``) only when:

* ``data``: the file itself cannot be read the way its table needs (``schemaIncompatible``);
* ``limit``: the file is above a configured size bound (``fileTooLargeForLambda``, ``fileTooLargeForExtractor``),
  until the limits change;
* ``resource``: a time or memory bound ended the item (``extractTimeout``, ``extractLimitExceeded``,
  ``fargateJobFailed``): only after a retry failed on a fresh invocation (a cold Lambda or a Fargate job;
  ``freshRetryFailures``), or after ``FAILED_ATTEMPTS_MAX`` attempts, so a warm container's leftovers never make it
  final on their own;
* ``naming`` (``inPlaceHeaderMismatch``, an ``inPlace`` CSV header that no longer names the table's columns in
  order): never; the file is planned again by every run until the header or the schema is corrected;
* ``transient`` (any other reason, such as ``extractError``): after ``FAILED_ATTEMPTS_MAX`` attempts.

An asset keeps at most ``FAILED_MARKERS_MAX`` markers: beyond it the commit writes none and counts the rest (by
reason) for the ``ASSET`` record, and those files are planned normally. The plan reads at most that many.
"""

import hashlib
import json
import os
from typing import Any, Dict, Iterable, Optional

FAILED_MARKER_TTL_SECONDS = 7 * 24 * 3600
FAILED_MARKERS_MAX = 1000
FAILED_ATTEMPTS_MAX = 3

KIND_DATA = "data"
KIND_LIMIT = "limit"
KIND_RESOURCE = "resource"
KIND_TRANSIENT = "transient"
KIND_NAMING = "naming"
DATA_FAILURES = ("schemaIncompatible",)
NAMING_FAILURES = ("inPlaceHeaderMismatch",)
LIMIT_FAILURES = ("fileTooLargeForLambda", "fileTooLargeForExtractor")
RESOURCE_FAILURES = ("extractTimeout", "extractLimitExceeded", "fargateJobFailed")
# Skips that are not a property of the file but of a bound: they get a marker, never a current FILE# row, so a
# raised limit, a decoder fix or the Fargate extractor catalogs them later.
MARKED_SKIPS = LIMIT_FAILURES + ("extractLimitExceeded",)

# The modules whose code decides what a file extracts to; their bytes are the extractor version.
EXTRACTOR_MODULES = ("catalogExtract.py", "catalogMessages.py", "catalogInference.py", "catalogSchema.py",
                     "dataCatalogGlueTypes.py", "fargateExtract.py", "extractFile.py", "catalogSqlite.py",
                     "catalogRosDb3.py", "catalogTopicStats.py", "catalogRangeReader.py")
# The deployment settings that decide whether a file fits a route.
LIMIT_SETTINGS = ("DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB", "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR")
# Settings that count only while the deployment sets them (ranged reads of bags above the whole-file bound): turning
# them on or changing them makes a ``fileTooLargeForExtractor`` marker stale, while a deployment that never sets
# them keeps the fingerprint it had before they existed.
OPTIONAL_LIMIT_SETTINGS = ("DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES", "DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS")

_VERSION: Optional[str] = None


def failure_kind(reason: Optional[str]) -> str:
    if reason in DATA_FAILURES:
        return KIND_DATA
    if reason in NAMING_FAILURES:
        return KIND_NAMING
    if reason in LIMIT_FAILURES:
        return KIND_LIMIT
    if reason in RESOURCE_FAILURES:
        return KIND_RESOURCE
    return KIND_TRANSIENT


def needs_marker(item: Dict[str, Any]) -> bool:
    """A failed item, or a skip whose reason is a bound rather than the file's content."""
    return item.get("status") == "failed" or (item.get("status") == "skipped"
                                              and item.get("reason") in MARKED_SKIPS)


def extractor_version() -> str:
    """12 hex of the sha256 of the extractor modules' bytes (the same image runs the plan, the extractor and the
    commit, so all three compute the same value)."""
    global _VERSION
    if _VERSION is None:
        digest = hashlib.sha256()
        here = os.path.dirname(os.path.abspath(__file__))
        for name in EXTRACTOR_MODULES:
            path = os.path.join(here, name)
            digest.update(name.encode())
            if os.path.isfile(path):
                with open(path, "rb") as handle:
                    digest.update(handle.read())
        _VERSION = digest.hexdigest()[:12]
    return _VERSION


def limits_fingerprint(environ: Optional[Dict[str, str]] = None) -> str:
    environ = os.environ if environ is None else environ
    values = {name: environ.get(name, "") for name in LIMIT_SETTINGS}
    values.update({name: environ[name] for name in OPTIONAL_LIMIT_SETTINGS if environ.get(name)})
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]


def is_stale(marker: Dict[str, Any], now: int, version: str, fingerprint: str,
             current_versions: Iterable[str] = ()) -> bool:
    """Whether the marker no longer describes this deployment: expired, other code, other limits, or the same
    version catalogued since (a current FILE# row at that version)."""
    if int(marker.get("expiresAt") or 0) <= now:
        return True
    if marker.get("extractorVersion") != version or marker.get("limitsFingerprint") != fingerprint:
        return True
    return marker.get("versionId") in set(current_versions)


def is_final(marker: Dict[str, Any]) -> bool:
    """Whether a fresh marker leaves the file out of the plan (the kinds in the module text)."""
    kind = marker.get("failureKind") or failure_kind(marker.get("failureReason"))
    attempts = int(marker.get("failedAttempts") or 0)
    if kind == KIND_NAMING:
        return False
    if kind in (KIND_DATA, KIND_LIMIT):
        return True
    if kind == KIND_RESOURCE:
        return attempts >= FAILED_ATTEMPTS_MAX or int(marker.get("freshRetryFailures") or 0) >= 1
    return attempts >= FAILED_ATTEMPTS_MAX
