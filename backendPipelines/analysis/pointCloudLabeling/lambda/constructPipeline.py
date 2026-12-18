#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import json
import os
import boto3
from customLogging.logger import safeLogger
import pclLaunchOptions
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="ConstructPipeline-PointCloudLabeling")
sfn = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)

STAGE_TYPE = "POINT_CLOUD_LABELING"
# Entry point of the container image: the VAMS package, started as a module. The definition is its one argument.
CONTAINER_COMMAND = ["python", "-m", "vams_pointcloud_labeling"]

# AWS Step Functions rejects a task failure whose `error` is over 256 characters or whose `cause` is over 32,768,
# and the failure it carried is lost. The error stays a short name; the text goes in `cause`.
ERROR_NAME_LIMIT = 256
CAUSE_LIMIT = 32768


def _bounded_error(name):
    return str(name or "PointCloudLabelingFailed")[:ERROR_NAME_LIMIT]


def _bounded_cause(text):
    text = str(text or "See AWS CloudWatch logs for the error cause.")
    marker = " ... [truncated]"
    return text if len(text) <= CAUSE_LIMIT else text[:CAUSE_LIMIT - len(marker)] + marker


def abort_external_workflow(error, task_token):
    """Fail the VAMS workflow's waitForCallback task token so a failure here does not leave the
    pipeline task waiting for its full taskTimeout. This task is the first state of the pipeline's
    state machine, so nothing further downstream can report on the token.

    Never raises: the caller re-raises the original error, which is the one worth reading."""
    if not task_token:
        return
    try:
        sfn.send_task_failure(
            taskToken=task_token,
            error=_bounded_error("PointCloudLabelingPipelineError"),
            cause=_bounded_cause(error)
        )
        logger.info("Sent task failure callback to Step Functions")
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {e}")


def lambda_handler(event, context):
    """
    ConstructPipeline
    Builds pipeline input definition to run the Batch application
    """

    logger.info("Event", event=event)

    try:
        job_name = event.get("jobName")
        definition = construct_point_cloud_labeling_definition(event, os.environ)
        # The definition names the weights' location and the run options, never the weights themselves
        # or any credential; the task token is left out of the log line.
        logger.info("Definition", definition={k: v for k, v in definition.items() if k != "externalSfnTaskToken"})
    except Exception as e:
        logger.exception(e)
        abort_external_workflow(e, event.get('externalSfnTaskToken', ''))
        raise

    return {
        "jobName": job_name,
        "currentStageType": definition["stages"][0]["type"],
        "definition": CONTAINER_COMMAND + [json.dumps(definition)],
        # Forward the metadata + input-configuration S3 locations, not their content
        "inputMetadataS3Location": event.get("inputMetadataS3Location", ""),
        "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
        "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
        "status": "STARTING"
    }


def bucket_regions(event) -> dict:
    """Bucket name -> Region for the asset buckets this job reads and writes, from the Regions the
    vamsExecute Lambda resolved from the manifest. The container signs each bucket's requests with a
    client for that Region. A bucket in the deployment Region (an empty Region, or an event from an
    older Lambda) is left out: requests for it use the container's default client, as do the
    auxiliary bucket's."""
    regions = {}
    for path_key, region_key in (("inputS3AssetFilePath", "inputBucketRegion"),
                                 ("outputS3AssetFilesPath", "outputBucketRegion")):
        uri, region = event.get(path_key) or "", event.get(region_key) or ""
        if uri.startswith("s3://") and region:
            regions[uri[len("s3://"):].split("/", 1)[0]] = region
    return regions


def _split_s3_uri(field_name, s3_uri):
    """The bucket and key of an 's3://bucket/key' location, named by the payload field it came from.

    Raises rather than unpacking short, so a payload whose path field is absent or carries no key
    reports which field was empty instead of a bare 'not enough values to unpack'."""
    bucket, _, key = (s3_uri or "").replace("s3://", "").partition("/")
    if not bucket or not key:
        raise ValueError(f"{field_name} is not an s3://bucket/key location: '{s3_uri}'")
    return bucket, key


def _output_location(uri):
    """The bucket and folder of an optional output location, both empty when the path was not supplied."""
    if not uri:
        return "", ""
    bucket, _, key = uri.replace("s3://", "").partition("/")
    return bucket, key


def input_asset(event) -> dict:
    """Where the input sits in its asset, from the manifest entry the launch resolved: its asset-relative
    path (kept exactly as the manifest has it, empty segments included), the asset root key and its bucket."""
    return {
        "relativePath": event.get("inputRelativePath") or "",
        "assetRootS3Key": event.get("inputAssetRootS3Key") or "",
        "assetRootBucket": event.get("inputAssetRootBucket") or "",
    }


def execution_ids(orchestration_event_prefix):
    """The workflow execution id and pipeline execution id in the orchestration event prefix
    (``<source>.execution.<executionId>.pipeline.<pipelineExecutionId>``), each ``""`` when absent."""
    head, marker, pipeline_execution_id = (orchestration_event_prefix or "").rpartition(".pipeline.")
    if not marker:
        return "", ""
    _, marker, workflow_execution_id = head.rpartition(".execution.")
    return (workflow_execution_id if marker else ""), pipeline_execution_id


