# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog add-on's job kinds on the core Jobs framework (``common/jobs``).

Three kinds, one per ROS 2 compute sub-switch: ``addon.assetDataCatalog.ros2.camera``, ``.pointCloud`` and
``.conversion``. ``common/addonJobKinds.py`` lists them; the registry offers a kind only while its sub-switch is on
(``feature``) and the switch is listed in ``ADDON_FEATURES_ENABLED`` (fail closed), so a deployment with
the switch off hides its jobs and refuses its creates.

The core jobs service (``handlers/jobs/jobsService.py``) runs these hooks. It holds no catalog, asset-bucket or Batch
permission: ``launch``, ``reconcile`` and ``cancel`` call the add-on's ROS 2 job function (``dataCatalogRos2Jobs.py``)
with a synchronous internal invocation, and that function does the work with its own role. The core service may invoke that one
function only: the add-on stack publishes it into the job kind resource registry and the add-on lane
(``infra/common/addonJobKinds.ts``) grants the invoke while the function exists; its name arrives in
``ADDON_JOB_KIND_FUNCTION_NAME``.

The internal call is ``{"jobKindCall": {"op": <op>, ...}}``:

* ``launch``: validate the bag, take an asset slot, submit the Batch job. The framework has written the QUEUED row
  and passes its ``jobId`` as the idempotency token, so the function answers a repeated launch of the same job
  with the reference it already has. ``{"backendRef": ...}`` or a refusal ``{"status", "message", "code"?}``, raised as ``JobLaunchRejected``
  with its status and code.
* ``reconcile`` and ``cancel``: the job's own row, brought to what Batch says, in framework terms. A reconcile
  that sees the job ended also answers its first output references.
* ``outputUrl``: a presigned link to one output, or ``{}``, or a refusal ``{"status", "message"}``.

``authorize`` needs asset ``POST`` and evaluates it in the service on the asset record the framework loaded and
checked ``GET`` on (``ctx.asset``), so a create makes no call for it. The shared view needs no check of the kind's
own (``NO_EXTRA_CHECKS``): the framework requires asset ``GET`` and the
``job`` grant. The params hold nothing secret (``PARAMS_NOT_SENSITIVE``).

Outputs are files in the asset's ``.vams-catalog/ros2/<jobId>/`` folder. ``outputs`` lists the first
``OUTPUT_REFS_LIMIT`` of an ended job by id (``o<index>``, the index in the job's order) and size, with no names, as
the reconcile that saw the job end stored them; every reader the framework lets see the job sees the same. The add-on's
paged outputs route lists every output with its name and id. ``output_url`` answers the core link route for any
output id: only the job's creator or a holder of asset ``PUT`` (the rule of the add-on's outputs and promote routes)
gets a link, decided here on the asset record the framework checked ``GET`` on; anyone else gets the route's 404.
The link also needs ``GET`` on the job's add-on outputs route
(``/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/outputs``, ``require_api_route``), the
route whose outputs it serves, so a role an administrator denied that route gets no file through the core link
either (404 for another user, 403 for the creator). The kinds replace no other route: the launcher's own start,
list, read and cancel routes were removed before release, so ``authorize`` checks the asset only.
The add-on function then applies the distribution and quarantine checks of a core file download and presigns the
GET.

