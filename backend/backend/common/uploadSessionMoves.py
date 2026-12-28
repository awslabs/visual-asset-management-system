# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The state writes of moving a session's staged files into their asset, and the settle of the session (#1528).

Shared by the finaliser (``handlers/assets/uploadSessionFinaliser.py``) and the large object copy
engine (``handlers/assets/largeObjectCopy.py``), which records the outcome of a session file it copied
on the file item (requirement R15) instead of on the legacy upload record's ``asyncFiles`` map.

Every write is conditional, so a repeat, a redelivered message or a concurrent duplicate never
regresses a file or settles a session twice:

    UPLOADED --claim--> MOVING --finish--> DONE
                          |  \\--release--> UPLOADED (a transient failure; retried)
                          \\----fail-----> FAILED (a refusal no retry fixes)

A claim carries a lease (``moveClaimedAt``): a worker that died leaves a MOVING file whose claim expires,
and the next worker takes it over. A file handed to the copy engine carries ``copyJobId`` and is never
taken over; the engine records its outcome. The staged object is the source of truth until DONE.

No table or client is created here: every handle is passed in.
"""

import uuid
from typing import Dict, Optional

from botocore.exceptions import ClientError

from common import uploadSessions as us
from common.uploadSessionChecks import reserved_segment

# A claim older than this is taken over. The finaliser's own timeout is 5 minutes.
MOVE_LEASE_SECONDS = 6 * 60

# Failure codes of a move, with the generic message the file shows. No bucket, key or S3 detail is
# ever put on a file item that a client reads.
MOVE_FAILURE_MESSAGES = {
    "blockedFileType": "The file type is not allowed.",
    "previewExtension": "The preview file type is not allowed.",
    "extensionNotAllowed": "The database does not accept this file type.",
    "reservedPath": "The file path is not allowed.",
    "invalidPath": "The file path is not allowed.",
    "sharedLocation": "The file path is not allowed.",
    "nestedAssetPath": "The file path is not allowed.",
    "keyTooLong": "The file path is too long.",
    "executableContent": "The file contains executable content, which is not allowed.",
    "headerUnreadable": "The uploaded file could not be read to check its content.",
    "sizeChanged": "The staged file no longer matches the file as registered.",
    "stagedMissing": "The staged file is no longer available. Upload it again.",
    "assetUnavailable": "The asset is no longer available.",
    "assetRemoved": "The asset was removed or archived while the upload was running.",
    "moveFailed": "The file could not be moved into the asset.",
    "copyFailed": "The file could not be copied into the asset.",
}


def failure_message(code: str, item: Optional[dict] = None) -> str:
    """The generic message of a failure code. A reserved folder name in the path is named (the folder the user
    chose, never the key or the file name) so the person knows what to rename."""
    if code == "reservedPath":
        segment = reserved_segment((item or {}).get("relativeKey", ""))
        if segment:
            return f"The folder name '{segment}' is reserved for system data. Rename the folder or upload without it."
    return MOVE_FAILURE_MESSAGES.get(code, MOVE_FAILURE_MESSAGES["moveFailed"])


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def claim_move(files_table, item: dict, now: Optional[int] = None) -> Optional[dict]:
    """Claim a file for moving: UPLOADED -> MOVING, or take over a MOVING file whose lease ran out.
    Counts a move attempt and keeps one ``moveToken`` for every attempt of this file, so a copy that
    landed in an earlier attempt is recognised by its token. Returns the new item, or None when the
    file is in another state, claimed by a live worker, or handed to the copy engine."""
    current = us.now_epoch() if now is None else now
    try:
        response = files_table.update_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
            UpdateExpression="SET #state = :moving, moveClaimedAt = :now, updatedAt = :u, "
                             "moveAttempts = if_not_exists(moveAttempts, :zero) + :one, "
                             "moveToken = if_not_exists(moveToken, :token)",
            ConditionExpression="attribute_not_exists(copyJobId) AND (#state = :uploaded OR "
                                "(#state = :moving AND moveClaimedAt < :stale))",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":moving": us.FILE_MOVING, ":uploaded": us.FILE_UPLOADED, ":now": current,
                                       ":u": us.iso(current), ":zero": 0, ":one": 1,
                                       ":token": uuid.uuid4().hex, ":stale": current - MOVE_LEASE_SECONDS},
            ReturnValues="ALL_NEW")
        return response.get("Attributes")
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return None
        raise


def release_move(files_table, item: dict, code: str) -> bool:
    """Give a file back after a transient failure: MOVING -> UPLOADED, only while this worker's claim
    stands, with the failure code kept for the operator. The message that carried it is retried."""
    try:
        files_table.update_item(
            Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
            UpdateExpression="SET #state = :uploaded, updatedAt = :u, lastMoveError = :code REMOVE moveClaimedAt",
            ConditionExpression="#state = :moving AND moveClaimedAt = :claim AND attribute_not_exists(copyJobId)",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":uploaded": us.FILE_UPLOADED, ":moving": us.FILE_MOVING, ":u": us.iso(),
                                       ":code": code, ":claim": item.get("moveClaimedAt")})
        return True
    except ClientError as error:
        if _code(error) == "ConditionalCheckFailedException":
            return False
        raise


def record_landed(files_table, item: dict, version_id: Optional[str]) -> None:
    """Record that the copy landed at the final key (before the staged object is deleted), so a
    retry after a failed delete deletes and finishes instead of copying again."""
    files_table.update_item(
        Key={"uploadId": item["uploadId"], "fileId": item["fileId"]},
        UpdateExpression="SET landedAt = :now, finalVersionId = :v, updatedAt = :now",
        ExpressionAttributeValues={":now": us.iso(), ":v": version_id or ""})


def finish_move(files_table, item: dict) -> bool:
    """MOVING -> DONE. True when this call wrote it (False: already DONE or in another state)."""
    moved = us.transition_file(files_table, item["uploadId"], item["fileId"], (us.FILE_MOVING,), us.FILE_DONE,
                               {"movedAt": us.iso()}, remove=("moveClaimedAt", "lastMoveError", "error"))
    return moved is not None


def fail_move(files_table, item: dict, code: str, message: Optional[str] = None) -> bool:
    """UPLOADED or MOVING -> FAILED with a generic error. Terminal: only an explicit skip or a new
    upload follows. The staged object stays until the session ends (cancel, expiry or the lifecycle
    rule remove it)."""
    failed = us.transition_file(
        files_table, item["uploadId"], item["fileId"], (us.FILE_UPLOADED, us.FILE_MOVING), us.FILE_FAILED,
        {"error": {"code": code, "message": message or failure_message(code, item)},
         "failedAt": us.iso()}, remove=("moveClaimedAt",))
    return failed is not None


def skip_move(files_table, item: dict, code: str) -> bool:
    """UPLOADED or MOVING -> SKIPPED for a file refused at move time in a session completed with
    ``skipFailed``. The generic reason stays on the item so the requester can read why."""
    skipped = us.transition_file(
        files_table, item["uploadId"], item["fileId"], (us.FILE_UPLOADED, us.FILE_MOVING), us.FILE_SKIPPED,
        {"error": {"code": code, "message": failure_message(code, item)},
         "skippedAt": us.iso(), "expiresAt": us.now_epoch() + us.CANCELLED_ITEM_TTL_SECONDS},
        remove=("moveClaimedAt",))
    return skipped is not None


def record_engine_outcome(files_table, session_id: str, file_id: str, succeeded: bool, reason: str = "",
                          over_failed: bool = False, version_id: Optional[str] = None) -> bool:
    """The large object copy engine's outcome for a session file it copied (R15). Idempotent and
    monotonic like ``uploadStatus.record_async_file_outcome``: a file moves from MOVING to one outcome, a
    repeat writes the same outcome, and only ``over_failed`` (the job was superseded as landed after a
    remover recorded it failed) turns FAILED into DONE. Raises when the write fails, so the engine's
    own retry records it. Returns True when the file is (or already was) in the recorded outcome."""
    if succeeded:
        sources = (us.FILE_MOVING, us.FILE_DONE) + ((us.FILE_FAILED,) if over_failed else ())
        extra = {"movedAt": us.iso()}
        if version_id:
            extra["finalVersionId"] = version_id
        item = us.transition_file(files_table, session_id, file_id, sources, us.FILE_DONE, extra,
                                  remove=("moveClaimedAt", "lastMoveError", "error", "failedAt"))
        return item is not None
    item = us.transition_file(
        files_table, session_id, file_id, (us.FILE_MOVING, us.FILE_FAILED), us.FILE_FAILED,
        {"error": {"code": "copyFailed", "message": MOVE_FAILURE_MESSAGES["copyFailed"]}, "failedAt": us.iso()},
        remove=("moveClaimedAt",))
    return item is not None


def settle_outcome(counts: Dict[str, int]) -> Optional[str]:
    """The final status of a COMPLETING session from its file counts, or None while a file is still to
    be moved (UPLOADED, MOVING) or not uploaded (PENDING).

    FAILED when no file landed and at least one failed, COMPLETED_WITH_ERRORS when some failed (or were
    refused) and some landed, COMPLETED otherwise (a session whose every file was skipped included)."""
    if any(counts.get(state, 0) for state in (us.FILE_PENDING, us.FILE_UPLOADED, us.FILE_MOVING)):
        return None
    failed = counts.get(us.FILE_FAILED, 0)
    done = counts.get(us.FILE_DONE, 0)
    if failed and not done:
        return us.SESSION_FAILED
    if failed:
        return us.SESSION_COMPLETED_WITH_ERRORS
    return us.SESSION_COMPLETED


def settle_head(uploads_table, head: dict, status: str, counts: Dict[str, int]) -> Optional[dict]:
    """Move a COMPLETING head to its final ``status`` (a conditional write: exactly one caller wins,
    however many receive the message). The counters are the recount, not the advisory ones the routes
    keep. Returns the new head, or None when the head was no longer COMPLETING."""
    extra = {"completedAt": us.iso(), "completedEpoch": us.now_epoch(),
             "filesDone": counts.get(us.FILE_DONE, 0), "filesFailed": counts.get(us.FILE_FAILED, 0),
             "filesSkipped": counts.get(us.FILE_SKIPPED, 0)}
    return us.set_head_status(uploads_table, head, status, (us.SESSION_COMPLETING,), extra)
