# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resumable upload session API (#1528).

Routes (common/apiRoutes.py UPLOAD_SESSION_ROUTES, all under /uploads/sessions):
  POST   /uploads/sessions                                         create a session
  GET    /uploads/sessions                                         the caller's sessions
  GET    /uploads/sessions/{uploadId}                              one session
  POST   /uploads/sessions/{uploadId}/cancel                       cancel (requester only)
  POST   /uploads/sessions/{uploadId}/complete                     complete the session (202, finaliser)
  GET    /uploads/sessions/{uploadId}/files                        the session's files, paged
  POST   /uploads/sessions/{uploadId}/files                        register files (batched, idempotent)
  POST   /uploads/sessions/{uploadId}/files/complete               complete several files
  POST   /uploads/sessions/{uploadId}/files/{fileId}/skip          skip one file
  POST   /uploads/sessions/{uploadId}/files/{fileId}/complete      complete one file
  POST   /uploads/sessions/{uploadId}/files/{fileId}/parts/urls    part URLs of one file
  POST   /uploads/sessions/{uploadId}/parts/urls                   part URLs of several small files

Every route: Tier-1 route check, then the per-user rate limit (fail closed), then the session is read
and bound to the verified identity (the head's UserId must be the caller's), then Tier-2 on the asset
STORED in the head, never on a request field. A wrong user, a wrong asset, a session that does not
exist and an asset the caller may no longer reach all answer one 404 body. Cancel is Tier-1 plus
requester only, so a user whose asset access was revoked can still free their storage. A session past
its logical expiry answers a generic 410 and is reconciled lazily (its multipart uploads aborted and
staged objects deleted) by the call that noticed it, within the time budget.

Cost per call is bounded: every route stops starting work at 20 of the 29 API seconds and answers what
it has with a ``nextToken``, every response is held under 5 MiB, and the S3 requests a call makes are
bounded (ListParts pages, a thread pool of 16). No presigned URL is ever logged; the audit record
holds the number of URLs issued.

The finaliser that moves staged files into their assets is a later slice (#2927). This function only
validates, marks files UPLOADED and puts work on the finaliser queue (message schema in
common/uploadSessions.py).
"""

import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

from common import pagingToken
from common import uploadSessions as us
from common.apiRoutes import (
    API_DATABASE_WORKFLOW,
    API_UPLOAD_SESSION,
    API_UPLOAD_SESSION_CANCEL,
    API_UPLOAD_SESSION_COMPLETE,
    API_UPLOAD_SESSION_FILE_SKIP,
    API_UPLOAD_SESSION_FILE_COMPLETE,
    API_UPLOAD_SESSION_FILE_PART_URLS,
    API_UPLOAD_SESSION_FILES,
    API_UPLOAD_SESSION_FILES_COMPLETE,
    API_UPLOAD_SESSION_PART_URLS,
    API_UPLOAD_SESSIONS,
)
from common.assetLocations import (
    derive_location,
    layout_fields,
    object_key_for_request,
    normalize_base_prefix,
)
from common.bucketRegistrations import require_connected
from common.fileAttribution import nested_locations_of_asset
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import (
    bucket_region_fields,
    region_routing_s3_client,
)
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    METADATA_REFUSED_MESSAGE,
    S3_USER_METADATA_LIMIT_BYTES,
    UPLOAD_ID_METADATA_KEY,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_UPLOAD,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
    encode_metadata,
    user_metadata_size,
)
from common.s3PathPatterns import (
    max_uploaded_file_key_bytes,
    staged_upload_key,
)
from common.storageAccessDenied import StorageAccessDeniedError, STORAGE_ACCESS_DENIED_MESSAGE, raise_if_storage_access_denied
from common import uploadSessionEvents as session_events
from common.uploadSessionChecks import (
    check_file as check_session_file,
    system_folder_of,
)
from common.uploadSessionParts import bump, complete_staged_file
from common.validators import exceeds_s3_object_key_limit
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.common import (
    APIGatewayProxyResponseV2,
    BucketNotConnectedError,
    VAMSGeneralErrorResponse,
    authorization_error,
    bucket_not_connected_error,
    general_error,
    internal_error,
    success,
    validation_error,
    validation_error_message,
)
from models.uploadSessions import (
    BatchFileCompleteRequestModel,
    CompleteSessionRequestModel,
    CreateUploadSessionRequestModel,
    ListSessionFilesQueryModel,
    ListSessionsQueryModel,
    MultiFilePartUrlsRequestModel,
    PartUrlsRequestModel,
    RegisterFilesRequestModel,
)

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"}, max_pool_connections=us.REGISTER_THREADS + 8)
dynamodb = boto3.resource("dynamodb", config=retry_config)
sqs = boto3.client("sqs", config=retry_config)
events_client = boto3.client("events", config=retry_config)
s3 = region_routing_s3_client(Config(max_pool_connections=us.REGISTER_THREADS + 8))
logger = safeLogger(service_name="UploadSessionService")

LIMITS = us.SessionLimits.from_env()
FINALISER_QUEUE_URL = os.environ.get("UPLOAD_SESSIONS_FINALISER_QUEUE_URL", "")
# The orchestration bus the session's lifecycle events go to (empty: not published).
EVENT_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
EVENT_SOURCE_PREFIX = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")

try:
    uploads_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_UPLOADS_STORAGE_TABLE))
    files_table = dynamodb.Table(get_table_name(ResourceKeys.UPLOAD_SESSION_FILES_STORAGE_TABLE))
    asset_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
    database_table = dynamodb.Table(get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE))
    buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    buckets_table = dynamodb.Table(buckets_table_name)
except Exception:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise

# Rate limits that are not the general per-user call budget.
CREATE_CALLS_PER_MINUTE = 20
LIST_PARTS_CALLS_PER_MINUTE = 120
# ListParts-bearing calls a session may make in an hour: room for the batch-complete calls of a full session
# (twice what maxFilesPerSession / maxFilesPerBatchComplete needs, for clients that send smaller batches)
# plus this headroom for single-file completes and missing-mode resumes of large files (S2-D7).
LIST_PARTS_SESSION_HEADROOM = 3000
# The call that tripped a limit is answered with this many seconds to wait.
RATE_RETRY_AFTER_SECONDS = 5

MSG_BAD_REQUEST = "Invalid request"
MSG_FILE_NOT_FOUND = "Upload session file not found"
MSG_FILE_STATE = "The file is not in a state that allows this"
MSG_REGISTRY_DENIED = "The session does not accept more files"


class _Respond(Exception):
    """Carries the response a helper decided on, so the route code stays linear."""

    def __init__(self, response):
        super().__init__("response")
        self.response = response


def _error(status: int, message: str, event, extra: Optional[dict] = None, headers: Optional[dict] = None):
    body = {"message": message}
    if extra:
        body.update(extra)
    response = general_error(status_code=status, body=body, event=event)
    if headers:
        response["headers"] = {**response["headers"], **headers}
    return response


def _not_found(event):
    return _error(404, us.MSG_NOT_FOUND, event)


def _gone(event, cleaned: Optional[bool] = None):
    """410. ``cleanup`` says whether the staged parts are already removed ("complete") or are still being
    removed ("continuing"); a client must not claim more than that."""
    extra = {"code": "SESSION_EXPIRED"}
    if cleaned is not None:
        extra["cleanup"] = "complete" if cleaned else "continuing"
    return _error(410, us.MSG_EXPIRED, event, extra)


def _throttled(event, retry_after: int = RATE_RETRY_AFTER_SECONDS):
    return _error(429, us.MSG_RATE_LIMITED, event, headers={"Retry-After": str(retry_after)})


def _unavailable(event):
    return _error(503, us.MSG_RATE_UNAVAILABLE, event, headers={"Retry-After": "30"})


class Request:
    """One authenticated request: the verified identity and the caller's enforcer."""

    def __init__(self, event: dict, claims: dict):
        self.event = event
        self.claims = claims
        self.user_id = claims["tokens"][0]
        self.casbin = CasbinEnforcer(claims)
        self.started = time.monotonic()
        self.deadline = self.started + us.TIME_BUDGET_SECONDS
        self._asset_decisions: Dict[Tuple[str, str], Optional[dict]] = {}

    def remaining(self) -> float:
        return self.deadline - time.monotonic()


# ---------------------------------------------------------------------------
# Rate limits
# ---------------------------------------------------------------------------

def _list_parts_session_limit() -> int:
    """Hourly ListParts-bearing calls one session may make, derived from the configured file cap."""
    batches = -(-LIMITS.max_files_per_session // us.BATCH_COMPLETE_DEFAULT)
    return LIST_PARTS_SESSION_HEADROOM + 2 * batches


def _charge_list_parts(req: Request, session_id: str) -> None:
    """Charge one ListParts-bearing call to the caller and to the session (fails closed)."""
    _rate_limit(req, "listparts", req.user_id, LIST_PARTS_CALLS_PER_MINUTE)
    _rate_limit(req, "listparts-session", session_id, _list_parts_session_limit(), 3600)


def _rate_limit(req: Request, scope: str, key: str, limit: int, period: int = 60):
    try:
        allowed = us.check_rate(uploads_table, scope, key, limit, period)
    except us.RateLimitUnavailable:
        raise _Respond(_unavailable(req.event))
    if not allowed:
        retry = max(1, min(period, period - (us.now_epoch() % period)))
        raise _Respond(_throttled(req.event, retry))


# ---------------------------------------------------------------------------
# Reads: asset, bucket, session
# ---------------------------------------------------------------------------

def _get_asset(database_id: str, asset_id: str) -> Optional[dict]:
    try:
        return asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id}).get("Item")
    except Exception as error:
        logger.exception(f"Error reading an asset: {type(error).__name__}")
        raise VAMSGeneralErrorResponse("Error retrieving asset.")


def _authorization_object(asset: Optional[dict], database_id: str, asset_id: str) -> dict:
    if asset:
        return {**asset, "object__type": "asset"}
    return {"databaseId": database_id, "assetId": asset_id, "object__type": "asset"}


