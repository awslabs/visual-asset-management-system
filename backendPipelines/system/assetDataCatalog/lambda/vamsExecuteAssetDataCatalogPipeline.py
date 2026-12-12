#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda to execute the Asset Data Catalog catalog system pipeline (system-asset-data-catalog) from VAMS workflows.
Note: Lambda function name must start with "vams" to allow invoke permissioning from VAMS.

The workflow runs this pipeline on one asset (the whole asset, or one file of it). This handler reads the run
manifest, checks the run can start, and invokes openPipeline once, which starts the catalog state machine on the
same task token. Any failure before that point fails the task token at once, so the workflow does not wait for
its task timeout.
"""
import json
import os
import time

from botocore.exceptions import ClientError

import catalogClients
import executionLogKeys
import manifestHelper
from catalogConstants import (CROSS_REGION_CAUSE, ERROR_ASSET_BUCKET_CROSS_REGION, TASK_FAILURE_ERROR)
from customLogging.logger import safeLogger

logger = safeLogger(service="VamsExecuteAssetDataCatalogPipeline")

# The open-pipeline invoke is synchronous and not safe to repeat: each call starts a state machine run on the same
# task token. So botocore neither retries it nor gives up on it while openPipeline runs (the #1205 rule), and only a
# throttle the function never ran for is retried (invoke_open_pipeline). The read timeout is above openPipeline's own
# timeout so that the client never gives up first; this function's own timeout (set by the CDK, above openPipeline's)
# is what ends a call that does not return.
OPEN_PIPELINE_THROTTLE_ATTEMPTS = 4
OPEN_PIPELINE_THROTTLE_BACKOFF_SECONDS = 1
lambda_client = catalogClients.open_pipeline_invoke_client()
s3_client = catalogClients.client("s3")
sfn_client = catalogClients.client("stepfunctions")
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]

# The manifest key core writes the system execution context under, for a run it launched (backend
# common/workflows/systemPipelines.SYSTEM_EXECUTION_CONTEXT_MANIFEST_KEY). The key is server-only.
SYSTEM_EXECUTION_CONTEXT_MANIFEST_KEY = "systemExecutionContext"
SYSTEM_USER = "SYSTEM_USER"
CAUSE_LIMIT = 256
# The cause of a start failure that none of this module's own checks raised: an AWS or manifest error text can carry
# a role, an account id or a key, so it is logged and never sent.
START_FAILED_CAUSE = "The catalog pipeline could not be started."


class StartRefused(Exception):
    """A check of this module refused the start. Its message is fixed text and is the cause the workflow sees."""


def abort_external_workflow(error, cause, task_token):
    """Fail the VAMS workflow's waitForCallback task token so the pipeline task does not wait for the full
    taskTimeout when this Lambda cannot start the pipeline. The token is a bearer credential: never logged."""
    if not task_token:
        return
    try:
        sfn_client.send_task_failure(taskToken=task_token, error=error, cause=str(cause)[:CAUSE_LIMIT])
        logger.info("Sent task failure callback to Step Functions", error=error)
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {type(e).__name__}")


def workflow_execution_id_from_event_prefix(prefix):
    """The workflow execution id in ``<source>.execution.<executionId>.pipeline.<pipelineExecutionId>``."""
    if not prefix:
        return ""
    start = prefix.find(".execution.")
    end = prefix.rfind(".pipeline.")
    if start < 0 or end <= start:
        return ""
    return prefix[start + len(".execution."):end]


def build_open_payload(data, manifest, resolved, external_task_token):
    """The openPipeline payload. Values come from the manifest as core wrote them: no root or key is built from
    an asset id, and the relative key is passed on exactly as resolved (an empty segment stays one)."""
    first_file = (resolved.get("inputFiles") or [{}])[0] or {}
    prefix = resolved.get("orchestrationEventPrefix", "") or ""
    manifest = manifest or {}
    return {
        "sfnExternalTaskToken": external_task_token,
        "orchestrationEventPrefix": prefix,
        "workflowExecutionId": workflow_execution_id_from_event_prefix(prefix),
        "pipelineExecutionId": manifestHelper.pipeline_execution_id_from_event_prefix(prefix),
        "databaseId": resolved.get("databaseId", "") or "",
        "assetId": resolved.get("assetId", "") or "",
        "bucketId": first_file.get("bucketId", "") or "",
        "relativeFileKey": manifestHelper.resolved_file_key(resolved),
        "inputVersionId": resolved["inputVersionId"] or "",
        "assetRootS3Key": (manifest.get("outputTarget") or {}).get("assetRootS3Key") or "",
        "excludeLocations": list(first_file.get("excludeLocations") or []),
        "changeUserId": data.get("executingUserName", "") or "",
        "inputConfigurationS3Location": resolved.get("inputConfigurationS3Location", "") or "",
        "outputS3AssetResultsPath": resolved.get("outputS3AssetResultsPath", "") or "",
        "auxRunPrefix": resolved.get("inputOutputS3AssetAuxiliaryFilesPath", "") or "",
        "systemExecutionContext": manifest.get(SYSTEM_EXECUTION_CONTEXT_MANIFEST_KEY),
    }


def invoke_open_pipeline(payload):
    """Invoke openPipeline synchronously, once. Lambda refuses a throttled invoke before the function runs
    (TooManyRequestsException), so that one is retried with a short backoff; any other error, a read timeout
    included, is raised and never repeated, since the call may have started a run."""
    body = json.dumps(payload).encode("utf-8")
    for attempt in range(OPEN_PIPELINE_THROTTLE_ATTEMPTS):
        try:
            return lambda_client.invoke(FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
                                        InvocationType="RequestResponse", Payload=body)
        except ClientError as e:
            throttled = e.response.get("Error", {}).get("Code") == "TooManyRequestsException"
            if not throttled or attempt == OPEN_PIPELINE_THROTTLE_ATTEMPTS - 1:
                raise
            logger.warning(f"Invoke of openPipeline throttled; retrying (attempt {attempt + 2})")
            time.sleep(OPEN_PIPELINE_THROTTLE_BACKOFF_SECONDS * (2 ** attempt))


def lambda_handler(event, context):
    # VAMS reads this function's log group for the lines that carry the run's execution ids; the previous
    # invocation's ids are removed before anything is logged (see executionLogKeys).
    executionLogKeys.bind_execution_ids(logger, None)
    # The body carries the workflow's task token: log the envelope's shape, not its content.
    logger.info("Event", eventKeys=sorted(event) if isinstance(event, dict) else [],
                hasBody=bool(isinstance(event, dict) and event.get("body")))
    external_task_token = None
    try:
        if not event.get("body"):
            raise ValueError("Request body is required")
        data = json.loads(event["body"]) if isinstance(event["body"], str) else event["body"]
        # The token is captured before anything else is read, so every later failure can report on it.
        if "TaskToken" not in data:
            raise Exception("VAMS Workflow TaskToken not found in pipeline input. "
                            "Register this pipeline as needing a task token callback.")
        external_task_token = data["TaskToken"]

        manifest = manifestHelper.fetch_manifest(s3_client, manifestHelper.manifest_location(data))
        resolved = manifestHelper.resolve_inputs(data, manifest)
        if not resolved["manifestUsed"]:
            raise ValueError("The Asset Data Catalog pipeline needs the workflow run manifest")
        executionLogKeys.bind_execution_ids(logger, {"orchestrationEventPrefix":
                                                     resolved.get("orchestrationEventPrefix", "")})
        count = len(resolved.get("inputFiles") or [])
        if count > 1:
            raise StartRefused(f"This pipeline processes a single input file per execution, but the workflow manifest "
                               f"supplied {count} input files.")
        manifestHelper.enforce_single_input_file(resolved)
        try:
            manifestHelper.enforce_same_region_io(resolved)
        except Exception:
            abort_external_workflow(ERROR_ASSET_BUCKET_CROSS_REGION, CROSS_REGION_CAUSE, external_task_token)
            return {"statusCode": 400, "body": json.dumps({"error": ERROR_ASSET_BUCKET_CROSS_REGION})}

        payload = build_open_payload(data, manifest, resolved, external_task_token)
        logger.info("Starting the catalog pipeline")
        response = invoke_open_pipeline(payload)
        if response.get("StatusCode") != 200 or response.get("FunctionError"):
            raise StartRefused("Invoke Open Pipeline Lambda Failed: " + str(response.get("FunctionError")))
        return {"statusCode": 200, "body": "Success"}
    except Exception as e:
        logger.exception(e)
        abort_external_workflow(TASK_FAILURE_ERROR, str(e) if isinstance(e, StartRefused) else START_FAILED_CAUSE,
                                external_task_token)
        return {"statusCode": 500, "body": json.dumps({"message": "Internal Server Error"})}
