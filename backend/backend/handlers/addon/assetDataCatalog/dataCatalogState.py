# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog-state records of the Asset Data Catalog (spec 4.2, 6.5): the table keys, the commit lease and the
pending whole-asset run.

The table is ``AssetDataCatalogStateStorageTable``: partition ``databaseId:assetId``, sort key ``recordKey``,
two sparse GSIs and a TTL on ``expiresAt``. Every helper takes the table (a boto3 ``Table``) from its caller,
so a handler resolves the name once, through ``catalog_state_table_name`` (the resource-name lookup, never a
literal), and tests pass a moto table. Every write that races another writer is a conditional write; a failed
condition is an answer, never an error.
"""

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from common.resourceNames import ResourceKeys, get_table_name
from customLogging.logger import safeLogger

from .catalogLaunch import SYSTEM_LAUNCH_SCHEMA_VERSION, CatalogLaunchMessageModel

logger = safeLogger(service_name="AssetDataCatalogState")

ASSET_RECORD_KEY = "ASSET"
STATE_ENABLING = "enabling"
STATE_ENABLED = "enabled"
STATE_DEREGISTERING = "deregistering"
STATE_DEREGISTERED = "deregistered"
CATALOG_LIST_PARTITION = "assetCatalog"

# The commit lease outlives the longest commit step (the commit Lambda's 900 s timeout) plus a margin.
COMMIT_LEASE_SECONDS = 960
# Twice the catalog state machine's 20,700 s timeout, inside the reconciler's 43,200 s abort lookback.
CLAIM_TTL_SECONDS = 41400
OPEN_RUNS_MAX = 20
# A reprocess is deduplicated by its own attribute (``pendingReprocessRunId``), never by this one.
WHOLE_ASSET_PENDING_REASONS = ("schemaChange", "capabilityEnabled", "reconcile", "coalesced")

SENT = "sent"
SENT_UNRECORDED = "sentUnrecorded"
ABSORBED = "absorbed"

# Attempts to record a pending run when the one that blocked it is cleared between the two reads.
_RECORD_ATTEMPTS = 3
_BATCH_WRITE_SIZE = 25


class CatalogRecordMissingError(LookupError):
    """The asset has no ``ASSET`` record, so no pending run can be recorded on it."""


def catalog_state_table_name() -> str:
    """The state table's name from the resource-name lookup (the environment override, else SSM)."""
    return get_table_name(ResourceKeys.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE)


def partition_key(database_id: str, asset_id: str) -> str:
    return f"{database_id}:{asset_id}"


def table_record_key(table_name: str) -> str:
    return f"TABLE#{table_name}"


def catalog_state_key(database_id: str, asset_id: str, record_key: str) -> Dict[str, str]:
    """The table key of one record of an asset's partition."""
    return {"databaseId:assetId": partition_key(database_id, asset_id), "recordKey": record_key}


def catalog_instance_id(create_time: datetime) -> str:
    """The Glue database ``CreateTime`` as UTC ``%Y-%m-%dT%H:%M:%SZ``."""
    if create_time.tzinfo is None:
        create_time = create_time.replace(tzinfo=timezone.utc)
    return create_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def current_catalog_instance_id(glue_client: Any, database_name: str) -> str:
    response = glue_client.get_database(Name=database_name)
    return catalog_instance_id(response["Database"]["CreateTime"])


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def get_asset_record(table: Any, database_id: str, asset_id: str) -> Optional[dict]:
    """The ``ASSET`` record, read strongly consistent, or None."""
    response = table.get_item(Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY), ConsistentRead=True)
    return response.get("Item")


def query_partition_items(table: Any, database_id: str, asset_id: str) -> List[dict]:
    """Every record of the asset's partition, all pages."""
    items: List[dict] = []
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": "#p = :p",
        "ExpressionAttributeNames": {"#p": "databaseId:assetId"},
        "ExpressionAttributeValues": {":p": partition_key(database_id, asset_id)},
        "ConsistentRead": True,
    }
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def delete_partition(table: Any, database_id: str, asset_id: str) -> int:
    """Delete every record of the asset's partition, 25 per ``BatchWriteItem`` call, retrying the unprocessed
    ones. Returns the number of records deleted."""
    keys = [{"databaseId:assetId": item["databaseId:assetId"], "recordKey": item["recordKey"]}
            for item in query_partition_items(table, database_id, asset_id)]
    client = table.meta.client
    for start in range(0, len(keys), _BATCH_WRITE_SIZE):
        pending = {table.name: [{"DeleteRequest": {"Key": key}} for key in keys[start:start + _BATCH_WRITE_SIZE]]}
        while pending:
            response = client.batch_write_item(RequestItems=pending)
            pending = response.get("UnprocessedItems") or {}
    return len(keys)


