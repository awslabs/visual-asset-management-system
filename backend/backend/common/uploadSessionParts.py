# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Completing a session file's multipart upload into staging (#1528).

Shared by the file-complete routes (``uploadSessionService``, files up to 1 GiB and 1,000 parts) and
the finaliser's ``completeFile`` message (larger files). The caller passes its S3 client and table
handles; nothing here builds one. ``ListParts`` is the source of truth: every part must be present at
the planned size, and the total must equal the declared size, before the upload is completed.
"""

from typing import Callable, Optional, Tuple

from botocore.exceptions import ClientError

from common import uploadSessions as us
from customLogging.logger import safeLogger

logger = safeLogger()

MSG_PART_MISMATCH = "The uploaded parts do not match the file as registered."
MSG_COMPLETE_REJECTED = "S3 rejected the uploaded parts."
MSG_PARTS_CHANGED = ("The file's parts changed while it was being completed: another upload of this file may "
                     "still be running. Complete the file again when that upload has stopped.")


def missing_parts_message(count: int) -> str:
    """The text of a 409 for a file whose parts S3 does not all hold: the count, so a client resumes."""
    return f"{count} part(s) of this file are not stored yet. Send the missing parts, then complete the file again."


def bump(uploads_table, head: dict, counter: str, delta: int) -> None:
    """Advisory per-state counter on the head (settle recounts by counting file items)."""
    if not delta:
        return
    try:
        uploads_table.update_item(Key=us.head_key(head), UpdateExpression="ADD #c :d",
                                  ExpressionAttributeNames={"#c": counter}, ExpressionAttributeValues={":d": delta})
    except Exception as error:
        logger.info(f"A session counter was not updated: {type(error).__name__}")


def mark_uploaded(uploads_table, files_table, head: dict, item: dict, version_id: Optional[str]) -> Tuple[int, dict]:
    extra = {"uploadedAt": us.iso()}
    if version_id:
        extra["stagedVersionId"] = version_id
    moved = us.transition_file(files_table, item["uploadId"], item["fileId"], (us.FILE_PENDING,), us.FILE_UPLOADED,
                               extra)
    if moved:
        bump(uploads_table, head, "filesUploaded", 1)
    return 200, {"fileId": item["fileId"], "state": us.FILE_UPLOADED, "status": "completed"}


def landed_or_lost(s3, uploads_table, files_table, item: dict) -> Tuple[int, dict]:
    """NoSuchUpload at completion: another call may have completed it. A staged object of the declared
    size counts as success; otherwise the upload is gone and the file must be uploaded again."""
    try:
        head = s3.head_object(Bucket=item["stagedBucket"], Key=item["stagedKey"])
    except ClientError as error:
        if not us.is_no_such_upload(error):
            raise
        us.reset_multipart(files_table, item, item.get("s3UploadId", ""))
        return 409, {"fileId": item["fileId"], "state": us.FILE_PENDING, "status": "reupload"}
    if us.to_int(head.get("ContentLength")) == us.to_int(item["sizeBytes"]):
        session_head = us.get_head(uploads_table, item["uploadId"]) or {}
        return mark_uploaded(uploads_table, files_table, session_head, item, head.get("VersionId"))
    us.reset_multipart(files_table, item, item.get("s3UploadId", ""))
    return 409, {"fileId": item["fileId"], "state": us.FILE_PENDING, "status": "reupload"}


def _fail_file(uploads_table, files_table, head: dict, item: dict, code: str, message: str) -> None:
    us.transition_file(files_table, item["uploadId"], item["fileId"], (us.FILE_PENDING,), us.FILE_FAILED,
                       {"error": {"code": code, "message": message}})
    bump(uploads_table, head, "filesFailed", 1)


def fail_changing_file(s3, uploads_table, files_table, head: dict, item: dict) -> None:
    """Give up on a file whose parts kept changing while it was being completed: abort its multipart upload
    and fail it with ``partsChanged`` (the client re-opens it with a part request)."""
    if item.get("s3UploadId"):
        us.abort_multipart(s3, item["stagedBucket"], item["stagedKey"], item["s3UploadId"])
    _fail_file(uploads_table, files_table, head, item, "partsChanged", MSG_PARTS_CHANGED)


def complete_staged_file(s3, uploads_table, files_table, head: dict, item: dict, deadline: Optional[float] = None,
                         before_list_parts: Optional[Callable[[], None]] = None) -> Tuple[int, dict]:
    """Verify the file's uploaded parts and complete its multipart upload into staging, then mark it
    UPLOADED. The file must be PENDING with its multipart upload created.

    Returns (http status, file result): 200 completed, 202 the listing did not finish in time (call
    again), 409 parts missing (``incomplete`` with ``missingParts``; nothing is aborted: the client sends
    them) or parts rewritten while completing (``partsChanged``; the file stays PENDING), 422 a part or the
    total does not match what was declared (the upload is aborted and the file FAILED). ``before_list_parts``
    runs just before the first ``ListParts`` (the route's rate limits)."""
    base = {"fileId": item["fileId"]}
    size = us.to_int(item["sizeBytes"])
    part_size = us.to_int(item["partSizeBytes"])
    count = us.to_int(item["partCount"])
    upload_id = item.get("s3UploadId")
    if not upload_id:
        return 409, {**base, "state": item.get("state"), "status": "incomplete", "missingParts": count,
                     "message": missing_parts_message(count)}
    if before_list_parts:
        before_list_parts()
    bucket, key = item["stagedBucket"], item["stagedKey"]
    # S3 answers InvalidPart when a part was rewritten between the listing and the completion: another
    # client (an earlier run that is still alive, or a second tool on the same session) sent the same part
    # again. The ETags are taken from the listing and never computed here. With SSE-KMS a part's ETag is not
    # the MD5 of its data, so every rewrite of the same bytes changes it (with SSE-S3 it does not, which is
    # why only KMS buckets see this). The first rejection re-reads the parts and completes once more; a
    # second InvalidPart leaves the file PENDING and answers 409 partsChanged, so the client completes it
    # again later. Nothing is aborted: every part S3 holds is still good.
    for attempt in (1, 2):
        try:
            parts, _marker, complete = us.list_parts(s3, bucket, key, upload_id, deadline=deadline)
        except ClientError as error:
            if us.is_no_such_upload(error):
                return landed_or_lost(s3, uploads_table, files_table, item)
            raise
        if not complete:
            return 202, {**base, "state": us.FILE_PENDING, "status": "pending"}
        by_number = {us.to_int(p["PartNumber"]): p for p in parts}
        extra = [n for n in by_number if n < 1 or n > count]
        wrong = [n for n, p in by_number.items() if 1 <= n <= count and us.to_int(p.get("Size")) !=
                 us.part_length(size, part_size, n)]
        absent = [n for n in range(1, count + 1) if n not in by_number]
        total = sum(us.to_int(p.get("Size")) for p in parts)
        if extra or wrong or (not absent and total != size):
            us.abort_multipart(s3, bucket, key, upload_id)
            _fail_file(uploads_table, files_table, head, item, "partMismatch", MSG_PART_MISMATCH)
            return 422, {**base, "state": us.FILE_FAILED, "status": "mismatch"}
        if absent:
            return 409, {**base, "state": us.FILE_PENDING, "status": "incomplete", "missingParts": len(absent),
                         "message": missing_parts_message(len(absent))}

        algorithm = us.CHECKSUM_ALGORITHMS.get(head.get("checksumAlgorithm", ""))
        parts_payload = []
        for number in range(1, count + 1):
            entry = {"PartNumber": number, "ETag": by_number[number]["ETag"]}
            if algorithm:
                field = f"Checksum{algorithm}"
                if by_number[number].get(field):
                    entry[field] = by_number[number][field]
            parts_payload.append(entry)
        try:
            response = s3.complete_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id,
                                                    MultipartUpload={"Parts": parts_payload})
            break
        except ClientError as error:
            if us.is_no_such_upload(error):
                return landed_or_lost(s3, uploads_table, files_table, item)
            code = error.response.get("Error", {}).get("Code", "")
            if code in ("InvalidPart", "InvalidPartOrder", "EntityTooSmall", "BadDigest"):
                # The code and the part numbers help find the cause; no ETag, key or upload id is logged.
                listed = sorted(by_number)
                logger.warning(f"S3 refused to complete a session file (attempt {attempt}): code {code}, "
                               f"{len(parts_payload)} parts sent, expected {count}, {len(listed)} listed "
                               f"(parts {listed[0] if listed else '-'} to {listed[-1] if listed else '-'})")
                if attempt == 1 and code in ("InvalidPart", "BadDigest"):
                    continue
                if code == "InvalidPart":
                    return 409, {**base, "state": us.FILE_PENDING, "status": "partsChanged",
                                 "missingParts": 0, "message": MSG_PARTS_CHANGED}
                us.abort_multipart(s3, bucket, key, upload_id)
                _fail_file(uploads_table, files_table, head, item, "completeRejected", MSG_COMPLETE_REJECTED)
                return 422, {**base, "state": us.FILE_FAILED, "status": "mismatch"}
            raise
    return mark_uploaded(uploads_table, files_table, head, item, response.get("VersionId"))
