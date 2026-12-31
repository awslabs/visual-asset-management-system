#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""PipelineEnd - Asset Data Catalog catalog. Reports the parent workflow's task token.

A caught error (``state["error"]`` with ``Error`` and ``Cause``) is a failure of the run. A failure the machine
recorded in ``state["outcome"]`` (a gate refusal such as a folder conflict) is a success of the task: the run
ended normally and wrote its reason to the catalog state and the report, so the workflow does not retry it.

A caught error also records the generic ``DataCatalogRunFailed`` code on the asset's record when it holds no
``failureReason``, so the status route shows ``failed`` instead of ``building``. Any failure exit, a recorded one included,
also removes the pending whole-asset markers that name this run.

Every end stamps ``endedAt`` on the run's ``openRuns`` entry when one is still there (a committed run's entry is
gone, so that is a no-op), so a failed run stops counting against the gate's cap while the entry stays for the
reconcile sweep. On a caught error the step also releases every extraction claim the run holds,
so a retry can take the files at once instead of after ``CLAIM_TTL_SECONDS``. A release that fails is logged and
the token is still reported: the claims then expire, or the reconcile sweep releases them. A run that ends
``TIMED_OUT`` or ``ABORTED`` never reaches this step; the sweep releases its claims.
"""

import json
import os
import re
from datetime import datetime, timezone

from botocore.exceptions import ClientError

import catalogClaims
import catalogClients
import catalogState
import executionLogKeys
from catalogConstants import ERROR_CATALOG_RUN_FAILED
from customLogging.logger import safeLogger

logger = safeLogger(service="PipelineEnd-AssetDataCatalog")

sfn = catalogClients.client("stepfunctions")
STATE_TABLE_NAME = os.environ.get("ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME", "")
state_table = catalogClients.table(STATE_TABLE_NAME) if STATE_TABLE_NAME else None

GENERIC_CAUSE = "See AWS cloudwatch logs for error cause."
# A token the workflow already ended (a timeout, an earlier report) raises one of these; the outcome is recorded
# either way, so reporting it twice is not worth failing this state for.
TOKEN_GONE_CODES = ("TaskDoesNotExist", "InvalidToken", "TaskTimedOut")

# A write the run made into the asset's bucket was denied: the bucket's applied policy does not hold the statements
# the catalog needs (for a bucket registered at run time, a policy applied before the add-on's statements were added).
# Matched on the error text Lambda reports for a ClientError; nothing of the text is stored.
_S3_WRITE_DENIED = re.compile(
    r"\((?:AccessDenied|AllAccessDisabled)\) when calling the "
    r"(?:PutObject|CopyObject|DeleteObject|DeleteObjects|CreateMultipartUpload|UploadPart|UploadPartCopy|"
    r"CompleteMultipartUpload) operation")
S3_WRITE_DENIED_DETAIL = (
    "A write of the catalog into the asset's bucket was denied by Amazon S3. If the bucket was registered at run "
    "time, its bucket policy is missing statements VAMS now generates for the registration: run the bucket "
    "validation for that registration (its bucketPolicy check reports the missing statements), apply the "
    "regenerated bucket policy, then reprocess the asset.")


def failure_detail(error) -> str:
    """The failure text stored with the generic code: a known cause gets an operator hint, any other cause none. The
    error's own text is only matched, never stored or logged."""
    cause = error.get("Cause") if isinstance(error, dict) else None
    if isinstance(cause, str) and _S3_WRITE_DENIED.search(cause[:20000]):
        return S3_WRITE_DENIED_DETAIL
    return ""


def _report(call, **kwargs):
    try:
        call(**kwargs)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in TOKEN_GONE_CODES:
            logger.warning("The task token is no longer open; nothing to report")
            return
        raise


def _release_claims(state) -> None:
    execution = state.get("workflowExecutionId") or (state.get("run") or {}).get("executionId")
    database_id, asset_id = state.get("databaseId"), state.get("assetId")
    if state_table is None or not execution or not database_id or not asset_id:
        logger.warning("The run's claims cannot be released here; they expire or the sweep releases them")
        return
    try:
        released = catalogClaims.release_run_claims(state_table, database_id, asset_id, execution)
        logger.info("Released the run's claims", released=released)
    except Exception as error:  # never keeps the token from being reported
        logger.warning("Releasing the run's claims failed", errorType=type(error).__name__)


