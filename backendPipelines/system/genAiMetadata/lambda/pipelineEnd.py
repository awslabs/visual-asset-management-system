#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
from customLogging.logger import safeLogger
import executionLogKeys
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="SystemGenAiMetadataPipelineEnd")

sfn = boto3.client(
    'stepfunctions',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)
batch = boto3.client(
    'batch',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)

# Step Functions ends a .sync Batch job when the Batch state's own bound fires (States.Timeout); after
# that timeout the run's job, still queued or running, is ended here as well, as a backup, so it
# cannot start or go on after the run had moved past the render. The queue is the one the Fargate render
# state submits to (BATCH_JOB_QUEUES, unset when the Fargate renderer is not deployed); the job name is
# unique to the run.
STATE_TIMEOUT_ERROR = "States.Timeout"
BATCH_JOB_QUEUES = [queue for queue in os.environ.get("BATCH_JOB_QUEUES", "").split(",") if queue]
LIVE_BATCH_JOB_STATUSES = frozenset({"SUBMITTED", "PENDING", "RUNNABLE", "STARTING", "RUNNING"})
# The Fargate render state names its job "SystemGenAiMetadata-" + the execution name, which is the jobName
# openPipeline started the execution with.
RENDER_JOB_NAME_PREFIX = "SystemGenAiMetadata-"


def end_batch_job_after_state_timeout(error, job_name):
    """Terminate the run's Batch job when ``error`` is the Batch state's own timeout.

    Returns how many jobs were ended. Best effort: a failed lookup or terminate is logged, and the
    outcome is still reported to the workflow."""
    if not isinstance(error, dict) or error.get("Error") != STATE_TIMEOUT_ERROR or not job_name:
        return 0
    ended = 0
    for queue in BATCH_JOB_QUEUES:
        try:
            response = batch.list_jobs(
                jobQueue=queue, filters=[{"name": "JOB_NAME", "values": [job_name]}])
            for job in response.get("jobSummaryList") or []:
                if job.get("status") in LIVE_BATCH_JOB_STATUSES:
                    batch.terminate_job(jobId=job["jobId"], reason="The pipeline's time limit was reached")
                    ended += 1
        except Exception as e:
            logger.warning(f"Could not end the Batch job {job_name}: {e}")
    return ended


def lambda_handler(event, context):
    """
    PipelineEnd
    Reports the parent workflow's task token: success unless the machine recorded an error.
    A caught Bedrock failure is recorded through execution.status.json and is not an error here.
    """

    # VAMS reads this function's shared log group for the run's execution ids, so they go on every
    # line; the previous invocation's ids are removed first (see executionLogKeys).
    executionLogKeys.bind_execution_ids(logger, event)

    # Identifiers only: the state carries externalSfnTaskToken, so it is never rendered whole.
    logger.info("Event Input", jobName=event.get("jobName", ""), assetId=event.get("assetId", ""),
                workflowExecutionId=event.get("workflowExecutionId", ""),
                analysisStatus=event.get("analysisStatus", ""), hasError="error" in event,
                eventKeys=sorted(event))
    logger.info(f"Context Input: {context}")

    external_sfn_task_token = event.get('externalSfnTaskToken', "")

    # The Fargate render state's Catch records its error under renderError and the run goes on without
    # the render, so a render timeout reaches here on a run that may still succeed.
    job_name = event.get("jobName")
    end_batch_job_after_state_timeout(event.get("renderError"),
                                      RENDER_JOB_NAME_PREFIX + job_name if job_name else "")

    if "error" not in event:
        logger.info("Pipeline Success")
    else:
        logger.error("Pipeline Failure")
        logger.error(event["error"])

    if external_sfn_task_token is not None and external_sfn_task_token != "":
        if "error" not in event:
            sfn.send_task_success(
                taskToken=external_sfn_task_token,
                output=json.dumps({'status': 'Pipeline Success'})
            )
        else:
            sfn.send_task_failure(
                taskToken=external_sfn_task_token,
                error='Pipeline Failure: ' + event["error"]["Error"],
                cause='See AWS cloudwatch logs for error cause.'
            )

    return event
