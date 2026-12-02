#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
from customLogging.logger import safeLogger
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="EndCosmosTransferPipeline")

sfn = boto3.client(
    'stepfunctions',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)


# Step Functions caps a task failure's cause at 256 characters.
CAUSE_MAX_CHARS = 256
DEFAULT_CAUSE = "See AWS cloudwatch logs for error cause."


def failure_cause(error):
    """The cause reported on the outer token for the error the state machine recorded.

    A task token failure carries the reporter's own sentence and is passed through; a Lambda function
    error carries a JSON document (the message and a stack trace), whose ``errorMessage`` is the sentence
    worth showing. Bounded to the Step Functions limit. The same helper is in the CAD STEP agent's
    pipelineEnd.py (a Lambda asset cannot import across pipelines; a test pins the copies together).
    """
    cause = error.get("Cause") if isinstance(error, dict) else None
    if isinstance(cause, str) and cause.strip():
        try:
            parsed = json.loads(cause)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("errorMessage"):
            cause = str(parsed["errorMessage"])
        return cause.strip()[:CAUSE_MAX_CHARS]
    return DEFAULT_CAUSE


def lambda_handler(event, context):
    """
    ClosePipeline
    Do any final closeouts of the Cosmos Transfer pipeline.
    Sends task success or failure to external workflow if task token is present.
    """

    logger.info("Event Input", event=event)
    logger.info(f"Context Input: {context}")

    externalSfnTaskToken = event.get('externalSfnTaskToken', "")
    status = event.get('status', '')

    # Check for errors
    has_error = False
    if "error" in event:
        has_error = True
        logger.error("Pipeline Failure")
        logger.error(event["error"])
    elif status == "FAILED":
        has_error = True
        logger.error("Pipeline Failure (status=FAILED)")
    else:
        logger.info("Pipeline Success")

    # Report back to external workflow if task token present
    if externalSfnTaskToken and externalSfnTaskToken != "":
        if not has_error:
            sfn.send_task_success(
                taskToken=externalSfnTaskToken,
                output=json.dumps({'status': 'Pipeline Success'})
            )
        else:
            error_info = event.get("error", {})
            error_msg = error_info.get("Error", "Unknown error")
            sfn.send_task_failure(
                taskToken=externalSfnTaskToken,
                error='Pipeline Failure: ' + str(error_msg),
                cause=failure_cause(error_info)
            )

    return event
