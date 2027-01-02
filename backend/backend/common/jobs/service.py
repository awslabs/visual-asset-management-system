# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Jobs framework's request logic, free of Lambda and API Gateway types.

``handlers/jobs/jobsService.py`` authenticates the route (Tier 1), builds a :class:`JobContext` and
calls these functions; each returns plain dictionaries or raises :class:`JobError` with the HTTP
status and a generic message. Authorization rules:

* An own job is decided by the route and the owner binding. The owner is the authenticated user,
  never a request field. A job of another user, an unknown job and a malformed id are the same
  ``404 Job not found``.
* A create runs the kind's ``authorize`` checks after the framework's own check of the job's scope
  (GET on the asset of an asset job, GET on the database of a database job, nothing for a
  deployment-level job); the kind cannot forget it. A denial is a generic ``403``. An
  unknown or hidden kind is a ``404 Job kind not found``.
* The shared view (``GET /jobs/all-users``) lists one asset's jobs: the framework checks GET on the
  asset, then a ``job`` GET grant per job and the kind's ``authorize_read``. A job the caller may not
  read is left out without a count.
* The response never carries the backend reference. Another user's job shows its state only: no
  params, progress or outputs.

Create order (the row comes first, so a backend run never exists without a row):
cap check, write the QUEUED row, check the cap again (the row counts itself), launch with the job id
as the backend's idempotency token, then record the backend reference. A refused or failed launch
ends the row as FAILED with a short retention; a refused one is hidden from every route.
"""

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from botocore.exceptions import ConnectTimeoutError, ConnectionClosedError, ReadTimeoutError, ResponseStreamingError

from common.boundedCall import DeadlineExceeded, call_with_deadline
from common.jobs import kinds as kinds_module
from common.jobs import states
from common.jobs.kinds import (
    AUDIT_DETAIL_KEY_PATTERN, AUDIT_DETAIL_OMITTED_KEY, CANCEL_ACCEPTED, CANCEL_CANCELLED, DEFAULT_MAX_PARAMS_BYTES,
    ERROR_CODE_PATTERN, KIND_ID_PATTERN, LAUNCH_REJECTED_STATUSES, MAX_AUDIT_DETAIL_BYTES, MAX_AUDIT_DETAIL_KEYS,
    JobAccessDenied, JobActionRejected, JobContext, JobKind, JobLaunchRejected, LaunchContext, bounded_details,
    bounded_retry_after,
)
from common.jobs.store import (
    REASON_LAUNCH_FAILED, REASON_LAUNCH_REJECTED, JobNotUpdated, JobStore, build_record,
    SCOPE_ASSET, SCOPE_DATABASE, is_valid_job_id, is_valid_scope_id, new_job_id, now_epoch, scope_key,
    scope_level, terminal_expiry,
)

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
# The default params cap; a kind may declare its own (JobKind.max_params_bytes, at most 64 KB).
MAX_PARAMS_REQUEST_BYTES = DEFAULT_MAX_PARAMS_BYTES
# Reconcile bounds. Only open rows idle this long; at most this many rows per request (a list, and
# the cap check of a create) or one (a get); all of it inside one wall-clock budget, each kind call
# inside the kind's own timeout.
RECONCILE_MIN_AGE_SECONDS = 30
RECONCILE_MAX_PER_LIST = 3
RECONCILE_MAX_PER_CAP_CHECK = 10
RECONCILE_MAX_PER_GET = 1
RECONCILE_TIME_BUDGET_SECONDS = 2.0
# An open row without a backend reference is a launch that may still be running in another request (the
# row is written before the launch). It is left alone for this long, longer than any API request can run,
# and then reconciled by the kind with the job id only: the kind finds its run by ``jobId`` (its
# idempotency token) and may adopt its reference, or reports what became of it.
LAUNCH_SETTLE_SECONDS = 60
# Client-side failures after which the backend may or may not have started the run.
LAUNCH_OUTCOME_UNKNOWN = (ReadTimeoutError, ConnectTimeoutError, ResponseStreamingError, ConnectionClosedError)
MAX_BACKEND_REF_BYTES = 1024
MAX_STATE_REASON_LENGTH = 64
MAX_PROGRESS_BYTES = 1024
MAX_OUTPUTS = 20
MAX_OUTPUTS_BYTES = 4096

MESSAGE_NOT_FOUND = "Job not found"
MESSAGE_KIND_NOT_FOUND = "Job kind not found"
MESSAGE_NOT_AUTHORIZED = "Not Authorized"
MESSAGE_NOT_CANCELLABLE = "Job cannot be cancelled"
MESSAGE_LIMIT = "Too many open jobs of this kind"
MESSAGE_INTERNAL = "Internal Server Error"
MESSAGE_OUTPUT_NOT_FOUND = "Output not found"

OUTPUT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# A link the kind returns must be https and short-lived.
MAX_OUTPUT_URL_SECONDS = 3600
MAX_OUTPUT_URL_LENGTH = 8192


def _is_output_id(value: Any) -> bool:
    return isinstance(value, str) and bool(OUTPUT_ID_PATTERN.match(value))

# A stored row can name a kind the registry no longer offers. An add-on kind whose switch is off is
# hidden; any other unknown kind is shown to its owner as "unknown", with no params.
UNKNOWN_KIND = "unknown"

AssetLoader = Callable[[str, str], Optional[Dict[str, Any]]]
DatabaseLoader = Callable[[str], Optional[Dict[str, Any]]]


class JobError(Exception):
    def __init__(self, status_code: int, message: str, code: Optional[str] = None,
                 retry_after_seconds: Optional[int] = None, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        # Whole seconds, already bounded (kinds.bounded_retry_after); only on a 429 or a 503.
        self.retry_after_seconds = retry_after_seconds
        # A kind's refusal details, already bounded (kinds.bounded_details); never on a 500.
        self.details = details


def _rejection(rejected: JobActionRejected, default_message: str, what: str) -> JobError:
    """The answer to a kind's refusal: its status when the contract allows it (else a 500), its message when
    it is short, its code when it matches the pattern and its retry hint when the status takes one."""
    status = rejected.status_code
    if status not in LAUNCH_REJECTED_STATUSES:
        logger.error(f"Job kind refused {what} with a status it may not use")
        return JobError(500, MESSAGE_INTERNAL)
    code = rejected.code if isinstance(rejected.code, str) and ERROR_CODE_PATTERN.match(rejected.code) else None
    message = rejected.message if isinstance(rejected.message, str) and 0 < len(
        rejected.message) <= 256 else default_message
    raw_details = getattr(rejected, "details", None)
    details = bounded_details(raw_details)
    if raw_details is not None and details is None:
        # The shape only: a value may be anything the kind put there.
        logger.warning(f"Job kind refusal details are outside the contract ({what}); dropped")
    return JobError(status, message, code,
                    bounded_retry_after(status, getattr(rejected, "retry_after_seconds", None)), details)


def _size_message(limit: int) -> str:
    if limit % 1024 == 0:
        return f"params must be an object of at most {limit // 1024} KB"
    return f"params must be an object of at most {limit} bytes"


def audit_detail_of(kind: Optional[JobKind], job: Dict[str, Any],
                    params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The fields a kind adds to its job's jobCreate or jobCancel audit record (``details``), from its
    ``audit_detail`` hook with the stored row and the stored (redacted) params. A result outside the contract,
    or a hook that raises, gives ``{kindDetailOmitted: <why>}`` instead; nothing of the result is logged. The
    audit writer still redacts each value and cuts it to its value cap."""
    hook = getattr(kind, "audit_detail", None) if kind is not None else None
    if hook is None:
        return {}
    try:
        # A create passes the full redacted params it just built: the stored copy is cut to a marker above
        # 4 KB (store.MAX_PARAMS_JSON_BYTES), and a kind with a larger cap would lose what it records.
        detail = hook(dict(job), dict(params) if params is not None else _load_params(job))
    except Exception as error:
        # The type only: an exception text may carry a params value.
        logger.error(f"Job kind audit detail failed ({type(error).__name__})")
        return {AUDIT_DETAIL_OMITTED_KEY: "failed"}
    if detail is None:
        return {}
    if (not isinstance(detail, dict) or len(detail) > MAX_AUDIT_DETAIL_KEYS
            or any(not isinstance(key, str) or not AUDIT_DETAIL_KEY_PATTERN.match(key)
                   or key == AUDIT_DETAIL_OMITTED_KEY for key in detail)):
        logger.error("Job kind audit detail is outside the contract")
        return {AUDIT_DETAIL_OMITTED_KEY: "invalid"}
    try:
        size = len(json.dumps(detail, default=str))
    except (RecursionError, ValueError, TypeError):
        logger.error("Job kind audit detail is outside the contract")
        return {AUDIT_DETAIL_OMITTED_KEY: "invalid"}
    if size > MAX_AUDIT_DETAIL_BYTES:
        logger.error("Job kind audit detail is too large")
        return {AUDIT_DETAIL_OMITTED_KEY: "tooLarge"}
    return json.loads(json.dumps(detail, default=str))


