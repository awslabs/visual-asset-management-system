#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Favorites and usage counters cleanup of a permanently deleted asset (#3103; SQS-invoked).

The queue `FavoritesCleanupQueue` is subscribed to the asset indexer topic with a filter that admits only a
DynamoDB stream REMOVE of the asset table (the same relay the compliance trigger reads), so no existing
handler changes: `assetService.delete_asset_permanent` is not touched. A REMOVE is an archive, an unarchive
or a permanent delete. This handler reads the asset table (strongly consistent) for both partitions of the
asset and acts only when neither holds a row, which is a permanent delete. An archive and an unarchive find
a row and change nothing, so archived assets keep their favorites and counts and get them back on restore.

Then `common/favoritesCleanup.cleanup_asset` removes the asset's favorites (each in the transaction that
keeps the per-user counter and the favorite counts exact) and its usage counter rows. The work is bounded by
that asset's own rows, repeats safely, and a run that reaches the Lambda's time budget reports its record as
failed after shortening that message's visibility to a few seconds (`ChangeMessageVisibility`), so the next run
starts almost at once instead of after the queue's visibility timeout. Rows already removed are not touched
twice, so each run makes progress: an asset with 50,000 favoriting users takes about five runs, well under the
queue's 25 receives. After the receive limit the record waits in the dead-letter queue, which has an alarm, and
can be redriven.

A record that is not an asset-table REMOVE (it cannot reach this queue through the filter, but the handler
does not rely on the filter) is dropped, and a record whose message cannot be read is dropped with a log
line, not retried.
"""

import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import boto3
from botocore.config import Config

from common.favoritesCleanup import OutOfTime, cleanup_asset
from common.resourceNames import ResourceKeys, get_table_name
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger
from models.usageMetrics import format_event_time

logger = safeLogger(service_name="FavoritesCleanup")
retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)
sqs_client = boto3.client("sqs", config=retry_config)

ARCHIVED_SUFFIX = "#deleted"
DEADLINE_MARGIN_SECONDS = 20
# How soon a run that ran out of time is delivered again.
CONTINUE_VISIBILITY_SECONDS = 5
ENV_QUEUE_URL = "FAVORITES_CLEANUP_QUEUE_URL"
# Keys that name another table's stream record (metadata, links, file attributes).
OTHER_TABLE_KEYS = ("metadataKey", "assetLinkId", "attributeKey")

try:
    asset_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
except Exception as error:
    logger.exception("Failed resolving resource names")
    raise error


def message_from_record(record) -> Optional[Dict[str, Any]]:
    """The indexer message of one SQS record: the body is the SNS notification and its `Message` is the
    DynamoDB stream record (a body that is not an envelope is the message itself)."""
    body = record.get("body") if isinstance(record, dict) else None
    try:
        payload = json.loads(body) if isinstance(body, str) else body
        if isinstance(payload, dict) and payload.get("Type") == "Notification" and "Message" in payload:
            payload = json.loads(payload["Message"]) if isinstance(payload["Message"], str) \
                else payload["Message"]
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def asset_ids_of_removal(message: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """(live databaseId, assetId) of an asset-table REMOVE, else None."""
    if message.get("eventName") != "REMOVE":
        return None
    keys = (message.get("dynamodb") or {}).get("Keys") or {}
    if any(name in keys for name in OTHER_TABLE_KEYS):
        return None
    database_id = (keys.get("databaseId") or {}).get("S")
    asset_id = (keys.get("assetId") or {}).get("S")
    if not database_id or not asset_id:
        return None
    if database_id.endswith(ARCHIVED_SUFFIX):
        database_id = database_id[:-len(ARCHIVED_SUFFIX)]
    return database_id, asset_id


def removal_time(message: Dict[str, Any]) -> Optional[str]:
    """The event time (`YYYY-MM-DDTHH:MM:SS.mmmZ`) of the stream record's change: `ApproximateCreationDateTime`
    is epoch seconds rounded down. None when absent (the run then relies on `still_gone` alone)."""
    value = (message.get("dynamodb") or {}).get("ApproximateCreationDateTime")
    try:
        return format_event_time(datetime.fromtimestamp(float(value), timezone.utc))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _row_exists(database_id: str, asset_id: str) -> bool:
    response = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                    ConsistentRead=True, ProjectionExpression="assetId")
    return bool(response.get("Item"))


def asset_is_gone(database_id: str, asset_id: str) -> bool:
    """No row in the live partition and none in the archived one: a permanent delete."""
    return not (_row_exists(database_id, asset_id)
                or _row_exists(f"{database_id}{ARCHIVED_SUFFIX}", asset_id))


def expedite(record) -> None:
    """Make a record visible again within seconds. Best effort: if it fails the queue's visibility timeout
    delivers the record later, which only slows the cleanup."""
    queue_url = os.environ.get(ENV_QUEUE_URL)
    handle = record.get("receiptHandle") if isinstance(record, dict) else None
    if not queue_url or not handle:
        return
    try:
        sqs_client.change_message_visibility(QueueUrl=queue_url, ReceiptHandle=handle,
                                             VisibilityTimeout=CONTINUE_VISIBILITY_SECONDS)
    except Exception as error:
        logger.warning(f"Cleanup record visibility not shortened ({type(error).__name__})")


def _deadline(context) -> float:
    try:
        remaining = context.get_remaining_time_in_millis() / 1000
    except Exception:
        remaining = 60
    return time.monotonic() + max(1, remaining - DEADLINE_MARGIN_SECONDS)


@audited_handler
def lambda_handler(event, context):
    """Clean up each permanently deleted asset of one SQS batch; returns `batchItemFailures`."""
    deadline = _deadline(context)
    failures = []
    seen = set()
    for record in (event.get("Records", []) if isinstance(event, dict) else []):
        record_id = record.get("messageId", "") if isinstance(record, dict) else ""
        message = message_from_record(record)
        ids = asset_ids_of_removal(message) if message else None
        if not ids:
            logger.info("Queue record is not an asset removal, dropped")
            continue
        if ids in seen:
            continue  # the live and the archived row of one asset can each raise a REMOVE
        try:
            if not asset_is_gone(*ids):
                continue  # an archive or an unarchive: the favorites and counts stay
            counts = cleanup_asset(ids[0], ids[1], deadline, removal_time(message),
                                   lambda ids=ids: asset_is_gone(*ids))
            seen.add(ids)
            logger.info(f"Asset cleanup finished: favoritesRemoved={counts['favoritesRemoved']} "
                        f"counterRowsDeleted={counts['counterRowsDeleted']}")
        except OutOfTime:
            logger.warning("Asset cleanup ran out of time; the record is delivered again shortly")
            expedite(record)
            failures.append({"itemIdentifier": record_id})
        except Exception as error:
            # Only the type: an error text can carry key values.
            logger.warning(f"Asset cleanup failed ({type(error).__name__})")
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": [f for f in failures if f["itemIdentifier"]]}
