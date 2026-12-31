#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import json
import uuid
from customLogging.logger import safeLogger

logger = safeLogger(service="ConstructCosmos3Pipeline")


def bucket_regions(event) -> dict:
    """Bucket name -> Region for the asset buckets this job reads and writes, from the Regions the
    vamsExecute Lambda resolved from the manifest. The container addresses each registered bucket in
    that Region. A bucket in the deployment Region (an empty Region, or an event from an older
    Lambda) is left out: requests for it use the AWS CLI's default Region, as do the auxiliary and
    model-cache buckets'."""
    regions = {}
    for path_key, region_key in (("inputS3AssetFilePath", "inputBucketRegion"),
                                 ("outputS3AssetFilesPath", "outputBucketRegion")):
        uri, region = event.get(path_key) or "", event.get(region_key) or ""
        if uri.startswith("s3://") and region:
            regions[uri[len("s3://"):].split("/", 1)[0]] = region
    return regions


def lambda_handler(event, context):
    """
    ConstructPipeline
    Builds the pipeline input definition to run the Batch application for Cosmos 3.
    """
    logger.info("Event", event=event)

    model_variant = event.get("modelVariant", "nano")
    task_mode = event.get("taskMode", "")
    cosmos_prompt = event.get("cosmosPrompt", "")
    cosmos_negative_prompt = event.get("cosmosNegativePrompt", "")
    cosmos_seed = event.get("cosmosSeed", "")
    cosmos_guidance = event.get("cosmosGuidance", "")
    cosmos_num_frames = event.get("cosmosNumFrames", "")
    cosmos_control_type = event.get("cosmosControlType", "")
    cosmos_control_path = event.get("cosmosControlPath", "")
    cosmos_control_weight = event.get("cosmosControlWeight", "")
    cosmos_control_guidance = event.get("cosmosControlGuidance", "")
    input_s3_asset_file_path = event.get("inputS3AssetFilePath", "")
    output_s3_asset_files_path = event.get("outputS3AssetFilesPath", "")
    output_s3_asset_preview_path = event.get("outputS3AssetPreviewPath", "")
    output_s3_asset_metadata_path = event.get("outputS3AssetMetadataPath", "")
    inputOutput_s3_assetAuxiliary_files_path = event.get("inputOutputS3AssetAuxiliaryFilesPath", "")
    asset_id = event.get("assetId", "")
    database_id = event.get("databaseId", "")
    # Metadata + input-configuration S3 LOCATIONS travel onward (never the inline content); the
    # container reads them from S3 as needed.
    input_metadata_s3_location = event.get("inputMetadataS3Location", "")
    input_configuration_s3_location = event.get("inputConfigurationS3Location", "")
    external_sfn_task_token = event.get("externalSfnTaskToken", "")

    job_name = f"cosmos3-{model_variant}-{str(uuid.uuid4())[:8]}"

    definition = {
        "jobName": job_name,
        "modelVariant": model_variant,
        "taskMode": task_mode,
        "cosmosPrompt": cosmos_prompt,
        "cosmosNegativePrompt": cosmos_negative_prompt,
        "cosmosSeed": cosmos_seed,
        "cosmosGuidance": cosmos_guidance,
        "cosmosNumFrames": cosmos_num_frames,
        "cosmosControlType": cosmos_control_type,
        "cosmosControlPath": cosmos_control_path,
        "cosmosControlWeight": cosmos_control_weight,
        "cosmosControlGuidance": cosmos_control_guidance,
        "inputS3AssetFilePath": input_s3_asset_file_path,
        "outputS3AssetFilesPath": output_s3_asset_files_path,
        "outputS3AssetPreviewPath": output_s3_asset_preview_path,
        "outputS3AssetMetadataPath": output_s3_asset_metadata_path,
        "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_path,
        "assetId": asset_id,
        "databaseId": database_id,
        "bucketRegions": bucket_regions(event),
        # The S3 version the container reads the input file at; "" reads the current object.
        "inputVersionId": event.get("inputVersionId") or "",
        # Where the input sits in its asset, from its manifest entry; "" from an older Lambda or
        # without a manifest, and the container then derives the subfolder from the input key.
        "inputRelativePath": event.get("inputRelativePath") or "",
        "inputAssetRootS3Key": event.get("inputAssetRootS3Key") or "",
        "inputAssetRootBucket": event.get("inputAssetRootBucket") or "",
        # The step's manifest; the container reads the run asset's nested locations from it.
        "inputManifestS3Location": event.get("inputManifestS3Location") or "",
        "inputMetadataS3Location": input_metadata_s3_location,
        "inputConfigurationS3Location": input_configuration_s3_location,
        "externalSfnTaskToken": external_sfn_task_token,
    }

    logger.info(f"Definition: {definition}")

    return {
        "jobName": job_name,
        "definition": ["python", "__main__.py", json.dumps(definition)],
        "inputMetadataS3Location": input_metadata_s3_location,
        "inputConfigurationS3Location": input_configuration_s3_location,
        # Where the container leaves the reason of a run its input file failed, for pipelineEnd.
        "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_path,
        "externalSfnTaskToken": external_sfn_task_token,
        "status": "STARTING",
    }