def _stamp_ended(state) -> None:
    execution = state.get("workflowExecutionId") or (state.get("run") or {}).get("executionId")
    database_id, asset_id = state.get("databaseId"), state.get("assetId")
    if state_table is None or not execution or not database_id or not asset_id:
        return
    try:
        catalogState.stamp_open_run_ended(state_table, database_id, asset_id, execution)
    except Exception as error:  # never keeps the token from being reported; the TTL ends the entry instead
        logger.warning("Stamping the run's end failed", errorType=type(error).__name__)


def _record_failure(state) -> None:
    """A caught error no step recorded leaves the asset's record ``enabling`` with no ``failureReason``, so the status route says
    ``building`` for good. The generic code makes it ``failed``; a code a step already recorded stays, and the
    next successful commit clears it. The record is never created here."""
    database_id, asset_id = state.get("databaseId"), state.get("assetId")
    if state_table is None or not database_id or not asset_id:
        return
    try:
        catalogState.set_failure_reason(state_table, database_id, asset_id, ERROR_CATALOG_RUN_FAILED,
                                        keep_existing=True,
                                        failed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        detail=failure_detail(state.get("error")) or None)
    except Exception as error:  # never keeps the token from being reported; the sweep ends the run's entry instead
        logger.warning("Recording the run's failure failed", errorType=type(error).__name__)


def _run_id(state):
    run_id = (state.get("run") or {}).get("runId")
    context = state.get("systemExecutionContext")
    if not run_id and isinstance(context, dict):
        run_id = context.get("runId")
    return run_id


def _clear_pending_run(state) -> None:
    """A run that ended with a failure removes the pending whole-asset markers that name it, so the status route does not say
    ``building`` for a run that is over and the next enable event launches a run of its own. A marker of a newer run is
    left alone."""
    run_id = _run_id(state)
    if state_table is None or not run_id or not state.get("databaseId") or not state.get("assetId"):
        return
    try:
        catalogState.clear_pending_whole_asset_run(state_table, state["databaseId"], state["assetId"], run_id)
    except Exception as error:  # never keeps the token from being reported; the reconcile sweep clears it instead
        logger.warning("Clearing the pending run failed", errorType=type(error).__name__)


def _clear_reprocess(state) -> None:
    """A run that ended with a failure clears the reprocess marker the reprocess route set for its run id, so the next
    reprocess request starts a run instead of answering ``alreadyQueued`` for the marker window."""
    run_id = _run_id(state)
    if state_table is None or not run_id or not state.get("databaseId") or not state.get("assetId"):
        return
    try:
        catalogState.clear_reprocess_markers(state_table, state["databaseId"], state["assetId"], run_id,
                                             state.get("relativeFileKey"))
    except Exception as error:  # never keeps the token from being reported; the marker window ends it
        logger.warning("Clearing the reprocess marker failed", errorType=type(error).__name__)


def lambda_handler(state, context):
    executionLogKeys.bind_execution_ids(logger, state)
    # Identifiers only: the state carries externalSfnTaskToken, so it is never rendered whole.
    outcome = state.get("outcome") if isinstance(state.get("outcome"), dict) else {}
    logger.info("Event Input", jobName=state.get("jobName", ""), assetId=state.get("assetId", ""),
                workflowExecutionId=state.get("workflowExecutionId", ""),
                outcomeStatus=outcome.get("status", ""), hasError="error" in state, stateKeys=sorted(state))
    token = state.get("externalSfnTaskToken", "") or ""
    error = state.get("error")
    if error:
        _release_claims(state)
        _record_failure(state)
    if error or outcome.get("status") == "failed":
        _clear_reprocess(state)
        _clear_pending_run(state)
    _stamp_ended(state)
    if not token:
        logger.warning("The state carries no task token; nothing to report")
        return state
    if error:
        name = error.get("Error", "Unknown") if isinstance(error, dict) else "Unknown"
        logger.error(f"Pipeline Failure: {name}")
        _report(sfn.send_task_failure, taskToken=token, error="Pipeline Failure: " + str(name)[:200],
                cause=GENERIC_CAUSE)
    else:
        logger.info("Pipeline end", outcomeStatus=outcome.get("status", ""))
        _report(sfn.send_task_success, taskToken=token, output=json.dumps({"status": "Pipeline Success"}))
    return state
