#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda Function to Call from within VAMS Pipeline and Workflows for Manual Execution
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams.
This handler executes the Cosmos Transfer pipeline by extracting metadata keys
COSMOS_TRANSFER_PROMPT, COSMOS_TRANSFER_CONTROL_TYPE, and COSMOS_TRANSFER_CONTROL_PATH
from file metadata and invoking the openPipeline Lambda.
"""
import os
import re
import boto3
import json
from typing import Optional
from customLogging.logger import safeLogger
import manifestHelper
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})


logger = safeLogger(service="VamsExecuteCosmosTransferPipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]

# The control input is a file of the run's asset, named relative to the asset root.
MAX_CONTROL_PATH_LENGTH = 1024
_CONTROL_PATH_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_PATH_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
CONTROL_PATH_RULE = (
    "The control path must name a file in the asset, relative to the asset root: no URI scheme, "
    f"backslash, control character, or '.', '..' or empty path segment, at most {MAX_CONTROL_PATH_LENGTH} "
    "characters")


NO_ASSET_ROOT_RULE = "A control path is not available on a step whose input file an earlier step produced."
NESTED_CONTROL_PATH_RULE = ("The control path must name a file of the run's asset, not of an asset stored "
                            "inside its folder.")
NESTED_LOCATIONS_UNKNOWN = ("A control path is not available: VAMS could not list the assets stored inside the "
                            "run's asset. The asset location index may not be ready (run the assetLocationIndex "
                            "migration step), the read failed (run again), or more than 2,000 are stored there.")


# The preview file marker, `{file}.previewFile.{ext}` (the backend's `s3PathPatterns`).
PREVIEW_FILE_PATTERN = ".previewFile."


# `normalize_location`, `_is_preview_of` and `contains` repeat the backend's location rule
# (`common/assetLocations.py`), because pipeline code cannot import `backend/`;
# `backendPipelines/tests/test_cosmos_control_location_rule_matches_core.py` holds them to it.
def normalize_location(key: Optional[str]) -> str:
    """The location key in its stored S3 form: no leading ``/``; empty for no location."""
    return (key or "").lstrip("/")


def _is_preview_of(base_key: str, object_key: str) -> bool:
    """Whether ``object_key`` is ``{base_key}.previewFile.{ext}``, a preview directly beside the base key."""
    stem = base_key + PREVIEW_FILE_PATTERN
    if not object_key.startswith(stem):
        return False
    extension = object_key[len(stem):]
    return bool(extension) and "/" not in extension


def contains(location: Optional[str], object_key: Optional[str]) -> bool:
    """Whether an S3 object key belongs to an asset location.

    A folder location contains every key that starts with it, the folder marker
    itself included. A single-file location contains its own key, every key under
    ``{file key}/`` and its own previews. An empty location contains nothing.
    """
    loc = normalize_location(location)
    if not loc or not object_key:
        return False
    if loc.endswith("/"):
        return object_key.startswith(loc)
    return object_key == loc or object_key.startswith(loc + "/") or _is_preview_of(loc, object_key)


def nested_locations_of_root(manifest, bucket, root):
    """The stored locations of other assets nested in the run asset's location (``root`` in ``bucket``),
    from the manifest's ``assetNestedLocations``, which VAMS writes when the execution starts: ``[]`` when
    none are. None when the manifest does not say (no such field, or a record VAMS could not complete), so
    a file of the asset named by a run setting cannot be shown to be the asset's own."""
    records = manifest.get("assetNestedLocations") if isinstance(manifest, dict) else None
    if not isinstance(records, list) or not bucket or not normalize_location(root):
        return None
    root = normalize_location(root)
    for record in records:
        if (isinstance(record, dict) and record.get("bucket") == bucket
                and normalize_location(record.get("assetRootS3Key")) == root):
            locations = record.get("locations")
            if not isinstance(locations, list) or not all(isinstance(loc, str) for loc in locations):
                return None
            return locations
    return []


def held_by_nested(nested_locations, object_key) -> bool:
    """Whether a location of another asset nested in the run asset's holds ``object_key``: the key is
    that asset's file."""
    return any(contains(location, object_key) for location in nested_locations or ())


