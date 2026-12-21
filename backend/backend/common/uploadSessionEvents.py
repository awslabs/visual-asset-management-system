# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The lifecycle events of a resumable upload session on the orchestration bus (#1528, #1564).

``uploadSession.completed`` is emitted once when the session settles (every file terminal) and
``uploadSession.expired`` once when an expired session has been cleaned. #1564 owns the contract, so
this module defines no second shape: the detail carries identifiers, the requester, the session's
options and the count of files in each state. The per-file list is never in the event (a claim check
is a later addition of #1564); nothing in it names a bucket, key or S3 upload id.

Exactly once: the writer claims the event with a conditional write of ``eventEmittedAt`` on the head
BEFORE it publishes, so concurrent or redelivered writers cannot both emit. A publish that fails
releases the claim and raises, so the redelivered message emits it. With no bus or no event source
prefix configured nothing is claimed and nothing is sent (the connector system is not deployed).
"""

import json
from typing import Dict, Optional

from botocore.exceptions import ClientError

from common import uploadSessions as us
from customLogging.logger import safeLogger

logger = safeLogger()

DETAIL_TYPE_COMPLETED = "uploadSession.completed"
DETAIL_TYPE_EXPIRED = "uploadSession.expired"
DETAIL_TYPES = (DETAIL_TYPE_COMPLETED, DETAIL_TYPE_EXPIRED)
DETAIL_VERSION = 1


def event_source(event_source_prefix: str, session_id: str) -> str:
    """EventBridge ``Source``: '<eventSourcePrefix>.uploadSession.<sessionId>' (the shape the
    workflow execution events use, so the bus rule that matches the prefix covers it)."""
    return f"{event_source_prefix}.uploadSession.{session_id}"


def event_detail(head: dict, counts: Dict[str, int], status: str) -> dict:
    detail = {
        "version": DETAIL_VERSION,
        "sessionId": head["uploadId"],
        "databaseId": head.get("databaseId", ""),
        "assetId": head.get("assetId", ""),
        "requester": head.get("UserId", ""),
        "status": status,
        "options": {
            "completionMode": head.get("completionMode", us.COMPLETION_MODE_AUTO_MOVE),
            "skipFailed": bool(head.get("skipFailed", False)),
            "checksumAlgorithm": head.get("checksumAlgorithm", us.CHECKSUM_NONE),
        },
        "counts": {state: int(counts.get(state, 0)) for state in us.FILE_STATES},
        "fileCount": int(sum(counts.values())),
        "createdAt": head.get("createdAt", ""),
        "completedAt": head.get("completedAt", "") or us.iso(),
    }
    if head.get("groupId"):
        detail["options"]["groupId"] = head["groupId"]
    return detail


def event_entry(event_bus: str, event_source_prefix: str, detail_type: str, head: dict, counts: Dict[str, int],
                status: str) -> dict:
    """One ``put_events`` entry."""
    if detail_type not in DETAIL_TYPES:
        raise ValueError(f"Unknown upload session event {detail_type}")
    return {"EventBusName": event_bus, "Source": event_source(event_source_prefix, head["uploadId"]),
            "DetailType": detail_type, "Detail": json.dumps(event_detail(head, counts, status))}


def claim_event(uploads_table, head: dict) -> bool:
    """Claim the session's one event (``eventEmittedAt``). True for exactly one caller."""
    try:
        uploads_table.update_item(
            Key=us.head_key(head), UpdateExpression="SET eventEmittedAt = :now",
            ConditionExpression="attribute_not_exists(eventEmittedAt)", ExpressionAttributeValues={":now": us.iso()})
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def release_event(uploads_table, head: dict) -> None:
    """Undo a claim whose publish failed, so a retry can emit. Best effort."""
    try:
        uploads_table.update_item(Key=us.head_key(head), UpdateExpression="REMOVE eventEmittedAt")
    except Exception as error:
        logger.warning(f"Could not release the event claim of a session: {type(error).__name__}")


def emit_once(events_client, uploads_table, event_bus: str, event_source_prefix: str, detail_type: str, head: dict,
              counts: Dict[str, int], status: str) -> bool:
    """Emit the session's event unless it was emitted. Returns True when this call published it.

    Raises when the publish failed (after releasing the claim), so the caller's retry emits it. A
    refused entry in a normal ``put_events`` response counts as a failed publish."""
    if not event_bus or not event_source_prefix:
        logger.info("No orchestration bus or event source prefix configured; the upload session event is skipped")
        return False
    if not claim_event(uploads_table, head):
        return False
    try:
        response: Optional[dict] = events_client.put_events(
            Entries=[event_entry(event_bus, event_source_prefix, detail_type, head, counts, status)])
        if (response or {}).get("FailedEntryCount"):
            raise RuntimeError("EventBridge refused the upload session event")
    except Exception as error:
        release_event(uploads_table, head)
        logger.error(f"The upload session event was not published: {type(error).__name__}")
        raise
    return True
