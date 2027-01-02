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
    CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, JobActionRejected, JobContext, JobKind, JobLaunchRejected,
    api_route_check, require_api_route,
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
# The shipped routes the kind stands in for (S-1): a role an administrator denied one of them reaches the
# same work through /jobs neither. Create: the zip create route. Another user's job (shared view and its
# link): the all-users list route. A link: the zip URL route, for the owner and another reader alike.
# Another user's archive also needs the asset's file download route, as on the zip URL route.
ZIP_CREATE_ROUTE = "/database/{databaseId}/assets/{assetId}/download/zip"
ZIP_ALL_USERS_ROUTE = "/database/{databaseId}/assets/{assetId}/download/zip-all-users"
ZIP_URL_ROUTE = "/database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url"
FILE_DOWNLOAD_ROUTE = "/database/{databaseId}/assets/{assetId}/download"


def _route(template: str, database_id: Any, asset_id: Any, request_id: Any = "") -> str:
    return (template.replace("{databaseId}", str(database_id or "")).replace("{assetId}", str(asset_id or ""))
            .replace("{requestId}", str(request_id or "")))


def authorize(ctx: JobContext, params: "ZipDownloadJobParams") -> List[Tuple[Dict[str, Any], str]]:
    """Tier 1 on the zip create route for this asset (the framework has checked GET on the asset)."""
    return [api_route_check("POST", _route(ZIP_CREATE_ROUTE, params.databaseId, params.assetId))]


def authorize_read(ctx: JobContext, job: Dict[str, Any]) -> List[Tuple[Dict[str, Any], str]]:
    """Another user's job: Tier 1 on the all-users list route of its asset, as the shipped shared view
    needs. The owner's own job needs nothing more here (the framework runs this hook for the owner's link
    too; that link checks the zip URL route itself)."""
    if ctx.user_id == job.get("ownerUserId"):
        return []
    return [api_route_check("GET", _route(ZIP_ALL_USERS_ROUTE, job.get("databaseId"), job.get("assetId")))]

# Generic state reasons (the contract allows a short code, never error text).
REASON_FAILED = "failed"
REASON_CANCELLED_BY_USER = "cancelledByUser"
REASON_CANCELLED_BY_RUN = "cancelledByRun"
REASON_NOT_FOUND = "archiveGone"
REASON_LAUNCH_LOST = "launchLost"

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
# Below the jobs Lambda's own timeout (the API timeout, 29 s by default), so a slow create ends as a launch
# error the framework records (FAILED, launchFailed) instead of the Lambda being cut with the row QUEUED (D-H1).
INVOKE_READ_TIMEOUT_SECONDS = 25
# An open job with no backend reference older than this lost its launch answer: when the zip service holds no
# request for its job id either, the job ends FAILED (launchLost), never EXPIRED.
LAUNCH_LOST_AFTER_SECONDS = 120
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


def mirror_record(row: Dict[str, Any], job_id: str, params: Dict[str, Any],
                  now: Optional[int] = None) -> Dict[str, Any]:
    """The job row of a zip download, built from its zip row and request params."""
    return build_record(
        job_id, KIND_ID, KIND_VERSION, row["userId"], _STATE_BY_STATUS.get(row.get("status"), states.QUEUED),
        redact_params(params), row.get("databaseId"), row.get("assetId"),
        backend_ref={"userId": row["userId"], "requestId": row["requestId"]}, now=now)


def mirror_job_row(store: Any, row: Dict[str, Any], job_id: str, params: Dict[str, Any],
                   now: Optional[int] = None) -> Dict[str, Any]:
    """Write the job row of a zip download created on the shipped route (the zip row exists and its
    run is launched). ``params`` is the request as plain JSON plus databaseId and assetId."""
    record = mirror_record(row, job_id, params, now=now)
    store.create(record)
    return record


SYNC_MISSING = "missing"
SYNC_DONE = "done"


def sync_job_row(store: Any, row: Dict[str, Any], now: Optional[int] = None) -> str:
    """Move the job row named by ``row['jobId']`` to what the zip row says, and say what happened.

    The write is the zip service's own conditional UpdateItem: it applies only to a row of kind
    ``core.ZipDownload`` owned by the zip row's user and still open, so a fault here cannot rewrite
    another kind's or another user's job (the IAM grant covers the whole table; S-6). Returns
    ``SYNC_DONE`` when the job row now matches (moved here, or already ended or moved by the jobs
    service), ``SYNC_MISSING`` when no job row exists (the mirror write failed; the caller writes it
    from the zip row). Raises on any other failure, so the caller can try again later."""
    from botocore.exceptions import ClientError

    job_id = row.get("jobId")
    update = job_update_from_row(row) if job_id else None
    if not update:
        return SYNC_DONE
    at = now_epoch() if now is None else now
    if update["state"] in states.TERMINAL_STATES:
        update["endedAt"] = at
        update["expiresAt"] = terminal_expiry(at, RETENTION_DAYS)
    update["updatedAt"] = at
    names = {"#s": "state", "#k": "kind", "#o": "ownerUserId"}
    values: Dict[str, Any] = {":one": 1, ":zero": 0, ":kind": KIND_ID, ":owner": row.get("userId", ""),
                              ":q": states.QUEUED, ":r": states.RUNNING}
    sets = ["version = if_not_exists(version, :zero) + :one"]
    for index, (name, value) in enumerate(sorted(update.items())):
        names[f"#v{index}"] = name
        values[f":v{index}"] = value
        sets.append(f"#v{index} = :v{index}")
    expression = "SET " + ", ".join(sets)
    if update["state"] in states.TERMINAL_STATES:
        expression += " REMOVE ownerOpenKey"
    try:
        store.table.update_item(
            Key={"jobId": job_id}, UpdateExpression=expression,
            ConditionExpression="attribute_exists(jobId) AND #k = :kind AND #o = :owner AND #s IN (:q, :r)",
            ExpressionAttributeNames=names, ExpressionAttributeValues=values,
            ReturnValuesOnConditionCheckFailure="ALL_OLD")
        return SYNC_DONE
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        # A row that exists failed the condition: it ended, or it is not this kind's or this owner's
        # (never ours to write). Only an absent row is missing.
        return SYNC_DONE if error.response.get("Item") else SYNC_MISSING


