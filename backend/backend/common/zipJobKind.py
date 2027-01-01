# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Download as Zip as a core job kind (``core.ZipDownload``) of the Jobs framework (``common/jobs``).

The zip service (``handlers/assets/zipDownloadService.py``) stays the only code that resolves a
selection, writes the request manifest, launches the zipArchive system workflow, finalizes a job and
signs a download. This module is the kind's adapter:

* The kind's private detail stays in the zip download requests table (PK ``userId``, SK
  ``requestId``): manifest key, archive key, run id, progress and the status machine the container
  writes. The job row in the jobs table is the small common record (state, progress, one output
  reference) and names its zip row in ``backendRef`` (``userId``, ``requestId``); the zip row names
  the job row in ``jobId``. Neither reference appears in a response.
* A job created on ``POST /jobs`` runs the zip service's create through a direct invoke of that
  function (``jobCreate``), so the selection checks, the per-user cap and the launch are the ones the
  shipped route uses. A job created on the shipped route (``POST .../download/zip``) also gets a job
  row (``mirror_job_row``), so both routes show the same jobs. The shipped routes are aliases with
  their old request and response shapes and keep reading the zip table.
* Rows created before the upgrade have no job row. The shipped routes read the zip table, so those
  jobs stay readable there until their 7 day retention ends; ``/jobs`` does not list them (no
  backfill).
* Reconcile and cancel are invokes of the zip service (``jobReconcile``, ``jobCancel``), so the one
  finalizer and the one cancel of the zip feature decide, and the jobs service holds no zip table,
  bucket or workflow permission. Authorization of the caller is decided in the jobs service: the
  route, then the framework's own GET on the job's asset (a scoped job), which is the zip routes'
  Tier 2 check, so the kind adds none (``NO_EXTRA_CHECKS``). The zip service trusts the invoke only
  because IAM lets the jobs service alone send it.
* The framework writes the job row before ``launch``; the zip create stores that ``jobId`` on its row.

