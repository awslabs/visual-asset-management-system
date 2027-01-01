# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The kind contract: what a feature supplies to run its work as a job.

A kind is a frozen :class:`JobKind`. The framework owns the record, the state machine, the routes,
owner binding, the asset read check of a scoped job and paging; the kind owns what is specific to its
work:

* ``params_model``: a Pydantic v1 model that validates the create request's ``params``.
* ``authorize``: the Tier 2 checks a create needs, as ``(object, action)`` pairs the framework
  evaluates with the caller's enforcer. Map them onto the existing permission objects. REQUIRED: pass
  the checks, or pass :func:`NO_EXTRA_CHECKS` to say on purpose that the route and the asset read
  check the framework makes for a scoped job are all the kind needs. There is no default, so a kind
  that forgets the hook fails at import instead of opening its create to every role with the route.
* ``authorize_read``: the checks a reader of someone else's job needs on top of the framework's asset
  read and ``job`` checks. REQUIRED, with the same marker.
* ``redact_params``: the stored copy of the params. REQUIRED: drop or mask anything secret, or pass
  :func:`PARAMS_NOT_SENSITIVE`. The stored copy is what the owner reads back and what the audit record
  of a create carries.
* ``launch``: start the backend run and return its reference. The job record is written first, so
  ``job["jobId"]`` is the idempotency token for the backend (pass it as a client request token or a
  run name). A create MUST be idempotent on the job id: a second launch with the same ``jobId`` returns
  the reference of the first run and never starts a second one; the kind implements that in ``launch``
  (the framework does not retry a launch today, but a Lambda retry or a future retry may). May raise
  :class:`JobLaunchRejected` (for example a full queue).
* ``reconcile``: read the backend run and report the job's current state. Idempotent, bounded by
  ``reconcile_timeout_seconds``, no side effects beyond the job's own row.
* ``cancel``: stop the backend run on a best-effort basis.
* ``outputs`` and ``output_url``: a pair, both or neither. ``outputs(job)`` lists the job's output
  references (``[{"id": ..., ...}]``, no payloads) for every reader the framework lets see the job, the
  shared view included, so the kind decides what another reader may learn. ``output_url(ctx, job,
  output_id)`` answers ``POST /jobs/{jobId}/outputs/{outputId}/url``: a short-lived link
  (``{"url": "https://...", "expiresInSeconds": n}``) after the kind re-checks, at that moment, that the
  caller may fetch that output; ``None`` is ``404``. The framework re-runs its own checks first (owner, or the
  shared-view checks; GET on the asset of a scoped job). A kind with neither lists the ``outputs`` its
  reconcile stored, to the owner only, and the link route answers ``404``.

