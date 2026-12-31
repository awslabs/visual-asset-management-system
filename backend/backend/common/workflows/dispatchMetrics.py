# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Counters for the file-upload trigger dispatcher, published as one embedded-metric log line.

The dispatcher counts what it decides for each uploaded file and, at the end of an invocation, writes a
single CloudWatch embedded-metric-format line (namespace ``VAMS/WorkflowTriggerDispatch``, dimension
``Deployment``). One line per invocation keeps the cost flat however many files the batch carries, and it
needs no `cloudwatch:PutMetricData` grant: the Lambda log stream already delivers the line.

Counters (all unit Count):

- ``FilesSeen``: uploaded objects found in the event.
- ``FilesResolved``: objects that belong to an asset (the others are not dispatched).
- ``LaunchesStarted``: workflow launches the execute handler accepted (HTTP 200).
- ``LaunchesLockRefused``: launches the workflow's concurrency restriction refused. The restriction is
  working, so this is not a failure.
- ``LaunchesNotDispatchable``: fired triggers whose workflow is archived, disabled or has no record.
- ``LaunchesExcludedByCapability``: fired triggers dropped because the asset holds a capability the trigger
  excludes (`triggerConfig.excludeAssetCapabilities`). No skipped-execution record is written for it.
- ``LaunchesFailed``: launches that ended in any other way (an error status, no payload, an exception). One count
  per launch the dispatcher attempted.
- ``FilesDispatchFailed``: files whose dispatch raised outside a single launch (an unexpected error while matching
  or launching). One count per file, whatever number of launches it lost, so it is not comparable with
  ``LaunchesFailed``; the error is in the function's log.
- ``MessagesRetried``: queue messages returned for another try because a registration or an asset read could not
  be completed. Their files are counted in ``FilesSeen`` again on each receive.
- ``LaunchesRateDeferred``: launches held back by the workflow's `systemConfig.launchRate` and sent back to the
  dispatch queue with a delay (one count per deferral, so a launch deferred three times counts three).
- ``LaunchesRateDeadLettered``: launches that stayed over a limit (or found the execution queue full) through
  every deferral and were moved to the dispatch dead-letter queue with a reason. They are not lost: a redrive
  launches them.
- ``LaunchesQueueFullDeferred``: launches the workflow execution queue refused as full (429), sent back to the
  dispatch queue with a delay (one count per deferral).
- ``UploadSessionsSeen``: upload session completion events found in the event.
- ``UploadSessionLaunchesDuplicate``: upload session launches skipped because an earlier delivery already claimed
  or started them (an event repeat).
- ``LaunchesLockDeferred``: upload session launches the workflow's concurrency restriction refused and sent back
  to the dispatch queue with a delay (one count per deferral).
- ``LaunchesRefusedDeadLettered``: upload session launches the execute handler refused for good (a 4xx that is not
  a lock conflict or a full queue), moved to the dispatch dead-letter queue with the reason ``launchRefused``.
- ``UploadSessionLaunchesUnknown``: upload session launches whose call ended without an answer that proves
  whether an execution started (a timeout, an error, a 5xx) and whose read-back found none; the claim is kept.
- ``UploadSessionFilesNotLaunched``: files of a session beyond the bound of launches one trigger starts for one
  session. They are recorded on the session head and in the log; nothing launches them.

