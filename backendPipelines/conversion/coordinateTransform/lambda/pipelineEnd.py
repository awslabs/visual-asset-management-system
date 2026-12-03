# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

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

logger = safeLogger(service="EndPipeline-CoordinateTransform")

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

# The token wait on CoordTransformBatchJob ends with States.Timeout at its own bound, and nothing else
# ends the job executeBatchJob submitted under WAIT_FOR_TASK_TOKEN, so the run's job, still queued or
# running, is ended here; else it would start or go on after the run had failed. The queue is the
# pipeline's (BATCH_JOB_QUEUES); the job name is unique to the run.
STATE_TIMEOUT_ERROR = "States.Timeout"
BATCH_JOB_QUEUES = [queue for queue in os.environ.get("BATCH_JOB_QUEUES", "").split(",") if queue]
LIVE_BATCH_JOB_STATUSES = frozenset({"SUBMITTED", "PENDING", "RUNNABLE", "STARTING", "RUNNING"})


def end_batch_job_after_state_timeout(error, job_name):
    """Terminate the run's Batch job when ``error`` is the token wait's own timeout.

    Returns how many jobs were ended. Best effort: a failed lookup or terminate is logged, and the
    failure is still reported to the workflow."""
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
    PipelineEnd - Coordinate Transform
    Handles final pipeline closeout and external task token callbacks.
    """

    logger.info("Event", event=event)

    externalSfnTaskToken = event.get('externalSfnTaskToken', "")

    if "error" not in event:
        logger.info("Pipeline Success")
    else:
        logger.error("Pipeline Failure")
        logger.error(event["error"])
        end_batch_job_after_state_timeout(event["error"], event.get("jobName"))

    if externalSfnTaskToken:
        if "error" not in event:
            sfn.send_task_success(
                taskToken=externalSfnTaskToken,
                output=json.dumps({'status': 'Pipeline Success'})
            )
            logger.info("Sent external task token: success")
        else:
            try:
                sfn.send_task_failure(
                    taskToken=externalSfnTaskToken,
                    **external_task_failure(event["error"])
                )
                logger.info("Sent external task token: error")
            except Exception as e:
                # A token already reported on, or one that timed out while the job ran, raises here.
                # The failure is recorded either way, so reporting it twice is not worth failing this
                # state for: a construct-stage failure is reported by the handler's own abort and then
                # again from here, and a job outliving the parent's task timeout invalidates the token.
                logger.error(f"Failed to send external task token failure: {e}")

    return event