def normalize_control_path(value) -> str:
    """The control input path as a file path relative to the asset root (a leading ``/`` names the
    asset root, as asset file paths do), or ``""`` when the run names none. A value that is not such a
    path raises ``ValueError``: the run asked for that file, so it fails before its job is scheduled
    rather than running without it."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if not isinstance(value, str):
        raise ValueError(CONTROL_PATH_RULE)
    path = value.strip()
    if (len(path) > MAX_CONTROL_PATH_LENGTH or _CONTROL_PATH_CONTROL_CHARACTERS.search(path)
            or "\\" in path or _CONTROL_PATH_SCHEME.match(path)):
        raise ValueError(CONTROL_PATH_RULE)
    segments = path.lstrip("/").split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise ValueError(CONTROL_PATH_RULE)
    return "/".join(segments)


def execute_pipeline(input_s3_asset_file_path, output_s3_asset_files_path, output_s3_asset_preview_path,
                      output_s3_asset_metadata_path, inputOutput_s3_assetAuxiliary_files_path,
                      input_metadata_s3_location, input_configuration_s3_location, orchestration_event_prefix,
                      external_task_token, executing_userName, executing_requestContext,
                      asset_id, database_id, cosmos_prompt, control_type, control_path,
                      input_bucket_region="", output_bucket_region="", input_version_id="",
                      input_asset=None, input_manifest_s3_location=""):
    """
    Execute the Cosmos Transfer pipeline by invoking the openPipeline Lambda.
    Transfer requires an input file path (source video) and optionally a control signal.
    """

    # Create the object message to be sent
    messagePayload = {
        "modelType": "transfer",
        "inputS3AssetFilePath": input_s3_asset_file_path,
        "outputS3AssetFilesPath": output_s3_asset_files_path,
        "outputS3AssetPreviewPath": output_s3_asset_preview_path,
        "outputS3AssetMetadataPath": output_s3_asset_metadata_path,
        "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_path,
        "inputMetadataS3Location": input_metadata_s3_location,
        "inputConfigurationS3Location": input_configuration_s3_location,
        "orchestrationEventPrefix": orchestration_event_prefix,
        "sfnExternalTaskToken": external_task_token,
        "executingUserName": executing_userName,
        "executingRequestContext": executing_requestContext,
        "assetId": asset_id,
        "databaseId": database_id,
        # The Regions of the input and output asset buckets, from the manifest (empty when a bucket
        # is in the deployment Region), so the Batch container addresses each bucket in its Region.
        "inputBucketRegion": input_bucket_region,
        # The S3 version the run reads its input at, recorded at launch; "" reads the current object.
        "inputVersionId": input_version_id,
        # Where the input sits in its asset, from its manifest entry (empty without one): its
        # asset-relative path, whose folder is the output subfolder, and the asset root.
        "inputRelativePath": (input_asset or {}).get("relativePath") or "",
        "inputAssetRootS3Key": (input_asset or {}).get("assetRootS3Key") or "",
        "inputAssetRootBucket": (input_asset or {}).get("assetRootBucket") or "",
        # The step's manifest, from which the container reads the asset's nested locations.
        "inputManifestS3Location": input_manifest_s3_location,
        "outputBucketRegion": output_bucket_region,
        "cosmosPrompt": cosmos_prompt,
        "controlType": control_type,
        "controlPath": control_path
    }

    # Invoke the pipeline open pipeline lambda
    logger.info("Invoking openPipeline Lambda .........")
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


def lambda_handler(event, context):
    logger.info(event)

    external_task_token = None

    try:
        # Parse request body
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

        # Resolve inputs from the manifest (preferred) or legacy payload fields (fallback)
        # The manifest is read once: it carries the inputs and the asset's nested locations.
        manifest = manifestHelper.fetch_manifest(s3_client, manifestHelper.manifest_location(data))
        resolved = manifestHelper.resolve_inputs(data, manifest)
        # Single input file per execution today (SFN/manifest layer is multi-file-ready).
        manifestHelper.enforce_single_input_file(resolved)

        # Read metadata + input configuration content from S3 (locations travel, content does not).
        # The metadata file is the grouped-by-asset envelope, projected onto the legacy
        # {"VAMS": {...}} view for this run's subject that the scopes below read
        # (manifestHelper.run_vams_view).
        input_metadata = manifestHelper.run_vams_view(
            manifestHelper.fetch_metadata(s3_client, resolved['inputMetadataS3Location']), resolved)
        if not input_metadata:
            input_metadata = data.get('inputMetadata', '')
        input_parameters = manifestHelper.fetch_input_configuration(s3_client, resolved['inputConfigurationS3Location'])
        if not input_parameters:
            input_parameters = data.get('inputParameters', '')

        # Transfer settings resolve CONFIG-FIRST with a metadata fallback
        # (manifestHelper.resolve_input_setting): what the operator supplied on the execute screen as a
        # template dynamic tag wins, and a blank field falls back to a standing value saved on the
        # asset/file. This pipeline converts ONE file per run, so per-FILE metadata is honoured before
        # the asset's.
        _scopes = ("fileMetadata", "assetMetadata")

        def _setting(config_keys, metadata_key, default=""):
            value = manifestHelper.resolve_input_setting(
                input_parameters, input_metadata, config_keys, metadata_key,
                metadata_scopes=_scopes)
            return value if value != "" else default

        cosmos_prompt = _setting(("PROMPT", "prompt"), "COSMOS_TRANSFER_PROMPT")
        control_type = _setting(
            ("CONTROL_TYPE", "controlType"), "COSMOS_TRANSFER_CONTROL_TYPE", default="edge")
        control_path = normalize_control_path(
            _setting(("CONTROL_PATH", "controlPath"), "COSMOS_TRANSFER_CONTROL_PATH"))
        logger.info(
            f"Resolved transfer settings: controlType={control_type} "
            f"promptSupplied={bool(cosmos_prompt)} controlPathSupplied={bool(control_path)}")

        # A control path is read within the asset root of the first input's manifest entry; without
        # one nothing is read, so the run fails here and no GPU job is scheduled.
        first_input = (resolved['inputFiles'] or [None])[0] or {}
        if control_path and not (first_input.get('assetRootS3Key') or "").strip("/ "):
            raise ValueError(NO_ASSET_ROOT_RULE)
        if control_path:
            # The nested locations come only from the manifest VAMS wrote for this step.
            root = normalize_location(first_input.get('assetRootS3Key'))
            nested_locations = nested_locations_of_root(
                manifest,
                first_input.get('assetRootBucket') or first_input.get('bucket') or "", root)
            if nested_locations is None:
                raise ValueError(NESTED_LOCATIONS_UNKNOWN)
            if held_by_nested(nested_locations, (root if root.endswith("/") else root + "/") + control_path):
                raise ValueError(NESTED_CONTROL_PATH_RULE)

        # Prompt is optional for Transfer - default to generic prompt
        if not cosmos_prompt:
            cosmos_prompt = "Transform the video"
            logger.info(f"No COSMOS_TRANSFER_PROMPT found - using default: {cosmos_prompt}")

        # Get Executing username
        executing_userName = data.get('executingUserName', '')

        # Get Executing requestContext
        executing_requestContext = data.get('executingRequestContext', '')

        # Starts execution of pipeline
        execute_pipeline(
            resolved['inputS3AssetFilePath'],
            resolved['outputS3AssetFilesPath'],
            resolved['outputS3AssetPreviewPath'],
            resolved['outputS3AssetMetadataPath'],
            resolved['inputOutputS3AssetAuxiliaryFilesPath'],
            resolved['inputMetadataS3Location'],
            resolved['inputConfigurationS3Location'],
            resolved['orchestrationEventPrefix'],
            external_task_token,
            executing_userName,
            executing_requestContext,
            resolved['assetId'],
            resolved['databaseId'],
            cosmos_prompt,
            control_type,
            control_path,
            input_bucket_region=resolved['inputBucketRegion'],
            input_version_id=resolved['inputVersionId'],
            input_asset=(resolved['inputFiles'] or [None])[0],
            output_bucket_region=resolved['outputBucketRegion'],
            input_manifest_s3_location=manifestHelper.manifest_location(data),
        )

        return {
            'statusCode': 200,
            'body': 'Success'
        }
    except Exception as e:
        logger.exception(e)
        # Send task failure to Step Functions so the workflow fails instead of hanging
        if external_task_token:
            try:
                sfn_client.send_task_failure(
                    taskToken=external_task_token,
                    error="CosmosTransferPipelineError",
                    cause=str(e)[:256]
                )
                logger.info("Sent task failure callback to Step Functions")
            except Exception as sfn_err:
                logger.error(f"Failed to send task failure callback: {sfn_err}")
        return {
            'statusCode': 500,
            'body': json.dumps({"message": str(e)})
        }
