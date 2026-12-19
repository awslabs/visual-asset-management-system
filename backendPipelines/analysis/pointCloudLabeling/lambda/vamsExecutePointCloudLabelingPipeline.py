#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda to execute the point cloud labeling pipeline from VAMS workflows.
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams.

The task token is captured first, so every refusal below reaches SendTaskFailure before any GPU starts.
"""
import os
import boto3
import json
from botocore.exceptions import ClientError
from customLogging.logger import safeLogger
import manifestHelper
import pclLaunchOptions
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="VamsExecutePointCloudLabelingPipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]

# The point cloud formats the container reads. The comparison is exact and case-insensitive.
ALLOWED_INPUT_FILE_EXTENSIONS = (".e57", ".las", ".laz", ".ply")
# A name carrying this suffix makes VAMS delete the base file's previews, so it is never an input.
PREVIEW_FILE_MARKER = ".previewFile."

# AWS Step Functions rejects a task failure whose `error` is over 256 characters or whose `cause` is over 32,768,
# and the failure it carried is lost. The error stays a short name; the text goes in `cause`.
ERROR_NAME_LIMIT = 256
CAUSE_LIMIT = 32768
REFUSED_ERROR_NAME = "PointCloudLabelingRefused"
FAILED_ERROR_NAME = "PointCloudLabelingPipelineError"


class LaunchRefused(ValueError):
    """The launch is refused before any compute starts; the message is for the person who launched it."""


def _bounded_error(name):
    return str(name or FAILED_ERROR_NAME)[:ERROR_NAME_LIMIT]


def _bounded_cause(text):
    text = str(text or "See AWS CloudWatch logs for the error cause.")
    marker = " ... [truncated]"
    return text if len(text) <= CAUSE_LIMIT else text[:CAUSE_LIMIT - len(marker)] + marker


def execute_pipeline(input_s3_asset_file_path, output_s3_asset_files_path, output_s3_asset_preview_path,
                     output_s3_asset_metadata_path, output_s3_asset_results_path,
                     inputOutput_s3_assetAuxiliary_files_path, asset_id, database_id,
                     input_metadata_s3_location, input_configuration_s3_location, external_task_token,
                     executing_userName, executing_requestContext, orchestration_event_prefix="",
                     input_bucket_region="", output_bucket_region="", input_version_id="",
                     input_asset=None, run_options=None, aux_preview_s3_path=""):

    input_asset = input_asset or {}
    messagePayload = {
        "inputS3AssetFilePath": input_s3_asset_file_path,
        "outputS3AssetFilesPath": output_s3_asset_files_path,
        "outputS3AssetPreviewPath": output_s3_asset_preview_path,
        "outputS3AssetMetadataPath": output_s3_asset_metadata_path,
        "outputS3AssetResultsPath": output_s3_asset_results_path,
        "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_path,
        "assetId": asset_id,
        "databaseId": database_id,
        "inputMetadataS3Location": input_metadata_s3_location,
        "inputConfigurationS3Location": input_configuration_s3_location,
        # The Regions of the input and output asset buckets, from the manifest (empty when a bucket
        # is in the deployment Region), so the Batch container signs its requests for each bucket
        # with a client for that bucket's Region.
        "inputBucketRegion": input_bucket_region,
        "outputBucketRegion": output_bucket_region,
        # The S3 version of the input file the run reads, from the manifest (empty reads the current object).
        "inputVersionId": input_version_id,
        # Where the input sits in its asset, from its manifest entry (empty without one): its
        # asset-relative path, whose folder is the output subfolder, and the asset root.
        "inputRelativePath": input_asset.get("relativePath") or "",
        "inputAssetRootS3Key": input_asset.get("assetRootS3Key") or "",
        "inputAssetRootBucket": input_asset.get("assetRootBucket") or "",
        # The run options this function validated; constructPipeline validates them again.
        "runOptions": run_options or {},
        # The input file's own auxiliary preview location from the manifest, where the container writes
        # the viewer tiles (empty without a manifest: no tiles).
        "auxPreviewS3Path": aux_preview_s3_path or "",
        "sfnExternalTaskToken": external_task_token,
        "executingUserName": executing_userName,
        "executingRequestContext": executing_requestContext,
        "orchestrationEventPrefix": orchestration_event_prefix,
    }

    # Invoke the pipeline open lambda
    logger.info("Invoking Open Pipeline Lambda")
    lambda_response = lambda_client.invoke(FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
                                           InvocationType='RequestResponse',
                                           Payload=json.dumps(messagePayload).encode('utf-8'))
    logger.info(f"Open Pipeline Lambda returned StatusCode {lambda_response.get('StatusCode')}"
                f" FunctionError {lambda_response.get('FunctionError')}")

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
    for the full taskTimeout when this lambda cannot start the pipeline. A refusal keeps its own
    short error name and its message as the cause; any other error carries its text as the cause.

    Never raises: the caller returns the original error, which is the one worth reading."""
    if not task_token:
        return
    name = REFUSED_ERROR_NAME if isinstance(error, (LaunchRefused, pclLaunchOptions.LaunchOptionsError)) \
        else FAILED_ERROR_NAME
    try:
        sfn_client.send_task_failure(
            taskToken=task_token,
            error=_bounded_error(name),
            cause=_bounded_cause(error)
        )
        logger.info("Sent task failure callback to Step Functions")
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {e}")


