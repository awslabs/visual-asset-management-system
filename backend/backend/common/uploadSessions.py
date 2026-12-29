# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resumable upload sessions: records, limits, state rules and the cleanup of their S3 state (#1528).

A session is one resumable upload request for one asset. Its head record lives in the asset uploads
table (key ``uploadId`` + ``assetId``) and marks itself ``resumable: true`` with ``files: []``, so a
code version that does not know sessions refuses every key against the empty list. One item per file
lives in the session files table (``UploadSessionFilesStorageTable``: PK ``uploadId``, SK ``fileId``,
TTL ``expiresAt``, stream with the old image).

This module holds what the session routes (``handlers/assets/uploadSessionService.py``), the stream
cleanup function (``handlers/assets/uploadSessionCleanup.py``) and the asset delete and archive paths
share: the names of states and limits, the derivation of ids and part sizes, the record builders, the
conditional writes, and the cleanup of a file's multipart upload and staged object. It builds no AWS
client and reads no table at import: every table handle and S3 client is passed in, as in
``common/uploadStatus.py``. Nothing here logs a presigned URL, an S3 upload id or a token.

Time fields (spec decision 8): ``sessionExpiresAt`` is the logical expiry, enforced in code on every
call; ``expiresAt`` is the DynamoDB time-to-live attribute, the logical expiry plus a seven-day grace,
so a record outlives the cleanup of its S3 state.
"""

import base64
import hashlib
import math
import os
import re
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError

from customLogging.logger import safeLogger

logger = safeLogger()

# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

# Session states (head ``status``).
SESSION_OPEN = "OPEN"
SESSION_COMPLETING = "COMPLETING"
SESSION_COMPLETED = "COMPLETED"
SESSION_COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
SESSION_FAILED = "FAILED"
SESSION_CANCELLED = "CANCELLED"
SESSION_EXPIRING = "EXPIRING"
SESSION_EXPIRED = "EXPIRED"
SESSION_STATES = (SESSION_OPEN, SESSION_COMPLETING, SESSION_COMPLETED, SESSION_COMPLETED_WITH_ERRORS,
                  SESSION_FAILED, SESSION_CANCELLED, SESSION_EXPIRING, SESSION_EXPIRED)
# The session is over: nothing more is uploaded, completed or moved for it.
SESSION_TERMINAL_STATES = (SESSION_COMPLETED, SESSION_COMPLETED_WITH_ERRORS, SESSION_FAILED,
                           SESSION_CANCELLED, SESSION_EXPIRED)

# File states (file item ``state``).
FILE_PENDING = "PENDING"
FILE_UPLOADED = "UPLOADED"
FILE_MOVING = "MOVING"
FILE_DONE = "DONE"
FILE_FAILED = "FAILED"
FILE_SKIPPED = "SKIPPED"
FILE_CANCELLED = "CANCELLED"
FILE_EXPIRED = "EXPIRED"
FILE_STATES = (FILE_PENDING, FILE_UPLOADED, FILE_MOVING, FILE_DONE, FILE_FAILED, FILE_SKIPPED,
               FILE_CANCELLED, FILE_EXPIRED)
FILE_TERMINAL_STATES = (FILE_DONE, FILE_FAILED, FILE_SKIPPED, FILE_CANCELLED, FILE_EXPIRED)
# A file that is staged and verified, or already landed.
FILE_READY_STATES = (FILE_UPLOADED, FILE_MOVING, FILE_DONE)

# How multipart creation of a file stands (``s3Creation``).
CREATION_NONE = "none"
CREATION_CREATING = "creating"
CREATION_CREATED = "created"
# A claim older than this is taken over by the next caller (the claimant's Lambda died).
CREATION_CLAIM_STALE_SECONDS = 60

COMPLETION_MODE_AUTO_MOVE = "autoMove"
COMPLETION_MODE_HOLD = "holdUntilComplete"
COMPLETION_MODES = (COMPLETION_MODE_AUTO_MOVE, COMPLETION_MODE_HOLD)

CHECKSUM_NONE = "none"
# Client-facing algorithm name -> the S3 ChecksumAlgorithm value.
CHECKSUM_ALGORITHMS = {"CRC32C": "CRC32C", "SHA-256": "SHA256"}
# S3 ChecksumAlgorithm value -> the byte length of that checksum (its base64 form is sent by clients).
CHECKSUM_BYTE_LENGTHS = {"CRC32C": 4, "SHA256": 32}


def is_valid_part_checksum(algorithm: str, value: Any) -> bool:
    """True when ``value`` is the standard base64 form of a checksum of the S3 ``algorithm`` (SHA256 or
    CRC32C): canonical padding, exact byte length, no stray characters."""
    expected = CHECKSUM_BYTE_LENGTHS.get(algorithm)
    if not expected or not isinstance(value, str) or len(value) > 64:
        return False
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return False
    return len(raw) == expected and base64.b64encode(raw).decode("ascii") == value


# The marker of a head record and of rate-limit counter items in the uploads table.
HEAD_MARKER = "resumable"
SESSION_VERSION = 1
RATE_LIMIT_SORT_KEY = "VAMS#RATELIMIT"
# The session counters spread over this many sort keys (``VAMS#RATELIMIT#00`` to ``#15``). The uploads table's
# AssetIdGSI has the sort key attribute ``assetId`` as its hash key, so one shared value would put every
# counter write of every user on one index partition. The legacy limiter keeps RATE_LIMIT_SORT_KEY unchanged.
RATE_LIMIT_SHARDS = 16
RATE_LIMIT_SHARD_PREFIX = RATE_LIMIT_SORT_KEY + "#"
RATE_LIMIT_ITEM_TTL_SECONDS = 4000  # an hour bucket plus slack; removed by the table's TTL

# Messages on the finaliser queue (schema version 1). The consumer is handlers/assets/uploadSessionFinaliser.py.
MESSAGE_VERSION = 1
MESSAGE_MOVE_RANGE = "moveRange"          # {v, type, uploadId, afterFileId, limit}
MESSAGE_MOVE_FILES = "moveFiles"          # {v, type, uploadId, fileIds[<=50]}
MESSAGE_COMPLETE_FILE = "completeFile"    # {v, type, uploadId, fileId, round?}: the multipart completion of a large file
MESSAGE_CLEANUP_CHECK = "cleanupCheck"    # {v, type, uploadId}: delayed second abort pass of a cancelled session
MESSAGE_SETTLE = "settle"                 # {v, type, uploadId}: settle the session (the copy engine finished a file)
MOVE_RANGE_LIMIT = 50
CLEANUP_CHECK_DELAY_SECONDS = 900
# A COMPLETING session read after this long without a new request for its moves is asked to move again.
STUCK_SESSION_SECONDS = 15 * 60
# A COMPLETING session is looked at again this often by a delayed `settle` message (the SQS maximum delay), so a
# lost or dead-lettered move message is replaced by a surviving one and no staged file waits for a reader.
SETTLE_RECHECK_DELAY_SECONDS = 900
# The failed files a session view names (the rest are paged through the files route).
FAILED_FILES_IN_VIEW = 20

# ---------------------------------------------------------------------------
# Limits (spec sections 10 and 12)
# ---------------------------------------------------------------------------

MIB = 1024 * 1024
GIB = 1024 * MIB
TIB = 1024 * GIB

S3_MAX_PARTS = 10000
S3_MIN_PART_BYTES = 5 * MIB
S3_MAX_PART_BYTES = 5 * GIB
S3_MAX_OBJECT_BYTES = 5 * TIB
# The server never plans more than this many parts for a file, so the 10,000-part limit keeps headroom.
PLANNED_MAX_PARTS = 9000

REGISTER_FILES_DEFAULT = 100
REGISTER_FILES_CAP = 200
URLS_PER_CALL_DEFAULT = 500
URLS_PER_CALL_CAP = 1000
FILES_PER_URL_CALL_CAP = 200
# missing mode on the several-files route: parts listed per file in one call (the route is for small files;
# a file with more missing parts continues on the one-file route).
MULTI_MISSING_PARTS_PER_FILE = 25
FILE_LIST_PAGE_DEFAULT = 200
FILE_LIST_PAGE_CAP = 500
SESSION_LIST_PAGE_DEFAULT = 50
SESSION_LIST_PAGE_CAP = 200
BATCH_COMPLETE_DEFAULT = 100
BATCH_COMPLETE_CAP = 200
# File-complete runs inline only for files within both bounds; larger ones are queued (202).
SYNC_COMPLETE_MAX_BYTES = GIB
SYNC_COMPLETE_MAX_PARTS = 1000
LIST_PARTS_PAGE_SIZE = 1000
# Pages of ListParts one call reads at most (10 pages is a 10,000-part file).
LIST_PARTS_MAX_PAGES = 10
REGISTER_THREADS = 16
# A route stops starting work at this many seconds into the 29 s API limit and answers what it has.
TIME_BUDGET_SECONDS = 20.0
# Serialized response budget. The Lambda limit is 6 MiB; this leaves room for the envelope.
RESPONSE_BUDGET_BYTES = 5 * MIB
# Bytes a part row adds besides its URL: the JSON wrapping, part number and content length.
URL_ROW_OVERHEAD_BYTES = 160
# Expired sessions of the caller one create or list call reconciles.
OPPORTUNISTIC_RECONCILE_MAX = 5
# Resume attempts of a FAILED file (an explicit part-URL request re-opens it).
MAX_FILE_ATTEMPTS = 5
# A cancelled session holds its cap slot until its cleanup is verified, or this long after the cancel.
CANCEL_SLOT_RELEASE_SECONDS = 30 * 60
TTL_GRACE_DAYS = 7
# Cancelled and skipped file items vanish (TTL) about an hour after the cancel; the stream function
# then re-checks their S3 state.
CANCELLED_ITEM_TTL_SECONDS = 3600

# Why a session was cancelled, stored on the head as cancelledReason. The session view returns only
# CANCEL_REASONS_RETURNED: a session whose asset was archived or deleted answers the generic 404 (the
# caller can no longer read the asset), so assetRemoved stays internal.
CANCEL_REASON_USER = "userCancelled"
CANCEL_REASON_ASSET_REMOVED = "assetRemoved"
CANCEL_REASONS_RETURNED = (CANCEL_REASON_USER,)
# A session whose asset was removed keeps its head this long after the cancel, so the finaliser's cleanup
# message finds it (it retries until the S3 state is clean); then DynamoDB removes the head.
ASSET_REMOVED_HEAD_TTL_SECONDS = 6 * 3600
# Open sessions are counted from the user's recent heads only: a session is never older than its
# expiry, and a cancelled one only a day.
OPEN_COUNT_PAGES_MAX = 20

SESSION_ID_REGEX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FILE_ID_REGEX = re.compile(r"^[a-z2-7]{26}$")
CLIENT_FILE_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Namespace of the deterministic session ids of a create call that carries a clientRequestId.
_SESSION_ID_NAMESPACE = uuid.UUID("5f0b2d3e-7c7a-4b0e-9b52-0c6f3a1e8d11")

# Generic client messages (backend Rule 11: no request input is echoed back).
MSG_NOT_FOUND = "Upload session not found"
MSG_EXPIRED = "The upload session has expired"
MSG_NOT_OPEN = "The upload session is not open"
MSG_LIMIT_REACHED = "The limit of open upload sessions was reached"
MSG_DISABLED = "Upload sessions are not available"
MSG_RATE_LIMITED = "Too many requests. Retry shortly."
MSG_RATE_UNAVAILABLE = "Upload sessions are temporarily unavailable. Retry shortly."


@dataclass(frozen=True)
class SessionLimits:
    """The limits of this deployment (app.uploadSessions.*), read from the Lambda environment."""

    expiry_days: int = 7
    max_open_sessions_per_user: int = 25
    default_part_size_mib: int = 32
    max_files_per_session: int = 10000
    max_session_bytes: int = 10240 * GIB
    max_open_bytes_per_user: int = 51200 * GIB
    url_expiry_seconds: int = 3600
    client_requests_per_second: int = 5
    move_max_concurrency: int = 10

    @property
    def default_part_size_bytes(self) -> int:
        return self.default_part_size_mib * MIB

    @property
    def api_calls_per_minute(self) -> int:
        """Calls one user may make a minute: twice what the advertised client rate adds up to."""
        return max(120, self.client_requests_per_second * 60 * 2)

    @staticmethod
    def from_env(env=None) -> "SessionLimits":
        env = os.environ if env is None else env
        defaults = SessionLimits()

        def number(name: str, default: int, scale: int = 1) -> int:
            try:
                value = int(env.get(name, ""))
            except (TypeError, ValueError):
                return default * scale
            return value * scale if value > 0 else default * scale

        return SessionLimits(
            expiry_days=number("UPLOAD_SESSIONS_EXPIRY_DAYS", defaults.expiry_days),
            max_open_sessions_per_user=number("UPLOAD_SESSIONS_MAX_OPEN_SESSIONS_PER_USER",
                                              defaults.max_open_sessions_per_user),
            default_part_size_mib=number("UPLOAD_SESSIONS_DEFAULT_PART_SIZE_MIB", defaults.default_part_size_mib),
            max_files_per_session=number("UPLOAD_SESSIONS_MAX_FILES_PER_SESSION", defaults.max_files_per_session),
            max_session_bytes=number("UPLOAD_SESSIONS_MAX_SESSION_BYTES_GIB", defaults.max_session_bytes // GIB, GIB),
            max_open_bytes_per_user=number("UPLOAD_SESSIONS_MAX_OPEN_BYTES_PER_USER_GIB",
                                           defaults.max_open_bytes_per_user // GIB, GIB),
            url_expiry_seconds=number("UPLOAD_SESSIONS_URL_EXPIRY_SECONDS", defaults.url_expiry_seconds),
            client_requests_per_second=number("UPLOAD_SESSIONS_CLIENT_REQUESTS_PER_SECOND",
                                              defaults.client_requests_per_second),
            move_max_concurrency=number("UPLOAD_SESSIONS_MOVE_MAX_CONCURRENCY", defaults.move_max_concurrency),
        )

    def advertised(self) -> Dict[str, Any]:
        """The limits a client learns from the create-session response and /secure-config."""
        return {
            "maxFilesPerRegisterCall": REGISTER_FILES_DEFAULT,
            "maxUrlsPerCall": URLS_PER_CALL_DEFAULT,
            "maxFilesPerBatchComplete": BATCH_COMPLETE_DEFAULT,
            "fileListPageSize": FILE_LIST_PAGE_DEFAULT,
            "fileListMaxPageSize": FILE_LIST_PAGE_CAP,
            "sessionListPageSize": SESSION_LIST_PAGE_DEFAULT,
            "maxFilesPerSession": self.max_files_per_session,
            "maxSessionBytes": self.max_session_bytes,
            "maxOpenSessionsPerUser": self.max_open_sessions_per_user,
            "clientRequestsPerSecond": self.client_requests_per_second,
            "urlExpirySeconds": self.url_expiry_seconds,
            "defaultPartSizeBytes": self.default_part_size_bytes,
            "minPartSizeBytes": S3_MIN_PART_BYTES,
            "maxPartsPerFile": S3_MAX_PARTS,
            "syncFileCompleteMaxBytes": SYNC_COMPLETE_MAX_BYTES,
            "expiryDays": self.expiry_days,
        }


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------

def now_epoch() -> int:
    return int(time.time())


def iso(epoch: Optional[float] = None) -> str:
    moment = datetime.fromtimestamp(epoch if epoch is not None else time.time(), tz=timezone.utc)
    return moment.isoformat()


def session_expires_at(created_epoch: int, expiry_days: int) -> int:
    """The logical expiry (epoch seconds): absolute, never extended."""
    return int(created_epoch + expiry_days * 86400)


def ttl_expires_at(logical_epoch: int) -> int:
    """The time-to-live attribute: the logical expiry plus the grace period."""
    return int(logical_epoch + TTL_GRACE_DAYS * 86400)


def to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, Decimal):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_expired(head: dict, now: Optional[int] = None) -> bool:
    """Whether the head's logical expiry has passed. A missing or unreadable value counts as expired."""
    expires = to_int(head.get("sessionExpiresAt"), 0)
    return expires <= (now_epoch() if now is None else now)


