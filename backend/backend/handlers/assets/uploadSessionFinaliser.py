# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The finaliser of resumable upload sessions (#1528): moves staged files into their asset and settles the session.

Consumer of the finaliser queue that ``uploadSessionService`` fills (message schema 1, ``common/uploadSessions.py``):

  moveFiles    {uploadId, fileIds[<=50]}        autoMove: files that just completed are moved into the asset
  moveRange    {uploadId, afterFileId, limit}   session complete: walks pages of about 50 files until its time is nearly
                                                used, then hands the rest on from a stored cursor
  completeFile {uploadId, fileId}               a file over 1 GiB or 1,000 parts: complete its multipart upload
  cleanupCheck {uploadId}                       the delayed second abort pass of a cancelled session
  settle       {uploadId}                       the large object copy engine finished a session file

A session file moves in these steps, each repeat-safe: claim (UPLOADED to MOVING, with a lease), repeat every
check against the asset and database as they are now (a hold-mode file can sit staged for days), copy to the
final key pinned to the staged version, delete the staged object, and mark the file DONE. A file over the
copy engine threshold is handed to the large object copy engine, which records its outcome on the file item.
The move runs as the session's requester for provenance and as the system for authorization: the
permission was decided when the session was completed ("authorized at complete") and is not asked again.

Failures: a refusal no retry fixes (a blocked type, a changed size) fails that file with a generic error. A
transient failure (throttling, a timeout) gives the file back and reports the message as a failed batch
item, so SQS retries it and, after its receive count, dead-letters it (the alarm and the runbook redrive).
Redelivery, a concurrent duplicate and a redrive are safe: every write is conditional.

Settle: when no file is left to move the head goes COMPLETING to COMPLETED, COMPLETED_WITH_ERRORS or FAILED in
one conditional write, so the session ends exactly once, then the ``uploadSession.completed`` event is emitted
once. Files that landed in autoMove stay in the asset whatever happens to the session later.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError

from common import largeObjectCopy as loc
from common import uploadSessionEvents as events
from common import uploadSessionMoves as moves
from common import uploadSessions as us
from common.assetLocations import (
    contains,
    derive_location,
    held_objects,
    layout_fields,
    normalize_base_prefix,
)
from common.batchItemFailures import batch_item_identifier
from common.bucketRegistrations import require_connected
from common.constants import SYSTEM_USER_ID
from common.fileAttribution import nested_locations_for_asset_type, nested_locations_of_asset
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import (
    bucket_region_fields,
    copy_s3_object_repeat_safe,
    list_all_objects,
    region_routing_s3_client,
    uploadHeaderIsExecutable,
)
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    UPLOAD_ID_METADATA_KEY,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_UPLOAD,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
    VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY,
    encode_metadata,
    is_own_upload_object,
    replace_metadata_copy_args,
)
from common.s3PathPatterns import max_uploaded_file_key_bytes
from common.uploadSessionChecks import check_file
from common.uploadSessionParts import complete_staged_file, fail_changing_file
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"}, max_pool_connections=24)
dynamodb = boto3.resource("dynamodb", config=retry_config)
sqs = boto3.client("sqs", config=retry_config)
events_client = boto3.client("events", config=retry_config)
sfn_client = boto3.client("stepfunctions", config=retry_config)
lambda_client = boto3.client("lambda", config=retry_config)
s3 = region_routing_s3_client(Config(max_pool_connections=24))
logger = safeLogger(service_name="UploadSessionFinaliser")

FINALISER_QUEUE_URL = os.environ.get("UPLOAD_SESSIONS_FINALISER_QUEUE_URL", "")
EVENT_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
EVENT_SOURCE_PREFIX = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")
# The subscription email function: the upload completion invokes it once per upload, a session once per settle.
SEND_EMAIL_FUNCTION_NAME = os.environ.get("SEND_EMAIL_FUNCTION_NAME", "")

try:
    uploads_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_UPLOADS_STORAGE_TABLE))
    files_table = dynamodb.Table(get_table_name(ResourceKeys.UPLOAD_SESSION_FILES_STORAGE_TABLE))
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_table = dynamodb.Table(asset_table_name)
    database_table = dynamodb.Table(get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE))
    buckets_table = dynamodb.Table(get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE))
except Exception:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise

# Files handled at once inside one range, and the part of the function's time kept for the settle and
# the hand-over of what was not reached.
MOVE_THREADS = 6
TIME_MARGIN_SECONDS = 45
# The asset record is read again at most this often per message. The session head is read before every move and
# again after every copy: removing or archiving an asset cancels its sessions before anything else is touched, so
# the head is what turns first, and the asset read is a second guard that a few seconds of age cannot defeat.
ASSET_RECHECK_SECONDS = 5
# After an asset's sessions were cancelled, the leftovers are swept once the lease of a move that started before the
# cancel has ended, and this much longer.
LEASE_GRACE_SECONDS = 30
# The sample the asset type is classified from after files land (same as the queue consumer).
ASSET_TYPE_DETECTION_SAMPLE_SIZE = 1000
# A large file whose parts are being rewritten by another client while it is completed (409 partsChanged) is
# completed again after this delay, up to this many times (about five minutes), then failed.
PARTS_CHANGED_DELAY_SECONDS = 30
PARTS_CHANGED_MAX_ROUNDS = 10

