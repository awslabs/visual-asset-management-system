#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Handle Error Lambda
Notifies external VAMS Step Function of pipeline failures (timeout, OOM, etc.).
Called by the internal Step Function's catch block.
"""

import json
import boto3
from customLogging.logger import safeLogger
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="HandleErrorIsaacLab")
sfn = boto3.client("stepfunctions", config=retry_config)


# The state machine's heartbeatTimeout (isaacLabTraining-construct.ts, 45 minutes) ends a job that sent no
# heartbeat. The window starts when the job is submitted, so it also ends a job that waited for GPU
# capacity (RUNNABLE) and never started: the message names both causes (#1305).
HEARTBEAT_TIMEOUT_MESSAGE = (
    "The job sent no progress heartbeat within 45 minutes. It may have waited for GPU capacity and "
    "never started, or the container may have crashed (out of memory) or hung."
)


def lambda_handler(event, context):
    logger.info("Handling error event", event=event)

    external_task_token = event.get("externalSfnTaskToken")
    job_name = event.get("jobName", "unknown")
    error_info = event.get("error", {})
    
    # Extract error details
    error_type = error_info.get("Error", "UnknownError")
    error_cause = error_info.get("Cause", "Pipeline execution failed")
    
    # Build error message
    if "Timeout" in error_type:
        error_message = f"Job '{job_name}' failed: {HEARTBEAT_TIMEOUT_MESSAGE}"
    elif "TaskFailed" in error_type:
        error_message = f"Job '{job_name}' failed: {error_cause}"
    else:
        error_message = f"Job '{job_name}' failed: {error_type} - {error_cause}"

    logger.error(f"Pipeline error: {error_message}")

    # Notify external VAMS Step Function of failure
    if external_task_token:
        try:
            sfn.send_task_failure(
                taskToken=external_task_token,
                error="PipelineExecutionFailed",
                cause=error_message[:256]
            )
            logger.info("External Step Function notified of failure")
        except Exception as e:
            logger.error(f"Failed to notify external Step Function: {e}")

    return {
        "status": "ERROR_HANDLED",
        "jobName": job_name,
        "errorType": error_type,
        "errorMessage": error_message,
    }