# ---------------------------------------------------------------------------
# Ids and part arithmetic
# ---------------------------------------------------------------------------

def new_session_id(user_id: str, database_id: str, asset_id: str, client_request_id: Optional[str] = None) -> str:
    """A fresh uuid4, or, for a create call that carries a clientRequestId, the same id every time for
    the same caller, asset and request id, so a retried create returns the session it made."""
    if client_request_id:
        return str(uuid.uuid5(_SESSION_ID_NAMESPACE, f"{user_id}\x00{database_id}\x00{asset_id}\x00{client_request_id}"))
    return str(uuid.uuid4())


def derive_file_id(final_key: str) -> str:
    """The server-derived id of a session file: 26 lowercase base32 characters of the SHA-256 of the
    file's final S3 key (decision 12). The same key always gives the same id, so registering a file
    twice is idempotent, and no client-sent value is ever used as a key or can collide with a route word."""
    digest = hashlib.sha256(final_key.encode("utf-8")).digest()
    return base64.b32encode(digest).decode("ascii").lower().rstrip("=")[:26]


def compute_part_size(size_bytes: int, requested: Optional[int], default_part_size_bytes: int) -> int:
    """The part size of a file (decision 6): the requested or default size, raised to whole MiB so the
    file needs at most PLANNED_MAX_PARTS parts, and never under the S3 minimum or over its maximum."""
    wanted = requested if requested else default_part_size_bytes
    wanted = max(int(wanted), S3_MIN_PART_BYTES)
    needed = math.ceil(max(size_bytes, 0) / PLANNED_MAX_PARTS)
    needed = math.ceil(needed / MIB) * MIB
    return int(min(max(wanted, needed), S3_MAX_PART_BYTES))