def _iso(epoch: Any) -> Optional[str]:
    if epoch in (None, ""):
        return None
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_params(job: Dict[str, Any]) -> Dict[str, Any]:
    try:
        value = json.loads(job.get("paramsJson") or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
# A dotted field path in a kind's own validator text ("a conversion needs params.operation"), read only when the
# text says something is needed, required or missing, and only when its first segment is a declared field.
_PATH_IN_TEXT = re.compile(r"(?<![A-Za-z0-9_.])([A-Za-z][A-Za-z0-9_]{0,63}(?:\.[A-Za-z][A-Za-z0-9_]{0,63}){0,4})")
_NEEDS_WORDS = re.compile(r"\b(need|needs|required|requires|missing)\b", re.I)


def _model_of(field: Any) -> Any:
    """The pydantic model a field holds (directly or in a list), or None."""
    candidate = getattr(field, "type_", None)
    return candidate if isinstance(candidate, type) and hasattr(candidate, "__fields__") else None


def _declared_path(model: Any, loc: Tuple[Any, ...]) -> List[str]:
    """The part of an error location that names declared fields (and list indexes) of the params model, walked
    from the top; it stops at the first part that is not declared, so a key the caller sent is never named."""
    parts: List[str] = []
    current = model
    for part in loc:
        if isinstance(part, int) and not isinstance(part, bool):
            parts.append(f"[{part}]")
            continue
        fields = getattr(current, "__fields__", None) if current is not None else None
        if not isinstance(part, str) or not fields or part not in fields:
            break
        parts.append(part if not parts else f".{part}")
        current = _model_of(fields[part])
    # A trailing index with no field after it adds nothing.
    while parts and parts[-1].startswith("["):
        parts.pop()
    return parts


def _validation_part(entry: Dict[str, Any], kind: JobKind) -> str:
    model = kind.params_model
    declared = set(getattr(model, "__fields__", {}))
    loc = tuple(entry.get("loc") or ())
    kind_of_error = str(entry.get("type", ""))
    if kind_of_error.endswith("extra"):
        return "unknown field"
    if kind_of_error.endswith("missing"):
        # A missing field is always a declared one (of the params model or of a model nested in it), so its
        # name can be given even where the path above it cannot be walked (a model a root validator parses).
        path = _declared_path(model, loc)
        last = loc[-1] if loc else None
        if isinstance(last, str) and _NAME.match(last):
            text = "".join(path)
            if not path or not text.endswith(last):
                text = f"{text}.{last}" if text else last
            return f"{text}: required"
        return f"{''.join(path)}: required" if path else "invalid"
    if loc and loc[0] == "__root__":
        if len(loc) == 1:
            message = str(entry.get("msg", ""))
            if _NEEDS_WORDS.search(message):
                for candidate in _PATH_IN_TEXT.findall(message):
                    if candidate.split(".")[0] in declared:
                        return f"{candidate}: required"
        return "invalid"
    path = _declared_path(model, loc)
    if path:
        return f"{path[0]}: invalid"
    return "unknown field" if loc and loc[0] not in declared else "invalid"


def _validation_message(error: Exception, kind: JobKind) -> str:
    """Names declared fields only and never echoes a value or an unknown key the caller sent. A missing field is
    named by its path (``params.operation: required``), also when a root validator reports it."""
    errors = getattr(error, "errors", None)
    if not callable(errors):
        return "Invalid params"
    parts: List[str] = []
    try:
        for entry in errors():
            part = _validation_part(entry, kind)
            if part not in parts:
                parts.append(part)
    except Exception:
        return "Invalid params"
    return "Invalid params: " + "; ".join(parts[:5]) if parts else "Invalid params"


class JobService:
    def __init__(self, store: JobStore, registry_getter: Callable[[], Dict[str, JobKind]],
                 clock: Callable[[], int] = now_epoch, asset_loader: Optional[AssetLoader] = None,
                 database_loader: Optional[DatabaseLoader] = None,
                 monotonic: Callable[[], float] = time.monotonic):
        self.store = store
        self._registry = registry_getter
        self._hidden_prefix = kinds_module.LANE_ADDON + "."
        self._clock = clock
        # Loads the live asset record so the framework can check GET on it. Without a loader every
        # scoped job is refused (fail closed).
        self._asset_loader = asset_loader
        self._database_loader = database_loader
        self._monotonic = monotonic

    # ----- views -----

    def _is_hidden(self, job: Dict[str, Any]) -> bool:
        kind_id = job.get("kind", "")
        if job.get("stateReason") == REASON_LAUNCH_REJECTED:
            return True
        return kind_id not in self._registry() and kind_id.startswith(self._hidden_prefix)

    def view(self, job: Dict[str, Any], viewer: str, include_owner: bool = False) -> Dict[str, Any]:
        kind = self._registry().get(job.get("kind", ""))
        owner = job.get("ownerUserId") == viewer
        state = job.get("state", "")
        view: Dict[str, Any] = {
            "jobId": job["jobId"],
            "kind": kind.id if kind else UNKNOWN_KIND,
            "kindVersion": int(job.get("kindVersion", 0)) if kind else 0,
            "state": state,
            "stateReason": job.get("stateReason"),
            "createdAt": _iso(job.get("createdAt")),
            "updatedAt": _iso(job.get("updatedAt")),
            "endedAt": _iso(job.get("endedAt")),
            "expiresAt": _iso(job.get("expiresAt")),
            "databaseId": job.get("databaseId"),
            "assetId": job.get("assetId"),
            # Another user's job shows no params or progress: a kind may put names in them. Outputs come
            # from the kind's `outputs` hook for every reader (the kind decides what another reader may
            # learn), or, for a kind without it, the stored references for the owner only.
            "params": _load_params(job) if (kind and owner) else {},
            "progress": (job.get("progress") or {}) if owner else {},
            "outputs": self._outputs_of(job, kind, owner),
            "cancelRequestedAt": _iso(job.get("cancelRequestedAt")),
            # Advisory only: the cancel route decides again.
            "capabilities": {"canCancel": bool(owner and kind and kind.cancellable
                                              and states.is_open(state))},
        }
        if include_owner:
            view["ownerUserId"] = job.get("ownerUserId")
        return view

    def _outputs_of(self, job: Dict[str, Any], kind: Optional[JobKind], owner: bool) -> List[Dict[str, Any]]:
        if kind is not None and kind.outputs is not None:
            try:
                listed = kind.outputs(dict(job))
            except Exception:
                logger.exception("Job kind outputs failed")
                return []
            if (not isinstance(listed, list) or len(listed) > MAX_OUTPUTS
                    or not all(isinstance(o, dict) and _is_output_id(o.get("id")) for o in listed)
                    or len(json.dumps(listed, default=str)) > MAX_OUTPUTS_BYTES):
                logger.error("Job kind outputs answer is outside the contract")
                return []
            return json.loads(json.dumps(listed, default=str))
        return (job.get("outputs") or []) if owner else []

    # ----- asset check -----

    def _require_asset_read(self, ctx: JobContext, database_id: str, asset_id: str) -> Dict[str, Any]:
        """GET on the asset, decided by the framework, and the asset record. Any failure is the same
        generic 403."""
        try:
            asset = self._asset_loader(database_id, asset_id) if self._asset_loader else None
            if not asset or ctx.enforcer is None:
                raise JobError(403, MESSAGE_NOT_AUTHORIZED)
            obj = dict(asset)
            obj["object__type"] = "asset"
            if not ctx.enforcer.enforce(obj, "GET"):
                raise JobError(403, MESSAGE_NOT_AUTHORIZED)
            return asset
        except JobError:
            raise
        except Exception:
            logger.exception("Asset read check failed")
            raise JobError(403, MESSAGE_NOT_AUTHORIZED)

    def _require_database_read(self, ctx: JobContext, database_id: str) -> Dict[str, Any]:
        """GET on the database, decided by the framework, and the database record. Any failure is the
        same generic 403."""
        try:
            database = self._database_loader(database_id) if self._database_loader else None
            if not database or ctx.enforcer is None:
                raise JobError(403, MESSAGE_NOT_AUTHORIZED)
            obj = dict(database)
            obj["object__type"] = "database"
            if not ctx.enforcer.enforce(obj, "GET"):
                raise JobError(403, MESSAGE_NOT_AUTHORIZED)
            return database
        except JobError:
            raise
        except Exception:
            logger.exception("Database read check failed")
            raise JobError(403, MESSAGE_NOT_AUTHORIZED)

    def _require_scope_read(self, ctx: JobContext, database_id: Optional[str],
                            asset_id: Optional[str]) -> JobContext:
        """The framework's own check of a job's scope, and the context the kind hooks get: GET on the
        asset of an asset job, GET on the database of a database job, nothing for a deployment-level job."""
        level = scope_level(database_id, asset_id)
        if level == SCOPE_ASSET:
            asset = self._require_asset_read(ctx, database_id, asset_id)
            return JobContext(user_id=ctx.user_id, enforcer=ctx.enforcer, asset=asset, claims=ctx.claims)
        if level == SCOPE_DATABASE:
            database = self._require_database_read(ctx, database_id)
            return JobContext(user_id=ctx.user_id, enforcer=ctx.enforcer, database=database, claims=ctx.claims)
        return ctx

    # ----- reconcile -----

    def _valid_update(self, job: Dict[str, Any], update: Any) -> Optional[Dict[str, Any]]:
        """Reduce a kind's reconcile answer to the fields the framework accepts, or None."""
        if not isinstance(update, dict):
            return None
        values: Dict[str, Any] = {}
        new_state = update.get("state")
        if new_state is not None:
            if new_state not in states.ALL_STATES or not states.can_transition(job.get("state", ""), new_state):
                return None
            values["state"] = new_state
        reason = update.get("stateReason")
        if reason is not None:
            if (not isinstance(reason, str) or not 0 < len(reason) <= MAX_STATE_REASON_LENGTH
                    or not all(c.isalnum() or c in "_.-" for c in reason)
                    or reason == REASON_LAUNCH_REJECTED):
                return None
            values["stateReason"] = reason
        progress = update.get("progress")
        if progress is not None:
            if not isinstance(progress, dict) or len(json.dumps(progress, default=str)) > MAX_PROGRESS_BYTES:
                return None
            values["progress"] = json.loads(json.dumps(progress, default=str))
        outputs = update.get("outputs")
        if outputs is not None:
            if (not isinstance(outputs, list) or len(outputs) > MAX_OUTPUTS
                    or len(json.dumps(outputs, default=str)) > MAX_OUTPUTS_BYTES):
                return None
            values["outputs"] = json.loads(json.dumps(outputs, default=str))
        backend_ref = update.get("backendRef")
        if backend_ref is not None:
            # Only a row whose launch recorded none adopts one (the run the kind found by job id); a
            # recorded reference never changes.
            if job.get("backendRef") or not isinstance(backend_ref, dict) or not backend_ref or len(
                    json.dumps(backend_ref, default=str)) > MAX_BACKEND_REF_BYTES:
                return None
            values["backendRef"] = json.loads(json.dumps(backend_ref, default=str))
        return values or None

    def _reconcile_one(self, job: Dict[str, Any], deadline: float) -> Dict[str, Any]:
        kind = self._registry().get(job.get("kind", ""))
        if kind is None or kind.reconcile is None or not states.is_open(job.get("state", "")):
            return job
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            return job  # out of budget: the row stays stale and the next read tries again
        update: Any = None
        try:
            update = call_with_deadline(kind.reconcile, min(kind.reconcile_timeout_seconds, remaining),
                                        dict(job))
        except DeadlineExceeded:
            logger.warning("Job kind reconcile timed out")
        except Exception:
            logger.exception("Job kind reconcile failed")
        values = self._valid_update(job, update) if update else None
        if not values:
            # Nothing to write, or the kind failed or timed out: note the attempt so a failing kind
            # is not called again on every read.
            self.store.touch_reconciled(job["jobId"], self._clock())
            return job
        if values.get("state") in states.TERMINAL_STATES:
            ended = self._clock()
            values["endedAt"] = ended
            values["expiresAt"] = terminal_expiry(ended, kind.retention_days)
        try:
            # Conditioned on the exact state and version this call read, so a concurrent writer
            # (cancel, another reader's reconcile) is never overwritten with a stale snapshot.
            return self.store.update(job["jobId"], {job["state"]}, values,
                                     expected_version=job.get("version"))
        except JobNotUpdated:
            return job  # another writer moved it; the next read sees that

    def reconcile_page(self, jobs: List[Dict[str, Any]], max_rows: int = RECONCILE_MAX_PER_LIST
                       ) -> List[Dict[str, Any]]:
        """Reconcile the open, stale rows of one page: at most ``max_rows`` of them, inside one
        wall-clock budget, each kind call inside the kind's own timeout."""
        now = self._clock()
        deadline = self._monotonic() + RECONCILE_TIME_BUDGET_SECONDS
        budget = max_rows
        result = []
        for job in jobs:
            last = max(int(job.get("updatedAt", 0)), int(job.get("reconciledAt", 0)))
            settled = bool(job.get("backendRef")) or now - int(job.get("createdAt", 0)) >= LAUNCH_SETTLE_SECONDS
            if (budget > 0 and settled and states.is_open(job.get("state", ""))
                    and now - last >= RECONCILE_MIN_AGE_SECONDS):
                budget -= 1
                job = self._reconcile_one(job, deadline)
            result.append(job)
        return result

    # ----- own jobs -----

    def _own_job(self, ctx: JobContext, job_id: str, consistent: bool = False) -> Dict[str, Any]:
        job = self.store.get(job_id, consistent=consistent) if is_valid_job_id(job_id) else None
        if not job or job.get("ownerUserId") != ctx.user_id or self._is_hidden(job):
            raise JobError(404, MESSAGE_NOT_FOUND)
        return job

    def get_job(self, ctx: JobContext, job_id: str) -> Dict[str, Any]:
        job = self._own_job(ctx, job_id)
        # An owner who has lost access to the job's asset or database no longer reads its params or progress:
        # the scope read runs again, and a refusal is the same 404 as an unknown job.
        try:
            self._require_scope_read(ctx, job.get("databaseId"), job.get("assetId"))
        except JobError:
            raise JobError(404, MESSAGE_NOT_FOUND)
        return self.view(self.reconcile_page([job], RECONCILE_MAX_PER_GET)[0], ctx.user_id)

    @staticmethod
    def _check_filters(kind: Optional[str], state: Optional[str], database_id: Optional[str],
                       asset_id: Optional[str]) -> None:
        if state and state not in states.ALL_STATES:
            raise JobError(400, "Invalid state filter")
        if kind and not (len(kind) <= kinds_module.KIND_ID_MAX_LENGTH and KIND_ID_PATTERN.match(kind)):
            raise JobError(400, "Invalid kind filter")
        for value in (database_id, asset_id):
            if value and not is_valid_scope_id(value):
                raise JobError(400, "Invalid databaseId or assetId")

    def list_jobs(self, ctx: JobContext, page_size: int, start_key: Optional[Dict[str, Any]],
                  kind: Optional[str] = None, state: Optional[str] = None,
                  database_id: Optional[str] = None, asset_id: Optional[str] = None
                  ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        self._check_filters(kind, state, database_id, asset_id)
        if asset_id and not database_id:
            raise JobError(400, "assetId needs databaseId")
        size = max(1, min(page_size, MAX_PAGE_SIZE))
        # databaseId and assetId: the caller's jobs of that asset; databaseId alone: the caller's jobs of
        # that database (database-level jobs, not the jobs of its assets).
        scope = scope_key(database_id, asset_id)
        # A hidden row does not count toward the page: the store reads on until the page is full.
        def keep(job: Dict[str, Any]) -> bool:
            return not self._is_hidden(job)
        if scope:
            items, key = self.store.list_by_scope(scope, size, start_key, owner=ctx.user_id,
                                                  kind=kind, state=state, keep=keep)
        else:
            items, key = self.store.list_by_owner(ctx.user_id, size, start_key, kind=kind, state=state,
                                                  keep=keep)
        items = self.reconcile_page(items)
        return [self.view(job, ctx.user_id) for job in items], key

    def list_all_users(self, ctx: JobContext, page_size: int, start_key: Optional[Dict[str, Any]],
                       database_id: Optional[str], asset_id: Optional[str],
                       kind: Optional[str] = None, state: Optional[str] = None
                       ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """One asset's or one database's jobs, every user's. The caller needs GET on the asset (with
        ``assetId``) or on the database (``databaseId`` alone), checked here once, a ``job`` GET grant per
        job and the kind's own read checks. ``databaseId`` is required: there is no deployment-wide list, so
        deployment-level jobs are never shared."""
        if not database_id:
            raise JobError(400, "databaseId is required")
        self._check_filters(kind, state, database_id, asset_id)
        has_type = getattr(ctx.enforcer, "policy_has_object_type", None)
        if ctx.enforcer is None or has_type is None or not has_type("job"):
            raise JobError(403, MESSAGE_NOT_AUTHORIZED)
        ctx = self._require_scope_read(ctx, database_id, asset_id)
        size = max(1, min(page_size, MAX_PAGE_SIZE))
        def keep(job: Dict[str, Any]) -> bool:
            # A row the caller may not see does not count toward the page: the store reads on until the page is
            # full or the index is exhausted within its read budget.
            registered = self._registry().get(job.get("kind", ""))
            if registered is None or self._is_hidden(job) or not registered.shared_view:
                return False  # hidden or unknown kinds, and kinds that keep their jobs creator-bound, are never shared
            return self._may_read_shared(ctx, job, registered)
        visible, key = self.store.list_by_scope(scope_key(database_id, asset_id), size, start_key,
                                                kind=kind, state=state, keep=keep)
        # S-9 (decided): the shared view reconciles within the same per-request budget as a list (3 rows,
        # 2 s), through the kind's own hook, and its writes are the same conditional state moves (exact state
        # and version) plus the reconciledAt marker; it never writes another field of another user's row.
        visible = self.reconcile_page(visible)
        return [self.view(job, ctx.user_id, include_owner=True) for job in visible], key

    def _may_read_shared(self, ctx: JobContext, job: Dict[str, Any], kind: JobKind) -> bool:
        job_object = {
            "object__type": "job", "jobId": job["jobId"], "jobKind": kind.id,
            "databaseId": job.get("databaseId", ""), "jobAssetId": job.get("assetId", ""),
            "jobOwnerUserId": job.get("ownerUserId", ""),
        }
        try:
            if not ctx.enforcer.enforce(job_object, "GET"):
                return False
            for obj, action in kind.authorize_read(ctx, job):
                if not ctx.enforcer.enforce(obj, action):
                    return False
        except JobAccessDenied:
            return False
        except Exception:
            logger.exception("Job read authorization failed")
            return False
        return True

    def _passes_read_checks(self, ctx: JobContext, job: Dict[str, Any], kind: JobKind) -> bool:
        try:
            for obj, action in kind.authorize_read(ctx, job):
                if not ctx.enforcer.enforce(obj, action):
                    return False
        except JobAccessDenied:
            return False
        except Exception:
            logger.exception("Job read authorization failed")
            return False
        return True

    # ----- kinds -----

    def list_kinds(self, ctx: JobContext) -> List[Dict[str, Any]]:
        offered = []
        for kind in sorted(self._registry().values(), key=lambda k: k.id):
            try:
                if not kind.visible(ctx):
                    continue
            except Exception:
                logger.exception("Job kind visibility check failed")
                continue
            offered.append({
                "kind": kind.id, "version": kind.version, "displayNameKey": kind.display_name_key,
                "cancellable": kind.cancellable, "maxOpenPerUser": kind.max_open_per_user,
                "retentionDays": kind.retention_days, "paramsSchema": kind.params_model.schema(),
            })
        return offered

    # ----- create -----

    def _open_count(self, ctx: JobContext, kind: JobKind, limit: int) -> int:
        """Open jobs of this kind the caller holds, at most ``limit``. When the count reaches the cap,
        the counted rows are reconciled first (bounded), so jobs that already finished in their
        backend, and that nobody has read since, do not lock the user out."""
        ids = self.store.open_job_ids(ctx.user_id, kind.id, limit)
        if len(ids) < kind.max_open_per_user:
            return len(ids)
        rows = [job for job in (self.store.get(job_id) for job_id in ids) if job]
        rows = self.reconcile_page(rows, RECONCILE_MAX_PER_CAP_CHECK)
        still_open = sum(1 for job in rows if states.is_open(job.get("state", "")))
        # A row that vanished from the table between the index read and the get is not open.
        return still_open

    def create_job(self, ctx: JobContext, kind_id: Any, raw_params: Any
                   ) -> Tuple[Dict[str, Any], JobKind]:
        view, kind, _ = self.create_job_audited(ctx, kind_id, raw_params)
        return view, kind

    def create_job_audited(self, ctx: JobContext, kind_id: Any, raw_params: Any
                           ) -> Tuple[Dict[str, Any], JobKind, Dict[str, Any]]:
        """A create, with the kind's audit detail for the jobCreate record (see :func:`audit_detail_of`)."""
        kind = self._registry().get(kind_id) if isinstance(kind_id, str) else None
        if kind is None:
            raise JobError(404, MESSAGE_KIND_NOT_FOUND)
        try:
            visible = kind.visible(ctx)
        except Exception:
            logger.exception("Job kind visibility check failed")
            visible = False
        if not visible:
            raise JobError(404, MESSAGE_KIND_NOT_FOUND)
        if raw_params is None:
            raw_params = {}
        # The kind's cap (8 KB unless it declares up to 64 KB), before the params model and any
        # authorization hook run.
        limit = kind.max_params_bytes
        try:
            too_big = (not isinstance(raw_params, dict)
                       or len(json.dumps(raw_params, default=str)) > limit)
        except (RecursionError, ValueError, TypeError):
            too_big = True
        if too_big:
            raise JobError(400, _size_message(limit))
        try:
            params = kind.params_model.parse_obj(raw_params)
        except RecursionError:
            raise JobError(400, _size_message(limit))
        except Exception as error:
            raise JobError(400, _validation_message(error, kind))
        try:
            database_id, asset_id = kind.scope(params)
        except Exception:
            logger.exception("Job kind scope failed")
            raise JobError(400, "Invalid params")
        # None means absent; an empty string is a malformed id, not a missing one.
        if asset_id is not None and database_id is None:
            raise JobError(400, "Invalid databaseId or assetId")
        for value in (database_id, asset_id):
            if value is not None and not is_valid_scope_id(value):
                raise JobError(400, "Invalid databaseId or assetId")
        # The framework checks the scope itself (asset GET, or database GET); a kind cannot forget it.
        # The kind's own checks get the record, so it can add a check of its own (POST, say) without
        # reading the table. A deployment-level job has only the owner binding and the kind's authorize.
        ctx = self._require_scope_read(ctx, database_id, asset_id)
        try:
            for obj, action in kind.authorize(ctx, params):
                if not ctx.enforcer.enforce(obj, action):
                    raise JobError(403, MESSAGE_NOT_AUTHORIZED)
        except JobError:
            raise
        except JobAccessDenied:
            raise JobError(403, MESSAGE_NOT_AUTHORIZED)
        except Exception:
            logger.exception("Job kind authorization failed")
            raise JobError(403, MESSAGE_NOT_AUTHORIZED)
        cap = kind.max_open_per_user
        if self._open_count(ctx, kind, cap) >= cap:
            raise JobError(429, MESSAGE_LIMIT)

        plain_params = json.loads(params.json())
        job_id = new_job_id()
        redacted = kind.redact_params(dict(plain_params))
        record = build_record(job_id, kind.id, kind.version, ctx.user_id, states.QUEUED,
                              redacted, database_id, asset_id,
                              now=self._clock())
        # The row first: a backend run never exists without one, and the job id is the run's
        # idempotency token.
        self.store.create(record)
        # A soft cap: the row counts itself (added here, since the index may not show it yet), and more than
        # the cap open now means parallel creates overshot. The open index is eventually consistent, so
        # parallel creates can still pass together, by at most their number; a kind that needs a hard limit
        # enforces it in launch.
        open_now = set(self.store.open_job_ids(ctx.user_id, kind.id, cap + 1))
        open_now.add(job_id)
        if len(open_now) > cap:
            self.store.end_refused(job_id, REASON_LAUNCH_REJECTED, owner=ctx.user_id)
            raise JobError(429, MESSAGE_LIMIT)
        try:
            # The caller's context goes to launch only, as a separate argument: it is never on the record.
            caller = LaunchContext(ctx.claims, enforcer=ctx.enforcer, asset=ctx.asset,
                                   database=ctx.database)
            launched = kind.launch({**record, "params": plain_params, "idempotencyToken": job_id},
                                   caller) or {}
        except JobLaunchRejected as rejected:
            self.store.end_refused(job_id, REASON_LAUNCH_REJECTED, owner=ctx.user_id)
            raise _rejection(rejected, "Job could not be started", "a launch")
        except LAUNCH_OUTCOME_UNKNOWN as error:
            # The client gave up (a read or connect timeout, a dropped connection) and the backend may have started
            # the run anyway. The row stays QUEUED with no backend reference, and the reconcile of the kind decides
            # by job id once the launch has settled (adopt the run, or end the job FAILED launchLost). Ending it
            # here would leave a run that holds the user's cap or backend capacity with no job to show it.
            logger.warning("Job launch outcome unknown", extra={"jobId": job_id, "kind": kind.id,
                                                                "errorType": type(error).__name__})
            return self.view(record, ctx.user_id), kind, audit_detail_of(
                kind, record, json.loads(json.dumps(redacted, default=str)))
        except Exception:
            logger.exception("Job launch failed")
            self.store.end_refused(job_id, REASON_LAUNCH_FAILED)
            raise JobError(500, MESSAGE_INTERNAL)
        values: Dict[str, Any] = {}
        if launched.get("backendRef"):
            values["backendRef"] = launched["backendRef"]
        if launched.get("state") == states.RUNNING:
            values["state"] = states.RUNNING
        if values:
            try:
                record = self.store.update(job_id, {states.QUEUED}, values, expected_version=1)
            except JobNotUpdated:
                # Cancelled or reconciled in the instant since the row was written: show what is stored.
                record = self.store.get(job_id, consistent=True) or record
        return self.view(record, ctx.user_id), kind, audit_detail_of(kind, record, json.loads(json.dumps(redacted, default=str)))

    # ----- output links -----

    def output_url(self, ctx: JobContext, job_id: str, output_id: str) -> Dict[str, Any]:
        return self.output_url_audited(ctx, job_id, output_id)[0]

    def output_url_audited(self, ctx: JobContext, job_id: str, output_id: str
                           ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """An output link and the ids its audit record names (databaseId, assetId, ownerUserId), which are
        not returned to the caller."""
        """A short-lived link to one output of a job.

        The owner, or a reader who passes the shared-view checks (the ``job`` grant), may ask; the kind's
        ``authorize_read`` runs again for both. For a job with an asset, GET on the asset is checked again now, and
        the kind's ``output_url`` re-checks that the caller may fetch that output at this moment. An unknown
        job, a job the caller may not read, a kind without outputs and an unknown output are the same 404.
        """
        job = self.store.get(job_id) if is_valid_job_id(job_id) else None
        if not job or self._is_hidden(job) or not _is_output_id(output_id):
            raise JobError(404, MESSAGE_NOT_FOUND)
        kind = self._registry().get(job.get("kind", ""))
        if kind is None:
            raise JobError(404, MESSAGE_NOT_FOUND)
        owner = job.get("ownerUserId") == ctx.user_id
        if not callable(getattr(ctx.enforcer, "enforce", None)):
            raise JobError(404, MESSAGE_NOT_FOUND)
        # Another user's job only when it could be in a shared view: never a deployment-level job, never a job
        # of a kind that keeps its jobs creator-bound.
        if not owner and (scope_level(job.get("databaseId"), job.get("assetId")) not in (SCOPE_ASSET, SCOPE_DATABASE)
                          or not kind.shared_view):
            raise JobError(404, MESSAGE_NOT_FOUND)
        try:
            ctx = self._require_scope_read(ctx, job.get("databaseId"), job.get("assetId"))
        except JobError:
            # A reader who may no longer read the asset or database learns nothing about the job.
            raise JobError(404, MESSAGE_NOT_FOUND)
        # The kind's read authorization runs again for every caller (the owner too); another reader also
        # needs the shared-view `job` grant.
        allowed = self._may_read_shared(ctx, job, kind) if not owner else self._passes_read_checks(ctx, job, kind)
        if not allowed:
            raise JobError(404, MESSAGE_NOT_FOUND)
        if kind.output_url is None:
            raise JobError(404, MESSAGE_OUTPUT_NOT_FOUND)
        try:
            link = kind.output_url(ctx, dict(job), output_id)
        except JobAccessDenied:
            # The kind's own route check: the owner learns it is not allowed, another reader learns nothing.
            raise JobError(403, MESSAGE_NOT_AUTHORIZED) if owner else JobError(404, MESSAGE_NOT_FOUND)
        except JobActionRejected as rejected:
            raise _rejection(rejected, "Output not available", "an output link")
        except Exception:
            logger.exception("Job kind output link failed")
            raise JobError(500, MESSAGE_INTERNAL)
        if link is None:
            raise JobError(404, MESSAGE_OUTPUT_NOT_FOUND)
        url = link.get("url") if isinstance(link, dict) else None
        seconds = link.get("expiresInSeconds") if isinstance(link, dict) else None
        if (not isinstance(url, str) or not url.startswith("https://") or len(url) > MAX_OUTPUT_URL_LENGTH
                or not isinstance(seconds, int) or isinstance(seconds, bool)
                or not 0 < seconds <= MAX_OUTPUT_URL_SECONDS):
            logger.error("Job kind output link is outside the contract")
            raise JobError(500, MESSAGE_INTERNAL)
        audit_ids = {"databaseId": job.get("databaseId"), "assetId": job.get("assetId"),
                     "ownerUserId": job.get("ownerUserId")}
        return ({"jobId": job["jobId"], "outputId": output_id, "url": url, "expiresInSeconds": seconds},
                audit_ids)

    # ----- cancel -----

    def cancel_job(self, ctx: JobContext, job_id: str) -> Dict[str, Any]:
        return self.cancel_job_audited(ctx, job_id)[0]

    def cancel_job_audited(self, ctx: JobContext, job_id: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """A cancel, with the kind's audit detail for the jobCancel record (see :func:`audit_detail_of`)."""
        # A consistent read: a stop already requested must be seen, so the backend is not called twice.
        job = self._own_job(ctx, job_id, consistent=True)
        kind = self._registry().get(job.get("kind", ""))
        if kind is None or kind.cancel is None or not states.is_open(job.get("state", "")):
            raise JobError(409, MESSAGE_NOT_CANCELLABLE)
        if job.get("cancelRequestedAt"):
            # A stop was already requested: repeating the call does not call the backend again.
            return self.view(job, ctx.user_id), audit_detail_of(kind, job)
        try:
            outcome = kind.cancel(job)
        except Exception:
            logger.exception("Job cancel failed")
            raise JobError(500, MESSAGE_INTERNAL)
        now = self._clock()
        try:
            if outcome == CANCEL_CANCELLED:
                updated = self.store.update(job_id, states.OPEN_STATES, {
                    "state": states.CANCELLED, "cancelRequestedAt": now, "endedAt": now,
                    "expiresAt": terminal_expiry(now, kind.retention_days)})
            elif outcome == CANCEL_ACCEPTED:
                updated = self.store.update(job_id, states.OPEN_STATES, {"cancelRequestedAt": now})
            else:
                raise JobError(409, MESSAGE_NOT_CANCELLABLE)
        except JobNotUpdated:
            # The job ended or moved while the stop ran.
            current = self.store.get(job_id, consistent=True)
            if current and current.get("state") == states.CANCELLED and current.get("ownerUserId") == ctx.user_id:
                # The backend accepted the stop and the kind's own sync wrote CANCELLED first: the job is
                # cancelled, so the repeated or racing cancel is a success, not a conflict.
                return self.view(current, ctx.user_id), audit_detail_of(kind, current)
            if current and current.get("state") in states.TERMINAL_STATES:
                raise JobError(409, MESSAGE_NOT_CANCELLABLE)
            raise JobError(404, MESSAGE_NOT_FOUND)
        return self.view(updated, ctx.user_id), audit_detail_of(kind, updated)
