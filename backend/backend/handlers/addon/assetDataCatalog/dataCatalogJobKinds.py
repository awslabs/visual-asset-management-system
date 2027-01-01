# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog add-on's job kinds on the core Jobs framework (``common/jobs``).

Three kinds, one per ROS 2 compute sub-switch: ``addon.assetDataCatalog.ros2.camera``, ``.pointCloud`` and
``.conversion``. ``common/addonJobKinds.py`` lists them; the registry offers a kind only while its sub-switch is on
(``feature``), so a deployment with the switch off hides its jobs and refuses its creates.

The core jobs service (``handlers/jobs/jobsService.py``) runs these hooks. It holds no catalog, asset-bucket or Batch
permission: every hook calls the add-on's ROS 2 job function (``dataCatalogRos2Jobs.py``) with a synchronous
internal invocation, and that function does the work with its own role. The core service may invoke that one
function only (granted by the core stack while the function exists); its name arrives in
``ADDON_JOB_KIND_FUNCTION_NAME``.

The internal call is ``{"jobKindCall": {"op": <op>, ...}}``:

* ``authorize``: Tier 2 on the live asset row with the caller's claims (``POST`` for a create, ``GET`` for the shared
  view). Any answer but ``{"allowed": true}`` denies.
* ``launch``: validate the bag, take an asset slot, submit the Batch job. ``{"backendRef": ...}`` or a refusal
  ``{"status", "message", "code"?}`` the framework returns as it is (no job row is written).
* ``reconcile`` and ``cancel``: the job's own row, brought to what Batch says, in framework terms.

This module imports nothing that reads the add-on's tables at import, so the core service can load it.
"""

import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from common.addonFeatures import (
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CAMERA,
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CONVERSION,
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_POINT_CLOUD,
)
from common.jobs import states
from common.jobs.kinds import CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, JobContext, JobKind, JobLaunchRejected
from models.addon.assetDataCatalogRos2 import ROS2_JOB_PARAMS_MODELS

FUNCTION_NAME_ENV = "ADDON_JOB_KIND_FUNCTION_NAME"
KIND_PREFIX = "addon.assetDataCatalog.ros2."
KIND_IDS = {"camera": KIND_PREFIX + "camera", "pointCloud": KIND_PREFIX + "pointCloud",
            "conversion": KIND_PREFIX + "conversion"}
_FEATURES = {"camera": ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CAMERA,
             "pointCloud": ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_POINT_CLOUD,
             "conversion": ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CONVERSION}
# A finished ROS 2 job is kept 30 days, as its catalog-state row was before the move.
RETENTION_DAYS = 30
MAX_OPEN_PER_USER = 20
# The statuses a launch refusal may carry; anything else reads as a 500.
REFUSAL_STATUSES = (400, 404, 409, 429, 503)
# The shared view reads one asset's jobs; its asset GET is asked once per caller and asset for this long.
_READ_DECISION_SECONDS = 5.0

_lambda_client = None
_read_decisions: Dict[Tuple[str, str, str], Tuple[float, bool]] = {}


def _client():
    global _lambda_client
    if _lambda_client is None:
        import boto3
        from botocore.config import Config

        _lambda_client = boto3.client("lambda", config=Config(retries={"max_attempts": 5, "mode": "adaptive"}))
    return _lambda_client


def _call(op: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """One synchronous call of the add-on function. A failed call, an unhandled error or an answer that is not an
    object raises, so the framework's generic error applies."""
    name = os.environ.get(FUNCTION_NAME_ENV)
    if not name:
        raise RuntimeError(f"{FUNCTION_NAME_ENV} is not configured")
    response = _client().invoke(FunctionName=name, InvocationType="RequestResponse",
                                Payload=json.dumps({"jobKindCall": {"op": op, **payload}}).encode("utf-8"))
    if response.get("FunctionError"):
        raise RuntimeError("The job kind function failed")
    answer = json.loads(response["Payload"].read() or b"{}")
    if not isinstance(answer, dict):
        raise RuntimeError("The job kind function answered with no object")
    return answer


def _claims(ctx: JobContext) -> Dict[str, Any]:
    claims = getattr(ctx.enforcer, "claims_and_roles", None)
    if not isinstance(claims, dict) or not claims.get("tokens"):
        raise PermissionError("no caller claims")
    return claims


