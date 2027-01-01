# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog add-on's job kinds on the core Jobs framework (``common/jobs``).

Three kinds, one per ROS 2 compute sub-switch: ``addon.assetDataCatalog.ros2.camera``, ``.pointCloud`` and
``.conversion``. ``common/addonJobKinds.py`` lists them; the registry offers a kind only while its sub-switch is on
(``feature``) and the switch is listed in ``ADDON_FEATURES_ENABLED`` (fail closed), so a deployment with
the switch off hides its jobs and refuses its creates.

The core jobs service (``handlers/jobs/jobsService.py``) runs these hooks. It holds no catalog, asset-bucket or Batch
permission: every hook calls the add-on's ROS 2 job function (``dataCatalogRos2Jobs.py``) with a synchronous
internal invocation, and that function does the work with its own role. The core service may invoke that one
function only (granted by the core stack while the function exists); its name arrives in
``ADDON_JOB_KIND_FUNCTION_NAME``.

The internal call is ``{"jobKindCall": {"op": <op>, ...}}``:

* ``authorize``: asset ``POST`` on the live asset row with the caller's claims (the framework has already
  checked asset ``GET``). Any answer but ``{"allowed": true}`` denies.
* ``launch``: validate the bag, take an asset slot, submit the Batch job. The framework has written the QUEUED row
  and passes its ``jobId`` as the idempotency token, so the function answers a repeated launch of the same job
  with the reference it already has. ``{"backendRef": ...}`` or a refusal ``{"status", "message", "code"?}``.
* ``reconcile`` and ``cancel``: the job's own row, brought to what Batch says, in framework terms.

The shared view needs no check of the kind's own (``NO_EXTRA_CHECKS``): the framework requires asset ``GET`` and the
``job`` grant. The params hold nothing secret (``PARAMS_NOT_SENSITIVE``). ``outputs`` is reserved by the framework;
a job's outputs are read through the add-on's own outputs route, which checks the caller again.

This module imports nothing that reads the add-on's tables at import, so the core service can load it.
"""

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from common.addonFeatures import (
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CAMERA,
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CONVERSION,
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_POINT_CLOUD,
)
from common.jobs import states
from common.jobs.kinds import (
    CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, NO_EXTRA_CHECKS, PARAMS_NOT_SENSITIVE, JobContext, JobKind,
    JobLaunchRejected,
)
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
# The statuses a launch refusal may carry; anything else reads as a 500. The framework ends a refused job's row
# and hides it, and answers with this status and message.
REFUSAL_STATUSES = (400, 404, 409, 429, 503)
# A reconcile is one synchronous call of the add-on function (Batch describe, one S3 read). The framework cuts it
# at this and keeps its own per-request budget.
RECONCILE_TIMEOUT_SECONDS = 5.0

_lambda_client = None


def _client():
    global _lambda_client
    if _lambda_client is None:
        import boto3
        from botocore.config import Config

        _lambda_client = boto3.client("lambda", config=Config(retries={"max_attempts": 5, "mode": "adaptive"},
                                                              read_timeout=25))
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


def _authorize(ctx: JobContext, params: Any) -> List:
    """A create needs asset ``POST``, decided by the add-on on the live asset row (the framework checked ``GET``).
    A denial raises, which the framework answers with its generic 403."""
    answer = _call("authorize", {"claims": _claims(ctx), "databaseId": params.databaseId,
                                 "assetId": params.assetId, "action": "POST"})
    if answer.get("allowed") is not True:
        raise PermissionError("asset POST denied")
    return []


def _launch_for(ros2_kind: str):
    def launch(job: Dict[str, Any]) -> Dict[str, Any]:
        answer = _call("launch", {"kind": ros2_kind, "jobId": job.get("idempotencyToken") or job["jobId"],
                                  "ownerUserId": job["ownerUserId"], "params": job.get("params") or {}})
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
        authorize_read=NO_EXTRA_CHECKS,
        redact_params=PARAMS_NOT_SENSITIVE,
        reconcile=_reconcile,
        cancel=_cancel,
        scope=_scope,
        reconcile_timeout_seconds=RECONCILE_TIMEOUT_SECONDS,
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
