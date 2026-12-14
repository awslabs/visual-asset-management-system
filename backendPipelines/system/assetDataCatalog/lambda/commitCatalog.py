#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""CommitTask (spec 7.5 and 7.6): the run's one commit of an asset's catalog.

The step takes the asset's commit lease first and does nothing before it (a held lease raises ``CommitLeaseHeld`` at
once, which the state machine retries; on the last retry, ``RetryCount`` 12, the run ends with
``DataCatalogCommitConflict``). Then, in this order:

1. read the run's item results and drop the items whose pinned version is no longer the key's latest;
2. ``catalogCommit.prepare_commit`` builds the S3 side (rebuilt folders, appended parts, the ``file_index`` part);
3. Glue steps 1 and 2 register the tables and swap the ``file_index`` partition;
4. the commit intent is written to the auxiliary bucket, then ONE guarded ``UpdateItem`` on the ``ASSET`` record
   commits the run (generation, schema, ``openRuns`` entry by ``executionId``, pending markers);
5. the deregistered tables are deleted, the ``FILE#``, ``TABLE#``, ``CLAIM#`` and ``FAILED#`` rows are written, the
   delayed ``deleteSuperseded`` message is sent and the write list is written.

Crash atomicity: before step 3 nothing a reader sees has changed except parts appended into a current Location (the
run is then in ``appendPendingRunIds``, and the sweep finds it). Between steps 3 and 4 Glue points at complete new
folders (readers see the new data; the rows still describe the old run, so a later run re-extracts what it needs).
After step 4 the commit is applied: a retried step finds ``lastCatalogExecutionId`` equal to its execution and
finishes step 5 from the intent, never calling ``prepare_commit`` again (a second pass over a table whose row
already names the run folder would purge its carried-over parts).

A failed guard re-reads and repeats, up to ``GUARD_ATTEMPTS`` times. A deregistered asset ends the run
``superseded`` after deleting what this run registered. Exhaustion, and an error after the run's first append or
Location change, restore the Locations and rebuild appended tables without the run's parts (``guardedCommit``)
before the run is recorded as failed. The step's own errors are recorded with one of the thirteen codes; the
causes name the failed step and echo no key, value or table name.
"""

import hashlib
import json
import os
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import catalogClaims
import catalogClients
import catalogCommit
import catalogFailures
import catalogInference
import catalogLayout
import catalogPlan
import catalogState
import commitLease
import dataCatalogKeys
import delayedCleanup
import executionLogKeys
import fileIndex
import glueRegistration
import guardedCommit
import itemValidation
import manifestHelper
import mapResults
from catalogConstants import (ERROR_CATALOG_COMMIT_CONFLICT, ERROR_CATALOG_COMMIT_FAILED,
                              ERROR_GLUE_CATALOG_ACCESS_DENIED, ERROR_SCHEMA_INCOMPATIBLE, ITEM_STATUS_FAILED,
                              ITEM_STATUS_OK, ITEM_STATUS_SKIPPED, REASON_FILE_TOO_LARGE_FOR_EXTRACTOR,
                              REASON_FILE_TOO_LARGE_FOR_LAMBDA, REASON_IN_PLACE_NOT_EXCLUSIVE,
                              REASON_SCHEMA_INCOMPATIBLE, REASON_SKIPPED_CLAIMED, STATE_DEREGISTERED,
                              STATE_DEREGISTERING, STATE_ENABLED)
from catalogOutcome import recorded_failure
from catalogWrites import WriteRecord, catalog_stamp
from customLogging.logger import safeLogger

logger = safeLogger(service="CommitCatalog")

AUXILIARY_BUCKET_NAME = os.environ["ASSET_AUXILIARY_BUCKET_NAME"]
STATE_TABLE_NAME = os.environ["DATASET_CATALOG_STATE_STORAGE_TABLE_NAME"]
GLUE_DATABASE_NAME = os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]
ASSET_SYNC_QUEUE_URL = os.environ["ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL"]
MAX_QUERY_RUNTIME_SECONDS = int(os.environ["DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS"])
# Conditional CopyObject (If-None-Match) is confirmed in the aws partition only (UA-09); elsewhere every touched table
# is rebuilt.
CONDITIONAL_COPY_SUPPORTED = os.environ.get("DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED", "false") == "true"

s3 = catalogClients.client("s3")
glue = catalogClients.client("glue")
sqs = catalogClients.client("sqs")
state_table = catalogClients.table(STATE_TABLE_NAME)

COMMIT_FOLDER = "catalog-commit/"
# Every object a catalog run keeps in the auxiliary bucket is under this prefix (review L3).
CATALOG_RUN_PREFIX = "pipelines/system-asset-data-catalog/"
WRITES_NAME = "writes.json"
SKIPPED_NAME = "skipped.json"
INTENT_NAME = "intent.json"
SKIPPED_CAP = 1000
OUTCOME_COMMITTED, OUTCOME_SUPERSEDED, OUTCOME_NO_CHANGE = "committed", "superseded", "noChange"

CAUSE_CONFLICT = "Another change to this asset's catalog kept this run from committing. The next check retries it."
CAUSE_GLUE_DENIED = "Data Catalog cannot use this account's AWS Glue Data Catalog. Contact your administrator."
CAUSE_SCHEMA_INCOMPATIBLE = "The asset's data does not match its catalog schema."
CAUSE_FOREIGN = "An object this run did not write is in one of its catalog folders."
CAUSE_FILE_INDEX = "The asset's file index is too large to rewrite (reason fileIndexTooLarge)."
CAUSE_STEP = "The commit failed at the {step} step."


class AuxiliaryPrefixInvalid(Exception):
    """The run's auxiliary prefix is not under the deployment's auxiliary bucket."""


class _LeaseExhausted(Exception):
    pass


def _now_iso(epoch: Optional[int] = None) -> str:
    moment = datetime.fromtimestamp(epoch, timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _aux_location(aux_run_prefix: str) -> Tuple[str, str]:
    bucket, key = manifestHelper.parse_s3_uri(aux_run_prefix)
    if not bucket or bucket != AUXILIARY_BUCKET_NAME or not key.startswith(CATALOG_RUN_PREFIX):
        raise AuxiliaryPrefixInvalid("the run's auxiliary prefix is not under the auxiliary bucket")
    return bucket, key if key.endswith("/") else key + "/"


def _put_json(bucket: str, key: str, value: Any) -> None:
    s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(value, separators=(",", ":"), default=str).encode("utf-8"),
                  ContentType="application/json")


def _get_json(bucket: str, key: str, default: Any = None) -> Any:
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception as error:  # a missing object is the only expected case
        code = getattr(error, "response", {}).get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404"):
            return default
        raise


def _aux_key(uri: str) -> str:
    """The key of a run object named by ``uri``, which must be under the auxiliary bucket's catalog run prefix."""
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if bucket != AUXILIARY_BUCKET_NAME or not key.startswith(CATALOG_RUN_PREFIX):
        raise AuxiliaryPrefixInvalid("a run object is not under the auxiliary bucket's catalog run prefix")
    return key


