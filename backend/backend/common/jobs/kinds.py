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
* ``launch(job, caller)``: start the backend run and return its reference. ``caller`` is a
  :class:`LaunchContext`: the create call's normalized claims as the authorizer passed them (every key:
  ``tokens``, ``roles``, ``mfaEnabled``, ``apiKeyId``, ``externalAttributes``, custom keys), the caller's Casbin
  enforcer, and the scope records the framework
  loaded (``asset``, ``database``). A kind that decides what the run may touch from the caller (a query scope,
  a slot lease) uses it, so an MFA-less or API-key session keeps its narrowed roles; it never rebuilds claims
  from ``job["ownerUserId"]``. The context is transient: the framework never stores it on the job row, logs it
  or passes it to ``reconcile``, ``cancel``, ``outputs`` or ``output_url``, and a kind MUST NOT persist it
  (no copy on its own row, in a message, a run input or a log). Anything a later step needs is decided at
  launch and stored as the kind's own result (for example the compiled scope), never as the claims.
  The job record is written first, so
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

* ``max_params_bytes``: the largest create ``params`` the kind accepts, as JSON text, from 1 byte up to
  :data:`MAX_PARAMS_BYTES_CEILING` (64 KB); the default is :data:`DEFAULT_MAX_PARAMS_BYTES` (8 KB). The
  framework refuses a larger body with ``400`` before the params model and any authorization hook run. The
  API Gateway and Lambda request limits stay the outer bound.
* A refusal (:class:`JobLaunchRejected`, :class:`JobActionRejected`) may carry ``retry_after_seconds``: on a
  ``429`` or a ``503`` the framework answers it as ``retryAfterSeconds`` in the body and a ``Retry-After``
  header, in whole seconds from 1 to 900 (a larger value is cut to 900; a smaller one, or one on another
  status, is dropped).
* ``audit_detail(job, params)``: optional fields the core ``jobCreate`` and ``jobCancel`` audit records
  carry in their ``details``, so a kind keeps what its own audit records held (for example the literals of a
  search). ``job`` is the stored row, ``params`` the stored copy that ``redact_params`` returned, so a value
  the kind redacts never reaches the record. Return a dict of at most :data:`MAX_AUDIT_DETAIL_KEYS` keys
  named by :data:`AUDIT_DETAIL_KEY_PATTERN`, at most :data:`MAX_AUDIT_DETAIL_BYTES` as JSON. The audit writer
  redacts every value by key and cuts each one over its value cap to a hash and a preview. A result outside
  the contract, or a hook that raises, is left out and the record says so (:data:`AUDIT_DETAIL_OMITTED_KEY`);
  the create or cancel is not failed by it. Never put a secret, a credential or the caller's claims in it.

* A kind that replaces a feature with routes of its own also checks those routes: :func:`api_route_check` in
  ``authorize`` and ``authorize_read``, :func:`require_api_route` in ``output_url``. Otherwise a role an
  administrator denied the old route reaches the same work through ``/jobs``. The shipped permission templates
  grant ``POST /jobs`` to read-only roles, so a kind that writes checks a write action in ``authorize``.
* ``shared_view``: ``False`` keeps every job of the kind creator-bound (never in ``GET /jobs/all-users``, no
  link for another user). Another user never reaches a deployment-level job.
* A launch cut short: the row is written before ``launch``, so a request stopped after the backend started leaves
  an open row without ``backendRef``. The framework leaves such a row alone for ``service.LAUNCH_SETTLE_SECONDS``,
  then calls ``reconcile(job)`` with the job id only; the kind finds its run by ``jobId`` (its idempotency token)
  and may answer ``backendRef`` to adopt it, or reports what became of it. ``cancel`` may get such a row too.

