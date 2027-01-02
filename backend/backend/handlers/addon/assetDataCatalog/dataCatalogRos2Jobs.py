# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ROS 2 job function of the Asset Data Catalog add-on: the backend of the three ROS 2 job kinds of the core Jobs
framework (``addon.assetDataCatalog.ros2.camera``, ``.pointCloud``, ``.conversion``, declared in
``dataCatalogJobKinds.py``), and the two actions only this add-on has. The jobs run on the isolated batch compute
(``backendPipelines/system/assetDataCatalog/lambda/ros2Job.py``).

Start, list, read and cancel are the core ``/jobs`` routes. The core jobs service calls this function with an
internal event ``{"jobKindCall": {"op": ...}}`` (no ``requestContext``), which only that service's role may send:

* ``launch``     validate the bag, take an asset slot, write the job row and submit the Batch job. Tier 2 (asset
  ``GET`` and ``POST``) is decided by the service before it calls; the job id is the idempotency token.
* ``reconcile``  bring the job row to what Batch says and answer in framework terms.
* ``cancel``     terminate the Batch job of an active job.
* ``outputUrl``  a short-lived download link to one output of an ended job (output id ``o<index>``, the index in
  the job's own order), after the distribution and quarantine checks of a core file download. The kind decided the
  caller (the job's creator or a holder of asset ``PUT``) before it calls.

API routes (on one asset, behind the ``ASSET_DATA_CATALOG_ROS2_JOBS`` switch, deployed only while a ROS 2 compute
sub-switch is on):

* ``GET  .../assets/{assetId}/jobs/{jobId}/outputs``  the job's report and a page of its outputs (asset GET)
* ``POST .../assets/{assetId}/jobs/{jobId}/promote``  copy outputs into a folder of the asset (asset POST)

Order on each route: ``normalize_event``, Tier 1 (the generic 403), id validation, Tier 2 on the live asset row
(GET or POST, decided by Casbin) and only then 404 for a missing asset, then the capability check. A job is read from
the asset's own catalog-state partition (``ROS2JOB#<jobId>``, the framework's job id), so a job id of another asset
answers 404 like a missing one, and only the user who started it (or a holder of asset PUT) reads or promotes it.

State is tracked by storing the Batch job id and reading Batch when the job is reconciled: an active row whose job
ended is brought to its terminal state from the job's result object, under a condition on the state it was read in.
No callback, no rule. Raw AWS error text and payload bytes are never returned or logged.

Promotion copies outputs into the asset with ``CopyObject`` and the change provenance of a file copy
(``vams-changesource: fileCopy``), so the copy is a new version of an ordinary asset file: bucket sync indexes it, the
compliance and distribution rules see it, and the file's history names the job's output as its source. It refuses a
destination folder that already holds a file, a nested asset's key, a preview-file name, a blocked extension and an
over-long key, as the core copy does.
"""

import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config
from botocore.exceptions import ClientError

from common import assetLocations
from common.addonApiRoutes import API_ADDON_DATA_CATALOG_JOB_OUTPUTS, API_ADDON_DATA_CATALOG_JOB_PROMOTE
from common.compliance.quarantineGuard import QuarantineBlockedResponse, check_quarantine_block
from common.downloadEligibility import require_distributable_asset
from common.auth.apiEvent import normalize_event
from common.catalogPaths import LOCATION_FOLDER, asset_root_key, location_state
from common.dynamodb import get_asset_record
from common.jobs.kinds import CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE
from common.jobs.store import is_valid_job_id
from common.eventLogSummary import event_log_summary
from common.fileAttribution import nested_locations_of_asset
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import (
    presigned_get_object_params,
    region_routing_s3_client,
    s3_client_for_bucket,
    validateUnallowedFileExtensionAndContentType,
)
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY,
    VAMS_CHANGE_SOURCE_FILE_COPY,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
)
from common.s3PathPatterns import PREVIEW_FILE_PATTERN
from common.systemFolders import key_has_system_owned_segment, system_owned_key_refusal
from common.validators import exceeds_s3_object_key_limit, validate
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.addon.assetDataCatalog import (
    DATA_CATALOG_ERROR_MESSAGES,
    ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET,
)
from models.addon.assetDataCatalogRos2 import (
    ACTIVE_STATES,
    ERROR_CODE_ROS2_ACTIVE_JOB_LIMIT,
    ERROR_CODE_ROS2_KIND_NOT_ENABLED,
    MESSAGE_CAP_ABOVE_DEPLOYMENT,
    MESSAGE_DESTINATION_EXISTS,
    MESSAGE_DESTINATION_INVALID,
    MESSAGE_FILE_NOT_FOUND,
    MESSAGE_JOB_NOT_FOUND,
    MESSAGE_KIND_NOT_ENABLED,
    MESSAGE_NOT_PROMOTABLE,
    MESSAGE_PROMOTE_KEY_UNKNOWN,
    MESSAGE_TOO_MANY_ACTIVE,
    PROMOTABLE_STATES,
    ROS2_KIND_CAPS,
    STATE_CANCELLED,
    STATE_CAPPED,
    STATE_FAILED,
    STATE_RUNNING,
    STATE_SUBMITTED,
    STATE_SUCCEEDED,
    Ros2JobModel,
    Ros2JobPromoteRequestModel,
    Ros2JobStartRequestModel,
    is_bag_path,
)
from models.common import (
    APIGatewayProxyResponseV2,
    BucketNotConnectedError,
    VAMSGeneralErrorResponse,
    authorization_error,
    bucket_not_connected_error,
    general_error,
    internal_error,
    service_unavailable,
    success,
    validation_error,
    validation_error_message,
)

from .dataCatalogAuthzScope import (
    DataCatalogScopeForbidden,
    DataCatalogScopeUnavailable,
    authorize_asset,
    has_data_catalog_capability,
)
from .dataCatalogJobKinds import FRAMEWORK_STATE, OUTPUT_REFS_LIMIT, output_id_of, output_index_of
from .dataCatalogState import asset_bucket_details, catalog_state_key, catalog_state_table_name

logger = safeLogger(service_name="AssetDataCatalogRos2Jobs")

JOB_RECORD_PREFIX = "ROS2JOB#"
# One row per active-job slot of an asset (``ROS2SLOT#0`` to ``ROS2SLOT#3``), holding the id of the job that took
# it. A start takes a slot with a conditional write, so concurrent starts cannot exceed the limit; a slot whose
# job has ended is taken over (with a condition on the job id it held) instead of being released when the job
# ends, so no path has to remember to free it.
SLOT_RECORD_PREFIX = "ROS2SLOT#"
# Jobs an asset may have active at once; the deployment-wide bound is the Batch queue's compute environment.
MAX_ACTIVE_JOBS_PER_ASSET = 4
# The rows a list reads (newest first after the read), and the active ones it reconciles per call.
LIST_ROWS_LIMIT = 200
LIST_RECONCILE_LIMIT = 10
# A job row expires 30 days after it ends (the catalog-state table's ``expiresAt`` TTL); the outputs stay in the
# asset's ``.vams-catalog/ros2/<jobId>/`` folder until the asset's owner removes them.
JOB_RETENTION_SECONDS = 30 * 86400
RESULT_READ_LIMIT = 32 * 1024 * 1024
OUTPUTS_PAGE_DEFAULT = 100
OUTPUTS_PAGE_LIMIT = 1000
# A promotion call copies at most this many objects and stops early near the API timeout; the answer says where to
# continue. An object above 5 GiB (the CopyObject bound) is not copied by this route and is reported.
PROMOTE_BATCH_LIMIT = 200
# The lifetime of an output download link (the core jobs link route allows at most an hour).
OUTPUT_LINK_SECONDS = 300
PROMOTE_SECONDS_BUDGET = 20.0
COPY_OBJECT_LIMIT = 5 * 1024 ** 3
AUX_PREFIX = "pipelines/system-asset-data-catalog/ros2/"
REASON_CODE = re.compile(r"^[A-Za-z0-9]{1,64}\Z")
_BATCH_STATE = {"SUBMITTED": STATE_SUBMITTED, "PENDING": STATE_SUBMITTED, "RUNNABLE": STATE_SUBMITTED,
                "STARTING": STATE_SUBMITTED, "RUNNING": STATE_RUNNING}
_RESULT_STATE = {"succeeded": STATE_SUCCEEDED, "capped": STATE_CAPPED, "failed": STATE_FAILED}
_PUBLIC_FIELDS = ("jobId", "databaseId", "assetId", "kind", "state", "relativeFileKey", "versionId", "createdBy",
                  "createdAt", "updatedAt", "reason", "detail", "stats", "outputCount", "outputBytes", "params", "caps",
                  "promotions")

_retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=_retry_config)
batch_client = boto3.client("batch", config=_retry_config)
aux_s3 = boto3.client("s3", config=_retry_config)
# Output links are signed through the Region-routing client, which keeps the bucket's Region and the transfer
# acceleration decision in common.s3, as every presign site does.
presign_s3 = region_routing_s3_client()

try:
    asset_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
    buckets_table = dynamodb.Table(get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE))
    catalog_state_table = dynamodb.Table(catalog_state_table_name())
except Exception:
    logger.exception("Failed loading resource names")
    raise

_ASSET_TABLE_NAME = asset_table.name


class _Refusal(Exception):
    """An answer to return (``response``) from deep in a route."""

    def __init__(self, response: APIGatewayProxyResponseV2):
        super().__init__("refusal")
        self.response = response


def _now() -> float:
    return time.time()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


def _is(error: ClientError, *codes: str) -> bool:
    return error.response.get("Error", {}).get("Code") in codes


def deployment_caps(kind: str, environ: Optional[Dict[str, str]] = None) -> Optional[Dict[str, int]]:
    """The deployment's caps for ``kind`` from the same ``CATALOG_ROS2_*`` variables the job reads, or None when the
    kind is off (not in ``CATALOG_ROS2_ENABLED_KINDS``, or a cap missing or not a positive whole number)."""
    environ = os.environ if environ is None else environ
    enabled = [part for part in environ.get("CATALOG_ROS2_ENABLED_KINDS", "").split(",") if part]
    if kind not in ROS2_KIND_CAPS or kind not in enabled:
        return None
    caps: Dict[str, int] = {}
    for name, variable in ROS2_KIND_CAPS[kind].items():
        raw = environ.get(variable, "")
        if not re.fullmatch(r"[0-9]{1,18}", raw) or int(raw) < 1:
            return None
        caps[name] = int(raw)
    return caps


# --------------------------------------------------------------------------------------------------------------
# Asset and job reads
# --------------------------------------------------------------------------------------------------------------

def _read_asset(event, claims_and_roles, database_id, asset_id, action):
    row = get_asset_record(asset_table, database_id, asset_id)
    if not authorize_asset(row, database_id, asset_id, action, claims_and_roles):
        raise _Refusal(authorization_error(event=event))
    return _checked_asset(event, row)


def _live_asset(event, database_id, asset_id):
    """The asset of a launch, whose Tier 2 the core jobs service already decided."""
    return _checked_asset(event, get_asset_record(asset_table, database_id, asset_id))


def _checked_asset(event, row):
    if not row or row.get("status") == "archived":
        raise _Refusal(general_error(status_code=404, body={"message": "Asset not found"}, event=event))
    if not has_data_catalog_capability(row):
        raise _Refusal(validation_error(body={
            "message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET],
            "code": ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET}, event=event))
    return row


def _asset_location(event, row) -> Tuple[Dict[str, Any], str, Any]:
    if location_state(row) != LOCATION_FOLDER:
        raise _Refusal(validation_error(body={"message": "The asset location does not support ROS 2 jobs."},
                                        event=event))
    details = asset_bucket_details(row, buckets_table=buckets_table)
    return details, asset_root_key(row, details), s3_client_for_bucket(details)


def _job_key(database_id: str, asset_id: str, job_id: str) -> Dict[str, str]:
    return catalog_state_key(database_id, asset_id, JOB_RECORD_PREFIX + job_id)


def _get_job(event, database_id, asset_id, job_id) -> Dict[str, Any]:
    if not is_valid_job_id(job_id):
        raise _Refusal(general_error(status_code=404, body={"message": MESSAGE_JOB_NOT_FOUND}, event=event))
    item = catalog_state_table.get_item(Key=_job_key(database_id, asset_id, job_id), ConsistentRead=True).get("Item")
    if not item:
        raise _Refusal(general_error(status_code=404, body={"message": MESSAGE_JOB_NOT_FOUND}, event=event))
    return item


def _public(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {name: row[name] for name in _PUBLIC_FIELDS if row.get(name) is not None}
    for name in ("outputCount", "outputBytes"):
        if name in out:
            out[name] = int(out[name])
    if out.get("caps"):
        out["caps"] = {k: int(v) for k, v in out["caps"].items()}
    return _plain(Ros2JobModel(**out).dict(exclude_none=True))


def _plain(value: Any) -> Any:
    """DynamoDB Decimals to int or float, recursively."""
    from decimal import Decimal
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


# --------------------------------------------------------------------------------------------------------------
# Reconcile: Batch's state and the job's result object, read when the job is read
# --------------------------------------------------------------------------------------------------------------

def _read_result(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        body = aux_s3.get_object(Bucket=_env("ASSET_AUXILIARY_BUCKET_NAME"), Key=row["resultKey"])["Body"]
        raw = body.read(RESULT_READ_LIMIT + 1)
    except ClientError as error:
        if _is(error, "NoSuchKey", "404", "NotFound"):
            return None
        if _is(error, "AccessDenied", "403"):
            # A job cancelled or failed before it wrote its result has no object; S3 answers 403 for that when the
            # role cannot list the prefix. Either way there is no result to read, so the job reads as having none
            # (no outputs) instead of failing the request. The code is logged, never the key or the message.
            logger.warning("ROS 2 job result not readable", extra={"errorCode": error.response.get("Error", {}).get(
                "Code")})
            return None
        raise
    if len(raw) > RESULT_READ_LIMIT:
        return {"status": "failed", "reason": "resultTooLarge", "outputs": []}
    try:
        document = json.loads(raw)
    except ValueError:
        return {"status": "failed", "reason": "resultUnreadable", "outputs": []}
    return document if isinstance(document, dict) else {"status": "failed", "reason": "resultUnreadable"}


def _safe_reason(value: Any, default: str) -> str:
    return value if isinstance(value, str) and REASON_CODE.match(value) else default


def _terminal_from_result(row: Dict[str, Any], result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if result is None:
        return {"state": STATE_FAILED, "reason": "jobFailed"}
    state = _RESULT_STATE.get(result.get("status"), STATE_FAILED)
    outputs = result.get("outputs") if isinstance(result.get("outputs"), list) else []
    prefix = row["outputPrefix"]
    count, total = 0, 0
    for entry in outputs:
        if isinstance(entry, dict) and isinstance(entry.get("key"), str) and entry["key"].startswith(prefix):
            count += 1
            total += int(entry.get("bytes") or 0)
    update: Dict[str, Any] = {"state": state, "outputCount": count, "outputBytes": total,
                              "reason": _safe_reason(result.get("reason"), "") or None}
    stats = result.get("stats")
    if isinstance(stats, dict) and len(json.dumps(stats, default=str)) <= 16384:
        update["stats"] = json.loads(json.dumps(stats, default=str))
    detail = result.get("detail")
    if detail is not None and len(json.dumps(detail, default=str)) <= 4096:
        update["detail"] = json.loads(json.dumps(detail, default=str))
    return update


def reconcile(row: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """Brings an active row to what Batch says; a row that is terminal is returned as it is."""
    if row.get("state") not in ACTIVE_STATES or not row.get("batchJobId"):
        return row
    now = _now() if now is None else now
    jobs = batch_client.describe_jobs(jobs=[row["batchJobId"]]).get("jobs") or []
    if not jobs:
        update = {"state": STATE_FAILED, "reason": "jobRecordGone"}
    else:
        status = jobs[0].get("status")
        if status in _BATCH_STATE:
            new_state = _BATCH_STATE[status]
            if new_state == row["state"]:
                return row
            update = {"state": new_state}
        elif status == "SUCCEEDED":
            update = _terminal_from_result(row, _read_result(row))
        elif status == "FAILED":
            result = _read_result(row)
            update = _terminal_from_result(row, result) if result else {
                "state": STATE_FAILED,
                "reason": "timeLimit" if "timeout" in str(jobs[0].get("statusReason", "")).lower() else "jobFailed"}
        else:
            return row
    return _write_update(row, update, now)


def _write_update(row: Dict[str, Any], update: Dict[str, Any], now: float) -> Dict[str, Any]:
    """Applies ``update`` (a ``None`` value removes the attribute) under the condition that the row is still in the
    state it was read in; when another writer moved it first, the fresh row is returned instead."""
    update = dict(update, updatedAt=_iso(now))
    if update.get("state") in (STATE_SUCCEEDED, STATE_CAPPED, STATE_FAILED, STATE_CANCELLED):
        update["expiresAt"] = int(now + JOB_RETENTION_SECONDS)
    names: Dict[str, str] = {"#s": "state"}
    values: Dict[str, Any] = {":old": row["state"]}
    sets, removes = [], []
    for index, (name, value) in enumerate(update.items()):
        names[f"#k{index}"] = name
        if value is None:
            removes.append(f"#k{index}")
        else:
            values[f":v{index}"] = value
            sets.append(f"#k{index} = :v{index}")
    expression = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
    key = _job_key(row["databaseId"], row["assetId"], row["jobId"])
    try:
        catalog_state_table.update_item(Key=key, UpdateExpression=expression, ConditionExpression="#s = :old",
                                        ExpressionAttributeNames=names, ExpressionAttributeValues=values)
    except ClientError as error:
        if not _is(error, "ConditionalCheckFailedException"):
            raise
        return catalog_state_table.get_item(Key=key, ConsistentRead=True).get("Item") or row
    merged = dict(row)
    for name, value in update.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    return merged


# --------------------------------------------------------------------------------------------------------------
# Start
# --------------------------------------------------------------------------------------------------------------

def _resolve_file(event, s3, bucket: str, asset_root: str, nested, relative: str,
                  version: Optional[str]) -> Tuple[str, str]:
    """The full key and version of a bag of the asset; a nested asset's key, a missing key or version, and a key
    outside the asset answer 404 alike."""
    key = assetLocations.object_key_for_request(asset_root, relative)
    if key is None or nested.holder(key) is not None:
        raise _Refusal(general_error(status_code=404, body={"message": MESSAGE_FILE_NOT_FOUND}, event=event))
    try:
        head = s3.head_object(Bucket=bucket, Key=key, **({"VersionId": version} if version else {}))
    except ClientError as error:
        if _is(error, "404", "NoSuchKey", "NotFound", "NoSuchVersion", "400", "InvalidArgument"):
            raise _Refusal(general_error(status_code=404, body={"message": MESSAGE_FILE_NOT_FOUND}, event=event))
        raise
    if head.get("DeleteMarker"):
        raise _Refusal(general_error(status_code=404, body={"message": MESSAGE_FILE_NOT_FOUND}, event=event))
    resolved = head.get("VersionId") or ""
    if not resolved or resolved == "null":
        raise _Refusal(validation_error(body={"message": "The bag has no S3 version; the bucket must be versioned."},
                                        event=event))
    return key, resolved


def _slot_key(database_id: str, asset_id: str, index: int) -> Dict[str, str]:
    return catalog_state_key(database_id, asset_id, f"{SLOT_RECORD_PREFIX}{index}")


def _put_slot(key: Dict[str, str], job_id: str, held_by: Optional[str]) -> bool:
    """Writes ``job_id`` into the slot when it is free (``held_by`` None) or still held by ``held_by``."""
    if held_by is None:
        condition: Dict[str, Any] = {"ConditionExpression": "attribute_not_exists(recordKey)"}
    else:
        condition = {"ConditionExpression": "jobId = :held", "ExpressionAttributeValues": {":held": held_by}}
    try:
        catalog_state_table.put_item(Item={**key, "jobId": job_id}, **condition)
        return True
    except ClientError as error:
        if _is(error, "ConditionalCheckFailedException"):
            return False
        raise


def _holds_slot(database_id: str, asset_id: str, job_id: str) -> bool:
    for index in range(MAX_ACTIVE_JOBS_PER_ASSET):
        slot = catalog_state_table.get_item(Key=_slot_key(database_id, asset_id, index), ConsistentRead=True).get("Item")
        if slot and slot.get("jobId") == job_id:
            return True
    return False


def claim_active_slot(database_id: str, asset_id: str, job_id: str) -> bool:
    """Takes one of the asset's ``MAX_ACTIVE_JOBS_PER_ASSET`` slots for ``job_id`` (whose row already exists).

    A free slot is taken first. When none is free, each slot's job is read (and reconciled with Batch), and a slot
    whose job has ended, or whose job row is gone, is taken over under the condition that it still holds that job.
    Every write is conditional, so two starts never take the same slot and the limit holds under concurrency."""
    keys = [_slot_key(database_id, asset_id, index) for index in range(MAX_ACTIVE_JOBS_PER_ASSET)]
    for key in keys:
        if _put_slot(key, job_id, None):
            return True
    for key in keys:
        slot = catalog_state_table.get_item(Key=key, ConsistentRead=True).get("Item")
        if slot is None:
            if _put_slot(key, job_id, None):
                return True
            continue
        holder = slot.get("jobId")
        if not is_valid_job_id(holder):
            if _put_slot(key, job_id, holder if isinstance(holder, str) else ""):
                return True
            continue
        row = catalog_state_table.get_item(Key=_job_key(database_id, asset_id, holder), ConsistentRead=True).get("Item")
        if row is not None and row.get("state") in ACTIVE_STATES:
            row = reconcile(row)
        if (row is None or row.get("state") not in ACTIVE_STATES) and _put_slot(key, job_id, holder):
            return True
    return False


def _job_tags() -> Dict[str, str]:
    try:
        tags = json.loads(os.environ.get("ASSET_DATA_CATALOG_ROS2_JOB_TAGS") or "{}")
    except ValueError:
        tags = {}
    return {str(k): str(v) for k, v in tags.items()} if isinstance(tags, dict) else {}


def _launch(event, payload: Dict[str, Any]):
    """The ``launch`` call of the core jobs service: the job of ``payload["jobId"]`` (the framework's id), started by
    ``payload["ownerUserId"]``, whose Tier 2 the service has already decided (``authorize``). Every answer is a route
    response; ``_internal`` turns it into a backend reference or a refusal."""
    params = dict(payload.get("params") or {})
    database_id, asset_id = params.get("databaseId"), params.get("assetId")
    job_id, user = payload.get("jobId"), payload.get("ownerUserId")
    valid, message = validate({"databaseId": {"value": database_id, "validator": "ID"},
                               "assetId": {"value": asset_id, "validator": "ASSET_ID"}})
    if not valid or not is_valid_job_id(job_id) or not isinstance(user, str) or not user:
        return validation_error(body={"message": message or "The job request is not valid."}, event=event)
    # The job id is the idempotency token: a repeated launch of the same job starts nothing twice.
    existing = catalog_state_table.get_item(Key=_job_key(database_id, asset_id, job_id),
                                            ConsistentRead=True).get("Item")
    if existing is not None:
        if existing.get("createdBy") != user or existing.get("kind") != payload.get("kind"):
            return general_error(status_code=409, body={"message": "The job id is already in use."}, event=event)
        if existing.get("batchJobId"):
            return success(status_code=202, body={"backendRef": {"type": "batch", "id": existing["batchJobId"]}})
        if existing.get("state") not in ACTIVE_STATES:
            return service_unavailable(body={"message": "The job could not be submitted. Try again later."},
                                       event=event)
    row = _live_asset(event, database_id, asset_id)
    # Every field but the scope goes to the start model, which refuses one it does not take (the framework's
    # params model did the same; this function does not rely on it).
    request = Ros2JobStartRequestModel.parse_obj({
        "kind": payload.get("kind"),
        **{name: value for name, value in params.items()
           if name not in ("databaseId", "assetId") and value is not None}})
    deployment = deployment_caps(request.kind)
    if deployment is None:
        return validation_error(body={"message": MESSAGE_KIND_NOT_ENABLED, "code": ERROR_CODE_ROS2_KIND_NOT_ENABLED},
                                event=event)
    caps = dict(request.caps or {})
    if any(value > deployment[name] for name, value in caps.items()):
        return validation_error(body={"message": MESSAGE_CAP_ABOVE_DEPLOYMENT}, event=event)
    details, asset_root, s3 = _asset_location(event, row)
    bucket = details["bucketName"]
    nested = nested_locations_of_asset(asset_table, buckets_table, row, bucket, asset_table_name=_ASSET_TABLE_NAME)
    key, version = _resolve_file(event, s3, bucket, asset_root, nested, request.relativeFileKey, request.versionId)
    params = dict(request.params or {})
    if params.get("mergeWith"):
        resolved = []
        for entry in params["mergeWith"]:
            if not is_bag_path(entry["relativeFileKey"]):
                return validation_error(body={"message": "Every bag to merge must be an MCAP or ROS 2 bag."},
                                        event=event)
            other_key, other_version = _resolve_file(event, s3, bucket, asset_root, nested, entry["relativeFileKey"],
                                                     entry.get("versionId"))
            if other_key == key:
                return validation_error(body={"message": "A bag cannot be merged with itself."}, event=event)
            resolved.append({"key": other_key, "versionId": other_version})
        params["mergeWith"] = resolved
    now = _now()
    output_prefix = f"{asset_root}.vams-catalog/ros2/{job_id}/"
    aux_bucket = _env("ASSET_AUXILIARY_BUCKET_NAME")
    request_key = f"{AUX_PREFIX}{job_id}/request.json"
    result_key = f"{AUX_PREFIX}{job_id}/result.json"
    job_request = {"kind": request.kind, "run": job_id, "databaseId": database_id, "assetId": asset_id,
                   "source": {"bucket": bucket, "key": key, "versionId": version}, "outputBucket": bucket,
                   "outputPrefix": output_prefix}
    if caps:
        job_request["caps"] = caps
    if params:
        job_request["params"] = params
    stored_params = dict(request.params or {})
    item = {**_job_key(database_id, asset_id, job_id), "databaseId": database_id, "assetId": asset_id,
            "jobId": job_id, "kind": request.kind, "state": STATE_SUBMITTED, "relativeFileKey": request.relativeFileKey,
            "versionId": version, "createdBy": user, "createdAt": _iso(now), "updatedAt": _iso(now),
            "outputPrefix": output_prefix, "resultKey": result_key, "requestKey": request_key}
    if caps:
        item["caps"] = caps
    if stored_params:
        item["params"] = json.loads(json.dumps(stored_params))
    # The row first, then the slot: a slot always names a job whose row exists, so a slot is taken over only when
    # that job has really ended. A start refused for the limit removes its row again.
    # A launch that stopped after writing its row (no Batch job yet) goes on from here with the same row and slot.
    if existing is None:
        catalog_state_table.put_item(Item=item, ConditionExpression="attribute_not_exists(recordKey)")
    if not _holds_slot(database_id, asset_id, job_id) and not claim_active_slot(database_id, asset_id, job_id):
        catalog_state_table.delete_item(Key=_job_key(database_id, asset_id, job_id))
        return general_error(status_code=429, body={"message": MESSAGE_TOO_MANY_ACTIVE,
                                                    "code": ERROR_CODE_ROS2_ACTIVE_JOB_LIMIT}, event=event)
    aux_s3.put_object(Bucket=aux_bucket, Key=request_key, Body=json.dumps(job_request).encode("utf-8"),
                      ContentType="application/json")
    try:
        submitted = batch_client.submit_job(
            jobName=f"vams-ros2-{request.kind}-{job_id[-12:]}", jobQueue=_env("ASSET_DATA_CATALOG_ROS2_JOB_QUEUE_ARN"),
            jobDefinition=_env("ASSET_DATA_CATALOG_ROS2_JOB_DEFINITION_ARN"),
            containerOverrides={"environment": [
                {"name": "CATALOG_ROS2_JOB_S3_URI", "value": f"s3://{aux_bucket}/{request_key}"},
                {"name": "CATALOG_RESULT_S3_URI", "value": f"s3://{aux_bucket}/{result_key}"}]},
            tags=_job_tags(), propagateTags=True)
    except ClientError as error:
        logger.error("ROS 2 job submission failed", extra={"errorCode": error.response.get("Error", {}).get("Code")})
        _write_update(item, {"state": STATE_FAILED, "reason": "submitFailed"}, _now())
        return service_unavailable(body={"message": "The job could not be submitted. Try again later."}, event=event)
    item = _set_batch_id(item, submitted["jobId"])
    return success(status_code=202, body={"backendRef": {"type": "batch", "id": submitted["jobId"]}})


def _set_batch_id(item: Dict[str, Any], batch_job_id: str) -> Dict[str, Any]:
    catalog_state_table.update_item(Key=_job_key(item["databaseId"], item["assetId"], item["jobId"]),
                                    UpdateExpression="SET batchJobId = :b", ExpressionAttributeValues={":b": batch_job_id})
    return {**item, "batchJobId": batch_job_id}


# --------------------------------------------------------------------------------------------------------------
# List, read, cancel
# --------------------------------------------------------------------------------------------------------------

def _outputs_page(row: Dict[str, Any], event) -> Tuple[List[Dict[str, Any]], Optional[int]]:
    query = event.get("queryStringParameters") or {}
    try:
        start = int(query.get("outputsStart", 0))
        size = int(query.get("outputsPageSize", OUTPUTS_PAGE_DEFAULT))
    except (TypeError, ValueError):
        raise _Refusal(validation_error(body={"message": "outputsStart and outputsPageSize must be whole numbers."},
                                        event=event))
    if start < 0 or not 1 <= size <= OUTPUTS_PAGE_LIMIT:
        raise _Refusal(validation_error(body={"message": "outputsStart must be 0 or more and outputsPageSize 1 to 1000."},
                                        event=event))
    outputs = _job_outputs(row)
    page = outputs[start:start + size]
    return page, (start + size if start + size < len(outputs) else None)


def _job_outputs(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The job's outputs from its result object, as keys relative to its output folder, in the job's order."""
    if row.get("state") not in (STATE_SUCCEEDED, STATE_CAPPED, STATE_FAILED, STATE_CANCELLED):
        return []
    result = _read_result(row) or {}
    prefix = row["outputPrefix"]
    out = []
    for entry in result.get("outputs") or []:
        if isinstance(entry, dict) and isinstance(entry.get("key"), str) and entry["key"].startswith(prefix):
            relative = entry["key"][len(prefix):]
            if relative and ".." not in relative.split("/"):
                out.append({"id": output_id_of(len(out)), "key": relative, "bytes": int(entry.get("bytes") or 0)})
    return out


def output_refs(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The references the framework row keeps for an ended job: the first outputs, by id and size, no names (the
    shared view shows them to other readers). Every output has a link; the page route lists them all."""
    return [{"id": entry["id"], "bytes": entry["bytes"]} for entry in _job_outputs(row)[:OUTPUT_REFS_LIMIT]]


def output_link(row: Dict[str, Any], output_id: Any) -> Dict[str, Any]:
    """The ``outputUrl`` call: a presigned GET of one output of an ended job, or ``{}`` (the route's 404), or a
    refusal ``{"status", "message"}``. The asset must be distributable and not quarantined, as for a core file
    download; a key with a blocked extension gets no link."""
    index = output_index_of(output_id)
    if index is None or row.get("state") not in (STATE_SUCCEEDED, STATE_CAPPED, STATE_FAILED, STATE_CANCELLED):
        return {}
    database_id, asset_id = row["databaseId"], row["assetId"]
    asset_row = get_asset_record(asset_table, database_id, asset_id)
    try:
        require_distributable_asset(asset_row, check_quarantine_block, database_id, asset_id)
    except QuarantineBlockedResponse as refusal:
        return {"status": 400, "message": refusal.user_message}
    except VAMSGeneralErrorResponse as refusal:
        if not asset_row:
            return {}
        return {"status": 400, "message": refusal.user_message}
    try:
        details, _, _ = _asset_location({}, _checked_asset({}, asset_row))
    except _Refusal:
        return {}
    outputs = _job_outputs(row)
    if index >= len(outputs):
        return {}
    key = row["outputPrefix"] + outputs[index]["key"]
    if not validateUnallowedFileExtensionAndContentType(key, ""):
        return {}
    url = presign_s3.generate_presigned_url(
        "get_object",
        Params=presigned_get_object_params({"Bucket": details["bucketName"], "Key": key}, attachment=True),
        ExpiresIn=OUTPUT_LINK_SECONDS,
    )
    return {"url": url, "expiresInSeconds": OUTPUT_LINK_SECONDS}


def _outputs(event, claims_and_roles, database_id, asset_id, job_id):
    """The job's report (kind, bag, caps, parameters, statistics, promotions) and a page of its outputs. The core
    ``GET /jobs/{jobId}`` carries the framework view; this route carries what only the add-on holds."""
    asset_row = _read_asset(event, claims_and_roles, database_id, asset_id, "GET")
    row = reconcile(_job_for_change(event, claims_and_roles, asset_row, database_id, asset_id, job_id))
    page, next_start = _outputs_page(row, event)
    body = _public(row)
    body["outputs"] = page
    if next_start is not None:
        body["outputsNextStart"] = next_start
    log_action(event, "dataCatalogJobOutputs", entity_id=job_id, database_id=database_id, asset_id=asset_id)
    return success(body=body)


def _job_for_change(event, claims_and_roles, asset_row, database_id, asset_id, job_id) -> Dict[str, Any]:
    """The job a cancel or a promote acts on. Like a catalog query, a job is changed only by the user who started
    it, or by a caller who also holds update (``PUT``) permission on the asset; anyone else gets the same 404 as
    for a job that does not exist, before any Batch or S3 call."""
    job = _get_job(event, database_id, asset_id, job_id)
    user = (claims_and_roles.get("tokens") or [None])[0]
    if job.get("createdBy") != user and not authorize_asset(asset_row, database_id, asset_id, "PUT",
                                                            claims_and_roles):
        raise _Refusal(general_error(status_code=404, body={"message": MESSAGE_JOB_NOT_FOUND}, event=event))
    return job


def _cancel(job: Dict[str, Any]) -> str:
    """The ``cancel`` call: terminate the Batch job of an active job. The framework checked the owner."""
    row = reconcile(job)
    if row.get("state") not in ACTIVE_STATES:
        return CANCEL_NOT_CANCELLABLE
    if row.get("batchJobId"):
        batch_client.terminate_job(jobId=row["batchJobId"], reason="Cancelled by a VAMS user")
    row = _write_update(row, {"state": STATE_CANCELLED, "reason": "cancelledByUser"}, _now())
    return CANCEL_CANCELLED if row.get("state") == STATE_CANCELLED else CANCEL_NOT_CANCELLABLE


# --------------------------------------------------------------------------------------------------------------
# Promote
# --------------------------------------------------------------------------------------------------------------

def default_destination(relative_file_key: str, kind: str, job_id: str) -> str:
    """A folder beside the bag: ``<bag folder>/<bag stem>-<kind>-<last 8 of the job id, lower case>/`` (the random
    end of the time-sortable id, so two jobs started the same second differ)."""
    folder, _, name = relative_file_key.rpartition("/")
    lowered = name.lower()
    for suffix in (".db3.zstd", ".db3", ".mcap"):
        if lowered.endswith(suffix):
            name = name[:-len(suffix)]
            break
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "bag"
    return f"{folder}/{stem[:64]}-{kind}-{job_id[-8:].lower()}/"


def _folder_is_empty(s3, bucket: str, prefix: str) -> bool:
    page = s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=2)
    return not [entry for entry in page.get("Contents") or [] if entry["Key"] != prefix]


def _promote(event, claims_and_roles, database_id, asset_id, job_id):
    row = _read_asset(event, claims_and_roles, database_id, asset_id, "POST")
    request = Ros2JobPromoteRequestModel.parse_obj(json.loads(event.get("body") or "{}"))
    query = event.get("queryStringParameters") or {}
    try:
        start = int(query.get("start", 0))
    except (TypeError, ValueError):
        return validation_error(body={"message": "start must be a whole number."}, event=event)
    job = reconcile(_job_for_change(event, claims_and_roles, row, database_id, asset_id, job_id))
    if job.get("state") not in PROMOTABLE_STATES:
        return general_error(status_code=409, body={"message": MESSAGE_NOT_PROMOTABLE}, event=event)
    details, asset_root, s3 = _asset_location(event, row)
    bucket = details["bucketName"]
    destination = request.destinationFolder or default_destination(job["relativeFileKey"], job["kind"], job_id)
    destination_prefix = assetLocations.object_key_for_request(asset_root, destination.rstrip("/") + "/x")
    if destination_prefix is None:
        return validation_error(body={"message": MESSAGE_DESTINATION_INVALID}, event=event)
    destination_prefix = destination_prefix[:-1]
    if destination_prefix.startswith(asset_root + ".vams-catalog/") or destination_prefix == asset_root:
        return validation_error(body={"message": MESSAGE_DESTINATION_INVALID}, event=event)
    # A system-owned folder name is reserved at any depth below the asset root, as on every user write path.
    if key_has_system_owned_segment(destination_prefix[len(asset_root):]):
        return validation_error(body={"message": MESSAGE_DESTINATION_INVALID}, event=event)
    outputs = _job_outputs(job)
    if request.keys is not None:
        wanted = set(request.keys)
        known = {entry["key"] for entry in outputs}
        if not wanted <= known:
            return validation_error(body={"message": MESSAGE_PROMOTE_KEY_UNKNOWN}, event=event)
        outputs = [entry for entry in outputs if entry["key"] in wanted]
    if start < 0 or start > len(outputs):
        return validation_error(body={"message": "start is past the outputs."}, event=event)
    promotions = list(job.get("promotions") or [])
    continuing = any(p.get("destinationFolder") == destination for p in promotions)
    if start > 0 and not continuing:
        return validation_error(body={"message": "A promotion continues only into the folder it started in."},
                                event=event)
    if start == 0 and not continuing and not _folder_is_empty(s3, bucket, destination_prefix):
        return general_error(status_code=409, body={"message": MESSAGE_DESTINATION_EXISTS}, event=event)
    nested = nested_locations_of_asset(asset_table, buckets_table, row, bucket, include_shared=True,
                                       asset_table_name=_ASSET_TABLE_NAME)
    user = (claims_and_roles.get("tokens") or ["unknown"])[0]
    deadline = time.monotonic() + PROMOTE_SECONDS_BUDGET
    copied: List[str] = []
    skipped: List[Dict[str, str]] = []
    index = start
    while index < len(outputs) and len(copied) + len(skipped) < PROMOTE_BATCH_LIMIT and time.monotonic() < deadline:
        entry = outputs[index]
        index += 1
        reason = _copy_output(s3, bucket, asset_root, job, entry, destination_prefix, nested, user, database_id,
                              asset_id)
        if reason:
            skipped.append({"key": entry["key"], "reason": reason})
        else:
            copied.append(entry["key"])
    if not continuing:
        entry = {"destinationFolder": destination, "by": user, "at": _iso(_now())}
        if len(promotions) < 20:
            # An append, so two promotes of one job at the same time both keep their entry.
            catalog_state_table.update_item(
                Key=_job_key(database_id, asset_id, job_id),
                UpdateExpression="SET promotions = list_append(if_not_exists(promotions, :empty), :new)",
                ExpressionAttributeValues={":empty": [], ":new": [entry]})
        else:
            promotions.append(entry)
            catalog_state_table.update_item(Key=_job_key(database_id, asset_id, job_id),
                                            UpdateExpression="SET promotions = :p", ExpressionAttributeValues={
                                                ":p": promotions[-20:]})
    next_start = index if index < len(outputs) else None
    log_action(event, "dataCatalogRos2JobPromote", entity_id=job_id, database_id=database_id, asset_id=asset_id,
               details={"jobId": job_id, "destinationFolder": destination, "start": start, "copied": len(copied),
                        "skipped": len(skipped)})
    body: Dict[str, Any] = {"jobId": job_id, "destinationFolder": destination, "copied": copied, "skipped": skipped,
                            "total": len(outputs)}
    if next_start is not None:
        body["nextStart"] = next_start
    return success(body=body)


def _copy_output(s3, bucket, asset_root, job, entry, destination_prefix, nested, user, database_id,
                 asset_id) -> Optional[str]:
    """Copies one output; returns a reason code when the output is not copied."""
    source_key = job["outputPrefix"] + entry["key"]
    dest_key = destination_prefix + entry["key"]
    relative = assetLocations.relative_path_in(asset_root, dest_key)
    if relative is None or "//" in relative:
        return "destinationInvalid"
    if system_owned_key_refusal(relative) is not None:
        return "reservedFolder"
    if PREVIEW_FILE_PATTERN in relative:
        return "previewNameReserved"
    if exceeds_s3_object_key_limit(dest_key):
        return "keyTooLong"
    if not validateUnallowedFileExtensionAndContentType(dest_key, ""):
        return "extensionNotAllowed"
    if nested.holder(dest_key) is not None:
        return "nestedAssetPath"
    if int(entry.get("bytes") or 0) > COPY_OBJECT_LIMIT:
        return "tooLargeToCopy"
    # The existence check and the copy are not atomic (S3 has no conditional CopyObject): two promotes into one
    # folder at the same moment can both pass, and the later copy becomes a new version of the key.
    try:
        s3.head_object(Bucket=bucket, Key=dest_key)
        return "destinationExists"
    except ClientError as error:
        if not _is(error, "404", "NoSuchKey", "NotFound"):
            raise
    try:
        head = s3.head_object(Bucket=bucket, Key=source_key)
    except ClientError as error:
        if _is(error, "404", "NoSuchKey", "NotFound"):
            return "outputMissing"
        raise
    metadata = {
        ASSET_ID_METADATA_KEY: asset_id,
        DATABASE_ID_METADATA_KEY: database_id,
        VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_FILE_COPY,
        VAMS_CHANGE_USER_ID_METADATA_KEY: user,
        VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY: "/" + source_key[len(asset_root):],
    }
    # TaggingDirective REPLACE with no tag set: a job writes its outputs without tags, so there is nothing to
    # carry, and the copy needs no s3:GetObject(Version)Tagging on the source or s3:PutObjectTagging on the target
    # (the default COPY directive reads and writes tags and is refused without them).
    s3.copy_object(Bucket=bucket, Key=dest_key, ACL="bucket-owner-full-control", MetadataDirective="REPLACE",
                   TaggingDirective="REPLACE", Metadata=metadata, ContentType=head.get("ContentType") or "application/octet-stream",
                   CopySource={"Bucket": bucket, "Key": source_key, "VersionId": head.get("VersionId")}
                   if head.get("VersionId") else {"Bucket": bucket, "Key": source_key})
    return None


# --------------------------------------------------------------------------------------------------------------
# Entrypoint
# --------------------------------------------------------------------------------------------------------------

INTERNAL_KEY = "jobKindCall"
_INTERNAL_OPS = ("launch", "reconcile", "cancel", "outputUrl")


def _refusal_of(response: APIGatewayProxyResponseV2) -> Dict[str, Any]:
    """A route response as the refusal a launch answers: its status, message and code."""
    try:
        body = json.loads(response.get("body") or "{}")
    except ValueError:
        body = {}
    refusal = {"status": int(response.get("statusCode") or 500),
               "message": body.get("message") if isinstance(body.get("message"), str) else "Internal Server Error"}
    if isinstance(body.get("code"), str):
        refusal["code"] = body["code"]
    return refusal


def _internal_job(call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    database_id, asset_id, job_id = call.get("databaseId"), call.get("assetId"), call.get("jobId")
    valid, _ = validate({"databaseId": {"value": database_id, "validator": "ID"},
                         "assetId": {"value": asset_id, "validator": "ASSET_ID"}})
    if not valid or not is_valid_job_id(job_id):
        return None
    return catalog_state_table.get_item(Key=_job_key(database_id, asset_id, job_id), ConsistentRead=True).get("Item")


def _internal(call: Dict[str, Any]) -> Dict[str, Any]:
    """One call of the core jobs service (``dataCatalogJobKinds.py``). The stack grants invoke on this function to
    API Gateway (for the two routes) and to the jobs service's role only; an API Gateway event always carries
    ``requestContext`` and never reaches this branch. Answers are small objects with no AWS error text."""
    op = call.get("op")
    if op == "launch":
        event: Dict[str, Any] = {}
        try:
            response = _launch(event, call)
        except _Refusal as refusal:
            response = refusal.response
        except ValidationError as error:
            response = validation_error(body={"message": validation_error_message(error)})
        except BucketNotConnectedError as error:
            response = bucket_not_connected_error(error, event)
        if response.get("statusCode") == 202:
            return json.loads(response["body"])
        return _refusal_of(response)
    if op in ("reconcile", "cancel", "outputUrl"):
        row = _internal_job(call)
        if op == "outputUrl":
            # Brought to what Batch says first: a link is for an ended job's outputs only.
            return {} if row is None else output_link(reconcile(row), call.get("outputId"))
        if row is None:
            # The framework row outlived the job row (or the ids do not match): the job cannot be followed.
            return {"state": "FAILED", "stateReason": "jobRecordGone"} if op == "reconcile" else {
                "outcome": CANCEL_NOT_CANCELLABLE}
        if op == "cancel":
            return {"outcome": _cancel(row)}
        row = reconcile(row)
        answer: Dict[str, Any] = {"state": FRAMEWORK_STATE.get(row.get("state"), "FAILED"),
                                  "progress": {"outputCount": int(row.get("outputCount") or 0),
                                               "outputBytes": int(row.get("outputBytes") or 0)}}
        reason = "capped" if row.get("state") == STATE_CAPPED else row.get("reason")
        if isinstance(reason, str) and REASON_CODE.match(reason):
            answer["stateReason"] = reason
        if answer["state"] != FRAMEWORK_STATE[STATE_SUBMITTED] and answer["state"] != FRAMEWORK_STATE[STATE_RUNNING]:
            # Ended: the framework row keeps the first output references (one result read, once).
            answer["outputs"] = output_refs(row)
        return answer
    return {"status": 400, "message": "Unknown job kind call"}


@audited_handler
def _api_handler(event: Dict[str, Any], context: LambdaContext) -> APIGatewayProxyResponseV2:
    normalize_event(event)
    logger.info(event_log_summary(event))
    try:
        claims_and_roles = request_to_claims(event)
        allowed = False
        if len(claims_and_roles.get("tokens", [])) > 0:
            if CasbinEnforcer(claims_and_roles).enforceAPI(event):
                allowed = True
        if not allowed:
            return authorization_error(event=event)
        http = event["requestContext"]["http"]
        path, method = http["path"], http["method"]
        parameters = event.get("pathParameters") or {}
        database_id, asset_id, job_id = parameters.get("databaseId"), parameters.get("assetId"), parameters.get("jobId")
        valid, message = validate({"databaseId": {"value": database_id, "validator": "ID"},
                                   "assetId": {"value": asset_id, "validator": "ASSET_ID"}})
        if not valid:
            return validation_error(body={"message": message}, event=event)
        if API_ADDON_DATA_CATALOG_JOB_PROMOTE.matches(path) and method == "POST":
            return _promote(event, claims_and_roles, database_id, asset_id, job_id)
        if API_ADDON_DATA_CATALOG_JOB_OUTPUTS.matches(path) and method == "GET":
            return _outputs(event, claims_and_roles, database_id, asset_id, job_id)
        return general_error(status_code=404, body={"message": "Not Found"}, event=event)
    except _Refusal as refusal:
        return refusal.response
    except ValidationError as error:
        return validation_error(body={"message": validation_error_message(error)}, event=event)
    except json.JSONDecodeError:
        return validation_error(body={"message": "The request body is not valid JSON."}, event=event)
    except DataCatalogScopeForbidden:
        return authorization_error(event=event)
    except DataCatalogScopeUnavailable:
        return service_unavailable(body={"message": "Service unavailable"}, event=event)
    except BucketNotConnectedError as error:
        return bucket_not_connected_error(error, event)
    except VAMSGeneralErrorResponse as error:
        return general_error(status_code=error.status_code, body={"message": error.user_message}, event=event)
    except Exception as error:
        logger.error("ROS 2 job request failed", extra={"errorType": type(error).__name__})
        return internal_error(event=event)


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Any:
    """API Gateway events go to the routes; a ``jobKindCall`` without ``requestContext`` is the core jobs service."""
    if isinstance(event, dict) and "requestContext" not in event and isinstance(event.get(INTERNAL_KEY), dict):
        call = event[INTERNAL_KEY]
        if call.get("op") not in _INTERNAL_OPS:
            return {"status": 400, "message": "Unknown job kind call"}
        try:
            return _internal(call)
        except Exception as error:
            logger.error("ROS 2 job kind call failed", extra={"op": call.get("op"), "errorType": type(error).__name__})
            raise RuntimeError("The job kind call failed") from None
    return _api_handler(event, context)
