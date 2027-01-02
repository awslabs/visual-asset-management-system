# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Download as Zip API (prepared downloads).

Routes (common/apiRoutes.py ZIP_DOWNLOAD_ROUTES):
  POST   /database/{databaseId}/assets/{assetId}/download/zip                    create a job
  GET    /database/{databaseId}/assets/{assetId}/download/zip                    caller's jobs for the asset
  GET    /download/zip                                                           caller's jobs, all assets
  GET    /database/{databaseId}/assets/{assetId}/download/zip-all-users          every user's jobs for
                                                                                 the asset
  GET    /database/{databaseId}/assets/{assetId}/download/zip/{requestId}        one job
  DELETE /database/{databaseId}/assets/{assetId}/download/zip/{requestId}        cancel or delete
                                                                                 (?intent=cancel: never deletes)
  POST   /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url    presigned URL

Every call: Tier-1 route check, then the feature check (404 while app.pipelines.useZipDownloads is off), then
validation, then Tier-2 asset GET (the download path's action). Jobs are keyed by the AUTHENTICATED
user id. A caller gets, cancels and deletes only their own; another user's job, or a job named under
another asset's path, answers the same 404 as a missing one.

Shared view (owner decision on #1125, the Download Queue's "Show all users"): the all-users list
route returns every user's unexpired jobs for one asset, through the asset index, to a caller whose
role allows that route (Tier 1) and who may read the asset (Tier 2); a caller who may not read it
gets the same 404 as for a missing asset. Each row carries the API's own advisory flags for the caller
(canDownload, canRemove). The download URL route also signs another user's finished archive for a
caller who may download from the asset: the same checks as a file download (Tier 1 on the asset's
file download route, Tier 2 asset GET), plus the URL route itself. For every archive, the requester's
own or another user's, the URL route rechecks the archive's member files against the download
eligibility rules at the time of the request. Cancel and delete stay with the requester.

A create resolves and checks the selection (refusing the whole job on any archived, delete-marker,
archive-storage-class or blocked file, owner decision), writes the request manifest and a QUEUED row,
and launches the zipArchive system workflow as SYSTEM_USER through the system-pipeline cross-call
(common/workflows/systemPipelines.py), recording the run's id (workflowExecutionId) on the job. The
zipArchive container writes progress and the final status; the read-time reconcile here (_reconcile)
finalizes what it could not, from the run's status on its workflow execution row, whenever the job is
next read (get, list, presigned URL, the per-user cap check). No terminal callback reaches this
function: the job follows its run by the stored id only. Incomplete uploads a run leaves behind that
no reader aborts are removed by the ``vams.preparedDownloads/`` lifecycle rule after a day.

The same function also serves one direct invoke that no API route reaches: a pass of a stopped job's
delayed sweep, sent by the zip download sweep state machine. lambda_handler dispatches on the event's
envelope, never on a request body: API Gateway builds every proxy event with a ``requestContext`` and
cannot add top-level keys, so an event with one is always an API request, whatever its body says; an
event without one is an internal invoke and never reaches the API dispatch. Any other shape is
logged and ignored.
"""

import base64
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from aws_lambda_powertools.utilities.typing import LambdaContext

from common import zipDownloads as zd
from common.apiRoutes import (
    API_ZIP_DOWNLOADS_ASSET,
    API_ZIP_DOWNLOADS_ASSET_ALL_USERS,
    API_ZIP_DOWNLOADS_ASSET_REQUEST,
    API_ZIP_DOWNLOADS_ASSET_REQUEST_URL,
    API_ZIP_DOWNLOADS_GLOBAL,
)
from common.assetLocations import is_folder_location
from common.fileAttribution import nested_locations_of_asset
from common.constants import UNALLOWED_FILE_EXTENSION_LIST, UNALLOWED_MIME_LIST
from common.downloadEligibility import (
    ARCHIVED_STORAGE_CLASSES,
    MSG_FILE_NOT_FOUND,
    MSG_FILE_TYPE_NOT_ALLOWED,
    MSG_VERSION_ARCHIVED,
    STATUS_VERSION_ARCHIVED,
    asset_relative_key,
    is_file_archived,
    require_distributable_asset,
    resolve_asset_file_key,
)
from common.compliance.quarantineGuard import (
    QuarantineBlockedResponse, check_quarantine_block, quarantine_refusal,
)
from common.dynamodb import query_all_items
from common.jobs.store import JobStore, is_valid_job_id, new_job_id
from common import zipJobKind as zjk
from common.resourceNames import ResourceKeys, get_bucket_name, get_table_name
from common.s3 import (deployment_region, region_routing_s3_client, register_bucket_region,
                       validateUnallowedFileExtensionAndContentType)
from common.s3PathPatterns import PREVIEW_FILE_PATTERN
from common.validators import validate
from common.workflows import executionLocks as el
from common.workflows import systemPipelines as sp
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.bucketRegistrations import require_connected
from models.common import (
    APIGatewayProxyResponseV2,
    VAMSGeneralErrorResponse,
    authorization_error,
    general_error,
    internal_error,
    success,
    validation_error,
    validation_error_message,
)
from models.assetsV3 import (
    CreateZipDownloadRequestModel,
    DeleteZipDownloadQueryModel,
    ListZipDownloadsQueryModel,
)

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)
# Read timeout of the synchronous cross-calls (launch, abort, details read): above the 900 s
# (15 minute) timeout of the invoked functions, so a call is never abandoned while it still runs.
CROSS_CALL_READ_TIMEOUT_SECONDS = 910
CROSS_CALL_CONNECT_TIMEOUT_SECONDS = 10
# Attempts of a synchronous cross-call that Lambda throttled (refused before the function ran).
CROSS_CALL_THROTTLE_ATTEMPTS = 4
CROSS_CALL_THROTTLE_BACKOFF_SECONDS = 1
# Every invoke here is synchronous (RequestResponse), and the launch is not safe to repeat: a second
# send starts a second zipArchive run the job row never records. So botocore neither retries these
# calls nor gives up on them while they still run (the #1205 rule, as in the output step and the
# trigger dispatch); only a throttle the function never ran for is retried (_invoke_request_response).
invoke_config = Config(retries={"total_max_attempts": 1},
                       read_timeout=CROSS_CALL_READ_TIMEOUT_SECONDS,
                       connect_timeout=CROSS_CALL_CONNECT_TIMEOUT_SECONDS)
lambda_client = boto3.client("lambda", config=invoke_config)
s3 = region_routing_s3_client()
logger = safeLogger(service_name="ZipDownloadService")
claims_and_roles = {}


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


ZIPDOWNLOADS_ENABLED = os.environ.get("ZIPDOWNLOADS_ENABLED", "false").strip().lower() == "true"
# Fixed, not configuration (common/zipDownloads.ZIP_DOWNLOAD_RETENTION_DAYS, 7 days).
RETENTION_DAYS = zd.ZIP_DOWNLOAD_RETENTION_DAYS
MAX_FILES_PER_REQUEST = _env_int("ZIP_DOWNLOAD_MAX_FILES_PER_REQUEST", 100000)
MAX_TOTAL_BYTES_PER_REQUEST = _env_int("ZIP_DOWNLOAD_MAX_TOTAL_BYTES_PER_REQUEST", 5497558138880)
MAX_ACTIVE_PER_USER = _env_int("ZIP_DOWNLOAD_MAX_ACTIVE_PER_USER", 5)
ARCHIVE_WORKFLOW_DATABASE_ID = os.environ.get("ZIP_ARCHIVE_WORKFLOW_DATABASE_ID",
                                              zd.ZIP_ARCHIVE_WORKFLOW_DATABASE_ID_DEFAULT)
ZIP_ARCHIVE_WORKFLOW_ID = os.environ.get("ZIP_ARCHIVE_WORKFLOW_ID", zd.ZIP_ARCHIVE_WORKFLOW_ID_DEFAULT)
EXECUTE_FUNCTION = os.environ.get("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "")
EXECUTION_SERVICE_FUNCTION = os.environ.get("EXECUTION_SERVICE_FUNCTION_NAME", "")
# The execution routes run on four functions, each serving only its own routes (#1255): the abort is
# the execution service's, the details read the execution details function's.
EXECUTION_DETAILS_FUNCTION = os.environ.get("EXECUTION_DETAILS_FUNCTION_NAME", "")
PRESIGNED_URL_TIMEOUT_SECONDS = _env_int("PRESIGNED_URL_TIMEOUT_SECONDS", 900)

# Create-time pre-scan of current-files folder / whole-asset entries. Beyond either bound the archive
# container (which checks every member before writing a byte) enforces the refusal rules and limits.
PRESCAN_MAX_OBJECTS = _env_int("ZIP_DOWNLOAD_PRESCAN_MAX_OBJECTS", 10000)
PRESCAN_MAX_SECONDS = float(os.environ.get("ZIP_DOWNLOAD_PRESCAN_MAX_SECONDS", "8"))
# Create-time HeadObject checks of explicit and asset-version-pinned files.
HEAD_CHECK_MAX_FILES = _env_int("ZIP_DOWNLOAD_HEAD_CHECK_MAX_FILES", 2000)
HEAD_CHECK_WORKERS = _env_int("ZIP_DOWNLOAD_HEAD_CHECK_WORKERS", 25)
RECONCILE_MAX_PER_CALL = 25
# Backstop for a lost Step Functions status change event (_check_run_ended): a job whose row has been
# idle this long while its run's main row is not terminal has its run checked, at most once per
# interval per job and at most RUN_CHECKS_PER_CALL jobs per list call.
RUN_CHECK_IDLE_SECONDS = 300
RUN_CHECK_INTERVAL_SECONDS = 300
RUN_CHECKS_PER_CALL = 5

try:
    zip_table_name = get_table_name(ResourceKeys.ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE)
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    executions_table_name = get_table_name(ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2)
    aux_bucket_name = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)
except Exception as e:
    logger.exception("Failed loading resource names")
    raise e

zip_table = dynamodb.Table(zip_table_name)
asset_table = dynamodb.Table(asset_table_name)
buckets_table = dynamodb.Table(buckets_table_name)
executions_table = dynamodb.Table(executions_table_name)
# The auxiliary bucket is the stack's own, in this deployment's Region: its manifest writes, aborts,
# lists, deletes and presigns (and the reconcile's and the delayed sweep's aborts, lists and
# deletes) are signed for that Region without an asset buckets table read (#1125 D17).
register_bucket_region(aux_bucket_name, deployment_region())

# The Jobs framework's table (common/zipJobKind.py): every zip download also has a job row there.
# Resolved on first use, not at import, so the five shipped routes never depend on it (D-M3): a name
# that cannot resolve only leaves the job off /jobs, like a failed mirror write.
jobs_store = None


def _jobs_store():
    global jobs_store
    if jobs_store is None:
        jobs_store = JobStore(dynamodb.Table(get_table_name(ResourceKeys.JOBS_STORAGE_TABLE)))
    return jobs_store

USER_ASSET_INDEX = "UserAssetIndex"
ASSET_INDEX = "AssetIndex"
# The member recheck of a finished archive (_recheck_members): an archive of at most this many members
# has each member head-checked; a larger one is checked from listings of its sorted member keys, in runs
# of SHARED_RECHECK_LIST_RUN members, current objects only, so the number of listing calls follows the
# member count, not the folder count or the version history. Both run on the head-check pool within the
# time bound; a check that does not finish in time signs nothing and answers 503 (try again), never the
# archived-or-deleted refusal.
SHARED_RECHECK_HEAD_MAX_FILES = HEAD_CHECK_MAX_FILES
# One ListObjectsV2 page holds up to 1,000 keys.
SHARED_RECHECK_LIST_RUN = 1000
SHARED_RECHECK_MAX_SECONDS = float(os.environ.get("ZIP_DOWNLOAD_SHARED_RECHECK_MAX_SECONDS", "15"))


class MemberCheckIncomplete(Exception):
    """The member recheck's time bound ran out before every member was confirmed."""


class ZipRefusal(VAMSGeneralErrorResponse):
    """A refused create (400, or the given status). Its text is the refusal sentence alone, as the
    API pages quote it and as the URL route already answers it, without the "VAMS General Error: "
    prefix the base class adds."""

    def __init__(self, message, status_code=400):
        super().__init__(message, status_code=status_code)
        self.message = message

    def __str__(self):
        return self.message


def _refusal_message(error) -> str:
    """The text a zip route answers a ``VAMSGeneralErrorResponse`` with: the message as raised, without
    the "VAMS General Error: " prefix the base class puts on ``str()``, so the web, the CLI and the MCP
    tools show the sentence the zip download pages quote (#1638), as the quarantine refusal already does
    (``common/compliance/quarantineGuard.QuarantineBlockedResponse``). Refusals raised by the shared
    helpers (download eligibility, asset versions) answer the same way on these routes."""
    return getattr(error, "user_message", None) or str(error)


class ZipLaunchRefused(Exception):
    """The execute handler refused the zipArchive launch with a refusal it only gives before any run
    starts (see _classify_launch_answer): no run exists. The message is the refusal's detail, for the
    service log only."""


class ZipLaunchRetryable(Exception):
    """The execute handler refused the launch for a transient reason it only gives before any run
    starts (a stale deployment it is redeploying, the state machine's execution limit): no run exists,
    and the same launch can be tried again."""


class ZipLaunchMayHaveStarted(Exception):
    """The launch failed in a way that may come after the run started (a 5xx, a timeout, or a 4xx the
    execute handler also gives after start_execution, such as a throttle or the item-size refusal).
    ``retryable`` marks a transient cause (a throttle), answered 503 instead of 500."""

    def __init__(self, detail, retryable=False):
        super().__init__(detail)
        self.retryable = retryable


# The execute handler's 4xx answers that it only gives BEFORE start_execution, so no run exists for
# them: its early returns in execute_workflow (fixed texts), the lock conflict, and its structured
# validation envelopes. Every other 4xx text can also come out of lambda_handler's exception mapping
# after a run started (a ValidationError, a VAMSGeneralErrorResponse, a throttling ClientError, the
# item-size refusal), so it is treated as "a run may exist". Pinned to executeWorkflow.py by
# tests/handlers/zipDownloads/test_zip_launch_answers.py.
PRE_START_REFUSAL_MESSAGES = frozenset({
    sp.SYSTEM_EXECUTION_INVALID_MESSAGE,
    "Workflow is archived and cannot be executed.",
    "Workflow is disabled and cannot be executed.",
    "Workflow has no deployed state machine.",
    "Workflow has no pipelines to execute.",
    "A referenced pipeline could not be found.",
    ("Workflow's deployed state machine is out of sync with its record. Update the workflow "
     "to redeploy its state machine before executing it."),
    el.LOCK_CONFLICT_MESSAGE,
    *el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values(),
})
PRE_START_REFUSAL_ENVELOPES = ("executionValidationErrors", "templateResolutionErrors")
# 403 (authorization) and 404 (a missing workflow, asset or input file) are only early returns.
PRE_START_REFUSAL_STATUSES = frozenset({403, 404})
# 409: a stale deployment (refused before the start, or Step Functions refused a pruned version).
PRE_START_RETRYABLE_STATUSES = frozenset({409})
# start_execution itself refused it: nothing started.
PRE_START_RETRYABLE_PREFIXES = ("ExecutionLimitExceeded:",)
# A throttle can hit the record writes after start_execution: a run may exist, but a retry later works.
MAY_HAVE_STARTED_RETRYABLE_PREFIXES = ("ThrottlingException:",)

LAUNCH_RETRY_DELAY_SECONDS = 1


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

# The asset-level 404 body (a missing asset and one the caller may not read answer alike).
ASSET_NOT_FOUND_MESSAGE = "Asset not found"


def _not_found(event):
    return general_error(status_code=404, body={"message": zd.MSG_NOT_FOUND}, event=event)


def _denied(event, action, database_id, asset_id, request_id=None, details=None,
            message=zd.MSG_NOT_FOUND):
    """Record a data-level denial of ``action`` (written at once, to the authorization group) and
    answer the same 404 as a miss, so the response never tells a denial from a miss (#1125 D29).

    ``action`` is the route's own action, so the request outcome (``@audited_handler``) sees it as
    recorded and adds no failed record. The 404 is built without the event, so the errors group gets
    no failed record for the request either: the denial is the request's one outcome (#1125 D34)."""
    log_action(event, action, outcome="denied", reason="forbidden", database_id=database_id,
               asset_id=asset_id, entity_id=request_id, details=details)
    return general_error(status_code=404, body={"message": message})


def _asset_not_found(event, action, database_id, asset_id, asset):
    """The one answer for an asset that does not exist and one the caller may not read (Tier-2 GET):
    the same 404 "Asset not found", so a caller cannot tell the two apart (#1125 D29).

    The audit record tells them apart: an asset that exists is recorded as a denial of ``action``
    (its only record); a missing one is recorded by the request outcome (``@audited_handler``) as
    failed, notFound, with the errors-group record every error response writes."""
    if asset:
        return _denied(event, action, database_id, asset_id, message=ASSET_NOT_FOUND_MESSAGE)
    return general_error(status_code=404, body={"message": ASSET_NOT_FOUND_MESSAGE}, event=event)


def _caller_id() -> str:
    tokens = claims_and_roles.get("tokens") or []
    return tokens[0] if tokens else ""


def _json_body(event):
    body = event.get("body")
    if body is None or body == "":
        return {}
    if isinstance(body, dict):
        return body
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            raise VAMSGeneralErrorResponse("Invalid JSON in request body")
        if not isinstance(parsed, dict):
            raise VAMSGeneralErrorResponse("Request body must be a JSON object")
        return parsed
    raise VAMSGeneralErrorResponse("Request body cannot be parsed")


def _validate_path(database_id, asset_id, request_id=None):
    checks = {"databaseId": {"value": database_id, "validator": "ID"},
              "assetId": {"value": asset_id, "validator": "ASSET_ID"}}
    (valid, message) = validate(checks)
    if not valid:
        return message
    if request_id is not None and not zd.is_request_id(request_id):
        return "requestId is invalid"
    return None


def _get_asset(database_id, asset_id):
    """The live asset record (archived assets are not in the live table) or None."""
    response = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id})
    return response.get("Item")