No import-time AWS or environment dependency: the clients are created on first use.
"""

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from botocore.config import Config
from pydantic import Extra

from common.jobs import states
from common.jobs.kinds import (
    CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, NO_EXTRA_CHECKS, JobActionRejected, JobContext, JobKind,
    JobLaunchRejected,
)
from common.jobs.store import JobNotUpdated, build_record, now_epoch, terminal_expiry
from models.assetsV3 import CreateZipDownloadRequestModel

KIND_ID = "core.ZipDownload"
KIND_VERSION = 1
DISPLAY_NAME_KEY = "jobs.kind.zipDownload"
# The same 7 days as common.zipDownloads.ZIP_DOWNLOAD_RETENTION_DAYS (a test keeps the two equal).
RETENTION_DAYS = 7
# The zip service enforces its own per-user cap (ZIP_DOWNLOAD_MAX_ACTIVE_PER_USER, configurable) at
# launch, answered 429; the framework's cap is left at its ceiling so it never refuses first.
MAX_OPEN_PER_USER = 50

# The actions the zip service's direct-invoke branch serves (handlers/assets/zipDownloadService.py).
ACTION_CREATE = "jobCreate"
ACTION_RECONCILE = "jobReconcile"
ACTION_CANCEL = "jobCancel"
ACTION_OUTPUT_URL = "jobOutputUrl"

OUTPUT_ARCHIVE = "archive"
# The shipped file download route: another user's archive needs it (Tier 1), as on the zip URL route.
FILE_DOWNLOAD_ROUTE = "/database/{databaseId}/assets/{assetId}/download"

# Generic state reasons (the contract allows a short code, never error text).
REASON_FAILED = "failed"
REASON_CANCELLED_BY_USER = "cancelledByUser"
REASON_CANCELLED_BY_RUN = "cancelledByRun"
REASON_NOT_FOUND = "archiveGone"

# The zip statuses (common.zipDownloads STATUS_*) and their job states: the names are the same.
_STATE_BY_STATUS = {
    "QUEUED": states.QUEUED, "RUNNING": states.RUNNING, "SUCCEEDED": states.SUCCEEDED,
    "FAILED": states.FAILED, "CANCELLED": states.CANCELLED,
}

# The statuses a refused create may carry back to the caller: a refused selection (400), an asset or
# bucket state (404, 409) and a full queue or a busy launch (429, 503). Any other answer is a 500.
LAUNCH_REJECTION_STATUSES = (400, 404, 409, 429, 503)

PREVIEW_ENTRIES = 10
PREVIEW_PATH_CHARS = 200
INVOKE_READ_TIMEOUT_SECONDS = 60
# A reconcile invokes the zip service, which may check the run and abort uploads: the framework's
# ceiling for one reconcile.
RECONCILE_TIMEOUT_SECONDS = 10.0


class ZipDownloadJobParams(CreateZipDownloadRequestModel, extra=Extra.forbid):
    """The params of a ``core.ZipDownload`` job: the body of ``POST .../download/zip`` plus the asset
    it names. Unknown fields are refused (an owner field in particular)."""
    databaseId: str
    assetId: str


def redact_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """The stored copy: the archive options, a count summary and the first entries of the selection
    (the full selection is in the request manifest, not in the common record)."""
    selection = params.get("selection") or []
    preview = []
    for entry in selection[:PREVIEW_ENTRIES]:
        shaped = {"type": entry.get("type", ""),
                  "relativePath": str(entry.get("relativePath", ""))[:PREVIEW_PATH_CHARS]}
        if entry.get("versionId"):
            shaped["versionId"] = entry["versionId"]
        preview.append(shaped)
    stored = {key: params[key] for key in ("databaseId", "assetId", "archiveFormat", "compression",
                                            "archiveFileName", "assetVersionId", "assetVersionIdAlias")
              if params.get(key)}
    stored["selectionSummary"] = {
        "files": sum(1 for e in selection if e.get("type") == "file"),
        "folders": sum(1 for e in selection if e.get("type") == "folder"),
        "wholeAsset": any(e.get("type") == "asset" for e in selection),
    }
    stored["selectionPreview"] = preview
    return stored


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def job_update_from_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The job fields a zip row says: state, reason, progress and the one archive output. None for a
    row whose status is not one of the five."""
    state = _STATE_BY_STATUS.get(row.get("status", ""))
    if state is None:
        return None
    update: Dict[str, Any] = {
        "state": state,
        "progress": {"filesDone": _int(row.get("filesDone")), "filesTotal": _int(row.get("filesTotal")),
                     "bytesDone": _int(row.get("bytesDone")), "bytesTotal": _int(row.get("bytesTotal"))},
    }
    if state == states.FAILED:
        update["stateReason"] = REASON_FAILED
    elif state == states.CANCELLED:
        update["stateReason"] = (REASON_CANCELLED_BY_USER if row.get("cancelledBy") in (None, "", "user")
                                 else REASON_CANCELLED_BY_RUN)
    elif state == states.SUCCEEDED:
        # A reference, not a payload: the archive is fetched through the zip URL route, which checks
        # the caller and every member file again at that moment.
        update["outputs"] = [{"id": "archive", "type": "archive",
                              "fileName": row.get("archiveFileName", ""),
                              "sizeBytes": _int(row.get("archiveSizeBytes"))}]
    return update


def row_summary(row: Dict[str, Any]) -> Dict[str, Any]:
    """The JSON-safe subset of a zip row the jobs service needs to map a state (no keys, no run id)."""
    summary: Dict[str, Any] = {key: row.get(key, "") for key in ("status", "archiveFileName", "cancelledBy")}
    for key in ("filesDone", "filesTotal", "bytesDone", "bytesTotal", "archiveSizeBytes"):
        summary[key] = _int(row.get(key))
    return summary


