#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda Function to Call from within VAMS Pipeline and Workflows for Manual Execution
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams. 
"""
import os
import boto3
import json
from customLogging.logger import safeLogger
import manifestHelper
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})


logger = safeLogger(service="VamsExecuteSplatToolboxPipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]


def workflow_execution_id_from_event_prefix(orchestration_event_prefix):
    """The workflow execution id in the orchestration event prefix
    (``<source>.execution.<executionId>.pipeline.<pipelineExecutionId>``), or ``""`` when the prefix is
    empty or unrecognized. VAMS builds every prefix from the run's workflow execution id
    (``executionRecords.orchestration_event_prefix``). The source may contain dots; the ids do not."""
    head, marker, _ = (orchestration_event_prefix or "").rpartition(".pipeline.")
    if not marker:
        return ""
    _, marker, execution_id = head.rpartition(".execution.")
    return execution_id if marker else ""


def output_viewer_data(manifest, data=None):
    """Where the workflow's output step lands this run's files, the auxiliary bucket and viewer subfolder
    their viewer data goes to, and the output asset and workflow execution the container records in each
    camera file, from the manifest and the task body (``data``). constructPipeline hands them to the
    container, which writes the camera file of each splat output into that output's viewer data.

    The execution is the task body's ``workflowExecutionId``, the id the output step stamps on each output it
    lands (``changeWorkflowExecutionId``); a body without it falls back to the id in the manifest's
    orchestration event prefix, which VAMS builds from the same id. Every value but the execution is empty
    for a payload without a manifest; the output asset's database, id and location are empty for a run whose
    outputs go to no asset."""
    manifest = manifest or {}
    target = manifest.get("outputTarget") or {}
    to_asset = (target.get("locationType") or "asset") == "asset"
    event_prefix = (manifest.get("systemConfig") or {}).get("orchestrationEventPrefix", "") or ""
    execution_id = (data or {}).get("workflowExecutionId") or ""
    return {
        "auxBucket": manifest.get("auxBucket", "") or "",
        "auxPreviewPipelineSuffix": manifest.get("auxPreviewPipelineSuffix", "") or "",
        "outputTargetDatabaseId": (target.get("databaseId", "") or "") if to_asset else "",
        "outputTargetAssetId": (target.get("assetId", "") or "") if to_asset else "",
        "outputTargetAssetRootS3Key": (target.get("assetRootS3Key", "") or "") if to_asset else "",
        "outputFileBaseExecutionPathExtension": target.get("fileBaseExecutionPathExtension", "") or "",
        "workflowExecutionId": (execution_id if isinstance(execution_id, str) and execution_id
                                else workflow_execution_id_from_event_prefix(event_prefix)),
    }


def execute_pipeline(input_s3_asset_file_path, output_s3_asset_files_path, output_s3_asset_preview_path, output_s3_asset_metadata_path
                                        , inputOutput_s3_assetAuxiliary_files_path, input_metadata_s3_location, input_configuration_s3_location, external_task_token
                                        , executing_userName, executing_requestContext, orchestration_event_prefix="",
                     input_bucket_region="", output_bucket_region="", input_version_id="", viewer_data=None):

    # Create the object message to be sent
    messagePayload = {
        "inputS3AssetFilePath": input_s3_asset_file_path,
        "outputS3AssetFilesPath": output_s3_asset_files_path,
        "outputS3AssetPreviewPath": output_s3_asset_preview_path,
        "outputS3AssetMetadataPath": output_s3_asset_metadata_path,
        "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_path,
        "inputMetadataS3Location": input_metadata_s3_location,
        "inputConfigurationS3Location": input_configuration_s3_location,
        # The Regions of the input and output asset buckets, from the manifest (empty when a bucket
        # is in the deployment Region), so the Batch container signs its requests for each bucket
        # with a client for that bucket's Region.
        "inputBucketRegion": input_bucket_region,
        # The S3 version of the input file the run reads, from the manifest (empty reads the current object).
        "inputVersionId": input_version_id,
        "outputBucketRegion": output_bucket_region,
        "sfnExternalTaskToken": external_task_token,
        "executingUserName": executing_userName,
        "executingRequestContext": executing_requestContext,
        "orchestrationEventPrefix": orchestration_event_prefix,
        # Where the output step lands this run's files and where their viewer data goes
        # (output_viewer_data), for the container's camera files.
        **(viewer_data or {}),
    }

    # Invoke the pipeline construct pipeline lambda
    logger.info("Invoking Asset Lambda .........")
    lambda_response = lambda_client.invoke(FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
                                        InvocationType='RequestResponse',
                                        Payload=json.dumps(messagePayload).encode('utf-8'))
    logger.info("lambda response")
    logger.info(lambda_response)
    logger.info("Invoke Open Pipeline Lambda Successfully.")

    if 'StatusCode' not in lambda_response or lambda_response['StatusCode'] != 200:
        message = lambda_response.get("body", {}).get("message", "")
        raise Exception("Invoke Open Pipeline Lambda Failed. " + message)

    # A handled invocation still returns StatusCode 200 when the invoked function raised: the
    # failure is reported via FunctionError. Without this check an unhandled error in
    # openPipeline reads as success here, so no task-token failure is ever sent and the
    # workflow's callback task blocks until taskTimeout.
    if lambda_response.get('FunctionError'):
        raise Exception(
            "Invoke Open Pipeline Lambda Failed: " + str(lambda_response.get('FunctionError')))


def abort_external_workflow(error, task_token):
    """Fail the VAMS workflow's waitForCallback task token so the pipeline task does not wait
    for the full taskTimeout when this lambda cannot start the pipeline."""
    if not task_token:
        return
    try:
        sfn_client.send_task_failure(
            taskToken=task_token,
            error="SplatToolboxPipelineError",
            cause=str(error)[:256]
        )
        logger.info("Sent task failure callback to Step Functions")
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {e}")


def lambda_handler(event, context):
    logger.info(event)

    external_task_token = None

    try:
        # Parse request body (same pattern as rapidPipeline)
        if not event.get('body'):
            message = 'Request body is required'
            logger.error(message)
            return {
                'statusCode': 400,
                'body': json.dumps({"message": message})
            }

        if isinstance(event['body'], str):
            data = json.loads(event['body'])
        else:
            data = event['body']

        # Get external task token if passed
        if 'TaskToken' in data:
            external_task_token = data['TaskToken']
        else:
            raise Exception("VAMS Workflow TaskToken not found in pipeline input. Make sure to register this pipeline in VAMS as needing a task token callback.")

        # Get Executing username
        executing_userName = data.get('executingUserName', '')

        # Get Executing requestContext
        executing_requestContext = data.get('executingRequestContext', '')

        # Resolve input/output locations from the workflow manifest (fallback to payload fields)
        manifest = manifestHelper.fetch_manifest(s3_client, manifestHelper.manifest_location(data))
        resolved = manifestHelper.resolve_inputs(data, manifest)
        # Single input file per execution today (SFN/manifest layer is multi-file-ready).
        manifestHelper.enforce_single_input_file(resolved)
        logger.info(f"Resolved pipeline inputs (manifestUsed={resolved['manifestUsed']}): {resolved}")

        # Starts execution of pipeline
        execute_pipeline(
            resolved['inputS3AssetFilePath'],
            resolved['outputS3AssetFilesPath'],
            resolved['outputS3AssetPreviewPath'],
            resolved['outputS3AssetMetadataPath'],
            resolved['inputOutputS3AssetAuxiliaryFilesPath'],
            resolved['inputMetadataS3Location'],
            resolved['inputConfigurationS3Location'],
            external_task_token,
            executing_userName,
            executing_requestContext,
            resolved['orchestrationEventPrefix'],
            input_bucket_region=resolved['inputBucketRegion'],
            input_version_id=resolved['inputVersionId'],
            output_bucket_region=resolved['outputBucketRegion'],
            viewer_data=output_viewer_data(manifest, data)
        )

        return {
            'statusCode': 200,
            'body': 'Success'
        }
    except Exception as e:
        logger.exception(e)
        abort_external_workflow(e, external_task_token)
        return {
            'statusCode': 500,
            'body': json.dumps({"message": "Internal Server Error"})
        }