def _can_read_asset(asset) -> bool:
    """Tier-2 GET on the asset (the download path's action). Fails closed on empty tokens."""
    if not asset:
        return False
    if len(claims_and_roles.get("tokens") or []) == 0:
        return False
    obj = dict(asset)
    obj["object__type"] = "asset"
    return bool(CasbinEnforcer(claims_and_roles).enforce(obj, "GET"))


def _route_allowed(method, path) -> bool:
    """Tier-1 decision for a concrete API path other than the one being called (the asset's file
    download route, a row's URL or cancel route). Fails closed on empty tokens. Not audited here: the
    caller audits the denial of the operation it refuses, and the list's per-row flags are advisory."""
    if len(claims_and_roles.get("tokens") or []) == 0:
        return False
    enforcer = CasbinEnforcer(claims_and_roles)
    return bool(enforcer.service_object.enforce({"object__type": "api", "route__path": path}, method))


def _concrete_path(template, database_id, asset_id, request_id=None):
    path = template.replace("{databaseId}", database_id).replace("{assetId}", asset_id)
    return path.replace("{requestId}", request_id) if request_id is not None else path


def _may_download_from_asset(database_id, asset_id) -> bool:
    """The file download path's Tier-1 check for this asset (POST
    /database/{databaseId}/assets/{assetId}/download); the caller has already passed Tier 2."""
    return _route_allowed("POST", f"/database/{database_id}/assets/{asset_id}/download")


def _bucket_details(bucket_id):
    response = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id), Limit=1)
    items = response.get("Items") or []
    if not items or not items[0].get("bucketName"):
        raise VAMSGeneralErrorResponse("Error getting asset bucket details.")
    return require_connected(items[0])


def _plain(value):
    """DynamoDB Decimals to int for JSON."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _encode_token(last_key) -> str:
    return base64.b64encode(json.dumps(_plain(last_key)).encode("utf-8")).decode("utf-8")


def _decode_token(token, expected: dict, allowed_keys) -> dict:
    """Decode a startingToken and check it names the caller's own partition. Any other token is a
    caller error, so a token can never move a query outside the caller's own rows."""
    try:
        decoded = json.loads(base64.b64decode(token.encode("utf-8"), validate=True).decode("utf-8"))
    except Exception:
        raise VAMSGeneralErrorResponse("Invalid startingToken")
    if not isinstance(decoded, dict) or set(decoded) != set(allowed_keys):
        raise VAMSGeneralErrorResponse("Invalid startingToken")
    for key, value in expected.items():
        if decoded.get(key) != value:
            raise VAMSGeneralErrorResponse("Invalid startingToken")
    if not all(isinstance(v, str) for v in decoded.values()):
        raise VAMSGeneralErrorResponse("Invalid startingToken")
    return decoded


# ---------------------------------------------------------------------------
# Selection resolution and eligibility (create time)
# ---------------------------------------------------------------------------

def _head(bucket, key, version_id=None):
    params = {"Bucket": bucket, "Key": key}
    if version_id:
        params["VersionId"] = version_id
    return s3.head_object(**params)


def _archived_key(key) -> bool:
    """Whether a key enters the archive: a preview companion ({file}.previewFile.{ext}) does not unless
    the job includes preview files (zd.INCLUDE_PREVIEW_FILES_KEY), as the file list hides them."""
    return zd.ZIP_DOWNLOAD_INCLUDE_PREVIEW_FILES or PREVIEW_FILE_PATTERN not in (key or "")


def _is_delete_marker(error):
    """Whether a HeadObject error answered for a delete marker (x-amz-delete-marker: true)."""
    headers = (error.response.get("ResponseMetadata") or {}).get("HTTPHeaders") or {}
    return str(headers.get("x-amz-delete-marker", "")).lower() == "true"


def _check_member(bucket, key, version_id):
    """Every per-file refusal rule on one resolved member. Returns its size."""
    try:
        head = _head(bucket, key, version_id)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code in ("404", "NoSuchKey", "NotFound", "NoSuchVersion"):
            # An archived file's current version is a delete marker: S3 answers 404 and marks it.
            if _is_delete_marker(e):
                raise ZipRefusal(zd.MSG_ARCHIVED_IN_SELECTION)
            raise ZipRefusal(MSG_FILE_NOT_FOUND)
        if code in ("405", "MethodNotAllowed"):
            raise ZipRefusal(MSG_VERSION_ARCHIVED, status_code=STATUS_VERSION_ARCHIVED)
        if code in ("400", "InvalidArgument"):
            raise ZipRefusal(MSG_FILE_NOT_FOUND)
        raise
    if is_file_archived(head):
        raise ZipRefusal(zd.MSG_ARCHIVED_IN_SELECTION)
    if not validateUnallowedFileExtensionAndContentType(key, head.get("ContentType", "")):
        raise ZipRefusal(MSG_FILE_TYPE_NOT_ALLOWED)
    return int(head.get("ContentLength", 0))


def _check_members(bucket, members):
    """Head-check members in parallel; the first refusal refuses the job."""
    with ThreadPoolExecutor(max_workers=max(1, HEAD_CHECK_WORKERS)) as pool:
        futures = [pool.submit(_check_member, bucket, m["key"], m.get("versionId")) for m in members]
        sizes = []
        try:
            for future in futures:
                sizes.append(future.result())
        finally:
            for future in futures:
                future.cancel()
    return sizes