def construct_point_cloud_labeling_definition(event, environ=None) -> dict:
    """The container definition for one run.

    Run options are the ones vamsExecute validated, validated again here against the same allow-list, so
    an event cannot carry a setting the container was never meant to see. Weights come only from the
    deployer's environment (``PCL_WEIGHTS_JSON``), never from the event. Segmentation is off in every case,
    including a run on the published research checkpoints."""
    environ = os.environ if environ is None else environ

    input_bucket, input_key = _split_s3_uri('inputS3AssetFilePath', event.get('inputS3AssetFilePath'))
    output_bucket, output_key = _split_s3_uri('outputS3AssetFilesPath', event.get('outputS3AssetFilesPath'))
    aux_bucket, aux_key = _split_s3_uri(
        'inputOutputS3AssetAuxiliaryFilesPath', event.get('inputOutputS3AssetAuxiliaryFilesPath'))
    metadata_bucket, metadata_dir = _output_location(event.get('outputS3AssetMetadataPath', ''))
    results_bucket, results_dir = _output_location(event.get('outputS3AssetResultsPath', ''))

    # Only the validated run options are carried; `runOptions` of the event is a request, not a definition.
    run_options = pclLaunchOptions.parse_run_options(event.get("runOptions") or {})
    options = {
        "architecture": run_options["architecture"],
        "confidence": run_options["confidence"],
        "coordFrame": run_options["coordFrame"],
        "downsampleVoxelM": run_options["downsampleVoxelM"],
        "maxPoints": run_options["maxPoints"],
        "useColor": run_options["useColor"],
        "useIntensity": run_options["useIntensity"],
        "viewerTiles": run_options["viewerTiles"],
        "segmentation": False,
    }

    weights = pclLaunchOptions.require_weights_or_opt_in(options["architecture"], environ)
    workflow_execution_id, pipeline_execution_id = execution_ids(event.get("orchestrationEventPrefix", ""))

    _, extension = os.path.splitext(input_key)

    stage = {
        "type": STAGE_TYPE,
        "inputFile": {
            "bucketName": input_bucket,
            "objectKey": input_key,
            "fileExtension": extension,
            # The S3 version the container reads the input at. Written only when there is one, so a
            # no-version run reads the current object with the call it always made.
            **({"versionId": event["inputVersionId"]} if event.get("inputVersionId") else {}),
        },
        # The detections sidecar goes under the files path, the attribute file under the metadata path and
        # a failure note under the results path. Each is appended to as-is, with the input's relative subfolder.
        "outputFiles": {
            "bucketName": output_bucket,
            "objectDir": output_key if output_key.endswith('/') else output_key + '/',
        },
        "outputMetadata": {
            "bucketName": metadata_bucket,
            "objectDir": metadata_dir,
        },
        "outputResults": {
            "bucketName": results_bucket,
            "objectDir": results_dir,
        },
        "temporaryFiles": {
            "bucketName": aux_bucket,
            "objectDir": aux_key if aux_key.endswith('/') else aux_key + '/',
        },
    }

    # Where the container writes the viewer tiles: this input file's own preview folder in the auxiliary
    # bucket, from the manifest and checked against this input file. Absent when the launch carried no usable location, and then no tiles are written.
    tiles_location = pclLaunchOptions.viewer_tiles_location(
        event.get("auxPreviewS3Path", ""), event.get("databaseId", ""), input_key, input_bucket,
        event.get("inputAssetRootBucket", ""))
    if event.get("auxPreviewS3Path") and not tiles_location:
        logger.info("The preview location is not this input file's own viewer tile folder; no viewer tiles")

    return {
        "definitionVersion": pclLaunchOptions.DEFINITION_VERSION,
        "jobName": event.get("jobName"),
        "assetId": event.get("assetId", ""),
        "databaseId": event.get("databaseId", ""),
        "workflowExecutionId": workflow_execution_id,
        "pipelineExecutionId": pipeline_execution_id,
        "stages": [stage],
        "inputAsset": input_asset(event),
        **({"viewerTiles": {"bucketName": tiles_location[0], "objectDir": tiles_location[1]}}
           if tiles_location else {}),
        "bucketRegions": bucket_regions(event),
        "options": options,
        # The deployer's weights entry (bucket, key, SHA-256, version), or null when the run uses the
        # published research checkpoints under the deployer's non-commercial opt-in.
        "weights": weights,
        "allowNonCommercial": pclLaunchOptions.deployer_flag(environ, "PCL_ALLOW_NONCOMMERCIAL"),
        "maxInputFileBytes": pclLaunchOptions.max_input_bytes(environ),
        # Metadata + input-configuration S3 locations travel with the definition, not their content
        "inputMetadataS3Location": event.get("inputMetadataS3Location", ""),
        "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
        "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
    }
