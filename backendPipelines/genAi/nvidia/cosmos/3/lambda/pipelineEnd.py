#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import re
import boto3
import json
from customLogging.logger import safeLogger
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="EndCosmos3Pipeline")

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


_ARN = re.compile(r"arn:[A-Za-z0-9-]+:[^\s\"',}]*")


def _clean(text):
    """One line of ``text`` without resource ARNs, for a message shown to a user."""
    return " ".join(_ARN.sub("", str(text)).split())


def container_failure_cause(error, label):
    """The cause for a failed run, never the raw AWS Batch job document (#1155).

    A Batch job that fails reaches this function as ``States.TaskFailed`` whose cause is the Batch
    job description (``Attempts``, container instance and task ARNs, the command). The cause shown to
    the user is the job's own status reason and exit code, with the job id, and no ARN. A Lambda error
    document and a plain cause go through ``failure_cause``. A Batch document that holds no reason
    gets a fixed sentence with the job id. Copied to each pipeline that runs a Batch job (a Lambda
    asset cannot import across pipelines); a test pins the copies together.
    """
    cause = error.get("Cause") if isinstance(error, dict) else None
    parsed = None
    if isinstance(cause, str):
        try:
            parsed = json.loads(cause)
        except ValueError:
            parsed = None
    is_batch_job = isinstance(parsed, dict) and ("Attempts" in parsed or "JobId" in parsed)
    if not is_batch_job:
        return failure_cause(error)
    container = parsed.get("Container") if isinstance(parsed.get("Container"), dict) else {}
    attempts = [a for a in (parsed.get("Attempts") or []) if isinstance(a, dict)]
    last = attempts[-1] if attempts else {}
    last_container = last.get("Container") if isinstance(last.get("Container"), dict) else {}
    reason = next((
        _clean(value) for value in (
            container.get("Reason"), last_container.get("Reason"),
            last.get("StatusReason"), parsed.get("StatusReason"))
        if isinstance(value, str) and _clean(value)), "")
    exit_code = container.get("ExitCode", last_container.get("ExitCode"))
    sentence = f"The {label} job failed"
    if reason:
        sentence += f": {reason.rstrip('.')}"
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        sentence += f" (exit code {exit_code})"
    job_id = parsed.get("JobId")
    sentence += ". See the execution logs"
    if isinstance(job_id, str) and job_id.strip():
        sentence += f" for job {_clean(job_id)}"
    return (sentence + ".")[:CAUSE_MAX_CHARS]


def input_failure_message(event):
    """The reason the container left for a run its input file failed, or None.

    The container writes `{jobName}-failure.json` to the run's auxiliary folder only for such a run, so
    a missing document is the usual case and the caller falls back to the AWS Batch reason.
    """
    folder, job_name = event.get("inputOutputS3AssetAuxiliaryFilesPath"), event.get("jobName")
    if not isinstance(folder, str) or not folder.startswith("s3://") or not job_name:
        return None
    bucket, _, prefix = folder[len("s3://"):].partition("/")
    key = f"{prefix.rstrip('/')}/{job_name}-failure.json".lstrip("/")
    try:
        # Short limits: an unreachable bucket must not use up the time left to answer the task token.
        s3 = boto3.client('s3', region_name=os.environ["AWS_REGION"], config=Config(
            connect_timeout=5, read_timeout=10, retries={'max_attempts': 2, 'mode': 'adaptive'}))
        document = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read(65536))
    except Exception as e:  # the caller has a fallback, and the task token must still be answered
        logger.info(f"No input failure reason to report ({type(e).__name__})")
        return None
    message = document.get("message") if isinstance(document, dict) and document.get("failed") is True else None
    return _clean(message)[:CAUSE_MAX_CHARS] or None if isinstance(message, str) else None


def lambda_handler(event, context):
    """
    ClosePipeline
    Do any final closeouts of the Cosmos 3 pipeline.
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
                cause=input_failure_message(event) or container_failure_cause(error_info, "Cosmos 3")
            )

    return event
