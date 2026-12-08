#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Compliance notifications helper.

Publishes compliance event notifications to asset SNS topics,
following the existing VAMS per-asset subscription pattern. Before each
publish, every subscriber who may no longer view the asset leaves the topic
(`common/notificationRecipients.py`); when that check cannot be completed,
nothing is published for the event.
"""

from typing import Dict, Optional

import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config

from common.notificationRecipients import clear_recipients
from common.resourceNames import ResourceKeys, get_table_name
from customLogging.logger import safeLogger

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb_client = boto3.client("dynamodb", config=retry_config)
sns_client = boto3.client("sns", config=retry_config)
logger = safeLogger(service_name="ComplianceNotifications")
deserializer = TypeDeserializer()

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading resource names")
    raise e


# An SNS subject must be printable ASCII without line breaks and shorter than 100 characters.
SNS_SUBJECT_MAX_LENGTH = 99
SUBJECT_ELLIPSIS = "..."


def build_subject(prefix: str, asset_name: str, suffix: str) -> str:
    """The subject `<prefix> <asset name> - <suffix>` within the SNS subject rules. The fixed words
    are always kept whole. A name that does not fit is cut at the end and given an ellipsis, so the
    subject never ends in the middle of the fixed words and no name is cut without one. A character
    SNS refuses (non-ASCII, a control character, a line break) in the name becomes `?` or a space.
    The message body carries the full, unaltered name."""
    clean = "".join(
        " " if ch in "\r\n\t" else (ch if " " <= ch <= "~" else "?")
        for ch in (asset_name or ""))
    clean = " ".join(clean.split())
    fixed = f"{prefix}  - {suffix}"
    room = SNS_SUBJECT_MAX_LENGTH - len(fixed)
    if len(clean) > room:
        keep = max(room - len(SUBJECT_ELLIPSIS), 0)
        clean = clean[:keep].rstrip() + SUBJECT_ELLIPSIS
    return f"{prefix} {clean} - {suffix}"[:SNS_SUBJECT_MAX_LENGTH]


def notify_quarantine(
    database_id: str,
    asset_id: str,
    schema_name: str,
    rule_failures: Optional[list] = None,
):
    """Notify subscribers that an asset has been quarantined."""
    asset_name, topic_arn, asset_row = _get_asset_topic(database_id, asset_id)
    if not topic_arn:
        return

    failures_text = ""
    if rule_failures:
        failures_text = "\n    Failed rules:\n"
        for failure in rule_failures[:10]:
            failures_text += f"      - {failure}\n"

    message = f"""
    Dear Subscriber,

    Asset '{asset_name}' has been QUARANTINED due to compliance failure.

    Database: {database_id}
    Asset: {asset_id}
    Schema: {schema_name}
{failures_text}
    The asset does not meet the compliance requirements defined in the
    schema. Please review and remediate, then re-upload or request an
    exception.

    Best Regards,
    VAMS Compliance System
    """

    _publish(
        topic_arn,
        message,
        subject=build_subject("[QUARANTINED]", asset_name, "compliance failure"),
        database_id=database_id,
        asset_id=asset_id,
        asset_row=asset_row,
    )


def notify_cascade_pending(
    database_id: str,
    asset_id: str,
    cascade_id: str,
    child_count: int,
):
    """Notify subscribers that a cascade is awaiting approval. `child_count` is the audit entry's
    `childCount`: the direct children that are not archived (`cascadeAuditSummary.opened_details`).
    This one message goes to every subscriber, so it counts no archived child."""
    asset_name, topic_arn, asset_row = _get_asset_topic(database_id, asset_id)
    if not topic_arn:
        return

    message = f"""
    Dear Subscriber,

    A compliance cascade has been triggered for asset '{asset_name}'.

    Database: {database_id}
    Asset: {asset_id}
    Cascade ID: {cascade_id}
    Downstream assets affected: {child_count}

    This cascade requires approval before downstream assets are
    re-evaluated. Please review and approve or reject via the VAMS
    compliance API or UI.

    Best Regards,
    VAMS Compliance System
    """

    _publish(
        topic_arn,
        message,
        subject=build_subject("[CASCADE PENDING]", asset_name, "approval required"),
        database_id=database_id,
        asset_id=asset_id,
        asset_row=asset_row,
    )


def notify_cascade_completed(
    database_id: str,
    asset_id: str,
    cascade_id: str,
    results_summary: Dict[str, int],
    other_database_nodes: int = 0,
):
    """Notify subscribers that a cascade has completed execution. `results_summary` is the node
    count per status the audit entry shares with every reader: the descendants in the parent's
    database, less those skipped as archived (`cascadeAuditSummary.completion_details`), which only
    a reader who may see those archived assets may count. `other_database_nodes` is the number of
    descendants in other databases (`other_database_node_count`), given without their ids, names or
    results: this one message goes to every subscriber, whatever databases each may read."""
    asset_name, topic_arn, asset_row = _get_asset_topic(database_id, asset_id)
    if not topic_arn:
        return

    summary_lines = "\n".join(
        f"      {status}: {count}"
        for status, count in results_summary.items()
    ) or "      none"
    other_lines = (
        f"\n    Downstream assets in other databases: {other_database_nodes}"
        " (their results are not listed here)\n"
        if other_database_nodes > 0 else ""
    )

    message = f"""
    Dear Subscriber,

    The compliance cascade for asset '{asset_name}' has completed.

    Database: {database_id}
    Asset: {asset_id}
    Cascade ID: {cascade_id}

    Results:
{summary_lines}
{other_lines}
    Best Regards,
    VAMS Compliance System
    """

    _publish(
        topic_arn,
        message,
        subject=build_subject("[CASCADE COMPLETE]", asset_name, "re-evaluation finished"),
        database_id=database_id,
        asset_id=asset_id,
        asset_row=asset_row,
    )


def _get_asset_topic(
    database_id: str, asset_id: str
) -> tuple:
    """Look up the asset name, SNS topic ARN and stored record (deserialized) from the asset
    table. The whole record is read: the subscriber check decides on the fields it carries."""
    try:
        resp = dynamodb_client.query(
            TableName=asset_table_name,
            KeyConditionExpression=(
                "assetId = :asset_id AND databaseId = :database_id"
            ),
            ExpressionAttributeValues={
                ":asset_id": {"S": asset_id},
                ":database_id": {"S": database_id},
            },
        )
        items = resp.get("Items", [])
        if not items:
            return ("", "", {})
        item = items[0]
        asset_name = item.get("assetName", {}).get("S", asset_id)
        topic_arn = item.get("snsTopic", {}).get("S", "")
        asset_row = {name: deserializer.deserialize(value) for name, value in item.items()}
        return (asset_name, topic_arn, asset_row)
    except Exception as e:
        logger.exception(f"Failed to look up asset topic: {e}")
        return ("", "", {})


def _publish(topic_arn: str, message: str, subject: str, *, database_id: str, asset_id: str,
             asset_row: dict):
    """Publish a message to the asset's SNS topic, once every subscriber who may no longer view
    the asset has left it. Fail closed: when that check cannot be completed, nothing is published;
    nothing is published either when no subscriber is left. Never raises."""
    try:
        notified = clear_recipients(topic_arn, asset_row, database_id, asset_id)
    except Exception as e:
        logger.exception(f"Subscriber check failed; the notification for asset {asset_id} is not sent: {e}")
        return
    if notified == 0:
        logger.info(f"No subscriber of asset {asset_id} to notify")
        return
    try:
        sns_client.publish(
            TopicArn=topic_arn,
            Message=message,
            Subject=subject,
        )
        logger.info(f"Published notification to {topic_arn}")
    except Exception as e:
        logger.exception(f"Failed to publish notification: {e}")