This module imports nothing that reads the add-on's tables at import, so the core service can load it.
"""

import json
import os
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from common.addonApiRoutes import API_ADDON_DATA_CATALOG_JOB_OUTPUTS
from common.addonFeatures import (
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CAMERA,
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_CONVERSION,
    ADDON_FEATURE_ASSET_DATA_CATALOG_ROS2_POINT_CLOUD,
)
from common.jobs import states
from common.jobs.kinds import (
    CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, NO_EXTRA_CHECKS, PARAMS_NOT_SENSITIVE, JobActionRejected, JobContext,
    JobKind, JobLaunchRejected, LaunchContext, require_api_route,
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
# The output references a framework row keeps (the framework allows 20).
OUTPUT_REFS_LIMIT = 20
# An output id is ``o`` and the output's index in the job's order.
_OUTPUT_ID = re.compile(r"^o(0|[1-9][0-9]{0,8})\Z")


def output_id_of(index: int) -> str:
    return f"o{index}"


def output_index_of(output_id: Any) -> Optional[int]:
    match = _OUTPUT_ID.match(output_id) if isinstance(output_id, str) else None
    return int(match.group(1)) if match else None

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


def _scope(params: Any) -> Tuple[Optional[str], Optional[str]]:
    return params.databaseId, params.assetId


def _authorize(ctx: JobContext, params: Any) -> List:
    """A create needs asset ``POST`` on the asset record the framework loaded and checked ``GET`` on. No record
    (which the framework never sends for a scoped job) raises, and the framework answers its generic 403."""
    if not isinstance(ctx.asset, dict) or ctx.asset.get("databaseId") != params.databaseId \
            or ctx.asset.get("assetId") != params.assetId:
        raise PermissionError("no asset record")
    return [({**ctx.asset, "object__type": "asset"}, "POST")]


def _launch_for(ros2_kind: str):
    def launch(job: Dict[str, Any], caller: LaunchContext) -> Dict[str, Any]:
        # The ROS 2 function decides nothing from the caller: Tier 2 (asset POST) was decided in ``authorize``,
        # and the slot is the asset's, not the user's. ``caller`` is not forwarded.
        answer = _call("launch", {"kind": ros2_kind, "jobId": job.get("idempotencyToken") or job["jobId"],
                                  "ownerUserId": job["ownerUserId"], "params": job.get("params") or {}})
        if answer.get("backendRef"):
            return {"backendRef": answer["backendRef"]}
        status = answer.get("status")
        message = answer.get("message")
        if status in REFUSAL_STATUSES and isinstance(message, str) and message:
            code = answer.get("code") if isinstance(answer.get("code"), str) else None
            raise JobLaunchRejected(message, status, code)
        raise RuntimeError("The job kind function refused the launch without a reason")
    return launch


def _job_ref(job: Dict[str, Any]) -> Dict[str, Any]:
    return {"jobId": job["jobId"], "databaseId": job.get("databaseId"), "assetId": job.get("assetId")}


def _reconcile(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    answer = _call("reconcile", _job_ref(job))
    update = {name: answer[name] for name in ("state", "stateReason", "progress", "outputs")
              if answer.get(name) is not None}
    if update.get("state") == job.get("state"):
        update.pop("state")
    return update or None


def _cancel(job: Dict[str, Any]) -> str:
    answer = _call("cancel", _job_ref(job))
    return CANCEL_CANCELLED if answer.get("outcome") == CANCEL_CANCELLED else CANCEL_NOT_CANCELLABLE


def _outputs(job: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The stored references, re-shaped to id and size only (nothing else a row might carry is shown)."""
    refs = []
    for ref in job.get("outputs") or []:
        if isinstance(ref, dict) and output_index_of(ref.get("id")) is not None:
            size = ref.get("bytes")
            refs.append({"id": ref["id"], "bytes": int(size) if isinstance(size, (int, float, Decimal)) and not isinstance(size, bool)
                                              and size >= 0 else 0})
    return refs[:OUTPUT_REFS_LIMIT]


def _may_fetch_outputs(ctx: JobContext, job: Dict[str, Any]) -> bool:
    if job.get("ownerUserId") == ctx.user_id:
        return True
    if not isinstance(ctx.asset, dict) or ctx.asset.get("databaseId") != job.get("databaseId") \
            or ctx.asset.get("assetId") != job.get("assetId") or ctx.enforcer is None:
        return False
    return bool(ctx.enforcer.enforce({**ctx.asset, "object__type": "asset"}, "PUT"))


def outputs_route(job: Dict[str, Any]) -> str:
    """The concrete add-on outputs route of one job (the route whose files the core link serves)."""
    return API_ADDON_DATA_CATALOG_JOB_OUTPUTS.path.format(
        databaseId=job.get("databaseId") or "", assetId=job.get("assetId") or "", jobId=job.get("jobId") or "")


def _output_url(ctx: JobContext, job: Dict[str, Any], output_id: str) -> Optional[Dict[str, Any]]:
    """A link to one output for the creator or an asset ``PUT`` holder; ``None`` (404) for anyone else, an unknown
    id or an output the function does not find."""
    if output_index_of(output_id) is None or not _may_fetch_outputs(ctx, job):
        return None
    require_api_route(ctx, "GET", outputs_route(job))
    answer = _call("outputUrl", {**_job_ref(job), "outputId": output_id})
    url, seconds = answer.get("url"), answer.get("expiresInSeconds")
    if isinstance(url, str) and isinstance(seconds, int) and not isinstance(seconds, bool):
        return {"url": url, "expiresInSeconds": seconds}
    status, message = answer.get("status"), answer.get("message")
    if status in REFUSAL_STATUSES and isinstance(message, str) and message:
        raise JobActionRejected(message, status)
    return None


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
        outputs=_outputs,
        output_url=_output_url,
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