def mirror_ended_job_row(store: Any, row: Dict[str, Any], now: Optional[int] = None) -> None:
    """Write the missing job row of a zip download from its zip row (the mirror write at create failed):
    the state the zip row holds, the stored request summary, terminal fields when it ended."""
    params = {key: row.get(key) for key in ("databaseId", "assetId", "archiveFormat", "compression",
                                             "archiveFileName", "assetVersionId") if row.get(key)}
    params["selection"] = [e for e in (row.get("selectionPreview") or []) if isinstance(e, dict)]
    at = now_epoch() if now is None else now
    record = mirror_record(row, row["jobId"], params, now=at)
    update = job_update_from_row(row) or {}
    for key in ("stateReason", "progress", "outputs"):
        if key in update:
            record[key] = update[key]
    if record["state"] in states.TERMINAL_STATES:
        record["endedAt"] = at
        record["expiresAt"] = terminal_expiry(at, RETENTION_DAYS)
        record.pop("ownerOpenKey", None)
    store.create(record)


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


def _request_keys(job: Dict[str, Any]) -> Dict[str, Any]:
    """How the zip service finds the job's request: its ``backendRef``, or, when the launch answer was
    lost (the Lambda was cut, or the ``backendRef`` write failed), the owner and the job id, which the zip
    row carries (D-H1)."""
    backend = job.get("backendRef") or {}
    if backend.get("userId") and backend.get("requestId"):
        return {"userId": backend["userId"], "requestId": backend["requestId"]}
    return {"userId": job.get("ownerUserId"), "jobId": job.get("jobId")}


def _launch_lost(job: Dict[str, Any], now: Optional[int] = None) -> bool:
    try:
        created = int(job.get("createdAt") or 0)
    except (TypeError, ValueError):
        return False
    return (now_epoch() if now is None else now) - created > LAUNCH_LOST_AFTER_SECONDS


def reconcile(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    result = _invoke({"action": ACTION_RECONCILE, **_request_keys(job)})
    row = result.get("row")
    if not result.get("found") or not isinstance(row, dict):
        if (job.get("backendRef") or {}).get("requestId"):
            # The zip row is gone (deleted, or past its retention): the job ends with no archive.
            return {"state": states.EXPIRED, "stateReason": REASON_NOT_FOUND}
        # No request was ever recorded for this job: its launch did not start one. Wait out the launch
        # window (a create may still be finishing), then end it FAILED, not EXPIRED.
        if _launch_lost(job):
            return {"state": states.FAILED, "stateReason": REASON_LAUNCH_LOST}
        return None
    update = job_update_from_row(row)
    if update is not None and not (job.get("backendRef") or {}).get("requestId") and result.get("requestId"):
        # Adopted by job id (D-H1): the framework records the reference once, on a row that has none.
        update["backendRef"] = {"userId": job.get("ownerUserId"), "requestId": result["requestId"]}
    return update


def cancel(job: Dict[str, Any]) -> str:
    result = _invoke({"action": ACTION_CANCEL, **_request_keys(job)})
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
    try:
        require_api_route(ctx, "POST", _route(FILE_DOWNLOAD_ROUTE, job.get("databaseId"), job.get("assetId")))
        return True
    except Exception:
        return False


def output_url(ctx: JobContext, job: Dict[str, Any], output_id: str) -> Optional[Dict[str, Any]]:
    """The link to the archive, signed by the zip service with the download URL route's own checks."""
    if output_id != OUTPUT_ARCHIVE:
        return None
    keys = _request_keys(job)
    if not keys.get("userId"):
        return None
    request_id = keys.get("requestId")
    if not request_id:
        # The launch answer was lost: the zip service names the request the job's id belongs to.
        found = _invoke({"action": ACTION_RECONCILE, **keys})
        request_id = found.get("requestId") if found.get("found") else None
        if not request_id:
            return None
    # The zip URL route of this request, for the owner and another reader alike (S-1).
    require_api_route(ctx, "POST", _route(ZIP_URL_ROUTE, job.get("databaseId"), job.get("assetId"), request_id))
    shared = ctx.user_id != job.get("ownerUserId")
    result = _invoke({
        "action": ACTION_OUTPUT_URL, **keys,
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
    # The kind adds the Tier 1 checks of the shipped routes it stands in for (S-1).
    authorize=authorize, authorize_read=authorize_read, redact_params=redact_params,
    reconcile=reconcile, cancel=cancel, outputs=outputs, output_url=output_url, scope=scope, visible=visible, retention_days=RETENTION_DAYS,
    max_open_per_user=MAX_OPEN_PER_USER, reconcile_timeout_seconds=RECONCILE_TIMEOUT_SECONDS)
