#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
from customLogging.logger import safeLogger
from botocore.config import Config
from botocore.exceptions import ClientError

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="EndPipeline-PointCloudLabeling")

sfn = boto3.client(
    'stepfunctions',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)

# SendTaskFailure answers these when the token was already reported on or has timed out.
TOKEN_ALREADY_CLOSED_CODES = ("TaskDoesNotExist", "TaskTimedOut", "InvalidToken")

# SendTaskFailure caps `error` at 256 characters and `cause` at 32,768. A longer value is rejected, the
# calling workflow's task is never told and waits out its timeout, so both are cut to fit.
TASK_FAILURE_ERROR_MAX_CHARS = 256
TASK_FAILURE_CAUSE_MAX_CHARS = 32768
TASK_FAILURE_CAUSE_DEFAULT = 'See AWS cloudwatch logs for error cause.'
TASK_FAILURE_ERROR_PREFIX = 'Pipeline Failure: '


def _bounded(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + '...'


def external_task_failure(error):
    """The `error` and `cause` reported to the calling workflow for this run's caught error (the same
    helper is in the Potree Viewer's pipelineEnd.py; a Lambda asset cannot import across pipelines, and a
    test pins the copies together).

    A failure the pipeline container reported itself already has its `error` prefixed with
    "Pipeline Failure: ", so the prefix is added only to an error that lacks it (#1217). Only such a
    container failure has its cause passed on: that cause is the container's own (the log pointer,
    or its full message when the error had to be cut), and it never repeats the error. Any other
    caught error (a Lambda or Batch fault, a timeout) keeps the generic cause, as its Step Functions
    cause can carry stack traces and resource names."""
    error_text = str(error.get("Error") or "")
    from_container = error_text.startswith(TASK_FAILURE_ERROR_PREFIX.strip())
    cause_text = str(error.get("Cause") or "") if from_container else ""
    cause_text = cause_text or TASK_FAILURE_CAUSE_DEFAULT
    if not from_container:
        error_text = TASK_FAILURE_ERROR_PREFIX + error_text
    return {
        "error": _bounded(error_text, TASK_FAILURE_ERROR_MAX_CHARS),
        "cause": _bounded(cause_text, TASK_FAILURE_CAUSE_MAX_CHARS),
    }


def lambda_handler(event, context):
    """
    ClosePipeline
    Do any final closeouts of the pipeline
    """

    logger.info("Event Input", event=event)
    logger.info(f"Context Input: {context}")

    externalSfnTaskToken = event.get('externalSfnTaskToken', "")

    if("error" not in event):
        logger.info("Pipeline Success")
    else:
        logger.error("Pipeline Failure")
        logger.error(event["error"])

    if (externalSfnTaskToken != None and externalSfnTaskToken != ""):
        if("error" not in event):
            sfn.send_task_success(
                taskToken=event['externalSfnTaskToken'],
                output=json.dumps({'status': 'Pipeline Success'})
            )
        else:
            try:
                sfn.send_task_failure(
                    taskToken=event['externalSfnTaskToken'],
                    **external_task_failure(event["error"])
                )
            except ClientError as e:
                # A token the container or an earlier state already reported on, or one that timed out
                # while the job ran, is refused here. The failure is recorded either way, so reporting
                # it twice is not worth failing this state for. Any other error is raised, so the
                # state fails visibly instead of leaving the workflow task unreported.
                if e.response.get("Error", {}).get("Code") not in TOKEN_ALREADY_CLOSED_CODES:
                    raise
                logger.error(f"External task token is already closed: {e}")

    return event