def acquire_commit_lease(table: Any, database_id: str, asset_id: str, owner: str, now_epoch: int) -> bool:
    """True when ``owner`` now holds the lease; False when another owner holds an unexpired one. It never
    raises for a held lease. The ``ASSET`` record must exist."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression="SET commitLeaseOwner = :me, commitLeaseExpiresAt = :exp",
            ConditionExpression=("attribute_exists(recordKey) AND (attribute_not_exists(commitLeaseOwner) "
                                 "OR commitLeaseExpiresAt < :now OR commitLeaseOwner = :me)"),
            ExpressionAttributeValues={":me": owner, ":exp": now_epoch + COMMIT_LEASE_SECONDS, ":now": now_epoch},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def release_commit_lease(table: Any, database_id: str, asset_id: str, owner: str) -> None:
    """Remove the lease when ``owner`` holds it; any other state is left as it is."""
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression="REMOVE commitLeaseOwner, commitLeaseExpiresAt",
            ConditionExpression="commitLeaseOwner = :me",
            ExpressionAttributeValues={":me": owner},
        )
    except ClientError as error:
        if not _condition_failed(error):
            raise


def _require_pending_reason(reason: str) -> None:
    if reason not in WHOLE_ASSET_PENDING_REASONS:
        raise ValueError(f"{reason!r} is not a pending whole-asset reason")


def record_pending_whole_asset_run(table: Any, database_id: str, asset_id: str, run_id: str, reason: str,
                                   now_iso: str) -> bool:
    """Set the three pending attributes on the ``ASSET`` record when none is pending. True when this call
    recorded the run; False when a run is already pending or the record does not exist. ``now_iso`` is UTC
    ISO 8601 with a ``Z`` suffix."""
    _require_pending_reason(reason)
    try:
        table.update_item(
            Key=catalog_state_key(database_id, asset_id, ASSET_RECORD_KEY),
            UpdateExpression=("SET pendingWholeAssetRunId = :run, pendingWholeAssetReason = :reason, "
                              "pendingSince = :since"),
            ConditionExpression="attribute_exists(recordKey) AND attribute_not_exists(pendingWholeAssetRunId)",
            ExpressionAttributeValues={":run": run_id, ":reason": reason, ":since": now_iso},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def _send_launch(sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str, run_id: str,
                 reason: str) -> None:
    message = CatalogLaunchMessageModel(
        schemaVersion=SYSTEM_LAUNCH_SCHEMA_VERSION, databaseId=database_id, assetId=asset_id,
        relativeFileKey="/", versionId="", runId=run_id, chunk=0, deferCount=0, slotWaits=0, reason=reason)
    sqs_client.send_message(QueueUrl=launcher_queue_url, MessageBody=json.dumps(message.dict()))


def send_whole_asset_run(table: Any, sqs_client: Any, launcher_queue_url: str, database_id: str, asset_id: str,
                         reason: str, now_iso: str) -> str:
    """Request a whole-asset run (spec 6.5): record it as pending, then send the launch.

    Returns ``"sent"`` (recorded, then sent), ``"sentUnrecorded"`` (a ``schemaChange`` sent without being
    recorded, because the pending run has already listed the asset and the launcher defers this one behind it)
    or ``"absorbed"`` (a pending run that has not listed the asset yet will see the change; nothing is sent).
    When the pending state changes on each of ``_RECORD_ATTEMPTS`` (3) attempts, the call falls back to an
    unrecorded send of the requested reason (whatever it is, not only ``schemaChange``) and returns
    ``"sentUnrecorded"``, after logging a warning: a spare launch is cheaper than a lost change, and the launcher
    sees a run id that was never recorded and must treat it as an ordinary run.
    Raises ``CatalogRecordMissingError`` when the asset has no ``ASSET`` record. A message that cannot be sent
    leaves the pending record in place, and the reconcile sweep re-sends a pending run that never appears in
    ``openRuns``."""
    _require_pending_reason(reason)
    run_id = uuid.uuid4().hex
    for _attempt in range(_RECORD_ATTEMPTS):
        if record_pending_whole_asset_run(table, database_id, asset_id, run_id, reason, now_iso):
            _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
            return SENT
        record = get_asset_record(table, database_id, asset_id)
        if record is None:
            raise CatalogRecordMissingError(partition_key(database_id, asset_id))
        if not record.get("pendingWholeAssetRunId"):
            continue  # the pending run committed between the two reads; record this one
        if not record.get("plannedAt"):
            return ABSORBED
        if reason == "schemaChange":
            _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
            return SENT_UNRECORDED
        return ABSORBED
    # The pending state changed on every attempt. A launch that is not needed is cheaper than a lost change.
    logger.warning(f"Whole-asset run sent unrecorded after {_RECORD_ATTEMPTS} attempts "
                   f"(database {database_id}, asset {asset_id}, reason {reason})")
    _send_launch(sqs_client, launcher_queue_url, database_id, asset_id, run_id, reason)
    return SENT_UNRECORDED
