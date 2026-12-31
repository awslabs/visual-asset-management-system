#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``data-catalog-catalog-report.json`` v1: the run's human-readable report, kept as a results file.

The counts (``files``, ``carryOverCopies``, ``writesOmitted``, ``outputsManifestOmitted``, ``durationMs``) come
before the ``skipped``, ``writes`` and ``deletes`` arrays, so they survive when process-output stores only the start
of a large results file. ``writes`` follows the outputs manifest's three-group order before its cap, keeps at most
``WRITES_CAP`` entries and counts the rest. ``skipped`` holds at most ``SKIPPED_CAP`` entries: the item skips and
failures first, then the listing skips (``emptySegment``, no ``versionId``) and the other plan skips. Table entries
carry logical names only: no Glue name and no bucket name reaches the report. Pure: no client.
"""

import json
from typing import Any, Dict, Iterable, List, Optional

import catalogOutcome
import dataCatalogKeys
import outputsManifest
from catalogConstants import DEFAULT_REASON, REASON_EXTRACT_TIMEOUT, TEMPLATE_LAUNCH_REASONS

REPORT_FILENAME = "data-catalog-catalog-report.json"
WRITES_CAP = 50000
SKIPPED_CAP = 1000
OUTCOMES = ("committed", "superseded", "failed", "noChange")
REPORT_KEYS = ("schemaVersion", "workflowExecutionId", "databaseId", "assetId", "reason", "input", "runKey",
               "generation", "outcome", "schema", "tables", "files", "carryOverCopies", "writesOmitted",
               "outputsManifestOmitted", "durationMs", "skipped", "writes", "deletes")
FILE_COUNT_KEYS = ("considered", "extracted", "reused", "checked", "indexOnly", "skippedAlreadyCatalogued",
                   "skippedClaimed", "skippedTooLarge", "skippedSuperseded", "skippedPreviouslyFailed", "failed")
TABLE_ENTRY_KEYS = ("table", "source", "action", "rows", "reason")
EXTRACT_TIMEOUT_ADVICE = ("The file was skipped because extraction timed out. Split the file or convert it to MCAP or "
                          "Parquet within the documented size bound, then upload it again.")
WHOLE_ASSET_KEY = "/"


def _reason(state: Dict[str, Any]) -> str:
    run_reason = (state.get("run") or {}).get("reason")
    if isinstance(run_reason, str) and run_reason in TEMPLATE_LAUNCH_REASONS:
        return run_reason
    context = state.get("systemExecutionContext")
    reason = context.get("reason") if isinstance(context, dict) else None
    return reason if isinstance(reason, str) and reason in TEMPLATE_LAUNCH_REASONS else DEFAULT_REASON


def _run_key(state: Dict[str, Any]) -> str:
    run_key = (state.get("run") or {}).get("runKey")
    if run_key:
        return run_key
    execution = state.get("workflowExecutionId") or ""
    return dataCatalogKeys.run_key(execution) if execution else ""


def _outcome(state: Dict[str, Any]) -> str:
    if catalogOutcome.is_recorded_skip(state):
        return "noChange"
    if catalogOutcome.is_recorded_failure(state):
        return "failed"
    outcome = (state.get("commit") or {}).get("outcome")
    return outcome if outcome in OUTCOMES else "failed"


def _skip_entry(entry: Dict[str, Any], use_fargate_extractor: bool) -> Dict[str, Any]:
    value: Dict[str, Any] = {"relativeFileKey": entry.get("relativeFileKey")}
    if entry.get("versionId"):
        value["versionId"] = entry["versionId"]
    value["reason"] = entry.get("reason") or "unknown"
    if value["reason"] == REASON_EXTRACT_TIMEOUT and not use_fargate_extractor:
        value["recommendation"] = EXTRACT_TIMEOUT_ADVICE
    return value


def _files(state: Dict[str, Any], skipped_only: bool) -> Dict[str, int]:
    counts = {} if skipped_only else dict(state.get("counts") or {})
    if not skipped_only:
        counts.update((state.get("commit") or {}).get("counts") or {})
    return {key: int(counts.get(key) or 0) for key in FILE_COUNT_KEYS}


def build_report(state: Dict[str, Any], write_list: Iterable[Dict[str, Any]], schema_write: Optional[Dict[str, Any]],
                 now_ms: int, use_fargate_extractor: bool = False, listing_skips: Iterable[Dict[str, Any]] = (),
                 item_skips: Iterable[Dict[str, Any]] = (), plan_skips: Iterable[Dict[str, Any]] = ()
                 ) -> Dict[str, Any]:
    """The report of the run ``state`` describes. ``write_list`` is the commit's write list (``WriteRecord``s),
    ``schema_write`` the schema step's ``.vams-catalog/schema.json`` write, ``item_skips`` the commit's skipped and failed
    items, ``listing_skips`` the empty-segment paths and ``plan_skips`` any other plan skip (left for a later run).
    A recorded skip (the gate found the registration inactive) is a ``noChange`` report with the one entry
    ``{"relativeFileKey": "/", "reason": <the skip>}``."""
    skip = catalogOutcome.is_recorded_skip(state)
    run = state.get("run") or {}
    commit = state.get("commit") or {}
    schema = state.get("schema") or {}
    asset_root = run.get("assetRoot") or state.get("assetRootS3Key") or ""
    write_list = [] if skip else list(write_list)
    schema_write = None if skip else schema_write
    entries = outputsManifest.ordered_entries(schema_write, write_list, asset_root) if asset_root else []
    writes = [{"key": e["relativeFileKey"][1:], "versionId": e["versionId"], "bytes": e["bytes"]}
              for e in entries[:WRITES_CAP]]
    generation: Dict[str, int] = {}
    if "generationBefore" in commit:
        generation["before"] = int(commit["generationBefore"])
    elif "generationAtStart" in run:
        generation["before"] = int(run["generationAtStart"])
    if commit.get("outcome") == "committed" and "generationAfter" in commit and not skip:
        generation["after"] = int(commit["generationAfter"])
    if skip:
        skipped: List[Dict[str, Any]] = [{"relativeFileKey": WHOLE_ASSET_KEY,
                                          "reason": state["outcome"].get("reason")}]
    else:
        skipped = []
        for source in (item_skips, listing_skips, plan_skips):
            for entry in source:
                if len(skipped) >= SKIPPED_CAP:
                    break
                if isinstance(entry, dict) and entry.get("relativeFileKey") is not None:
                    skipped.append(_skip_entry(entry, use_fargate_extractor))
    started = state.get("startedAt") or run.get("startedAt")
    duration = max(0, int(now_ms) - int(started) * 1000) if isinstance(started, (int, float)) else 0
    report = {
        "schemaVersion": 1,
        "workflowExecutionId": state.get("workflowExecutionId") or run.get("executionId") or "",
        "databaseId": state.get("databaseId"),
        "assetId": state.get("assetId"),
        "reason": _reason(state),
        "input": {"relativeFileKey": state.get("relativeFileKey") or WHOLE_ASSET_KEY,
                  "versionId": state.get("inputVersionId") or ""},
        "runKey": _run_key(state),
        "generation": generation,
        "outcome": _outcome(state),
        "schema": {} if skip else {"schemaHash": schema.get("schemaHash") or "",
                                   "schemaSource": schema.get("schemaSource") or "",
                                   "written": bool(schema_write), "versionId": schema.get("schemaVersionId") or ""},
        "tables": [] if skip else [{key: entry.get(key) for key in TABLE_ENTRY_KEYS}
                                   for entry in commit.get("tables") or []],
        "files": _files(state, skip),
        "carryOverCopies": sum(1 for e in entries if e.get("unchangedCopy")),
        "writesOmitted": max(0, len(entries) - WRITES_CAP),
        "outputsManifestOmitted": max(0, len(entries) - outputsManifest.MAX_DIRECT_WRITES),
        "durationMs": duration,
        "skipped": skipped,
        "writes": writes,
        "deletes": [],
    }
    return report


def serialise_report(report: Dict[str, Any]) -> bytes:
    """The report as UTF-8 JSON, keys in ``REPORT_KEYS`` order (the counts before the arrays)."""
    ordered = {key: report[key] for key in REPORT_KEYS}
    return json.dumps(ordered, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
