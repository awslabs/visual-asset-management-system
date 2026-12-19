#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The commit's S3 half: ``prepare_commit`` decides rebuild or append per touched table,
carries kept parts over, purges what the run did not write, compacts per source file, rebuilds ``file_index`` and
appends. It never calls Glue and writes no catalog-state row except ``appendPendingRunIds``; the commit step takes the
commit lease first, passes the step 1 re-reads (``record``, ``file_rows``, ``table_rows``), registers the tables and
makes the guarded commit, and writes the run's write list under its auxiliary prefix.

Inputs:

* ``clients``: ``{"s3": client, "state": catalog-state table}``.
* ``run``: the gate's run (``assetRoot``, ``bucketName``, ``runKey``, ``runId``, ``executionId``) plus ``databaseId``,
  ``assetId`` and ``changeUserId`` for the stamp.
* ``schema``: ``state.schema`` (``columnChanges``, ``tablesToDeregister``).
* ``items``: the ``ItemResult`` list (``mapResults.read_map_results``).
* ``record``: the ``ASSET`` record. ``file_rows``: ``{relativeFileKey: [FILE# rows]}``. ``table_rows``:
  ``{table: TABLE# row}`` with ``location`` (asset-relative folder), ``source`` and ``partCount``.
* ``removed_keys``: files the run found removed (none for a run that only adds; the coverage diff and prune pass
  them).
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from boto3.dynamodb.conditions import Key

import appendTables
import catalogFailures
import catalogLayout
import catalogState
import compaction
import dataCatalogKeys
import fileIndex
from catalogConstants import ITEM_STATUS_OK
from catalogWrites import WriteRecord, catalog_stamp

FILE_RECORD_PREFIX = "FILE#"
UNFIT_IN_PLACE_REASONS = ("inPlaceHeaderMismatch", "schemaIncompatible")
STATE_CURRENT = "current"
ROW_PAGES_LIMIT = 100000


@dataclass
class CommitPlan:
    tables: List[Dict[str, Any]] = field(default_factory=list)
    file_index: Dict[str, Any] = field(default_factory=dict)
    write_list: List[WriteRecord] = field(default_factory=list)
    appended_tables: List[str] = field(default_factory=list)
    first_append_done: bool = False
    # The failed-file markers the commit step writes (one PutItem each) beside the FILE# rows, and the items over the
    # per-asset marker cap by reason (the commit step adds them to the ASSET record's failedFilesUncounted).
    failed_rows: List[Dict[str, Any]] = field(default_factory=list)
    failed_overflow: Dict[str, int] = field(default_factory=dict)


class ForeignObjectInRunFolder(Exception):
    """An object this execution did not write is in one of its unregistered run folders. Nothing is deleted;
    the commit step records the run as ``DataCatalogCommitConflict``. ``keys`` names at most ten of them."""

    def __init__(self, keys: List[str]):
        super().__init__("objects this run did not write are in its run folder")
        self.keys = keys[:10]


def failed_markers(items: List[Dict[str, Any]], file_rows: Dict[str, List[Dict[str, Any]]], schema_hash: str,
                   now_iso: str, now: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """The ``FAILED#`` markers of the run's failed items and bound-reason skips (``catalogFailures``), and the
    overflow: the items over ``FAILED_MARKERS_MAX`` markers per asset, counted by reason (no marker is written for
    them; they are planned normally). An item updates its own marker: one more attempt, one more fresh-retry
    failure when it failed again on a fresh invocation, the reason, the kind, this image's extractor version, the
    deployment's limits and a new ``expiresAt``. A previous marker the plan would treat as stale
    (``catalogFailures.is_stale``: expired, other extractor code, other limits, or the version catalogued since) or
    that names another schema counts as absent: the counters start again from this failure, so an upgrade or a
    limit change gives the file its full retries."""
    import time
    now = int(time.time()) if now is None else int(now)
    existing = {r.get("recordKey") for rows in file_rows.values() for r in rows
                if str(r.get("recordKey", "")).startswith("FAILED#")}
    rows: List[Dict[str, Any]] = []
    overflow: Dict[str, int] = {}
    version, fingerprint = catalogFailures.extractor_version(), catalogFailures.limits_fingerprint()
    for item in items:
        if not catalogFailures.needs_marker(item) or not item.get("relativeFileKey") or not item.get("versionId"):
            continue
        key, version_id = item["relativeFileKey"], item["versionId"]
        try:
            record_key = dataCatalogKeys.failed_record_key(key, version_id)
        except ValueError:
            continue
        previous = [r for r in file_rows.get(key, []) if r.get("recordKey") == record_key]
        if not previous and len(existing) + 1 > catalogFailures.FAILED_MARKERS_MAX:
            reason = str(item.get("reason") or "unknown")
            overflow[reason] = overflow.get(reason, 0) + 1
            continue
        existing.add(record_key)
        prior = previous[0] if previous else {}
        current_versions = [r.get("versionId") for r in file_rows.get(key, [])
                            if str(r.get("recordKey", "")).startswith(FILE_RECORD_PREFIX)
                            and r.get("state", STATE_CURRENT) == STATE_CURRENT]
        if prior and (prior.get("schemaHash") != schema_hash
                      or catalogFailures.is_stale(prior, now, version, fingerprint, current_versions)):
            prior = {}
        attempts = 1 + int(prior.get("failedAttempts") or 0)
        fresh_retry = int(prior.get("freshRetryFailures") or 0) + (1 if prior and item.get("freshInvocation")
                                                                    else 0)
        rows.append({"recordKey": record_key, "relativeFileKey": key, "versionId": version_id, "state": "failed",
                     "failureReason": item.get("reason"),
                     "failureKind": catalogFailures.failure_kind(item.get("reason")),
                     "failedAttempts": attempts, "freshRetryFailures": fresh_retry, "schemaHash": schema_hash,
                     "contentIdentity": (item.get("fileRow") or {}).get("contentIdentity"),
                     "extractorVersion": version, "limitsFingerprint": fingerprint, "failedAt": now_iso,
                     "expiresAt": now + catalogFailures.FAILED_MARKER_TTL_SECONDS})
    return rows, overflow


def _purge(s3: Any, bucket: str, folder: str, writes: List[WriteRecord], execution_id: str, root: str) -> None:
    result = compaction.purge_unwritten_versions(s3, bucket, folder, writes, execution_id, root=root)
    if result.foreign:
        raise ForeignObjectInRunFolder(result.foreign)


def current_source_keys(state_table: Any, database_id: str, asset_id: str) -> Set[str]:
    """The source keys with a ``current`` ``FILE#`` row, read with ``ConsistentRead``. A row's key is
    ``FILE#{sha1(path)}#{version}``, so its source key (the first 12 hex) is what ``begins_with(recordKey, "FILE#" +
    sourceKey)`` matches; ``REPROCESS#`` and ``CLAIM#`` records are outside the prefix."""
    keys: Set[str] = set()
    arguments: Dict[str, Any] = {
        "KeyConditionExpression": Key(catalogState.PARTITION_ATTRIBUTE).eq(
            catalogState.partition_key(database_id, asset_id)) & Key(catalogState.SORT_ATTRIBUTE).begins_with(
            FILE_RECORD_PREFIX),
        "ConsistentRead": True}
    for _ in range(ROW_PAGES_LIMIT):
        page = state_table.query(**arguments)
        for row in page.get("Items") or []:
            if row.get("state", STATE_CURRENT) == STATE_CURRENT:
                keys.add(row[catalogState.SORT_ATTRIBUTE][len(FILE_RECORD_PREFIX):len(FILE_RECORD_PREFIX) + 12])
        if not page.get("LastEvaluatedKey"):
            return keys
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    raise RuntimeError("the partition holds more file rows than the read bound")


def _replaced_keys(items: List[Dict[str, Any]], file_rows: Dict[str, List[Dict[str, Any]]]) -> Set[str]:
    """Files this run writes that already have a current row (another version, or the same one re-extracted)."""
    replaced = set()
    for item in items:
        if any(row.get("state", STATE_CURRENT) == STATE_CURRENT for row in file_rows.get(item["relativeFileKey"], [])):
            replaced.add(item["relativeFileKey"])
    return replaced


def unfit_in_place_keys(items: List[Dict[str, Any]], file_rows: Dict[str, List[Dict[str, Any]]]) -> Dict[str, str]:
    """``{relativeFileKey: versionId}`` of ``inPlace`` files this run checked and found unreadable in their live version
    (a header, key set or schema the table no longer reads: ``inPlaceHeaderMismatch``, ``schemaIncompatible``) that
    still have a ``current`` ``FILE#`` row at another version. An ``inPlace`` table reads the live
    object, so the older version's row no longer describes anything the table holds; the failed version gets a
    ``FAILED#`` marker, not a row. An extract table keeps the older version's parts until a run replaces them, so
    only ``inPlaceCheck`` items count."""
    unfit: Dict[str, str] = {}
    for item in items:
        if (item.get("status") != "failed" or item.get("mode") != "inPlaceCheck"
                or item.get("reason") not in UNFIT_IN_PLACE_REASONS):
            continue
        key, version = item["relativeFileKey"], item.get("versionId")
        if any(row.get("state", STATE_CURRENT) == STATE_CURRENT and str(row.get("recordKey", "")).startswith(
                FILE_RECORD_PREFIX) and row.get("versionId") != version for row in file_rows.get(key, [])):
            unfit[key] = version
    return unfit


def _count_parts(s3: Any, bucket: str, folder: Optional[str]) -> int:
    if not folder:
        return 0
    return sum(1 for v in compaction.list_versions(s3, bucket, folder)
               if v.get("IsLatest") and not v["IsDeleteMarker"] and compaction.part_source_key(v["Key"]))


def prepare_commit(clients: Dict[str, Any], run: Dict[str, Any], schema: Dict[str, Any],
                   items: List[Dict[str, Any]], record: Dict[str, Any], file_rows: Dict[str, List[Dict[str, Any]]],
                   table_rows: Dict[str, Dict[str, Any]], repeat: bool = False,
                   conditional_copy_supported: bool = False, removed_keys: Iterable[str] = (),
                   max_workers: int = compaction.COPY_CONCURRENCY) -> CommitPlan:
    """Prepare the commit (see the module text). An error raised part-way carries what the run had already done
    as ``partial_plan``: the appends already copied into a current Location are what the caller compensates."""
    plan = CommitPlan()
    try:
        return _prepare_commit(plan, clients, run, schema, items, record, file_rows, table_rows, repeat,
                               conditional_copy_supported, removed_keys, max_workers)
    except Exception as error:
        error.partial_plan = plan
        raise


def _prepare_commit(plan: CommitPlan, clients: Dict[str, Any], run: Dict[str, Any], schema: Dict[str, Any],
                    items: List[Dict[str, Any]], record: Dict[str, Any],
                    file_rows: Dict[str, List[Dict[str, Any]]], table_rows: Dict[str, Dict[str, Any]], repeat: bool,
                    conditional_copy_supported: bool, removed_keys: Iterable[str], max_workers: int) -> CommitPlan:
    s3, state = clients["s3"], clients["state"]
    bucket, root, run_key = run["bucketName"], run["assetRoot"], run["runKey"]
    database_id = run.get("databaseId") or record.get("databaseId")
    asset_id = run.get("assetId") or record.get("assetId")
    execution_id = run["executionId"]
    stamp = catalog_stamp(database_id, asset_id, run.get("changeUserId"), execution_id)
    deregistered = {entry["table"] for entry in schema.get("tablesToDeregister") or []}
    column_changes = schema.get("columnChanges") or {}
    removed = set(removed_keys)

    ok_items = [item for item in items if item.get("status") == ITEM_STATUS_OK]
    replaced_files = _replaced_keys(ok_items, file_rows)
    # Parts each table received from this run, and the source keys they came from.
    parts_by_table: Dict[str, List[WriteRecord]] = {}
    sources_by_table: Dict[str, Set[str]] = {}
    replaced_by_table: Dict[str, int] = {}
    for item in ok_items:
        source_key = dataCatalogKeys.source_key(item["relativeFileKey"])
        for entry in item.get("tables") or []:
            name = entry["table"]
            if name in deregistered:
                continue
            parts_by_table.setdefault(name, []).extend(entry.get("parts") or [])
            sources_by_table.setdefault(name, set()).add(source_key)
            if item["relativeFileKey"] in replaced_files:
                replaced_by_table[name] = replaced_by_table.get(name, 0) + 1
    removed_sources = {dataCatalogKeys.source_key(key) for key in removed}
    touched = sorted((set(parts_by_table) | set(column_changes)) - deregistered - {catalogLayout.FILE_INDEX_TABLE})

    current_keys: Optional[Set[str]] = None
    for name in touched:
        table_row = table_rows.get(name)
        if name not in parts_by_table and table_row is None:
            continue  # a column change on a table this run never built
        previous = (root + table_row["location"]) if table_row and table_row.get("location") else None
        run_folder = root + catalogLayout.run_folder(name, run_key)
        staged = parts_by_table.get(name, [])
        existing = _count_parts(s3, bucket, previous) if previous else 0
        removed_here = len(removed_sources & _sources_in(s3, bucket, previous)) if previous and removed else 0
        change = {"replaced": replaced_by_table.get(name, 0), "removed": removed_here,
                  "new": len(staged),
                  "existing": existing, "column_change": column_changes.get(name)}
        path = appendTables.decide_table_path(table_row, change, conditional_copy_supported)
        switched = False
        staged = compaction.compact_source_parts(s3, bucket, run_folder, staged, stamp, root=root)
        if path == appendTables.APPEND:
            if staged and not plan.first_append_done:
                appendTables.add_append_pending(state, database_id, asset_id, run["runId"])
                plan.first_append_done = True
            result = appendTables.append_table(s3, bucket, staged, previous, stamp, execution_id, repeat,
                                               conditional_copy_supported, max_workers=max_workers, root=root)
            if not result.switched_to_rebuild:
                plan.tables.append({"table": name, "path": appendTables.APPEND, "newLocation": previous,
                                    "previousLocation": previous, "writes": result.copied,
                                    "existingParts": existing})
                plan.appended_tables.append(name)
                plan.write_list.extend(result.copied)
                # Earlier versions a retried merge left in the staging folder go too (never registered).
                _purge(s3, bucket, run_folder, [], execution_id, root)
                continue
            path = appendTables.REBUILD
            switched = True
        # Rebuild: carry over parts with a current row this run neither writes, replaces nor removes (step 2),
        # then remove every version in the new folder the run did not write (step 3).
        if current_keys is None:
            current_keys = current_source_keys(state, database_id, asset_id)
        keep = current_keys - sources_by_table.get(name, set()) - removed_sources
        carried = compaction.rebuild_table(s3, bucket, previous, run_folder, keep, stamp, max_workers=max_workers,
                                          root=root)
        writes = staged + carried
        _purge(s3, bucket, run_folder, writes, execution_id, root)
        plan.tables.append({"table": name, "path": appendTables.REBUILD, "newLocation": run_folder,
                            "previousLocation": previous, "writes": writes, "switchedFromAppend": switched})
        plan.write_list.extend(writes)

    # Step 5: file_index, one part in this run's folder.
    index_row = table_rows.get(catalogLayout.FILE_INDEX_TABLE) or {}
    index_previous = (root + index_row["location"]) if index_row.get("location") else None
    index_folder = root + catalogLayout.run_folder(catalogLayout.FILE_INDEX_TABLE, run_key)
    new_rows = [item["fileIndexRow"] for item in items if item.get("fileIndexRow")]
    index_write, index_rows = fileIndex.merge_file_index_streaming(
        s3, bucket, index_previous if index_previous != index_folder else None, index_folder, removed,
        replaced_files | set(unfit_in_place_keys(items, file_rows)), new_rows, stamp, root=root)
    _purge(s3, bucket, index_folder, [index_write], execution_id, root)
    plan.file_index = {"location": index_folder, "previousLocation": index_previous, "write": index_write,
                       "rows": index_rows, "removed": sorted(removed),
                       "replaced": sorted(replaced_files | set(unfit_in_place_keys(items, file_rows))),
                       "newRows": new_rows}
    plan.failed_rows, plan.failed_overflow = failed_markers(items, file_rows, schema.get("schemaHash", ""),
                                                            _now_iso())
    plan.write_list.append(index_write)
    return plan


def rewrite_file_index(clients: Dict[str, Any], run: Dict[str, Any], plan: CommitPlan,
                       failed_tables: Iterable[str]) -> None:
    """Write the run's ``file_index`` part again without the tables Glue refused, so the index never
    names a table that is not registered. Called after the table registration and before the partition swap, so the
    run's index folder is still unregistered: the new version replaces the first one, which the purge deletes (this
    execution wrote it), and the write list names the new one."""
    failed = set(failed_tables)
    if not failed or not plan.file_index:
        return
    s3 = clients["s3"]
    bucket, execution_id = run["bucketName"], run["executionId"]
    stamp = catalog_stamp(run.get("databaseId"), run.get("assetId"), run.get("changeUserId"), execution_id)
    rows = []
    for row in plan.file_index.get("newRows") or []:
        row = dict(row)
        row["table_names"] = [name for name in row.get("table_names") or [] if name not in failed]
        rows.append(row)
    index = plan.file_index
    previous = index["previousLocation"] if index["previousLocation"] != index["location"] else None
    old_write = index["write"]
    write, count = fileIndex.merge_file_index_streaming(s3, bucket, previous, index["location"], index["removed"],
                                                        index["replaced"], rows, stamp,
                                                        root=run["assetRoot"])
    _purge(s3, bucket, index["location"], [write], execution_id, run["assetRoot"])
    plan.write_list = [w for w in plan.write_list if w is not old_write and w["key"] != old_write["key"]] + [write]
    index.update(write=write, rows=count, newRows=rows)


def _sources_in(s3: Any, bucket: str, folder: Optional[str]) -> Set[str]:
    if not folder:
        return set()
    return {compaction.part_source_key(v["Key"]) for v in compaction.list_versions(s3, bucket, folder)
            if v.get("IsLatest") and not v["IsDeleteMarker"] and compaction.part_source_key(v["Key"])}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