def part_count(size_bytes: int, part_size_bytes: int) -> int:
    """Parts a file of ``size_bytes`` has: 0 for an empty file, else the ceiling of size over part size."""
    if size_bytes <= 0:
        return 0
    return int(-(-size_bytes // part_size_bytes))


def part_length(size_bytes: int, part_size_bytes: int, part_number: int) -> int:
    """The exact byte length of part ``part_number`` (1-based); the last part holds the remainder."""
    count = part_count(size_bytes, part_size_bytes)
    if part_number < 1 or part_number > count:
        raise ValueError("part number out of range")
    if part_number < count:
        return part_size_bytes
    return size_bytes - part_size_bytes * (count - 1)


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

def build_head(session_id: str, user_id: str, database_id: str, asset_id: str, completion_mode: str,
               part_size_bytes: int, checksum_algorithm: str, limits: SessionLimits,
               group_id: Optional[str] = None, client_request_id: Optional[str] = None,
               now: Optional[int] = None) -> dict:
    """The head record of a new session. ``UserId`` is the verified identity, never a request field."""
    created = now_epoch() if now is None else now
    logical = session_expires_at(created, limits.expiry_days)
    head = {
        "uploadId": session_id,
        "assetId": asset_id,
        "databaseId": database_id,
        "uploadType": "assetFile",
        HEAD_MARKER: True,
        "sessionVersion": SESSION_VERSION,
        # Rollback guard: a code version that does not know sessions refuses every key against this list.
        "files": [],
        "status": SESSION_OPEN,
        "completionMode": completion_mode,
        "partSizeBytes": int(part_size_bytes),
        "checksumAlgorithm": checksum_algorithm,
        "skipFailed": False,
        "UserId": user_id,
        "createdAt": iso(created),
        "updatedAt": iso(created),
        "sessionExpiresAt": logical,
        "expiresAt": ttl_expires_at(logical),
        "fileCount": 0,
        "totalBytesDeclared": 0,
        "totalFiles": 0,
        "totalParts": 0,
        "cleanupAttempts": 0,
    }
    if group_id:
        head["groupId"] = group_id
    if client_request_id:
        head["clientRequestId"] = client_request_id
    return head


def build_file_item(head: dict, final_key: str, relative_key: str, size_bytes: int, content_type: str,
                    part_size_bytes: int, staged_bucket: str, staged_key: str,
                    client_file_id: Optional[str] = None, now: Optional[int] = None) -> dict:
    """The item of one registered file. It carries no UserId, createdAt or databaseId (the head does),
    and it stores the staged location explicitly so the cleanup function needs no asset lookup."""
    count = part_count(size_bytes, part_size_bytes)
    item = {
        "uploadId": head["uploadId"],
        "fileId": derive_file_id(final_key),
        "relativeKey": relative_key,
        "sizeBytes": int(size_bytes),
        "partCount": count,
        "partSizeBytes": int(part_size_bytes),
        "contentType": content_type or "application/octet-stream",
        "state": FILE_PENDING,
        "s3Creation": CREATION_NONE,
        "stagedBucket": staged_bucket,
        "stagedKey": staged_key,
        "finalKey": final_key,
        "parentAssetId": head["assetId"],
        "kind": "empty" if count == 0 else "normal",
        "attempts": 0,
        "updatedAt": iso(now),
        # Never earlier than the head's, so the record outlives its S3 state.
        "expiresAt": to_int(head["expiresAt"]),
    }
    if client_file_id:
        item["clientFileId"] = client_file_id
    return item


def head_key(head: dict) -> dict:
    return {"uploadId": head["uploadId"], "assetId": head["assetId"]}


def effective_status(head: dict, now: Optional[int] = None) -> str:
    """The status a client sees: an OPEN session past its logical expiry reads as EXPIRED at once,
    whether or not a call has reconciled it yet."""
    status = head.get("status", SESSION_OPEN)
    if status in (SESSION_OPEN, SESSION_EXPIRING) and is_expired(head, now):
        return SESSION_EXPIRED
    return status


# The map on a session head that holds the uploadSession trigger launch claims (common/workflows/uploadSessionTrigger.py)
# and, under keys ending with TRIGGER_OVERFLOW_SUFFIX, the record of files a trigger did not launch because one trigger
# starts at most a bounded number of runs for one session.
TRIGGER_LAUNCHES_ATTRIBUTE = "triggerLaunches"
TRIGGER_OVERFLOW_SUFFIX = "-overflow"
# The overflow records one session view reads. A session holds one per trigger that hit the bound, so a deployment
# with this many uploadSession triggers on one asset is far beyond any real one; the rest are counted, not named.
MAX_TRIGGER_GAP_RECORDS = 50


def trigger_gaps(head: dict) -> List[dict]:
    """The files the uploadSession triggers did not launch for this session, one entry per trigger that hit its launch
    bound: ``{"workflowDatabaseId", "workflowId", "filesNotLaunched"}`` (the ids are "" on a record written before
    they were stored). Entries without a positive count are left out. Read from the head only (no table read)."""
    claims = head.get(TRIGGER_LAUNCHES_ATTRIBUTE) or {}
    gaps = []
    if not isinstance(claims, dict):
        return gaps
    for key in sorted(claims):
        record = claims[key]
        if not (isinstance(key, str) and key.endswith(TRIGGER_OVERFLOW_SUFFIX) and isinstance(record, dict)):
            continue
        files = to_int(record.get("filesNotLaunched"))
        if files <= 0:
            continue
        gaps.append({"workflowDatabaseId": str(record.get("workflowDatabaseId") or ""),
                     "workflowId": str(record.get("workflowId") or ""),
                     "filesNotLaunched": files})
    return gaps


def head_view(head: dict, now: Optional[int] = None) -> dict:
    """The API view of a head. The S3 upload ids live on file items and are never returned."""
    view = {
        "uploadId": head.get("uploadId", ""),
        "databaseId": head.get("databaseId", ""),
        "assetId": head.get("assetId", ""),
        "status": effective_status(head, now),
        "completionMode": head.get("completionMode", COMPLETION_MODE_AUTO_MOVE),
        "partSizeBytes": to_int(head.get("partSizeBytes")),
        "checksumAlgorithm": head.get("checksumAlgorithm", CHECKSUM_NONE),
        "createdAt": head.get("createdAt", ""),
        "expiresAt": iso(to_int(head.get("sessionExpiresAt"))),
        "fileCount": to_int(head.get("fileCount")),
        "totalBytesDeclared": to_int(head.get("totalBytesDeclared")),
        "skipFailed": bool(head.get("skipFailed", False)),
    }
    for field in ("groupId", "completedAt", "cancelledAt", "updatedAt"):
        if head.get(field):
            view[field] = head[field]
    if view["status"] == SESSION_CANCELLED and head.get("cancelledReason") in CANCEL_REASONS_RETURNED:
        view["cancelledReason"] = head["cancelledReason"]
    counters = {name: to_int(head[name]) for name in
                ("filesUploaded", "filesDone", "filesFailed", "filesSkipped") if name in head}
    if counters:
        view["counters"] = counters
    return view


def file_view(item: dict) -> dict:
    """The API view of a file item: no S3 upload id, bucket or staged key."""
    view = {
        "fileId": item.get("fileId", ""),
        "relativeKey": item.get("relativeKey", ""),
        "sizeBytes": to_int(item.get("sizeBytes")),
        "partCount": to_int(item.get("partCount")),
        "partSizeBytes": to_int(item.get("partSizeBytes")),
        "state": item.get("state", FILE_PENDING),
        "updatedAt": item.get("updatedAt", ""),
    }
    if item.get("clientFileId"):
        view["clientFileId"] = item["clientFileId"]
    notices = item.get("notices")
    if isinstance(notices, list) and notices:
        view["notices"] = [{"code": n.get("code", ""), "segment": n.get("segment", "")}
                           for n in notices if isinstance(n, dict)]
    error = item.get("error")
    if isinstance(error, dict):
        view["error"] = {"code": error.get("code", ""), "message": error.get("message", "")}
    return view


# ---------------------------------------------------------------------------
# Head reads and writes
# ---------------------------------------------------------------------------

def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def get_head(uploads_table, session_id: str) -> Optional[dict]:
    """The head of a session by its id, or None. A session id is unique across the table, so only the
    partition is known here; a record that is not a session head (a legacy upload) is None."""
    if not SESSION_ID_REGEX.match(session_id or ""):
        return None
    response = uploads_table.query(KeyConditionExpression=Key("uploadId").eq(session_id),
                                   ConsistentRead=True, Limit=2)
    for item in response.get("Items", []):
        if item.get(HEAD_MARKER) is True and not str(item.get("assetId", "")).startswith(RATE_LIMIT_SORT_KEY):
            return item
    return None


def put_head(uploads_table, head: dict) -> bool:
    """Write a new head. False when a head with this key exists (a retried create)."""
    try:
        uploads_table.put_item(Item=head, ConditionExpression="attribute_not_exists(uploadId)")
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


def set_head_status(uploads_table, head: dict, new_status: str, expected: Iterable[str], extra: Optional[dict] = None,
                    remove: Iterable[str] = ()) -> Optional[dict]:
    """Move the head to ``new_status`` when it is in one of the ``expected`` states. Returns the new
    attributes, or None when the head was in another state."""
    names = {"#s": "status"}
    values: Dict[str, Any] = {":new": new_status, ":u": iso()}
    sets = ["#s = :new", "updatedAt = :u"]
    for index, (field, value) in enumerate((extra or {}).items()):
        names[f"#e{index}"] = field
        values[f":e{index}"] = value
        sets.append(f"#e{index} = :e{index}")
    expected_names = []
    for index, state in enumerate(expected):
        values[f":x{index}"] = state
        expected_names.append(f":x{index}")
    expression = "SET " + ", ".join(sets)
    removed = list(remove)
    if removed:
        expression += " REMOVE " + ", ".join(removed)
    try:
        response = uploads_table.update_item(
            Key=head_key(head), UpdateExpression=expression,
            ConditionExpression=f"#s IN ({', '.join(expected_names)})",
            ExpressionAttributeNames=names, ExpressionAttributeValues=values, ReturnValues="ALL_NEW")
        return response.get("Attributes") or {}
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return None
        raise


def mark_cleanup_verified(uploads_table, head: dict) -> bool:
    """Record that a cancelled session's S3 state is clean (``cleanupVerifiedAt``), which frees its slot in
    the per-user cap of open sessions. Only a CANCELLED head, once. True when written."""
    try:
        uploads_table.update_item(
            Key=head_key(head), UpdateExpression="SET cleanupVerifiedAt = :now, updatedAt = :now",
            ConditionExpression="#s = :cancelled AND attribute_not_exists(cleanupVerifiedAt)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":now": iso(), ":cancelled": SESSION_CANCELLED})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


def user_session_heads(uploads_table, user_id: str, limits: SessionLimits, now: Optional[int] = None,
                       extra_filter=None) -> Tuple[List[dict], bool]:
    """The caller's recent session heads, newest first, from the user index. Only heads created inside
    the window a session can still be open in are read. Returns (heads, complete): ``complete`` is False
    when the page budget ran out, and the count is then a lower bound (callers fail closed)."""
    current = now_epoch() if now is None else now
    cutoff = iso(current - (limits.expiry_days + 2) * 86400)
    condition = Attr(HEAD_MARKER).eq(True)
    if extra_filter is not None:
        condition = condition & extra_filter
    heads: List[dict] = []
    kwargs = {"IndexName": "UserIdGSI",
              "KeyConditionExpression": Key("UserId").eq(user_id) & Key("createdAt").gte(cutoff),
              "FilterExpression": condition, "ScanIndexForward": False}
    for _ in range(OPEN_COUNT_PAGES_MAX):
        response = uploads_table.query(**kwargs)
        heads.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return heads, True
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    return heads, False


def holds_cap_slot(head: dict, now: Optional[int] = None) -> bool:
    """Whether a session counts against the per-user open-session cap: open or completing and not
    past its expiry, or cancelled and not yet verified clean (until the slot is released or the
    safety window passes)."""
    current = now_epoch() if now is None else now
    status = head.get("status")
    if status in (SESSION_OPEN, SESSION_COMPLETING, SESSION_EXPIRING):
        return not is_expired(head, current) or status == SESSION_EXPIRING
    if status == SESSION_CANCELLED:
        if head.get("cleanupVerifiedAt"):
            return False
        cancelled = to_int(head.get("cancelledEpoch"), 0)
        return cancelled + CANCEL_SLOT_RELEASE_SECONDS > current
    return False


def reserve_files(uploads_table, head: dict, file_count: int, byte_count: int, max_files: int,
                  max_bytes: int) -> Tuple[int, str]:
    """Reserve room for ``file_count`` files of ``byte_count`` declared bytes on an open session with
    one conditional update, so the caps are never exceeded (R4). Returns (reserved, status): ``status``
    is the head's state when it is not OPEN (reserved 0), else OPEN. When the whole request does not fit,
    the update is retried for as many leading files as do (``reserve_files_fitting`` does the choosing)."""
    names = {"#s": "status"}
    values = {":open": SESSION_OPEN, ":n": file_count, ":b": byte_count, ":u": iso(),
              ":maxfiles": max_files - file_count, ":maxbytes": max_bytes - byte_count}
    try:
        uploads_table.update_item(
            Key=head_key(head),
            UpdateExpression="SET fileCount = fileCount + :n, totalFiles = totalFiles + :n, "
                             "totalBytesDeclared = totalBytesDeclared + :b, updatedAt = :u",
            ConditionExpression="#s = :open AND fileCount <= :maxfiles AND totalBytesDeclared <= :maxbytes",
            ExpressionAttributeNames=names, ExpressionAttributeValues=values)
        return file_count, SESSION_OPEN
    except ClientError as error:
        if _code(error) != "ConditionalCheckFailedException":
            raise
    return 0, ""


def reserve_files_fitting(uploads_table, head: dict, sizes: List[int], max_files: int,
                          max_bytes: int, attempts: int = 4) -> Tuple[int, str]:
    """Reserve the longest leading run of ``sizes`` that fits the caps. Returns (count, status): the
    number of leading files reserved and the head's state ("" when it was OPEN). Reads the head's
    counters to choose the run and retries when another register call moved them."""
    for _ in range(attempts):
        current = get_head(uploads_table, head["uploadId"]) or {}
        status = current.get("status", "")
        if status != SESSION_OPEN or is_expired(current):
            return 0, status or SESSION_EXPIRED
        room_files = max_files - to_int(current.get("fileCount"))
        room_bytes = max_bytes - to_int(current.get("totalBytesDeclared"))
        fit, used = 0, 0
        for size in sizes:
            if fit >= room_files or used + size > room_bytes:
                break
            fit += 1
            used += size
        if fit == 0:
            return 0, ""
        reserved, _state = reserve_files(uploads_table, head, fit, used, max_files, max_bytes)
        if reserved:
            return reserved, ""
    return 0, ""


def release_reservation(uploads_table, head: dict, file_count: int, byte_count: int) -> None:
    """Give back room reserved for files that were not created (they existed, were rejected or were not
    reached). Unconditional: counters are advisory and settle reconciles them by counting file items."""
    if file_count <= 0 and byte_count <= 0:
        return
    try:
        uploads_table.update_item(
            Key=head_key(head),
            UpdateExpression="SET fileCount = fileCount - :n, totalFiles = totalFiles - :n, "
                             "totalBytesDeclared = totalBytesDeclared - :b",
            ExpressionAttributeValues={":n": file_count, ":b": byte_count})
    except Exception as error:  # the counters are advisory; the next settle recounts
        logger.warning(f"Could not release a reservation on session {head.get('uploadId')}: {type(error).__name__}")


# ---------------------------------------------------------------------------
# File item reads and writes
# ---------------------------------------------------------------------------

def put_file_item(files_table, item: dict) -> Tuple[str, Optional[dict]]:
    """One conditional put per file (decision 11). Returns ("created", None), or ("exists", old) /
    ("conflict", old) when an item with this id exists: ``exists`` when it holds the same file (same
    declared size), ``conflict`` when it holds a different one. The old item comes back with the
    failed condition, so no second read is needed."""
    try:
        files_table.put_item(Item=item, ConditionExpression="attribute_not_exists(fileId)",
                             ReturnValuesOnConditionCheckFailure="ALL_OLD")
        return "created", None
    except ClientError as error:
        if _code(error) != "ConditionalCheckFailedException":
            raise
        old = error.response.get("Item") or files_table.get_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]}, ConsistentRead=True).get("Item") or {}
        if old and isinstance(old.get("sizeBytes"), dict):
            old = _plain_item(old)
        same = to_int(old.get("sizeBytes"), -1) == to_int(item["sizeBytes"]) and \
            old.get("finalKey", item["finalKey"]) == item["finalKey"]
        return ("exists" if same else "conflict"), old