def _tier2(req: Request, database_id: str, asset_id: str, action: str) -> Optional[dict]:
    """Tier-2 on the stored asset, once per (asset, action) in a call. Returns the asset when it exists
    and the caller may do ``action`` on it, else None."""
    cache_key = (f"{database_id}\x00{asset_id}", action)
    if cache_key in req._asset_decisions:
        return req._asset_decisions[cache_key]
    asset = _get_asset(database_id, asset_id)
    allowed = req.casbin.enforce(_authorization_object(asset, database_id, asset_id), action)
    req._asset_decisions[cache_key] = asset if (asset and allowed) else None
    return req._asset_decisions[cache_key]


def _bucket_details(bucket_id: str) -> dict:
    """The asset bucket's registration: name, normalized prefix, layout and Region."""
    try:
        response = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id), Limit=1)
        bucket = response.get("Items", [{}])[0] if response.get("Items") else {}
        require_connected(bucket)
        name = bucket.get("bucketName")
        prefix = bucket.get("baseAssetsPrefix")
        if not name or not prefix:
            raise VAMSGeneralErrorResponse("Error getting database default bucket details.")
        return {"bucketId": bucket.get("bucketId"), "bucketName": name,
                "basePrefix": normalize_base_prefix(prefix), **layout_fields(bucket),
                **bucket_region_fields(bucket)}
    except BucketNotConnectedError:
        raise
    except VAMSGeneralErrorResponse:
        raise
    except Exception as error:
        logger.exception(f"Error reading bucket details: {type(error).__name__}")
        raise VAMSGeneralErrorResponse("Error getting bucket details.")


def _get_database(database_id: str) -> Optional[dict]:
    try:
        return database_table.get_item(Key={"databaseId": database_id}).get("Item")
    except Exception as error:
        logger.exception(f"Error reading a database: {type(error).__name__}")
        raise VAMSGeneralErrorResponse("Error retrieving database configuration")


class Session:
    """A session the caller owns and may still reach: its head and the asset it names."""

    def __init__(self, head: dict, asset: Optional[dict]):
        self.head = head
        self.asset = asset

    @property
    def id(self) -> str:
        return self.head["uploadId"]

    @property
    def status(self) -> str:
        return self.head.get("status", us.SESSION_OPEN)


def _session_id(event) -> str:
    return ((event.get("pathParameters") or {}).get("uploadId") or "").strip()


def _file_id(event) -> str:
    return ((event.get("pathParameters") or {}).get("fileId") or "").strip()


def _load_session(req: Request, session_id: str, action: Optional[str], allow_expired: bool = False,
                  require_asset: bool = True) -> Session:
    """The caller's session. One 404 for every reason the caller may not have it. ``action`` is the
    Tier-2 action on the stored asset ("GET" or "POST"); None skips Tier-2 (cancel).

    A session past its logical expiry answers 410 (and is reconciled, bounded) unless ``allow_expired``;
    a session in a final state is returned as it is."""
    head = us.get_head(uploads_table, session_id)
    if not head or head.get("UserId") != req.user_id:
        raise _Respond(_not_found(req.event))
    asset = None
    if action:
        asset = _tier2(req, head["databaseId"], head["assetId"], action)
        if require_asset and not asset:
            raise _Respond(_not_found(req.event))
    if not allow_expired and head.get("status") in (us.SESSION_OPEN, us.SESSION_EXPIRING) and us.is_expired(head):
        raise _Respond(_gone(req.event, _reconcile_expired(req, head)))
    if not allow_expired and head.get("status") == us.SESSION_EXPIRED:
        raise _Respond(_gone(req.event, True))
    return Session(head, asset)


# ---------------------------------------------------------------------------
# Expiry reconcile and cancel cleanup
# ---------------------------------------------------------------------------

def _reconcile_expired(req: Request, head: dict, deadline: Optional[float] = None) -> bool:
    """Clean an expired session: abort its multipart uploads, delete its staged objects, mark it
    EXPIRED. Bounded by the deadline and resumed by the next call that notices it (NoSuchUpload and
    missing objects count as clean). Returns True when the session is fully EXPIRED."""
    deadline = deadline or min(req.deadline, time.monotonic() + 10)
    try:
        current = us.set_head_status(uploads_table, head, us.SESSION_EXPIRING,
                                     (us.SESSION_OPEN, us.SESSION_EXPIRING))
        if current is None:
            return head.get("status") == us.SESSION_EXPIRED
        _cleaned, failed, finished = us.cleanup_files(files_table, s3, head["uploadId"], us.FILE_EXPIRED, deadline)
        if not finished or failed:
            return False
        done = us.set_head_status(uploads_table, head, us.SESSION_EXPIRED, (us.SESSION_EXPIRING,),
                                  {"cleanupVerifiedAt": us.iso()})
        if done is not None:
            log_action(req.event, "uploadSessionExpired", database_id=head["databaseId"], asset_id=head["assetId"],
                      entity_id=head["uploadId"], on_behalf_of=head.get("UserId"))
            _emit_expired(head, done, deadline)
        return True
    except Exception as error:
        logger.warning(f"Expired session cleanup did not finish: {type(error).__name__}")
        return False


def _emit_expired(head: dict, expired: dict, deadline: float) -> None:
    """The one ``uploadSession.expired`` event, by the call that moved the session to EXPIRED. Best effort: the
    session is expired whether or not the bus took the event."""
    try:
        counts, complete = us.count_file_states(files_table, head["uploadId"], deadline)
        if not complete:
            logger.info("The upload session expired event was skipped: the files could not be counted in time")
            return
        session_events.emit_once(events_client, uploads_table, EVENT_BUS_NAME, EVENT_SOURCE_PREFIX,
                                 session_events.DETAIL_TYPE_EXPIRED, expired, counts, us.SESSION_EXPIRED)
    except Exception as error:
        logger.warning(f"The upload session expired event was not published: {type(error).__name__}")


def _reconcile_callers_expired(req: Request, heads: Optional[List[dict]] = None):
    """Opportunistic cleanup: the caller's own expired sessions, at most five, from the user index."""
    try:
        if heads is None:
            heads, _complete = us.user_session_heads(uploads_table, req.user_id, LIMITS)
        now = us.now_epoch()
        stale = [h for h in heads if h.get("status") in (us.SESSION_OPEN, us.SESSION_EXPIRING) and us.is_expired(h, now)]
        for head in stale[:us.OPPORTUNISTIC_RECONCILE_MAX]:
            if req.remaining() < 5:
                break
            _reconcile_expired(req, head, min(req.deadline - 2, time.monotonic() + 4))
    except Exception as error:
        logger.warning(f"Opportunistic expiry cleanup skipped: {type(error).__name__}")


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

def _enqueue(message: dict, delay_seconds: int = 0) -> bool:
    """Put one message on the finaliser queue. False when it could not be sent (the caller decides
    whether that is fatal). Never logs the message body."""
    if not FINALISER_QUEUE_URL:
        return False
    try:
        kwargs = {"QueueUrl": FINALISER_QUEUE_URL, "MessageBody": json.dumps({"v": us.MESSAGE_VERSION, **message})}
        if delay_seconds:
            kwargs["DelaySeconds"] = delay_seconds
        sqs.send_message(**kwargs)
        return True
    except Exception as error:
        logger.error(f"Could not send a finaliser message: {type(error).__name__}")
        return False


def _enqueue_moves(session_id: str, file_ids: List[str]) -> None:
    """autoMove: the files just completed go to the finaliser, 50 to a message. Best effort: a file
    that misses this is picked up by the sweep the session complete sends."""
    for group in us.chunks(file_ids, us.MOVE_RANGE_LIMIT):
        _enqueue({"type": us.MESSAGE_MOVE_FILES, "uploadId": session_id, "fileIds": group})


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

def _can_abort(head: dict) -> bool:
    return head.get("status") in (us.SESSION_OPEN, us.SESSION_COMPLETING)


def _advisory(req: Request, head: dict) -> Dict[str, bool]:
    """canResume and canAbort for a head, computed from the same checks the routes make (advisory:
    every call is still enforced). Deny by default; any failure answers false."""
    status = us.effective_status(head)
    session_id = head.get("uploadId", "")
    mine = head.get("UserId") == req.user_id
    can_abort = False
    can_resume = False
    try:
        can_abort = bool(mine and _can_abort(head) and req.casbin.enforce(
            {"object__type": "api", "route__path": f"/uploads/sessions/{session_id}/cancel"}, "POST"))
        if mine and status == us.SESSION_OPEN:
            can_resume = bool(_tier2(req, head["databaseId"], head["assetId"], "POST") is not None
                              and req.casbin.enforce({"object__type": "api",
                                                      "route__path": f"/uploads/sessions/{session_id}/parts/urls"},
                                                     "POST"))
    except Exception as error:
        logger.warning(f"Advisory permission check failed closed: {type(error).__name__}")
    return {"canResume": can_resume, "canAbort": can_abort}


def _can_read_workflow(req: Request, workflow_database_id: str, workflow_id: str) -> bool:
    """Whether the caller may read a workflow: the GET route of the workflow (Tier 1) and GET on the workflow object
    (Tier 2, on its ids; a rule that also needs the definition's name or category does not match, so the workflow is
    counted, not named). Deny by default; any failure answers false."""
    if not workflow_database_id or not workflow_id:
        return False
    try:
        route = API_DATABASE_WORKFLOW.path.replace("{databaseId}", workflow_database_id).replace(
            "{workflowId}", workflow_id)
        return bool(req.casbin.enforce({"object__type": "api", "route__path": route}, "GET")
                    and req.casbin.enforce({"object__type": "workflow", "databaseId": workflow_database_id,
                                            "workflowId": workflow_id}, "GET"))
    except Exception as error:
        logger.warning(f"Workflow read check failed closed: {type(error).__name__}")
        return False


