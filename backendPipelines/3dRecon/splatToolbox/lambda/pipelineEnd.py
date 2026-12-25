#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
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

logger = safeLogger(service="EndPipeline")

sfn = boto3.client(
    'stepfunctions',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)

# Error codes Step Functions returns for a task token this step cannot answer. TaskTimedOut and
# TaskDoesNotExist: the task is already answered, timed out, or belongs to a workflow that no longer exists.
# The container answers the workflow's token itself before it exits with a failure (container/__main__.py),
# so this step's report of the same run finds the token closed; the workflow keeps the container's reason.
# InvalidToken: the token is not valid, so no report can ever answer it; it is logged as an error, not as
# an answered task. None of them fails the invocation; any other error does.
CLOSED_TOKEN_ERROR_CODES = ("TaskTimedOut", "TaskDoesNotExist", "InvalidToken")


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
        try:
            if("error" not in event):
                sfn.send_task_success(
                    taskToken=event['externalSfnTaskToken'],
                    output=json.dumps({'status': 'Pipeline Success'})
                )
            else:
                sfn.send_task_failure(
                    taskToken=event['externalSfnTaskToken'],
                    error='Pipeline Failure: ' + event["error"]["Error"],
                    cause='See AWS cloudwatch logs for error cause.'
                )
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code not in CLOSED_TOKEN_ERROR_CODES:
                raise
            if code == "InvalidToken":
                logger.error("The workflow task token is not valid (InvalidToken); "
                             "the workflow task cannot be answered")
            else:
                logger.warning(f"Workflow task already answered ({code}); nothing to report")

    return event