_copy_jobs_table = None


class Retry(Exception):
    """The message could not be finished for a reason that may pass: report it as a failed batch item."""


class Removed(Exception):
    """The session ended or its asset was removed while a file was moving: the file is refused as ``assetRemoved``
    (when the session just ended for another reason the session's own cleanup removes what is staged)."""

    def __init__(self, state: str):
        super().__init__(state)
        self.state = state


class Refused(Exception):
    """A file cannot be moved and no retry will change that: it is failed with ``code``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _copy_jobs():
    global _copy_jobs_table
    if _copy_jobs_table is None:
        _copy_jobs_table = dynamodb.Table(get_table_name(ResourceKeys.LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE))
    return _copy_jobs_table


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

def _enqueue(message: dict, delay_seconds: int = 0) -> None:
    """Put a message on the finaliser queue. Raises Retry when it could not be sent: the message that asked
    for it is retried, and everything it did is repeat-safe."""
    if not FINALISER_QUEUE_URL:
        raise Retry("no finaliser queue")
    try:
        kwargs: Dict[str, Any] = {"QueueUrl": FINALISER_QUEUE_URL,
                                  "MessageBody": json.dumps({"v": us.MESSAGE_VERSION, **message})}
        if delay_seconds:
            kwargs["DelaySeconds"] = delay_seconds
        sqs.send_message(**kwargs)
    except Exception as error:
        logger.error(f"Could not send a finaliser message: {type(error).__name__}")
        raise Retry("send failed") from error


# ---------------------------------------------------------------------------
# What a move needs to know about the asset
# ---------------------------------------------------------------------------

@dataclass
class MoveEnv:
    """The session's asset, database and bucket as they are now, read once per message."""

    head: dict
    asset: Optional[dict]
    database: Optional[dict]
    bucket: Optional[dict]
    asset_base_key: str
    nested: Any
    max_key_bytes: int
    deadline: float
    asset_verified_at: float = 0.0  # when the asset record was last read as present (see ASSET_RECHECK_SECONDS)


def _bucket_details(bucket_id: str) -> dict:
    response = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id), Limit=1)
    bucket = response.get("Items", [{}])[0] if response.get("Items") else {}
    require_connected(bucket)
    name = bucket.get("bucketName")
    prefix = bucket.get("baseAssetsPrefix")
    if not name or not prefix:
        raise Retry("bucket details unavailable")
    return {"bucketId": bucket.get("bucketId"), "bucketName": name, "basePrefix": normalize_base_prefix(prefix),
            **layout_fields(bucket), **bucket_region_fields(bucket)}


def _environment(head: dict, deadline: float) -> MoveEnv:
    database_id, asset_id = head["databaseId"], head["assetId"]
    asset = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id}).get("Item")
    if not asset or not asset.get("bucketId"):
        return MoveEnv(head, None, None, None, "", None, 0, deadline)
    database = database_table.get_item(Key={"databaseId": database_id}).get("Item")
    bucket = _bucket_details(asset["bucketId"])
    asset_base_key = (asset.get("assetLocation") or {}).get("Key") or derive_location(bucket, database_id, asset_id)
    nested = nested_locations_of_asset(asset_table, buckets_table, asset, bucket["bucketName"], asset_base_key,
                                       include_shared=True, asset_table_name=asset_table_name)
    return MoveEnv(head, asset, database, bucket, asset_base_key, nested,
                   max_uploaded_file_key_bytes(bucket["basePrefix"]), deadline)


# ---------------------------------------------------------------------------
# Moving one file
# ---------------------------------------------------------------------------