def _trigger_gaps_view(req: Request, head: dict) -> Optional[dict]:
    """``filesNotLaunchedByTriggers`` of the session view, or None when every trigger launched every file: the total,
    the workflows the caller may read with their counts, and how many other workflows hold the rest (not named)."""
    gaps = us.trigger_gaps(head)
    if not gaps:
        return None
    named, others = [], 0
    for index, gap in enumerate(gaps):
        if index < us.MAX_TRIGGER_GAP_RECORDS and _can_read_workflow(req, gap["workflowDatabaseId"], gap["workflowId"]):
            named.append({"databaseId": gap["workflowDatabaseId"], "workflowId": gap["workflowId"],
                          "filesNotLaunched": gap["filesNotLaunched"]})
        else:
            others += 1
    return {"totalFiles": sum(gap["filesNotLaunched"] for gap in gaps), "workflows": named,
            "otherWorkflows": others}


def _session_body(req: Request, head: dict, with_trigger_gaps: bool = False) -> dict:
    body = us.head_view(head)
    body.update(_advisory(req, head))
    if with_trigger_gaps:
        gaps = _trigger_gaps_view(req, head)
        if gaps:
            body["filesNotLaunchedByTriggers"] = gaps
    return body


# ---------------------------------------------------------------------------
# 1. Create
# ---------------------------------------------------------------------------

def create_session(req: Request, body: dict):
    model = parse(body, model=CreateUploadSessionRequestModel)
    # Authorization before existence, so a refused caller cannot tell a missing asset from an existing one.
    asset = _get_asset(model.databaseId, model.assetId)
    allowed = req.casbin.enforce(_authorization_object(asset, model.databaseId, model.assetId), "POST")
    if not allowed:
        return authorization_error()
    if not asset:
        return validation_error(body={"message": "Asset not found"}, event=req.event)

    _rate_limit(req, "create", req.user_id, CREATE_CALLS_PER_MINUTE)
    _bucket_details(asset["bucketId"])  # fail now, not at the first file, when the bucket is unusable

    session_id = us.new_session_id(req.user_id, model.databaseId, model.assetId, model.clientRequestId)
    if model.clientRequestId:
        existing = us.get_head(uploads_table, session_id)
        if existing and existing.get("UserId") == req.user_id:
            return _repeat_create(req, model, existing)

    heads, complete = us.user_session_heads(uploads_table, req.user_id, LIMITS)
    open_heads = [h for h in heads if us.holds_cap_slot(h)]
    if not complete or len(open_heads) >= LIMITS.max_open_sessions_per_user:
        _reconcile_callers_expired(req, heads)
        return _error(409, f"{us.MSG_LIMIT_REACHED} ({LIMITS.max_open_sessions_per_user}). Finish or cancel an open "
                      "upload session, then try again.", req.event, {"code": "SESSION_LIMIT_REACHED",
                                                              "maxOpenSessions": LIMITS.max_open_sessions_per_user})

    part_size = us.compute_part_size(0, model.partSizeBytes, LIMITS.default_part_size_bytes)
    head = us.build_head(session_id, req.user_id, model.databaseId, model.assetId, model.completionMode, part_size,
                         model.checksumAlgorithm or us.CHECKSUM_NONE, LIMITS, model.groupId, model.clientRequestId)
    if not us.put_head(uploads_table, head):
        existing = us.get_head(uploads_table, session_id)
        if existing and existing.get("UserId") == req.user_id:
            return _repeat_create(req, model, existing)
        return _error(409, MSG_BAD_REQUEST, req.event)
    log_action(req.event, "uploadSessionCreate", database_id=model.databaseId, asset_id=model.assetId, entity_id=session_id,
              changes={"completionMode": model.completionMode, "partSizeBytes": part_size,
                       "checksumAlgorithm": head["checksumAlgorithm"]})
    _reconcile_callers_expired(req, heads)
    return success(status_code=201, body=_create_body(req, head))


def _differing_option(model: CreateUploadSessionRequestModel, head: dict) -> Optional[str]:
    """The first create option of a repeated request that differs from the stored session, or None.
    Only options the request states are compared (the part size is computed when it is left out)."""
    if model.completionMode != head.get("completionMode", us.COMPLETION_MODE_AUTO_MOVE):
        return "completionMode"
    if (model.checksumAlgorithm or us.CHECKSUM_NONE) != head.get("checksumAlgorithm", us.CHECKSUM_NONE):
        return "checksumAlgorithm"
    if model.partSizeBytes is not None and \
            us.compute_part_size(0, model.partSizeBytes, LIMITS.default_part_size_bytes) != us.to_int(head.get("partSizeBytes")):
        return "partSizeBytes"
    if (model.groupId or None) != (head.get("groupId") or None):
        return "groupId"
    return None


def _repeat_create(req: Request, model: CreateUploadSessionRequestModel, head: dict):
    """A create call that repeats a clientRequestId of the same requester. An OPEN session with the same
    options is the answer (200). Different options answer 409 CLIENT_REQUEST_ID_CONFLICT naming the option;
    a session that is no longer open answers 409 CLIENT_REQUEST_ID_USED with its id and status, never a
    create answer for a dead session."""
    status = us.effective_status(head)
    if status != us.SESSION_OPEN:
        return _error(409, "This clientRequestId belongs to an upload session that is no longer open", req.event,
                      {"code": "CLIENT_REQUEST_ID_USED", "uploadId": head["uploadId"], "status": status})
    differing = _differing_option(model, head)
    if differing:
        return _error(409, "This clientRequestId belongs to an open upload session created with a different "
                      f"{differing}", req.event,
                      {"code": "CLIENT_REQUEST_ID_CONFLICT", "uploadId": head["uploadId"], "option": differing})
    return success(body=_create_body(req, head))


def _create_body(req: Request, head: dict) -> dict:
    body = {"sessionId": head["uploadId"], "uploadId": head["uploadId"], "status": us.effective_status(head),
            "expiresAt": us.iso(us.to_int(head["sessionExpiresAt"])),
            "partSizeBytes": us.to_int(head["partSizeBytes"]), "completionMode": head["completionMode"],
            "checksumAlgorithm": head.get("checksumAlgorithm", us.CHECKSUM_NONE),
            "limits": LIMITS.advertised()}
    body.update(_advisory(req, head))
    return body


# ---------------------------------------------------------------------------
# 2. List
# ---------------------------------------------------------------------------

def list_sessions(req: Request, query: dict):
    model = parse({k: v for k, v in (query or {}).items() if v not in (None, "")}, model=ListSessionsQueryModel)
    cursor = None
    if model.nextToken:
        cursor = pagingToken.read_token(model.nextToken, "uploadSessionList")
    condition = Attr(us.HEAD_MARKER).eq(True)
    if model.databaseId:
        condition = condition & Attr("databaseId").eq(model.databaseId)
    if model.assetId:
        condition = condition & Attr("assetId").eq(model.assetId)
    kwargs: Dict[str, Any] = {"IndexName": "UserIdGSI", "KeyConditionExpression": Key("UserId").eq(req.user_id),
                              "FilterExpression": condition, "ScanIndexForward": False,
                              "Limit": max(model.pageSize, 25)}
    if cursor:
        kwargs["ExclusiveStartKey"] = cursor
    rows: List[dict] = []
    next_key = None
    while True:
        response = uploads_table.query(**kwargs)
        for head in response.get("Items", []):
            if model.status and us.effective_status(head) != model.status:
                continue
            rows.append(head)
            if len(rows) >= model.pageSize:
                # Resume right after this row (the key shape of the user index).
                next_key = {"uploadId": head["uploadId"], "assetId": head["assetId"], "UserId": head["UserId"],
                            "createdAt": head["createdAt"]}
                break
        else:
            if "LastEvaluatedKey" in response:
                if req.remaining() > 3:
                    kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
                    continue
                next_key = response["LastEvaluatedKey"]
        break
    expired_candidates = [h for h in rows if h.get("status") in (us.SESSION_OPEN, us.SESSION_EXPIRING)
                          and us.is_expired(h)]
    # Per-row Tier-2 (once per asset); a row the caller may no longer read is left out.
    visible = [head for head in rows if _tier2(req, head["databaseId"], head["assetId"], "GET") is not None]
    _reconcile_callers_expired(req, expired_candidates)
    sessions = [_session_body(req, head) for head in visible]
    body: Dict[str, Any] = {"sessions": sessions}
    if next_key:
        body["nextToken"] = pagingToken.issue_token(next_key, "uploadSessionList")
    log_action(req.event, "uploadSessionList", item_count=len(sessions))
    return success(body=body)


# ---------------------------------------------------------------------------
# 3. Get
# ---------------------------------------------------------------------------

def _reconcile_stuck_completing(head: dict) -> None:
    """A COMPLETING session read more than 15 minutes after its moves were last requested asks the finaliser
    to move again (a message dead-lettered or lost leaves files UPLOADED; every move is repeat-safe). One
    conditional write per window, so a busy reader sends one request, not one per read. A file whose claim
    went stale is taken over by the finaliser itself."""
    if head.get("status") != us.SESSION_COMPLETING:
        return
    now = us.now_epoch()
    last = us.to_int(head.get("movesRequestedEpoch"), us.to_int(head.get("completingEpoch")))
    if now - last < us.STUCK_SESSION_SECONDS:
        return
    try:
        uploads_table.update_item(
            Key=us.head_key(head), UpdateExpression="SET movesRequestedEpoch = :now",
            ConditionExpression="#s = :completing AND (attribute_not_exists(movesRequestedEpoch) OR "
                                "movesRequestedEpoch < :stale)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":now": now, ":completing": us.SESSION_COMPLETING,
                                       ":stale": now - us.STUCK_SESSION_SECONDS})
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.warning(f"A stuck session was not reconciled: {type(error).__name__}")
        return
    _enqueue({"type": us.MESSAGE_MOVE_RANGE, "uploadId": head["uploadId"],
              "afterFileId": str(head.get("moveCursor") or ""), "limit": us.MOVE_RANGE_LIMIT})


def _failed_files_view(session_id: str, deadline: float) -> Dict[str, Any]:
    """Which files of a finished session failed and why: a bounded list; the rest through the files route
    with ``state=FAILED``. Files that failed to move stay staged for the bucket's lifecycle period (30 days at
    the defaults); cancelling the session or skipping the file removes them at once."""
    try:
        items, next_key = us.query_files_page(files_table, session_id, None, us.FAILED_FILES_IN_VIEW,
                                              state=us.FILE_FAILED, deadline=deadline)
    except Exception as error:
        logger.warning(f"The failed files of a session were not listed: {type(error).__name__}")
        return {}
    failed = []
    for item in items:
        error = item.get("error") if isinstance(item.get("error"), dict) else {}
        failed.append({"relativeKey": item.get("relativeKey", ""), "reason": error.get("code", "")})
    return {"failedFiles": failed, "failedFilesMore": next_key is not None}


def _file_rows_missing(head: dict) -> bool:
    """True for an OPEN session whose head counts files but whose file rows are gone (the files table of an
    earlier deployment was orphaned, or its items were removed). Such a session cannot be completed (the
    complete call answers 409 NO_FILES), so it is reported as ended instead of resumable. One consistent
    read of one row, only for an open session that holds files."""
    if us.effective_status(head) != us.SESSION_OPEN or us.to_int(head.get("fileCount")) <= 0:
        return False
    rows, _next = us.query_files_page(files_table, head["uploadId"], None, 1, projection="fileId", consistent=True)
    return not rows


def get_session(req: Request, session_id: str):
    session = _load_session(req, session_id, "GET")
    _reconcile_stuck_completing(session.head)
    body = _session_body(req, session.head, with_trigger_gaps=True)
    if body.get("status") in (us.SESSION_COMPLETED_WITH_ERRORS, us.SESSION_FAILED):
        body.update(_failed_files_view(session_id, req.deadline))
    if _file_rows_missing(session.head):
        # Defence for a session whose file rows are gone: a terminal state and no resume, never OPEN.
        body["status"] = us.SESSION_EXPIRED
        body["canResume"] = False
    log_action(req.event, "uploadSessionGet", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id)
    return success(body=body)


# ---------------------------------------------------------------------------
# 4. File list
# ---------------------------------------------------------------------------

def list_files(req: Request, session_id: str, query: dict):
    session = _load_session(req, session_id, "GET")
    model = parse({k: v for k, v in (query or {}).items() if v not in (None, "")}, model=ListSessionFilesQueryModel)
    start = None
    if model.nextToken:
        start = pagingToken.read_token(model.nextToken, f"uploadSessionFiles:{session_id}")
        if not isinstance(start, dict) or start.get("uploadId") != session_id:
            raise VAMSGeneralErrorResponse("Invalid pagination token", status_code=400)
    items, next_key = us.query_files_page(files_table, session_id, start, model.pageSize, state=model.state,
                                          deadline=req.deadline)
    rows = [us.file_view(item) for item in items]
    body: Dict[str, Any] = {"files": rows, "status": us.effective_status(session.head)}
    if next_key:
        body["nextToken"] = pagingToken.issue_token(next_key, f"uploadSessionFiles:{session_id}")
    _guard_size(body)
    log_action(req.event, "uploadSessionFilesList", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id, item_count=len(rows))
    return success(body=body)


def _guard_size(body: dict) -> None:
    if len(json.dumps(body, default=str)) > us.RESPONSE_BUDGET_BYTES:
        raise VAMSGeneralErrorResponse("Response too large; request a smaller page", status_code=400)


# ---------------------------------------------------------------------------
# 5. Register files
# ---------------------------------------------------------------------------

class _FilePlan:
    """A file that passed the checks and waits for its conditional put."""

    __slots__ = ("model", "final_key", "item")

    def __init__(self, model, final_key, item):
        self.model = model
        self.final_key = final_key
        self.item = item


def _check_file(model, asset: dict, database: dict, bucket: dict, asset_base_key: str, nested, session: Session,
                max_key_bytes: int) -> Tuple[Optional[str], Optional[str]]:
    """The reason code a file is rejected for, or (None, final key). The checks live in
    common/uploadSessionChecks.py, where the finaliser repeats them when it moves the file. The refusal
    log names the client file id (or a fixed phrase), never the key or the file name."""
    label = f"upload session file {model.clientFileId}" if model.clientFileId else "an upload session file"
    return check_session_file(model.relativeKey, model.contentType or "", database, asset_base_key, nested,
                              max_key_bytes, label, base_prefix=(bucket or {}).get("basePrefix", ""))


def register_files(req: Request, session_id: str, body: dict):
    session = _load_session(req, session_id, "POST")
    if session.status != us.SESSION_OPEN:
        return _error(409, us.MSG_NOT_OPEN, req.event, {"code": "SESSION_NOT_OPEN", "status": session.status})
    model = parse(body, model=RegisterFilesRequestModel)
    _rate_limit(req, "register", req.user_id, LIMITS.api_calls_per_minute)

    head = session.head
    asset = session.asset
    database = _get_database(head["databaseId"])
    bucket = _bucket_details(asset["bucketId"])
    base_prefix = bucket["basePrefix"]
    asset_base_key = (asset.get("assetLocation") or {}).get("Key") or derive_location(bucket, head["databaseId"],
                                                                                         head["assetId"])
    nested = nested_locations_of_asset(asset_table, buckets_table, asset, bucket["bucketName"], asset_base_key,
                                       include_shared=True, asset_table_name=asset_table_name)
    max_key_bytes = max_uploaded_file_key_bytes(base_prefix)

    results: List[Optional[dict]] = [None] * len(model.files)
    plans: List[Tuple[int, _FilePlan]] = []
    for index, file_model in enumerate(model.files):
        reason, final_key = _check_file(file_model, asset, database, bucket, asset_base_key, nested, session,
                                        max_key_bytes)
        base_result = {"relativeKey": file_model.relativeKey}
        if file_model.clientFileId:
            base_result["clientFileId"] = file_model.clientFileId
        if reason:
            results[index] = {**base_result, "status": "rejected", "reason": reason}
            if reason == "reservedPath":
                # The reserved folder the key starts in, so the person knows what to rename. Never the key.
                results[index]["segment"] = system_folder_of(
                    object_key_for_request(asset_base_key, file_model.relativeKey) or "", base_prefix) or ""
            continue
        part_size = us.compute_part_size(file_model.sizeBytes, None, us.to_int(head["partSizeBytes"]))
        staged_key = staged_upload_key(base_prefix, session_id, final_key)
        if exceeds_s3_object_key_limit(staged_key):
            results[index] = {**base_result, "status": "rejected", "reason": "keyTooLong"}
            continue
        item = us.build_file_item(head, final_key, file_model.relativeKey, file_model.sizeBytes,
                                  file_model.contentType or "", part_size, bucket["bucketName"], staged_key,
                                  file_model.clientFileId)
        plans.append((index, _FilePlan(file_model, final_key, item)))
        results[index] = {**base_result, "fileId": item["fileId"]}

    # Reserve room for the files first (the caps are never exceeded), then write them.
    sizes = [plan.item["sizeBytes"] for _index, plan in plans]
    bytes_allowed = min(LIMITS.max_session_bytes, _bytes_left_for_user(req, head))
    reserved = 0
    if plans:
        reserved, state = us.reserve_files_fitting(uploads_table, head, sizes, LIMITS.max_files_per_session,
                                                   bytes_allowed)
        if state and state != "":
            for index, plan in plans:
                results[index]["status"] = "rejected"
                results[index]["reason"] = "sessionNotOpen"
            return success(body=_register_body(results))
    for position, (index, plan) in enumerate(plans):
        if position >= reserved:
            results[index].update({"status": "limit", "reason": "sessionLimit"})
    writable = plans[:reserved]

    def write(entry: Tuple[int, _FilePlan]):
        index, plan = entry
        try:
            outcome, old = us.put_file_item(files_table, plan.item)
            return index, outcome, old
        except Exception as error:
            logger.warning(f"A file registration failed: {type(error).__name__}")
            return index, "error", None

    outcomes = us.run_parallel(write, writable, req.deadline)
    created_count = 0
    created_bytes = 0
    unused_count = 0
    unused_bytes = 0
    created_items = []
    for entry, outcome in zip(writable, outcomes):
        index, plan = entry
        if outcome is us.NOT_ATTEMPTED:
            results[index].update({"status": "notAttempted"})
            unused_count += 1
            unused_bytes += plan.item["sizeBytes"]
            continue
        _index, status, old = outcome
        if status == "created":
            created_count += 1
            created_bytes += plan.item["sizeBytes"]
            created_items.append(plan.item)
            results[index].update({"status": "registered", "partCount": plan.item["partCount"],
                                   "partSizeBytes": plan.item["partSizeBytes"]})
        elif status in ("exists", "conflict"):
            unused_count += 1
            unused_bytes += plan.item["sizeBytes"]
            if status == "exists":
                results[index].update({"status": "exists", "partCount": us.to_int((old or {}).get("partCount")),
                                       "partSizeBytes": us.to_int((old or {}).get("partSizeBytes")),
                                       "state": (old or {}).get("state", us.FILE_PENDING)})
            else:
                results[index].update({"status": "conflict", "reason": "differentFileAtSameKey"})
        else:
            unused_count += 1
            unused_bytes += plan.item["sizeBytes"]
            results[index].update({"status": "error", "reason": "retry"})
    # Give back the room of files that were not created.
    unreserved = reserved - created_count
    if unreserved:
        us.release_reservation(uploads_table, head, unreserved, max(0, sum(sizes[:reserved]) - created_bytes))

    # One audit record per file, written together at the end of the request.
    for entry in plans:
        index, plan = entry
        result = results[index]
        if result.get("status") == "registered":
            log_action(req.event, "uploadSessionFilesRegister", database_id=head["databaseId"], asset_id=head["assetId"],
                      entity_id=session_id, file_path=plan.model.relativeKey, bytes=plan.item["sizeBytes"],
                      changes={"fileId": plan.item["fileId"], "partCount": plan.item["partCount"],
                               "partSizeBytes": plan.item["partSizeBytes"]})
    for index, result in enumerate(results):
        if result and result.get("status") == "rejected":
            log_action(req.event, "uploadSessionFilesRegister", outcome="denied", reason=result.get("reason"),
                      database_id=head["databaseId"], asset_id=head["assetId"], entity_id=session_id,
                      file_path=model.files[index].relativeKey)
    return success(body=_register_body(results))