A metric line is best-effort and never fails the dispatch.
"""

import json
import sys
import time
from typing import Dict, Optional

from common.vamsObjectTags import metric_deployment

METRIC_NAMESPACE = "VAMS/WorkflowTriggerDispatch"
DEPLOYMENT_DIMENSION = "Deployment"

FILES_SEEN = "FilesSeen"
FILES_RESOLVED = "FilesResolved"
LAUNCHES_STARTED = "LaunchesStarted"
LAUNCHES_LOCK_REFUSED = "LaunchesLockRefused"
LAUNCHES_NOT_DISPATCHABLE = "LaunchesNotDispatchable"
LAUNCHES_EXCLUDED_BY_CAPABILITY = "LaunchesExcludedByCapability"
LAUNCHES_FAILED = "LaunchesFailed"
LAUNCHES_RATE_DEFERRED = "LaunchesRateDeferred"
LAUNCHES_RATE_DEAD_LETTERED = "LaunchesRateDeadLettered"
LAUNCHES_QUEUE_FULL_DEFERRED = "LaunchesQueueFullDeferred"
FILES_DISPATCH_FAILED = "FilesDispatchFailed"
MESSAGES_RETRIED = "MessagesRetried"
UPLOAD_SESSIONS_SEEN = "UploadSessionsSeen"
UPLOAD_SESSION_LAUNCHES_DUPLICATE = "UploadSessionLaunchesDuplicate"
LAUNCHES_LOCK_DEFERRED = "LaunchesLockDeferred"
UPLOAD_SESSION_FILES_NOT_LAUNCHED = "UploadSessionFilesNotLaunched"
LAUNCHES_REFUSED_DEAD_LETTERED = "LaunchesRefusedDeadLettered"
UPLOAD_SESSION_LAUNCHES_UNKNOWN = "UploadSessionLaunchesUnknown"

METRIC_NAMES = (
    FILES_SEEN,
    FILES_RESOLVED,
    LAUNCHES_STARTED,
    LAUNCHES_LOCK_REFUSED,
    LAUNCHES_NOT_DISPATCHABLE,
    LAUNCHES_EXCLUDED_BY_CAPABILITY,
    LAUNCHES_FAILED,
    LAUNCHES_RATE_DEFERRED,
    LAUNCHES_RATE_DEAD_LETTERED,
    LAUNCHES_QUEUE_FULL_DEFERRED,
    FILES_DISPATCH_FAILED,
    MESSAGES_RETRIED,
    UPLOAD_SESSIONS_SEEN,
    UPLOAD_SESSION_LAUNCHES_DUPLICATE,
    LAUNCHES_LOCK_DEFERRED,
    UPLOAD_SESSION_FILES_NOT_LAUNCHED,
    LAUNCHES_REFUSED_DEAD_LETTERED,
    UPLOAD_SESSION_LAUNCHES_UNKNOWN,
)


class DispatchCounters:
    """Per-invocation counts of the dispatcher's decisions."""

    def __init__(self) -> None:
        self._counts: Dict[str, int] = {name: 0 for name in METRIC_NAMES}

    def reset(self) -> None:
        for name in self._counts:
            self._counts[name] = 0

    def add(self, name: str, amount: int = 1) -> None:
        if name not in self._counts:
            raise KeyError(name)
        self._counts[name] += amount

    def snapshot(self) -> Dict[str, int]:
        return dict(self._counts)

    def summary(self) -> str:
        """A short ``name=count`` list of the non-zero counts, for the invocation's log line."""
        parts = [f"{name}={count}" for name, count in self._counts.items() if count]
        return ", ".join(parts) if parts else "no decisions"


def emit_dispatch_metrics(counters: DispatchCounters, deployment: Optional[str] = None) -> None:
    """Write one embedded-metric log line carrying every counter (zeros included, so a metric exists
    from the first invocation and an alarm on it never sees missing data for a quiet counter)."""
    try:
        counts = counters.snapshot()
        sys.stdout.write(json.dumps({
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [{
                    "Namespace": METRIC_NAMESPACE,
                    "Dimensions": [[DEPLOYMENT_DIMENSION]],
                    "Metrics": [{"Name": name, "Unit": "Count"} for name in METRIC_NAMES],
                }],
            },
            DEPLOYMENT_DIMENSION: deployment if deployment is not None else metric_deployment(),
            **counts,
        }) + "\n")
    except Exception:  # nosec B110 - a metric line is best-effort and must never fail the dispatch
        pass
