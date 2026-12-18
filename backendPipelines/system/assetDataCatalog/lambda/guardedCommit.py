#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The guarded commit's DynamoDB and compensation helpers (spec 7.6 steps 3, 4 and 6).

The commit swaps what readers see in this order: S3 parts (``prepare_commit``), Glue (the tables' Locations, the
``file_index`` partition), then ONE conditional ``UpdateItem`` on the ``ASSET`` record (``commit_asset_record``), then
the row writes (``write_committed_rows``). The guard is the single point at which the run is committed: it names
the generation the run read and the run's own ``openRuns`` entry, so a deregistration, a toggle or a second writer
makes it fail and nothing is claimed. Every write here is idempotent, so a retried step converges.

DynamoDB evaluates a condition and its write as one step; moto does not, so the tests drive each branch one call at a
time and reason about the service's semantics, not the emulator's.
"""

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from botocore.exceptions import ClientError

import catalogClaims
import catalogLayout
import catalogState
import compaction
import dataCatalogKeys
import glueRegistration
from catalogConstants import (ERROR_SCHEMA_INCOMPATIBLE, ERROR_TABLE_REGISTRATION_FAILED, REASON_SCHEMA_INCOMPATIBLE,
                              STATE_ENABLED, STATE_ENABLING)
from catalogWrites import catalog_stamp

GUARD_ATTEMPTS = 3
ACTION_UPDATED = "updated"
ACTION_FAILED = "failed"
ACTION_DEREGISTERED = "deregistered"
REASON_QUOTA = "glueTableQuotaExceeded"
# Glue refused the table's input (InvalidInputException), or the commit's own check of the input refused it.
REASON_TABLE_REJECTED = "glueTableInputRejected"
# An inPlace Parquet table with a file that does not read: not registered over the folder (live smoke D4).
REASON_IN_PLACE_FILE_UNREADABLE = "inPlaceFileUnreadable"
# A path the guard builds into an expression is one of these shapes (an attribute, an indexed attribute, or an
# attribute of an indexed entry); the commit builds them from its own code and an integer index, never from input.
_PATH = re.compile(r"^[A-Za-z][A-Za-z0-9]*(\[[0-9]{1,3}\])?(\.[A-Za-z][A-Za-z0-9]*)?$")


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def commit_asset_record(state_table: Any, database_id: str, asset_id: str, generation: int,
                        updates: Dict[str, Any], remove: Iterable[str] = (),
                        conditions: Optional[Dict[str, Any]] = None, increment: bool = True) -> bool:
    """The guarded update of the ``ASSET`` record: ``True`` when it applied, ``False`` when the guard refused it.

    The condition is ``#state IN (:enabling, :enabled) AND #generation = :gen`` and one ``path = :cN`` per entry of
    ``conditions`` (in the mapping's order). ``updates`` maps attribute names to the values set, ``remove`` lists the
    attribute paths removed (``openRuns[1]`` included), and ``generation`` becomes ``generation + 1`` unless
    ``increment`` is false (a commit that changes nothing keeps the generation)."""
    names: Dict[str, str] = {"#state": "state", "#generation": "generation"}
    values: Dict[str, Any] = {":enabling": STATE_ENABLING, ":enabled": STATE_ENABLED, ":gen": int(generation)}
    sets: List[str] = []
    for index, (attribute, value) in enumerate(updates.items()):
        names[f"#u{index}"] = attribute
        values[f":u{index}"] = value
        sets.append(f"#u{index} = :u{index}")
    if increment:
        values[":next"] = int(generation) + 1
        sets.append("#generation = :next")
    condition = "#state IN (:enabling, :enabled) AND #generation = :gen"
    for index, (path, expected) in enumerate((conditions or {}).items()):
        if not _PATH.fullmatch(path):
            raise ValueError("a condition path is not an attribute path")
        condition += f" AND {path} = :c{index}"
        values[f":c{index}"] = expected
    expression = "SET " + ", ".join(sets) if sets else ""
    removed = list(remove)
    for path in removed:
        if not _PATH.fullmatch(path):
            raise ValueError("a removed path is not an attribute path")
    if removed:
        expression += (" " if expression else "") + "REMOVE " + ", ".join(removed)
    try:
        state_table.update_item(Key=catalogState.asset_record_key(database_id, asset_id), UpdateExpression=expression,
                                ConditionExpression=condition, ExpressionAttributeNames=names,
                                ExpressionAttributeValues=values)
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


# The ASSET attributes the guarded update sets or removes (and so the only ones an undo may write back).
UNDO_ATTRIBUTES = frozenset({"state", "lastCatalogExecutionId", "lastCatalogGeneration", "lastCatalogCompletedAt",
                             "dateModified", "schemaHash", "schemaSource", "schemaVersionId", "failureReason",
                             "failedFilesUncounted", "coverageCheckDue", "pendingWholeAssetRunId",
                             "pendingWholeAssetReason", "pendingSince", "plannedAt", "pendingReprocessRunId",
                             "pendingReprocessSince", "pendingLaunchSentAt", "nextWholeAssetRunId",
                             "nextWholeAssetReason", "nextSince", "nextLaunchSentAt"})


# The ASSET attribute that names the intent object of a run whose rows are still to be taken back.
UNDO_ROWS_ATTRIBUTE = "undoRowsIntent"


def clear_undo_marker(state_table: Any, database_id: str, asset_id: str, uri: str) -> None:
    """Remove the marker when it still names ``uri``."""
    try:
        state_table.update_item(Key=catalogState.asset_record_key(database_id, asset_id),
                                UpdateExpression="REMOVE #m", ConditionExpression="#m = :u",
                                ExpressionAttributeNames={"#m": UNDO_ROWS_ATTRIBUTE},
                                ExpressionAttributeValues={":u": uri})
    except ClientError as error:
        if not _condition_failed(error):
            raise


def undo_asset_record(state_table: Any, database_id: str, asset_id: str, execution_id: str,
                      before: Dict[str, Any], rows_pending: Optional[str] = None) -> bool:
    """Take back the claim of ``execution_id``'s guarded update (live smoke E, D5): the attributes the guard set go
    back to the values it replaced (``before["set"]``) or are removed (``before["absent"]``), the run's ``openRuns``
    entry (``before["openRun"]``) is put back so the reconcile sweep still finds the run's folders, and
    ``coverageCheckDue`` makes the next check look at the asset again. The generation is NOT lowered: it is a counter
    other writers test, and a lower value could match a stale reader's guard. Conditional on the stamp being this
    execution's, so a repeat finds nothing to do (``False``)."""
    touched = set(before.get("set") or {}) | set(before.get("absent") or [])
    entry = before.get("openRun")
    if touched - UNDO_ATTRIBUTES or not isinstance(entry, dict) or entry.get("executionId") != execution_id:
        raise ValueError("the undo record names an attribute or a run the guard does not change")
    names: Dict[str, str] = {"#stamp": "lastCatalogExecutionId", "#runs": "openRuns", "#due": "coverageCheckDue"}
    values: Dict[str, Any] = {":me": execution_id, ":t": True, ":empty": [], ":entry": [before["openRun"]]}
    sets = ["#due = :t", "#runs = list_append(if_not_exists(#runs, :empty), :entry)"]
    removes: List[str] = []
    for index, (attribute, value) in enumerate(sorted((before.get("set") or {}).items())):
        if attribute in ("coverageCheckDue", "openRuns"):
            continue
        names[f"#s{index}"] = attribute
        values[f":s{index}"] = value
        sets.append(f"#s{index} = :s{index}")
    for index, attribute in enumerate(sorted(before.get("absent") or [])):
        if attribute in ("coverageCheckDue", "openRuns"):
            continue
        names[f"#r{index}"] = attribute
        removes.append(f"#r{index}")
    if rows_pending:
        # The record that the run's rows still have to be taken back (``heal_undone_rows``): set in the same write
        # as the undo, so there is no moment where the claim is gone and the marker is not.
        names["#pend"] = UNDO_ROWS_ATTRIBUTE
        values[":pend"] = rows_pending
        sets.append("#pend = :pend")
    expression = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
    try:
        state_table.update_item(Key=catalogState.asset_record_key(database_id, asset_id), UpdateExpression=expression,
                                ConditionExpression="#stamp = :me", ExpressionAttributeNames=names,
                                ExpressionAttributeValues=values)
        return True
    except ClientError as error:
        if _condition_failed(error):
            return False
        raise


def already_committed(record: Optional[Dict[str, Any]], execution_id: str, generation_at_start: int = 0) -> bool:
    """True when an earlier attempt of this execution's commit already applied its guarded update (spec 7.8): the
    guard sets ``lastCatalogExecutionId`` to the execution and ``lastCatalogGeneration`` to the generation it left,
    for a commit and for a no-change commit alike (the no-change guard does not increment the generation, so the
    generation alone cannot tell). Execution ids are unique, and a retry comes back while this execution still
    holds the lease, so no other commit can have replaced the stamp in between. ``generation_at_start`` is kept
    for callers and not used."""
    del generation_at_start
    if not record or not execution_id:
        return False
    return record.get("lastCatalogExecutionId") == execution_id and record.get("lastCatalogGeneration") is not None


def registration_failure_reason(table_entries: Iterable[Dict[str, Any]]) -> Optional[str]:
    """The ``failureReason`` of a commit from its table entries (R27): ``None`` when no entry has ``failed`` or
    ``deregistered`` as its action; ``DataCatalogSchemaIncompatible`` when every table the run touched is
    ``deregistered`` with reason ``schemaIncompatible``; ``DataCatalogTableRegistrationFailed`` otherwise. A
    lowerCamel per-table reason is never returned."""
    entries = list(table_entries)
    if not any(entry.get("action") in (ACTION_FAILED, ACTION_DEREGISTERED) for entry in entries):
        return None
    if entries and all(entry.get("action") == ACTION_DEREGISTERED and entry.get("reason") == REASON_SCHEMA_INCOMPATIBLE
                       for entry in entries):
        return ERROR_SCHEMA_INCOMPATIBLE
    return ERROR_TABLE_REGISTRATION_FAILED


# ---------------------------------------------------------------------------------------------------------------
# Superseded items
# ---------------------------------------------------------------------------------------------------------------

def _latest_version(s3: Any, bucket: str, key: str) -> Optional[str]:
    """The version id of ``key`` that ``ListObjectVersions`` marks latest, or ``None`` when the latest entry is a
    delete marker or the key has no version. Never an unversioned read."""
    page = s3.list_object_versions(Bucket=bucket, Prefix=key, MaxKeys=1000)
    for entry in page.get("DeleteMarkers") or []:
        if entry.get("Key") == key and entry.get("IsLatest"):
            return None
    for entry in page.get("Versions") or []:
        if entry.get("Key") == key and entry.get("IsLatest"):
            return entry.get("VersionId")
    return None


def drop_superseded_items(s3: Any, bucket: str, asset_root: str, items: List[Dict[str, Any]]
                          ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(kept, superseded)``. An item whose pinned version is no longer the key's latest (a newer version, or a
    delete marker on top) is superseded: a later run catalogs the newer version, and this run writes no row for it.
    The source key is ``dataCatalogKeys.object_key(asset_root, relativeFileKey)``."""
    kept: List[Dict[str, Any]] = []
    superseded: List[Dict[str, Any]] = []
    latest_cache: Dict[str, Optional[str]] = {}
    for item in items:
        key = item.get("relativeFileKey")
        version = item.get("versionId")
        if not key or not version:
            kept.append(item)
            continue
        try:
            source = dataCatalogKeys.object_key(asset_root, key)
        except dataCatalogKeys.NonCanonicalKeyError:
            kept.append(item)
            continue
        if source not in latest_cache:
            latest_cache[source] = _latest_version(s3, bucket, source)
        (kept if latest_cache[source] == version else superseded).append(item)
    return kept, superseded


# ---------------------------------------------------------------------------------------------------------------
# Row writes
# ---------------------------------------------------------------------------------------------------------------

@dataclass
class CommittedRows:
    """What the run records after the guard. ``file_rows`` are complete ``FILE#`` items, ``table_rows`` complete
    ``TABLE#`` items (neither holds the partition key; ``write_committed_rows`` adds it), ``hint_refresh`` entries
    ``{recordKey, <attribute>: value, ...}``, ``claim_keys`` the ``CLAIM#`` record keys to delete (``None``: every
    claim ``execution_id`` holds)."""

    file_rows: List[Dict[str, Any]] = field(default_factory=list)
    superseded_file_keys: List[str] = field(default_factory=list)
    table_rows: List[Dict[str, Any]] = field(default_factory=list)
    deregistered_tables: List[str] = field(default_factory=list)
    claim_keys: Optional[List[str]] = None
    hint_refresh: List[Dict[str, Any]] = field(default_factory=list)
    run_id: str = ""
    execution_id: str = ""
    failed_rows: List[Dict[str, Any]] = field(default_factory=list)
    failed_delete_keys: List[str] = field(default_factory=list)
    reprocess_record_keys: List[str] = field(default_factory=list)


def _key(database_id: str, asset_id: str, record_key: str) -> Dict[str, str]:
    return {catalogState.PARTITION_ATTRIBUTE: catalogState.partition_key(database_id, asset_id),
            catalogState.SORT_ATTRIBUTE: record_key}


def _plain(value: Any) -> Any:
    """A DynamoDB-safe copy: floats become ints when whole, and no empty strings are written as keys' values."""
    if isinstance(value, float):
        return int(value) if value.is_integer() else str(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def write_committed_rows(state_table: Any, database_id: str, asset_id: str, rows: CommittedRows) -> None:
    """Write the run's rows in the §7.6 step 3 order: the ``FILE#`` rows (``state "current"``), the deletes of the
    superseded ``FILE#`` rows, the ``hint_refresh`` attributes of their rows, the ``TABLE#`` rows, the deletes of the
    deregistered tables' ``TABLE#`` rows, the deletes of the run's ``CLAIM#`` rows, the ``FAILED#`` markers and their
    deletes, the single-file ``REPROCESS#`` marker of this run, and last the removal of ``run_id`` from
    ``appendPendingRunIds``. Each write is a put, a delete or a conditional update that a repeat leaves as it was."""
    with state_table.batch_writer(overwrite_by_pkeys=[catalogState.PARTITION_ATTRIBUTE,
                                                      catalogState.SORT_ATTRIBUTE]) as batch:
        for row in rows.file_rows:
            batch.put_item(Item=_plain(dict(row, **_key(database_id, asset_id, row["recordKey"]))))
        for record_key in rows.superseded_file_keys:
            batch.delete_item(Key=_key(database_id, asset_id, record_key))
    for refresh in rows.hint_refresh:
        attributes = {name: value for name, value in refresh.items() if name != "recordKey"}
        if not attributes:
            continue
        names = {f"#a{i}": name for i, name in enumerate(attributes)}
        values = {f":a{i}": _plain(value) for i, value in enumerate(attributes.values())}
        try:
            state_table.update_item(
                Key=_key(database_id, asset_id, refresh["recordKey"]),
                UpdateExpression="SET " + ", ".join(f"#a{i} = :a{i}" for i in range(len(attributes))),
                ConditionExpression="attribute_exists(#r)",
                ExpressionAttributeNames=dict(names, **{"#r": catalogState.SORT_ATTRIBUTE}),
                ExpressionAttributeValues=values)
        except ClientError as error:
            if not _condition_failed(error):
                raise
    with state_table.batch_writer(overwrite_by_pkeys=[catalogState.PARTITION_ATTRIBUTE,
                                                      catalogState.SORT_ATTRIBUTE]) as batch:
        for row in rows.table_rows:
            batch.put_item(Item=_plain(dict(row, **_key(database_id, asset_id, row["recordKey"]))))
        for table in rows.deregistered_tables:
            batch.delete_item(Key=_key(database_id, asset_id, f"TABLE#{table}"))
    if rows.claim_keys is None:
        if rows.execution_id:
            catalogClaims.release_run_claims(state_table, database_id, asset_id, rows.execution_id)
    else:
        for record_key in rows.claim_keys:
            try:
                state_table.delete_item(Key=_key(database_id, asset_id, record_key),
                                        ConditionExpression="executionId = :me",
                                        ExpressionAttributeValues={":me": rows.execution_id})
            except ClientError as error:
                if not _condition_failed(error):
                    raise
    with state_table.batch_writer(overwrite_by_pkeys=[catalogState.PARTITION_ATTRIBUTE,
                                                      catalogState.SORT_ATTRIBUTE]) as batch:
        for row in rows.failed_rows:
            batch.put_item(Item=_plain(dict(row, **_key(database_id, asset_id, row["recordKey"]))))
        for record_key in rows.failed_delete_keys:
            batch.delete_item(Key=_key(database_id, asset_id, record_key))
    for record_key in rows.reprocess_record_keys:
        # The record keeps its key and ``expiresAt`` (the table's TTL removes it); only the marker goes.
        try:
            state_table.update_item(Key=_key(database_id, asset_id, record_key),
                                    UpdateExpression="REMOVE pendingReprocessRunId, pendingReprocessSince",
                                    ConditionExpression="pendingReprocessRunId = :run",
                                    ExpressionAttributeValues={":run": rows.run_id})
        except ClientError as error:
            if not _condition_failed(error):
                raise
    if rows.run_id:
        remove_append_pending(state_table, database_id, asset_id, rows.run_id)


def query_records(state_table: Any, database_id: str, asset_id: str, prefix: str, limit: Optional[int] = None):
    """The asset's records whose ``recordKey`` starts with ``prefix``, every page, strongly consistent. With ``limit``
    the read stops after that many records, the bound the plan's read of ``FAILED#`` markers uses
    (``catalogFailures.FAILED_MARKERS_MAX``), so the commit's cap check and the plan read agree."""
    from boto3.dynamodb.conditions import Key
    arguments: Dict[str, Any] = {"KeyConditionExpression": Key(catalogState.PARTITION_ATTRIBUTE).eq(
        catalogState.partition_key(database_id, asset_id)) & Key(catalogState.SORT_ATTRIBUTE).begins_with(prefix),
        "ConsistentRead": True}
    returned = 0
    while True:
        if limit is not None:
            arguments["Limit"] = limit - returned
        page = state_table.query(**arguments)
        for item in page.get("Items") or []:
            returned += 1
            yield item
        if limit is not None and returned >= limit:
            return
        if not page.get("LastEvaluatedKey"):
            return
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def read_state_rows(state_table: Any, database_id: str, asset_id: str, failed_limit: int
                    ) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict[str, Any]]]:
    """``(file_rows, table_rows)``: the ``FILE#`` rows and at most ``failed_limit`` ``FAILED#`` markers by
    ``relativeFileKey``, and the ``TABLE#`` rows by logical table name."""
    file_rows: Dict[str, List[Dict[str, Any]]] = {}
    for prefix, limit in (("FILE#", None), ("FAILED#", failed_limit)):
        for row in query_records(state_table, database_id, asset_id, prefix, limit):
            file_rows.setdefault(row.get("relativeFileKey", ""), []).append(row)
    table_rows = {row[catalogState.SORT_ATTRIBUTE][len("TABLE#"):]: row
                  for row in query_records(state_table, database_id, asset_id, "TABLE#")}
    return file_rows, table_rows