def _plain_item(old: dict) -> dict:
    """The old item of a failed condition arrives in the low-level attribute-value shape; read it
    with the same deserializer the resource uses."""
    deserializer = TypeDeserializer()
    try:
        return {key: deserializer.deserialize(value) for key, value in old.items()}
    except Exception:
        return {}


def get_file(files_table, session_id: str, file_id: str, consistent: bool = True) -> Optional[dict]:
    if not FILE_ID_REGEX.match(file_id or ""):
        return None
    return files_table.get_item(Key={"uploadId": session_id, "fileId": file_id},
                                ConsistentRead=consistent).get("Item")


def query_files_page(files_table, session_id: str, start_key: Optional[dict], page_size: int,
                     state: Optional[str] = None, deadline: Optional[float] = None,
                     projection: Optional[str] = None, consistent: bool = False) -> Tuple[List[dict], Optional[dict]]:
    """One page of a session's files in fileId order. ``page_size`` bounds the rows returned; a state
    filter is applied after DynamoDB reads, so the loop reads on until the page is full, the items run
    out or the deadline passes. Returns (items, next_key): next_key is the position to resume from,
    None when the session has no more files."""
    items: List[dict] = []
    kwargs: Dict[str, Any] = {"KeyConditionExpression": Key("uploadId").eq(session_id),
                              "Limit": max(page_size, 25), "ConsistentRead": consistent}
    if state:
        kwargs["FilterExpression"] = Attr("state").eq(state)
    if projection:
        kwargs["ProjectionExpression"] = projection
        kwargs["ExpressionAttributeNames"] = {"#state": "state"} if "#state" in projection else {}
        if not kwargs["ExpressionAttributeNames"]:
            del kwargs["ExpressionAttributeNames"]
    if start_key:
        kwargs["ExclusiveStartKey"] = start_key
    while True:
        response = files_table.query(**kwargs)
        batch = response.get("Items", [])
        room = page_size - len(items)
        if len(batch) > room:
            # The page filled mid-batch: resume right after the last row returned.
            batch = batch[:room]
            items.extend(batch)
            return items, {"uploadId": session_id, "fileId": batch[-1]["fileId"]}
        items.extend(batch)
        if "LastEvaluatedKey" not in response:
            return items, None
        if len(items) >= page_size or (deadline is not None and time.monotonic() > deadline):
            return items, response["LastEvaluatedKey"]
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def count_file_states(files_table, session_id: str, deadline: Optional[float] = None) -> Tuple[Dict[str, int], bool]:
    """Count the session's files by state with a consistent paged query. Returns (counts, complete);
    ``complete`` is False when the deadline passed first."""
    counts: Dict[str, int] = {}
    start = None
    while True:
        items, start = query_files_page(files_table, session_id, start, 1000, projection="fileId, #state",
                                        deadline=deadline, consistent=True)
        for item in items:
            state = item.get("state", FILE_PENDING)
            counts[state] = counts.get(state, 0) + 1
        if start is None:
            return counts, True
        if deadline is not None and time.monotonic() > deadline:
            return counts, False


