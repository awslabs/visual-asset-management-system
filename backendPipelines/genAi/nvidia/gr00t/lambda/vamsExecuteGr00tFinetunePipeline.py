#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda Function to Call from within VAMS Pipeline and Workflows for Manual Execution.
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams.
This handler executes the Gr00t Fine-Tuning pipeline by extracting training configuration
from asset metadata and invoking the openPipeline Lambda.

Operates at the asset level (not file level). Downloads the entire asset for training.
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


logger = safeLogger(service="VamsExecuteGr00tFinetunePipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]

# The HuggingFace owners a base model may be pulled from. The container hands baseModelPath to
# from_pretrained, which downloads the named repository into the shared EFS HuggingFace cache that
# every later run restores from, so the owner set is the trust boundary: NVIDIA's own GR00T releases.
# A deployment with its own mirror or internal base adds owners through
# GR00T_ADDITIONAL_BASE_MODEL_OWNERS (comma-separated); the list is additive, so 'nvidia' and locally
# available models are always usable.
ALLOWED_BASE_MODEL_OWNERS = ("nvidia",)
ADDITIONAL_BASE_MODEL_OWNERS_ENV = "GR00T_ADDITIONAL_BASE_MODEL_OWNERS"

# One segment of a repository id or of a local model path, matched in full: '..', an empty segment,
# whitespace and URL/shell punctuation are all outside it, so a value cannot traverse out of the path
# it names.
_MODEL_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


def allowed_base_model_owners():
    """The allowlisted HuggingFace owners, lowercased, including any the deployment adds by
    environment. Malformed entries are ignored rather than widening the list to an unusable value."""
    owners = [owner.lower() for owner in ALLOWED_BASE_MODEL_OWNERS]
    for entry in os.environ.get(ADDITIONAL_BASE_MODEL_OWNERS_ENV, "").split(","):
        owner = entry.strip().lower()
        if owner and _MODEL_PATH_SEGMENT.fullmatch(owner) and owner not in owners:
            owners.append(owner)
    return tuple(owners)


# Which GR00T model this deployment of the function launches: the job definition and image it hands the run to.
# Set to N1.7 by the CDK construct (gr00tFinetuneFunctions.ts): GR00T N1.7 is the only model VAMS deploys since v2.8.0,
# which removed the GR00T N1.5 pipeline. Unset selects the N1.5 rules the function had before; no deployed function
# runs with it unset.
MODEL_VERSION_ENV = "GR00T_MODEL_VERSION"
MODEL_VERSION_N1_5 = "N1.5"
MODEL_VERSION_N1_7 = "N1.7"

# GR00T N1.7's embodiment tags (Isaac-GR00T gr00t.data.embodiment_tags.EmbodimentTag at the image's commit): member
# name and value, either accepted case-insensitively as upstream's EmbodimentTag.resolve does. Twin of
# ../containerN1.7/n1_7_profile.py (the image build checks that copy against the clone, and
# backendPipelines/tests/test_gr00t_n1_7_profile_twins.py holds this one equal to it).
N1_7_EMBODIMENT_TAGS = (
    ("OXE_DROID_RELATIVE_EEF_RELATIVE_JOINT", "oxe_droid_relative_eef_relative_joint"),
    ("XDOF", "xdof_relative_eef_relative_joint"),
    ("XDOF_SUBTASK", "xdof_relative_eef_relative_joint_subtask"),
    ("REAL_G1", "real_g1_relative_eef_relative_joints"),
    ("REAL_R1_PRO_SHARPA", "real_r1_pro_sharpa_relative_eef"),
    ("REAL_R1_PRO_SHARPA_HUMAN", "real_r1_pro_sharpa_relative_eef_human"),
    ("REAL_R1_PRO_SHARPA_MAXINSIGHTS", "real_r1_pro_sharpa_relative_eef_maxinsights"),
    ("REAL_R1_PRO_SHARPA_MECKA", "real_r1_pro_sharpa_relative_eef_mecka"),
    ("UNITREE_G1", "unitree_g1_full_body_with_waist_height_nav_cmd"),
    ("UNITREE_G1_SONIC", "unitree_g1_sonic"),
    ("SIMPLER_ENV_GOOGLE", "simpler_env_google"),
    ("SIMPLER_ENV_WIDOWX", "simpler_env_widowx"),
    ("LIBERO_PANDA", "libero_sim"),
    ("NEW_EMBODIMENT", "new_embodiment"),
    ("ROBOCASA_GR1_TABLETOP", "robocasa_gr1_tabletop"),
    ("ROBOCASA_PANDA_OMRON", "robocasa_panda_omron"),
)
# The built-in modality configurations an N1.7 run may name (modalityConfig); the image maps each to a file of its
# own Isaac-GR00T clone. Twin of N1_7_MODALITY_CONFIGS' keys in ../containerN1.7/n1_7_profile.py.
N1_7_MODALITY_CONFIG_NAMES = ("rebot_b601_dm", "so100", "so101_mask")

# Asset metadata and input-configuration fields only the N1.7 run reads, added to the N1.5 sets below when the
# function launches N1.7.
N1_7_METADATA_MAPPINGS = {
    "GROOT_MODALITY_CONFIG": "modalityConfig",
    "GROOT_STATE_DROPOUT_PROB": "stateDropoutProb",
    "GROOT_GRADIENT_ACCUMULATION_STEPS": "gradientAccumulationSteps",
    "GROOT_NUM_SHARDS_PER_EPOCH": "numShardsPerEpoch",
    "GROOT_DATALOADER_NUM_WORKERS": "dataloaderNumWorkers",
}
N1_7_PARAM_FIELDS = (
    "modalityConfig",
    "stateDropoutProb",
    "gradientAccumulationSteps",
    "numShardsPerEpoch",
    "dataloaderNumWorkers",
    "executionHorizon",
)


def model_version():
    """The GR00T model this function launches: N1.7 when the construct says so, otherwise N1.5."""
    value = os.environ.get(MODEL_VERSION_ENV, "").strip()
    return MODEL_VERSION_N1_7 if value == MODEL_VERSION_N1_7 else MODEL_VERSION_N1_5


# The longest part of a refused value a refusal message repeats. The failure cause sent to Step Functions is cut at
# 256 characters (the handler's except block), so the value must not push the guidance out of it.
_SHOWN_VALUE_CHARS = 40


def _shown(value):
    text = str(value)
    return text if len(text) <= _SHOWN_VALUE_CHARS else text[:_SHOWN_VALUE_CHARS] + "..."


def validate_n1_7_config(groot_config):
    """Refuse, before an AWS Batch job is queued, the merged values an N1.7 run cannot use; normalize the embodiment
    tag to its value. The container repeats every check after it merges the asset's own gr00t_config.json.

    Each message fits the 256-character failure cause the execution record shows. The accepted embodiment tags do
    not, so that message names new_embodiment, the tag for a robot of one's own, and the full list goes to the log."""
    lora_rank = groot_config.get("loraRank")
    if lora_rank is not None and str(lora_rank).strip() not in ("", "0", "0.0"):
        raise Exception(
            f"Gr00t loraRank '{_shown(lora_rank)}' is not usable: GR00T N1.7 fine-tuning has no LoRA option. Set "
            "loraRank to 0 or leave it empty.")
    if "embodimentTag" in groot_config and str(groot_config["embodimentTag"] or "").strip():
        text = str(groot_config["embodimentTag"]).strip().lower()
        tag = next((value for name, value in N1_7_EMBODIMENT_TAGS if text in (name.lower(), value)), None)
        if tag is None:
            logger.warning("Accepted GR00T N1.7 embodiment tags: "
                           + ", ".join(value for _, value in N1_7_EMBODIMENT_TAGS))
            raise Exception(
                f"Gr00t embodimentTag '{_shown(groot_config['embodimentTag'])}' is not a GR00T N1.7 embodiment "
                "tag. Use new_embodiment with a modalityConfig for your own robot, or a tag GR00T N1.7 registers "
                "(the GR00T fine-tuning pipeline documentation lists them).")
        groot_config["embodimentTag"] = tag
    modality = str(groot_config.get("modalityConfig") or "").strip()
    if modality and modality.lower() != "none" and modality.lower() not in N1_7_MODALITY_CONFIG_NAMES:
        raise Exception(
            f"Gr00t modalityConfig '{_shown(modality)}' is not one of: {', '.join(N1_7_MODALITY_CONFIG_NAMES)}.")
    return groot_config


# The GPUs one job reserves: the Batch job definition's GPU resource requirement
# (gr00tFinetune-construct.ts GPUS_PER_JOB). Without a reservation a job sees no further card, and a
# job that reserved only one but claimed a second one's device would share it with another job (#1840).
GPUS_PER_JOB = 1


def validate_num_gpus(num_gpus):
    """The number of training processes this run may start, as an int, or None when the run names none.

    One job reserves ``GPUS_PER_JOB`` GPU, so a larger value cannot run: it is refused here with the
    reason, where the container's own check would fail the job after it waited for an instance."""
    if num_gpus is None or (isinstance(num_gpus, str) and not num_gpus.strip()):
        return None
    text = str(num_gpus).strip()
    if isinstance(num_gpus, bool) or not text.isdigit() or not 1 <= int(text) <= GPUS_PER_JOB:
        raise Exception(
            f"Gr00t numGpus '{num_gpus}' is not usable: numGpus must be {GPUS_PER_JOB}, because each "
            f"fine-tune job uses {GPUS_PER_JOB} GPU.")
    return int(text)


def validate_base_model_path(base_model_path):
    """The base model this run may load, normalized; "" when the run names none.

    Two shapes are usable. An ``owner/name`` HuggingFace repository id is fetched from HuggingFace,
    so its owner must be allowlisted. An absolute path is read from the container's own filesystem —
    the EFS cache, or a checkpoint a previous run wrote — and needs no allowlist, but every segment
    must be a plain name so the value cannot traverse elsewhere. Anything else raises: the value also
    names the output folder the run writes, and an unallowlisted repository would be downloaded into
    the shared cache.
    """
    value = "" if base_model_path is None else str(base_model_path).strip()
    if not value:
        return ""

    if value.startswith("/"):
        segments = value.rstrip("/").split("/")[1:]
        if segments and all(_MODEL_PATH_SEGMENT.fullmatch(segment) for segment in segments):
            return value
        raise Exception(
            f"Gr00t baseModelPath '{value}' is not a usable local model path. An absolute path may "
            "not contain empty or relative segments.")

    owners = allowed_base_model_owners()
    segments = value.split("/")
    if (len(segments) == 2
            and all(_MODEL_PATH_SEGMENT.fullmatch(segment) for segment in segments)
            and segments[0].lower() in owners):
        return value

    raise Exception(
        f"Gr00t baseModelPath '{value}' is not an allowed base model. Supply a HuggingFace "
        f"repository owned by one of: {', '.join(owners)} (for example 'nvidia/GR00T-N1.7-3B'), or "
        "an absolute path to a model already available to the container.")


# The preview file marker, `{file}.previewFile.{ext}` (the backend's `s3PathPatterns`).
PREVIEW_FILE_PATTERN = ".previewFile."


# `normalize_location`, `_is_preview_of` and `contains` repeat the backend's location rule
# (`common/assetLocations.py`), because pipeline code cannot import `backend/`;
# `backendPipelines/tests/test_gr00t_location_rule_matches_core.py` holds them to it.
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


def held_by_nested(nested_locations, object_key):
    """Whether a location of another asset nested in the run asset's holds ``object_key``: the key is
    that asset's file."""
    return any(contains(location, object_key) for location in nested_locations or ())


# The launch function reports the refusal as the task failure cause, which Step Functions holds to 256 characters.
NESTED_LOCATIONS_UNKNOWN = ("The run cannot start: VAMS could not list the assets stored inside the run's asset. "
                            "The asset location index may not be ready (run the assetLocationIndex migration "
                            "step), the read failed (run again), or more than 2,000 are stored there.")


def nested_locations_error(input_prefix, root_bucket, root_key, nested_locations):
    """The reason the run cannot start on ``input_prefix`` (an ``s3://`` prefix) because of the assets stored
    inside its asset, or None. The container checks again; this fails the run before its GPU job is queued."""
    if nested_locations is None:
        return NESTED_LOCATIONS_UNKNOWN
    bucket, _, key = (input_prefix or "").partition("s3://")[2].partition("/")
    if bucket == root_bucket and held_by_nested(nested_locations, key.rstrip("/") + "/"):
        return ("The input folder is stored inside another asset, so it cannot be read through this asset. "
                "Run the pipeline on that asset instead.")
    return None


def resolve_input_asset_prefix(resolved):
    """The S3 PREFIX this pipeline trains on.

    Gr00t fine-tuning consumes the WHOLE asset, so the container needs a prefix, not an object key. A
    whole-asset selection already resolves to a prefix and is used as-is. A single-FILE selection
    resolves to an object key, and appending "/" to that would produce a prefix matching nothing — so
    the asset root recorded on the manifest's first input file (``assetRootS3Key``, in the bucket
    ``assetRootBucket``) is used instead. An entry an earlier step's output shadows is read from the
    run bucket, so ``bucket`` is not the asset root's bucket; a manifest without ``assetRootBucket``
    pairs the root with ``bucket``. With no manifest entry to read, fall back to the file's parent prefix.
    """
    path = (resolved or {}).get("inputS3AssetFilePath") or ""
    if not path:
        return ""
    if path.endswith("/"):
        return path
    input_files = (resolved or {}).get("inputFiles") or []
    first = input_files[0] if input_files else {}
    bucket = first.get("assetRootBucket") or first.get("bucket") or ""
    asset_root = first.get("assetRootS3Key") or ""
    if bucket and asset_root:
        return f"s3://{bucket}/{asset_root.lstrip('/')}"
    # No manifest root: the parent "folder" of the object key is the closest usable prefix.
    return path.rsplit("/", 1)[0] + "/"


def execute_pipeline(input_s3_asset_file_path, output_s3_asset_files_path, output_s3_asset_preview_path, output_s3_asset_metadata_path,
                      inputOutput_s3_assetAuxiliary_files_path, input_metadata_s3_location, input_configuration_s3_location,
                      orchestration_event_prefix, external_task_token,
                      executing_userName, executing_requestContext, asset_id, database_id, groot_config,
                      mode="finetune", input_bucket_region="", output_bucket_region="",
                      input_asset_root_bucket="", input_asset_root_s3_key="", input_manifest_s3_location=""):
    """
    Execute the Gr00t Fine-Tuning pipeline by invoking the openPipeline Lambda.
    Asset-level pipeline: downloads entire asset, not a single file.
    """

    messagePayload = {
        "inputS3AssetPath": input_s3_asset_file_path.rstrip("/") + "/",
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
        "outputBucketRegion": output_bucket_region,
        # Where the input sits in its asset, and the step's manifest, from which the container reads the
        # stored locations of the assets nested in it (never from this payload).
        "inputAssetRootBucket": input_asset_root_bucket,
        "inputAssetRootS3Key": input_asset_root_s3_key,
        "inputManifestS3Location": input_manifest_s3_location,
        "gr00tConfig": json.dumps(groot_config) if isinstance(groot_config, dict) else groot_config,
        # Lifted out of the resolved config so constructPipeline can name the Batch job and the
        # container can branch. 'finetune' unless a template asked for 'evaluate'.
        "mode": mode
    }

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
    external_task_token = ""

    try:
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

        # Get external task token
        if 'TaskToken' in data:
            external_task_token = data['TaskToken']
        else:
            raise Exception("VAMS Workflow TaskToken not found in pipeline input. Make sure to register this pipeline in VAMS as needing a task token callback.")

        # The manifest is read once: it carries the inputs and the asset's nested locations.
        manifest_location = manifestHelper.manifest_location(data)
        manifest = manifestHelper.fetch_manifest(s3_client, manifest_location)
        resolved = manifestHelper.resolve_inputs(data, manifest)
        # Single input file per execution today (SFN/manifest layer is multi-file-ready).
        manifestHelper.enforce_single_input_file(resolved)
        first_input = (resolved.get('inputFiles') or [{}])[0]
        root_bucket = first_input.get('assetRootBucket') or first_input.get('bucket') or ""
        root_key = first_input.get('assetRootS3Key') or ""
        input_prefix = resolve_input_asset_prefix(resolved)
        # The run reads the whole asset, so the files of assets stored inside it must be left out: fail
        # before the GPU job is queued when they cannot be listed.
        nested_error = nested_locations_error(
            input_prefix, root_bucket, root_key, nested_locations_of_root(manifest, root_bucket, root_key))
        if nested_error:
            raise Exception(nested_error)

        # Source input configuration (3rd priority) and asset metadata (2nd priority) from S3,
        # falling back to inline payload fields for the legacy/transition path.
        input_parameters = manifestHelper.fetch_input_configuration(s3_client, resolved['inputConfigurationS3Location']) \
            or data.get('inputParameters', '')
        # The metadata file is the grouped-by-asset envelope, projected onto the legacy
        # {"VAMS": {...}} view for this run's subject that the scope below reads
        # (manifestHelper.run_vams_view).
        input_metadata = manifestHelper.run_vams_view(
            manifestHelper.fetch_metadata(s3_client, resolved['inputMetadataS3Location']), resolved) \
            or data.get('inputMetadata', '')

        # Merge order, lowest first so later sources override: asset metadata, then the
        # execute-time input configuration. The asset's own gr00t_config.json is applied last of
        # all by the container after download, so it stays the highest priority.
        groot_config = {}
        version = model_version()

        # Extract from ASSET metadata -- applied FIRST so it is the fallback layer the input
        # configuration below can override.
        if input_metadata:
            try:
                metadata_obj = json.loads(input_metadata) if isinstance(input_metadata, str) else input_metadata
                vams_metadata = metadata_obj.get("VAMS", {})
                asset_metadata = vams_metadata.get("assetMetadata", {})

                metadata_mappings = {
                    "GROOT_DATASET_PATH": "datasetPath",
                    "GROOT_DATA_CONFIG": "dataConfig",
                    "GROOT_BASE_MODEL_PATH": "baseModelPath",
                    "GROOT_MAX_STEPS": "maxSteps",
                    "GROOT_BATCH_SIZE": "batchSize",
                    "GROOT_LEARNING_RATE": "learningRate",
                    "GROOT_WEIGHT_DECAY": "weightDecay",
                    "GROOT_WARMUP_RATIO": "warmupRatio",
                    "GROOT_SAVE_STEPS": "saveSteps",
                    "GROOT_NUM_GPUS": "numGpus",
                    "GROOT_LORA_RANK": "loraRank",
                    "GROOT_LORA_ALPHA": "loraAlpha",
                    "GROOT_LORA_DROPOUT": "loraDropout",
                    "GROOT_TUNE_LLM": "tuneLlm",
                    "GROOT_TUNE_VISUAL": "tuneVisual",
                    "GROOT_TUNE_PROJECTOR": "tuneProjector",
                    "GROOT_TUNE_DIFFUSION_MODEL": "tuneDiffusionModel",
                    "GROOT_EMBODIMENT_TAG": "embodimentTag",
                    "GROOT_VIDEO_BACKEND": "videoBackend",
                }
                if version == MODEL_VERSION_N1_7:
                    metadata_mappings.update(N1_7_METADATA_MAPPINGS)
                for metadata_key, config_key in metadata_mappings.items():
                    val = asset_metadata.get(metadata_key, "")
                    if val:
                        groot_config[config_key] = val
                        logger.info(f"Extracted {metadata_key} from asset metadata: {val}")
            except Exception as e:
                logger.warning(f"Failed to extract config from asset metadata: {e}")
        # Extract from the input CONFIGURATION -- applied SECOND so it OVERRIDES asset metadata.
        # This is what the operator supplied on the execute screen (a template's dynamic tags), so
        # it must win over a standing value saved on the asset. A blank field is simply absent here,
        # leaving the metadata value applied above in place.
        if input_parameters:
            try:
                params_obj = json.loads(input_parameters) if isinstance(input_parameters, str) else input_parameters
                param_mappings = {
                    "datasetPath": "datasetPath",
                    "dataConfig": "dataConfig",
                    "baseModelPath": "baseModelPath",
                    "maxSteps": "maxSteps",
                    "batchSize": "batchSize",
                    "learningRate": "learningRate",
                    "weightDecay": "weightDecay",
                    "warmupRatio": "warmupRatio",
                    "saveSteps": "saveSteps",
                    "numGpus": "numGpus",
                    "loraRank": "loraRank",
                    "loraAlpha": "loraAlpha",
                    "loraDropout": "loraDropout",
                    "tuneLlm": "tuneLlm",
                    "tuneVisual": "tuneVisual",
                    "tuneProjector": "tuneProjector",
                    "tuneDiffusionModel": "tuneDiffusionModel",
                    "embodimentTag": "embodimentTag",
                    "videoBackend": "videoBackend",
                    # Evaluation-only. checkpointFolder empty means "the newest gr00tOutput_* folder on
                    # the asset", so an evaluation can follow a training run without naming it.
                    "checkpointFolder": "checkpointFolder",
                    "evalTrajectories": "evalTrajectories",
                    "evalSteps": "evalSteps",
                    "evalStartTrajectory": "evalStartTrajectory",
                    "evalModalityKeys": "evalModalityKeys",
                    "evaluationKind": "evaluationKind",
                    # Which job to run. Supplied by the template's config body, so the SAME pipeline
                    # can host a training template and an evaluation template.
                    "mode": "mode",
                }
                if version == MODEL_VERSION_N1_7:
                    param_mappings.update({field: field for field in N1_7_PARAM_FIELDS})
                for param_key, config_key in param_mappings.items():
                    if param_key in params_obj:
                        groot_config[config_key] = params_obj[param_key]
            except Exception as e:
                logger.warning(f"Failed to parse input parameters: {e}")


        # The template decides which job this is. Popped so it does not also appear inside
        # gr00tConfig, where it is not a training/eval parameter.
        mode = str(groot_config.pop("mode", "") or "finetune").strip().lower()
        if mode not in ("finetune", "evaluate"):
            raise Exception(
                f"Gr00t pipeline mode must be 'finetune' or 'evaluate', got '{mode}'.")
        logger.info(f"Gr00t pipeline mode: {mode}")

        # The MERGED numGpus is checked against the GPUs a job reserves (#1840), inside the guarded region
        # for the same reason as the base model below.
        if "numGpus" in groot_config:
            if validate_num_gpus(groot_config["numGpus"]) is None:
                groot_config.pop("numGpus")

        # What the N1.7 image cannot run is refused here, before its GPU job is queued.
        if version == MODEL_VERSION_N1_7:
            validate_n1_7_config(groot_config)
            logger.info("Gr00t model: N1.7")

        # The MERGED baseModelPath is what the container loads, whichever source supplied it, so the
        # allowlist check runs here — inside the guarded region, so a rejection reaches
        # send_task_failure below rather than leaving the workflow task waiting on its token. A blank
        # value is dropped so the container applies its own default instead of an empty path.
        if "baseModelPath" in groot_config:
            base_model_path = validate_base_model_path(groot_config["baseModelPath"])
            if base_model_path:
                groot_config["baseModelPath"] = base_model_path
                logger.info(f"Gr00t base model: {base_model_path}")
            else:
                groot_config.pop("baseModelPath")

        executing_userName = data.get('executingUserName', '')
        executing_requestContext = data.get('executingRequestContext', '')

        execute_pipeline(
            input_prefix,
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
            groot_config,
            mode,
            input_bucket_region=resolved['inputBucketRegion'],
            output_bucket_region=resolved['outputBucketRegion'],
            input_asset_root_bucket=root_bucket,
            input_asset_root_s3_key=root_key,
            input_manifest_s3_location=manifest_location,
        )

        return {
            'statusCode': 200,
            'body': 'Success'
        }
    except Exception as e:
        logger.exception(e)
        if external_task_token:
            try:
                sfn_client.send_task_failure(
                    taskToken=external_task_token,
                    error="Gr00tFinetunePipelineError",
                    cause=str(e)[:256]
                )
                logger.info("Sent task failure callback to Step Functions")
            except Exception as sfn_err:
                logger.error(f"Failed to send task failure callback: {sfn_err}")
        return {
            'statusCode': 500,
            'body': json.dumps({"message": str(e)})
        }