def registration_holds(record: Optional[Dict[str, Any]], execution_id: str) -> bool:
    """Whether the asset is still registered as this execution's guard left it: ``enabling`` or ``enabled``, and no
    other commit or deregistration has replaced the guard's stamp since (review M2)."""
    return bool(record) and record.get("state") in (STATE_ENABLING, STATE_ENABLED) and \
        record.get("lastCatalogExecutionId") == execution_id


def delete_committed_rows(state_table: Any, database_id: str, asset_id: str, rows: "CommittedRows") -> None:
    """Delete the ``FILE#``, ``TABLE#`` and ``FAILED#`` rows ``write_committed_rows`` wrote (a deregistration started
    while they were written); deletes of absent keys are no-ops."""
    with state_table.batch_writer(overwrite_by_pkeys=[catalogState.PARTITION_ATTRIBUTE,
                                                      catalogState.SORT_ATTRIBUTE]) as batch:
        for row in list(rows.file_rows) + list(rows.table_rows) + list(rows.failed_rows):
            batch.delete_item(Key=_key(database_id, asset_id, row["recordKey"]))


def remove_append_pending(state_table: Any, database_id: str, asset_id: str, run_id: str) -> None:
    """Remove ``run_id`` from ``appendPendingRunIds`` (a string set; removing an absent member is a no-op). The
    record must exist: a deregistered asset has nothing to remove it from."""
    try:
        state_table.update_item(Key=catalogState.asset_record_key(database_id, asset_id),
                                UpdateExpression="DELETE appendPendingRunIds :run",
                                ConditionExpression="attribute_exists(#r)",
                                ExpressionAttributeNames={"#r": catalogState.SORT_ATTRIBUTE},
                                ExpressionAttributeValues={":run": {run_id}})
    except ClientError as error:
        if not _condition_failed(error):
            raise