def transition_file(files_table, session_id: str, file_id: str, from_states: Iterable[str], to_state: str,
                    extra: Optional[dict] = None, remove: Iterable[str] = (),
                    extra_condition: Optional[str] = None,
                    extra_values: Optional[dict] = None) -> Optional[dict]:
    """Move a file item to ``to_state`` when it is in one of ``from_states`` (a conditional write, so a
    repeat or a race never regresses a file). Returns the new item, or None when the file was elsewhere."""
    names = {"#state": "state"}
    values: Dict[str, Any] = {":to": to_state, ":u": iso()}
    sets = ["#state = :to", "updatedAt = :u"]
    for index, (field, value) in enumerate((extra or {}).items()):
        names[f"#f{index}"] = field
        values[f":f{index}"] = value
        sets.append(f"#f{index} = :f{index}")
    placeholders = []
    for index, state in enumerate(from_states):
        values[f":from{index}"] = state
        placeholders.append(f":from{index}")
    expression = "SET " + ", ".join(sets)
    removed = list(remove)
    if removed:
        # Aliased: attribute names such as ``error`` are reserved words in an update expression.
        aliases = []
        for index, field in enumerate(removed):
            names[f"#r{index}"] = field
            aliases.append(f"#r{index}")
        expression += " REMOVE " + ", ".join(aliases)
    condition = f"#state IN ({', '.join(placeholders)})"
    if extra_condition:
        condition += f" AND {extra_condition}"
        values.update(extra_values or {})
    try:
        return files_table.update_item(
            Key={"uploadId": session_id, "fileId": file_id}, UpdateExpression=expression,
            ConditionExpression=condition, ExpressionAttributeNames=names,
            ExpressionAttributeValues=values, ReturnValues="ALL_NEW").get("Attributes")
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return None
        raise