def _prescan_prefix(bucket, prefix, deadline, budget, nested=None):
    """List the current (latest, not deleted) objects under a prefix within a budget.

    Returns (count, bytes, complete). Refuses on an archive storage class or a blocked extension.
    Folder marker keys (ending in '/') are not files, and preview companions are not archived."""
    count, total, kwargs = 0, 0, {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 1000}
    while True:
        if time.monotonic() > deadline or budget[0] <= 0:
            return count, total, False
        response = s3.list_object_versions(**kwargs)
        for version in response.get("Versions", []) or []:
            key = version.get("Key", "")
            if not version.get("IsLatest") or key.endswith("/") or not _archived_key(key):
                continue
            if nested and not nested.keep(key):
                continue
            if version.get("StorageClass") in ("GLACIER", "DEEP_ARCHIVE"):
                raise ZipRefusal("The selection includes a file in an archive storage class; "
                                 "archived files cannot be included in a zip download")
            if not validateUnallowedFileExtensionAndContentType(key, ""):
                raise ZipRefusal(MSG_FILE_TYPE_NOT_ALLOWED)
            count += 1
            total += int(version.get("Size", 0))
            budget[0] -= 1
        if not response.get("IsTruncated"):
            return count, total, True
        kwargs["KeyMarker"] = response.get("NextKeyMarker", "")
        kwargs["VersionIdMarker"] = response.get("NextVersionIdMarker", "")


def _enforce_limits(files, size):
    if files > MAX_FILES_PER_REQUEST:
        raise ZipRefusal(f"The selection has more than {MAX_FILES_PER_REQUEST} files")
    if size > MAX_TOTAL_BYTES_PER_REQUEST:
        raise ZipRefusal(f"The selection is larger than {MAX_TOTAL_BYTES_PER_REQUEST} bytes")


def _version_entry_key(path) -> str:
    """A version entry's or a selected file's path with exactly one leading '/' removed (the rule of
    assetVersions.version_entry_key), so 'x' and '/x' name one file and '//x' another."""
    path = str(path or "")
    return path[1:] if path.startswith("/") else path


def _resolve_pinned(database_id, asset_id, bucket, base_key, request, nested=None):
    """Resolve the selection against an asset version snapshot: every selected file, folder or the
    whole asset becomes the file versions recorded in that version. A recorded file a nested asset's
    location holds is that asset's and is left out."""
    # Imported here: the asset-version helpers are a handler module with its own module-level setup.
    from handlers.assets.assetVersions import (
        get_asset_file_versions,
        resolve_asset_version_id_from_alias,
        validate_asset_version_exists,
    )
    asset_version_id = request.assetVersionId
    if request.assetVersionIdAlias:
        asset_version_id = resolve_asset_version_id_from_alias(database_id, asset_id,
                                                               request.assetVersionIdAlias)
    validate_asset_version_exists(database_id, asset_id, asset_version_id)
    # A failed read raises (answered 500), so it is never reported as a selection the version lacks.
    snapshot = get_asset_file_versions(database_id, asset_id, asset_version_id, raise_errors=True) or {}
    recorded = {}
    for f in snapshot.get("files") or []:
        rel = _version_entry_key(f.get("relativeKey"))
        # A stored '//x' is '/x' here and resolves below as the path '//x', the key '{folder}/x' (#1977)
        if rel and f.get("versionId") and _archived_key(rel) and (not nested or nested.keep(base_key + rel)):
            recorded[rel] = f
    chosen = {}
    for entry in request.selection:
        rel = _version_entry_key(entry.relativePath)
        if entry.type == "file" and not _archived_key(rel):
            # A preview companion is left out like in a folder or the whole asset, not refused.
            continue
        if entry.type == "asset":
            chosen.update(recorded)
        elif entry.type == "folder":
            matched = {k: v for k, v in recorded.items() if k.startswith(rel)}
            if not matched:
                raise ZipRefusal("A selected folder has no files in the requested asset version")
            chosen.update(matched)
        else:
            if rel not in recorded:
                raise ZipRefusal("File not found in the requested asset version")
            chosen[rel] = recorded[rel]
    if not chosen:
        raise ZipRefusal("No files found in the requested asset version")
    pinned = []
    for rel in sorted(chosen):
        key = resolve_asset_file_key(base_key, "/" + rel)
        pinned.append({"key": key, "relativePath": "/" + rel,
                       "versionId": chosen[rel]["versionId"], "size": int(chosen[rel].get("size") or 0)})
    _enforce_limits(len(pinned), sum(p["size"] for p in pinned))
    if len(pinned) <= HEAD_CHECK_MAX_FILES:
        sizes = _check_members(bucket, pinned)
        for p, size in zip(pinned, sizes):
            p["size"] = size
        _enforce_limits(len(pinned), sum(sizes))
    return asset_version_id, pinned


def _resolve_current(bucket, base_key, request, nested=None):
    """Resolve a current-files selection. Explicit files are fully checked; folders and the whole
    asset are pre-scanned within a budget. Returns (entries, files, bytes, complete). A selected path a
    nested asset's location holds answers as a missing file or folder, and a folder's or the whole
    asset's nested files are left out."""
    entries, explicit = [], []
    for entry in request.selection:
        key = resolve_asset_file_key(base_key, entry.relativePath)
        if nested and nested.holder(key):
            raise ZipRefusal(MSG_FILE_NOT_FOUND if entry.type == "file"
                             else "A selected folder is empty or does not exist")
        if entry.type == "file" and not _archived_key(key):
            # A preview companion is left out like in a folder or the whole asset, not refused.
            continue
        record = {"type": entry.type, "key": key, "relativePath": entry.relativePath}
        if entry.type == "file":
            record["versionId"] = entry.versionId or None
            explicit.append(record)
        entries.append(record)
    if not entries:
        raise ZipRefusal(zd.MSG_NO_FILES)
    if len(explicit) > HEAD_CHECK_MAX_FILES:
        raise ZipRefusal(f"Select at most {HEAD_CHECK_MAX_FILES} individual files, or select their "
                         f"folder")
    sizes = _check_members(bucket, explicit) if explicit else []
    files, total, complete = len(explicit), sum(sizes), True
    _enforce_limits(files, total)
    deadline = time.monotonic() + PRESCAN_MAX_SECONDS
    budget = [PRESCAN_MAX_OBJECTS]
    for record in entries:
        if record["type"] == "file":
            continue
        count, size, done = _prescan_prefix(bucket, record["key"], deadline, budget, nested)
        if done and count == 0:
            raise ZipRefusal("A selected folder is empty or does not exist")
        files, total = files + count, total + size
        complete = complete and done
        _enforce_limits(files, total)
    return entries, files, total, complete


# ---------------------------------------------------------------------------
# Launch, reconcile, cleanup
# ---------------------------------------------------------------------------

def _invoke_request_response(function_name, invoke_event):
    """Invoke a function synchronously, once. Lambda refuses a throttled invoke before the function
    runs (TooManyRequestsException), so that one is retried with a short backoff; any other error,
    including a read timeout, is raised and never repeated, since the call may have done its work."""
    body = json.dumps(invoke_event).encode("utf-8")
    for attempt in range(CROSS_CALL_THROTTLE_ATTEMPTS):
        try:
            return lambda_client.invoke(FunctionName=function_name, InvocationType="RequestResponse",
                                        Payload=body)
        except ClientError as e:
            throttled = e.response.get("Error", {}).get("Code") == "TooManyRequestsException"
            if not throttled or attempt == CROSS_CALL_THROTTLE_ATTEMPTS - 1:
                raise
            logger.warning(f"Invoke of {function_name} throttled; retrying (attempt {attempt + 2})")
            time.sleep(CROSS_CALL_THROTTLE_BACKOFF_SECONDS * (2 ** attempt))


def _launch(row, request_entries, pinned):
    """Launch the zipArchive system workflow for a job as SYSTEM_USER. Returns the execution id."""
    if not EXECUTE_FUNCTION:
        raise RuntimeError("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME is not configured")
    database_id, asset_id = row["databaseId"], row["assetId"]
    if pinned or len(request_entries) > 1000:
        input_paths = ["/"]
    else:
        input_paths = [e["relativePath"] for e in request_entries]
    body = {"inputFiles": [{"databaseId": database_id, "assetId": asset_id, "relativeFileKey": p}
                           for p in input_paths]}
    context = {"v": zd.CONTEXT_VERSION, "requestId": row["requestId"], "userId": row["userId"],
               "databaseId": database_id, "assetId": asset_id, "manifestKey": row["manifestKey"]}
    execute_path = f"/workflows/{ARCHIVE_WORKFLOW_DATABASE_ID}/{ZIP_ARCHIVE_WORKFLOW_ID}/execute"
    invoke_event = {
        "requestContext": {"http": {"method": "POST", "path": execute_path}},
        "pathParameters": {"workflowDatabaseId": ARCHIVE_WORKFLOW_DATABASE_ID,
                           "workflowId": ZIP_ARCHIVE_WORKFLOW_ID},
        "queryStringParameters": {},
        "body": json.dumps(body),
        "lambdaCrossCall": {"userName": sp.SYSTEM_PIPELINE_USER_NAME,
                            "source": sp.SYSTEM_PIPELINE_SOURCE_MARKER},
        sp.SYSTEM_EXECUTION_EVENT_KEY: {"triggerType": zd.ZIP_SYSTEM_TRIGGER,
                                        "context": context},
    }
    response = _invoke_request_response(EXECUTE_FUNCTION, invoke_event)
    payload = response.get("Payload")
    inner = json.loads(payload.read().decode("utf-8")) if payload else {}
    status_code = inner.get("statusCode", 500)
    inner_body = json.loads(inner["body"]) if isinstance(inner.get("body"), str) and inner.get("body") else {}
    # The execute handler answers {"message": ExecuteWorkflowResponseModel} on success, and
    # {"message": "<reason>"} on a refusal (the same envelope the execution service's re-run reads).
    message = inner_body.get("message")
    execution_id = message.get("executionId") if isinstance(message, dict) else None
    if status_code == 200 and execution_id:
        return execution_id
    # The refusal as the execute handler gave it: a string, or {"executionValidationErrors": [...]}
    # / {"templateResolutionErrors": ...}. Kept whole for the service log (D10); never returned.
    detail = message if isinstance(message, str) else json.dumps(message, default=str)
    detail = f"zipArchive workflow launch answered {status_code}: {str(detail)[:2000]}"
    raise _classify_launch_answer(status_code, message, detail)


def _classify_launch_answer(status_code, message, detail):
    """The exception for an execute handler answer that started no recorded run. Only answers the
    handler gives before start_execution say "no run exists"; any other 4xx may come after a run
    started (lambda_handler maps exceptions from the record writes to 4xx too), so it is treated like
    a 5xx: the job row is kept FAILED, and a run that did start loses against it."""
    if not isinstance(status_code, int) or not 400 <= status_code < 500:
        return ZipLaunchMayHaveStarted(detail)
    text = message if isinstance(message, str) else ""
    if status_code in PRE_START_RETRYABLE_STATUSES or text.startswith(PRE_START_RETRYABLE_PREFIXES):
        return ZipLaunchRetryable(detail)
    if status_code in PRE_START_REFUSAL_STATUSES:
        return ZipLaunchRefused(detail)
    if status_code == 400 and (
            text in PRE_START_REFUSAL_MESSAGES
            or (isinstance(message, dict) and any(k in message for k in PRE_START_REFUSAL_ENVELOPES))):
        return ZipLaunchRefused(detail)
    return ZipLaunchMayHaveStarted(detail, retryable=text.startswith(MAY_HAVE_STARTED_RETRYABLE_PREFIXES))


def _launch_retrying_once(row, request_entries, pinned):
    """_launch, tried a second time only when the first answer said no run exists and the cause is
    transient (a stale deployment the handler redeploys, the execution limit). Never retried when a
    run may exist: a repeated launch would start a second run the job row never records (#1205)."""
    try:
        return _launch(row, request_entries, pinned)
    except ZipLaunchRetryable as first:
        logger.warning(f"Zip download {row['requestId']} launch retried once: {first}")
        time.sleep(LAUNCH_RETRY_DELAY_SECONDS)
        return _launch(row, request_entries, pinned)


