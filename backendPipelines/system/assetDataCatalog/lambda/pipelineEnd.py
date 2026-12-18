#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""PipelineEnd - Asset Data Catalog catalog. Reports the parent workflow's task token.

A caught error (``state["error"]`` with ``Error`` and ``Cause``) is a failure of the run. A failure the machine
recorded in ``state["outcome"]`` (a gate refusal such as a folder conflict) is a success of the task: the run
ended normally and wrote its reason to the catalog state and the report, so the workflow does not retry it.
"""

import json

from botocore.exceptions import ClientError

import catalogClients
import executionLogKeys
from customLogging.logger import safeLogger

logger = safeLogger(service="PipelineEnd-AssetDataCatalog")

sfn = catalogClients.client("stepfunctions")

GENERIC_CAUSE = "See AWS cloudwatch logs for error cause."
# A token the workflow already ended (a timeout, an earlier report) raises one of these; the outcome is recorded
# either way, so reporting it twice is not worth failing this state for.
TOKEN_GONE_CODES = ("TaskDoesNotExist", "InvalidToken", "TaskTimedOut")


def _report(call, **kwargs):
    try:
        call(**kwargs)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in TOKEN_GONE_CODES:
            logger.warning("The task token is no longer open; nothing to report")
            return
        raise


def lambda_handler(state, context):
    executionLogKeys.bind_execution_ids(logger, state)
    # Identifiers only: the state carries externalSfnTaskToken, so it is never rendered whole.
    outcome = state.get("outcome") if isinstance(state.get("outcome"), dict) else {}
    logger.info("Event Input", jobName=state.get("jobName", ""), assetId=state.get("assetId", ""),
                workflowExecutionId=state.get("workflowExecutionId", ""),
                outcomeStatus=outcome.get("status", ""), hasError="error" in state, stateKeys=sorted(state))
    token = state.get("externalSfnTaskToken", "") or ""
    error = state.get("error")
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
