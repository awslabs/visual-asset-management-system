# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import os

import boto3
from botocore.exceptions import ClientError, ParamValidationError
from vams_utils.logging import log
from vams_utils.pipeline.objects import PipelineExecutionParams
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = log.get_logger()

task_token = os.getenv("TASK_TOKEN")

client = boto3.client(
    "stepfunctions", region_name=os.environ["AWS_REGION"], config=retry_config)


def send_task_success(output: PipelineExecutionParams):
    logger.info("Sending Task Success")
    try:
        return client.send_task_success(
            taskToken=task_token,
            output=output.to_json(),
        )
    except ClientError as e:
        logger.exception(e)
        raise


def send_task_failure(errorMessage: str = ''):
    logger.error("Sending Task Failure: %s", errorMessage)
    # Step Functions limits the entire error field, including our prefix.
    error = ("Pipeline Failure: " + errorMessage)[:256]
    cause = "See AWS cloudwatch logs for full error log and cause."
    try:
        return client.send_task_failure(taskToken=task_token, error=error, cause=cause)
    except (ClientError, ParamValidationError) as exc:
        if isinstance(exc, ClientError) and exc.response["Error"]["Code"] != "ValidationException":
            raise
        logger.warning("Step Functions rejected the failure payload; retrying with a fixed error")
        return client.send_task_failure(taskToken=task_token, error="PipelineFailure", cause=cause)


def send_external_task_heartbeat(externalSfnTaskToken: str):
    if externalSfnTaskToken:
        try:
            logger.info("Sending External Task Heartbeat")
            return client.send_task_heartbeat(
                taskToken=externalSfnTaskToken,
            )
        except Exception as e:
            logger.exception(e)
            #Don't raise error further, just fail silently if these fail.
