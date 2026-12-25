# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os

import boto3
from botocore.exceptions import ClientError, ParamValidationError

from ..logging import log
from ..pipeline.objects import PipelineExecutionParams
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = log.get_logger()

task_token = os.getenv("TASK_TOKEN")

client = boto3.client(
    "stepfunctions", region_name=os.environ["AWS_REGION"],
    config=retry_config
)


def send_task_success(output: PipelineExecutionParams) -> None:
    """Send task success callback to the internal pipeline state machine."""
    if not task_token:
        logger.warning("No TASK_TOKEN set, skipping send_task_success")
        return
    logger.info("Sending Task Success")
    try:
        client.send_task_success(
            taskToken=task_token,
            output=output.to_json(),
        )
    except ClientError as e:
        logger.exception(e)
        raise


def send_task_failure(error_message: str = "") -> None:
    """Send task failure callback to the internal pipeline state machine."""
    if not task_token:
        logger.warning("No TASK_TOKEN set, skipping send_task_failure")
        return
    logger.error("Sending Task Failure: %s", error_message)
    # Step Functions limits the entire error field, including our prefix.
    error = ("Pipeline Failure: " + error_message)[:256]
    cause = "See AWS CloudWatch logs for full error log."
    try:
        client.send_task_failure(taskToken=task_token, error=error, cause=cause)
    except (ClientError, ParamValidationError) as exc:
        if isinstance(exc, ClientError) and exc.response["Error"]["Code"] != "ValidationException":
            raise
        logger.warning("Step Functions rejected the failure payload; retrying with a fixed error")
        client.send_task_failure(taskToken=task_token, error="PipelineFailure", cause=cause)


def send_task_heartbeat(external_token: str) -> None:
    """Send heartbeat to the external VAMS workflow task token."""
    if external_token:
        try:
            logger.info("Sending Task Heartbeat")
            client.send_task_heartbeat(taskToken=external_token)
        except Exception as e:
            logger.exception(e)