def claim_multipart_creation(files_table, item: dict, now: Optional[int] = None) -> Optional[int]:
    """Claim the right to create the file's multipart upload (decision 13): a conditional write of
    ``s3Creation = creating`` that only one caller wins. Returns the claim time, or None when the
    upload is created or another caller holds a fresh claim. A claim older than
    CREATION_CLAIM_STALE_SECONDS is taken over (its Lambda died)."""
    current = now_epoch() if now is None else now
    try:
        files_table.update_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
            UpdateExpression="SET s3Creation = :creating, creatingAt = :now, updatedAt = :u",
            ConditionExpression="#state = :pending AND (s3Creation = :none OR "
                                "(s3Creation = :creating AND creatingAt < :stale))",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":creating": CREATION_CREATING, ":now": current, ":u": iso(current),
                                       ":pending": FILE_PENDING, ":none": CREATION_NONE,
                                       ":stale": current - CREATION_CLAIM_STALE_SECONDS})
        return current
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return None
        raise


def store_multipart_id(files_table, item: dict, s3_upload_id: str, claim: int) -> bool:
    """Store the created upload id, only while this caller's claim still stands and the file is still
    PENDING (a cancel, skip or expiry that moved the file on must not get an upload id stored on it).
    False when either no longer holds: the caller aborts the upload it just created."""
    try:
        files_table.update_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
            UpdateExpression="SET s3Creation = :created, s3UploadId = :id, updatedAt = :u REMOVE creatingAt",
            ConditionExpression="s3Creation = :creating AND creatingAt = :claim AND #state = :pending",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":created": CREATION_CREATED, ":id": s3_upload_id, ":u": iso(),
                                       ":creating": CREATION_CREATING, ":claim": claim, ":pending": FILE_PENDING})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


def reset_multipart(files_table, item: dict, observed_upload_id: str) -> bool:
    """The multipart upload no longer exists in S3 (``NoSuchUpload``): forget it so the next URL
    request creates a new one, and mark the file for re-upload (counted as an attempt)."""
    try:
        files_table.update_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
            UpdateExpression="SET s3Creation = :none, updatedAt = :u, attempts = if_not_exists(attempts, :zero) + :one "
                             "REMOVE s3UploadId, creatingAt",
            ConditionExpression="s3UploadId = :observed",
            ExpressionAttributeValues={":none": CREATION_NONE, ":u": iso(), ":zero": 0, ":one": 1,
                                       ":observed": observed_upload_id})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


# ---------------------------------------------------------------------------
# Rate limits (per user, fail closed)
# ---------------------------------------------------------------------------

class RateLimitUnavailable(Exception):
    """The counter could not be updated; the request is refused (503), never allowed."""


def rate_limit_item_key(scope: str, key: str, bucket: int) -> dict:
    """The key of one counter item. The partition value names the scope, the caller and the period; the
    sort key is one of RATE_LIMIT_SHARDS values chosen by a stable hash of that name, so counters spread
    over the table's asset index while one counter always lands on the same item. Counters written before
    the spread (sort key ``VAMS#RATELIMIT``) are never read again: each expires with its period (the
    table's time to live, within about two periods), and the first period after an upgrade counts from zero."""
    name = f"RATE#UPLOADSESSION#{scope}#{key}#{bucket}"
    shard = zlib.crc32(name.encode("utf-8")) % RATE_LIMIT_SHARDS
    return {"uploadId": name, "assetId": f"{RATE_LIMIT_SHARD_PREFIX}{shard:02d}"}


