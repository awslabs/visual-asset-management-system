#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda Function to Call from within VAMS Pipeline and Workflows for Manual Execution
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams.

This function starts the internal Isaac Lab SFN state machine directly.
"""

import os
import json
import uuid
import boto3
from customLogging.logger import safeLogger
import manifestHelper
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
# Orchestration bus + log group for optional sub-process registration (empty = skipped)
ORCHESTRATION_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
STATE_MACHINE_LOG_GROUP_NAME = os.environ.get("STATE_MACHINE_LOG_GROUP_NAME", "")
STATE_MACHINE_LOG_GROUP_ARN = os.environ.get("STATE_MACHINE_LOG_GROUP_ARN", "")
REGISTER_DETAIL_TYPE = "pipeline.execution.register"

logger = safeLogger(service="VamsExecuteIsaacLabPipeline")
sfn_client = boto3.client("stepfunctions", config=retry_config)
s3_client = boto3.client("s3", config=retry_config)
events_client = boto3.client("events", config=retry_config)


def run_mode(training_config):
    """'evaluation' when the rendered trainingConfig asks for it, else 'training'. The training and
    evaluation pipelines share this function, so the mode is what names their sub-processes."""
    mode = training_config.get("mode") if isinstance(training_config, dict) else ""
    return "evaluation" if str(mode or "").strip().lower().startswith("eval") else "training"


def register_sub_execution(orchestration_event_prefix, sub_execution_arn, mode="training"):
    """Best-effort: report the internal SFN execution + log group to the orchestration bus."""
    if not ORCHESTRATION_BUS_NAME or not orchestration_event_prefix:
        logger.info("Orchestration bus/prefix not configured; skipping sub-process registration")
        return
    pipeline_execution_id = manifestHelper.pipeline_execution_id_from_event_prefix(
        orchestration_event_prefix)
    if not pipeline_execution_id:
        logger.warning("Could not derive pipelineExecutionId from event prefix; skipping registration")
        return
    detail = {
        "pipelineExecutionId": pipeline_execution_id,
        "subExecution": {
            "stateMachineArn": STATE_MACHINE_ARN,
            "executionArn": sub_execution_arn or "",
            "label": f"Isaac Lab {mode} processing",
        },
    }
    if STATE_MACHINE_LOG_GROUP_NAME or STATE_MACHINE_LOG_GROUP_ARN:
        detail["logs"] = [{
            "logGroupArn": STATE_MACHINE_LOG_GROUP_ARN,
            "logGroupName": STATE_MACHINE_LOG_GROUP_NAME,
            "logStreamName": "",
            "sourceType": "stateMachine",
            "label": f"Isaac Lab {mode} state machine",
        }]
    try:
        events_client.put_events(Entries=[{
            "EventBusName": ORCHESTRATION_BUS_NAME,
            "Source": orchestration_event_prefix,
            "DetailType": REGISTER_DETAIL_TYPE,
            "Detail": json.dumps(detail),
        }])
        logger.info(f"Registered sub-execution for pipeline execution {pipeline_execution_id}")
    except Exception as e:  # nosec B110 - registration is best-effort; never fail the pipeline
        logger.warning(f"Sub-process registration failed (non-critical): {e}")


def abort_external_workflow(error, task_token):
    """Fail the VAMS workflow's waitForCallback task token so the pipeline task does not wait
    for the full taskTimeout when this lambda cannot start the pipeline."""
    if not task_token:
        return
    try:
        sfn_client.send_task_failure(
            taskToken=task_token,
            error="IsaacLabPipelineError",
            cause=str(error)[:256]
        )
        logger.info("Sent task failure callback to Step Functions")
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {e}")


def lambda_handler(event, context):
    logger.info("Event", event=event)

    external_task_token = None

    try:
        response = {
            "statusCode": 200,
            "body": "",
            "headers": {"Content-Type": "application/json"},
        }

        # Parse request body
        if not event.get("body"):
            message = "Request body is required"
            response["body"] = json.dumps({"message": message})
            response["statusCode"] = 400
            logger.error(response)
            abort_external_workflow(message, external_task_token)
            return response

        if isinstance(event["body"], str):
            data = json.loads(event["body"])
        else:
            data = event["body"]

        # Get external task token (required for VAMS callback)
        if "TaskToken" in data:
            external_task_token = data["TaskToken"]
        else:
            raise Exception(
                "VAMS Workflow TaskToken not found in pipeline input. "
                "Make sure to register this pipeline in VAMS as needing a task token callback."
            )

        executing_userName = data.get("executingUserName", "")
        executing_requestContext = data.get("executingRequestContext", "")

        # Resolve input/output/aux locations from the workflow manifest (legacy-payload fallback)
        resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)
        # Single input file per execution today (SFN/manifest layer is multi-file-ready).
        manifestHelper.enforce_single_input_file(resolved)
        logger.info(f"Resolved pipeline inputs (manifestUsed={resolved['manifestUsed']}): {resolved}")

        # Read the input configuration from S3 to extract training/compute config
        input_params = manifestHelper.fetch_input_configuration(s3_client, resolved["inputConfigurationS3Location"])

        # Generate unique job name for this execution
        job_name = f"isaaclab-training-{uuid.uuid4().hex[:8]}"

        # The asset-files root (bucket + base location key) used by openPipeline to resolve
        # relative paths (checkpointPath, customEnvironmentPath). It comes from the manifest's
        # first resolved input file: the asset root's own bucket (assetRootBucket; an entry an
        # earlier step's output shadows is read from the run bucket, so its `bucket` is not the
        # root's) + assetRootS3Key (a bucket-relative asset root key), falling back to the entry's
        # bucket and then to the legacy payload fields for non-manifest invocations.
        first_input_file = (resolved.get("inputFiles") or [{}])[0]
        asset_bucket = (first_input_file.get("assetRootBucket", "") or first_input_file.get("bucket", "")
                        or data.get("workflowExecutionS3InputOutputBucket", ""))
        asset_location_key = first_input_file.get("assetRootS3Key", "") or data.get("inputAssetLocationKey", "")
        input_asset_file_key = first_input_file.get("key", "") or data.get("inputAssetFileKey", "")

        # Build Step Functions input from standard VAMS messagePayload. bucketAsset +
        # inputAssetLocationKey define the asset root in S3 (the asset-files location, from the
        # manifest) and are required by openPipeline to resolve relative paths and scope policy
        # auto-discovery; deriving the root from inputS3AssetFilePath alone is unreliable because
        # assets can have files nested at arbitrary depths under the asset root.
        sfn_input = {
            "jobName": job_name,
            "bucketAsset": asset_bucket,
            "inputAssetLocationKey": asset_location_key,
            "inputAssetFileKey": input_asset_file_key,
            "assetId": resolved["assetId"],
            "databaseId": resolved["databaseId"],
            "inputS3AssetFilePath": resolved["inputS3AssetFilePath"],
            "outputS3AssetFilesPath": resolved["outputS3AssetFilesPath"],
            "outputS3AssetPreviewPath": resolved["outputS3AssetPreviewPath"],
            "outputS3AssetMetadataPath": resolved["outputS3AssetMetadataPath"],
            "inputOutputS3AssetAuxiliaryFilesPath": resolved["inputOutputS3AssetAuxiliaryFilesPath"],
            "trainingConfig": input_params.get("trainingConfig", {}) if isinstance(input_params, dict) else {},
            # Metadata + config S3 locations only; container reads from S3 if needed
            "inputMetadataS3Location": resolved["inputMetadataS3Location"],
            "inputConfigurationS3Location": resolved["inputConfigurationS3Location"],
            # The step's manifest, from which openPipeline and the container read the locations of the
            # assets stored inside the run's asset when the run stages asset files.
            "inputManifestS3Location": manifestHelper.manifest_location(data),
            # The Regions of the input and output asset buckets, from the manifest (empty when a bucket
            # is in the deployment Region), so the Batch container signs its requests for each bucket
            # with a client for that bucket's Region.
            "inputBucketRegion": resolved["inputBucketRegion"],
            # The S3 version of the input file the run reads, from the manifest (empty reads the current
            # object).
            "inputVersionId": resolved["inputVersionId"],
            "outputBucketRegion": resolved["outputBucketRegion"],
            "orchestrationEventPrefix": resolved["orchestrationEventPrefix"],
            "externalSfnTaskToken": external_task_token,
            "executingUserName": executing_userName,
            "executingRequestContext": executing_requestContext,
        }

        logger.info(f"Starting Step Functions execution: {job_name}")
        logger.info(f"SFN Input: {sfn_input}")

        # Start the internal SFN state machine
        sfn_response = sfn_client.start_execution(
            stateMachineArn=STATE_MACHINE_ARN,
            name=job_name,
            input=json.dumps(sfn_input),
        )

        logger.info(f"SFN execution started: {sfn_response['executionArn']}")

        # Best-effort: register this internal SFN execution with the VAMS execution
        register_sub_execution(resolved["orchestrationEventPrefix"], sfn_response["executionArn"],
                               run_mode(sfn_input.get("trainingConfig")))

        return {
            "statusCode": 200,
            "body": json.dumps({
                "jobId": job_name,
                "executionArn": sfn_response["executionArn"],
                "status": "SUBMITTED",
            }),
        }

    except Exception as e:
        logger.exception(e)
        abort_external_workflow(e, external_task_token)
        return {
            "statusCode": 500,
            "body": json.dumps({"message": "Internal Server Error"}),
        }