def _is_missing(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code", "") in ("404", "NoSuchKey", "NotFound", "NoSuchVersion")


def _pin(item: dict) -> Optional[str]:
    """The staged object's version to pin every read, copy and delete to. None on a bucket that keeps no
    versions (S3 answers no version id, or the literal ``null``): the key is then the object."""
    version = item.get("stagedVersionId")
    return version if version and version != "null" else None


def _staged_head(item: dict) -> dict:
    """The staged object's head, pinned to the version the completed upload produced."""
    kwargs = {"Bucket": item["stagedBucket"], "Key": item["stagedKey"]}
    if _pin(item):
        kwargs["VersionId"] = _pin(item)
    try:
        return s3.head_object(**kwargs)
    except ClientError as error:
        if _is_missing(error):
            raise Refused("stagedMissing") from error
        raise


def _landed_version(item: dict) -> Optional[str]:
    """The version id of the object an earlier attempt of THIS file's move wrote at the final key (it carries
    the file's move token), or None. An empty string is a landed object on an unversioned bucket."""
    token = item.get("moveToken")
    if not token:
        return None
    try:
        head = s3.head_object(Bucket=item["stagedBucket"], Key=item["finalKey"])
    except ClientError as error:
        if _is_missing(error):
            return None
        raise
    return (head.get("VersionId") or "") if is_own_upload_object(head, token) else None


def _recheck(item: dict, env: MoveEnv, source_head: dict) -> None:
    """Repeat every validation against the asset and database as they are now. Raises Refused."""
    if env.asset is None:
        raise Refused("assetUnavailable")
    if item.get("kind") == "empty":
        content_type = item.get("contentType", "")
    else:
        content_type = source_head.get("ContentType") or item.get("contentType", "")
    label = f"upload session file {item['clientFileId']}" if item.get("clientFileId") else "an upload session file"
    reason, final_key = check_file(item["relativeKey"], content_type, env.database, env.asset_base_key, env.nested,
                                   env.max_key_bytes, label, base_prefix=env.bucket.get("basePrefix", ""))
    if reason:
        raise Refused(reason)
    if final_key != item.get("finalKey") or item["stagedBucket"] != env.bucket["bucketName"]:
        # The asset's location or bucket is not the one the file was registered for.
        raise Refused("invalidPath")
    if item.get("kind") != "empty" and us.to_int(source_head.get("ContentLength"), -1) != us.to_int(item["sizeBytes"]):
        raise Refused("sizeChanged")


def _change_metadata(head: dict) -> Dict[str, str]:
    return {VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_UPLOAD,
            VAMS_CHANGE_USER_ID_METADATA_KEY: head.get("UserId") or SYSTEM_USER_ID}


def _hand_off_to_engine(item: dict, env: MoveEnv, source_head: dict) -> bool:
    """Start a large object copy job for a file over the engine threshold. False when there is no engine or the
    file is not over the threshold (the caller copies it here). The engine records the outcome on the file
    item (R15) and asks the finaliser to settle."""
    machine_arn = loc.state_machine_arn()
    size = us.to_int(source_head.get("ContentLength"))
    if not machine_arn or size <= loc.API_UPLOAD_ENGINE_THRESHOLD_BYTES:
        return False
    head = env.head
    job = loc.build_job(
        kind=loc.KIND_UPLOAD,
        source={"bucket": item["stagedBucket"], "key": item["stagedKey"], "region": env.bucket.get("bucketRegion") or "",
                "versionId": source_head.get("VersionId") or "", "etag": source_head.get("ETag") or "", "size": size},
        dest={"bucket": item["stagedBucket"], "key": item["finalKey"], "region": env.bucket.get("bucketRegion") or ""},
        metadata={DATABASE_ID_METADATA_KEY: head["databaseId"], ASSET_ID_METADATA_KEY: head["assetId"],
                  UPLOAD_ID_METADATA_KEY: head["uploadId"], **_change_metadata(head)},
        content_headers={}, database_id=head["databaseId"], asset_id=head["assetId"], upload_id=head["uploadId"],
        upload_type="assetFile", relative_key=item["relativeKey"], change_user_id=head.get("UserId"),
        scope_id=head["uploadId"], delete_source_on_success=True, session_file_id=item["fileId"])
    loc.start_copy_job(_copy_jobs(), sfn_client, machine_arn, job, max_wait_seconds=loc.ENGINE_CALL_DEPLOY_WAIT_SECONDS)
    # From here the engine owns the file: no worker takes over its MOVING state.
    files_table.update_item(Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
                           UpdateExpression="SET copyJobId = :job, updatedAt = :u REMOVE moveClaimedAt",
                           ExpressionAttributeValues={":job": job["jobId"], ":u": us.iso()})
    return True


def _copy_into_asset(item: dict, env: MoveEnv, source_head: dict) -> Optional[str]:
    """Copy the pinned staged version to the final key, once. Returns the landed version id."""
    metadata = {DATABASE_ID_METADATA_KEY: env.head["databaseId"], ASSET_ID_METADATA_KEY: env.head["assetId"],
                UPLOAD_ID_METADATA_KEY: env.head["uploadId"], **_change_metadata(env.head),
                VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY: item["moveToken"]}
    extra_args = {**replace_metadata_copy_args(source_head, metadata), "ACL": "bucket-owner-full-control"}
    return copy_s3_object_repeat_safe(
        item["stagedBucket"], item["stagedKey"], item["stagedBucket"], item["finalKey"], extra_args=extra_args,
        write_token=item["moveToken"], source_size=source_head.get("ContentLength"),
        source_version_id=_pin(item))


def _create_empty_file(item: dict, env: MoveEnv) -> Optional[str]:
    response = s3.put_object(
        Bucket=item["stagedBucket"], Key=item["finalKey"], Body=b"", ContentType="application/octet-stream",
        ACL="bucket-owner-full-control",
        Metadata=encode_metadata({DATABASE_ID_METADATA_KEY: env.head["databaseId"],
                                  ASSET_ID_METADATA_KEY: env.head["assetId"],
                                  UPLOAD_ID_METADATA_KEY: env.head["uploadId"], **_change_metadata(env.head),
                                  VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY: item["moveToken"]}))
    return response.get("VersionId")


def _move_claimed_file(item: dict, env: MoveEnv) -> str:
    """The steps after the claim. Returns the file's outcome: "done" or "handedOff". Raises Refused or a
    transient error (anything else)."""
    empty = item.get("kind") == "empty"
    if not item.get("landedAt"):
        source_head = {} if empty else _staged_head(item)
        _recheck(item, env, source_head)
        if not empty:
            try:
                if uploadHeaderIsExecutable(item["stagedBucket"], item["stagedKey"], us.to_int(source_head.get("ContentLength")),
                                            _pin(item)):
                    raise Refused("executableContent")
            except Refused:
                raise
            except Exception as error:
                # A read error is no verdict on the content: the move is retried.
                logger.warning(f"The header of a staged file could not be read: {type(error).__name__}")
                raise
        landed = _landed_version(item)
        if landed is None:
            if not empty and _hand_off_to_engine(item, env, source_head):
                return "handedOff"
            landed = _create_empty_file(item, env) if empty else _copy_into_asset(item, env, source_head)
        moves.record_landed(files_table, item, landed)
    # The cancel of an asset's sessions can land after the check that started this move: the head is read again
    # now, and a file that landed in a session that ended or an asset that is gone or archived is taken back out
    # (exactly the version this move wrote) and refused.
    ended = _target_state(env)
    if ended:
        _remove_landed(item, landed if not item.get("landedAt") else item.get("finalVersionId"))
        raise Removed(ended)
    if not empty and not us.delete_staged_object(s3, item["stagedBucket"], item["stagedKey"], _pin(item)):
        raise RuntimeError("the staged object could not be deleted")
    return "done"


def _target_state(env: MoveEnv) -> Optional[str]:
    """Read whether this session may still move files into its asset: None when it may, "sessionEnded" when the
    session is no longer OPEN (autoMove) or COMPLETING, "assetRemoved" when the asset no longer exists. The head is
    read consistently every time; the asset record at most every ASSET_RECHECK_SECONDS per message (a present
    asset is remembered, a missing one is never cached). An archived asset's record lives under the archive
    partition of its database, so the lookup under the database id finds nothing: an archived asset counts as
    removed. A move never writes into a removed or archived asset, because a write into its folder would restore
    the archived asset or have the bucket sync create an asset for it."""
    head = us.get_head(uploads_table, env.head["uploadId"])
    if head is None:
        return "sessionEnded"
    if time.monotonic() - env.asset_verified_at >= ASSET_RECHECK_SECONDS:
        asset = asset_table.get_item(Key={"databaseId": head["databaseId"], "assetId": head["assetId"]},
                                     ConsistentRead=True).get("Item")
        if not asset or asset.get("bucketId") != (env.asset or {}).get("bucketId"):
            return "assetRemoved"  # checked first: a session the asset removal cancelled still skips its files
        env.asset_verified_at = time.monotonic()
    allowed = (head.get("status") == us.SESSION_COMPLETING
               or (head.get("status") == us.SESSION_OPEN
                   and head.get("completionMode") == us.COMPLETION_MODE_AUTO_MOVE))
    if not allowed and head.get("cancelledReason") == "assetRemoved":
        return "assetRemoved"
    return None if allowed else "sessionEnded"


def _remove_landed(item: dict, version: Optional[str]) -> None:
    """Delete the object version this session's move wrote at the final key, and no other version. ``version`` is the
    id the copy returned (empty or None on a bucket without versions: the current object is then deleted only when
    it carries this file's move token)."""
    kwargs = {"Bucket": item["stagedBucket"], "Key": item["finalKey"]}
    if version:
        kwargs["VersionId"] = version
        s3.delete_object(**kwargs)
        return
    if _landed_version(item) is not None:
        s3.delete_object(**kwargs)


def _refuse_removed_asset(item: dict, env: MoveEnv) -> str:
    """The asset is gone or archived: the file ends SKIPPED (assetRemoved), its staged object is removed, and the
    session is cancelled so nothing more moves and the rest of its staged files are cleaned."""
    moves.skip_move(files_table, item, "assetRemoved")
    us.cleanup_file_item(s3, item)
    _queue_audit(env, "refused", outcome="failed", reason="assetRemoved", file_path=item.get("relativeKey"))
    _cancel_for_removed_asset(env)
    return "skipped"


def _cancel_for_removed_asset(env: MoveEnv) -> None:
    cancelled = us.set_head_status(uploads_table, env.head, us.SESSION_CANCELLED,
                                   (us.SESSION_OPEN, us.SESSION_COMPLETING, us.SESSION_EXPIRING),
                                   {"cancelledAt": us.iso(), "cancelledEpoch": us.now_epoch(),
                                    "cancelledReason": "assetRemoved"})
    if cancelled is not None:
        try:
            _enqueue({"type": us.MESSAGE_CLEANUP_CHECK, "uploadId": env.head["uploadId"]})
        except Retry:
            logger.warning("The cleanup of a session cancelled by the finaliser was not queued")


def move_file(file_id: str, env: MoveEnv) -> str:
    """Move one file. Returns "done", "handedOff", "failed", "skipped" or "busy". Raises Retry when the move
    hit a transient failure (the file was given back)."""
    item = us.get_file(files_table, env.head["uploadId"], file_id)
    if not item or item.get("state") not in (us.FILE_UPLOADED, us.FILE_MOVING):
        return "skipped"
    if item.get("copyJobId"):
        return "handedOff"
    target = _target_state(env)
    if target == "assetRemoved":
        return _refuse_removed_asset(item, env)
    if target:
        return "skipped"  # the session ended: its cleanup removes what is staged
    claimed = moves.claim_move(files_table, item)
    if claimed is None:
        return "busy"
    if us.to_int(claimed.get("moveAttempts")) > us.MAX_FILE_ATTEMPTS:
        return _fail(claimed, env, "moveFailed")
    try:
        outcome = _move_claimed_file(claimed, env)
    except Removed as removed:
        if removed.state == "assetRemoved":
            return _refuse_removed_asset(claimed, env)
        moves.release_move(files_table, claimed, "sessionEnded")  # the cleanup of the ended session takes it from here
        return "skipped"
    except Refused as refusal:
        if env.head.get("skipFailed"):
            return _skip(claimed, env, refusal.code)
        return _fail(claimed, env, refusal.code)
    except Exception as error:
        code = "moveFailed"
        logger.warning(f"A file move will be retried: {type(error).__name__}")
        moves.release_move(files_table, claimed, code)
        raise Retry("transient move failure") from error
    if outcome == "done":
        moves.finish_move(files_table, claimed)
        _queue_audit(env, "moved", file_path=claimed.get("relativeKey"), bytes=us.to_int(claimed.get("sizeBytes")))
    return outcome


def _skip(item: dict, env: MoveEnv, code: str) -> str:
    """A file refused at move time in a session completed with ``skipFailed``: it is SKIPPED (the requester asked
    for the session to end without the files that cannot land) and its staged object is removed."""
    moves.skip_move(files_table, item, code)
    us.cleanup_file_item(s3, item)
    _queue_audit(env, "refused", outcome="failed", reason=code, file_path=item.get("relativeKey"))
    return "skipped"


def _fail(item: dict, env: MoveEnv, code: str) -> str:
    moves.fail_move(files_table, item, code)
    _queue_audit(env, "refused", outcome="failed", reason=code, file_path=item.get("relativeKey"))
    return "failed"


# ---------------------------------------------------------------------------
# Settle
# ---------------------------------------------------------------------------

def _classify_asset_type(env: MoveEnv) -> Optional[str]:
    """Empty, a single file (its extension) or a folder, from the keys the asset owns (a nested asset's keys
    left out), sampled as the queue consumer does."""
    bucket = env.bucket["bucketName"]
    prefix = env.asset_base_key
    nested = nested_locations_for_asset_type(asset_table, env.asset, bucket, prefix, asset_table_name=asset_table_name)
    sample = held_objects(prefix, lambda list_prefix, cap: list_all_objects(
        bucket, list_prefix, client=s3, max_objects=min(cap or ASSET_TYPE_DETECTION_SAMPLE_SIZE,
                                                        ASSET_TYPE_DETECTION_SAMPLE_SIZE)))
    files = [o["Key"] for o in sample if not o["Key"].endswith("/") and contains(prefix, o["Key"])
             and (not nested or nested.keep(o["Key"]))]
    if not files:
        return None
    if len(files) > 1:
        return "folder"
    name = os.path.basename(files[0])
    return ("." + name.split(".")[-1].lower()) if "." in name else "unknown"


def _update_asset_type(env: MoveEnv) -> None:
    """Best effort: the files are in the asset, so a failure here is logged and nothing more."""
    try:
        if env.asset is None:
            return
        asset_type = _classify_asset_type(env) or env.asset.get("assetType") or "none"
        asset_table.update_item(
            Key={"databaseId": env.head["databaseId"], "assetId": env.head["assetId"]},
            UpdateExpression="SET assetType = :t", ConditionExpression="attribute_exists(databaseId) AND attribute_exists(assetId)",
            ExpressionAttributeValues={":t": asset_type})
    except Exception as error:
        logger.warning(f"The asset type was not updated after an upload session: {type(error).__name__}")


def _notify_subscribers(head: dict) -> None:
    """Tell the asset's subscribers that files landed, as the upload completion does (an asynchronous invoke of
    the send-email function with the database and asset). Called once, by the call that settled the session; best
    effort, since the files are in the asset."""
    if not SEND_EMAIL_FUNCTION_NAME:
        return
    try:
        lambda_client.invoke(FunctionName=SEND_EMAIL_FUNCTION_NAME, InvocationType="Event",
                             Payload=json.dumps({"databaseId": head["databaseId"], "assetId": head["assetId"]}))
    except Exception as error:
        logger.warning(f"The subscription email was not requested after an upload session: {type(error).__name__}")


def settle_session(session_id: str, deadline: float) -> str:
    """Settle the session when no file is left to move. Returns "settled", "waiting" or "ignored". Safe to call
    from any number of workers: the head moves out of COMPLETING once, and the event is claimed once."""
    head = us.get_head(uploads_table, session_id)
    if head is None:
        return "ignored"
    status = head.get("status")
    if status in (us.SESSION_COMPLETED, us.SESSION_COMPLETED_WITH_ERRORS, us.SESSION_FAILED):
        # Settled by an earlier delivery whose event may not have gone out.
        if not head.get("eventEmittedAt"):
            counts, _complete = us.count_file_states(files_table, session_id)
            _emit(head, counts, status)
        return "ignored"
    if status != us.SESSION_COMPLETING:
        return "ignored"
    counts, complete = us.count_file_states(files_table, session_id, deadline)
    if not complete:
        raise Retry("the session has too many files to count in this call")
    outcome = moves.settle_outcome(counts)
    if outcome is None:
        return "waiting"
    settled = moves.settle_head(uploads_table, head, outcome, counts)
    if settled is None:
        return "ignored"
    _audit("uploadSessionSettle", database_id=head["databaseId"], asset_id=head["assetId"], entity_id=session_id,
           file_count=sum(counts.values()), on_behalf_of=head.get("UserId"),
           changes={"status": outcome, "done": counts.get(us.FILE_DONE, 0), "failed": counts.get(us.FILE_FAILED, 0),
                    "skipped": counts.get(us.FILE_SKIPPED, 0)})
    if counts.get(us.FILE_DONE, 0):
        try:
            _update_asset_type(_environment(settled, deadline))
        except Exception as error:
            logger.warning(f"The asset type was not updated after an upload session: {type(error).__name__}")
        _notify_subscribers(settled)
    _emit(settled, counts, outcome)
    return "settled"


def _emit(head: dict, counts: Dict[str, int], status: str) -> None:
    try:
        events.emit_once(events_client, uploads_table, EVENT_BUS_NAME, EVENT_SOURCE_PREFIX, events.DETAIL_TYPE_COMPLETED,
                         head, counts, status)
    except Exception as error:
        # The claim was released: the retried message emits it.
        raise Retry("the session event was not published") from error


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

# The event of the invocation in progress. The audit context is bound to the invocation's thread, so every
# record is written from that thread: the pool's workers return their outcome and the handler logs it.
_invocation: Dict[str, Any] = {"event": {}}


_pending_audit: List[Tuple[str, dict]] = []


def _audit(action: str, **fields: Any) -> None:
    log_action(_invocation["event"], action, **fields)


def _queue_audit(env: "MoveEnv", kind: str, **fields: Any) -> None:
    """Called from a pool worker: the record is held and written by ``_flush_audit`` on the handler's thread.
    ``kind`` is "moved" (a file landed) or "refused" (its move failed for good)."""
    _pending_audit.append((kind, {"database_id": env.head["databaseId"], "asset_id": env.head["assetId"],
                                    "entity_id": env.head["uploadId"], "on_behalf_of": env.head.get("UserId"),
                                    **fields}))


def _flush_audit() -> None:
    while _pending_audit:
        kind, fields = _pending_audit.pop(0)
        if kind == "moved":
            _audit("uploadSessionMove", **fields)
        else:
            _audit("uploadSessionMoveFailed", **fields)


def _session_for_moves(session_id: str, hold_ok: bool) -> Optional[dict]:
    """The head when files may be moved now: COMPLETING, or OPEN in autoMove mode (``hold_ok`` False).
    A cancelled, expired or settled session moves nothing more; files that already landed stay."""
    head = us.get_head(uploads_table, session_id)
    if head is None:
        return None
    status = head.get("status")
    if status == us.SESSION_COMPLETING:
        return head
    if status == us.SESSION_OPEN and not hold_ok and head.get("completionMode") == us.COMPLETION_MODE_AUTO_MOVE:
        return head
    return None


def _move_many(file_ids: List[str], env: MoveEnv) -> Tuple[Dict[str, int], Optional[str]]:
    """Move the files (sorted by id) on a small pool. Returns (outcome counts, the id of the first file that was
    not attempted because the time ran out, or None). Raises Retry after the pool finished when a file's move
    hit a transient failure."""
    outcomes: Dict[str, int] = {}
    first_unreached: Optional[str] = None
    retry = False

    def one(file_id: str) -> Tuple[str, str]:
        if time.monotonic() > env.deadline:
            return file_id, "notReached"
        try:
            return file_id, move_file(file_id, env)
        except Retry:
            return file_id, "retry"

    with ThreadPoolExecutor(max_workers=MOVE_THREADS) as pool:
        results = list(pool.map(one, file_ids))
    _flush_audit()
    for file_id, outcome in results:
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        if outcome == "notReached" and first_unreached is None:
            first_unreached = file_id
        if outcome == "retry":
            retry = True
    if retry:
        raise Retry("a file move will be retried")
    return outcomes, first_unreached


def _handle_move_files(message: dict, deadline: float) -> None:
    session_id = message["uploadId"]
    head = _session_for_moves(session_id, hold_ok=False)
    if head is None:
        return
    # Hold mode moves only on session complete; a moveFiles for a hold session that is OPEN never gets here.
    file_ids = sorted({f for f in message.get("fileIds", []) if us.FILE_ID_REGEX.match(str(f))})[:us.MOVE_RANGE_LIMIT]
    env = _environment(head, deadline)
    _outcomes, _unreached = _move_many(file_ids, env)
    if _unreached:
        _enqueue({"type": us.MESSAGE_MOVE_FILES, "uploadId": session_id,
                  "fileIds": [f for f in file_ids if f >= _unreached]})
    # The head read at the start may say OPEN while the session was completed during the moves, and a range
    # that found a file still MOVING left the settling to this message: the head is read again, consistently,
    # after the files finished, and settled when it is COMPLETING and nothing is left to move.
    settle_session(session_id, deadline)


def _handle_move_range(message: dict, deadline: float) -> None:
    session_id = message["uploadId"]
    head = _session_for_moves(session_id, hold_ok=True)
    if head is None:
        # Settled or ended already: a redelivered last range still makes sure the session is settled.
        settle_session(session_id, deadline)
        return
    limit = max(1, min(us.to_int(message.get("limit"), us.MOVE_RANGE_LIMIT), 100))
    after = message.get("afterFileId") or ""
    env = _environment(head, deadline)
    # Walk the pages inside this invocation. A continuation message is sent only when the time runs out, so a
    # session of any size needs a few hops (one per invocation), never one per page: a self-message chain
    # of many hops is dropped by the recursive-loop detection of Lambda.
    while True:
        start = {"uploadId": session_id, "fileId": after} if after else None
        rows, next_key = us.query_files_page(files_table, session_id, start, limit, projection="fileId, #state",
                                             consistent=True)
        movable = [r["fileId"] for r in rows if r.get("state") in (us.FILE_UPLOADED, us.FILE_MOVING)]
        _outcomes, unreached = _move_many(movable, env)
        if unreached:
            previous = [r["fileId"] for r in rows if r["fileId"] < unreached]
            _continue_range(head, session_id, previous[-1] if previous else after, limit)
            return
        if not next_key:
            break
        after = next_key["fileId"]
        if _session_for_moves(session_id, hold_ok=True) is None:
            return  # cancelled or ended during the sweep: nothing more moves, the cleanup removes what is staged
        _store_cursor(head, after)
        if time.monotonic() > deadline:
            _continue_range(head, session_id, after, limit)
            return
    settle_session(session_id, deadline)


def _store_cursor(head: dict, after: str) -> None:
    """Remember how far the sweep got, so the reconcile of a stuck session resumes there and not at page one.
    Best effort: a lost write only costs a rescan."""
    try:
        uploads_table.update_item(
            Key=us.head_key(head), UpdateExpression="SET moveCursor = :c",
            ConditionExpression="#s = :completing", ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": after, ":completing": us.SESSION_COMPLETING})
    except Exception as error:
        logger.info(f"The move cursor was not stored: {type(error).__name__}")


def _continue_range(head: dict, session_id: str, after: str, limit: int) -> None:
    _store_cursor(head, after)
    _enqueue({"type": us.MESSAGE_MOVE_RANGE, "uploadId": session_id, "afterFileId": after, "limit": limit})


def _handle_complete_file(message: dict, deadline: float) -> None:
    session_id, file_id = message["uploadId"], message["fileId"]
    head = us.get_head(uploads_table, session_id)
    if head is None or head.get("status") not in (us.SESSION_OPEN, us.SESSION_COMPLETING):
        return
    item = us.get_file(files_table, session_id, file_id)
    if not item or item.get("state") != us.FILE_PENDING:
        return
    status, result = complete_staged_file(s3, uploads_table, files_table, head, item, deadline)
    if status == 202:
        raise Retry("listing the parts did not finish")
    if status == 409 and result.get("status") == "partsChanged":
        rounds = us.to_int(message.get("round"), 0) + 1
        if rounds >= PARTS_CHANGED_MAX_ROUNDS:
            logger.warning(f"A session file's parts kept changing during {rounds} completions: it is failed")
            fail_changing_file(s3, uploads_table, files_table, head, item)
            return
        # Another client is still sending this file's parts: complete it again once that has had time to stop.
        _enqueue({"type": us.MESSAGE_COMPLETE_FILE, "uploadId": session_id, "fileId": file_id, "round": rounds},
                 PARTS_CHANGED_DELAY_SECONDS)
        return
    if status == 200 and head.get("completionMode") == us.COMPLETION_MODE_AUTO_MOVE \
            and result.get("state") == us.FILE_UPLOADED:
        _enqueue({"type": us.MESSAGE_MOVE_FILES, "uploadId": session_id, "fileIds": [file_id]})
    # 409 (parts missing, upload gone) and 422 (mismatch, the file failed) are answers for the client, which
    # reads the file's state and repeats the file complete.


def _sweep_landed_objects(session_id: str, head: dict, deadline: float) -> Optional[int]:
    """After a session was cancelled because its asset was removed or archived, delete the objects this session wrote
    at its files' final keys after the cancel (a move that was past its check when the cancel landed). An object is
    deleted only when its version is the one recorded on the file item or it carries the file's move token, and
    never any other version. A file that landed before the cancel (DONE, moved before ``cancelledAt``) is left.
    Returns how many objects were removed, or None when the time ran out."""
    cancelled_at = head.get("cancelledAt") or ""
    removed = 0
    start = None
    while True:
        items, start = us.query_files_page(files_table, session_id, start, 200, deadline=deadline, consistent=True)
        for item in items:
            if not item.get("moveToken") or not item.get("finalKey") or not item.get("stagedBucket"):
                continue
            if item.get("state") == us.FILE_DONE and (item.get("movedAt") or "") < cancelled_at:
                continue
            if _remove_own_object(item):
                removed += 1
        if start is None:
            return removed
        if time.monotonic() > deadline:
            return None


def _remove_own_object(item: dict) -> bool:
    """Delete the version of the file's final key that this session wrote. True when one was deleted."""
    bucket, key, token = item["stagedBucket"], item["finalKey"], item["moveToken"]
    recorded = item.get("finalVersionId")
    try:
        kwargs = {"Bucket": bucket, "Key": key}
        if recorded:
            kwargs["VersionId"] = recorded
        head = s3.head_object(**kwargs)
    except ClientError as error:
        if _is_missing(error) or error.response.get("Error", {}).get("Code") == "405":
            head = None
        else:
            raise
    if head is None and recorded:
        # The recorded version is gone: look at the current object too.
        try:
            head = s3.head_object(Bucket=bucket, Key=key)
        except ClientError as error:
            if _is_missing(error):
                return False
            raise
    if head is None or not is_own_upload_object(head, token):
        return False
    version = head.get("VersionId")
    delete = {"Bucket": bucket, "Key": key}
    if version and version != "null":
        delete["VersionId"] = version
    s3.delete_object(**delete)
    return True


def _handle_cleanup_check(message: dict, deadline: float) -> None:
    session_id = message["uploadId"]
    head = us.get_head(uploads_table, session_id)
    if head is not None and head.get("status") == us.SESSION_COMPLETING:
        # Files of this session may still be moving: nothing is cleaned while any file is not settled. Look
        # again later; the settle chain ends the session.
        _enqueue({"type": us.MESSAGE_CLEANUP_CHECK, "uploadId": session_id}, us.CLEANUP_CHECK_DELAY_SECONDS)
        return
    if head is None or head.get("status") != us.SESSION_CANCELLED:
        return
    # The cleanup of cancel ran once; this repeats it: an abort can race parts in flight, and a part-URL call
    # that claimed creation before the cancel can have stored an upload id on a file the cancel marked CANCELLED.
    cleaned, failed, finished = us.cleanup_files(files_table, s3, session_id, us.FILE_CANCELLED, deadline)
    if not finished or failed:
        raise Retry("the cleanup of a cancelled session is not finished")
    if head.get("cancelledReason") == "assetRemoved":
        wait = us.to_int(head.get("cancelledEpoch")) + moves.MOVE_LEASE_SECONDS + LEASE_GRACE_SECONDS - us.now_epoch()
        if wait > 0:
            # A move that started before the cancel can still land until its lease ends: look again then.
            _enqueue({"type": us.MESSAGE_CLEANUP_CHECK, "uploadId": session_id}, delay_seconds=min(wait, 900))
            return
        removed = _sweep_landed_objects(session_id, head, deadline)
        if removed is None:
            raise Retry("the sweep of a removed asset's leftovers is not finished")
        if removed:
            _audit("uploadSessionLeftoversRemoved", database_id=head.get("databaseId"), asset_id=head.get("assetId"),
                   entity_id=session_id, on_behalf_of=head.get("UserId"), details={"removed": removed})
    us.mark_cleanup_verified(uploads_table, head)
    _audit("uploadSessionCleanup", database_id=head.get("databaseId"), asset_id=head.get("assetId"),
           entity_id=session_id, on_behalf_of=head.get("UserId"), details={"cleaned": cleaned})


def _recheck_completing(session_id: str, deadline: float) -> None:
    """The delayed look at a session that was completed (queued by the complete call and by this function).
    While the session is still COMPLETING it first queues its successor, so a crash below leaves a message
    that looks again; then it settles the session when nothing is left to move, and otherwise asks for the
    moves again (a move message that was dead-lettered or lost has no reader, and every move is repeat-safe)."""
    head = us.get_head(uploads_table, session_id)
    if head is None or head.get("status") != us.SESSION_COMPLETING:
        settle_session(session_id, deadline)  # also sends the event of a session settled without one
        return
    _enqueue({"type": us.MESSAGE_SETTLE, "uploadId": session_id, "recheck": True}, us.SETTLE_RECHECK_DELAY_SECONDS)
    if settle_session(session_id, deadline) == "waiting":
        _enqueue({"type": us.MESSAGE_MOVE_RANGE, "uploadId": session_id,
                  "afterFileId": str(head.get("moveCursor") or ""), "limit": us.MOVE_RANGE_LIMIT})


def _handle_settle(message: dict, deadline: float) -> None:
    if message.get("recheck") is True:
        _recheck_completing(message["uploadId"], deadline)
        return
    settle_session(message["uploadId"], deadline)


HANDLERS = {
    us.MESSAGE_MOVE_FILES: _handle_move_files,
    us.MESSAGE_MOVE_RANGE: _handle_move_range,
    us.MESSAGE_COMPLETE_FILE: _handle_complete_file,
    us.MESSAGE_CLEANUP_CHECK: _handle_cleanup_check,
    us.MESSAGE_SETTLE: _handle_settle,
}


def _valid(message: Any) -> bool:
    return (isinstance(message, dict) and message.get("v") == us.MESSAGE_VERSION and message.get("type") in HANDLERS
            and us.SESSION_ID_REGEX.match(str(message.get("uploadId", ""))) is not None)


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Dict[str, List[Dict[str, str]]]:
    failures: List[Dict[str, str]] = []
    _invocation["event"] = event
    try:
        remaining = float(context.get_remaining_time_in_millis()) / 1000
    except Exception:
        remaining = 300.0
    deadline = time.monotonic() + max(remaining - TIME_MARGIN_SECONDS, 10)
    for record in event.get("Records", []):
        identifier = batch_item_identifier(record)
        try:
            message = json.loads(record.get("body") or "{}")
            if not _valid(message):
                # A message nobody can fix by retrying still must not vanish: it is reported as failed, so it
                # is redelivered, reaches the dead-letter queue and raises its alarm (a producer bug is visible).
                logger.error("A finaliser message was invalid and goes to the dead-letter queue")
                failures.append({"itemIdentifier": identifier})
                continue
            HANDLERS[message["type"]](message, deadline)
        except Retry as reason:
            logger.info(f"A finaliser message will be retried: {reason}")
            failures.append({"itemIdentifier": identifier})
        except Exception as error:
            # The message names a session and a key: log the error type only.
            logger.error(f"A finaliser message failed: {type(error).__name__}")
            failures.append({"itemIdentifier": identifier})
    return {"batchItemFailures": failures}