Hooks that are not authorization (``reconcile``, ``cancel``, ``visible``, ``scope``) may be left out.
"""

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

LANE_CORE = "core"
LANE_ADDON = "addon"
LANE_CUSTOM = "custom"
LANES = (LANE_CORE, LANE_ADDON, LANE_CUSTOM)

# <lane>.<name>[.<name>...] with alphanumeric segments, at most 64 characters.
KIND_ID_PATTERN = re.compile(r"^(core|addon|custom)(\.[A-Za-z][A-Za-z0-9]{0,31}){1,3}$")
KIND_ID_MAX_LENGTH = 64

# What cancel returns.
CANCEL_CANCELLED = "cancelled"          # the job is cancelled now
CANCEL_ACCEPTED = "accepted"            # a stop was requested; reconcile confirms it
CANCEL_NOT_CANCELLABLE = "not_cancellable"

MAX_RETENTION_DAYS = 90
DEFAULT_RETENTION_DAYS = 7
MAX_OPEN_PER_USER_CEILING = 50
DEFAULT_RECONCILE_TIMEOUT_SECONDS = 2.0
MAX_RECONCILE_TIMEOUT_SECONDS = 10.0

AuthorizationCheck = Tuple[Dict[str, Any], str]


def NO_EXTRA_CHECKS(ctx: Any, subject: Any) -> List[AuthorizationCheck]:  # noqa: N802 - a marker
    """Explicit marker for ``authorize`` and ``authorize_read``: the kind adds no Tier 2 check of its
    own. Greppable in review; the route check, the owner binding and, for a scoped job, the asset read
    check of the framework still apply."""
    return []


def PARAMS_NOT_SENSITIVE(params: Dict[str, Any]) -> Dict[str, Any]:  # noqa: N802 - a marker
    """Explicit marker for ``redact_params``: the params hold nothing secret, store them as validated."""
    return params


class JobKindError(Exception):
    """A kind is malformed. Raised at import so a bad lane entry fails the build, never a request."""


# The statuses a launch refusal may answer with. Anything else is answered 500 (and logged), so a
# kind cannot make the create answer 200, 401, 403 or a redirect.
LAUNCH_REJECTED_STATUSES = frozenset({400, 404, 409, 429, 503})
# A machine-readable refusal code a client may branch on (for example a CLI exit code).
ERROR_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


class JobActionRejected(Exception):
    """A kind refused an action (a launch, an output link). ``status_code`` is one of
    :data:`LAUNCH_REJECTED_STATUSES`, ``message`` is shown to the caller, so it must be generic, and
    ``code`` is an optional machine-readable reason (:data:`ERROR_CODE_PATTERN`)."""

    def __init__(self, message: str, status_code: int = 409, code: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class JobLaunchRejected(JobActionRejected):
    """The backend refused the launch (a full queue, a limit, a state the params do not allow).

    The job row, written before the launch, is ended as ``FAILED`` with the reason ``launchRejected``
    and is hidden from every route. ``status_code`` is the HTTP status the create returns, one of
    :data:`LAUNCH_REJECTED_STATUSES`; ``message`` is shown to the caller, so it must be generic; ``code``
    (optional, :data:`ERROR_CODE_PATTERN`) is returned beside it for clients that branch on the refusal.
    """

    def __init__(self, message: str, status_code: int = 429, code: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class JobContext:
    """What a kind hook may read about the call. ``enforcer`` is the caller's Casbin enforcer.

    ``asset`` is the live asset record the framework loaded and checked GET on, for a job that has an
    asset (``authorize`` of a create and ``authorize_read`` of the shared view receive it), so a kind can
    build its own ``asset`` object check (for example POST) without reading the asset table itself.
    """

    user_id: str
    enforcer: Any = None
    asset: Optional[Dict[str, Any]] = None
    # The live database record the framework loaded and checked GET on, for a database-level job.
    database: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class JobKind:
    # Required, in this order: no permissive default for an authorization or redaction hook.
    id: str
    version: int
    display_name_key: str
    params_model: Any
    launch: Callable[[Dict[str, Any]], Dict[str, Any]]
    authorize: Callable[[JobContext, Any], List[AuthorizationCheck]]
    authorize_read: Callable[[JobContext, Dict[str, Any]], List[AuthorizationCheck]]
    redact_params: Callable[[Dict[str, Any]], Dict[str, Any]]
    reconcile: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None
    cancel: Optional[Callable[[Dict[str, Any]], str]] = None
    # A pair, both or neither (see the module docstring): the output references of a job, and the link
    # to one of them, re-authorized when it is requested.
    outputs: Optional[Callable[[Dict[str, Any]], List[Dict[str, Any]]]] = None
    output_url: Optional[Callable[[JobContext, Dict[str, Any], str], Optional[Dict[str, Any]]]] = None
    # The (databaseId, assetId) of validated params: three levels. (db, asset) is an asset job, checked by
    # the framework with GET on the asset; (db, None) is a database job, checked with GET on the database;
    # (None, None) is a deployment-level job: only the owner binding and the kind's own authorize apply.
    # (None, asset) is refused.
    scope: Callable[[Any], Tuple[Optional[str], Optional[str]]] = lambda params: (None, None)
    # Whether the caller is offered the kind in GET /jobs/kinds (and may try to create it).
    visible: Callable[[JobContext], bool] = lambda ctx: True
    retention_days: int = DEFAULT_RETENTION_DAYS
    max_open_per_user: int = 5
    reconcile_timeout_seconds: float = DEFAULT_RECONCILE_TIMEOUT_SECONDS
    # An add-on switch (common/addonFeatures.py); the kind is registered only while it is deployed.
    feature: Optional[str] = None

    @property
    def lane(self) -> str:
        return self.id.split(".", 1)[0]

    @property
    def cancellable(self) -> bool:
        return self.cancel is not None


def validate_kind(kind: Any) -> JobKind:
    """Check a lane entry and return it, or raise :class:`JobKindError`."""
    if not isinstance(kind, JobKind):
        raise JobKindError(f"A job kind lane entry must be a JobKind, got {type(kind).__name__}")
    if len(kind.id) > KIND_ID_MAX_LENGTH or not KIND_ID_PATTERN.match(kind.id):
        raise JobKindError(f"Job kind id {kind.id!r} is not <core|addon|custom>.<Name>")
    if not isinstance(kind.version, int) or kind.version < 1:
        raise JobKindError(f"Job kind {kind.id} needs a version of 1 or more")
    if not kind.display_name_key or not callable(kind.launch):
        raise JobKindError(f"Job kind {kind.id} needs a display name key and a launch function")
    if kind.params_model is None or not hasattr(kind.params_model, "parse_obj"):
        raise JobKindError(f"Job kind {kind.id} needs a Pydantic v1 params model")
    for hook in ("authorize", "authorize_read", "redact_params"):
        if not callable(getattr(kind, hook, None)):
            raise JobKindError(
                f"Job kind {kind.id} needs {hook}: pass the hook, or the explicit marker "
                f"({'PARAMS_NOT_SENSITIVE' if hook == 'redact_params' else 'NO_EXTRA_CHECKS'})")
    if not 1 <= kind.retention_days <= MAX_RETENTION_DAYS:
        raise JobKindError(f"Job kind {kind.id} retention_days must be 1 to {MAX_RETENTION_DAYS}")
    if not 1 <= kind.max_open_per_user <= MAX_OPEN_PER_USER_CEILING:
        raise JobKindError(
            f"Job kind {kind.id} max_open_per_user must be 1 to {MAX_OPEN_PER_USER_CEILING}")
    if not 0 < kind.reconcile_timeout_seconds <= MAX_RECONCILE_TIMEOUT_SECONDS:
        raise JobKindError(
            f"Job kind {kind.id} reconcile_timeout_seconds must be above 0 and at most "
            f"{MAX_RECONCILE_TIMEOUT_SECONDS:g}")
    if (kind.outputs is None) != (kind.output_url is None):
        raise JobKindError(f"Job kind {kind.id}: outputs and output_url go together")
    for hook in ("outputs", "output_url"):
        value = getattr(kind, hook)
        if value is not None and not callable(value):
            raise JobKindError(f"Job kind {kind.id}: {hook} must be callable")
    if kind.lane != LANE_ADDON and kind.feature:
        raise JobKindError(f"Job kind {kind.id}: only an add-on kind names a feature switch")
    if kind.lane == LANE_ADDON and not kind.feature:
        raise JobKindError(f"Job kind {kind.id}: an add-on kind must name its feature switch")
    return kind
