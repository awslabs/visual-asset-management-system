# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The kind contract: what a feature supplies to run its work as a job.

A kind is a frozen :class:`JobKind`. The framework owns the record, the state machine, the routes,
owner binding and paging; the kind owns what is specific to its work:

* ``params_model``: a Pydantic v1 model that validates the create request's ``params``.
* ``authorize``: the Tier 2 checks a create needs, as ``(object, action)`` pairs the framework
  evaluates with the caller's enforcer. Map them onto the existing permission objects (an asset
  GET, for instance); the framework adds no check of its own for a create beyond the route and the
  kind's own list.
* ``launch``: start the backend run and return its reference. May raise :class:`JobLaunchRejected`
  (for example a full queue) so that no row is written.
* ``reconcile``: read the backend run and report the job's current state. Idempotent, bounded, no
  side effects beyond the job's own row. The framework calls it at most for a page, only for open
  rows not touched for a while.
* ``cancel``: stop the backend run on a best-effort basis.
* ``outputs``: references the caller may fetch. Each is re-authorized when it is fetched, not only
  when the job is created.

Optional hooks default to the permissive no-op, never to an extra grant.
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

# What reconcile and cancel return.
CANCEL_CANCELLED = "cancelled"          # the job is cancelled now
CANCEL_ACCEPTED = "accepted"            # a stop was requested; reconcile confirms it
CANCEL_NOT_CANCELLABLE = "not_cancellable"

MAX_RETENTION_DAYS = 90
DEFAULT_RETENTION_DAYS = 7
MAX_OPEN_PER_USER_CEILING = 50

AuthorizationCheck = Tuple[Dict[str, Any], str]


class JobKindError(Exception):
    """A kind is malformed. Raised at import so a bad lane entry fails the build, never a request."""


class JobLaunchRejected(Exception):
    """The backend refused the launch (queue full, throttled). No job row is written.

    ``status_code`` is the HTTP status the create returns (429 or 503); ``message`` is shown to the
    caller, so it must be generic.
    """

    def __init__(self, message: str, status_code: int = 429):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class JobContext:
    """What a kind hook may read about the call. ``enforcer`` is the caller's Casbin enforcer."""

    user_id: str
    enforcer: Any = None


@dataclass(frozen=True)
class JobKind:
    id: str
    version: int
    display_name_key: str
    params_model: Any
    launch: Callable[[Dict[str, Any]], Dict[str, Any]]
    authorize: Callable[[JobContext, Any], List[AuthorizationCheck]] = lambda ctx, params: []
    reconcile: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None
    cancel: Optional[Callable[[Dict[str, Any]], str]] = None
    outputs: Optional[Callable[[Dict[str, Any]], List[Dict[str, Any]]]] = None
    # Tier 2 checks a reader of someone else's job needs on top of the framework's `job` check
    # (for example GET on the job's asset). Used by the shared view only.
    authorize_read: Callable[[JobContext, Dict[str, Any]], List[AuthorizationCheck]] = (
        lambda ctx, job: [])
    # The stored copy of the params: drop or mask anything secret. Default stores them as validated.
    redact_params: Callable[[Dict[str, Any]], Dict[str, Any]] = lambda params: params
    # Which scope a job of this kind carries: the (databaseId, assetId) of validated params.
    scope: Callable[[Any], Tuple[Optional[str], Optional[str]]] = lambda params: (None, None)
    # Whether the caller is offered the kind in GET /jobs/kinds (and may try to create it).
    visible: Callable[[JobContext], bool] = lambda ctx: True
    retention_days: int = DEFAULT_RETENTION_DAYS
    max_open_per_user: int = 5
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
    if not 1 <= kind.retention_days <= MAX_RETENTION_DAYS:
        raise JobKindError(f"Job kind {kind.id} retention_days must be 1 to {MAX_RETENTION_DAYS}")
    if not 1 <= kind.max_open_per_user <= MAX_OPEN_PER_USER_CEILING:
        raise JobKindError(
            f"Job kind {kind.id} max_open_per_user must be 1 to {MAX_OPEN_PER_USER_CEILING}")
    if kind.lane != LANE_ADDON and kind.feature:
        raise JobKindError(f"Job kind {kind.id}: only an add-on kind names a feature switch")
    if kind.lane == LANE_ADDON and not kind.feature:
        raise JobKindError(f"Job kind {kind.id}: an add-on kind must name its feature switch")
    return kind
