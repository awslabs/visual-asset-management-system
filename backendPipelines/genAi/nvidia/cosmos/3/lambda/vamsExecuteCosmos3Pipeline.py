#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda Function to Call from within VAMS Pipeline and Workflows for Manual Execution.
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams.
Extracts COSMOS3_* metadata and MODEL_VARIANT/TASK_MODE inputParameters, then invokes openPipeline.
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

logger = safeLogger(service="VamsExecuteCosmos3Pipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]

INPUT_FILE_MODES = ("image2video", "video2video", "transfer", "reasoner")
# Variants whose pipeline can honor a metadata-driven transfer mode
TRANSFER_CAPABLE_VARIANTS = ("nano", "super")
# The reasoning-first registrations: their only mode is reasoning on the run's input file.
REASONING_VARIANTS = ("nano-reason", "edge-reason")
# Variants whose checkpoint consumes an input file whatever the task mode says.
INPUT_FILE_VARIANTS = ("super-image2video",) + REASONING_VARIANTS
# The reasoning prompt keys, in the order a reasoning run reads them: the Cosmos 3 key first, then the
# Cosmos Reason key, so metadata written for the Cosmos Reason pipeline keeps working on Cosmos 3.
REASONING_PROMPT_METADATA_KEYS = ("COSMOS3_PROMPT", "COSMOS_REASON_PROMPT")


def _extract_metadata_value(input_metadata, key, scopes):
    """Look up a metadata key across the given VAMS metadata scopes (assetMetadata/fileMetadata)."""
    if not input_metadata:
        return ""
    try:
        metadata_obj = json.loads(input_metadata) if isinstance(input_metadata, str) else input_metadata
        vams_metadata = metadata_obj.get("VAMS", {})
        for scope in scopes:
            scope_md = vams_metadata.get(scope, {})
            if isinstance(scope_md, dict) and scope_md.get(key):
                return scope_md.get(key)
    except Exception as e:
        logger.warning(f"Failed to extract {key} from metadata: {e}")
    return ""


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


_ENCODED_PATH_SYNTAX = re.compile(r"%(2e|2f|5c)", re.IGNORECASE)

NESTED_LOCATIONS_UNKNOWN = ("A control path is not available: VAMS could not list the assets stored inside the "
                            "run's asset. The asset location index may not be ready (run the assetLocationIndex "
                            "migration step), the read failed (run again), or more than 2,000 are stored there.")


def control_path_root_error(raw, root_bucket, root_key, nested_locations=None):
    """The reason a control video path cannot be read within the run's asset, or None.

    Each non-blank entry of the comma-aligned ``COSMOS3_CONTROL_PATH`` is an ``s3://bucket/key`` URI
    that must name the root's bucket and a key under the root (manifest entry 0) that no location of
    another asset stored inside the root holds (``nested_locations``, from the manifest's
    ``assetNestedLocations``; None when the run does not list them, and then no control path is
    available). A run whose entry names no asset root has no control path available. The container
    checks again before any model fetch.
    """
    entries = raw.split(",") if isinstance(raw, str) else [raw]
    values = [str(entry or "").strip() for entry in entries]
    if not any(values):
        return None
    root_bucket = (root_bucket or "").strip()
    root = (root_key or "").strip().lstrip("/")
    if not root_bucket or not root.strip("/"):
        return "A control path is not available on a step whose input file has no asset root."
    root = root.rstrip("/") + "/"
    if "//" in root or any(part in (".", "..") for part in root.split("/")[:-1]):
        return "A control path is not available on a step whose input file has no asset root."
    for index, value in enumerate(values):
        if not value:
            continue
        label = f"cosmosControlPath (entry {index + 1})"
        message = f"{label} must name a file within the run's asset"
        if not value.startswith("s3://") or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
            return message
        bucket, _, key = value[len("s3://"):].partition("/")
        if "?" in key or "#" in key or "\\" in key or _ENCODED_PATH_SYNTAX.search(key):
            return message
        if (not key or key.endswith("/") or key.startswith("/") or "//" in key
                or any(part in (".", "..") for part in key.split("/"))):
            return message
        if bucket != root_bucket or not key.startswith(root) or len(key) == len(root):
            return message
        if nested_locations is None:
            return NESTED_LOCATIONS_UNKNOWN
        if held_by_nested(nested_locations, key):
            return message
    return None


def resolve_reasoning_prompt(input_parameters, input_metadata):
    """The prompt of a reasoning run: the template's PROMPT tag, then file metadata, then asset
    metadata, each scope reading COSMOS3_PROMPT before COSMOS_REASON_PROMPT. "" when none is set; the
    container then uses the Cosmos Reason default for the input kind.
    """
    value = manifestHelper.resolve_input_setting(
        input_parameters, None, ("PROMPT", "prompt"), "", metadata_scopes=())
    if value:
        return value
    for scope in ("fileMetadata", "assetMetadata"):
        for key in REASONING_PROMPT_METADATA_KEYS:
            value = manifestHelper.resolve_input_setting(
                {}, input_metadata, (), key, metadata_scopes=(scope,))
            if value:
                return value
    return ""


def execute_pipeline(payload):
    logger.info("Invoking openPipeline Lambda .........")
    lambda_response = lambda_client.invoke(
        FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
        InvocationType='RequestResponse',
        Payload=json.dumps(payload).encode('utf-8'),
    )
    logger.info(lambda_response)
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
        if not event.get('body'):
            return {'statusCode': 400, 'body': json.dumps({"message": 'Request body is required'})}
        data = json.loads(event['body']) if isinstance(event['body'], str) else event['body']

        if 'TaskToken' not in data:
            raise Exception("VAMS Workflow TaskToken not found in pipeline input. Register this pipeline as needing a task token callback.")
        external_task_token = data['TaskToken']

        # Resolve input/output locations from the workflow manifest (legacy-payload fallback).
        # The manifest is read once: it carries the inputs and the asset's nested locations.
        manifest = manifestHelper.fetch_manifest(s3_client, manifestHelper.manifest_location(data))
        resolved = manifestHelper.resolve_inputs(data, manifest)
        # Single input file per execution today (SFN/manifest layer is multi-file-ready).
        manifestHelper.enforce_single_input_file(resolved)
        logger.info(f"Resolved pipeline inputs (manifestUsed={resolved['manifestUsed']}): {resolved}")

        # Read metadata + input-configuration CONTENT from S3 (locations travel, content does not);
        # inline fields remain a fallback for direct/local invocations. The COSMOS3_* extraction
        # below stays at this boundary; only the S3 locations are forwarded to the container.
        # The metadata file is the grouped-by-asset envelope, projected onto the legacy
        # {"VAMS": {...}} view for this run's subject that the scopes below read: its input file, or —
        # in the no-input-file modes — the envelope's first metadata-source asset.
        input_metadata = manifestHelper.run_vams_view(
            manifestHelper.fetch_metadata(s3_client, resolved['inputMetadataS3Location']), resolved) \
            or data.get('inputMetadata', '')
        input_parameters = manifestHelper.fetch_input_configuration(s3_client, resolved['inputConfigurationS3Location']) \
            or data.get('inputParameters', '')

        # Variant + task mode come from inputParameters (set at registration)
        model_variant = "nano"
        task_mode = ""
        try:
            params = json.loads(input_parameters) if isinstance(input_parameters, str) else (input_parameters or {})
            model_variant = params.get("MODEL_VARIANT", "nano") or "nano"
            task_mode = params.get("TASK_MODE", "") or ""
        except Exception as e:
            logger.warning(f"Failed to parse inputParameters: {e}")

        # A COSMOS3_TASK_MODE metadata value can switch the pipeline into a
        # different mode per run (notably "transfer"). It is read from both
        # scopes since it may be set before we know the final scope. Transfer is
        # only honored on the general-purpose omni variants (nano, super).
        mode_override = _extract_metadata_value(
            input_metadata, "COSMOS3_TASK_MODE", ("fileMetadata", "assetMetadata")
        )
        if mode_override and model_variant in REASONING_VARIANTS:
            logger.warning(
                f"COSMOS3_TASK_MODE={mode_override} ignored for variant '{model_variant}', which only reasons")
        elif mode_override:
            if mode_override == "transfer" and model_variant not in TRANSFER_CAPABLE_VARIANTS:
                logger.warning(
                    f"COSMOS3_TASK_MODE=transfer ignored for variant '{model_variant}' "
                    f"(only {TRANSFER_CAPABLE_VARIANTS} support transfer)"
                )
            else:
                task_mode = mode_override
                logger.info(f"COSMOS3_TASK_MODE metadata overrode task mode to: {task_mode}")

        # Every generation setting resolves CONFIG-FIRST with an asset-metadata fallback (see
        # manifestHelper.resolve_input_setting): what the operator supplied on the execute screen — a
        # template's dynamic tag — wins, and a blank field falls back to a standing value on the asset.
        # Only assetMetadata is consulted: these settings describe the RUN, not one file, and a workflow
        # may select many files. An input-file mode additionally honours per-FILE metadata, since there
        # the setting can legitimately belong to the file being converted.
        if model_variant in REASONING_VARIANTS:
            task_mode = "reasoner"
        needs_input = task_mode in INPUT_FILE_MODES or model_variant in INPUT_FILE_VARIANTS
        scopes = ("fileMetadata", "assetMetadata") if needs_input else ("assetMetadata",)

        def _setting(config_keys, metadata_key):
            return manifestHelper.resolve_input_setting(
                input_parameters, input_metadata, config_keys, metadata_key,
                metadata_scopes=scopes)

        if task_mode == "reasoner":
            cosmos_prompt = resolve_reasoning_prompt(input_parameters, input_metadata)
        else:
            cosmos_prompt = _setting(("PROMPT", "prompt"), "COSMOS3_PROMPT")
        cosmos_negative_prompt = _setting(
            ("NEGATIVE_PROMPT", "negativePrompt"), "COSMOS3_NEGATIVE_PROMPT")
        cosmos_seed = _setting(("SEED", "seed"), "COSMOS3_SEED")
        cosmos_guidance = _setting(("GUIDANCE", "guidance"), "COSMOS3_GUIDANCE")
        cosmos_num_frames = _setting(("NUM_FRAMES", "numFrames"), "COSMOS3_NUM_FRAMES")

        # Control-signal transfer fields (only meaningful when task_mode == "transfer")
        cosmos_control_type = _setting(("CONTROL_TYPE", "controlType"), "COSMOS3_CONTROL_TYPE")
        cosmos_control_path = _setting(("CONTROL_PATH", "controlPath"), "COSMOS3_CONTROL_PATH")
        cosmos_control_weight = _setting(
            ("CONTROL_WEIGHT", "controlWeight"), "COSMOS3_CONTROL_WEIGHT")
        cosmos_control_guidance = _setting(
            ("CONTROL_GUIDANCE", "controlGuidance"), "COSMOS3_CONTROL_GUIDANCE")

        first_input = (resolved['inputFiles'] or [{}])[0] or {}
        payload = {
            "modelVariant": model_variant,
            "taskMode": task_mode,
            "inputS3AssetFilePath": resolved['inputS3AssetFilePath'],
            "outputS3AssetFilesPath": resolved['outputS3AssetFilesPath'],
            "outputS3AssetPreviewPath": resolved['outputS3AssetPreviewPath'],
            "outputS3AssetMetadataPath": resolved['outputS3AssetMetadataPath'],
            "inputOutputS3AssetAuxiliaryFilesPath": resolved['inputOutputS3AssetAuxiliaryFilesPath'],
            # Metadata + input-configuration S3 LOCATIONS travel onward (never the inline content);
            # the container reads them from S3 as needed.
            "inputMetadataS3Location": resolved['inputMetadataS3Location'],
            "inputConfigurationS3Location": resolved['inputConfigurationS3Location'],
            "orchestrationEventPrefix": resolved['orchestrationEventPrefix'],
            "sfnExternalTaskToken": external_task_token,
            "executingUserName": data.get('executingUserName', ''),
            "executingRequestContext": data.get('executingRequestContext', ''),
            "assetId": resolved['assetId'],
            "databaseId": resolved['databaseId'],
            # The Regions of the input and output asset buckets, from the manifest (empty when a bucket
            # is in the deployment Region), so the Batch container addresses each bucket in its Region.
            "inputBucketRegion": resolved['inputBucketRegion'],
            # The S3 version the run reads its input at, recorded at launch; "" reads the
            # current object.
            "inputVersionId": resolved['inputVersionId'],
            # Where the input sits in its asset, from its manifest entry (empty without one): its
            # asset-relative path, whose folder is the output subfolder, and the asset root.
            "inputRelativePath": first_input.get('relativePath') or "",
            "inputAssetRootS3Key": first_input.get('assetRootS3Key') or "",
            "inputAssetRootBucket": first_input.get('assetRootBucket') or "",
            # The step's manifest, from which the container reads the asset's nested locations.
            "inputManifestS3Location": manifestHelper.manifest_location(data),
            "outputBucketRegion": resolved['outputBucketRegion'],
            "cosmosPrompt": cosmos_prompt,
            "cosmosNegativePrompt": cosmos_negative_prompt,
            "cosmosSeed": cosmos_seed,
            "cosmosGuidance": cosmos_guidance,
            "cosmosNumFrames": cosmos_num_frames,
            "cosmosControlType": cosmos_control_type,
            "cosmosControlPath": cosmos_control_path,
            "cosmosControlWeight": cosmos_control_weight,
            "cosmosControlGuidance": cosmos_control_guidance,
        }

        if task_mode == "transfer" and model_variant in TRANSFER_CAPABLE_VARIANTS:
            # The nested locations come only from the manifest VAMS wrote for this step.
            nested_locations = None
            if str(cosmos_control_path or "").replace(",", "").strip():
                nested_locations = nested_locations_of_root(
                    manifest,
                    payload["inputAssetRootBucket"], payload["inputAssetRootS3Key"])
            control_error = control_path_root_error(
                cosmos_control_path, payload["inputAssetRootBucket"], payload["inputAssetRootS3Key"],
                nested_locations)
            if control_error:
                raise ValueError(control_error)

        execute_pipeline(payload)
        return {'statusCode': 200, 'body': 'Success'}
    except Exception as e:
        logger.exception(e)
        if external_task_token:
            try:
                sfn_client.send_task_failure(
                    taskToken=external_task_token,
                    error="Cosmos3PipelineError",
                    cause=str(e)[:256],
                )
            except Exception as sfn_err:
                logger.error(f"Failed to send task failure callback: {sfn_err}")
        return {'statusCode': 500, 'body': json.dumps({"message": str(e)})}