def check_rate(uploads_table, scope: str, key: str, limit: int, period_seconds: int,
               now: Optional[int] = None) -> bool:
    """Count one call against ``limit`` calls per ``period_seconds`` for (scope, key) with one atomic
    conditional update on a counter item in the uploads table. True when the call is within the limit,
    False when it is over (the call is then not counted). Raises RateLimitUnavailable when the counter
    cannot be updated: the limit fails closed."""
    current = now_epoch() if now is None else now
    bucket = current // period_seconds
    try:
        uploads_table.update_item(
            Key=rate_limit_item_key(scope, key, bucket),
            UpdateExpression="ADD requestCount :one SET expiresAt = :expires",
            ConditionExpression="attribute_not_exists(requestCount) OR requestCount < :limit",
            ExpressionAttributeValues={":one": 1, ":limit": limit,
                                       ":expires": current + period_seconds * 2 + 120})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        logger.error(f"UPLOAD_SESSION_RATE_LIMIT_UNAVAILABLE: counter update failed ({_code(error)})")
        raise RateLimitUnavailable() from None
    except Exception as error:
        logger.error(f"UPLOAD_SESSION_RATE_LIMIT_UNAVAILABLE: counter update failed ({type(error).__name__})")
        raise RateLimitUnavailable() from None


# ---------------------------------------------------------------------------
# S3 state: parts, abort and staged-object cleanup
# ---------------------------------------------------------------------------

def is_no_such_upload(error: Exception) -> bool:
    return isinstance(error, ClientError) and _code(error) in ("NoSuchUpload", "404", "NoSuchKey")


def list_parts(s3, bucket: str, key: str, upload_id: str, after_part: int = 0, max_pages: int = LIST_PARTS_MAX_PAGES,
               deadline: Optional[float] = None) -> Tuple[List[dict], Optional[int], bool]:
    """Read the parts S3 holds for an upload, in part-number order, starting after ``after_part``.
    Returns (parts, next_marker, complete): ``next_marker`` is the part number to resume after and
    ``complete`` is True when S3 reported no more parts. Stops at ``max_pages`` pages or the deadline.
    Raises ClientError (NoSuchUpload included) as S3 answers."""
    parts: List[dict] = []
    marker = after_part
    for _ in range(max_pages):
        kwargs = {"Bucket": bucket, "Key": key, "UploadId": upload_id, "MaxParts": LIST_PARTS_PAGE_SIZE}
        if marker:
            kwargs["PartNumberMarker"] = marker
        response = s3.list_parts(**kwargs)
        parts.extend(response.get("Parts", []))
        if not response.get("IsTruncated"):
            return parts, None, True
        marker = to_int(response.get("NextPartNumberMarker"), 0)
        if deadline is not None and time.monotonic() > deadline:
            return parts, marker, False
    return parts, marker, False


def delete_staged_object(s3, bucket: str, key: str, version_id: Optional[str] = None) -> bool:
    """Delete a staged object so no version of it remains: the known version, else every version and
    delete marker of the exact key. A key that does not exist is already gone. The staged key is unique
    to the session and file, so deleting all of its versions touches nothing else."""
    try:
        if version_id:
            s3.delete_object(Bucket=bucket, Key=key, VersionId=version_id)
        paginator_kwargs = {"Bucket": bucket, "Prefix": key}
        while True:
            response = s3.list_object_versions(**paginator_kwargs)
            for entry in list(response.get("Versions", [])) + list(response.get("DeleteMarkers", [])):
                if entry.get("Key") != key:
                    continue
                s3.delete_object(Bucket=bucket, Key=key, VersionId=entry["VersionId"])
            if not response.get("IsTruncated"):
                break
            paginator_kwargs["KeyMarker"] = response.get("NextKeyMarker")
            if response.get("NextVersionIdMarker"):
                paginator_kwargs["VersionIdMarker"] = response["NextVersionIdMarker"]
        # An unversioned bucket reports no versions: the plain delete covers it (and is a no-op when gone).
        s3.delete_object(Bucket=bucket, Key=key)
        return True
    except ClientError as error:
        if _code(error) in ("NoSuchKey", "404", "NoSuchBucket"):
            return True
        logger.warning(f"Could not delete a staged object ({_code(error)})")
        return False
    except Exception as error:
        logger.warning(f"Could not delete a staged object ({type(error).__name__})")
        return False


def abort_multipart(s3, bucket: str, key: str, upload_id: str) -> bool:
    """Abort a multipart upload and confirm no parts remain (S3: an abort can race parts still in
    flight, so it is repeated until ListParts is empty or the upload is gone). True when clean."""
    for _ in range(3):
        try:
            s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        except ClientError as error:
            if is_no_such_upload(error):
                return True
            logger.warning(f"Could not abort a multipart upload ({_code(error)})")
            return False
        try:
            response = s3.list_parts(Bucket=bucket, Key=key, UploadId=upload_id, MaxParts=1)
        except ClientError as error:
            if is_no_such_upload(error):
                return True
            return False
        if not response.get("Parts"):
            return True
    return False


def abort_orphan_uploads(s3, bucket: str, key: str) -> bool:
    """Abort multipart uploads of exactly ``key`` that no record names: the claimant of a lazy create
    can die between CreateMultipartUpload and storing the id. Staged keys are unique per session and
    file, so every upload of this exact key belongs to the file."""
    try:
        kwargs = {"Bucket": bucket, "Prefix": key}
        while True:
            response = s3.list_multipart_uploads(**kwargs)
            for upload in response.get("Uploads", []):
                if upload.get("Key") == key and not abort_multipart(s3, bucket, key, upload["UploadId"]):
                    return False
            if not response.get("IsTruncated"):
                return True
            kwargs["KeyMarker"] = response.get("NextKeyMarker")
            if response.get("NextUploadIdMarker"):
                kwargs["UploadIdMarker"] = response["NextUploadIdMarker"]
    except ClientError as error:
        logger.warning(f"Could not list multipart uploads for a file ({_code(error)})")
        return False


def cleanup_file_item(s3, item: dict) -> bool:
    """Abort the file's multipart upload and delete its staged object. Idempotent: a missing item
    field, ``NoSuchUpload`` and a missing object all count as clean. True when nothing of the file is
    left in S3 as far as this pass can tell. The item's S3 fields are the ones the function reads, so
    it needs no asset lookup (the stream cleanup function relies on it)."""
    bucket = item.get("stagedBucket")
    key = item.get("stagedKey")
    if not bucket or not key:
        return True
    if item.get("kind") == "empty" or item.get("state") == FILE_DONE:
        return True  # nothing staged: an empty file is created at move time, a moved file already landed
    if (item.get("state") == FILE_PENDING and item.get("s3Creation", CREATION_NONE) == CREATION_NONE
            and not item.get("s3UploadId")):
        return True  # nothing was ever created in S3 for this file
    clean = True
    upload_id = item.get("s3UploadId")
    if upload_id:
        clean = abort_multipart(s3, bucket, key, upload_id)
    elif item.get("s3Creation") == CREATION_CREATING:
        clean = abort_orphan_uploads(s3, bucket, key)
    # A moved file's staged object is deleted by its move; every other file's is removed here.
    if not delete_staged_object(s3, bucket, key, item.get("stagedVersionId")):
        clean = False
    return clean