def check_input_file(resolved):
    """Refuse a launch whose input is not exactly one point cloud file this pipeline reads: one input,
    an exact extension from the allow-list, and not a preview file's name."""
    if not resolved.get('inputS3AssetFilePath'):
        raise LaunchRefused("This pipeline needs one point cloud file as its input, and the run has none.")
    bucket, key = manifestHelper.parse_s3_uri(resolved['inputS3AssetFilePath'])
    if not bucket or not key or key.endswith("/"):
        raise LaunchRefused("The input must be one point cloud file, not a folder.")
    name = key.rsplit("/", 1)[-1]
    extension = os.path.splitext(name)[1].lower()
    if extension not in ALLOWED_INPUT_FILE_EXTENSIONS:
        raise LaunchRefused(
            f"This pipeline reads {', '.join(ALLOWED_INPUT_FILE_EXTENSIONS)} files; "
            f"'{extension or 'no extension'}' is not supported.")
    if PREVIEW_FILE_MARKER in name:
        raise LaunchRefused("A preview file cannot be the input of this pipeline.")
    return bucket, key


def check_input_size(bucket, key, version_id, region, limit_bytes):
    """Refuse an input larger than the deployment's limit, before any compute starts. The size is read
    from a HeadObject at the run's recorded version; a version or object that no longer exists fails the
    run naming the file and version, never a fall back to the current object."""
    params = {"Bucket": bucket, "Key": key}
    if version_id:
        params["VersionId"] = version_id
    try:
        head = manifestHelper.s3_client_for_region(region).head_object(**params)
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code in ("404", "405", "NoSuchKey", "NoSuchVersion", "NotFound"):
            where = f" at version {version_id}" if version_id else ""
            raise LaunchRefused(
                f"The input file '{key.rsplit('/', 1)[-1]}'{where} could not be found. It may have been "
                "deleted after the run was started.")
        raise
    size = int(head.get("ContentLength", 0))
    if size > limit_bytes:
        raise LaunchRefused(
            f"The input file is {size:,} bytes, which is over this deployment's limit of {limit_bytes:,} "
            "bytes. Ask your deployment administrator to raise maxInputFileBytes, or use a smaller file.")
    return size


def lambda_handler(event, context):
    logger.info("Event", event=event)

    external_task_token = None

    try:
        # Parse request body (same pattern as the other task-token pipelines)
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

        # Capture the external task token before anything that can fail, so a refusal reaches it.
        if 'TaskToken' in data:
            external_task_token = data['TaskToken']
        else:
            raise Exception("VAMS Workflow TaskToken not found in pipeline input. Make sure to register this pipeline in VAMS as needing a task token callback.")

        executing_userName = data.get('executingUserName', '')
        executing_requestContext = data.get('executingRequestContext', '')

        # Resolve input/output locations from the workflow manifest (fallback to payload fields)
        resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)
        # Single input file per execution (SFN/manifest layer is multi-file-ready).
        manifestHelper.enforce_single_input_file(resolved)
        logger.info("Resolved pipeline inputs", manifestUsed=resolved['manifestUsed'])

        bucket, key = check_input_file(resolved)

        # The run options: the template's rendered body, checked against the allow-list and the ranges.
        input_configuration = manifestHelper.fetch_input_configuration(
            s3_client, resolved['inputConfigurationS3Location']) or {}
        run_options = pclLaunchOptions.parse_run_options(input_configuration)

        # Weights and size limit are the deployer's: from this function's environment only.
        pclLaunchOptions.require_weights_or_opt_in(run_options['architecture'], os.environ)
        check_input_size(bucket, key, resolved['inputVersionId'], resolved['inputBucketRegion'],
                         pclLaunchOptions.max_input_bytes(os.environ))

        # Starts execution of pipeline
        execute_pipeline(
            resolved['inputS3AssetFilePath'],
            resolved['outputS3AssetFilesPath'],
            resolved['outputS3AssetPreviewPath'],
            resolved['outputS3AssetMetadataPath'],
            resolved['outputS3AssetResultsPath'],
            resolved['inputOutputS3AssetAuxiliaryFilesPath'],
            resolved['assetId'],
            resolved['databaseId'],
            resolved['inputMetadataS3Location'],
            resolved['inputConfigurationS3Location'],
            external_task_token,
            executing_userName,
            executing_requestContext,
            resolved['orchestrationEventPrefix'],
            input_bucket_region=resolved['inputBucketRegion'],
            output_bucket_region=resolved['outputBucketRegion'],
            input_version_id=resolved['inputVersionId'],
            input_asset=(resolved['inputFiles'] or [None])[0],
            run_options=run_options,
            aux_preview_s3_path=resolved.get('auxPreviewS3Path', ''),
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