def mirror_job_row(store: Any, row: Dict[str, Any], job_id: str, params: Dict[str, Any],
                   now: Optional[int] = None) -> Dict[str, Any]:
    """Write the job row of a zip download created on the shipped route (the zip row exists and its
    run is launched). ``params`` is the request as plain JSON plus databaseId and assetId."""
    record = build_record(
        job_id, KIND_ID, KIND_VERSION, row["userId"], _STATE_BY_STATUS.get(row.get("status"), states.QUEUED),
        redact_params(params), row.get("databaseId"), row.get("assetId"),
        backend_ref={"userId": row["userId"], "requestId": row["requestId"]}, now=now)
    store.create(record)
    return record


def sync_job_row(store: Any, row: Dict[str, Any], now: Optional[int] = None) -> bool:
    """Move the job row named by ``row['jobId']`` to what the zip row says. True when it changed.
    Best effort and idempotent: a job row that already ended, or is gone, is left alone."""
    job_id = row.get("jobId")
    update = job_update_from_row(row) if job_id else None
    if not update:
        return False
    at = now_epoch() if now is None else now
    if update["state"] in states.TERMINAL_STATES:
        update["endedAt"] = at
        update["expiresAt"] = terminal_expiry(at, RETENTION_DAYS)
    try:
        store.update(job_id, states.OPEN_STATES, update)
        return True
    except JobNotUpdated:
        return False


# ---------------------------------------------------------------------------
# The kind's hooks, run in the jobs service
# ---------------------------------------------------------------------------

_clients: Dict[str, Any] = {}

# The zip service create is not safe to repeat (a second send starts a second run), so the invoke is not
# retried; its read timeout bounds a slow create (a bounded, exactly-once client, as the zip service's own).
invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=INVOKE_READ_TIMEOUT_SECONDS,
                       connect_timeout=10)


def _lambda_client():
    if "lambda" not in _clients:
        import boto3
        _clients["lambda"] = boto3.client("lambda", config=invoke_config)
    return _clients["lambda"]


def _enabled() -> bool:
    return os.environ.get("ZIPDOWNLOADS_ENABLED", "false").strip().lower() == "true"


def _invoke(event: Dict[str, Any]) -> Dict[str, Any]:
    """A synchronous invoke of the zip service's direct-invoke branch; the answer is its result dict."""
    function_name = os.environ.get("ZIP_DOWNLOAD_SERVICE_FUNCTION_NAME", "")
    if not function_name:
        raise RuntimeError("The zip download service is not configured")
    response = _lambda_client().invoke(FunctionName=function_name, InvocationType="RequestResponse",
                                       Payload=json.dumps(event).encode("utf-8"))
    if response.get("FunctionError"):
        raise RuntimeError("The zip download service failed")
    payload = response.get("Payload")
    result = json.loads(payload.read().decode("utf-8")) if payload else {}
    if not isinstance(result, dict):
        raise RuntimeError("The zip download service answered an unexpected shape")
    return result


def launch(job: Dict[str, Any], caller: Any = None) -> Dict[str, Any]:
    # The caller context is not used by the zip kind and is never stored.
    params = job["params"]
    result = _invoke({
        "action": ACTION_CREATE, "userId": job["ownerUserId"], "jobId": job["jobId"],
        "params": params})
    status = result.get("result")
    if status == "created":
        return {"backendRef": {"userId": job["ownerUserId"], "requestId": result["requestId"]}}
    code = int(result.get("status") or 500)
    message = str(result.get("message") or "The archive job could not be started")
    if code in LAUNCH_REJECTION_STATUSES:
        raise JobLaunchRejected(message, code)
    raise RuntimeError("The zip download service could not create the job")