def _abort_execution(execution_id):
    """Abort the job's workflow run through the execution service's abort route (SYSTEM_USER
    cross-call), which also stops its Batch job. Best-effort: the job is already finalized, the
    container stops when it finds that, and the delayed sweep and the abort-incomplete-multipart
    lifecycle rule are the backstops for its uploads."""
    if not execution_id or not EXECUTION_SERVICE_FUNCTION:
        return False
    invoke_event = {
        "requestContext": {"http": {"method": "DELETE",
                                    "path": f"/workflows/executions/{execution_id}"}},
        "pathParameters": {"executionId": execution_id},
        "queryStringParameters": {},
        "lambdaCrossCall": {"userName": sp.SYSTEM_PIPELINE_USER_NAME},
    }
    try:
        response = _invoke_request_response(EXECUTION_SERVICE_FUNCTION, invoke_event)
        payload = response.get("Payload")
        inner = json.loads(payload.read().decode("utf-8")) if payload else {}
        if inner.get("statusCode") != 200:
            logger.warning(f"Abort of zip download run {execution_id} answered {inner.get('statusCode')}")
            return False
        return True
    except Exception as e:
        logger.warning(f"Abort of zip download run {execution_id} failed (non-critical): {e}")
        return False


def _job_prefix(row):
    return zd.request_prefix(row["databaseId"], row["assetId"], row["userId"], row["requestId"])


def _discard_unlaunched_job(row):
    """Remove a job whose launch was refused: its working objects, then its row (only while it is
    still QUEUED with no run recorded, so nothing another writer recorded is removed)."""
    zd.delete_working_objects(s3, aux_bucket_name, row, logger)
    try:
        zip_table.delete_item(
            Key=zd.row_key(row["userId"], row["requestId"]),
            ConditionExpression=("attribute_exists(requestId) AND #status = :queued AND "
                                 "attribute_not_exists(workflowExecutionId)"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":queued": zd.STATUS_QUEUED})
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not remove refused zip download {row.get('requestId')}: {e}")


def _seconds_since(stamp):
    """Seconds since an ISO ``%Y-%m-%dT%H:%M:%SZ`` stamp, or None when it does not parse."""
    try:
        parsed = datetime.strptime(stamp or "", "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return (zd.utc_now() - parsed.replace(tzinfo=timezone.utc)).total_seconds()


def _main_row(execution_id):
    """The zipArchive run's main row in the executions table ({} when missing)."""
    response = executions_table.get_item(Key={
        "workflowExecutionId": execution_id,
        # The main row's sort key (common.workflows.executionRecords.workflow_composite_key).
        "workflowDatabaseId:workflowId": f"{ARCHIVE_WORKFLOW_DATABASE_ID}:{ZIP_ARCHIVE_WORKFLOW_ID}"})
    return response.get("Item") or {}


def _claim_run_check(row):
    """Claim this interval's run check for a job (conditional write of ``runCheckedAt``), so readers
    of the same job check its run at most once per RUN_CHECK_INTERVAL_SECONDS. True when claimed.
    Best-effort: a failed write is logged and the check skipped."""
    now = zd.utc_now()
    try:
        zip_table.update_item(
            Key=zd.row_key(row["userId"], row["requestId"]),
            UpdateExpression="SET runCheckedAt = :now",
            ConditionExpression=("attribute_exists(requestId) AND #status IN (:queued, :running) "
                                 "AND workflowExecutionId = :eid AND "
                                 "(attribute_not_exists(runCheckedAt) OR runCheckedAt < :cutoff)"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":now": zd.iso(now), ":queued": zd.STATUS_QUEUED, ":running": zd.STATUS_RUNNING,
                ":eid": row.get("workflowExecutionId") or "",
                ":cutoff": zd.iso(now - timedelta(seconds=RUN_CHECK_INTERVAL_SECONDS))})
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not claim the run check of zip download {row.get('requestId')}: {e}")
        return False


def _run_check_due(row, budget):
    """Whether this read checks the job's run: the row has been idle RUN_CHECK_IDLE_SECONDS (the
    container writes progress every few seconds while it works), the call's budget allows another
    check, and this reader claimed the job's check for the interval."""
    idle = _seconds_since(row.get("updatedAt") or row.get("startedAt") or row.get("createdAt"))
    if idle is None or idle < RUN_CHECK_IDLE_SECONDS:
        return False
    if budget is not None and budget[0] <= 0:
        return False
    if not _claim_run_check(row):
        return False
    if budget is not None:
        budget[0] -= 1
    return True


def _check_run_ended(execution_id):
    """Backstop for a lost Step Functions status change event of the job's run.

    The run's main row records an end outside VAMS (a stop in the Step Functions console, a timeout,
    the history quota) only from that event or from the execution service's details read, which
    checks Step Functions (_reconcile_main_status). The zip routes read the main row directly and the
    executions views hide system runs, so without this a lost event leaves the job active, holding a
    slot of the per-user cap, until it expires. The details read, made as SYSTEM_USER through the
    same cross-call as the abort, writes the end under the shared terminal guard and settles the
    run's locks and pipeline rows, exactly as when someone opens the run; the caller then re-reads
    the main row and finalizes the job from it (finalize_ended_run). The read goes to the execution
    details function, the one that serves the details route. Best-effort: False when the read did
    not answer 200."""
    if not execution_id or not EXECUTION_DETAILS_FUNCTION:
        return False
    invoke_event = {
        "requestContext": {"http": {"method": "GET",
                                    "path": f"/workflows/executions/{execution_id}/details"}},
        "pathParameters": {"executionId": execution_id},
        "queryStringParameters": {},
        "lambdaCrossCall": {"userName": sp.SYSTEM_PIPELINE_USER_NAME},
    }
    try:
        response = _invoke_request_response(EXECUTION_DETAILS_FUNCTION, invoke_event)
        payload = response.get("Payload")
        inner = json.loads(payload.read().decode("utf-8")) if payload else {}
        if inner.get("statusCode") != 200:
            logger.warning(f"Run check of zip download run {execution_id} answered "
                           f"{inner.get('statusCode')}")
            return False
        return True
    except Exception as e:
        logger.warning(f"Run check of zip download run {execution_id} failed (non-critical): {e}")
        return False


def _reconcile(row, run_check_budget=None):
    """Finalize a non-terminal row whose run already ended (or never started). Returns the row as it
    reads after any write.

    This is the only finalizer of a job besides the container and the user's cancel/delete: the run
    sends the job nothing when it ends. From the run's status on its main execution row (by the stored
    workflowExecutionId) finalize_ended_run first records the stop and aborts the job's open uploads,
    starts the delayed sweep, then decides: the job's own landed archive wins (SUCCEEDED); a recorded
    user cancel wins next (CANCELLED); otherwise a run that SUCCEEDED without the archive, was ABORTED
    (from the workflow executions views), FAILED or TIMED_OUT ends FAILED with its documented message,
    and the job's working objects are removed.

    ``run_check_budget`` is a one-element list counting the run checks (_check_run_ended) this call
    may still make; None allows the one check a single-job route needs."""
    if row.get("status") not in zd.ACTIVE_STATUSES:
        return row
    execution_id = row.get("workflowExecutionId")
    if not execution_id:
        age = _seconds_since(row.get("createdAt")) or 0
        if age > zd.LAUNCH_GRACE_SECONDS:
            if zd.finalize_row(zip_table, row["userId"], row["requestId"], zd.STATUS_FAILED,
                               error_message=zd.MSG_LAUNCH_FAILED, unless_cancel_requested=True):
                zd.delete_working_objects(s3, aux_bucket_name, row, logger)
                _record_reconcile(row, zd.STATUS_FAILED)
                row = dict(row, status=zd.STATUS_FAILED, errorMessage=zd.MSG_LAUNCH_FAILED)
        return row
    main = _main_row(execution_id)
    if main.get("executionStatus", "") not in zd.RUN_TERMINAL_STATUSES \
            and _run_check_due(row, run_check_budget) and _check_run_ended(execution_id):
        main = _main_row(execution_id)
    # Aborts the job's open uploads before deciding, so a landed archive wins (finalize_ended_run).
    status, changed = zd.finalize_ended_run(zip_table, s3, aux_bucket_name, row,
                                            main.get("executionStatus", ""),
                                            main.get("executionError", "") or "", logger)
    if not status:
        return row
    if changed:
        _record_reconcile(row, status)
    fresh = zip_table.get_item(Key=zd.row_key(row["userId"], row["requestId"]),
                               ConsistentRead=True).get("Item")
    return fresh or row


def _record_reconcile(row, status):
    """Record a job this request finalized (zipDownloadReconcile, a secondary action): a read, list
    or create of any user that found the job's run ended. Written for the request's own event, and
    only when the finalize write took effect, so a job is recorded as finalized once."""
    ctx = current_audit_context()
    if ctx is None:
        return
    log_action(ctx.event, "zipDownloadReconcile", database_id=row.get("databaseId"),
               asset_id=row.get("assetId"), entity_id=row.get("requestId"),
               changes={"status": status}, previous={"status": row.get("status")},
               executionId=row.get("workflowExecutionId"),
               details={"requestedBy": row.get("userId", "")})


def _owned_row(database_id, asset_id, request_id):
    """The caller's own, unexpired job under this asset path, or None.

    A miss answers the same 404 whatever the reason (no such job, another user's, another asset's
    path, expired), so nothing about other users' jobs leaks. The lookup is keyed by the caller, so
    another user's job is never read here; the request outcome records the 404 as failed, notFound."""
    row = zip_table.get_item(Key=zd.row_key(_caller_id(), request_id), ConsistentRead=True).get("Item")
    if (not row or row.get("databaseId") != database_id or row.get("assetId") != asset_id
            or zd.is_expired(row)):
        return None
    return row


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

def _active_job_count(user_id) -> int:
    rows = query_all_items(
        zip_table,
        KeyConditionExpression=Key("userId").eq(user_id),
        FilterExpression=Attr("status").is_in(list(zd.ACTIVE_STATUSES)),
        ProjectionExpression="requestId, expiresAt, #s",
        ExpressionAttributeNames={"#s": "status"},
    )
    return sum(1 for r in rows if not zd.is_expired(r))


def _cap_reached(user_id) -> bool:
    """Whether the caller holds MAX_ACTIVE_PER_USER active jobs. At the cap, each active job is first
    reconciled like a list does (same run-check budget), so a job whose run ended without the job
    recording it yet (no read since, or the run's status change event was lost) frees its slot here
    rather than only when the caller next lists or opens it."""
    if _active_job_count(user_id) < MAX_ACTIVE_PER_USER:
        return False
    rows = query_all_items(
        zip_table,
        KeyConditionExpression=Key("userId").eq(user_id),
        FilterExpression=Attr("status").is_in(list(zd.ACTIVE_STATUSES)),
    )
    budget, active, reconciled = [RUN_CHECKS_PER_CALL], 0, 0
    for row in rows:
        if zd.is_expired(row):
            continue
        if reconciled < RECONCILE_MAX_PER_CALL:
            reconciled += 1
            row = _reconcile(row, budget)
        if row.get("status") in zd.ACTIVE_STATUSES:
            active += 1
    return active >= MAX_ACTIVE_PER_USER


# ---------------------------------------------------------------------------
# The Jobs framework's job row (common/zipJobKind.py)
# ---------------------------------------------------------------------------
#
# The zip table stays the source of truth of every zip download, and the shipped routes keep
# reading it. A job created on a shipped route also gets a job row so /jobs shows the same job; the
# row follows the zip row through _sync_job. Both writes are best effort: a failure is logged, never
# answered. A mirror write that failed is made good by _sync_job once the zip download ends (it writes
# the missing job row from the zip row); until then the job is on the shipped routes only.

def _mirror_job(row, job_id, request):
    try:
        params = json.loads(request.json(exclude_none=True))
        params.update(databaseId=row["databaseId"], assetId=row["assetId"])
        zjk.mirror_job_row(_jobs_store(), row, job_id, params)
    except Exception as e:
        logger.exception(f"Could not write the job row of zip download {row.get('requestId')}: {e}")


def _sync_job(row):
    """Move the job row of an ended zip download to the row's outcome, once: ``jobSyncedAt`` on the
    zip row marks it done. A row without ``jobId`` (created before the Jobs framework) has none."""
    if (not row or not row.get("jobId") or row.get("jobSyncedAt")
            or row.get("status") not in zd.TERMINAL_STATUSES):
        return
    try:
        store = _jobs_store()
        if zjk.sync_job_row(store, row) == zjk.SYNC_MISSING:
            # The mirror write at create failed: write the job row now, from the zip row (D-M2).
            zjk.mirror_ended_job_row(store, row)
        # Marked only once the job row matches, so a failed write is tried again on the next read.
        zip_table.update_item(
            Key=zd.row_key(row["userId"], row["requestId"]),
            UpdateExpression="SET jobSyncedAt = :now",
            ConditionExpression="attribute_exists(requestId) AND attribute_not_exists(jobSyncedAt)",
            ExpressionAttributeValues={":now": zd.iso(zd.utc_now())})
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"Could not sync the job row of zip download {row.get('requestId')}: {e}")
    except Exception as e:
        logger.warning(f"Could not sync the job row of zip download {row.get('requestId')}: {e}")


