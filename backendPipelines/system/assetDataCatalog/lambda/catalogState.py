#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The catalog-state writes the pipeline makes: the ``ASSET`` record of an asset's partition.

Every write is one conditional ``UpdateItem`` or ``PutItem``, so a retried step cannot double-write and a race
between two writers has one winner. The backend's ``dataCatalogState.py`` owns the same record; the key shape and
the constants below are restated here (a pipeline Lambda imports no backend module) and a test ties them.
"""

import hashlib
import time
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

import dataCatalogKeys
from catalogConstants import (ASSET_RECORD_KEY, CATALOG_LIST_PARTITION, CLAIM_TTL_SECONDS, OPEN_RUNS_MAX,
                              OPEN_RUNS_PHYSICAL_MAX, STATE_ENABLING)

PARTITION_ATTRIBUTE = "databaseId:assetId"
SORT_ATTRIBUTE = "recordKey"


APPEND_ATTEMPTS = 8


class OpenRunsFull(Exception):
    """The ``ASSET`` record already holds ``OPEN_RUNS_MAX`` active runs (or ``OPEN_RUNS_PHYSICAL_MAX`` entries). Raised, never recorded: the state machine's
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


def open_run_is_active(entry: Any, now: int) -> bool:
    """An ``openRuns`` entry counts against ``OPEN_RUNS_MAX`` while it has no ``endedAt`` and started less than
    ``CLAIM_TTL_SECONDS`` ago. Every recorded exit (the commit, the pipeline end) stamps ``endedAt``; a run that was
    stopped or timed out stamps nothing, and after the claim TTL it cannot still be running (the state machine times
    out at 20,700 s), so it counts as ended. An entry without a readable ``startedAt`` counts as ended. The entry
    itself stays until the reconcile sweep deletes the run's folders and removes it."""
    if not isinstance(entry, dict) or entry.get("endedAt") is not None:
        return False
    started = entry.get("startedAt")
    if isinstance(started, (bool, str)) or started is None:
        return False
    try:
        return int(started) > int(now) - CLAIM_TTL_SECONDS
    except (TypeError, ValueError):
        return False


def active_open_runs(runs: List[Any], now: int) -> int:
    return sum(1 for run in runs or [] if open_run_is_active(run, now))