Hooks that are not authorization (``reconcile``, ``cancel``, ``visible``, ``scope``, ``audit_detail``) may be
left out.
"""

import inspect
import json
import re
from dataclasses import dataclass, field
from types import MappingProxyType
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
# The create request's params, measured as their JSON text, before the params model runs. A kind may
# raise its own cap up to the ceiling; the API Gateway and Lambda body limits stay the outer bound.
DEFAULT_MAX_PARAMS_BYTES = 8192
MAX_PARAMS_BYTES_CEILING = 65536
# What an audit_detail hook may return: at most this many top-level keys, each named by the pattern,
# the whole JSON text at most this size. Each value is then redacted and cut to the audit record's value
# cap by the audit writer (customLogging/auditLogging.py), and the record to its record cap.
MAX_AUDIT_DETAIL_KEYS = 16
MAX_AUDIT_DETAIL_BYTES = 65536
AUDIT_DETAIL_KEY_PATTERN = re.compile(r"^[a-z][A-Za-z0-9]{0,47}$")
# The key the framework writes instead when a kind's detail is left out (invalid, too large, failed).
AUDIT_DETAIL_OMITTED_KEY = "kindDetailOmitted"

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


# A retry hint a refusal may carry: answered as ``retryAfterSeconds`` in the body and a ``Retry-After``
# header, on a 429 or a 503 only, within these bounds (a larger hint is cut to the maximum; a hint below
# the minimum, or on another status, is dropped).
RETRY_AFTER_STATUSES = frozenset({429, 503})
MIN_RETRY_AFTER_SECONDS = 1
MAX_RETRY_AFTER_SECONDS = 900


class JobAccessDenied(Exception):
    """A kind's own check denied the caller (raised by :func:`require_api_route`). The framework answers it as
    it answers any denied check: a generic ``403`` on a create, a job left out of the shared view, and a ``404``
    on an output link of another user's job (``403`` for the owner). The message is never returned."""


# A concrete API path a kind may name in a route check: absolute, no query, no dot segment, bounded.
API_ROUTE_PATH_PATTERN = re.compile(r"^(/[A-Za-z0-9._~%@:+-]+)+/?$")
API_ROUTE_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH"})
MAX_API_ROUTE_PATH_LENGTH = 1024


def api_route_check(method: str, concrete_path: str) -> "AuthorizationCheck":
    """The Tier 1 check of another route, as an ``(object, action)`` pair ``authorize`` and ``authorize_read``
    return: the caller's roles must allow ``method`` on ``concrete_path`` (the real path, ids filled in, as API
    Gateway would pass it). A kind that replaces a feature with its own routes returns the check of the route it
    replaces, so a role an administrator denied that route cannot reach the same work through ``/jobs``.
    Raises :class:`JobKindError` for a malformed method or path, which the framework answers as a denial."""
    if method not in API_ROUTE_METHODS:
        raise JobKindError("api_route_check needs an HTTP method")
    if (not isinstance(concrete_path, str) or len(concrete_path) > MAX_API_ROUTE_PATH_LENGTH
            or not API_ROUTE_PATH_PATTERN.match(concrete_path)
            or any(segment in (".", "..") for segment in concrete_path.split("/"))):
        raise JobKindError("api_route_check needs a concrete absolute path")
    return {"object__type": "api", "route__path": concrete_path}, method


def require_api_route(ctx: Any, method: str, concrete_path: str) -> None:
    """The same check inside a hook that returns no check list (``output_url``): raises
    :class:`JobAccessDenied` unless the caller's enforcer allows ``method`` on ``concrete_path``. A malformed
    path, a missing enforcer or an enforcer error is a denial."""
    try:
        obj, action = api_route_check(method, concrete_path)
        allowed = bool(getattr(ctx, "enforcer", None) is not None and ctx.enforcer.enforce(obj, action))
    except Exception:
        allowed = False
    if not allowed:
        raise JobAccessDenied("route not allowed")


# Details a refusal may carry beside its message and code: a flat object of at most this many keys, each
# named by the pattern, each value a string (at most MAX_REFUSAL_DETAIL_STRING characters), a number or a
# boolean, the whole JSON text at most MAX_REFUSAL_DETAILS_BYTES. Anything else drops the details (the
# message and code stay).
MAX_REFUSAL_DETAIL_KEYS = 8
MAX_REFUSAL_DETAIL_STRING = 256
MAX_REFUSAL_DETAILS_BYTES = 2048
REFUSAL_DETAIL_KEY_PATTERN = re.compile(r"^[a-z][A-Za-z0-9]{0,47}$")


def bounded_details(value: Any) -> Optional[Dict[str, Any]]:
    """The refusal details the framework answers with, or None when there are none or they are outside the
    contract (see :data:`MAX_REFUSAL_DETAIL_KEYS`). Never raises."""
    if value is None or not isinstance(value, dict) or not value or len(value) > MAX_REFUSAL_DETAIL_KEYS:
        return None
    result: Dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not REFUSAL_DETAIL_KEY_PATTERN.match(key):
            return None
        if isinstance(item, bool):
            result[key] = item
        elif isinstance(item, int):
            result[key] = item
        elif isinstance(item, float):
            if item != item or item in (float("inf"), float("-inf")):
                return None
            result[key] = item
        elif isinstance(item, str) and len(item) <= MAX_REFUSAL_DETAIL_STRING:
            result[key] = item
        else:
            return None
    try:
        if len(json.dumps(result)) > MAX_REFUSAL_DETAILS_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return result


class JobActionRejected(Exception):
    """A kind refused an action (a launch, an output link). ``status_code`` is one of
    :data:`LAUNCH_REJECTED_STATUSES`, ``message`` is shown to the caller, so it must be generic,
    ``code`` is an optional machine-readable reason (:data:`ERROR_CODE_PATTERN`),
    ``retry_after_seconds`` an optional wait the caller may retry after (429 and 503 only, bounded by
    :data:`MIN_RETRY_AFTER_SECONDS` and :data:`MAX_RETRY_AFTER_SECONDS`) and ``details`` an optional flat object
    returned beside the message (:func:`bounded_details`; for example ``{"reason": "tableNotJoinable"}`` or the
    limit a request passed). Details are shown to the caller: generic values only, never a secret or a value of
    another user."""

    def __init__(self, message: str, status_code: int = 409, code: Optional[str] = None,
                 retry_after_seconds: Optional[float] = None, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.retry_after_seconds = retry_after_seconds
        self.details = details


class JobLaunchRejected(JobActionRejected):
    """The backend refused the launch (a full queue, a limit, a state the params do not allow).

    The job row, written before the launch, is ended as ``FAILED`` with the reason ``launchRejected``
    and is hidden from every route. ``status_code`` is the HTTP status the create returns, one of
    :data:`LAUNCH_REJECTED_STATUSES`; ``message`` is shown to the caller, so it must be generic; ``code``
    (optional, :data:`ERROR_CODE_PATTERN`) is returned beside it for clients that branch on the refusal;
    ``retry_after_seconds`` (optional, 429 and 503 only) is returned as ``retryAfterSeconds`` and a
    ``Retry-After`` header.
    """

    def __init__(self, message: str, status_code: int = 429, code: Optional[str] = None,
                 retry_after_seconds: Optional[float] = None, details: Optional[Dict[str, Any]] = None):
        super().__init__(message, status_code, code, retry_after_seconds, details)


def bounded_retry_after(status_code: int, value: Any) -> Optional[int]:
    """The retry hint the framework answers with, or None: whole seconds (rounded up), only on a 429 or
    a 503, cut to :data:`MAX_RETRY_AFTER_SECONDS`; a value below the minimum or not a number is dropped."""
    if status_code not in RETRY_AFTER_STATUSES or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < MIN_RETRY_AFTER_SECONDS:  # NaN, zero, negative
        return None
    if value >= MAX_RETRY_AFTER_SECONDS:
        return MAX_RETRY_AFTER_SECONDS
    return int(-(-value // 1))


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
    # The normalized claims of the request, kept only to build the LaunchContext of a create. Not shown in
    # repr; a hook other than launch does not read it.
    claims: Optional[Dict[str, Any]] = field(default=None, repr=False, compare=False)
    # The live database record the framework loaded and checked GET on, for a database-level job.
    database: Optional[Dict[str, Any]] = None


def _frozen(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _frozen(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(v) for v in value)
    return value


class LaunchContext:
    """The caller of a create, handed to ``launch`` only. Transient: never stored, never logged.

    ``claims`` is a read-only copy of every normalized claim the authorizer passed (``tokens``, ``roles``,
    ``mfaEnabled``, ``apiKeyId``, ``authMethod``, ``externalAttributes`` and any custom claim key a fork adds), so
    the effective roles are the caller's for this request:
    an MFA-less session or an API-key session carries its narrowed roles, not the owner's full roles.
    ``enforcer`` is the caller's Casbin enforcer for this request (built from those claims). ``asset`` and
    ``database`` are the scope records the framework loaded and checked. ``repr`` and ``str`` name no value,
    so a log line that formats the context shows nothing of it.
    """

    __slots__ = ("_claims", "_enforcer", "_asset", "_database")

    def __init__(self, claims: Optional[Dict[str, Any]], enforcer: Any = None,
                 asset: Optional[Dict[str, Any]] = None, database: Optional[Dict[str, Any]] = None):
        source = claims if isinstance(claims, dict) else {}
        # Every key the authorizer passed (externalAttributes and a fork's custom claim keys included), so a
        # kind that builds an enforcer of its own decides with the same claims the create was decided with.
        object.__setattr__(self, "_claims", _frozen({k: v for k, v in source.items() if isinstance(k, str)}))
        object.__setattr__(self, "_enforcer", enforcer)
        object.__setattr__(self, "_asset", _frozen(asset) if asset is not None else None)
        object.__setattr__(self, "_database", _frozen(database) if database is not None else None)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("LaunchContext is read-only")

    def __repr__(self) -> str:
        return "LaunchContext(<caller, not shown>)"

    __str__ = __repr__

    def __reduce__(self):
        # Not picklable: a kind must not serialize the caller into a message or a run input.
        raise TypeError("LaunchContext is transient and cannot be serialized")

    @property
    def claims(self) -> Any:
        return self._claims

    @property
    def user_id(self) -> str:
        tokens = self._claims.get("tokens") or ()
        return tokens[0] if tokens else ""

    @property
    def roles(self) -> Tuple[str, ...]:
        return tuple(self._claims.get("roles") or ())

    @property
    def mfa_enabled(self) -> bool:
        return bool(self._claims.get("mfaEnabled"))

    @property
    def api_key_id(self) -> Optional[str]:
        return self._claims.get("apiKeyId")

    @property
    def enforcer(self) -> Any:
        return self._enforcer

    @property
    def asset(self) -> Any:
        return self._asset

    @property
    def database(self) -> Any:
        return self._database

    def claims_dict(self) -> Dict[str, Any]:
        """A plain, mutable copy of the claims for an API that takes a claims dict (for example a
        CasbinEnforcer of another module). Use it in the call; do not keep it."""
        def thaw(value: Any) -> Any:
            if isinstance(value, MappingProxyType):
                return {k: thaw(v) for k, v in value.items()}
            if isinstance(value, tuple):
                return [thaw(v) for v in value]
            return value
        return thaw(self._claims)


@dataclass(frozen=True)
class JobKind:
    # Required, in this order: no permissive default for an authorization or redaction hook.
    id: str
    version: int
    display_name_key: str
    params_model: Any
    launch: Callable[[Dict[str, Any], "LaunchContext"], Dict[str, Any]]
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
    # Whether other users may ever see a job of this kind (GET /jobs/all-users, an output link of another
    # user's job). False keeps every job creator-bound, whatever the caller's job grant.
    shared_view: bool = True
    # The largest create params (JSON text) the kind accepts, checked before any authorization hook.
    max_params_bytes: int = DEFAULT_MAX_PARAMS_BYTES
    # Extra fields for the core jobCreate and jobCancel audit records: audit_detail(job, params) with the
    # stored row and the stored (redacted) params; see the module docstring.
    audit_detail: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None

    @property
    def lane(self) -> str:
        return self.id.split(".", 1)[0]

    @property
    def cancellable(self) -> bool:
        return self.cancel is not None


def _takes_two_positionals(fn: Callable) -> bool:
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return True  # a builtin or C callable: cannot tell, leave it to the call
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return any(p.kind == p.VAR_POSITIONAL for p in params) or len(positional) >= 2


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
    if not _takes_two_positionals(kind.launch):
        raise JobKindError(f"Job kind {kind.id}: launch takes (job, caller)")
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
    if (isinstance(kind.max_params_bytes, bool) or not isinstance(kind.max_params_bytes, int)
            or not 1 <= kind.max_params_bytes <= MAX_PARAMS_BYTES_CEILING):
        raise JobKindError(
            f"Job kind {kind.id} max_params_bytes must be 1 to {MAX_PARAMS_BYTES_CEILING}")
    if not isinstance(kind.shared_view, bool):
        raise JobKindError(f"Job kind {kind.id}: shared_view must be True or False")
    if kind.audit_detail is not None and not callable(kind.audit_detail):
        raise JobKindError(f"Job kind {kind.id}: audit_detail must be callable")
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