class _CreateFailure(Exception):
    """A create that ended with an HTTP answer of its own: the per-user cap (429), a launch the execute
    handler refused (400) or could not take now (503), or a launch that failed (500, ``internal``).
    ``message`` is the generic text the route answers with."""

    def __init__(self, status_code, message, internal=False):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.internal = internal


def create_job(event, database_id, asset_id):
    try:
        request = parse(_json_body(event), model=CreateZipDownloadRequestModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    asset = _get_asset(database_id, asset_id)
    if not _can_read_asset(asset):
        return _asset_not_found(event, "zipDownloadCreate", database_id, asset_id, asset)
    user_id = _caller_id()
    job_id = new_job_id()
    try:
        row, files, total, complete, execution_id = _create_zip_job(
            user_id, database_id, asset_id, asset, request, job_id)
    except QuarantineBlockedResponse as refusal:
        return quarantine_refusal(refusal, event)
    except BucketNotConnectedError as e:
        return bucket_not_connected_error(e, event)
    except VAMSGeneralErrorResponse as e:
        # The request outcome records the refusal as failed, with the status's generic reason.
        return general_error(status_code=getattr(e, "status_code", 400),
                             body={"message": _refusal_message(e)}, event=event)
    except _CreateFailure as failure:
        # The request outcome records the answer as failed; a launch refusal's own text stays in the log.
        if failure.internal:
            return internal_error(body={"message": failure.message}, event=event)
        return general_error(status_code=failure.status_code, body={"message": failure.message},
                             event=event)
    # The job row of the Jobs framework (common/zipJobKind.py): the same job on /jobs. Best effort:
    # this route reads the zip row, so a failed write only leaves the job off /jobs.
    _mirror_job(row, job_id, request)
    request_id = row["requestId"]
    # AUDIT LOG: the job this user created; its run executes as SYSTEM_USER, so this record is what
    # names the requester. The selection itself is summarized (it can hold thousands of entries).
    created = {key: row[key] for key in ("status", "archiveFormat", "compression", "archiveFileName",
                                         "selectionSummary", "assetVersionId") if row.get(key)}
    log_action(event, "zipDownloadCreate", database_id=database_id, asset_id=asset_id,
               entity_id=request_id, file_count=files, bytes=total, changes=created,
               executionId=execution_id, details={"resolutionComplete": complete})
    return success(body=zd.to_job_item(row))


def _create_zip_job(user_id, database_id, asset_id, asset, request, job_id):
    """Resolve and check the selection, write the manifest and the job's row, and launch the
    zipArchive run. The caller has already decided that ``user_id`` may read ``asset`` (the route's
    Tier 2 check, or the jobs service's ``authorize``). ``job_id`` is the id of the job's row in the
    jobs table, stored on the zip row. Returns ``(row, files, bytes, complete, execution_id)``.

    Raises the refusals of the selection (``VAMSGeneralErrorResponse`` and its subclasses) and
    ``_CreateFailure`` for the answers that carry a status of their own."""
    # A quarantined asset is refused as on every download route (a no-op while the block is off).
    asset_location = require_distributable_asset(asset, check_quarantine=check_quarantine_block,
                                                 database_id=database_id, asset_id=asset_id)
    bucket = _bucket_details(asset.get("bucketId"))["bucketName"]
    base_key = asset_location.get("Key")
    if not is_folder_location(base_key):
        # A single-file asset: the archive job derives every member's path from a folder location
        raise ZipRefusal("A single-file asset cannot be downloaded as a zip. "
                         "Download its files directly instead.")
    if _cap_reached(user_id):
        raise _CreateFailure(429, zd.MSG_CAP_REACHED)
    # The files of an asset nested in this asset's location are that asset's
    nested = nested_locations_of_asset(asset_table, buckets_table, asset, bucket, base_key,
                                       asset_table_name=asset_table_name)
    pinned, asset_version_id = [], None
    if request.assetVersionId or request.assetVersionIdAlias:
        asset_version_id, pinned = _resolve_pinned(database_id, asset_id, bucket, base_key, request, nested)
        entries, files, total, complete = [], len(pinned), sum(p["size"] for p in pinned), True
    else:
        entries, files, total, complete = _resolve_current(bucket, base_key, request, nested)

    now = zd.utc_now()
    request_id = zd.new_request_id()
    archive_file_name = zd.sanitize_archive_file_name(request.archiveFileName, request.archiveFormat,
                                                      asset.get("assetName", asset_id), now)
    row = {
        "userId": user_id,
        "requestId": request_id,
        "jobId": job_id,
        "userAssetKey": zd.user_asset_key(user_id, database_id, asset_id),
        "assetKey": zd.asset_key(database_id, asset_id),
        "databaseId": database_id,
        "assetId": asset_id,
        "assetName": asset.get("assetName", ""),
        "status": zd.STATUS_QUEUED,
        "archiveFormat": request.archiveFormat,
        "compression": request.compression if request.archiveFormat == "zip" else "store",
        "archiveFileName": archive_file_name,
        "archiveKey": zd.archive_key(database_id, asset_id, user_id, request_id, archive_file_name),
        "manifestKey": zd.manifest_key(database_id, asset_id, user_id, request_id),
        "selectionSummary": {
            "files": sum(1 for e in request.selection if e.type == "file"),
            "folders": sum(1 for e in request.selection if e.type == "folder"),
            "wholeAsset": any(e.type == "asset" for e in request.selection),
        },
        "selectionPreview": [
            {k: v for k, v in {"type": e.type, "relativePath": e.relativePath,
                               "versionId": e.versionId}.items() if v}
            for e in request.selection[:zd.SELECTION_PREVIEW_ENTRIES]],
        "filesTotal": files if complete else 0,
        "bytesTotal": total if complete else 0,
        "filesDone": 0,
        "bytesDone": 0,
        "createdAt": zd.iso(now),
        "updatedAt": zd.iso(now),
        "expiresAt": zd.expires_at_epoch(now, RETENTION_DAYS),
    }
    if asset_version_id:
        row["assetVersionId"] = asset_version_id
    manifest = {
        "schemaVersion": zd.MANIFEST_SCHEMA_VERSION,
        "mode": "zipDownload",
        "requestId": request_id,
        "userId": user_id,
        "databaseId": database_id,
        "assetId": asset_id,
        "assetBucket": bucket,
        "assetBaseKey": base_key,
        "archiveBucket": aux_bucket_name,
        "archiveKey": row["archiveKey"],
        "resolvedManifestKey": zd.resolved_manifest_key(database_id, asset_id, user_id, request_id),
        "archiveFormat": row["archiveFormat"],
        "compression": row["compression"],
        "archiveFileName": archive_file_name,
        "entries": [{k: v for k, v in e.items() if v is not None} for e in entries],
        "pinnedFiles": pinned,
        # Locations of other assets nested in this asset's: the archive job leaves their keys out
        "excludeLocations": sorted(nested.locations),
        "estimatedTotalBytes": total,
        "limits": {"maxFiles": MAX_FILES_PER_REQUEST, "maxTotalBytes": MAX_TOTAL_BYTES_PER_REQUEST},
        "blockedExtensions": sorted(UNALLOWED_FILE_EXTENSION_LIST),
        "blockedContentTypes": sorted(UNALLOWED_MIME_LIST),
        zd.INCLUDE_PREVIEW_FILES_KEY: zd.ZIP_DOWNLOAD_INCLUDE_PREVIEW_FILES,
    }
    s3.put_object(Bucket=aux_bucket_name, Key=row["manifestKey"],
                  Body=json.dumps(manifest).encode("utf-8"), ContentType="application/json")
    zip_table.put_item(Item=row, ConditionExpression="attribute_not_exists(requestId)")
    try:
        execution_id = _launch_retrying_once(row, entries, pinned)
    except (ZipLaunchRefused, ZipLaunchRetryable) as refused:
        # The execute handler answered with a refusal it only gives before a run starts, so no run
        # exists: the job is removed (row and working objects) instead of being left FAILED. A
        # refusal of the selection answers 400; a transient one that failed its retry answers 503.
        # The refusal itself goes to this log only (D10): it names workflow configuration.
        retryable = isinstance(refused, ZipLaunchRetryable)
        logger.warning(f"Zip download {request_id} refused at launch: {refused}")
        _discard_unlaunched_job(row)
        # The request outcome records the 400 or 503 as failed; the refusal text stays in this log.
        if retryable:
            raise _CreateFailure(503, zd.MSG_LAUNCH_BUSY)
        raise _CreateFailure(400, zd.MSG_LAUNCH_REFUSED)
    except Exception as e:
        # The launch may or may not have started a run (a read timeout, a 5xx, or a 4xx the execute
        # handler also gives after the start), so the row stays, FAILED with a generic reason: it
        # keeps the job visible to the user and, if a run did start, the container's writes lose
        # against the terminal row and it stops. A throttle answers 503 so the caller tries again.
        logger.exception(f"Zip download {request_id} could not be launched: {e}")
        if zd.finalize_row(zip_table, user_id, request_id, zd.STATUS_FAILED,
                           error_message=zd.MSG_LAUNCH_FAILED):
            zd.delete_working_objects(s3, aux_bucket_name, row, logger)
        if isinstance(e, ZipLaunchMayHaveStarted) and e.retryable:
            raise _CreateFailure(503, zd.MSG_LAUNCH_BUSY)
        raise _CreateFailure(500, zd.MSG_LAUNCH_FAILED, internal=True)
    started = zd.iso(zd.utc_now())
    try:
        zip_table.update_item(
            Key=zd.row_key(user_id, request_id),
            UpdateExpression="SET workflowExecutionId = :eid, startedAt = :s, updatedAt = :s",
            ConditionExpression="attribute_exists(requestId)",
            ExpressionAttributeValues={":eid": execution_id, ":s": started})
        row.update(workflowExecutionId=execution_id, startedAt=started)
    except ClientError as e:
        logger.exception(f"Could not record the run of zip download {request_id}: {e}")
    return row, files, total, complete, execution_id


def list_jobs(event, database_id=None, asset_id=None):
    query_params = event.get("queryStringParameters") or {}
    try:
        query = parse(query_params, model=ListZipDownloadsQueryModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    user_id = _caller_id()
    kwargs = {"ScanIndexForward": False, "Limit": min(query.maxItems, query.pageSize)}
    if database_id is not None:
        partition = zd.user_asset_key(user_id, database_id, asset_id)
        kwargs.update(IndexName=USER_ASSET_INDEX, KeyConditionExpression=Key("userAssetKey").eq(partition))
        token_keys, expected = ("userAssetKey", "requestId", "userId"), {"userAssetKey": partition,
                                                                        "userId": user_id}
    else:
        kwargs.update(KeyConditionExpression=Key("userId").eq(user_id))
        token_keys, expected = ("userId", "requestId"), {"userId": user_id}
    if query.startingToken:
        kwargs["ExclusiveStartKey"] = _decode_token(query.startingToken, expected, token_keys)
    response = zip_table.query(**kwargs)
    asset_decisions, quarantine_by_asset, items, reconciled = {}, {}, [], 0
    run_check_budget = [RUN_CHECKS_PER_CALL]
    for row in response.get("Items", []) or []:
        if zd.is_expired(row):
            continue
        marker = (row.get("databaseId"), row.get("assetId"))
        if marker not in asset_decisions:
            asset_decisions[marker] = _can_read_asset(_get_asset(*marker))
        if not asset_decisions[marker]:
            continue
        if row.get("status") in zd.ACTIVE_STATUSES and reconciled < RECONCILE_MAX_PER_CALL:
            reconciled += 1
            row = _reconcile(row, run_check_budget)
        _sync_job(row)
        can_download, can_remove = _row_flags(row, True, True, quarantine_by_asset)
        items.append(zd.to_own_job_item(row, can_download=can_download, can_remove=can_remove))
    result = {"Items": items}
    if "LastEvaluatedKey" in response:
        result["NextToken"] = _encode_token(response["LastEvaluatedKey"])
    log_action(event, "zipDownloadList", database_id=database_id, asset_id=asset_id,
               item_count=len(items), request_parameters=_list_parameters(query))
    return success(body=result)


def _list_parameters(query) -> dict:
    """What a list asked for: the page bounds, and whether it continued a walk (the token itself is
    an opaque copy of a table key, so it is not recorded)."""
    asked = {"maxItems": query.maxItems, "pageSize": query.pageSize}
    if query.startingToken:
        asked["continued"] = True
    return asked


def _quarantine_refuses_download(database_id, asset_id) -> bool:
    """Whether the quarantine block would refuse a download of this asset right now: the check the
    create and URL routes run (`check_quarantine_block`, a no-op while the block is off), asked once
    per list call for the one asset. Advisory like every row flag, so a read that fails is logged and
    answers False: the URL route decides again and refuses a quarantined asset itself (#1125 D36)."""
    try:
        check_quarantine_block(database_id, asset_id)
    except QuarantineBlockedResponse:
        return True
    except Exception as e:
        logger.warning(f"Quarantine state of {database_id}:{asset_id} unreadable for the list flags: {e}")
    return False


def _row_flags(row, is_own, may_download_asset, quarantine_by_asset):
    """The API's advisory decisions for one row and the caller, the one definition every list uses
    (#1125 D36, D37): ``(can_download, can_remove)``.

    canDownload: the job is SUCCEEDED, the URL route is allowed for the caller, the caller may download
    another user's archive from the asset (own jobs need only the URL route, as the URL route itself
    does), and the asset is not blocked by quarantine (the URL route refuses it, D35). canRemove: the
    caller's own job and the delete route is allowed (cancel and delete stay with the requester).
    Expired rows never reach here (the lists skip them). The quarantine state is read once per distinct
    asset per call, into ``quarantine_by_asset``, and only for a row that could otherwise be
    downloaded, never per row. The caller has passed Tier 2 on the asset before this runs."""
    database_id, asset_id = row.get("databaseId", ""), row.get("assetId", "")
    request_id = row.get("requestId", "")
    can_download = False
    if row.get("status") == zd.STATUS_SUCCEEDED and (is_own or may_download_asset) and _route_allowed(
            "POST", _concrete_path(API_ZIP_DOWNLOADS_ASSET_REQUEST_URL.path, database_id, asset_id,
                                   request_id)):
        marker = (database_id, asset_id)
        if marker not in quarantine_by_asset:
            quarantine_by_asset[marker] = _quarantine_refuses_download(database_id, asset_id)
        can_download = not quarantine_by_asset[marker]
    can_remove = bool(is_own and _route_allowed(
        "DELETE", _concrete_path(API_ZIP_DOWNLOADS_ASSET_REQUEST.path, database_id, asset_id,
                                 request_id)))
    return can_download, can_remove


def list_all_users_jobs(event, database_id, asset_id):
    """Every user's unexpired jobs for one asset, newest first, one page (the asset index).

    Tier 1 on this route has passed (handle_api_request). The asset must exist and be readable by the
    caller (Tier 2 GET); otherwise the answer is the same 404 as for a missing asset, audited. Rows
    created before the asset index (no assetKey) are not listed here; their requester still sees them
    in the per-user lists."""
    query_params = event.get("queryStringParameters") or {}
    try:
        query = parse(query_params, model=ListZipDownloadsQueryModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    asset = _get_asset(database_id, asset_id)
    if not _can_read_asset(asset):
        return _asset_not_found(event, "zipDownloadListAllUsers", database_id, asset_id, asset)
    partition = zd.asset_key(database_id, asset_id)
    kwargs = {"IndexName": ASSET_INDEX, "KeyConditionExpression": Key("assetKey").eq(partition),
              "ScanIndexForward": False, "Limit": min(query.maxItems, query.pageSize)}
    if query.startingToken:
        decoded = _decode_token(query.startingToken, {"assetKey": partition},
                                ("assetKey", "requestId", "userId"))
        kwargs["ExclusiveStartKey"] = decoded
    response = zip_table.query(**kwargs)
    caller = _caller_id()
    may_download_asset = _may_download_from_asset(database_id, asset_id)
    quarantine_by_asset = {}
    items, reconciled = [], 0
    run_check_budget = [RUN_CHECKS_PER_CALL]
    for row in response.get("Items", []) or []:
        if zd.is_expired(row) or row.get("databaseId") != database_id or row.get("assetId") != asset_id:
            continue
        if row.get("status") in zd.ACTIVE_STATUSES and reconciled < RECONCILE_MAX_PER_CALL:
            reconciled += 1
            row = _reconcile(row, run_check_budget)
        is_own = row.get("userId") == caller
        can_download, can_remove = _row_flags(row, is_own, may_download_asset, quarantine_by_asset)
        items.append(zd.to_shared_job_item(row, is_own=is_own, can_download=can_download,
                                           can_remove=can_remove))
    result = {"Items": items}
    if "LastEvaluatedKey" in response:
        result["NextToken"] = _encode_token(response["LastEvaluatedKey"])
    log_action(event, "zipDownloadListAllUsers", database_id=database_id, asset_id=asset_id,
               item_count=len(items), request_parameters=_list_parameters(query))
    return success(body=result)


def _shared_row(database_id, asset_id, request_id):
    """Another user's unexpired job under this asset (the asset index, one bounded query), or None.
    A miss answers 404 like _owned_row's, recorded by the request outcome."""
    response = zip_table.query(
        IndexName=ASSET_INDEX,
        KeyConditionExpression=(Key("assetKey").eq(zd.asset_key(database_id, asset_id))
                                & Key("requestId").eq(request_id)),
        Limit=1)
    items = response.get("Items") or []
    row = items[0] if items else None
    if (not row or row.get("databaseId") != database_id or row.get("assetId") != asset_id
            or zd.is_expired(row)):
        return None
    # The index projects every attribute but is eventually consistent: read the row itself.
    fresh = zip_table.get_item(Key=zd.row_key(row["userId"], request_id),
                               ConsistentRead=True).get("Item")
    if not fresh or zd.is_expired(fresh):
        return None
    return fresh


def _read_resolved_members(row):
    """The archive's members as the container recorded them (resolved-manifest.jsonl), or None."""
    key = row.get("resolvedManifestKey") or zd.resolved_manifest_key(
        row["databaseId"], row["assetId"], row["userId"], row["requestId"])
    try:
        body = s3.get_object(Bucket=aux_bucket_name, Key=key)["Body"].read().decode("utf-8")
    except ClientError as e:
        logger.warning(f"Resolved manifest of zip download {row.get('requestId')} unreadable: {e}")
        return None
    members = []
    for line in body.splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return None
        rel = entry.get("relativePath") if isinstance(entry, dict) else None
        if not isinstance(rel, str) or not rel:
            return None
        members.append(rel)
    return members


def _current_member_ok(bucket, key):
    """Whether a member's current object is still downloadable: present (no delete marker), not
    archived (vams-status or an archive storage class), and not a blocked type."""
    try:
        head = _head(bucket, key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound", "403"):
            return False
        raise
    if is_file_archived(head):
        return False
    return bool(validateUnallowedFileExtensionAndContentType(key, head.get("ContentType", "")))


def _member_run_ok(bucket, members, deadline) -> bool:
    """Whether every member in one run of sorted member keys is still downloadable, from a listing of
    current objects (ListObjectsV2 without a delimiter, so old versions are not read) under the run's
    longest common prefix. Python orders keys by code point, which is the UTF-8 byte order S3 lists in.

    The listing starts just below the run's first member (StartAfter = the key without its last
    character). At a page boundary, when the page ended before the next unconfirmed member, it restarts
    just below that member instead of continuing, so a run of unselected files between members costs at
    most one page. Each member must be listed (an archived or deleted file's current version is a delete
    marker, which is not), not in an archive storage class and not a blocked type; a listed key that
    sorts past an unconfirmed member means that member is missing. Raises MemberCheckIncomplete when the
    deadline passes between pages."""
    position = 0  # the next member still to confirm
    kwargs = {"Bucket": bucket, "Prefix": os.path.commonprefix([members[0], members[-1]]), "MaxKeys": 1000,
              "StartAfter": members[0][:-1]}
    while True:
        if time.monotonic() > deadline:
            raise MemberCheckIncomplete()
        response = s3.list_objects_v2(**kwargs)
        contents = response.get("Contents", []) or []
        for obj in contents:
            key = obj.get("Key", "")
            if key < members[position]:
                continue
            if key > members[position]:
                return False
            if obj.get("StorageClass") in ARCHIVED_STORAGE_CLASSES:
                return False
            if not validateUnallowedFileExtensionAndContentType(key, ""):
                return False
            position += 1
            if position == len(members):
                return True
        if not response.get("IsTruncated"):
            return False
        below_next = members[position][:-1]
        if contents and contents[-1].get("Key", "") < below_next:
            kwargs.pop("ContinuationToken", None)
            kwargs["StartAfter"] = below_next
        else:
            kwargs.pop("StartAfter", None)
            kwargs["ContinuationToken"] = response.get("NextContinuationToken", "")


def _all_true_within(check, items, deadline) -> bool:
    """``check`` over ``items`` on the head-check pool: True when every call answers True, False at
    the first False. Raises MemberCheckIncomplete when the deadline passes first; calls not started
    are cancelled and the ones running are not waited for."""
    pool = ThreadPoolExecutor(max_workers=max(1, HEAD_CHECK_WORKERS))
    try:
        futures = [pool.submit(check, item) for item in items]
        try:
            for future in as_completed(futures, timeout=max(0.0, deadline - time.monotonic())):
                if not future.result():
                    return False
        except FuturesTimeoutError:
            raise MemberCheckIncomplete() from None
        return True
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _recheck_members(asset, row) -> bool:
    """Download eligibility of a finished archive at request time, the requester's own or another
    user's: every member file must still be present, not archived and not a blocked type in the asset,
    as a file download applies them. False when a member fails, or when the archive's member record
    or the asset's location cannot be read. Raises MemberCheckIncomplete when the time bound runs out
    before every member is confirmed.

    Up to SHARED_RECHECK_HEAD_MAX_FILES members are head-checked (which also reads ``vams-status``
    and the content type). A larger archive is checked from listings of its sorted member keys in runs
    of SHARED_RECHECK_LIST_RUN (_member_run_ok), which confirm presence, storage class and file
    extension: about one call per run whatever the folders or versions."""
    members = _read_resolved_members(row)
    if not members:
        return False
    try:
        location = require_distributable_asset(asset)
        bucket = _bucket_details(asset.get("bucketId"))["bucketName"]
    except BucketNotConnectedError:
        # The caller answers the 409 of a disconnected bucket registration, not "a file is unavailable"
        raise
    except VAMSGeneralErrorResponse:
        return False
    base_key = location.get("Key")
    try:
        keys = [resolve_asset_file_key(base_key, rel if rel.startswith("/") else "/" + rel)
                for rel in members]
    except VAMSGeneralErrorResponse:
        return False
    deadline = time.monotonic() + SHARED_RECHECK_MAX_SECONDS
    if len(keys) <= SHARED_RECHECK_HEAD_MAX_FILES:
        return _all_true_within(lambda key: _current_member_ok(bucket, key), keys, deadline)
    ordered = sorted(set(keys))
    # A run skips the unselected files that sort between its members a page at a time (_member_run_ok),
    # so a gap costs at most one page per gap, not one per 1,000 files in it.
    runs = [ordered[i:i + SHARED_RECHECK_LIST_RUN] for i in range(0, len(ordered), SHARED_RECHECK_LIST_RUN)]
    return _all_true_within(lambda run: _member_run_ok(bucket, run, deadline), runs, deadline)


def get_job(event, database_id, asset_id, request_id):
    row = _owned_row(database_id, asset_id, request_id)
    if not row:
        return _not_found(event)
    if not _can_read_asset(_get_asset(database_id, asset_id)):
        return _denied(event, "zipDownloadGet", database_id, asset_id, request_id)
    row = _reconcile(row)
    _sync_job(row)
    item = zd.to_job_item(row)
    log_action(event, "zipDownloadGet", database_id=database_id, asset_id=asset_id, entity_id=request_id)
    return success(body=item)


def job_url(event, database_id, asset_id, request_id):
    """A short-lived download URL for a finished archive: the caller's own job, or (shared view)
    another user's job on this asset when the caller may download from the asset."""
    caller = _caller_id()
    own = zip_table.get_item(Key=zd.row_key(caller, request_id), ConsistentRead=True).get("Item")
    shared = not (own and own.get("databaseId") == database_id and own.get("assetId") == asset_id
                  and not zd.is_expired(own))
    row = _shared_row(database_id, asset_id, request_id) if shared else own
    if not row:
        return _not_found(event)
    # A download of another user's archive names both users.
    users = {"shared": True, "requestedBy": row.get("userId", ""), "downloadedBy": caller} if shared else None
    asset = _get_asset(database_id, asset_id)
    if not _can_read_asset(asset) or (shared and not _may_download_from_asset(database_id, asset_id)):
        # AUDIT LOG: a download URL refused (the caller may not read, or download from, the asset).
        # The answer is the same 404 as a missing job.
        return _denied(event, "zipDownloadUrl", database_id, asset_id, request_id, details=users)
    try:
        # Checked again when signing: the asset may have been quarantined since the job was created.
        require_distributable_asset(asset, check_quarantine=check_quarantine_block,
                                    database_id=database_id, asset_id=asset_id)
    except QuarantineBlockedResponse as refusal:
        return quarantine_refusal(refusal, event)
    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": _refusal_message(e)}, event=event)
    row = _reconcile(row)
    if not shared:
        _sync_job(row)
    outcome, value = _sign_finished_archive(asset, row, PRESIGNED_URL_TIMEOUT_SECONDS)
    audit = {"database_id": database_id, "asset_id": asset_id, "entity_id": request_id, "details": users}
    if outcome == "notReady":
        return general_error(status_code=409, body={"message": zd.MSG_NOT_READY}, event=event)
    if outcome == "bucket":
        # AUDIT LOG: the asset's bucket registration is not connected; nothing is signed.
        log_action(event, "zipDownloadUrl", outcome="failed", reason="validation", **audit)
        return bucket_not_connected_error(value, event)
    if outcome == "incomplete":
        # AUDIT LOG: the members could not all be confirmed in time; the caller may try again.
        log_action(event, "zipDownloadUrl", outcome="failed", reason="internal", **audit)
        return general_error(status_code=503, body={"message": zd.MSG_ARCHIVE_CHECK_INCOMPLETE},
                             event=event)
    if outcome == "unavailable":
        # AUDIT LOG: the archive refused because a member is no longer downloadable.
        log_action(event, "zipDownloadUrl", outcome="failed", reason="validation", **audit)
        return general_error(status_code=400, body={"message": zd.MSG_ARCHIVE_FILE_UNAVAILABLE},
                             event=event)
    if outcome == "expired":
        return general_error(status_code=410, body={"message": zd.MSG_EXPIRED}, event=event)
    url, size, file_name = value
    # AUDIT LOG: a download URL was issued (the URL itself is never logged).
    log_action(event, "zipDownloadUrl", bytes=size, **audit)
    return success(body={"url": url, "expiresIn": PRESIGNED_URL_TIMEOUT_SECONDS,
                         "archiveFileName": file_name, "archiveSizeBytes": size})


def _sign_finished_archive(asset, row, expires_in):
    """The one signing path of a finished archive, for the download URL route and the Jobs framework's
    output link (``_job_output_url``). The caller has already decided the caller may download it and
    that the asset is distributable; ``row`` is reconciled. Returns ``(outcome, value)``: ``notReady``
    (the job is not SUCCEEDED), ``bucket`` (the BucketNotConnectedError), ``incomplete`` (the member
    recheck ran out of time), ``unavailable`` (a member is no longer downloadable), ``expired`` (the
    archive object is gone) or ``ok`` with ``(url, size, file_name)``."""
    if row.get("status") != zd.STATUS_SUCCEEDED:
        return "notReady", None
    try:
        members_ok = _recheck_members(asset, row)
    except BucketNotConnectedError as e:
        return "bucket", e
    except MemberCheckIncomplete:
        logger.warning(f"Zip download {row.get('requestId')}: member check did not finish within "
                       f"{SHARED_RECHECK_MAX_SECONDS} s; nothing signed")
        return "incomplete", None
    if not members_ok:
        return "unavailable", None
    exists, size = zd.archive_head(s3, aux_bucket_name, row.get("archiveKey", ""))
    if not exists:
        return "expired", None
    file_name = row.get("archiveFileName", "archive.zip")
    ascii_name = file_name.encode("ascii", "replace").decode("ascii").replace("?", "_").replace('"', "_")
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(file_name)}"
    url = s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": aux_bucket_name, "Key": row["archiveKey"],
                "ResponseContentDisposition": disposition},
        ExpiresIn=expires_in)
    return "ok", (url, size, file_name)


def _ended_answer(event, database_id, asset_id, request_id, status):
    """A cancel that found the job finished: the job is kept with its outcome (#1125 D22, D23)."""
    log_action(event, "zipDownloadCancel", database_id=database_id, asset_id=asset_id,
               entity_id=request_id, details={"result": "ended", "status": status})
    return success(body={"message": zd.MSG_ALREADY_FINISHED, "action": "ended", "status": status})


def delete_job(event, database_id, asset_id, request_id):
    try:
        query = parse(event.get("queryStringParameters") or {}, model=DeleteZipDownloadQueryModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    cancel_intent = query.intent == "cancel"
    row = _owned_row(database_id, asset_id, request_id)
    if not row:
        return _not_found(event)
    if not _can_read_asset(_get_asset(database_id, asset_id)):
        # The DELETE route's action, whatever the call would have done: a denied cancel recorded
        # under zipDownloadCancel would leave the route's own action unrecorded, so the request
        # outcome would add a failed zipDownloadDelete (#1125 D34). The intent is in details.
        cancel = cancel_intent or row.get("status") in zd.ACTIVE_STATUSES
        return _denied(event, "zipDownloadDelete", database_id, asset_id, request_id,
                       details={"intent": "cancel" if cancel else "delete"})
    prefix = _job_prefix(row)
    if cancel_intent and row.get("status") not in zd.ACTIVE_STATUSES:
        # The caller asked for a cancel (intent=cancel) and the job had already finished, for example
        # while a confirm dialog was open: a cancel never deletes, so the job keeps its outcome
        # (#1125 D23). A repeated cancel of a CANCELLED job answers cancelled.
        if row.get("status") == zd.STATUS_CANCELLED:
            log_action(event, "zipDownloadCancel", database_id=database_id, asset_id=asset_id,
                       entity_id=request_id, details={"result": "alreadyCancelled"})
            return success(body={"message": "Zip download cancelled", "action": "cancelled"})
        return _ended_answer(event, database_id, asset_id, request_id, row.get("status", ""))
    if row.get("status") in zd.ACTIVE_STATUSES:
        # A cancel. It records the cancel first and aborts the open uploads; an archive that already
        # landed wins (common/zipDownloads.cancel_job). It never deletes the job: a job that ended
        # before the cancel was recorded keeps its outcome and the caller is told so (#1125 D22);
        # only a DELETE of a job that has already finished deletes it.
        outcome = zd.cancel_job(zip_table, s3, aux_bucket_name, row, zd.CANCELLED_BY_USER, logger)
        if outcome == zd.CANCEL_CANCELLED:
            _sync_job(zip_table.get_item(Key=zd.row_key(row["userId"], request_id),
                                         ConsistentRead=True).get("Item"))
            _abort_execution(row.get("workflowExecutionId"))
            # An upload the container created since the first abort.
            zd.abort_open_uploads(s3, aux_bucket_name, prefix, logger)
            # cancel_job removed the working objects; again, for any the container wrote since.
            zd.delete_working_objects(s3, aux_bucket_name, row, logger)
            log_action(event, "zipDownloadCancel", database_id=database_id, asset_id=asset_id,
                       entity_id=request_id, changes={"status": zd.STATUS_CANCELLED},
                       previous={"status": row.get("status")},
                       executionId=row.get("workflowExecutionId"))
            return success(body={"message": "Zip download cancelled", "action": "cancelled"})
        fresh = zip_table.get_item(Key=zd.row_key(row["userId"], request_id),
                                   ConsistentRead=True).get("Item") or {}
        return _ended_answer(event, database_id, asset_id, request_id, fresh.get("status", ""))
    zd.abort_open_uploads(s3, aux_bucket_name, prefix, logger)
    # The row is removed below, so the delayed sweep carries its archive key and recorded upload ids
    # (a sweep the cancel already started keeps its own; ExecutionAlreadyExists counts as scheduled).
    if row.get("status") != zd.STATUS_SUCCEEDED:
        zd.schedule_delayed_sweep(row, logger)
    zd.delete_prefix(s3, aux_bucket_name, prefix)
    try:
        zip_table.delete_item(Key=zd.row_key(row["userId"], request_id),
                              ConditionExpression="attribute_exists(requestId)")
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
    log_action(event, "zipDownloadDelete", database_id=database_id, asset_id=asset_id,
               entity_id=request_id, previous={"status": row.get("status"),
                                               "archiveFileName": row.get("archiveFileName")})
    return success(body={"message": "Zip download deleted", "action": "deleted"})


# ---------------------------------------------------------------------------
# Job actions (a direct invoke from the jobs service; no API route reaches them)
# ---------------------------------------------------------------------------
#
# The Jobs framework's zip kind (common/zipJobKind.py) creates, reconciles and cancels a job through
# these three actions, so this function stays the one place that resolves a selection, launches the
# run, finalizes a job and stops one. The invoke is allowed to the jobs service's role alone (IAM);
# the caller's authorization (the /jobs route and GET on the asset) was decided there, so the
# actions take the owner from the event. The job row is written by the framework on each of these
# paths, never here (the framework's write is conditional on the state it read). Every answer is a dict with a ``result`` and never a
# ``statusCode``, so the request outcome records nothing for it.

def _job_refused(status, message):
    return {"result": "refused", "status": status, "message": message}


def _job_owner_row(event):
    """The owner's unexpired zip row the event names by request id, or (the job's launch answer was lost,
    D-H1) by the job id the row carries; None otherwise."""
    user_id, request_id = event.get("userId"), event.get("requestId")
    if not isinstance(user_id, str) or not user_id:
        return None
    if request_id is None and is_valid_job_id(event.get("jobId")):
        found = _zip_row_of_job(user_id, event["jobId"])
        request_id = found.get("requestId") if found else None
    if not zd.is_request_id(request_id):
        return None
    row = zip_table.get_item(Key=zd.row_key(user_id, request_id), ConsistentRead=True).get("Item")
    return None if not row or zd.is_expired(row) else row


def _zip_row_of_job(user_id, job_id):
    """The owner's zip row created for ``job_id``, or None. One query of the owner's partition (their
    jobs of the last 7 days), keys and status only."""
    rows = query_all_items(
        zip_table,
        KeyConditionExpression=Key("userId").eq(user_id),
        FilterExpression=Attr("jobId").eq(job_id),
        ProjectionExpression="requestId, jobId, expiresAt",
    )
    return next((r for r in rows if r.get("jobId") == job_id and not zd.is_expired(r)), None)


def _job_create(event):
    """Idempotent on the job id (the framework's idempotency token): a repeated create of a job this
    function already created answers that job's request id and starts nothing."""
    user_id, job_id = event.get("userId"), event.get("jobId")
    params = event.get("params")
    if (not isinstance(user_id, str) or not user_id or not is_valid_job_id(job_id)
            or not isinstance(params, dict)):
        return _job_refused(400, "Invalid request")
    existing = _zip_row_of_job(user_id, job_id)
    if existing:
        return {"result": "created", "requestId": existing["requestId"]}
    database_id, asset_id = params.get("databaseId"), params.get("assetId")
    message = _validate_path(database_id, asset_id)
    if message:
        return _job_refused(400, message)
    try:
        request = parse(params, model=CreateZipDownloadRequestModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return _job_refused(400, validation_error_message(v))
    asset = _get_asset(database_id, asset_id)
    if not asset:
        return _job_refused(404, ASSET_NOT_FOUND_MESSAGE)
    try:
        row, _files, _total, _complete, _execution_id = _create_zip_job(
            user_id, database_id, asset_id, asset, request, job_id)
    except QuarantineBlockedResponse as refusal:
        return _job_refused(refusal.status_code, str(refusal))
    except BucketNotConnectedError as e:
        return _job_refused(409, e.user_message)
    except VAMSGeneralErrorResponse as e:
        return _job_refused(getattr(e, "status_code", 400), _refusal_message(e))
    except _CreateFailure as failure:
        return _job_refused(failure.status_code, failure.message)
    return {"result": "created", "requestId": row["requestId"]}


def _job_reconcile(event):
    row = _job_owner_row(event)
    if not row:
        return {"found": False}
    # The job row is the framework's to write on these paths (its conditional write follows this
    # answer), so nothing is synced here: a write first would make the framework's own fail.
    return {"found": True, "requestId": row["requestId"], "row": zjk.row_summary(_reconcile(row))}


def _job_cancel(event):
    """The owner's cancel, as DELETE ?intent=cancel answers it: a cancel never deletes."""
    row = _job_owner_row(event)
    if not row:
        return {"result": "notFound"}
    if row.get("status") not in zd.ACTIVE_STATUSES:
        return {"result": "cancelled" if row.get("status") == zd.STATUS_CANCELLED else "ended"}
    outcome = zd.cancel_job(zip_table, s3, aux_bucket_name, row, zd.CANCELLED_BY_USER, logger)
    if outcome != zd.CANCEL_CANCELLED:
        return {"result": "ended"}
    _abort_execution(row.get("workflowExecutionId"))
    prefix = _job_prefix(row)
    zd.abort_open_uploads(s3, aux_bucket_name, prefix, logger)
    zd.delete_working_objects(s3, aux_bucket_name, row, logger)
    return {"result": "cancelled"}


# The output link's lifetime: the download URL route's, inside the Jobs framework's 1 to 3600 s.
JOB_OUTPUT_LINK_SECONDS = max(1, min(PRESIGNED_URL_TIMEOUT_SECONDS, 3600))


def _job_output_url(event):
    """The Jobs framework's link to a finished archive (``POST /jobs/{jobId}/outputs/archive/url``).

    The jobs service has decided, for the caller: the route, GET on the asset, and (for another user's
    job) the shared-view ``job`` grant plus the asset's file download route (``mayDownloadFromAsset``), the
    same decisions the download URL route makes. This action makes the rest of that route's checks (the
    asset distributable and not quarantined, the job reconciled and SUCCEEDED, every member still
    downloadable, the archive present), signs with the same code and writes the same ``zipDownloadUrl``
    record, naming both users for another user's archive."""
    row = _job_owner_row(event)
    caller = event.get("callerUserId")
    if not row or not isinstance(caller, str) or not caller:
        return {"result": "notFound"}
    shared = caller != row.get("userId")
    if shared and event.get("mayDownloadFromAsset") is not True:
        return {"result": "notFound"}
    database_id, asset_id, request_id = row.get("databaseId"), row.get("assetId"), row.get("requestId")
    asset = _get_asset(database_id, asset_id)
    if not asset:
        return {"result": "notFound"}
    users = ({"shared": True, "requestedBy": row.get("userId", ""), "downloadedBy": caller, "via": "jobs"}
             if shared else {"via": "jobs"})
    audit = {"database_id": database_id, "asset_id": asset_id, "entity_id": request_id, "details": users,
             "on_behalf_of": caller}
    try:
        require_distributable_asset(asset, check_quarantine=check_quarantine_block,
                                    database_id=database_id, asset_id=asset_id)
    except QuarantineBlockedResponse as refusal:
        log_action(event, "zipDownloadUrl", outcome="failed", reason="validation", **audit)
        return _job_refused(400, str(refusal))
    except VAMSGeneralErrorResponse as e:
        log_action(event, "zipDownloadUrl", outcome="failed", reason="validation", **audit)
        return _job_refused(getattr(e, "status_code", 400), _refusal_message(e))
    row = _reconcile(row)
    outcome, value = _sign_finished_archive(asset, row, JOB_OUTPUT_LINK_SECONDS)
    if outcome == "ok":
        url, size, _file_name = value
        # AUDIT LOG: a download URL was issued (the URL itself is never logged).
        log_action(event, "zipDownloadUrl", bytes=size, **audit)
        return {"result": "url", "url": url, "expiresInSeconds": JOB_OUTPUT_LINK_SECONDS}
    answers = {
        "notReady": (409, zd.MSG_NOT_READY, None),
        "bucket": (409, getattr(value, "user_message", "") or "The storage bucket is not connected", "validation"),
        "incomplete": (503, zd.MSG_ARCHIVE_CHECK_INCOMPLETE, "internal"),
        "unavailable": (400, zd.MSG_ARCHIVE_FILE_UNAVAILABLE, "validation"),
        # The framework's statuses have no 410: a gone archive is a missing output.
        "expired": (404, zd.MSG_EXPIRED, None),
    }
    status, message, reason = answers[outcome]
    if reason:
        log_action(event, "zipDownloadUrl", outcome="failed", reason=reason, **audit)
    return _job_refused(status, message)


_JOB_ACTIONS = {zjk.ACTION_CREATE: _job_create, zjk.ACTION_RECONCILE: _job_reconcile,
                zjk.ACTION_CANCEL: _job_cancel, zjk.ACTION_OUTPUT_URL: _job_output_url}


def handle_job_action(event) -> dict:
    if not ZIPDOWNLOADS_ENABLED:
        return _job_refused(404, zd.MSG_DISABLED)
    try:
        return _JOB_ACTIONS[event["action"]](event)
    except Exception:
        logger.exception("Zip download job action failed")
        raise


# ---------------------------------------------------------------------------
# Delayed sweep (a direct invoke; no API route reaches it)
# ---------------------------------------------------------------------------
#
# Only the sweep state machine sends a sweep pass. The run of a job sends this function nothing when
# it ends: _reconcile finalizes the job from the run's status on its next read.

# Top-level marker of a delayed sweep pass (the sweep state machine's LambdaInvoke payload,
# infra lambdaBuilder/assetFunctions.ts buildZipDownloadSweep).
SWEEP_ACTION = "sweep"


def handle_sweep(event) -> dict:
    """One pass of a job's delayed sweep (the zip download sweep state machine, #1125 D16): abort
    the archive uploads the job recorded that are still listed, unless its archive landed."""
    result = zd.sweep_recorded_uploads(zip_table, s3, aux_bucket_name, event.get("zipSweep") or {},
                                       final=bool(event.get("final")), logger=logger)
    logger.info(f"Zip download delayed sweep ({'final' if event.get('final') else 'first'} pass): "
                f"{result}")
    if result.get("swept"):
        # AUDIT LOG: a pass that aborted (or found) the job's leftover archive uploads; a pass with
        # nothing to do changes nothing and records nothing.
        job = event.get("zipSweep") or {}
        log_action(event, "zipDownloadSweep", database_id=job.get("databaseId"),
                   asset_id=job.get("assetId"), entity_id=job.get("requestId"),
                   on_behalf_of=job.get("userId"),
                   details={"pass": "final" if event.get("final") else "first",
                            "aborted": result.get("aborted", 0), "remaining": result.get("remaining", 0)})
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _is_api_request(event) -> bool:
    """An API Gateway proxy event (HTTP API v2, or REST normalized by request_to_claims): API Gateway
    builds every one with a ``requestContext`` and cannot add top-level keys."""
    return isinstance(event, dict) and "requestContext" in event


def _is_internal_event(event, key, value) -> bool:
    """A direct invoke marked by a top-level key, which no API Gateway event can carry."""
    return isinstance(event, dict) and "requestContext" not in event and event.get(key) == value


@audited_handler
def lambda_handler(event, context: LambdaContext):
    # Dispatch on the envelope, never on the body: an API request is always an API request, whatever
    # its body imitates, and the internal branches run before any request handling or request log.
    if _is_api_request(event):
        return handle_api_request(event, context)
    if _is_internal_event(event, "action", SWEEP_ACTION):
        # Raises on a failed check or listing, so the state machine retries the pass.
        return handle_sweep(event)
    if isinstance(event, dict) and "requestContext" not in event and event.get("action") in _JOB_ACTIONS:
        return handle_job_action(event)
    # Neither an API request nor a marked internal invoke: no read, no write, no retry.
    logger.warning("Zip download service ignored an event of an unknown shape")
    return {"status": "ignored", "reason": "unknown event shape"}


def handle_api_request(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    try:
        method = event["requestContext"]["http"]["method"]
        path = event["requestContext"]["http"]["path"]

        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            if CasbinEnforcer(claims_and_roles).enforceAPI(event):
                method_allowed_on_api = True
        if not method_allowed_on_api:
            return authorization_error()

        # Searched order: the route exists in every deployment, the capability only when enabled.
        if not ZIPDOWNLOADS_ENABLED:
            return general_error(status_code=404, body={"message": zd.MSG_DISABLED}, event=event)

        if API_ZIP_DOWNLOADS_GLOBAL.matches(path):
            if method == "GET":
                return list_jobs(event)
            return validation_error(body={"message": "Method not allowed"}, event=event)

        path_parameters = event.get("pathParameters") or {}
        database_id = path_parameters.get("databaseId")
        asset_id = path_parameters.get("assetId")
        request_id = path_parameters.get("requestId")

        if API_ZIP_DOWNLOADS_ASSET_ALL_USERS.matches(path):
            message = _validate_path(database_id, asset_id)
            if message:
                return validation_error(body={"message": message}, event=event)
            if method == "GET":
                return list_all_users_jobs(event, database_id, asset_id)
        elif API_ZIP_DOWNLOADS_ASSET.matches(path):
            message = _validate_path(database_id, asset_id)
            if message:
                return validation_error(body={"message": message}, event=event)
            if method == "POST":
                return create_job(event, database_id, asset_id)
            if method == "GET":
                asset = _get_asset(database_id, asset_id)
                if not _can_read_asset(asset):
                    return _asset_not_found(event, "zipDownloadList", database_id, asset_id, asset)
                return list_jobs(event, database_id, asset_id)
        elif API_ZIP_DOWNLOADS_ASSET_REQUEST.matches(path) or API_ZIP_DOWNLOADS_ASSET_REQUEST_URL.matches(path):
            message = _validate_path(database_id, asset_id, request_id)
            if message:
                return validation_error(body={"message": message}, event=event)
            if API_ZIP_DOWNLOADS_ASSET_REQUEST_URL.matches(path):
                if method == "POST":
                    return job_url(event, database_id, asset_id, request_id)
            elif method == "GET":
                return get_job(event, database_id, asset_id, request_id)
            elif method == "DELETE":
                return delete_job(event, database_id, asset_id, request_id)
        return validation_error(body={"message": "Method not allowed"}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(status_code=getattr(v, "status_code", 400),
                             body={"message": _refusal_message(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