def set_coverage_check_due(state_table: Any, database_id: str, asset_id: str) -> None:
    """Mark that the coverage diff must look at the asset again; a record that is gone is left alone."""
    try:
        state_table.update_item(Key=catalogState.asset_record_key(database_id, asset_id),
                                UpdateExpression="SET coverageCheckDue = :t",
                                ConditionExpression="attribute_exists(#r)",
                                ExpressionAttributeNames={"#r": catalogState.SORT_ATTRIBUTE},
                                ExpressionAttributeValues={":t": True})
    except ClientError as error:
        if not _condition_failed(error):
            raise


def remove_open_run(state_table: Any, database_id: str, asset_id: str, execution_id: str,
                    attempts: int = 3) -> bool:
    """Remove the ``openRuns`` entry whose ``executionId`` is ``execution_id`` (R35, never by ``runId`` alone: two
    runs of one ``runId`` can be open). The index is read first and the removal is conditional on the entry still
    being at it, so a concurrent change leaves the list as it was and the read repeats. ``True`` when an entry was
    removed or none is there; ``False`` when the record is gone."""
    for _ in range(max(1, attempts)):
        record = catalogState.get_asset_record(state_table, database_id, asset_id)
        if record is None:
            return False
        index = open_run_index(record, execution_id)
        if index is None:
            return True
        try:
            state_table.update_item(Key=catalogState.asset_record_key(database_id, asset_id),
                                    UpdateExpression=f"REMOVE openRuns[{index}]",
                                    ConditionExpression=f"openRuns[{index}].executionId = :e",
                                    ExpressionAttributeValues={":e": execution_id})
            return True
        except ClientError as error:
            if not _condition_failed(error):
                raise
    return False


def open_run_index(record: Dict[str, Any], execution_id: str) -> Optional[int]:
    """The index of the ``openRuns`` entry of ``execution_id``, or ``None``."""
    for index, entry in enumerate(record.get("openRuns") or []):
        if isinstance(entry, dict) and entry.get("executionId") == execution_id:
            return index
    return None


# ---------------------------------------------------------------------------------------------------------------
# Compensation (§7.6 steps 4 and 6)
# ---------------------------------------------------------------------------------------------------------------

@dataclass
class RestoreResult:
    restored_tables: List[str] = field(default_factory=list)
    rebuilt_tables: List[str] = field(default_factory=list)


def _relative(root: str, folder: str) -> str:
    return folder[len(root):] if folder.startswith(root) else folder


def restore_after_conflict(glue: Any, s3: Any, state_table: Any, commit_plan: Any, record: Dict[str, Any],
                           run: Dict[str, Any], *, database_name: str, table_rows: Dict[str, Dict[str, Any]],
                           new_prune_key: str, now: Optional[int] = None, max_workers: int = 8,
                           file_index_swapped: bool = True, swapped_tables: Optional[Iterable[str]] = None) -> RestoreResult:
    """The §7.6 step 4 restore. It puts every rebuilt table's Location and the ``file_index`` partition back to the
    values in the committed ``TABLE#`` rows (a table with no row was created by this run and is deleted), and
    rebuilds each table the run appended to, without the run's parts, into a fresh folder
    ``run_key(new_prune_key)`` (a table that an append switched to a rebuild counts as appended). That table's
    ``TABLE#`` row gets the new ``location`` and the replaced Location in ``supersededLocations``. ``run`` holds
    ``databaseId``, ``assetId``, ``runId``, ``executionId``, ``bucketName``, ``assetRoot``, ``changeUserId``,
    ``assetKey`` and ``dbKey``. ``swapped_tables`` names the tables whose Location this run changed in Glue (``None``:
    every rebuilt table of the plan); ``file_index_swapped`` says whether it changed the partition. It raises when a restore or rebuild call fails; ``run.runId`` leaves
    ``appendPendingRunIds`` only after every restore and rebuild completed (B34), so a failed compensation leaves
    the run for the sweep. Returns what it did."""
    now = int(time.time()) if now is None else int(now)
    bucket, root = run["bucketName"], run["assetRoot"]
    database_id, asset_id, asset_key = run["databaseId"], run["assetId"], run["assetKey"]
    stamp = catalog_stamp(database_id, asset_id, run.get("changeUserId"), run["executionId"])
    prune_key = dataCatalogKeys.run_key(new_prune_key)
    result = RestoreResult()
    swapped = set(swapped_tables or ())
    for entry in getattr(commit_plan, "tables", []):
        name = entry["table"]
        committed = table_rows.get(name)
        appended = entry["path"] == "append" or entry.get("switchedFromAppend")
        glue_name = glueRegistration.glue_table_name(asset_key, name)
        if not appended:
            if swapped_tables is not None and name not in swapped:
                continue
            if committed is None:
                glueRegistration.delete_table(glue, database_name, glue_name)
            else:
                _point_table(glue, database_name, glue_name, committed, root, bucket, committed["location"])
            result.restored_tables.append(name)
            continue
        if committed is None or not committed.get("location"):
            continue
        current = root + committed["location"]
        listing = compaction.list_versions(s3, bucket, current)
        run_sources = {compaction.part_source_key(write["key"]) for write in entry.get("writes") or []}
        keep = {compaction.part_source_key(v["Key"]) for v in listing
                if v.get("IsLatest") and not v["IsDeleteMarker"] and "/" not in v["Key"][len(current):]
                and compaction.part_source_key(v["Key"])} - run_sources
        folder = root + catalogLayout.run_folder(name, prune_key)
        carried = compaction.rebuild_table(s3, bucket, current, folder, keep, stamp, max_workers=max_workers)
        new_relative = _relative(root, folder)
        _point_table(glue, database_name, glue_name, committed, root, bucket, new_relative)
        superseded = list(committed.get("supersededLocations") or [])
        superseded.append({"location": committed["location"], "supersededAt": now})
        state_table.update_item(
            Key=_key(database_id, asset_id, f"TABLE#{name}"),
            UpdateExpression="SET #l = :l, supersededLocations = :s, partCount = :c, "
                             "glueTableInput = :g",
            ExpressionAttributeNames={"#l": "location"},
            ExpressionAttributeValues={":l": new_relative, ":s": superseded, ":c": len(carried),
                                       ":g": _plain(_input_at(committed, root, bucket, new_relative, glue_name))})
        result.rebuilt_tables.append(name)
    index_row = table_rows.get(catalogLayout.FILE_INDEX_TABLE)
    if file_index_swapped:
        if index_row and index_row.get("location"):
            glueRegistration.swap_file_index_partition(
                glue, database_name, run["dbKey"], asset_key,
                catalogLayout.location_uri(bucket, root, index_row["location"]), exists=True)
        else:
            glueRegistration.delete_partition(glue, database_name, run["dbKey"], asset_key)
    remove_append_pending(state_table, database_id, asset_id, run["runId"])
    return result


def _input_at(committed: Dict[str, Any], root: str, bucket: str, location: str,
              glue_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
    stored = committed.get("glueTableInput")
    if not stored:
        return None
    # A stored input is replayed only when it names this asset's table (the name the commit builds from the asset
    # key, ``glue_name``) and a Location under the asset's root (review H1).
    import itemValidation
    descriptor = stored.get("StorageDescriptor") if isinstance(stored, dict) else None
    if (glue_name is None or not isinstance(stored, dict) or stored.get("Name") != glue_name
            or not isinstance(descriptor, dict)
            or not str(descriptor.get("Location", "")).startswith(f"s3://{bucket}/{root}")
            or set(stored) - set(glueRegistration.TABLE_INPUT_KEYS)):
        raise itemValidation.ResultInvalid("a stored table input does not name this asset's table")
    updated = dict(stored)
    descriptor = dict(updated.get("StorageDescriptor") or {})
    descriptor["Location"] = catalogLayout.location_uri(bucket, root, location)
    updated["StorageDescriptor"] = descriptor
    return updated


def _point_table(glue: Any, database_name: str, glue_name: str, committed: Dict[str, Any], root: str, bucket: str,
                 location: str) -> None:
    """Put a table at ``location`` with the definition its ``TABLE#`` row records (the ``glueTableInput`` last
    passed to Glue), or, when the row has none, keeping the definition Glue holds."""
    table_input = _input_at(committed, root, bucket, location, glue_name)
    if table_input is None:
        glueRegistration.swap_table_location(glue, database_name, glue_name,
                                             catalogLayout.location_uri(bucket, root, location))
    else:
        glueRegistration.register_table(glue, database_name, table_input, exists=True)