def _register_body(results: List[Optional[dict]]) -> dict:
    body = {"files": [r for r in results if r],
            "registered": sum(1 for r in results if r and r.get("status") == "registered")}
    _guard_size(body)
    return body


def _bytes_left_for_user(req: Request, head: dict) -> int:
    """The declared bytes this session may hold, given what the caller's other open sessions already
    declare against the per-user cap. Soft across concurrent calls; fails closed when the user index
    cannot be read completely."""
    try:
        heads, complete = us.user_session_heads(uploads_table, req.user_id, LIMITS)
    except Exception:
        return 0
    other = sum(us.to_int(h.get("totalBytesDeclared")) for h in heads
                if h.get("uploadId") != head["uploadId"] and us.holds_cap_slot(h))
    if not complete:
        return us.to_int(head.get("totalBytesDeclared"))
    return max(0, LIMITS.max_open_bytes_per_user - other)


# ---------------------------------------------------------------------------
# 6, 7. Part URLs
# ---------------------------------------------------------------------------

def _staged_metadata(head: dict, user_id: str) -> dict:
    metadata = encode_metadata({
        DATABASE_ID_METADATA_KEY: head["databaseId"],
        ASSET_ID_METADATA_KEY: head["assetId"],
        UPLOAD_ID_METADATA_KEY: head["uploadId"],
        VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_UPLOAD,
        VAMS_CHANGE_USER_ID_METADATA_KEY: user_id,
    })
    if user_metadata_size(metadata) > S3_USER_METADATA_LIMIT_BYTES:
        raise VAMSGeneralErrorResponse(METADATA_REFUSED_MESSAGE, status_code=400)
    return metadata


def _ensure_multipart(req: Request, head: dict, item: dict) -> dict:
    """The file item with its S3 multipart upload created. Claim-first (decision 13): one caller wins a
    conditional write of ``creating``, creates the upload and stores its id; a loser waits briefly for
    the winner. Returns the item with ``s3UploadId``. Raises _Respond(409) when the upload is still
    being created after the wait (the client retries)."""
    for attempt in range(6):
        if item.get("s3Creation") == us.CREATION_CREATED and item.get("s3UploadId"):
            return item
        claim = us.claim_multipart_creation(files_table, item)
        if claim is not None:
            create_kwargs = {"Bucket": item["stagedBucket"], "Key": item["stagedKey"],
                             "ContentType": "application/octet-stream", "ACL": "bucket-owner-full-control",
                             "Metadata": _staged_metadata(head, req.user_id)}
            algorithm = us.CHECKSUM_ALGORITHMS.get(head.get("checksumAlgorithm", ""))
            if algorithm:
                create_kwargs["ChecksumAlgorithm"] = algorithm
            try:
                response = s3.create_multipart_upload(**create_kwargs)
            except ClientError as error:
                raise_if_storage_access_denied(error, "an upload session part request")
                raise
            upload_id = response["UploadId"]
            if us.store_multipart_id(files_table, item, upload_id, claim):
                # A cancel or expiry that ran between the first read and this write may already have passed
                # this file: the upload just stored would then be known to nobody. Look at the session again.
                current = us.get_head(uploads_table, item["uploadId"]) or {}
                if current.get("status") != us.SESSION_OPEN:
                    us.abort_multipart(s3, item["stagedBucket"], item["stagedKey"], upload_id)
                    raise _Respond(_error(409, us.MSG_NOT_OPEN, req.event,
                                          {"code": "SESSION_NOT_OPEN", "status": current.get("status")}))
                return {**item, "s3UploadId": upload_id, "s3Creation": us.CREATION_CREATED}
            # The claim was taken over, or the file left PENDING (cancelled, skipped, expired): abort the
            # upload this caller made, then look again.
            us.abort_multipart(s3, item["stagedBucket"], item["stagedKey"], upload_id)
        time.sleep(0.4)
        fresh = us.get_file(files_table, item["uploadId"], item["fileId"])
        if not fresh:
            raise _Respond(_error(404, MSG_FILE_NOT_FOUND, req.event))
        item = fresh
        if item.get("state") != us.FILE_PENDING:
            raise _Respond(_error(409, MSG_FILE_STATE, req.event, {"state": item.get("state")}))
    raise _Respond(_error(409, "The upload is being prepared. Retry shortly.", req.event,
                          {"code": "RETRY"}, {"Retry-After": "1"}))


MSG_PART_CHECKSUM = "A checksum session needs a valid checksum for each requested part"


def _session_checksum_algorithm(head: dict) -> Optional[str]:
    """The S3 checksum algorithm of the session (SHA256 or CRC32C), or None for a session without one."""
    return us.CHECKSUM_ALGORITHMS.get(head.get("checksumAlgorithm", ""))


def _checksums_valid(head: dict, checksums: Optional[Dict[int, str]]) -> bool:
    """True when every checksum a request carries has the form of the session's algorithm."""
    algorithm = _session_checksum_algorithm(head)
    return all(us.is_valid_part_checksum(algorithm, value) for value in (checksums or {}).values())


def _presign_part(item: dict, head: dict, upload_id: str, part_number: int,
                  checksum: Optional[str] = None) -> str:
    params = {"Bucket": item["stagedBucket"], "Key": item["stagedKey"], "PartNumber": part_number,
              "UploadId": upload_id,
              # Signed, so a part larger or smaller than declared is refused by S3.
              "ContentLength": us.part_length(us.to_int(item["sizeBytes"]), us.to_int(item["partSizeBytes"]),
                                              part_number)}
    algorithm = _session_checksum_algorithm(head)
    if algorithm and checksum:
        # The x-amz-checksum-<algorithm> header is signed with the client's value, so S3 refuses a part whose
        # bytes do not hash to it, and the client must send exactly that header.
        params[f"Checksum{algorithm}"] = checksum
    return s3.generate_presigned_url(ClientMethod="upload_part", Params=params, ExpiresIn=LIMITS.url_expiry_seconds)


def _usable_file(req: Request, session_id: str, file_id: str) -> dict:
    item = us.get_file(files_table, session_id, file_id)
    if not item:
        raise _Respond(_error(404, MSG_FILE_NOT_FOUND, req.event))
    return item


def _reopen_failed(req: Request, item: dict) -> dict:
    """An explicit part request on a FAILED file re-opens it (counted as an attempt), within a limit."""
    if item.get("state") != us.FILE_FAILED:
        return item
    if us.to_int(item.get("attempts")) >= us.MAX_FILE_ATTEMPTS:
        raise _Respond(_error(409, MSG_FILE_STATE, req.event, {"state": us.FILE_FAILED, "code": "TOO_MANY_ATTEMPTS"}))
    updated = _reset_failed(item)
    if updated is None:
        raise _Respond(_error(409, MSG_FILE_STATE, req.event))
    return updated


def _reset_failed(item: dict) -> Optional[dict]:
    try:
        return files_table.update_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
            UpdateExpression="SET #state = :pending, s3Creation = :none, updatedAt = :u, "
                             "attempts = if_not_exists(attempts, :zero) + :one REMOVE s3UploadId, creatingAt, #err",
            ConditionExpression="#state = :failed",
            ExpressionAttributeNames={"#state": "state", "#err": "error"},
            ExpressionAttributeValues={":pending": us.FILE_PENDING, ":none": us.CREATION_NONE, ":u": us.iso(),
                                       ":zero": 0, ":one": 1, ":failed": us.FILE_FAILED},
            ReturnValues="ALL_NEW").get("Attributes")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def _selected_parts(model: PartUrlsRequestModel, item: dict) -> Optional[List[int]]:
    """The explicit part numbers a request names, or None for missing mode. Raises ValueError when a
    number is outside the file's parts."""
    count = us.to_int(item["partCount"])
    if model.missing:
        return None
    if model.partNumbers:
        numbers = sorted(set(model.partNumbers))
    else:
        limit = model.count or us.URLS_PER_CALL_DEFAULT
        numbers = list(range(model.fromPart, min(count, model.fromPart + limit - 1) + 1))
    if not numbers or any(n < 1 or n > count for n in numbers):
        raise ValueError("part number out of range")
    return numbers


def _missing_parts(req: Request, item: dict, cursor: int, limit: int,
                   charged: bool = False) -> Tuple[List[int], Optional[int], int, dict]:
    """Parts S3 lacks (or holds at the wrong size), starting at part ``cursor``. Pages ListParts
    (1,000 a page) and cuts at the time budget. Returns (missing part numbers, the part to resume at or
    None when the file is covered, parts present in the pages read, the file item as it now stands: an
    upload S3 no longer knows is forgotten so a new one is created)."""
    count = us.to_int(item["partCount"])
    upload_id = item.get("s3UploadId")

    def all_missing(start: int) -> Tuple[List[int], Optional[int], int, dict]:
        end = min(count, start + limit - 1)
        forgotten = {k: v for k, v in item.items() if k not in ("s3UploadId", "creatingAt")}
        forgotten["s3Creation"] = us.CREATION_NONE if upload_id else item.get("s3Creation", us.CREATION_NONE)
        return list(range(start, end + 1)), (end + 1 if end < count else None), 0, forgotten

    if not upload_id:
        return all_missing(cursor)
    if not charged:
        _charge_list_parts(req, item["uploadId"])
    missing: List[int] = []
    present_total = 0
    position = cursor
    while position <= count and len(missing) < limit and req.remaining() > 4:
        kwargs = {"Bucket": item["stagedBucket"], "Key": item["stagedKey"], "UploadId": upload_id,
                  "MaxParts": us.LIST_PARTS_PAGE_SIZE}
        if position > 1:
            kwargs["PartNumberMarker"] = position - 1
        try:
            response = s3.list_parts(**kwargs)
        except ClientError as error:
            if us.is_no_such_upload(error):
                us.reset_multipart(files_table, item, upload_id)
                return all_missing(position)
            raise
        have = {us.to_int(part["PartNumber"]): us.to_int(part.get("Size")) for part in response.get("Parts", [])}
        present_total += len(have)
        truncated = bool(response.get("IsTruncated"))
        window_end = min(count, us.to_int(response.get("NextPartNumberMarker"))) if truncated else count
        for number in range(position, window_end + 1):
            if len(missing) >= limit:
                break
            if have.get(number) != us.part_length(us.to_int(item["sizeBytes"]), us.to_int(item["partSizeBytes"]),
                                                  number):
                missing.append(number)
            position = number + 1
    return missing, (position if position <= count else None), present_total, item


def part_urls_for_file(req: Request, session_id: str, file_id: str, body: dict):
    session = _load_session(req, session_id, "POST")
    if session.status != us.SESSION_OPEN:
        return _error(409, us.MSG_NOT_OPEN, req.event, {"code": "SESSION_NOT_OPEN", "status": session.status})
    model = parse(body, model=PartUrlsRequestModel)
    _rate_limit(req, "urls", req.user_id, LIMITS.api_calls_per_minute)
    item = _reopen_failed(req, _usable_file(req, session_id, file_id))
    if item.get("state") != us.FILE_PENDING:
        return _error(409, MSG_FILE_STATE, req.event, {"state": item.get("state")})
    if us.to_int(item["partCount"]) == 0:
        return _error(400, "An empty file has no parts; complete it directly", req.event, {"code": "NO_PARTS"})
    try:
        selected = _selected_parts(model, item)
    except ValueError:
        return _error(400, "A part number is outside the file's parts", req.event,
                      {"partCount": us.to_int(item["partCount"])})

    algorithm = _session_checksum_algorithm(session.head)
    checksums = model.partChecksums or {}
    if algorithm:
        if not _checksums_valid(session.head, checksums):
            return _error(400, MSG_PART_CHECKSUM, req.event, {"code": "PART_CHECKSUM_INVALID"})
        if selected is not None and any(n not in checksums for n in selected):
            return _error(400, MSG_PART_CHECKSUM, req.event, {"code": "PART_CHECKSUM_REQUIRED"})

    purpose = f"uploadSessionParts:{session_id}:{file_id}"
    next_token = None
    present = None
    if selected is None:
        cursor = 1
        if model.nextToken:
            cursor = max(1, us.to_int((pagingToken.read_token(model.nextToken, purpose) or {}).get("from"), 1))
        selected, cursor_after, present, item = _missing_parts(req, item, cursor,
                                                               model.count or us.URLS_PER_CALL_DEFAULT)
        if cursor_after:
            next_token = pagingToken.issue_token({"from": cursor_after}, purpose)
    item = _ensure_multipart(req, session.head, item)

    checksum_needed: List[int] = []
    if algorithm:
        # Missing mode picks the parts on the server: a part the client sent no checksum for is named, not signed.
        checksum_needed = [n for n in selected if n not in checksums]
        selected = [n for n in selected if n in checksums]
    urls, left_out = _sign_parts(item, session.head, selected, checksums)
    response = {"fileId": file_id, "urls": urls, "expiresInSeconds": LIMITS.url_expiry_seconds,
                "partCount": us.to_int(item["partCount"]), "partSizeBytes": us.to_int(item["partSizeBytes"])}
    if present is not None:
        response["partsPresent"] = present
    if checksum_needed:
        response["checksumNeeded"] = checksum_needed
    if left_out is not None:
        # The response budget cut the list: the client asks again from the first part left out.
        response["truncated"] = True
        response["remainingPartNumbers"] = [n for n in selected if n >= left_out][:us.URLS_PER_CALL_CAP]
        if model.missing:
            next_token = pagingToken.issue_token({"from": left_out}, purpose)
    if next_token:
        response["nextToken"] = next_token
    if us.CHECKSUM_ALGORITHMS.get(session.head.get("checksumAlgorithm", "")):
        response["checksumAlgorithm"] = session.head["checksumAlgorithm"]
    log_action(req.event, "uploadSessionPartUrls", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id, item_count=len(urls), details={"fileCount": 1})
    return success(body=response)


def _sign_parts(item: dict, head: dict, part_numbers: List[int],
                checksums: Optional[Dict[int, str]] = None) -> Tuple[List[dict], Optional[int]]:
    """Presign the parts, stopping when the serialized size would pass the response budget.
    Returns (rows, first part number left out or None)."""
    rows: List[dict] = []
    used = 1024
    for number in part_numbers:
        url = _presign_part(item, head, item["s3UploadId"], number, (checksums or {}).get(number))
        cost = len(url) + us.URL_ROW_OVERHEAD_BYTES
        if used + cost > us.RESPONSE_BUDGET_BYTES:
            return rows, number
        used += cost
        rows.append({"partNumber": number, "url": url,
                     "contentLength": us.part_length(us.to_int(item["sizeBytes"]), us.to_int(item["partSizeBytes"]),
                                                      number)})
    return rows, None


def part_urls_for_files(req: Request, session_id: str, body: dict):
    session = _load_session(req, session_id, "POST")
    if session.status != us.SESSION_OPEN:
        return _error(409, us.MSG_NOT_OPEN, req.event, {"code": "SESSION_NOT_OPEN", "status": session.status})
    model = parse(body, model=MultiFilePartUrlsRequestModel)
    if _session_checksum_algorithm(session.head):
        for entry in model.files:
            have = entry.partChecksums or {}
            if not _checksums_valid(session.head, have):
                return _error(400, MSG_PART_CHECKSUM, req.event, {"code": "PART_CHECKSUM_INVALID"})
            if any(n not in have for n in (entry.partNumbers or [])):
                return _error(400, MSG_PART_CHECKSUM, req.event, {"code": "PART_CHECKSUM_REQUIRED"})
    _rate_limit(req, "urls", req.user_id, LIMITS.api_calls_per_minute)
    # Missing mode reads ListParts once per such file inside the call. The whole call is charged one
    # per-user and one per-session ListParts token (S4-D8): its size is bounded by the route's own caps
    # (FILES_PER_URL_CALL_CAP files, MULTI_MISSING_PARTS_PER_FILE parts each, TIME_BUDGET_SECONDS).
    if any(entry.missing for entry in model.files):
        _charge_list_parts(req, session_id)

    def prepare(entry):
        try:
            item = us.get_file(files_table, session_id, entry.fileId)
            if not item:
                return entry, None, "notFound", None, None
            if item.get("state") != us.FILE_PENDING:
                return entry, None, "state", None, None
            count = us.to_int(item["partCount"])
            if count == 0:
                return entry, None, "noParts", None, None
            if entry.missing:
                purpose = f"uploadSessionParts:{session_id}:{entry.fileId}"
                start = 1
                if entry.nextToken:
                    start = max(1, us.to_int((pagingToken.read_token(entry.nextToken, purpose) or {}).get("from"), 1))
                selected, cursor_after, present, item = _missing_parts(
                    req, item, start, us.MULTI_MISSING_PARTS_PER_FILE, charged=True)
                if cursor_after is not None and not selected:
                    return entry, None, "retry", None, None  # the time budget ended before S3 was read
                meta = {"partsPresent": present,
                        "nextToken": pagingToken.issue_token({"from": cursor_after}, purpose)
                        if cursor_after else None}
                if not selected:
                    return entry, item, None, [], meta
                return entry, _ensure_multipart(req, session.head, item), None, selected, meta
            if any(n > count for n in entry.partNumbers):
                return entry, None, "partOutOfRange", None, None
            return entry, _ensure_multipart(req, session.head, item), None, sorted(set(entry.partNumbers)), None
        except _Respond:
            return entry, None, "retry", None, None
        except pagingToken.InvalidPagingTokenError:
            return entry, None, "invalidToken", None, None
        except Exception as error:
            logger.warning(f"A part request for one file failed: {type(error).__name__}")
            return entry, None, "error", None, None

    prepared = us.run_parallel(prepare, list(model.files), req.deadline)
    files_out: List[dict] = []
    pending: List[dict] = []
    total_urls = 0
    used = 1024
    for entry, outcome in zip(model.files, prepared):
        if outcome is us.NOT_ATTEMPTED:
            pending.append({"fileId": entry.fileId, "reason": "timeBudget"})
            continue
        _entry, item, problem, selected, meta = outcome
        if problem:
            (pending if problem in ("retry", "error") else files_out).append(
                {"fileId": entry.fileId, "reason": problem} if problem in ("retry", "error")
                else {"fileId": entry.fileId, "error": problem})
            continue
        rows = []
        cut = False
        have = entry.partChecksums or {}
        needed: List[int] = []
        if entry.missing and _session_checksum_algorithm(session.head):
            # Missing mode picks the parts on the server: a part with no checksum sent is named, not signed.
            needed = [n for n in selected if n not in have]
            selected = [n for n in selected if n in have]
        for number in selected:
            url = _presign_part(item, session.head, item["s3UploadId"], number, have.get(number))
            cost = len(url) + us.URL_ROW_OVERHEAD_BYTES
            if used + cost > us.RESPONSE_BUDGET_BYTES:
                cut = True
                break
            used += cost
            rows.append({"partNumber": number, "url": url,
                         "contentLength": us.part_length(us.to_int(item["sizeBytes"]),
                                                          us.to_int(item["partSizeBytes"]), number)})
        total_urls += len(rows)
        files_out.append({"fileId": entry.fileId, "urls": rows, "partSizeBytes": us.to_int(item["partSizeBytes"]),
                          "partCount": us.to_int(item["partCount"]),
                          **({"partsPresent": meta["partsPresent"]} if meta else {}),
                          **({"nextToken": meta["nextToken"]} if meta and meta["nextToken"] else {}),
                          **({"truncated": True} if cut else {}),
                          **({"checksumNeeded": needed} if needed else {})})
    response = {"files": files_out, "pending": pending, "expiresInSeconds": LIMITS.url_expiry_seconds}
    log_action(req.event, "uploadSessionPartUrls", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id, item_count=total_urls, details={"fileCount": len(files_out)})
    return success(body=response)