def reconcile(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    backend = job.get("backendRef") or {}
    result = _invoke({"action": ACTION_RECONCILE, "userId": backend.get("userId"),
                      "requestId": backend.get("requestId")})
    row = result.get("row")
    if not result.get("found") or not isinstance(row, dict):
        # The zip row is gone (deleted, or past its retention): the job ends with no archive.
        return {"state": states.EXPIRED, "stateReason": REASON_NOT_FOUND}
    return job_update_from_row(row)


def cancel(job: Dict[str, Any]) -> str:
    backend = job.get("backendRef") or {}
    result = _invoke({"action": ACTION_CANCEL, "userId": backend.get("userId"),
                      "requestId": backend.get("requestId")})
    return CANCEL_CANCELLED if result.get("result") == "cancelled" else CANCEL_NOT_CANCELLABLE


def outputs(job: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The archive of a SUCCEEDED job, as its reconcile stored it (file name and size), for every reader the
    framework lets see the job: the shipped shared view shows another user's archive name and size too."""
    if job.get("state") != states.SUCCEEDED:
        return []
    stored = [o for o in (job.get("outputs") or []) if isinstance(o, dict) and o.get("id") == OUTPUT_ARCHIVE]
    if stored:
        return [{key: stored[0].get(key) for key in ("id", "type", "fileName", "sizeBytes")}]
    return [{"id": OUTPUT_ARCHIVE, "type": "archive"}]


def _may_download_from_asset(ctx: JobContext, job: Dict[str, Any]) -> bool:
    """Tier 1 on the asset's file download route, the check the zip URL route makes for another user's
    archive. Fails closed when the enforcer cannot answer."""
    service = getattr(ctx.enforcer, "service_object", None)
    if service is None or not callable(getattr(service, "enforce", None)):
        return False
    path = (FILE_DOWNLOAD_ROUTE.replace("{databaseId}", str(job.get("databaseId", "")))
            .replace("{assetId}", str(job.get("assetId", ""))))
    try:
        return bool(service.enforce({"object__type": "api", "route__path": path}, "POST"))
    except Exception:
        return False


def output_url(ctx: JobContext, job: Dict[str, Any], output_id: str) -> Optional[Dict[str, Any]]:
    """The link to the archive, signed by the zip service with the download URL route's own checks."""
    if output_id != OUTPUT_ARCHIVE:
        return None
    backend = job.get("backendRef") or {}
    if not backend.get("userId") or not backend.get("requestId"):
        return None
    shared = ctx.user_id != job.get("ownerUserId")
    result = _invoke({
        "action": ACTION_OUTPUT_URL, "userId": backend["userId"], "requestId": backend["requestId"],
        "callerUserId": ctx.user_id,
        "mayDownloadFromAsset": bool(shared and _may_download_from_asset(ctx, job))})
    if result.get("result") == "url":
        return {"url": result.get("url"), "expiresInSeconds": result.get("expiresInSeconds")}
    if result.get("result") == "refused":
        code = int(result.get("status") or 500)
        raise JobActionRejected(str(result.get("message") or "Output not available"), code)
    return None


def scope(params: ZipDownloadJobParams) -> Tuple[Optional[str], Optional[str]]:
    return params.databaseId, params.assetId


def visible(ctx: JobContext) -> bool:
    return _enabled()


ZIP_DOWNLOAD_JOB_KIND = JobKind(
    id=KIND_ID, version=KIND_VERSION, display_name_key=DISPLAY_NAME_KEY,
    params_model=ZipDownloadJobParams, launch=launch,
    # The framework checks GET on the job's asset (create and shared view): the zip routes' Tier 2 check.
    authorize=NO_EXTRA_CHECKS, authorize_read=NO_EXTRA_CHECKS, redact_params=redact_params,
    reconcile=reconcile, cancel=cancel, outputs=outputs, output_url=output_url, scope=scope, visible=visible, retention_days=RETENTION_DAYS,
    max_open_per_user=MAX_OPEN_PER_USER, reconcile_timeout_seconds=RECONCILE_TIMEOUT_SECONDS)