def cleanup_files(files_table, s3, session_id: str, final_state: str, deadline: float,
                  threads: int = 8, shorten_ttl: bool = True) -> Tuple[int, int, bool]:
    """Clean the S3 state of the session's files and mark each ``final_state`` (CANCELLED or EXPIRED).
    A file that landed (DONE) or is being moved (MOVING, the finaliser's) is left alone. With
    ``shorten_ttl`` each item's TTL moves to about an hour away, so DynamoDB removes it and the
    stream function re-verifies the file's S3 state. Idempotent and bounded by ``deadline``: call it
    again to continue or to verify. Returns (cleaned, failed, finished)."""
    cleaned = 0
    failed = 0
    start = None
    finished = True
    ttl = now_epoch() + CANCELLED_ITEM_TTL_SECONDS
    movable = (FILE_PENDING, FILE_UPLOADED, FILE_FAILED, FILE_SKIPPED, FILE_CANCELLED, FILE_EXPIRED)

    def clean_one(item: dict) -> bool:
        if not cleanup_file_item(s3, item):
            return False
        extra = {"expiresAt": ttl} if shorten_ttl else {}
        transition_file(files_table, item["uploadId"], item["fileId"], movable, final_state, extra)
        return True

    with ThreadPoolExecutor(max_workers=threads) as pool:
        while True:
            items, start = query_files_page(files_table, session_id, start, 200, deadline=deadline, consistent=True)
            todo = [item for item in items if item.get("state") in movable]
            for ok in pool.map(clean_one, todo):
                if ok:
                    cleaned += 1
                else:
                    failed += 1
            if start is None:
                break
            if time.monotonic() > deadline:
                finished = False
                break
    return cleaned, failed, finished and failed == 0


def delete_file_items(files_table, session_id: str, deadline: float) -> Tuple[int, bool]:
    """Delete the session's file items (their S3 state was cleaned first). Bounded by ``deadline``;
    what is left is removed by time to live. Returns (deleted, finished)."""
    deleted = 0
    start = None
    while True:
        items, start = query_files_page(files_table, session_id, start, 500, projection="fileId",
                                        deadline=deadline, consistent=True)
        if items:
            with files_table.batch_writer() as batch:
                for item in items:
                    batch.delete_item(Key={"uploadId": session_id, "fileId": item["fileId"]})
            deleted += len(items)
        if start is None:
            return deleted, True
        if time.monotonic() > deadline:
            return deleted, False


def cancel_sessions_for_asset(uploads_table, files_table, s3, database_id: str, asset_id: str,
                              deadline: float, enqueue: Optional[Callable[[dict], bool]] = None,
                              fallback_cleanup: bool = True) -> Dict[str, int]:
    """Cancel every session of an asset that an archive or a permanent delete removes (R9): mark an
    open one CANCELLED, abort its multipart uploads, delete its staged objects, then delete its file
    items. No session survives a deleted asset. Heads are found by asset on the uploads table's
    asset index. Bounded by ``deadline``; items it could not reach in time are cleaned by their time
    to live and the stream cleanup function. Returns counts for the caller's log.

    With ``enqueue`` (a function that sends one finaliser message and returns True when it was sent) the
    call only marks each open session CANCELLED and sends it a ``cleanupCheck`` message: the finaliser
    aborts its uploads and deletes its staged objects later and retries until clean, so an asset with
    10,000 files is not held up by the S3 work (S2-D8). The head then lives
    ``ASSET_REMOVED_HEAD_TTL_SECONDS`` more and the file items expire an hour after the finaliser cleans
    them. A session whose message could not be sent is cleaned in the call, within ``deadline``, as
    without ``enqueue``, unless ``fallback_cleanup`` is False (the asset service holds no grant on the
    files table or its queue's key for that): it then stays CANCELLED and the time to live of its file
    items and the bucket's lifecycle rules clean it."""
    cancelled = 0
    queued = 0
    cleaned_sessions = 0
    kwargs = {"IndexName": "AssetIdGSI", "KeyConditionExpression": Key("assetId").eq(asset_id),
              "FilterExpression": Attr(HEAD_MARKER).eq(True) & Attr("databaseId").eq(database_id)}
    heads: List[dict] = []
    while True:
        response = uploads_table.query(**kwargs)
        heads.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    open_states = (SESSION_OPEN, SESSION_COMPLETING, SESSION_EXPIRING)
    for head in heads:
        if time.monotonic() > deadline:
            break  # bounded: a session not reached stays as it was, and a repeat of the operation reaches it
        status = head.get("status")
        if status in open_states:
            changed = set_head_status(uploads_table, head, SESSION_CANCELLED, open_states,
                                      {"cancelledAt": iso(), "cancelledEpoch": now_epoch(),
                                       "cancelledReason": CANCEL_REASON_ASSET_REMOVED})
            if changed is not None:
                cancelled += 1
        if enqueue is not None:
            if status not in open_states + (SESSION_CANCELLED,) or head.get("cleanupVerifiedAt"):
                continue  # nothing in S3 to clean: the file items expire by time to live
            if enqueue({"type": MESSAGE_CLEANUP_CHECK, "uploadId": head["uploadId"]}):
                queued += 1
                try:
                    uploads_table.update_item(Key=head_key(head), UpdateExpression="SET expiresAt = :e",
                                              ExpressionAttributeValues={":e": now_epoch() + ASSET_REMOVED_HEAD_TTL_SECONDS})
                except ClientError:
                    pass  # the head keeps its own expiry, only later than intended
                continue
            if not fallback_cleanup:
                continue
        _cleaned, failed, finished = cleanup_files(files_table, s3, head["uploadId"], FILE_CANCELLED, deadline)
        if finished and not failed:
            _deleted, items_done = delete_file_items(files_table, head["uploadId"], deadline)
            cleaned_sessions += 1 if items_done else 0
    return {"sessions": len(heads), "cancelled": cancelled, "cleaned": cleaned_sessions, "queued": queued}


def chunks(items: List[Any], size: int) -> Iterator[List[Any]]:
    for index in range(0, len(items), size):
        yield items[index:index + size]


def run_parallel(function: Callable[[Any], Any], items: List[Any], deadline: float,
                 threads: int = REGISTER_THREADS) -> List[Any]:
    """Run ``function`` over ``items`` on a pool. An item whose turn comes after ``deadline`` is not run
    and yields the sentinel ``NOT_ATTEMPTED`` (its caller reports it so the client sends it again)."""

    def guarded(item: Any) -> Any:
        if time.monotonic() > deadline:
            return NOT_ATTEMPTED
        return function(item)

    with ThreadPoolExecutor(max_workers=threads) as pool:
        return list(pool.map(guarded, items))


NOT_ATTEMPTED = object()