# ---------------------------------------------------------------------------
# 8, 9. File complete
# ---------------------------------------------------------------------------

def _complete_file(req: Request, session: Session, item: dict, queue_large: bool = True,
                   charged: bool = False) -> Tuple[int, dict]:
    """Complete one file's multipart upload into staging and mark it UPLOADED. Returns (http status,
    file result). Statuses: 200 completed, 202 queued, 409 parts missing, 422 a part or the total does
    not match what was declared (the upload is aborted and the file FAILED), 404. ``charged`` is True when
    the caller already charged the ListParts rate tokens for this call (the batch route does, once)."""
    head = session.head
    state = item.get("state")
    base = {"fileId": item["fileId"]}
    if state in us.FILE_READY_STATES:
        return 200, {**base, "state": state, "status": "completed"}
    if state != us.FILE_PENDING:
        return 409, {**base, "state": state, "status": "notCompletable"}

    size = us.to_int(item["sizeBytes"])
    count = us.to_int(item["partCount"])
    if count == 0:
        moved = us.transition_file(files_table, item["uploadId"], item["fileId"], (us.FILE_PENDING,),
                                   us.FILE_UPLOADED, {"uploadedAt": us.iso()})
        _bump(head, "filesUploaded", 1 if moved else 0)
        return 200, {**base, "state": us.FILE_UPLOADED, "status": "completed"}

    large = size > us.SYNC_COMPLETE_MAX_BYTES or count > us.SYNC_COMPLETE_MAX_PARTS
    if large and queue_large:
        us.transition_file(files_table, item["uploadId"], item["fileId"], (us.FILE_PENDING,), us.FILE_PENDING,
                           {"completeQueuedAt": us.iso()})
        if _enqueue({"type": us.MESSAGE_COMPLETE_FILE, "uploadId": item["uploadId"], "fileId": item["fileId"]}):
            return 202, {**base, "state": us.FILE_PENDING, "status": "queued"}
        return 503, {**base, "state": us.FILE_PENDING, "status": "retry"}

    def limits_before_listing() -> None:
        if not charged:
            _charge_list_parts(req, item["uploadId"])

    # The part check and the completion are shared with the finaliser's completeFile message.
    return complete_staged_file(s3, uploads_table, files_table, head, item, req.deadline, limits_before_listing)


def _bump(head: dict, counter: str, delta: int) -> None:
    """Advisory per-state counter on the head (settle recounts by counting file items)."""
    bump(uploads_table, head, counter, delta)


def complete_file(req: Request, session_id: str, file_id: str):
    session = _load_session(req, session_id, "POST")
    if session.status != us.SESSION_OPEN:
        return _error(409, us.MSG_NOT_OPEN, req.event, {"code": "SESSION_NOT_OPEN", "status": session.status})
    _rate_limit(req, "complete", req.user_id, LIMITS.api_calls_per_minute)
    item = _usable_file(req, session_id, file_id)
    status, result = _complete_file(req, session, item)
    if status == 200 and session.head.get("completionMode") == us.COMPLETION_MODE_AUTO_MOVE \
            and result.get("state") == us.FILE_UPLOADED:
        _enqueue_moves(session_id, [file_id])
    log_action(req.event, "uploadSessionFileComplete", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id, file_path=item.get("relativeKey"),
              outcome="success" if status in (200, 202) else "failed",
              **({} if status in (200, 202) else {"reason": result.get("status", "conflict")}))
    return _file_response(status, result, req.event)


def _file_response(status: int, result: dict, event):
    if status in (200, 202):
        return success(status_code=status, body=result)
    headers = {"Retry-After": "2"} if status == 503 else None
    return _error(status, result.get("status", "conflict"), event, result, headers)


def complete_files(req: Request, session_id: str, body: dict):
    session = _load_session(req, session_id, "POST")
    if session.status != us.SESSION_OPEN:
        return _error(409, us.MSG_NOT_OPEN, req.event, {"code": "SESSION_NOT_OPEN", "status": session.status})
    model = parse(body, model=BatchFileCompleteRequestModel)
    _rate_limit(req, "complete", req.user_id, LIMITS.api_calls_per_minute)
    # One ListParts charge for the whole call (S2-D7): its size is bounded by maxFilesPerBatchComplete.
    _charge_list_parts(req, session_id)

    def one(file_id: str):
        try:
            item = us.get_file(files_table, session_id, file_id)
            if not item:
                return {"fileId": file_id, "status": "notFound"}
            status, result = _complete_file(req, session, item, charged=True)
            return {**result, "httpStatus": status}
        except _Respond:
            return {"fileId": file_id, "status": "retry"}
        except Exception as error:
            logger.warning(f"A file completion failed: {type(error).__name__}")
            return {"fileId": file_id, "status": "error"}

    outcomes = us.run_parallel(one, list(dict.fromkeys(model.fileIds)), req.deadline, threads=8)
    results = [({"fileId": fid, "status": "pending"} if out is us.NOT_ATTEMPTED else out)
               for fid, out in zip(dict.fromkeys(model.fileIds), outcomes)]
    if session.head.get("completionMode") == us.COMPLETION_MODE_AUTO_MOVE:
        ready = [r["fileId"] for r in results if r.get("state") == us.FILE_UPLOADED and r.get("status") == "completed"]
        _enqueue_moves(session_id, ready)
    log_action(req.event, "uploadSessionFileComplete", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id, item_count=len(results))
    body = {"files": results}
    _guard_size(body)
    return success(body=body)


# ---------------------------------------------------------------------------
# 10. Session complete
# ---------------------------------------------------------------------------

def _skip_unfinished(req: Request, session_id: str) -> bool:
    """skipFailed: skip every file that is still PENDING or FAILED (its multipart upload aborted, its
    staged object deleted). Bounded; returns True when every such file was handled. A repeat call
    continues."""
    start = None
    while True:
        items, start = us.query_files_page(files_table, session_id, start, 200, deadline=req.deadline,
                                           consistent=True)
        todo = [i for i in items if i.get("state") in (us.FILE_PENDING, us.FILE_FAILED)]

        def skip(item):
            if not us.cleanup_file_item(s3, item):
                return False
            us.transition_file(files_table, item["uploadId"], item["fileId"], (us.FILE_PENDING, us.FILE_FAILED),
                               us.FILE_SKIPPED, {"expiresAt": us.now_epoch() + us.CANCELLED_ITEM_TTL_SECONDS})
            return True

        for ok in us.run_parallel(skip, todo, req.deadline, threads=8):
            if ok is us.NOT_ATTEMPTED or ok is False:
                return False
        if start is None:
            return True
        if time.monotonic() > req.deadline:
            return False


def complete_session(req: Request, session_id: str, body: dict):
    session = _load_session(req, session_id, "POST")
    model = parse(body or {}, model=CompleteSessionRequestModel)
    head = session.head
    if session.status == us.SESSION_COMPLETING:
        return success(status_code=202, body={"uploadId": session_id, "status": us.SESSION_COMPLETING})
    if session.status in (us.SESSION_CANCELLED, us.SESSION_EXPIRING, us.SESSION_FAILED):
        # A client that reads only the HTTP code must not take "complete after cancel" for a success.
        return _error(409, us.MSG_NOT_OPEN, req.event,
                      {"code": "SESSION_NOT_OPEN", "status": us.effective_status(head)})
    if session.status != us.SESSION_OPEN:
        return success(body={"uploadId": session_id, "status": us.effective_status(head)})
    _rate_limit(req, "complete", req.user_id, LIMITS.api_calls_per_minute)

    if model.skipFailed and not _skip_unfinished(req, session_id):
        return _error(409, "Some files could not be skipped within the time limit. Repeat the call.", req.event,
                      {"code": "RETRY"}, {"Retry-After": "2"})
    counts, complete = us.count_file_states(files_table, session_id, req.deadline)
    if not complete:
        return _error(409, "The session has too many files to check within the time limit. Repeat the call.",
                      req.event, {"code": "RETRY"}, {"Retry-After": "5"})
    total = sum(counts.values())
    unfinished = counts.get(us.FILE_PENDING, 0)
    failed = counts.get(us.FILE_FAILED, 0)
    if total == 0:
        return _error(409, "The session has no files", req.event, {"code": "NO_FILES"})
    if (unfinished or failed) and not model.skipFailed:
        return _error(409, "Some files are not uploaded or failed", req.event,
                      {"code": "FILES_NOT_READY", "counts": {"pending": unfinished, "failed": failed,
                                                             "uploaded": counts.get(us.FILE_UPLOADED, 0) +
                                                             counts.get(us.FILE_MOVING, 0) + counts.get(us.FILE_DONE, 0),
                                                             "skipped": counts.get(us.FILE_SKIPPED, 0)}})
    claimed = us.set_head_status(uploads_table, head, us.SESSION_COMPLETING, (us.SESSION_OPEN,),
                                 {"skipFailed": model.skipFailed, "completingAt": us.iso(),
                                  "completingEpoch": us.now_epoch(), "movesRequestedEpoch": us.now_epoch()})
    if claimed is None:
        current = us.get_head(uploads_table, session_id) or head
        return success(status_code=202 if current.get("status") == us.SESSION_COMPLETING else 200,
                       body={"uploadId": session_id, "status": us.effective_status(current)})
    if not _enqueue({"type": us.MESSAGE_MOVE_RANGE, "uploadId": session_id, "afterFileId": "",
                     "limit": us.MOVE_RANGE_LIMIT}):
        # Nothing will move the files: give the session back so the call can be repeated.
        us.set_head_status(uploads_table, head, us.SESSION_OPEN, (us.SESSION_COMPLETING,), remove=("completingAt",))
        return _error(503, us.MSG_RATE_UNAVAILABLE, req.event, headers={"Retry-After": "5"})
    # A delayed look at the session: it re-drives the moves when no message is left to do it, and it
    # schedules its own successor, so the chain lasts until the session settles.
    _enqueue({"type": us.MESSAGE_SETTLE, "uploadId": session_id, "recheck": True}, us.SETTLE_RECHECK_DELAY_SECONDS)
    log_action(req.event, "uploadSessionComplete", database_id=head["databaseId"], asset_id=head["assetId"],
              entity_id=session_id, file_count=total, changes={"skipFailed": model.skipFailed,
                                                               "completionMode": head.get("completionMode")})
    return success(status_code=202, body={"uploadId": session_id, "status": us.SESSION_COMPLETING,
                                          "counts": {k.lower(): v for k, v in counts.items()}})


# ---------------------------------------------------------------------------
# 11. Cancel
# ---------------------------------------------------------------------------

def cancel_session(req: Request, session_id: str):
    # Tier-1 (already checked) plus requester only: a caller whose asset access was revoked may still
    # free their storage.
    session = _load_session(req, session_id, None, allow_expired=True, require_asset=False)
    head = session.head
    status = head.get("status")
    if status in (us.SESSION_COMPLETED, us.SESSION_COMPLETED_WITH_ERRORS, us.SESSION_FAILED, us.SESSION_EXPIRED):
        return success(status_code=202, body={"uploadId": session_id, "status": status})
    if status == us.SESSION_COMPLETING:
        # Files are moving into the asset; a cancel now would report a clean end while some files had landed.
        return _error(409, "The session is moving its files into the asset. Try again when it has finished.",
                      req.event, {"code": "SESSION_COMPLETING", "status": us.SESSION_COMPLETING})
    if status == us.SESSION_OPEN:
        changed = us.set_head_status(uploads_table, head, us.SESSION_CANCELLED, (us.SESSION_OPEN,),
                                     {"cancelledAt": us.iso(), "cancelledEpoch": us.now_epoch(),
                                      "cancelledReason": us.CANCEL_REASON_USER})
        if changed is None:
            head = us.get_head(uploads_table, session_id) or head
    deadline = min(req.deadline, time.monotonic() + 14)
    final = us.FILE_EXPIRED if status in (us.SESSION_EXPIRING,) else us.FILE_CANCELLED
    _cleaned, failed, finished = us.cleanup_files(files_table, s3, session_id, final, deadline)
    if status == us.SESSION_EXPIRING:
        _reconcile_expired(req, head)
    else:
        if finished and not failed:
            # Every multipart upload is aborted and every staged object removed: the cap slot is free now. The
            # delayed second pass below still re-checks (an abort can race parts in flight) but no longer
            # holds the user's slot. A cancel that did not finish keeps the slot until a later pass verifies.
            us.mark_cleanup_verified(uploads_table, head)
        # The second pass: an abort can race parts still in flight, so it is repeated after a delay.
        _enqueue({"type": us.MESSAGE_CLEANUP_CHECK, "uploadId": session_id}, us.CLEANUP_CHECK_DELAY_SECONDS)
    log_action(req.event, "uploadSessionCancel", database_id=head.get("databaseId"), asset_id=head.get("assetId"),
              entity_id=session_id, changes={"status": us.SESSION_CANCELLED})
    return success(status_code=202, body={"uploadId": session_id,
                                          "status": us.SESSION_CANCELLED if status != us.SESSION_EXPIRING else status,
                                          "cleanup": "complete" if finished else "continuing"})


# ---------------------------------------------------------------------------
# 12. Skip a file
# ---------------------------------------------------------------------------

def skip_file(req: Request, session_id: str, file_id: str):
    session = _load_session(req, session_id, "POST")
    if session.status != us.SESSION_OPEN:
        return _error(409, us.MSG_NOT_OPEN, req.event, {"code": "SESSION_NOT_OPEN", "status": session.status})
    item = _usable_file(req, session_id, file_id)
    state = item.get("state")
    if state == us.FILE_SKIPPED:
        # A repeat finishes a cleanup an earlier call could not complete.
        if not us.cleanup_file_item(s3, item):
            return _error(503, "The file could not be cleaned up. Retry shortly.", req.event,
                          headers={"Retry-After": "5"})
        return success(status_code=202, body={"fileId": file_id, "state": state})
    if state == us.FILE_CANCELLED:
        return success(status_code=202, body={"fileId": file_id, "state": state})
    if state not in (us.FILE_PENDING, us.FILE_UPLOADED, us.FILE_FAILED):
        return _error(409, MSG_FILE_STATE, req.event, {"state": state})
    # The conditional state write comes first: a file the finaliser claimed in the meantime refuses the
    # skip (409) with its staged object untouched. The cleanup follows and a repeated call finishes it.
    moved = us.transition_file(files_table, session_id, file_id, (us.FILE_PENDING, us.FILE_UPLOADED, us.FILE_FAILED),
                               us.FILE_SKIPPED, {"expiresAt": us.now_epoch() + us.CANCELLED_ITEM_TTL_SECONDS})
    if moved is None:
        return _error(409, MSG_FILE_STATE, req.event)
    if not us.cleanup_file_item(s3, item):
        return _error(503, "The file could not be cleaned up. Retry shortly.", req.event, headers={"Retry-After": "5"})
    _bump(session.head, "filesSkipped", 1)
    log_action(req.event, "uploadSessionFileSkip", database_id=session.head["databaseId"], asset_id=session.head["assetId"],
              entity_id=session_id, file_path=item.get("relativeKey"))
    return success(status_code=202, body={"fileId": file_id, "state": us.FILE_SKIPPED})


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

def _json_body(event) -> dict:
    raw = event.get("body")
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise VAMSGeneralErrorResponse("Invalid JSON in request body", status_code=400)
    if not isinstance(value, dict):
        raise VAMSGeneralErrorResponse("Request body cannot be parsed", status_code=400)
    return value


def _dispatch(req: Request, method: str, path: str):
    event = req.event
    if API_UPLOAD_SESSIONS.matches(path):
        if method == "POST":
            return create_session(req, _json_body(event))
        if method == "GET":
            return list_sessions(req, event.get("queryStringParameters") or {})
    # Literal routes before parameterised ones: /files/complete is a route, never a fileId.
    elif API_UPLOAD_SESSION_PART_URLS.matches(path):
        if method == "POST":
            return part_urls_for_files(req, _checked_session_id(req), _json_body(event))
    elif API_UPLOAD_SESSION_COMPLETE.matches(path):
        if method == "POST":
            return complete_session(req, _checked_session_id(req), _json_body(event))
    elif API_UPLOAD_SESSION_FILES_COMPLETE.matches(path):
        if method == "POST":
            return complete_files(req, _checked_session_id(req), _json_body(event))
    elif API_UPLOAD_SESSION_FILES.matches(path):
        if method == "POST":
            return register_files(req, _checked_session_id(req), _json_body(event))
        if method == "GET":
            return list_files(req, _checked_session_id(req), event.get("queryStringParameters") or {})
    elif API_UPLOAD_SESSION_FILE_PART_URLS.matches(path):
        if method == "POST":
            return part_urls_for_file(req, _checked_session_id(req), _checked_file_id(req), _json_body(event))
    elif API_UPLOAD_SESSION_FILE_COMPLETE.matches(path):
        if method == "POST":
            return complete_file(req, _checked_session_id(req), _checked_file_id(req))
    elif API_UPLOAD_SESSION_FILE_SKIP.matches(path):
        if method == "POST":
            return skip_file(req, _checked_session_id(req), _checked_file_id(req))
    elif API_UPLOAD_SESSION_CANCEL.matches(path):
        if method == "POST":
            return cancel_session(req, _checked_session_id(req))
    elif API_UPLOAD_SESSION.matches(path):
        if method == "GET":
            return get_session(req, _checked_session_id(req))
    return validation_error(body={"message": "Method not allowed"}, event=event)


def _checked_session_id(req: Request) -> str:
    session_id = _session_id(req.event)
    if not us.SESSION_ID_REGEX.match(session_id):
        # A malformed id cannot name a session: the same answer as a session that does not exist.
        raise _Respond(_not_found(req.event))
    return session_id


def _checked_file_id(req: Request) -> str:
    file_id = _file_id(req.event)
    if not us.FILE_ID_REGEX.match(file_id):
        raise _Respond(_error(404, MSG_FILE_NOT_FOUND, req.event))
    return file_id


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    claims_and_roles = request_to_claims(event)
    try:
        method = event["requestContext"]["http"]["method"]
        path = event["requestContext"]["http"]["path"]
        # Fail closed: with no authenticated identity no authorization can be evaluated.
        if len(claims_and_roles["tokens"]) == 0:
            return authorization_error()
        pagingToken.bind_request(event, claims_and_roles)
        req = Request(event, claims_and_roles)
        if not req.casbin.enforceAPI(event):
            return authorization_error()
        _rate_limit(req, "api", req.user_id, LIMITS.api_calls_per_minute)
        return _dispatch(req, method, path)
    except _Respond as stop:
        return stop.response
    except ValidationError as error:
        logger.exception("Validation error")
        return validation_error(body={"message": validation_error_message(error)}, event=event)
    except pagingToken.InvalidPagingTokenError as error:
        return general_error(status_code=400, body={"message": error.user_message}, event=event)
    except BucketNotConnectedError as error:
        return bucket_not_connected_error(error, event)
    except StorageAccessDeniedError:
        return general_error(status_code=403, body={"message": STORAGE_ACCESS_DENIED_MESSAGE}, event=event)
    except VAMSGeneralErrorResponse as error:
        logger.warning(f"VAMS error: {error}")
        return general_error(status_code=getattr(error, "status_code", 400),
                             body={"message": getattr(error, "user_message", str(error))}, event=event)
    except Exception as error:
        logger.exception(f"Internal error: {type(error).__name__}")
        return internal_error(event=event)
    finally:
        pagingToken.clear_binding()
