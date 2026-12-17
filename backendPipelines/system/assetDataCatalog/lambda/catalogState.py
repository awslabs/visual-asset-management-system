#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The catalog-state writes the pipeline makes (spec 4.2, 7.3): the ``ASSET`` record of an asset's partition.

Every write is one conditional ``UpdateItem`` or ``PutItem``, so a retried step cannot double-write and a race
between two writers has one winner. The backend's ``dataCatalogState.py`` owns the same record; the key shape and
the constants below are restated here (a pipeline Lambda imports no backend module) and a test ties them.
"""

from typing import Any, Dict, Optional

from botocore.exceptions import ClientError

import dataCatalogKeys
from catalogConstants import (ASSET_RECORD_KEY, CATALOG_LIST_PARTITION, OPEN_RUNS_MAX, STATE_ENABLING)

PARTITION_ATTRIBUTE = "databaseId:assetId"
SORT_ATTRIBUTE = "recordKey"


class OpenRunsFull(Exception):
    """The ``ASSET`` record already holds ``OPEN_RUNS_MAX`` open runs. Raised, never recorded: the state machine's
    error handler takes it, and the record is left unchanged."""


class AssetRecordMissing(Exception):
    """The ``ASSET`` record to update does not exist."""


def partition_key(database_id: str, asset_id: str) -> str:
    return f"{database_id}:{asset_id}"


def asset_record_key(database_id: str, asset_id: str) -> Dict[str, str]:
    return {PARTITION_ATTRIBUTE: partition_key(database_id, asset_id), SORT_ATTRIBUTE: ASSET_RECORD_KEY}


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def get_asset_record(table: Any, database_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    """The ``ASSET`` record, read strongly consistent, or ``None``."""
    return table.get_item(Key=asset_record_key(database_id, asset_id), ConsistentRead=True).get("Item")


def create_enabling_record(table: Any, database_id: str, asset_id: str, now_iso: str) -> bool:
    """Create the ``ASSET`` record as ``enabling`` when none exists (a direct execute before the reconciler ran).
    ``True`` when this call created it, ``False`` when a record was already there; nothing is changed then. The
    plain ``databaseId`` and ``assetId`` attributes are written because ``assetId`` is the range key of
    ``CatalogedAssetsByDatabaseGSI``: a record without it is in no database-scope query."""
    item = dict(asset_record_key(database_id, asset_id))
    item.update({
        "databaseId": database_id, "assetId": asset_id, "state": STATE_ENABLING, "generation": 0,
        "dbKey": dataCatalogKeys.db_key(database_id), "assetKey": dataCatalogKeys.asset_key(database_id, asset_id),
        "catalogedDatabaseId": database_id, "allListPartition": CATALOG_LIST_PARTITION, "dateModified": now_iso,
    })
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(#r)",
                       ExpressionAttributeNames={"#r": SORT_ATTRIBUTE})
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def append_open_run(table: Any, database_id: str, asset_id: str, entry: Dict[str, Any]) -> int:
    """Append ``entry`` (``{runId, runKey, executionId, startedAt}``) to ``openRuns`` and return the record's
    ``generation`` as the update left it (``generationAtStart``). Raises ``OpenRunsFull`` when the list already holds ``OPEN_RUNS_MAX``
    entries, whatever their age; an entry is never dropped here (the reconcile sweep removes stale ones and deletes
    their run folders). The check and the append are one ``UpdateItem``. An entry whose ``executionId`` is already in the list is not appended again: the check reads and then writes, so
    it covers the sequential retry of a step (Step Functions retries one task at a time), not two concurrent calls."""
    key = asset_record_key(database_id, asset_id)
    # A retried gate (the same workflow execution) finds its own entry and appends nothing: a retry never takes a
    # second slot of the cap.
    execution_id = entry.get("executionId")
    existing = get_asset_record(table, database_id, asset_id) if execution_id else None
    if existing is not None and any(isinstance(run, dict) and run.get("executionId") == execution_id
                                    for run in existing.get("openRuns") or []):
        return int(existing.get("generation", 0))
    try:
        response = table.update_item(
            Key=key,
            UpdateExpression="SET openRuns = list_append(if_not_exists(openRuns, :none), :entry)",
            ConditionExpression="attribute_exists(#r) AND (attribute_not_exists(openRuns) OR size(openRuns) < :max)",
            ExpressionAttributeNames={"#r": SORT_ATTRIBUTE},
            ExpressionAttributeValues={":none": [], ":entry": [entry], ":max": OPEN_RUNS_MAX},
            ReturnValues="ALL_NEW",
        )
    except ClientError as error:
        if not _condition_failed(error):
            raise
        record = get_asset_record(table, database_id, asset_id)
        if record is None:
            raise AssetRecordMissing(partition_key(database_id, asset_id)) from None
        raise OpenRunsFull(partition_key(database_id, asset_id)) from None
    return int((response.get("Attributes") or {}).get("generation", 0))


def set_planned_at(table: Any, database_id: str, asset_id: str, run_id: str, now_iso: str) -> bool:
    """Set ``plannedAt`` when the record's pending whole-asset run is ``run_id``: the run has listed the asset, so
    a later change launches its own run (spec 6.5). ``False`` when the pending run is another run or none."""
    try:
        table.update_item(
            Key=asset_record_key(database_id, asset_id),
            UpdateExpression="SET plannedAt = :now",
            ConditionExpression="pendingWholeAssetRunId = :run",
            ExpressionAttributeValues={":now": now_iso, ":run": run_id},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def set_failure_reason(table: Any, database_id: str, asset_id: str, code: str) -> bool:
    """Record the run's failure code on the ``ASSET`` record. ``False`` (and nothing created) when it is missing."""
    try:
        table.update_item(
            Key=asset_record_key(database_id, asset_id),
            UpdateExpression="SET failureReason = :code",
            ConditionExpression="attribute_exists(#r)",
            ExpressionAttributeNames={"#r": SORT_ATTRIBUTE},
            ExpressionAttributeValues={":code": code},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise
