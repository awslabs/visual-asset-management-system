#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The catalog prune function (RI-19).

One Lambda, four operations on one asset, all inside the asset's ``.vams-catalog/`` folder:

* ``removeFiles``: rebuild every pipeline-owned table (and ``file_index``) into a new run folder without the parts of
  files that have no ``current`` ``FILE#`` row, swap Glue, commit under the generation guard, record the replaced
  folders in ``TABLE#.supersededLocations`` and the archived files' folders in ``FILE#.retainedLocations``, and send
  the delayed ``deleteSuperseded`` message. Level-triggered: it works from the ``FILE#`` rows, not from the keys the
  caller names, so a retry after another commit converges.
  A table none of whose parts belongs to a live file is not rebuilt empty: it is dropped (its Glue table and its
  ``TABLE#`` row are removed, after the guarded commit) and each of its run folders is recorded in a ``DROPPED#`` row
  for the same delayed cleanup. The next run that catalogs a file of the table registers it again.
* ``deleteSuperseded``: delete the superseded run folders that are past the grace, by ``VersionId``, and remove the
  deleted entries from the ``TABLE#`` row by ``location``; the same for the folders of the ``DROPPED#`` rows (never a
  folder a ``TABLE#`` row names as its Location). Takes no lease, so a commit may append while it runs.
* ``deleteRunFolder``: delete a run folder no ``TABLE#`` row names (an abandoned run), after pointing Glue away from it.
* ``restoreFileIndex``: copy the newest catalog-stamped version of the ``file_index`` part into a new run folder and
  swap the partition to it; with no such version, record a whole-asset reconcile run.

Deletion rules. Every delete names a ``VersionId`` (``catalogWrites.delete_version``). A version is deleted only when
its own metadata carries the catalog workflow stamp of this asset; any other version is left and counted. A delete
marker is removed only when no foreign version sits under its key. Only a folder of the form
``.vams-catalog/tables/{table}/{12 hex}/`` is ever deleted, so a user-provided table folder is never touched.

Crash safety. The order is: write the new folder, swap Glue, commit the guarded ``ASSET`` update, write the rows,
send the message. A failure before the commit swaps Glue back to the row's Location and deletes the versions this
invocation wrote. A crash leaves one of: an unreferenced run folder (``deleteRunFolder``), a Glue table that names a
folder the ``TABLE#`` row does not (``deleteRunFolder`` swaps it back; ``removeFiles`` swaps forward from a fresh
``GetTable``), or a committed swap whose rows are stale (the next ``removeFiles`` rebuilds from the row's
Location). Each of those is finished by the next invocation.

The pipeline's boto3 clients and tables come from ``catalogClients`` only; this module reads no Parameter Store value.
"""

import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import catalogClients
import catalogCommit
import catalogLayout
import catalogState
import commitLease
import compaction
import dataCatalogKeys
import delayedCleanup
import fileIndex
import glueRegistration
import guardedCommit
from catalogConstants import (CATALOG_WORKFLOW_ID, SKIP_BUCKET_NOT_CONNECTED, STATE_DEREGISTERED,
                              STATE_DEREGISTERING, STATE_ENABLED, STATE_ENABLING)
from catalogWrites import WriteRecord, catalog_stamp, copy_stamped_object, delete_version
from customLogging.logger import safeLogger
from s3MetadataEncoding import decode_metadata

logger = safeLogger(service="AssetDataCatalogPrune")

PRUNE_GUARD_ATTEMPTS = 3
# The condition of the backend's ``dataCatalogState.record_pending_whole_asset_run`` (a test reads both).
PENDING_RECORD_CONDITION = ("attribute_exists(recordKey) AND attribute_not_exists(pendingWholeAssetRunId) "
                            "AND attribute_not_exists(nextWholeAssetRunId)")

OPERATION_REMOVE_FILES = "removeFiles"
OPERATION_DELETE_SUPERSEDED = "deleteSuperseded"
OPERATION_DELETE_RUN_FOLDER = "deleteRunFolder"
OPERATION_RESTORE_FILE_INDEX = "restoreFileIndex"
OPERATIONS = (OPERATION_REMOVE_FILES, OPERATION_DELETE_SUPERSEDED, OPERATION_DELETE_RUN_FOLDER,
              OPERATION_RESTORE_FILE_INDEX)

OUTCOME_COMMITTED = "committed"
OUTCOME_NO_CHANGE = "noChange"
OUTCOME_SUPERSEDED = "superseded"
OUTCOME_PENDING_RECORDED = "pendingRecorded"

SYSTEM_USER = "SYSTEM_USER"
FILE_INDEX_TABLE = catalogLayout.FILE_INDEX_TABLE
DELETE_CONCURRENCY = 16
# deleteSuperseded stops starting a folder when this little time is left; the sweep and the next message finish it.
TIME_RESERVE_MILLISECONDS = 120_000
# removeFiles stops starting a table rebuild below this: the swap, the commit and the rows still have to fit.
REMOVE_TIME_RESERVE_MILLISECONDS = 240_000
RESTORE_VERSIONS_LIMIT = 200
ENTRIES_LIMIT = 10_000
TABLE_FOLDERS_LIMIT = 1_000
_RUN_KEY = re.compile(r"^[0-9a-f]{12}$")
# The only folders a prune deletes, relative to the asset root.
_DELETABLE_FOLDER = re.compile(r"^\.vams-catalog/tables/[a-z][a-z0-9_]{0,62}/[0-9a-f]{12}/$")
_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_ID_MAX = 256

# The record of a run folder of a dropped table: ``DROPPED#{table}#{12 hex}`` with ``table``, ``location`` and
# ``supersededAt``. It lives until ``deleteSuperseded`` has deleted the folder.
DROPPED_PREFIX = "DROPPED#"

_LIVE_STATES = (STATE_ENABLING, STATE_ENABLED)
_NOT_LIVE_STATES = (STATE_DEREGISTERING, STATE_DEREGISTERED)


# ---------------------------------------------------------------------------------------------------------------
# Payload and context
# ---------------------------------------------------------------------------------------------------------------

def _validate(event: Any) -> Dict[str, Any]:
    if not isinstance(event, dict):
        raise ValueError("the payload must be an object")
    operation = event.get("operation")
    if operation not in OPERATIONS:
        raise ValueError(f"unknown operation: {str(operation)[:64]}")
    ids = {}
    for name in ("databaseId", "assetId"):
        value = event.get(name)
        if not isinstance(value, str) or not value or len(value) > _ID_MAX or "#" in value:
            raise ValueError(f"{name} is not a valid id")
        ids[name] = value
    payload: Dict[str, Any] = {"operation": operation, "relativeFileKeys": [], "tableNames": [], "runKey": ""}
    payload.update(ids)
    if operation == OPERATION_REMOVE_FILES:
        keys = event.get("relativeFileKeys", [])
        if not isinstance(keys, list):
            raise ValueError("relativeFileKeys must be a list")
        for key in keys:
            if isinstance(key, str) and dataCatalogKeys.has_empty_segment(key):
                raise ValueError(f"{dataCatalogKeys.EMPTY_SEGMENT_REASON}: {key[:1024]}")
            if not isinstance(key, str) or not dataCatalogKeys.is_canonical_relative_key(key):
                raise ValueError(f"not a canonical relative key: {str(key)[:1024]}")
        names = event.get("tableNames", [])
        if not isinstance(names, list) or any(not isinstance(n, str) or not _TABLE_NAME.fullmatch(n)
                                              for n in names):
            raise ValueError("tableNames must be a list of table names")
        payload["relativeFileKeys"] = sorted(set(keys))
        payload["tableNames"] = sorted(set(names))
        seen = event.get("generationSeen")
        payload["generationSeen"] = seen if isinstance(seen, int) and not isinstance(seen, bool) else None
    elif operation == OPERATION_DELETE_RUN_FOLDER:
        run = event.get("runKey")
        if not isinstance(run, str) or not _RUN_KEY.fullmatch(run):
            raise ValueError("runKey must be 12 lower-case hex characters")
        payload["runKey"] = run
    return payload


def _result(operation: str, outcome: str, run_key: str = "") -> Dict[str, str]:
    return {"operation": operation, "outcome": outcome, "runKey": run_key}


def _now() -> int:
    return int(time.time())


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _env_int(name: str) -> int:
    try:
        value = int(os.environ[name])
    except (KeyError, ValueError):
        raise ValueError(f"{name} is not set to an integer") from None
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


class _Ctx:
    """Everything one invocation shares."""

    def __init__(self, payload: Dict[str, Any], context: Any):
        self.payload = payload
        self.context = context
        self.db, self.asset = payload["databaseId"], payload["assetId"]
        self.owner = f"prune-{_new_uuid()}"
        self.run_key = dataCatalogKeys.run_key(self.owner)
        self.glue_db = os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]
        self.queue_url = os.environ["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"]
        self.max_runtime = _env_int("DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS")
        self.s3 = catalogClients.client("s3")
        self.glue = catalogClients.client("glue")
        self.sqs = catalogClients.client("sqs")
        self.state = catalogClients.table(os.environ["ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME"])
        self.assets = catalogClients.table(os.environ["ASSET_STORAGE_TABLE_NAME"])
        self.buckets = catalogClients.table(os.environ["S3_ASSET_BUCKETS_STORAGE_TABLE_NAME"])
        self.db_key = dataCatalogKeys.db_key(self.db)
        self.asset_key = dataCatalogKeys.asset_key(self.db, self.asset)
        self.stamp = catalog_stamp(self.db, self.asset, SYSTEM_USER, self.owner)
        self.bucket = ""
        self.root = ""

    def time_left_ms(self) -> Optional[int]:
        getter = getattr(self.context, "get_remaining_time_in_millis", None)
        if not callable(getter):
            return None
        try:
            return int(getter())
        except (TypeError, ValueError):
            return None

    def glue_name(self, table: str) -> str:
        return glueRegistration.glue_table_name(self.asset_key, table)

    def uri(self, relative_folder: str) -> str:
        return catalogLayout.location_uri(self.bucket, self.root, relative_folder)


def _read_record(ctx: _Ctx) -> Optional[Dict[str, Any]]:
    return catalogState.get_asset_record(ctx.state, ctx.db, ctx.asset)


def _is_live(record: Optional[Dict[str, Any]]) -> bool:
    return bool(record) and record.get("state") in _LIVE_STATES


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


@contextmanager
def _lease(ctx: _Ctx) -> Iterator[None]:
    commitLease.acquire_commit_lease(ctx.state, ctx.db, ctx.asset, ctx.owner, _now())
    try:
        yield
    finally:
        try:
            commitLease.release_commit_lease(ctx.state, ctx.db, ctx.asset, ctx.owner)
        except Exception as error:  # the lease expires on its own; never mask the operation's own result
            logger.warning("Releasing the commit lease failed", errorType=type(error).__name__)


# ---------------------------------------------------------------------------------------------------------------
# Row and location helpers
# ---------------------------------------------------------------------------------------------------------------

def _table_name_of(record_key: str) -> str:
    return record_key[len("TABLE#"):]


def _read_table_rows(ctx: _Ctx) -> Dict[str, Dict[str, Any]]:
    rows: Dict[str, Dict[str, Any]] = {}
    for row in guardedCommit.query_records(ctx.state, ctx.db, ctx.asset, "TABLE#"):
        name = _table_name_of(str(row.get(catalogState.SORT_ATTRIBUTE, "")))
        if _TABLE_NAME.fullmatch(name):
            rows[name] = row
    return rows


def _run_folder_pattern(table: str) -> "re.Pattern[str]":
    return re.compile(r"^\.vams-catalog/tables/" + re.escape(table) + r"/[0-9a-f]{12}/$")


def _owned_location(row: Optional[Dict[str, Any]], table: str) -> Optional[str]:
    """The row's asset-relative Location when it is a run folder of this table, else ``None`` (a hostile or
    user-provided Location is never rebuilt, read or deleted)."""
    location = (row or {}).get("location")
    if isinstance(location, str) and _run_folder_pattern(table).fullmatch(location):
        return location
    return None


def _entries(row: Optional[Dict[str, Any]], table: str) -> Tuple[List[Dict[str, Any]], int]:
    """``(valid entries, invalid count)`` of the row's ``supersededLocations``. An entry is valid when it is a map
    with a run-folder ``location`` of this table and a whole-number ``supersededAt``."""
    raw = (row or {}).get("supersededLocations")
    if not isinstance(raw, list):
        return [], 0
    pattern = _run_folder_pattern(table)
    valid, invalid = [], 0
    for entry in raw[:ENTRIES_LIMIT]:
        location = entry.get("location") if isinstance(entry, dict) else None
        at = entry.get("supersededAt") if isinstance(entry, dict) else None
        if (isinstance(location, str) and pattern.fullmatch(location) and not isinstance(at, (bool, str))
                and at is not None and int(at) == at):
            valid.append(entry)
        else:
            invalid += 1
    return valid, invalid


def _is_catalog_stamp(metadata: Dict[str, str], ctx: _Ctx) -> bool:
    lowered = decode_metadata({str(k).lower(): v for k, v in (metadata or {}).items()})
    return (lowered.get("vams-changeworkflowid") == CATALOG_WORKFLOW_ID
            and lowered.get("databaseid") == ctx.db and lowered.get("assetid") == ctx.asset)


def _not_found(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NoSuchVersion", "NotFound")


def _run_all(tasks: List[Any]) -> List[Any]:
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=min(DELETE_CONCURRENCY, len(tasks))) as pool:
        futures = [pool.submit(task) for task in tasks]
    return [future.result() for future in futures]


def _delete_folder(ctx: _Ctx, folder_key: str) -> Tuple[int, int]:
    """Delete every catalog-stamped version (and the delete markers of keys with no foreign version) under
    ``folder_key``, each by ``VersionId``. Returns ``(deleted, foreign)``; a folder that holds a foreign version
    keeps it."""
    if not ctx.root or not folder_key.startswith(ctx.root) or not _DELETABLE_FOLDER.fullmatch(
            folder_key[len(ctx.root):]):
        raise ValueError("a prune deletes only run folders: .vams-catalog/tables/{table}/{12 hex}/ of the asset")
    versions = compaction.list_versions(ctx.s3, ctx.bucket, folder_key)

    def classify(version: Dict[str, Any]):
        key, version_id = version["Key"], version.get("VersionId")
        if not version_id:
            return key, version_id, None
        try:
            head = ctx.s3.head_object(Bucket=ctx.bucket, Key=key, VersionId=version_id)
        except ClientError as error:
            if _not_found(error):
                return key, version_id, "gone"
            raise
        return key, version_id, "own" if _is_catalog_stamp(head.get("Metadata") or {}, ctx) else "foreign"

    data = [v for v in versions if not v["IsDeleteMarker"]]
    verdicts = _run_all([lambda v=v: classify(v) for v in data])
    foreign_keys = {key for key, _, verdict in verdicts if verdict in ("foreign", None)}
    own = [(key, version_id) for key, version_id, verdict in verdicts if verdict == "own"]
    _run_all([lambda k=k, i=i: delete_version(ctx.s3, ctx.bucket, k, i, root=ctx.root) for k, i in own])
    markers = [(v["Key"], v.get("VersionId")) for v in versions
               if v["IsDeleteMarker"] and v["Key"] not in foreign_keys and v.get("VersionId")]
    _run_all([lambda k=k, i=i: delete_version(ctx.s3, ctx.bucket, k, i, root=ctx.root) for k, i in markers])
    foreign = sum(1 for _, _, verdict in verdicts if verdict in ("foreign", None))
    return len(own) + len(markers), foreign


def _delete_written(ctx: _Ctx, writes: Iterable[WriteRecord]) -> None:
    """Delete the versions this invocation wrote (by ``VersionId``); a failure is logged, the sweep finds the rest."""
    for record in writes:
        try:
            if record.get("versionId"):
                delete_version(ctx.s3, ctx.bucket, record["key"], record["versionId"], root=ctx.root)
        except Exception as error:
            logger.warning("Deleting an unreferenced prune write failed", errorType=type(error).__name__)


def _glue_location(ctx: _Ctx, table: str) -> Optional[str]:
    """The Location Glue names for ``table`` (the asset's ``file_index`` partition for ``file_index``), or ``None``."""
    try:
        if table == FILE_INDEX_TABLE:
            partition = ctx.glue.get_partition(DatabaseName=ctx.glue_db, TableName=FILE_INDEX_TABLE,
                                               PartitionValues=[ctx.db_key, ctx.asset_key])["Partition"]
            return (partition.get("StorageDescriptor") or {}).get("Location")
        found = ctx.glue.get_table(DatabaseName=ctx.glue_db, Name=ctx.glue_name(table))["Table"]
        return (found.get("StorageDescriptor") or {}).get("Location")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "EntityNotFoundException":
            return None
        raise


def _point_glue(ctx: _Ctx, table: str, location_uri: str, version_id: Optional[str] = None) -> None:
    if table == FILE_INDEX_TABLE:
        glueRegistration.swap_file_index_partition(ctx.glue, ctx.glue_db, ctx.db_key, ctx.asset_key, location_uri,
                                                   exists=True)
    else:
        glueRegistration.swap_table_location(ctx.glue, ctx.glue_db, ctx.glue_name(table), location_uri,
                                             version_id)


def _glue_version(ctx: _Ctx, table: str) -> Optional[str]:
    if table == FILE_INDEX_TABLE:
        return None
    found = ctx.glue.get_table(DatabaseName=ctx.glue_db, Name=ctx.glue_name(table))["Table"]
    return str(found.get("VersionId", ""))


def _send_cleanup(ctx: _Ctx, swap_time: int) -> None:
    """Best effort: the entries stay in the ``TABLE#`` rows, where the sweep and the next prune find them."""
    try:
        delayedCleanup.send_delete_superseded(ctx.sqs, ctx.queue_url, ctx.db, ctx.asset, swap_time,
                                              ctx.max_runtime,
                                              now=_now())
    except Exception as error:
        logger.warning("The delayed cleanup message was not sent", errorType=type(error).__name__)


def _append_superseded(ctx: _Ctx, table: str, location: str, relative_old: Optional[str], swap_time: int) -> None:
    """Set the row's ``location`` and append the replaced folder, in one update that never rewrites the list."""
    names = {"#loc": "location", "#sup": "supersededLocations"}
    values: Dict[str, Any] = {":new": location}
    expression = "SET #loc = :new"
    if relative_old and relative_old != location:
        expression += ", #sup = list_append(if_not_exists(#sup, :empty), :entry)"
        values[":empty"] = []
        values[":entry"] = [{"location": relative_old, "supersededAt": int(swap_time)}]
    try:
        ctx.state.update_item(Key=_row_key(ctx, f"TABLE#{table}"), UpdateExpression=expression,
                              ConditionExpression="attribute_exists(recordKey)", ExpressionAttributeNames=names,
                              ExpressionAttributeValues=values)
    except ClientError as error:
        if not _condition_failed(error):
            raise
        logger.warning("A table row was removed before the prune wrote it")


def _row_key(ctx: _Ctx, record_key: str) -> Dict[str, str]:
    return {catalogState.PARTITION_ATTRIBUTE: catalogState.partition_key(ctx.db, ctx.asset),
            catalogState.SORT_ATTRIBUTE: record_key}


# ---------------------------------------------------------------------------------------------------------------
# The guarded swap shared by removeFiles and restoreFileIndex
# ---------------------------------------------------------------------------------------------------------------

class _Plan:
    """What one attempt wrote and how to point the tables at it."""

    def __init__(self) -> None:
        self.writes: List[WriteRecord] = []
        # table -> (previous relative folder or None, new relative folder)
        self.moves: Dict[str, Tuple[Optional[str], str]] = {}
        self.swapped: List[str] = []
        # table -> (its run folder, the superseded entries its row held): tables with no live file, dropped after the commit
        self.drops: Dict[str, Tuple[str, List[Dict[str, Any]]]] = {}
        self.retained: List[Tuple[str, Dict[str, str]]] = []  # (FILE# recordKey, {table: replaced folder})


def _rollback(ctx: _Ctx, plan: _Plan) -> None:
    """Point each swapped table back at the Location its row names, then delete what the attempt wrote.

    The objects of a table whose swap-back failed are kept: Glue still names that new folder, and deleting its parts
    would leave the table reading an empty folder. ``deleteRunFolder`` finds the folder (Glue names it, the row does
    not), swaps the table back and leaves the objects to ``deleteSuperseded`` after the grace."""
    stuck: Set[str] = set()
    for table in reversed(plan.swapped):
        previous = plan.moves[table][0]
        if not previous:
            continue
        try:
            _point_glue(ctx, table, ctx.uri(previous))
        except Exception as error:
            stuck.add(ctx.root + plan.moves[table][1])
            logger.warning("Swapping a table back failed", table=table, errorType=type(error).__name__)
    plan.swapped = []
    _delete_written(ctx, [w for w in plan.writes if not any(w["key"].startswith(folder) for folder in stuck)])


def _guarded(ctx: _Ctx, operation: str, build: Any) -> Dict[str, str]:
    """Take the lease and run ``build(record) -> _Plan | None`` under up to ``PRUNE_GUARD_ATTEMPTS`` tries."""
    if not _is_live(_read_record(ctx)):
        return _result(operation, OUTCOME_SUPERSEDED)
    with _lease(ctx):
        for _ in range(PRUNE_GUARD_ATTEMPTS):
            record = _read_record(ctx)
            if not _is_live(record):
                return _result(operation, OUTCOME_SUPERSEDED)
            plan = build(record)
            if plan is None:
                return _result(operation, OUTCOME_NO_CHANGE)
            swap_time = _now()
            try:
                for table in plan.moves:
                    previous, new = plan.moves[table]
                    version = _glue_version(ctx, table)
                    plan.swapped.append(table)  # before the call: a call that failed half-way is swapped back too
                    _point_glue(ctx, table, ctx.uri(new), version)
                committed = guardedCommit.commit_asset_record(ctx.state, ctx.db, ctx.asset,
                                                              int(record.get("generation", 0)),
                                                              {"dateModified": _iso(swap_time)})
            except Exception:
                _rollback(ctx, plan)
                raise
            if committed:
                _write_rows(ctx, plan, swap_time)
                _apply_drops(ctx, plan, swap_time)
                return _result(operation, OUTCOME_COMMITTED, ctx.run_key)
            _rollback(ctx, plan)
        raise glueRegistration.GuardFailed("", "commit")


def _write_rows(ctx: _Ctx, plan: _Plan, swap_time: int) -> None:
    for table, (previous, new) in plan.moves.items():
        _append_superseded(ctx, table, new, previous, swap_time)
    for record_key, folders in plan.retained:
        try:
            ctx.state.update_item(
                Key=_row_key(ctx, record_key),
                UpdateExpression="SET retainedLocations = :merged",
                ConditionExpression="#s = :archived",
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={":archived": "archived", ":merged": folders})
        except ClientError as error:
            if not _condition_failed(error):
                raise
    _send_cleanup(ctx, swap_time)


# ---------------------------------------------------------------------------------------------------------------
# removeFiles
# ---------------------------------------------------------------------------------------------------------------

def _current_parts(ctx: _Ctx, folder_key: str) -> List[Dict[str, Any]]:
    return [v for v in compaction.list_versions(ctx.s3, ctx.bucket, folder_key)
            if v.get("IsLatest") and not v["IsDeleteMarker"] and "/" not in v["Key"][len(folder_key):]]


def _archived_retention(ctx: _Ctx, payload: Dict[str, Any], rebuilt: Dict[str, str]
                        ) -> List[Tuple[str, Dict[str, str]]]:
    """For each ``archived`` ``FILE#`` row of a named file: its existing ``retainedLocations`` plus, for each rebuilt
    table the row names, the folder that was replaced."""
    retained: List[Tuple[str, Dict[str, str]]] = []
    for key in payload["relativeFileKeys"]:
        for row in guardedCommit.query_records(ctx.state, ctx.db, ctx.asset, dataCatalogKeys.file_record_prefix(key)):
            if row.get("state") != "archived":
                continue
            names = row.get("tableNames") if isinstance(row.get("tableNames"), list) else []
            merged = {k: v for k, v in (row.get("retainedLocations") or {}).items()
                      if isinstance(k, str) and isinstance(v, str)}
            merged.update({t: rebuilt[t] for t in names if t in rebuilt})
            if merged != (row.get("retainedLocations") or {}):
                retained.append((row[catalogState.SORT_ATTRIBUTE], merged))
    return retained


def _live_table_names(ctx: _Ctx) -> Set[str]:
    """The tables a ``current`` ``FILE#`` row names: a table with a live file is never dropped."""
    names: Set[str] = set()
    for row in guardedCommit.query_records(ctx.state, ctx.db, ctx.asset, "FILE#"):
        if row.get("state", "current") == "current" and isinstance(row.get("tableNames"), list):
            names.update(n for n in row["tableNames"] if isinstance(n, str))
    return names


def _holds_no_live_part(parts: List[Dict[str, Any]], current: Set[str]) -> bool:
    """True when the folder holds no part of a live file: it has no part, or every part names a source file that
    is no longer ``current``. A part whose name carries no source file is not known to be dead: the table stays."""
    for part in parts:
        source = compaction.part_source_key(part["Key"])
        if source is None or source in current:
            return False
    return True


def _dropped_key(table: str, location: str) -> str:
    return f"{DROPPED_PREFIX}{table}#{location.rstrip('/').rsplit('/', 1)[-1]}"


def _apply_drops(ctx: _Ctx, plan: _Plan, swap_time: int) -> None:
    """After the guarded commit: for each dropped table, record its folders for the delayed cleanup, delete the Glue
    table and then its ``TABLE#`` row. Each step is repeatable: a crash between them leaves a row the next prune
    plans the drop for again (the table still holds no live part), and a ``DROPPED#`` record for a folder a ``TABLE#``
    row still names is never deleted by ``deleteSuperseded``."""
    for table, (folder, entries) in plan.drops.items():
        folders = [(e["location"], int(e["supersededAt"])) for e in entries if e.get("location") != folder]
        folders.append((folder, int(swap_time)))
        for location, at in folders:
            try:
                ctx.state.update_item(
                    Key=_row_key(ctx, _dropped_key(table, location)),
                    UpdateExpression="SET #t = :table, #l = :location, supersededAt = :at",
                    ConditionExpression="attribute_not_exists(recordKey)",
                    ExpressionAttributeNames={"#t": "table", "#l": "location"},
                    ExpressionAttributeValues={":table": table, ":location": location, ":at": at})
            except ClientError as error:
                if not _condition_failed(error):
                    raise
        glueRegistration.delete_table(ctx.glue, ctx.glue_db, ctx.glue_name(table))
        try:
            ctx.state.delete_item(Key=_row_key(ctx, f"TABLE#{table}"),
                                  ConditionExpression="#l = :folder",
                                  ExpressionAttributeNames={"#l": "location"},
                                  ExpressionAttributeValues={":folder": folder})
        except ClientError as error:
            if not _condition_failed(error):
                raise
            logger.warning("A table row changed before the prune dropped it; it was left")


def _remove_files(ctx: _Ctx) -> Dict[str, str]:
    payload = ctx.payload

    def build(record: Dict[str, Any]) -> Optional[_Plan]:
        current = catalogCommit.current_source_keys(ctx.state, ctx.db, ctx.asset)
        live_tables = _live_table_names(ctx)
        rows = _read_table_rows(ctx)
        plan = _Plan()
        stopped_early = False
        try:
            for table in sorted(rows):
                if table == FILE_INDEX_TABLE or rows[table].get("source") != "extract":
                    continue
                left = ctx.time_left_ms()
                if left is not None and left < REMOVE_TIME_RESERVE_MILLISECONDS:
                    # Partial progress: the tables moved so far are swapped and committed below, and the rest (the
                    # index included) wait for the next prune, which works from the rows and so continues.
                    logger.warning("Too little time left to rebuild every table; the next prune continues")
                    stopped_early = True
                    break
                previous = _owned_location(rows[table], table)
                if previous is None:
                    continue
                parts = _current_parts(ctx, ctx.root + previous)
                if table not in live_tables and _holds_no_live_part(parts, current):
                    entries, _ = _entries(rows[table], table)
                    plan.drops[table] = (previous, entries)
                    continue
                if not any(compaction.part_source_key(p["Key"]) not in current
                           for p in parts if compaction.part_source_key(p["Key"]) is not None):
                    continue
                new = catalogLayout.run_folder(table, ctx.run_key)
                carried = compaction.rebuild_table(ctx.s3, ctx.bucket, ctx.root + previous, ctx.root + new, current,
                                                   ctx.stamp, root=ctx.root)
                plan.writes.extend(carried)
                plan.moves[table] = (previous, new)
            if not stopped_early:
                _rebuild_index(ctx, rows, current, plan)
            if not plan.moves and not plan.drops:
                return None
            rebuilt = {t: previous for t, (previous, _) in plan.moves.items() if previous}
            rebuilt.update({t: folder for t, (folder, _) in plan.drops.items()})
            plan.retained = _archived_retention(ctx, payload, rebuilt)
            return plan
        except Exception:
            _delete_written(ctx, plan.writes)
            raise

    return _guarded(ctx, OPERATION_REMOVE_FILES, build)


def _rebuild_index(ctx: _Ctx, rows: Dict[str, Dict[str, Any]], current: Set[str], plan: _Plan) -> None:
    index_row = rows.get(FILE_INDEX_TABLE)
    previous = _owned_location(index_row, FILE_INDEX_TABLE)
    if previous is None:
        return
    table = fileIndex.read_file_index_table(ctx.s3, ctx.bucket, ctx.root + previous)
    if table is None:
        return
    removed = []
    for key in table.column("relative_key").to_pylist():
        try:
            if key is not None and dataCatalogKeys.source_key(key) not in current:
                removed.append(key)
        except dataCatalogKeys.NonCanonicalKeyError:
            continue  # a row the pipeline would not have written is kept, not guessed at
        except ValueError:
            continue
    if not removed:
        return
    merged = fileIndex.merge_file_index_table(table, removed, [], [])
    new = catalogLayout.run_folder(FILE_INDEX_TABLE, ctx.run_key)
    plan.writes.append(fileIndex.write_file_index_table(ctx.s3, ctx.bucket, ctx.root + new, merged, ctx.stamp,
                                                           root=ctx.root))
    plan.moves[FILE_INDEX_TABLE] = (previous, new)


# ---------------------------------------------------------------------------------------------------------------
# restoreFileIndex
# ---------------------------------------------------------------------------------------------------------------

def _record_pending_reconcile(ctx: _Ctx) -> None:
    """What ``dataCatalogState.record_pending_whole_asset_run`` writes; the sweep sends the run."""
    try:
        ctx.state.update_item(
            Key=catalogState.asset_record_key(ctx.db, ctx.asset),
            UpdateExpression="SET pendingWholeAssetRunId = :run, pendingWholeAssetReason = :reason, "
                             "pendingSince = :since",
            ConditionExpression=PENDING_RECORD_CONDITION,
            ExpressionAttributeValues={":run": _new_uuid().hex, ":reason": "reconcile", ":since": _iso(_now())})
    except ClientError as error:
        if not _condition_failed(error):
            raise


def _restore_file_index(ctx: _Ctx) -> Dict[str, str]:
    operation = OPERATION_RESTORE_FILE_INDEX

    def build(record: Dict[str, Any]) -> Optional[_Plan]:
        rows = _read_table_rows(ctx)
        previous = _owned_location(rows.get(FILE_INDEX_TABLE), FILE_INDEX_TABLE)
        source = _newest_stamped_index_version(ctx, previous) if previous else None
        if source is None:
            _record_pending_reconcile(ctx)
            raise _PendingRecorded()
        new = catalogLayout.run_folder(FILE_INDEX_TABLE, ctx.run_key)
        plan = _Plan()
        try:
            plan.writes.append(copy_stamped_object(ctx.s3, ctx.bucket, source["Key"], source["VersionId"],
                                                   ctx.root + new + fileIndex.FILE_INDEX_PART, ctx.stamp,
                                                   source_size=int(source.get("Size", 0)), root=ctx.root))
        except Exception:
            _delete_written(ctx, plan.writes)
            raise
        plan.moves[FILE_INDEX_TABLE] = (previous, new)
        return plan

    try:
        return _guarded(ctx, operation, build)
    except _PendingRecorded:
        return _result(operation, OUTCOME_PENDING_RECORDED)


class _PendingRecorded(Exception):
    """Internal: no catalog-stamped version of the index part exists; the reconcile run is recorded."""


def _newest_stamped_index_version(ctx: _Ctx, previous: str) -> Optional[Dict[str, Any]]:
    key = ctx.root + previous + fileIndex.FILE_INDEX_PART
    versions = [v for v in compaction.list_versions(ctx.s3, ctx.bucket, key)
                if v["Key"] == key and not v["IsDeleteMarker"] and v.get("VersionId")]
    versions.sort(key=lambda v: v.get("LastModified") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    for version in versions[:RESTORE_VERSIONS_LIMIT]:
        try:
            head = ctx.s3.head_object(Bucket=ctx.bucket, Key=key, VersionId=version["VersionId"])
        except ClientError as error:
            if _not_found(error):
                continue
            raise
        if _is_catalog_stamp(head.get("Metadata") or {}, ctx):
            return version
    return None


# ---------------------------------------------------------------------------------------------------------------
# deleteSuperseded
# ---------------------------------------------------------------------------------------------------------------

def _remove_entries(ctx: _Ctx, table: str, row: Dict[str, Any], gone: Set[str]) -> None:
    """``SET supersededLocations = :remaining`` under ``supersededLocations = :read``: the list as read, without the
    entries whose ``location`` was deleted (matched by ``location``, never by index). On a refused condition the row
    is read again and ``:remaining`` is recomputed from the fresh list, so an entry a commit appended is kept and an
    entry another run removed is not removed twice."""
    for _ in range(PRUNE_GUARD_ATTEMPTS):
        read = row.get("supersededLocations")
        if not isinstance(read, list):
            return
        remaining = [e for e in read if not (isinstance(e, dict) and e.get("location") in gone)]
        if remaining == read:
            return
        try:
            ctx.state.update_item(Key=_row_key(ctx, f"TABLE#{table}"),
                                  UpdateExpression="SET supersededLocations = :remaining",
                                  ConditionExpression="supersededLocations = :read",
                                  ExpressionAttributeValues={":remaining": remaining, ":read": read})
            return
        except ClientError as error:
            if not _condition_failed(error):
                raise
        row = ctx.state.get_item(Key=_row_key(ctx, f"TABLE#{table}"), ConsistentRead=True).get("Item")
        if not row:
            return
    logger.warning("The superseded list kept changing; the next prune removes the deleted entries")


def _delete_superseded(ctx: _Ctx) -> Dict[str, str]:
    operation = OPERATION_DELETE_SUPERSEDED
    if not _is_live(_read_record(ctx)):  # like the other operations: nothing is written for a registration going away
        return _result(operation, OUTCOME_SUPERSEDED)
    due_before = _now() - (ctx.max_runtime + delayedCleanup.GRACE_MARGIN_SECONDS)
    changed = False
    for table, row in sorted(_read_table_rows(ctx).items()):
        entries, invalid = _entries(row, table)
        if invalid:
            logger.warning("Superseded entries that are not run folders of the table were ignored", count=invalid)
        named = _owned_location(row, table)
        gone: Set[str] = set()
        for entry in entries:
            if int(entry["supersededAt"]) > due_before:
                continue
            left = ctx.time_left_ms()
            if left is not None and left < TIME_RESERVE_MILLISECONDS:
                break
            location = entry["location"]
            if location != named:  # a folder the row names as its Location is live: never deleted, entry dropped
                _, foreign = _delete_folder(ctx, ctx.root + location)
                if foreign:
                    logger.warning("A superseded folder holds objects the catalog did not stamp; they were left",
                                   foreignObjects=foreign)
            gone.add(location)
        if gone:
            _remove_entries(ctx, table, row, gone)
            changed = True
    if _delete_dropped(ctx, due_before, _read_table_rows(ctx)):
        changed = True
    return _result(operation, OUTCOME_COMMITTED if changed else OUTCOME_NO_CHANGE)


def _delete_dropped(ctx: _Ctx, due_before: int, rows: Dict[str, Dict[str, Any]]) -> bool:
    """Delete the run folders of the ``DROPPED#`` records past the grace, then the records. A folder a ``TABLE#`` row
    names as its Location (the table was registered over it again, or the drop did not finish) is not deleted and its
    record is removed. A record that is not a run folder of its table is ignored."""
    changed = False
    for record in list(guardedCommit.query_records(ctx.state, ctx.db, ctx.asset, DROPPED_PREFIX)):
        table, location, at = record.get("table"), record.get("location"), record.get("supersededAt")
        if (not isinstance(table, str) or not _TABLE_NAME.fullmatch(table) or not isinstance(location, str)
                or not _run_folder_pattern(table).fullmatch(location) or isinstance(at, (bool, str)) or at is None
                or record.get(catalogState.SORT_ATTRIBUTE) != _dropped_key(table, location)):
            logger.warning("A dropped-table record that is not a run folder of its table was ignored")
            continue
        if int(at) > due_before:
            continue
        left = ctx.time_left_ms()
        if left is not None and left < TIME_RESERVE_MILLISECONDS:
            break
        if _owned_location(rows.get(table), table) != location:
            _, foreign = _delete_folder(ctx, ctx.root + location)
            if foreign:
                logger.warning("A dropped table's folder holds objects the catalog did not stamp; they were left",
                               foreignObjects=foreign)
        ctx.state.delete_item(Key=_row_key(ctx, record[catalogState.SORT_ATTRIBUTE]))
        changed = True
    return changed


# ---------------------------------------------------------------------------------------------------------------
# deleteRunFolder
# ---------------------------------------------------------------------------------------------------------------

def _table_folders(ctx: _Ctx, rows: Dict[str, Dict[str, Any]]) -> List[str]:
    """Table names that have a folder under ``.vams-catalog/tables/`` or a ``TABLE#`` row."""
    names: Set[str] = set(rows)
    prefix = ctx.root + catalogLayout.TABLES_FOLDER
    arguments: Dict[str, Any] = {"Bucket": ctx.bucket, "Prefix": prefix, "Delimiter": "/"}
    for _ in range(TABLE_FOLDERS_LIMIT):
        page = ctx.s3.list_objects_v2(**arguments)
        for entry in page.get("CommonPrefixes") or []:
            name = str(entry.get("Prefix", ""))[len(prefix):].rstrip("/")
            if _TABLE_NAME.fullmatch(name):
                names.add(name)
        if not page.get("IsTruncated"):
            break
        arguments["ContinuationToken"] = page.get("NextContinuationToken")
    return sorted(names)


def _run_is_open(record: Dict[str, Any], run: str) -> bool:
    """True while an ``openRuns`` entry that writes this run folder is still active."""
    now = _now()
    for entry in record.get("openRuns") or []:
        if not isinstance(entry, dict) or not catalogState.open_run_is_active(entry, now):
            continue
        execution = entry.get("executionId")
        if entry.get("runKey") == run or (isinstance(execution, str) and execution
                                          and dataCatalogKeys.run_key(execution) == run):
            return True
    return False


def _delete_run_folder(ctx: _Ctx) -> Dict[str, str]:
    operation, run = OPERATION_DELETE_RUN_FOLDER, ctx.payload["runKey"]
    record = _read_record(ctx)
    if not _is_live(record):
        return _result(operation, OUTCOME_SUPERSEDED, run)
    if _run_is_open(record, run):
        return _result(operation, OUTCOME_NO_CHANGE, run)
    changed = False
    with _lease(ctx):
        # Read again under the lease: a run that opened after the first read is not abandoned.
        record = _read_record(ctx)
        if not _is_live(record):
            return _result(operation, OUTCOME_SUPERSEDED, run)
        if _run_is_open(record, run):
            return _result(operation, OUTCOME_NO_CHANGE, run)
        rows = _read_table_rows(ctx)
        swap_time = _now()
        send = False
        for table in _table_folders(ctx, rows):
            folder = catalogLayout.run_folder(table, run)
            has_objects = bool(compaction.list_versions(ctx.s3, ctx.bucket, ctx.root + folder))
            row = rows.get(table)
            row_location = (row or {}).get("location")
            if row_location == folder:
                continue  # a TABLE# row names it: never deleted
            glue_location = _glue_location(ctx, table)
            if not has_objects and glue_location != ctx.uri(folder):
                continue  # nothing there and nothing pointing at it
            if glue_location == ctx.uri(folder):
                named = _owned_location(row, table)
                if row is None:  # a first build: Glue goes first, then the objects
                    if table == FILE_INDEX_TABLE:
                        glueRegistration.delete_partition(ctx.glue, ctx.glue_db, ctx.db_key, ctx.asset_key)
                    else:
                        glueRegistration.delete_table(ctx.glue, ctx.glue_db, ctx.glue_name(table))
                elif named is None:
                    continue  # a row without a usable Location: nothing to point back at, nothing deleted
                else:
                    _point_glue(ctx, table, ctx.uri(named), None if table == FILE_INDEX_TABLE
                                else _glue_version(ctx, table))
                    entries, _ = _entries(row, table)
                    changed = True
                    if has_objects:  # the grace applies: deleteSuperseded deletes it
                        if not any(e.get("location") == folder for e in entries):
                            _append_superseded(ctx, table, named, folder, swap_time)
                        send = True
                    continue
            elif any(e.get("location") == folder for e in _entries(row, table)[0]):
                continue  # listed as superseded: deleteSuperseded owns it, after the grace
            if has_objects:
                _delete_folder(ctx, ctx.root + folder)
            changed = True
        if send:
            _send_cleanup(ctx, swap_time)
    return _result(operation, OUTCOME_COMMITTED if changed else OUTCOME_NO_CHANGE, run)


# ---------------------------------------------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------------------------------------------

def _registration(ctx: _Ctx, asset_row: Dict[str, Any]) -> Optional[str]:
    """The bucket name when the asset's bucket registration is active, else ``None`` (a registration that is not
    active, or no registration row, ends the invocation with ``bucketNotConnected``)."""
    bucket_id = asset_row.get("bucketId")
    if not isinstance(bucket_id, str) or not bucket_id:
        return None
    items = ctx.buckets.query(KeyConditionExpression=Key("bucketId").eq(bucket_id)).get("Items") or []
    if not items or not catalogLayout.registration_is_active(items[0]):
        return None
    name = items[0].get("bucketName")
    return name if isinstance(name, str) and name else None


_OPERATION_FUNCTIONS = {OPERATION_REMOVE_FILES: _remove_files, OPERATION_DELETE_SUPERSEDED: _delete_superseded,
                        OPERATION_DELETE_RUN_FOLDER: _delete_run_folder,
                        OPERATION_RESTORE_FILE_INDEX: _restore_file_index}


def lambda_handler(event: Any, context: Any) -> Dict[str, str]:
    payload = _validate(event)
    ctx = _Ctx(payload, context)
    operation = payload["operation"]
    asset_row = ctx.assets.get_item(Key={"databaseId": ctx.db, "assetId": ctx.asset},
                                    ConsistentRead=True).get("Item")
    if not asset_row:
        return _result(operation, OUTCOME_SUPERSEDED)
    ctx.root = catalogLayout.asset_root(asset_row)
    bucket = _registration(ctx, asset_row)
    if bucket is None:
        return _result(operation, SKIP_BUCKET_NOT_CONNECTED)
    ctx.bucket = bucket
    result = _OPERATION_FUNCTIONS[operation](ctx)
    # ``generationSeen`` is the generation the caller read; it is advisory (the work is level-triggered from the
    # rows and the guard uses the generation read under the lease), so it is logged, never compared.
    logger.info("Prune finished", operation=operation, outcome=result["outcome"],
                generationSeen=payload.get("generationSeen"))
    return result
