#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""WriteReportTask: write the run's report and its outputs manifest to the run's results path, and
for a recorded failure the ``execution.status.json`` that marks the execution FAILED with the catalog code.

* A committed (or superseded, or no-change) run writes the report and the manifest, and no status file: the
  ``failureReason`` the commit set (``DataCatalogTableRegistrationFailed`` for a failed table) stays.
* A recorded failure also writes the status file and records its code as the asset's ``failureReason`` (only when
  the catalog-state record exists; none is created).
* A recorded skip (a disconnected bucket) writes a ``noChange`` report with one entry and an empty manifest, no
  status file and no state write: the run succeeds with nothing done.

The manifest is validated before it is written: a manifest that does not parse would fail the run in core. The step
reaches no asset bucket and writes only under the run's results path; every object it reads is under the
deployment's auxiliary bucket ``pipelines/`` prefix. Logs carry ids and counts only.
"""

import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import catalogClients
import catalogOutcome
import catalogReport
import catalogState
import executionLogKeys
import executionStatus
import manifestHelper
import outputsManifest
from catalogConstants import ERROR_CATALOG_FOLDER_CONFLICT
from customLogging.logger import safeLogger

logger = safeLogger(service="WriteReport")

AUXILIARY_BUCKET_NAME = os.environ["ASSET_AUXILIARY_BUCKET_NAME"]
STATE_TABLE_NAME = os.environ["ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME"]
USE_FARGATE_EXTRACTOR = os.environ.get("DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR") == "true"
READ_BYTES_LIMIT = 64 * 1024 * 1024
CATALOG_RUN_PREFIX = "pipelines/system-asset-data-catalog/"

s3 = catalogClients.client("s3")
state_table = catalogClients.table(STATE_TABLE_NAME)


class RunObjectInvalid(Exception):
    """An object the step reads or writes is not where a catalog run keeps it."""


def _aux_key(uri: str) -> str:
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if bucket != AUXILIARY_BUCKET_NAME or not key.startswith(CATALOG_RUN_PREFIX):
        raise RunObjectInvalid("a run object is not under the auxiliary bucket's catalog run prefix")
    return key


def _read_aux_json(uri: Optional[str], default: Any) -> Any:
    if not uri:
        return default
    key = _aux_key(uri)
    try:
        body = s3.get_object(Bucket=AUXILIARY_BUCKET_NAME, Key=key, Range=f"bytes=0-{READ_BYTES_LIMIT}")["Body"].read()
    except Exception as error:
        if getattr(error, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return default
        raise
    if len(body) > READ_BYTES_LIMIT:
        raise RunObjectInvalid("a run object is larger than its bound")
    return json.loads(body)


def _results_location(state: Dict[str, Any]) -> Tuple[str, str]:
    bucket, key = manifestHelper.parse_s3_uri(state.get("outputS3AssetResultsPath") or "")
    if not bucket or not key or "pipelines/" not in key:
        raise RunObjectInvalid("the run has no results path")
    return bucket, key if key.endswith("/") else key + "/"


def _entries(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get("skipped")
    return [entry for entry in value or [] if isinstance(entry, dict)]


def lambda_handler(state, context=None):
    executionLogKeys.bind_execution_ids(logger, state)
    results_bucket, results_key = _results_location(state)
    skip = catalogOutcome.is_recorded_skip(state)
    failure = catalogOutcome.is_recorded_failure(state)
    commit = state.get("commit") or {}
    counts = state.get("counts") or {}
    if int(counts.get("emptySegment") or 0) > 0:
        logger.info("Paths with an empty folder name were left out", emptySegment=int(counts["emptySegment"]))

    write_list = [] if skip else _read_aux_json(commit.get("writesS3Key"), [])
    schema_write = None if skip else (state.get("schema") or {}).get("schemaWrite")
    item_skips = [] if skip else _entries(_read_aux_json(commit.get("skippedS3Key"), []))
    listing_skips = [] if skip else _entries(_read_aux_json(state.get("listingSkipsS3Key"), []))
    later = [] if skip else _entries(_read_aux_json(state.get("laterRunS3Key"), {}))
    report = catalogReport.build_report(state, write_list, schema_write, int(time.time() * 1000),
                                        use_fargate_extractor=USE_FARGATE_EXTRACTOR, listing_skips=listing_skips,
                                        item_skips=item_skips, plan_skips=later)
    asset_root = (state.get("run") or {}).get("assetRoot") or state.get("assetRootS3Key") or ""
    if skip or not asset_root:
        manifest, omitted = {"schemaVersion": 1, "directWritesOmitted": 0, "directWrites": []}, 0
    else:
        manifest, omitted = outputsManifest.build_outputs_manifest(schema_write, write_list, asset_root)
    outputsManifest.validate_outputs_manifest(manifest)

    s3.put_object(Bucket=results_bucket, Key=results_key + catalogReport.REPORT_FILENAME,
                  Body=catalogReport.serialise_report(report), ContentType="application/json")
    s3.put_object(Bucket=results_bucket, Key=results_key + outputsManifest.OUTPUTS_MANIFEST_FILENAME,
                  Body=outputsManifest.serialise(manifest), ContentType="application/json")
    if failure:
        outcome = state["outcome"]
        status = executionStatus.failed_status(outcome.get("error"), outcome.get("cause") or "")
        s3.put_object(Bucket=results_bucket, Key=results_key + executionStatus.STATUS_FILENAME,
                      Body=json.dumps(status, separators=(",", ":")).encode("utf-8"), ContentType="application/json")
        catalogState.set_failure_reason(
            state_table, state["databaseId"], state["assetId"], status["error"],
            detail=status.get("cause") if status["error"] == ERROR_CATALOG_FOLDER_CONFLICT else None)
    logger.info("Report written", outcome=report["outcome"], writes=len(report["writes"]),
                skipped=len(report["skipped"]), manifestOmitted=omitted)
    return dict(state, report={"outcome": report["outcome"],
                               "reportS3Key": f"s3://{results_bucket}/{results_key}{catalogReport.REPORT_FILENAME}"})