def _scope(params: Any) -> Tuple[Optional[str], Optional[str]]:
    return params.databaseId, params.assetId


def _asset_allowed(ctx: JobContext, database_id: str, asset_id: str, action: str) -> bool:
    answer = _call("authorize", {"claims": _claims(ctx), "databaseId": database_id, "assetId": asset_id,
                                 "action": action})
    return answer.get("allowed") is True


def _authorize(ctx: JobContext, params: Any) -> List:
    """A create needs the asset POST, decided by the add-on on the live asset row. A denial raises, which the
    framework answers with its generic 403."""
    if not _asset_allowed(ctx, params.databaseId, params.assetId, "POST"):
        raise PermissionError("asset POST denied")
    return []


def _authorize_read(ctx: JobContext, job: Dict[str, Any]) -> List:
    """The shared view needs the asset GET. The route lists one asset's jobs, so the decision is asked once per
    caller and asset within a request and reused for the rest of the page."""
    database_id, asset_id = job.get("databaseId") or "", job.get("assetId") or ""
    key = (str(ctx.user_id), database_id, asset_id)
    now = time.monotonic()
    cached = _read_decisions.get(key)
    if cached is None or now - cached[0] > _READ_DECISION_SECONDS:
        if len(_read_decisions) > 256:
            _read_decisions.clear()
        cached = (now, bool(database_id and asset_id) and _asset_allowed(ctx, database_id, asset_id, "GET"))
        _read_decisions[key] = cached
    if not cached[1]:
        raise PermissionError("asset GET denied")
    return []


def _launch_for(ros2_kind: str):
    def launch(job: Dict[str, Any]) -> Dict[str, Any]:
        answer = _call("launch", {"kind": ros2_kind, "jobId": job["jobId"], "ownerUserId": job["ownerUserId"],
                                  "params": job.get("params") or {}})
        if answer.get("backendRef"):
            return {"backendRef": answer["backendRef"]}
        status = answer.get("status")
        message = answer.get("message")
        if status in REFUSAL_STATUSES and isinstance(message, str) and message:
            raise JobLaunchRejected(message, status)
        raise RuntimeError("The job kind function refused the launch without a reason")
    return launch


def _job_ref(job: Dict[str, Any]) -> Dict[str, Any]:
    return {"jobId": job["jobId"], "databaseId": job.get("databaseId"), "assetId": job.get("assetId")}


def _reconcile(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    answer = _call("reconcile", _job_ref(job))
    update = {name: answer[name] for name in ("state", "stateReason", "progress") if answer.get(name) is not None}
    if update.get("state") == job.get("state"):
        update.pop("state")
    return update or None


def _cancel(job: Dict[str, Any]) -> str:
    answer = _call("cancel", _job_ref(job))
    return CANCEL_CANCELLED if answer.get("outcome") == CANCEL_CANCELLED else CANCEL_NOT_CANCELLABLE


def _kind(ros2_kind: str) -> JobKind:
    return JobKind(
        id=KIND_IDS[ros2_kind],
        version=1,
        display_name_key=f"jobs.kinds.assetDataCatalog.ros2.{ros2_kind}",
        params_model=ROS2_JOB_PARAMS_MODELS[ros2_kind],
        launch=_launch_for(ros2_kind),
        authorize=_authorize,
        reconcile=_reconcile,
        cancel=_cancel,
        authorize_read=_authorize_read,
        scope=_scope,
        retention_days=RETENTION_DAYS,
        max_open_per_user=MAX_OPEN_PER_USER,
        feature=_FEATURES[ros2_kind],
    )


ASSET_DATA_CATALOG_JOB_KINDS: Tuple[JobKind, ...] = tuple(_kind(name) for name in ("camera", "pointCloud",
                                                                                     "conversion"))

# The framework state of each ROS 2 job state, and the reason a job carries into the framework. Used by the add-on
# function when it answers a reconcile.
FRAMEWORK_STATE = {"submitted": states.QUEUED, "running": states.RUNNING, "succeeded": states.SUCCEEDED,
                   "capped": states.SUCCEEDED, "failed": states.FAILED, "cancelled": states.CANCELLED}