def _read_planning_document(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    uri = (state.get("schema") or {}).get("documentS3Key") or ""
    if not uri:
        return None
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if bucket != AUXILIARY_BUCKET_NAME or not key.startswith(CATALOG_RUN_PREFIX):
        raise AuxiliaryPrefixInvalid("the planning document is not under the auxiliary bucket")
    return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())


def _read_hint_refresh(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    uri = state.get("hintRefreshS3Key") or ""
    if not uri:
        return []
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if bucket != AUXILIARY_BUCKET_NAME or not key.startswith(CATALOG_RUN_PREFIX):
        raise AuxiliaryPrefixInvalid("the hint refresh is not under the auxiliary bucket")
    value = _get_json(bucket, key, {})
    return [entry for entry in value.values() if isinstance(entry, dict) and entry.get("recordKey")] \
        if isinstance(value, dict) else []


# ---------------------------------------------------------------------------------------------------------------
# Items and counts
# ---------------------------------------------------------------------------------------------------------------

def _mode(item: Dict[str, Any]) -> Optional[str]:
    return item.get("mode")


def item_counts(state: Dict[str, Any], items: List[Dict[str, Any]], superseded: int) -> Dict[str, int]:
    """The ``files`` counts of the report and the extra counts the run keeps (``counts`` of the resolve step plus
    this commit's)."""
    base = state.get("counts") or {}
    counts = dict(base)
    counts.setdefault("considered", len(items))
    counts.setdefault("skippedAlreadyCatalogued", 0)
    ok = [item for item in items if item.get("status") == ITEM_STATUS_OK]
    skipped = [item for item in items if item.get("status") == ITEM_STATUS_SKIPPED]
    counts.update(
        extracted=sum(1 for i in ok if _mode(i) == catalogPlan.MODE_EXTRACT),
        reused=sum(1 for i in ok if _mode(i) == catalogPlan.MODE_REUSE),
        checked=sum(1 for i in ok if _mode(i) == catalogPlan.MODE_IN_PLACE_CHECK),
        indexOnly=sum(1 for i in ok if _mode(i) == catalogPlan.MODE_INDEX_ONLY),
        skippedClaimed=sum(1 for i in skipped if i.get("reason") == REASON_SKIPPED_CLAIMED),
        skippedTooLarge=sum(1 for i in skipped if i.get("reason") in (REASON_FILE_TOO_LARGE_FOR_LAMBDA,
                                                                       REASON_FILE_TOO_LARGE_FOR_EXTRACTOR)),
        skippedSuperseded=superseded,
        failed=sum(1 for i in items if i.get("status") == ITEM_STATUS_FAILED))
    return counts


def item_skips(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every skipped and every failed item as ``{relativeFileKey, versionId, reason}`` (the report's ``skipped``)."""
    return [{"relativeFileKey": item.get("relativeFileKey"), "versionId": item.get("versionId"),
             "reason": item.get("reason") or "unknown"}
            for item in items if item.get("status") in (ITEM_STATUS_SKIPPED, ITEM_STATUS_FAILED)]


def _writes_without(write_list: List[WriteRecord], folders: List[str]) -> List[WriteRecord]:
    return [w for w in write_list if not any(w["key"].startswith(folder) for folder in folders)]


# ---------------------------------------------------------------------------------------------------------------
# The commit
# ---------------------------------------------------------------------------------------------------------------

class _Commit:
    def __init__(self, state: Dict[str, Any], retry_count: int):
        self.state = state
        self.retry_count = retry_count
        self.run = state["run"]
        self.database_id, self.asset_id = state["databaseId"], state["assetId"]
        self.bucket, self.root = self.run["bucketName"], self.run["assetRoot"]
        self.execution_id = self.run["executionId"]
        self.run_id = self.run["runId"]
        self.asset_key = dataCatalogKeys.asset_key(self.database_id, self.asset_id)
        self.db_key = dataCatalogKeys.db_key(self.database_id)
        self.aux_bucket, self.aux_prefix = _aux_location(state["auxRunPrefix"])
        self.commit_key = self.aux_prefix + COMMIT_FOLDER
        self.aux_uri = f"s3://{self.aux_bucket}/{self.commit_key}"
        self.conditional_copy = CONDITIONAL_COPY_SUPPORTED
        self.run_for_plan = dict(self.run, databaseId=self.database_id, assetId=self.asset_id,
                                 changeUserId=state.get("changeUserId"))
        self.restore_run = dict(self.run_for_plan, assetKey=self.asset_key, dbKey=self.db_key)
        self.swapped: Set[str] = set()
        self.file_index_swapped = False
        self.plan: Optional[catalogCommit.CommitPlan] = None
        self.table_rows: Dict[str, Dict[str, Any]] = {}
        self.file_rows: Dict[str, List[Dict[str, Any]]] = {}
        # inPlace and catalog tables this attempt registered, with their committed TABLE# row (None: new).
        self.in_place_registered: Dict[str, Optional[Dict[str, Any]]] = {}
        self.registered_names: Set[str] = set()
        self.swap_time = int(time.time())
        self.location_prefix = f"s3://{self.bucket}/{self.root}"

    # -- exits ------------------------------------------------------------------------------------------------
    def _commit_block(self, outcome: str, generation_before: int, generation_after: Optional[int], tables: List[Dict],
                      counts: Dict[str, int], writes: List[WriteRecord], skipped: List[Dict[str, Any]],
                      extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        _put_json(self.aux_bucket, self.commit_key + WRITES_NAME, writes)
        _put_json(self.aux_bucket, self.commit_key + SKIPPED_NAME,
                  {"skipped": skipped[:SKIPPED_CAP], "skippedTotal": len(skipped)})
        block: Dict[str, Any] = {"outcome": outcome, "generationBefore": generation_before,
                                 "writesS3Key": self.aux_uri + WRITES_NAME,
                                 "skippedS3Key": self.aux_uri + SKIPPED_NAME,
                                 "tables": [{k: entry.get(k) for k in ("table", "source", "action", "rows", "reason")}
                                            for entry in tables],
                                 "counts": counts,
                                 "carryOverCopies": sum(1 for w in writes if w.get("unchangedCopy"))}
        if generation_after is not None:
            block["generationAfter"] = generation_after
        block.update(extra or {})
        return block

    def _failure(self, error: str, cause: str, generation_before: int = 0, counts: Optional[Dict] = None,
                 skipped: Optional[List[Dict]] = None) -> Dict[str, Any]:
        """The run ends with a recorded failure: its claims are released, the lease is released by the caller, and the
        write list holds no object of a run folder that was never registered (the sweep deletes those)."""
        self._release_run()
        block = self._commit_block("failed", generation_before, None, [], counts or dict(self.state.get("counts") or {}),
                                   [], skipped or [])
        return dict(self.state, outcome=recorded_failure(error, cause), commit=block)

    def _release_run(self) -> None:
        """Release the run's claims at once (carry-forward hard requirement 3). The ``openRuns`` entry stays: the
        reconcile sweep reads it to delete this run's unregistered run folders (``deleteRunFolder``, §6.9) and then
        removes it; removing it here would orphan those folders."""
        try:
            catalogClaims.release_run_claims(state_table, self.database_id, self.asset_id, self.execution_id)
        except Exception as error:  # the claims expire, and the sweep releases a terminal run's claims
            logger.warning("Releasing the run's claims failed", errorType=type(error).__name__)
        _stamp_ended(self.database_id, self.asset_id, self.execution_id)

    def _compensate(self, plan: Optional[catalogCommit.CommitPlan], record: Optional[Dict[str, Any]]) -> bool:
        """The §7.6 step 4 restore. ``True`` when it completed; a failure leaves the run's id in
        ``appendPendingRunIds`` for the sweep (B34)."""
        if plan is None:
            return True
        try:
            guardedCommit.restore_after_conflict(
                glue, s3, state_table, plan, record or {}, self.restore_run, database_name=GLUE_DATABASE_NAME,
                table_rows=self.table_rows, new_prune_key=f"prune-{uuid.uuid4()}",
                file_index_swapped=self.file_index_swapped, swapped_tables=self.swapped)
            self._restore_in_place()
            self._send_cleanup()
            return True
        except Exception as error:
            logger.error("The compensation failed; the run stays in appendPendingRunIds",
                         errorType=type(error).__name__)
            return False

    def _restore_in_place(self) -> None:
        """Put back the inPlace and catalog tables this attempt registered (live smoke F1): a table that had no
        committed row is deleted, one that had a row gets its committed ``glueTableInput`` again."""
        for name, committed in sorted(self.in_place_registered.items()):
            glue_name = glueRegistration.glue_table_name(self.asset_key, name)
            stored = (committed or {}).get("glueTableInput")
            if committed is None:
                glueRegistration.delete_table(glue, GLUE_DATABASE_NAME, glue_name)
            elif stored:
                itemValidation.check_table_input(stored, self.asset_key, name, self.location_prefix)
                glueRegistration.register_table(glue, GLUE_DATABASE_NAME, stored, exists=True)
        self.in_place_registered = {}

    def _send_cleanup(self) -> None:
        delayedCleanup.send_delete_superseded(sqs, ASSET_SYNC_QUEUE_URL, self.database_id, self.asset_id,
                                              self.swap_time, MAX_QUERY_RUNTIME_SECONDS)

    # -- the run -----------------------------------------------------------------------------------------------
    def execute(self) -> Dict[str, Any]:
        state = self.state
        record = catalogState.get_asset_record(state_table, self.database_id, self.asset_id)
        generation_at_start = int(self.run.get("generationAtStart", 0))
        if guardedCommit.already_committed(record, self.execution_id):
            intent = _get_json(self.aux_bucket, self.commit_key + INTENT_NAME)
            if intent is not None:
                return self._finish_applied(intent, record)
        if record is None or record.get("state") in (STATE_DEREGISTERING, STATE_DEREGISTERED):
            return self._superseded(0, dict(state.get("counts") or {}), [])

        document = _read_planning_document(state)
        items = self._read_items()
        kept, superseded = guardedCommit.drop_superseded_items(s3, self.bucket, self.root, items)
        counts = item_counts(state, items, len(superseded))
        skips = item_skips(kept)
        hint_refresh = itemValidation.validate_hint_refresh(_read_hint_refresh(state))
        tables_to_deregister = list((state.get("schema") or {}).get("tablesToDeregister") or [])

        for attempt in range(guardedCommit.GUARD_ATTEMPTS):
            record = catalogState.get_asset_record(state_table, self.database_id, self.asset_id)
            if record is None or record.get("state") in (STATE_DEREGISTERING, STATE_DEREGISTERED):
                return self._superseded(generation_at_start, counts, skips)
            if attempt > 0 and guardedCommit.already_committed(record, self.execution_id):
                intent = _get_json(self.aux_bucket, self.commit_key + INTENT_NAME)
                if intent is not None:
                    return self._finish_applied(intent, record)
            index = guardedCommit.open_run_index(record, self.execution_id)
            if index is None:
                break  # the sweep pruned this run's entry: the commit cannot claim the asset
            file_rows, self.table_rows = guardedCommit.read_state_rows(state_table, self.database_id, self.asset_id,
                                                                      catalogFailures.FAILED_MARKERS_MAX)
            self.file_rows = file_rows
            repeat = attempt > 0 or self.retry_count > 0 or self.run_id in (record.get("appendPendingRunIds") or ())
            result = self._attempt(attempt, record, index, document, kept, file_rows, counts, skips, hint_refresh,
                                   tables_to_deregister, repeat, generation_at_start)
            if result is not None:
                return result
        # Exhausted (or this run's entry is gone): restore, then fail with the conflict code. A guard this execution
        # applied in an attempt that then answered an error is finished, never undone.
        record = catalogState.get_asset_record(state_table, self.database_id, self.asset_id)
        if guardedCommit.already_committed(record, self.execution_id):
            intent = _get_json(self.aux_bucket, self.commit_key + INTENT_NAME)
            if intent is not None:
                return self._finish_applied(intent, record)
        restored = self._compensate(self.plan, record)
        guardedCommit.set_coverage_check_due(state_table, self.database_id, self.asset_id)
        logger.warning("The guarded commit was refused", restored=restored)
        return self._failure(ERROR_CATALOG_COMMIT_CONFLICT, CAUSE_CONFLICT, counts=counts, skipped=skips)

    def _read_items(self) -> List[Dict[str, Any]]:
        if not self.state.get("itemCount"):
            return []
        prefix = self.state["mapResultKeyPrefix"]
        if not prefix.startswith(self.aux_prefix):
            raise AuxiliaryPrefixInvalid("the map results are not under the run's auxiliary prefix")
        results = mapResults.read_map_results(s3, self.aux_bucket, prefix)
        plan_items = _get_json(self.aux_bucket, _aux_key(self.state.get("planS3Key") or ""), [])
        schema_hash = (self.state.get("schema") or {}).get("schemaHash") or ""
        items, rejected = itemValidation.validate_results(results, plan_items if isinstance(plan_items, list) else [],
                                                          {"databaseId": self.database_id, "assetId": self.asset_id,
                                                           "assetRoot": self.root, "runKey": self.run["runKey"],
                                                           "schemaHash": schema_hash})
        if rejected:
            logger.warning("Map results that break the result rules were recorded as failed", rejected=rejected)
        return items

    def _superseded(self, generation_before: int, counts: Dict[str, int], skips: List[Dict]) -> Dict[str, Any]:
        """The asset was deregistered while the run worked: what this run registered is deleted (idempotent) and the
        run ends ``superseded``, never as a failure. ``catalog/schema.json`` is outside the write list."""
        try:
            glueRegistration.delete_asset_registration(glue, GLUE_DATABASE_NAME, self.db_key, self.asset_key,
                                                       sorted(self.registered_names))
        except Exception as error:
            logger.error("Deleting what a superseded run registered failed", errorType=type(error).__name__)
            raise
        self._release_run()
        block = self._commit_block(OUTCOME_SUPERSEDED, generation_before, None, [], counts, [], skips)
        return dict(self.state, commit=block)

    # -- one attempt ----------------------------------------------------------------------------------------
    def _attempt(self, attempt: int, record: Dict[str, Any], index: int, document: Optional[Dict[str, Any]],
                 kept: List[Dict[str, Any]], file_rows: Dict[str, List[Dict[str, Any]]], counts: Dict[str, int],
                 skips: List[Dict], hint_refresh: List[Dict[str, Any]], tables_to_deregister: List[Dict[str, str]],
                 repeat: bool, generation_at_start: int) -> Optional[Dict[str, Any]]:
        state = self.state
        schema = state.get("schema") or {}
        generation = int(record.get("generation", 0))
        decls = {table["name"]: table for table in (document or {}).get("tables") or []}
        no_change = self._no_change(kept, tables_to_deregister, schema, record, hint_refresh)
        plan: Optional[catalogCommit.CommitPlan] = None
        if not no_change:
            try:
                plan = catalogCommit.prepare_commit(
                    {"s3": s3, "state": state_table}, self.run_for_plan, schema, kept, record, file_rows,
                    self.table_rows, repeat=repeat, conditional_copy_supported=self.conditional_copy)
            except catalogCommit.ForeignObjectInRunFolder as error:
                self.plan = getattr(error, "partial_plan", None)
                self._compensate(self.plan, record)
                return self._failure(ERROR_CATALOG_COMMIT_CONFLICT, CAUSE_FOREIGN, generation, counts, skips)
            except fileIndex.FileIndexTooLarge as error:
                self.plan = getattr(error, "partial_plan", None)
                self._compensate(self.plan, record)
                return self._failure(ERROR_CATALOG_COMMIT_FAILED, CAUSE_FILE_INDEX, generation, counts, skips)
            except Exception as error:
                self.plan = getattr(error, "partial_plan", None)
                if self.plan is not None and self.plan.first_append_done:
                    self._compensate(self.plan, record)
                    logger.error("Preparing the commit failed", errorType=type(error).__name__)
                    return self._failure(ERROR_CATALOG_COMMIT_FAILED, CAUSE_STEP.format(step="prepare"), generation,
                                         counts, skips)
                raise
            self.plan = plan
        self.swap_time = int(time.time())

        # Glue steps 1 and 2.
        entries: List[Dict[str, Any]] = []
        table_updates: Dict[str, Dict[str, Any]] = {}
        failed_tables: Set[str] = set()
        try:
            if plan is not None:
                self._register(plan, decls, tables_to_deregister, kept, entries, table_updates, failed_tables)
                if failed_tables:
                    # The index must not name a table Glue refused (review H2): rewrite it before the swap.
                    catalogCommit.rewrite_file_index({"s3": s3, "state": state_table}, self.run_for_plan, plan,
                                                     failed_tables)
                self._swap_index(plan)
        except glueRegistration.GuardFailed as error:
            logger.warning("A Glue table version was stale; the guard repeats", **glueRegistration.error_fields(error))
            return None
        except glueRegistration.GlueCatalogAccessDenied as error:
            # The error code and operation make a denied call diagnosable (live smoke D2), with no table name.
            logger.error("A Glue call was denied", **glueRegistration.error_fields(error))
            if not self.swapped and not (plan and plan.first_append_done):
                return self._failure(ERROR_GLUE_CATALOG_ACCESS_DENIED, CAUSE_GLUE_DENIED, generation, counts, skips)
            return self._step_failed("register", plan, record, generation, counts, skips)
        except Exception as error:
            logger.error("The Glue registration failed", **glueRegistration.error_fields(error))
            return self._step_failed("register", plan, record, generation, counts, skips)

        writes = list(plan.write_list) if plan else []
        if failed_tables:
            folders = [self.root + catalogLayout.run_folder(name, self.run["runKey"]) for name in failed_tables]
            writes = _writes_without(writes, folders)
        rows, tables, failure = self._build_rows(plan, kept, file_rows, hint_refresh, table_updates, entries,
                                                 tables_to_deregister, writes, counts)
        reason = guardedCommit.registration_failure_reason(tables)
        updates, remove, conditions = self._asset_update(record, index, schema, counts, reason, plan, no_change)
        updates["lastCatalogGeneration"] = generation + (0 if no_change else 1)
        intent = {"outcome": OUTCOME_NO_CHANGE if no_change else OUTCOME_COMMITTED, "generationBefore": generation,
                  "tables": tables, "counts": counts, "writes": writes, "skipped": skips, "rows": asdict(rows),
                  "swapTime": self.swap_time, "reason": reason,
                  "deleteTables": [t["table"] for t in tables if t["action"] == guardedCommit.ACTION_DEREGISTERED]}
        _put_json(self.aux_bucket, self.commit_key + INTENT_NAME, intent)
        try:
            applied = guardedCommit.commit_asset_record(state_table, self.database_id, self.asset_id, generation,
                                                        updates, remove, conditions, increment=not no_change)
        except Exception as error:
            # An error answer does not prove the write did not apply (a timeout after DynamoDB applied it): read the
            # record again, strongly consistent, and treat an applied guard as applied.
            logger.error("The guarded update answered an error", errorType=type(error).__name__)
            again = catalogState.get_asset_record(state_table, self.database_id, self.asset_id)
            if guardedCommit.already_committed(again, self.execution_id):
                return self._finish_applied(intent, again)
            return self._step_failed("commit", plan, record, generation, counts, skips)
        if not applied:
            return None
        return self._finish_applied(intent, dict(record, generation=generation + (0 if no_change else 1)))

    def _step_failed(self, step: str, plan: Optional[catalogCommit.CommitPlan], record: Dict[str, Any],
                     generation: int, counts: Dict[str, int], skips: List[Dict]) -> Dict[str, Any]:
        self._compensate(plan, record)
        return self._failure(ERROR_CATALOG_COMMIT_FAILED, CAUSE_STEP.format(step=step), generation, counts, skips)

    def _no_change(self, kept: List[Dict[str, Any]], deregister: List[Dict[str, str]], schema: Dict[str, Any],
                   record: Dict[str, Any], hint_refresh: List[Dict[str, Any]]) -> bool:
        """Nothing to register or record: the run changed no file, the schema and the tables are as committed and
        the asset has its ``file_index`` registered."""
        if kept or deregister or schema.get("columnChanges") or hint_refresh or schema.get("schemaWrite"):
            return False
        if schema.get("schemaHash") and schema.get("schemaHash") != record.get("schemaHash"):
            return False
        if schema.get("schemaVersionId") and schema.get("schemaVersionId") != record.get("schemaVersionId"):
            return False
        return catalogLayout.FILE_INDEX_TABLE in self.table_rows

    # -- Glue --------------------------------------------------------------------------------------------------
    def _register(self, plan: catalogCommit.CommitPlan, decls: Dict[str, Dict[str, Any]],
                  tables_to_deregister: List[Dict[str, str]], kept: List[Dict[str, Any]], entries: List[Dict],
                  table_updates: Dict[str, Dict[str, Any]], failed_tables: Set[str]) -> None:
        column_changes = (self.state.get("schema") or {}).get("columnChanges") or {}
        deregistered = {entry["table"] for entry in tables_to_deregister}
        by_table_rows = self._rows_by_table(kept)
        planned = {entry["table"] for entry in plan.tables}
        for entry in plan.tables:
            name, decl = entry["table"], decls.get(entry["table"])
            if decl is None or name in deregistered:
                continue
            committed = self.table_rows.get(name)
            glue_name = glueRegistration.glue_table_name(self.asset_key, name)
            relative = (entry["newLocation"] or "")[len(self.root):]
            row_count = by_table_rows.get(name, 0)
            if entry["path"] == "append" and column_changes.get(name) != "additive":
                table_updates[name] = {"location": relative, "input": (committed or {}).get("glueTableInput"),
                                       "partCount": int(entry.get("existingParts") or 0) + len(entry["writes"]),
                                       "columnsHash": (committed or {}).get("columnsHash") or
                                       _columns_hash(decl), "append": True, "rows": row_count}
                entries.append(self._entry(name, decl, guardedCommit.ACTION_UPDATED, row_count))
                continue
            try:
                table_input = self._table_input(glue_name, decl, relative)
                glueRegistration.register_table(glue, GLUE_DATABASE_NAME, table_input,
                                                exists=True if committed is not None else None)
            except (glueRegistration.GlueTableQuotaExceeded, glueRegistration.GlueTableRejected,
                    glueRegistration.GlueTableInputInvalid) as refused:
                logger.warning("Glue refused a table", **glueRegistration.error_fields(refused))
                failed_tables.add(name)
                entries.append(self._entry(name, decl, guardedCommit.ACTION_FAILED, 0, _refusal_reason(refused)))
                continue
            self.registered_names.add(name)
            if entry["path"] != "append":
                self.swapped.add(name)
            table_updates[name] = {"location": relative, "input": table_input, "append": entry["path"] == "append",
                                   "partCount": (int(entry.get("existingParts") or 0) + len(entry["writes"])
                                                 if entry["path"] == "append" else len(entry["writes"])),
                                   "columnsHash": _columns_hash(decl), "rows": row_count}
            entries.append(self._entry(name, decl, guardedCommit.ACTION_UPDATED, row_count))
        # inPlace and catalog tables hold no part of this run: they are registered when new or changed.
        for name, decl in decls.items():
            if name in planned or name in deregistered or decl.get("source") == "extract":
                continue
            checked = by_table_rows.get(f"check:{name}")
            if checked is not None and checked["failedAll"]:
                entries.append(self._entry(name, decl, guardedCommit.ACTION_DEREGISTERED, 0,
                                           REASON_SCHEMA_INCOMPATIBLE))
                continue
            if decl.get("format") == "parquet" and ((checked is not None and checked["anyFailed"])
                                                    or self._has_failed_file(decl, kept)):
                # A file of an inPlace Parquet folder that does not read fails every query of the table (live
                # smoke D4): the table is not registered over that folder until the file is fixed or removed.
                entries.append(self._entry(name, decl, guardedCommit.ACTION_DEREGISTERED, 0,
                                           guardedCommit.REASON_IN_PLACE_FILE_UNREADABLE))
                continue
            committed = self.table_rows.get(name)
            relative = decl["location"]
            hash_now = _columns_hash(decl)
            if (committed and committed.get("glueTableInput") and committed.get("columnsHash") == hash_now
                    and committed.get("location") == relative):
                if checked is not None:
                    entries.append(self._entry(name, decl, guardedCommit.ACTION_UPDATED, 0))
                continue
            try:
                table_input = self._table_input(glueRegistration.glue_table_name(self.asset_key, name), decl,
                                                relative)
                glueRegistration.register_table(glue, GLUE_DATABASE_NAME, table_input,
                                                exists=True if committed is not None else None)
            except (glueRegistration.GlueTableQuotaExceeded, glueRegistration.GlueTableRejected,
                    glueRegistration.GlueTableInputInvalid) as refused:
                logger.warning("Glue refused a table", **glueRegistration.error_fields(refused))
                failed_tables.add(name)
                entries.append(self._entry(name, decl, guardedCommit.ACTION_FAILED, 0, _refusal_reason(refused)))
                continue
            self.registered_names.add(name)
            self.swapped.add(name)
            self.in_place_registered[name] = committed
            table_updates[name] = {"location": relative, "input": table_input, "append": False, "partCount": 0,
                                   "columnsHash": hash_now, "rows": 0}
            entries.append(self._entry(name, decl, guardedCommit.ACTION_UPDATED, 0))
        for item in tables_to_deregister:
            decl = decls.get(item["table"]) or {"source": (self.table_rows.get(item["table"]) or {}).get("source",
                                                                                                        "inPlace")}
            entries.append(self._entry(item["table"], decl, guardedCommit.ACTION_DEREGISTERED, 0, item["reason"]))

    def _table_input(self, glue_name: str, decl: Dict[str, Any], relative: str) -> Dict[str, Any]:
        """The ``TableInput`` built by the commit from the validated planning document (never from a result), with
        its Location and SerDe values checked (review L4)."""
        table_input = glueRegistration.build_table_input(
            glue_name, decl, catalogLayout.location_uri(self.bucket, self.root, relative))
        glueRegistration.check_serde_parameters(table_input)
        itemValidation.check_table_input(table_input, self.asset_key, glue_name[len(f"a_{self.asset_key}_"):],
                                         self.location_prefix)
        return table_input

    @staticmethod
    def _entry(name: str, decl: Dict[str, Any], action: str, rows: int, reason: Optional[str] = None) -> Dict:
        return {"table": name, "source": decl.get("source"), "action": action, "rows": rows, "reason": reason}

    def _has_failed_file(self, decl: Dict[str, Any], kept: List[Dict[str, Any]]) -> bool:
        """Whether a failed-file marker names a file of this inPlace table that no newer catalogued version replaced:
        a marker whose key has an ``ok`` item in this run, or a current ``FILE#`` row at another version, is a file
        that was fixed."""
        document = {"tables": [decl]}
        fixed = {item["relativeFileKey"] for item in kept if item.get("status") == ITEM_STATUS_OK}
        for key, rows in (self.file_rows or {}).items():
            markers = [r for r in rows if str(r.get("recordKey", "")).startswith("FAILED#")]
            if not markers or key in fixed:
                continue
            current = {r.get("versionId") for r in rows if str(r.get("recordKey", "")).startswith("FILE#")
                       and r.get("state", "current") == "current"}
            if current and all(m.get("versionId") not in current for m in markers):
                continue
            try:
                if catalogInference.match_table(document, key) is not None:
                    return True
            except Exception:  # a key that does not match is not this table's
                continue
        return False

    def _rows_by_table(self, kept: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Rows this run wrote per extract table, and per inPlace table whether every checked file failed
        ``schemaIncompatible`` (``check:<table>``)."""
        rows: Dict[str, Any] = {}
        checks: Dict[str, List[Dict[str, Any]]] = {}
        for item in kept:
            for entry in item.get("tables") or []:
                rows[entry["table"]] = rows.get(entry["table"], 0) + int(entry.get("rows") or 0)
            if _mode(item) == catalogPlan.MODE_IN_PLACE_CHECK:
                for name in item.get("tableNames") or []:
                    checks.setdefault(name, []).append(item)
        for name, group in checks.items():
            rows[f"check:{name}"] = {"failedAll": all(i.get("status") == ITEM_STATUS_FAILED
                                                       and i.get("reason") == REASON_SCHEMA_INCOMPATIBLE
                                                       for i in group),
                                     "anyFailed": any(i.get("status") != ITEM_STATUS_OK for i in group)}
        return rows

    def _swap_index(self, plan: catalogCommit.CommitPlan) -> None:
        index_relative = plan.file_index["location"][len(self.root):]
        glueRegistration.swap_file_index_partition(
            glue, GLUE_DATABASE_NAME, self.db_key, self.asset_key,
            catalogLayout.location_uri(self.bucket, self.root, index_relative),
            exists=catalogLayout.FILE_INDEX_TABLE in self.table_rows)
        self.file_index_swapped = True

    # -- rows --------------------------------------------------------------------------------------------------
    def _build_rows(self, plan: Optional[catalogCommit.CommitPlan], kept: List[Dict[str, Any]],
                    file_rows: Dict[str, List[Dict[str, Any]]], hint_refresh: List[Dict[str, Any]],
                    table_updates: Dict[str, Dict[str, Any]], entries: List[Dict[str, Any]],
                    tables_to_deregister: List[Dict[str, str]], writes: List[WriteRecord], counts: Dict[str, int]):
        completed_iso = _now_iso(self.swap_time)
        rows = guardedCommit.CommittedRows(run_id=self.run_id, execution_id=self.execution_id)
        written_versions: Dict[str, str] = {}
        refused = {e["table"] for e in entries if e["action"] == guardedCommit.ACTION_FAILED}
        for item in kept:
            file_row = item.get("fileRow")
            if not file_row or catalogFailures.needs_marker(item) or item.get("status") == ITEM_STATUS_FAILED:
                continue
            key, version = item["relativeFileKey"], item["versionId"]
            written_versions[key] = version
            if refused & set(file_row.get("tableNames") or []):
                # A table of this file was not registered (review H2): no current row, so a later run plans the
                # file again; the older version's row is still removed below (its parts were replaced).
                continue
            rows.file_rows.append(dict(file_row, state="current", executionId=self.execution_id,
                                       stateChangedAt=completed_iso))
        for key, version in written_versions.items():
            for row in file_rows.get(key, []):
                record_key = str(row.get("recordKey", ""))
                if record_key.startswith("FILE#") and row.get("versionId") != version:
                    if row.get("state", "current") == "current":
                        rows.superseded_file_keys.append(record_key)
                elif record_key.startswith("FAILED#"):
                    # The marker of this version, or of an older one this run replaced: the file is catalogued now.
                    rows.failed_delete_keys.append(record_key)
        for refresh in hint_refresh:
            rows.hint_refresh.append(refresh)
        if plan is not None:
            rows.failed_rows = list(plan.failed_rows)
            for name, update in table_updates.items():
                committed = self.table_rows.get(name) or {}
                decl_source = next((e["source"] for e in entries if e["table"] == name), "extract")
                superseded = [dict(x) for x in committed.get("supersededLocations") or []]
                previous = committed.get("location")
                if previous and previous != update["location"] and not update.get("append"):
                    if not any(x.get("location") == previous for x in superseded):
                        superseded.append({"location": previous, "supersededAt": self.swap_time})
                row = {"recordKey": f"TABLE#{name}", "glueTableName": glueRegistration.glue_table_name(
                    self.asset_key, name), "source": decl_source, "location": update["location"],
                    "columnsHash": update["columnsHash"], "partCount": update["partCount"]}
                if update.get("input"):
                    row["glueTableInput"] = update["input"]
                if superseded:
                    row["supersededLocations"] = superseded
                rows.table_rows.append(row)
            index_committed = self.table_rows.get(catalogLayout.FILE_INDEX_TABLE) or {}
            index_relative = plan.file_index["location"][len(self.root):]
            index_superseded = [dict(x) for x in index_committed.get("supersededLocations") or []]
            previous_index = index_committed.get("location")
            if previous_index and previous_index != index_relative \
                    and not any(x.get("location") == previous_index for x in index_superseded):
                index_superseded.append({"location": previous_index, "supersededAt": self.swap_time})
            index_row = {"recordKey": f"TABLE#{catalogLayout.FILE_INDEX_TABLE}",
                         "glueTableName": catalogLayout.FILE_INDEX_TABLE, "source": "extract",
                         "location": index_relative, "columnsHash": _file_index_columns_hash(),
                         "partCount": 1}
            if index_superseded:
                index_row["supersededLocations"] = index_superseded
            rows.table_rows.append(index_row)
        deregistered = [e["table"] for e in entries if e["action"] == guardedCommit.ACTION_DEREGISTERED]
        rows.deregistered_tables = deregistered
        if (self.state.get("relativeFileKey") or "/") != "/":
            digest = hashlib.sha1(self.state["relativeFileKey"].encode("utf-8")).hexdigest()  # nosec B324 - a key
            rows.reprocess_record_keys.append("REPROCESS#" + digest)
        return rows, entries, None

    def _asset_update(self, record: Dict[str, Any], index: int, schema: Dict[str, Any], counts: Dict[str, int],
                      reason: Optional[str], plan: Optional[catalogCommit.CommitPlan], no_change: bool
                      ) -> Tuple[Dict[str, Any], List[str], Dict[str, Any]]:
        now_iso = _now_iso(self.swap_time)
        updates: Dict[str, Any] = {"state": STATE_ENABLED, "lastCatalogExecutionId": self.execution_id,
                                   "lastCatalogCompletedAt": now_iso, "dateModified": now_iso}
        remove: List[str] = [f"openRuns[{index}]"]
        conditions: Dict[str, Any] = {f"openRuns[{index}].executionId": self.execution_id}
        if not no_change or schema.get("schemaHash"):
            for attribute, value in (("schemaHash", schema.get("schemaHash")), ("schemaSource", schema.get("schemaSource")),
                                     ("schemaVersionId", schema.get("schemaVersionId"))):
                if value:
                    updates[attribute] = value
        if not no_change:
            if reason:
                updates["failureReason"] = reason
            elif "failureReason" in record:
                remove.append("failureReason")
            overflow = dict(plan.failed_overflow) if plan else {}
            if overflow:
                updates["failedFilesUncounted"] = overflow
            elif "failedFilesUncounted" in record:
                remove.append("failedFilesUncounted")
        if counts.get("skippedClaimed", 0) > 0 or counts.get("leftForLaterRun", 0) > 0:
            updates["coverageCheckDue"] = True
        if record.get("pendingWholeAssetRunId") == self.run_id:
            remove += ["pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt"]
            conditions["pendingWholeAssetRunId"] = self.run_id
        if record.get("pendingReprocessRunId") == self.run_id:
            remove += ["pendingReprocessRunId", "pendingReprocessSince"]
            conditions["pendingReprocessRunId"] = self.run_id
        return updates, remove, conditions

    # -- after the guard -----------------------------------------------------------------------------------
    def _finish_applied(self, intent: Dict[str, Any], record: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Steps after the guard, from the intent: delete the deregistered tables, write the rows, send the delayed
        message, write the write list and return the state. Every step is idempotent, so a retried commit that
        finds its guard applied calls this and nothing earlier."""
        self.swap_time = int(intent.get("swapTime") or self.swap_time)
        # The intent is replayed only after its rows are checked to be this asset's and this run's (review H1).
        itemValidation.validate_committed_rows(intent["rows"], self.asset_key, self.location_prefix, self.run_id,
                                               self.execution_id)
        for table in intent.get("deleteTables") or []:
            glueRegistration.delete_table(glue, GLUE_DATABASE_NAME, glueRegistration.glue_table_name(self.asset_key,
                                                                                                   table))
        rows = guardedCommit.CommittedRows(**intent["rows"])
        # Review M2: rows are written only while the registration is the one this guard committed, and removed
        # again when a deregistration started while they were written (a deregistration that takes the lease, Task
        # 30b, cannot interleave at all).
        current = catalogState.get_asset_record(state_table, self.database_id, self.asset_id)
        if not guardedCommit.registration_holds(current, self.execution_id):
            logger.warning("The registration changed after the guard; the rows are not written")
            return self._superseded(int(intent["generationBefore"]), intent["counts"], intent["skipped"])
        guardedCommit.write_committed_rows(state_table, self.database_id, self.asset_id, rows)
        current = catalogState.get_asset_record(state_table, self.database_id, self.asset_id)
        if not guardedCommit.registration_holds(current, self.execution_id):
            guardedCommit.delete_committed_rows(state_table, self.database_id, self.asset_id, rows)
            logger.warning("The registration changed while the rows were written; they were removed")
            return self._superseded(int(intent["generationBefore"]), intent["counts"], intent["skipped"])
        if intent["outcome"] == OUTCOME_COMMITTED:
            self._send_cleanup()
        outcome = intent["outcome"]
        generation_before = int(intent["generationBefore"])
        generation_after = int((record or {}).get("generation", generation_before + 1))
        block = self._commit_block(outcome, generation_before, generation_after, intent["tables"], intent["counts"],
                                   intent["writes"], intent["skipped"])
        result = dict(self.state, commit=block)
        if intent.get("reason") == ERROR_SCHEMA_INCOMPATIBLE:
            result["outcome"] = recorded_failure(ERROR_SCHEMA_INCOMPATIBLE, CAUSE_SCHEMA_INCOMPATIBLE)
        return result


def _refusal_reason(error: Exception) -> str:
    if isinstance(error, glueRegistration.GlueTableQuotaExceeded):
        return guardedCommit.REASON_QUOTA
    return guardedCommit.REASON_TABLE_REJECTED


def _columns_hash(decl: Dict[str, Any]) -> str:
    return catalogPlan.columns_hash({"columns": decl.get("columns") or []})


def _file_index_columns_hash() -> str:
    return catalogPlan.columns_hash({"columns": [{"name": name, "type": kind}
                                                 for name, kind in fileIndex.FILE_INDEX_COLUMNS]})


# ---------------------------------------------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------------------------------------------

def _stamp_ended(database_id: str, asset_id: str, execution_id: str) -> None:
    """Stamp ``endedAt`` on the run's ``openRuns`` entry (a recorded exit that keeps the entry for the sweep)."""
    try:
        catalogState.stamp_open_run_ended(state_table, database_id, asset_id, execution_id)
    except Exception as error:  # the claim TTL ends the entry instead
        logger.warning("Stamping the run's end failed", errorType=type(error).__name__)


def _lease_exhausted(state: Dict[str, Any]) -> Dict[str, Any]:
    """The last retry (``RetryCount`` 12) found the lease still held: the run ends with ``DataCatalogCommitConflict``
    and writes nothing to S3. The coverage diff relaunches what this run did not commit; the run's claims are
    released, and its ``openRuns`` entry stays for the sweep, which deletes its run folders."""
    run = state["run"]
    database_id, asset_id = state["databaseId"], state["assetId"]
    guardedCommit.set_coverage_check_due(state_table, database_id, asset_id)
    try:
        catalogClaims.release_run_claims(state_table, database_id, asset_id, run["executionId"])
    except Exception as error:
        logger.warning("Releasing the run's claims failed", errorType=type(error).__name__)
    _stamp_ended(database_id, asset_id, run["executionId"])
    return dict(state, outcome=recorded_failure(ERROR_CATALOG_COMMIT_CONFLICT, CAUSE_CONFLICT))


def lambda_handler(event, context=None):
    state = event["state"]
    retry_count = int(event["retryCount"])
    executionLogKeys.bind_execution_ids(logger, state)
    logger.info("Commit", assetId=state.get("assetId", ""), databaseId=state.get("databaseId", ""),
                retryCount=retry_count)
    run = state["run"]
    database_id, asset_id, owner = state["databaseId"], state["assetId"], run["executionId"]
    # Nothing runs before the lease: a held lease raises at once (the machine's time budget counts its waits).
    try:
        commitLease.acquire_commit_lease(state_table, database_id, asset_id, owner, int(time.time()))
    except commitLease.CommitLeaseHeld:
        if retry_count >= commitLease.COMMIT_LEASE_MAX_RETRY_COUNT:
            return _lease_exhausted(state)
        raise
    except catalogState.AssetRecordMissing:
        # The asset was deregistered and its records deleted: nothing to commit, nothing to undo.
        run_commit = _Commit(state, retry_count)
        return run_commit._superseded(0, dict(state.get("counts") or {}), [])  # noqa: SLF001
    try:
        return _Commit(state, retry_count).execute()
    finally:
        commitLease.release_commit_lease(state_table, database_id, asset_id, owner)