def append_open_run(table: Any, database_id: str, asset_id: str, entry: Dict[str, Any],
                    now: Optional[int] = None) -> int:
    """Append ``entry`` (``{runId, runKey, executionId, startedAt}``) to ``openRuns`` and return the record's
    ``generation`` as the update left it (``generationAtStart``). Raises ``OpenRunsFull`` when the list already holds
    ``OPEN_RUNS_MAX`` active runs (``open_run_is_active``) or ``OPEN_RUNS_PHYSICAL_MAX`` entries; an entry is never
    dropped here (the reconcile sweep removes ended and stale ones after deleting their run folders). The count is
    read, then the append is one ``UpdateItem`` conditioned on the list length the read saw, so a concurrent append
    or removal refuses it and the read repeats: two gates never pass the cap together. An entry whose
    ``executionId`` is already in the list is not appended again (a retried gate takes no second slot)."""
    now = int(time.time()) if now is None else int(now)
    key = asset_record_key(database_id, asset_id)
    execution_id = entry.get("executionId")
    for _ in range(APPEND_ATTEMPTS):
        existing = get_asset_record(table, database_id, asset_id)
        if existing is None:
            raise AssetRecordMissing(partition_key(database_id, asset_id))
        runs = existing.get("openRuns") or []
        if execution_id and any(isinstance(run, dict) and run.get("executionId") == execution_id for run in runs):
            return int(existing.get("generation", 0))
        if active_open_runs(runs, now) >= OPEN_RUNS_MAX or len(runs) >= OPEN_RUNS_PHYSICAL_MAX:
            raise OpenRunsFull(partition_key(database_id, asset_id))
        try:
            response = table.update_item(
                Key=key,
                UpdateExpression="SET openRuns = list_append(if_not_exists(openRuns, :none), :entry)",
                ConditionExpression="attribute_exists(#r) AND (attribute_not_exists(openRuns) OR size(openRuns) = :n)",
                ExpressionAttributeNames={"#r": SORT_ATTRIBUTE},
                ExpressionAttributeValues={":none": [], ":entry": [entry], ":n": len(runs)},
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if not _condition_failed(error):
                raise
            continue  # the list changed since the read (or the record went): read again
        return int((response.get("Attributes") or {}).get("generation", 0))
    raise OpenRunsFull(partition_key(database_id, asset_id))


def stamp_open_run_ended(table: Any, database_id: str, asset_id: str, execution_id: str,
                         now: Optional[int] = None, attempts: int = 3) -> bool:
    """Stamp ``endedAt`` on the ``openRuns`` entry of ``execution_id`` (a recorded exit). The index is read and the
    update is conditioned on the entry still being at it, so a concurrent change re-reads. ``True`` when stamped or
    already stamped, ``False`` when the record or the entry is gone (a commit removed it, or the sweep did)."""
    if not execution_id:
        return False
    now = int(time.time()) if now is None else int(now)
    for _ in range(max(1, attempts)):
        record = get_asset_record(table, database_id, asset_id)
        runs = (record or {}).get("openRuns") or []
        index = next((i for i, run in enumerate(runs) if isinstance(run, dict)
                      and run.get("executionId") == execution_id), None)
        if index is None:
            return False
        if runs[index].get("endedAt") is not None:
            return True
        try:
            table.update_item(Key=asset_record_key(database_id, asset_id),
                              UpdateExpression=f"SET openRuns[{index}].endedAt = :t",
                              ConditionExpression=f"openRuns[{index}].executionId = :e",
                              ExpressionAttributeValues={":t": now, ":e": execution_id})
            return True
        except ClientError as error:
            if not _condition_failed(error):
                raise
    return False


REPROCESS_RECORD_PREFIX = "REPROCESS#"


def clear_reprocess_markers(table: Any, database_id: str, asset_id: str, run_id: Optional[str],
                            relative_file_key: Optional[str] = None) -> None:
    """Clear the reprocess markers the reprocess route wrote for ``run_id`` once that run ended with a recorded failure: ``pendingReprocessRunId``/``pendingReprocessSince`` on the ``ASSET`` record and, for a single-file run, the
    marker of its ``REPROCESS#`` record. Each update is conditioned on the marker naming this run, so a newer
    request's marker is left alone; a marker that is gone is not an error."""
    if not run_id:
        return
    keys = [asset_record_key(database_id, asset_id)]
    if relative_file_key and relative_file_key != "/":
        digest = hashlib.sha1(relative_file_key.encode("utf-8")).hexdigest()  # nosec B324 - a record key
        keys.append({PARTITION_ATTRIBUTE: partition_key(database_id, asset_id),
                     SORT_ATTRIBUTE: REPROCESS_RECORD_PREFIX + digest})
    for key in keys:
        try:
            table.update_item(Key=key, UpdateExpression="REMOVE pendingReprocessRunId, pendingReprocessSince",
                              ConditionExpression="pendingReprocessRunId = :r",
                              ExpressionAttributeValues={":r": run_id})
        except ClientError as error:
            if not _condition_failed(error):
                raise


PENDING_WHOLE_ASSET_ATTRIBUTES = ("pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt")


def clear_pending_whole_asset_run(table: Any, database_id: str, asset_id: str, run_id: Optional[str]) -> bool:
    """Remove the pending whole-asset markers of ``run_id`` once that run ended without committing: a marker
    left behind makes the status route say ``building`` and makes the next enable event believe a run is on its way. The update is
    conditioned on the marker still naming this run, so a newer run's marker is left alone. ``True`` when removed,
    ``False`` when the marker names another run, is gone, or the record is missing."""
    if not run_id:
        return False
    try:
        table.update_item(Key=asset_record_key(database_id, asset_id),
                          UpdateExpression="REMOVE " + ", ".join(PENDING_WHOLE_ASSET_ATTRIBUTES),
                          ConditionExpression="pendingWholeAssetRunId = :r",
                          ExpressionAttributeValues={":r": run_id})
        return True
    except ClientError as error:
        if not _condition_failed(error):
            raise
        return False


def set_planned_at(table: Any, database_id: str, asset_id: str, run_id: str, now_iso: str) -> bool:
    """Set ``plannedAt`` when the record's pending whole-asset run is ``run_id``: the run has listed the asset, so
    a later change launches its own run. ``False`` when the pending run is another run or none."""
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


FAILURE_DETAIL_LIMIT = 1000


def set_failure_reason(table: Any, database_id: str, asset_id: str, code: str, keep_existing: bool = False,
                       failed_at: Optional[str] = None, detail: Optional[str] = None) -> bool:
    """Record the run's failure code on the ``ASSET`` record. ``False`` (and nothing created) when it is missing, or,
    with ``keep_existing``, when the record already holds a ``failureReason`` (a code a step recorded stays).
    ``failed_at`` (an ISO UTC time) is stored as ``lastRunFailedAt``: asset sync starts no new whole-asset run for the
    asset from an asset-table write for a cool-down after it. ``detail`` (the failure text, cut at
    ``FAILURE_DETAIL_LIMIT`` characters) is stored as ``failureDetail``; without one a ``failureDetail`` of an earlier
    failure is removed with the code it belonged to."""
    condition = "attribute_exists(#r)" + (" AND attribute_not_exists(failureReason)" if keep_existing else "")
    try:
        table.update_item(
            Key=asset_record_key(database_id, asset_id),
            UpdateExpression="SET failureReason = :code" + (", lastRunFailedAt = :failedAt" if failed_at else "")
            + (", failureDetail = :detail" if detail else " REMOVE failureDetail"),
            ConditionExpression=condition,
            ExpressionAttributeNames={"#r": SORT_ATTRIBUTE},
            ExpressionAttributeValues={":code": code, **({":failedAt": failed_at} if failed_at else {}),
                                       **({":detail": detail[:FAILURE_DETAIL_LIMIT]} if detail else {})},
        )
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise
