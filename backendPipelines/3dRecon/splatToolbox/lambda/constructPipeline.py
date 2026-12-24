#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import json
import os
from customLogging.logger import safeLogger

logger = safeLogger(service="ConstructSplatToolboxPipeline")

def lambda_handler(event, context):
    """
    ConstructPipeline
    Builds pipeline input definition to run the Batch application
    """

    logger.info("Event", event=event)
    logger.info(f"Context: {context}")
    
    job_name = event.get("jobName")

    definition = construct_splattoolbox_definition(event)
    logger.info(f"Definition: {definition}")

    return {
        "jobName": job_name,
        "currentStageType": definition["stages"][0]["type"],
        "definition": ["python", "__main__.py", json.dumps(definition)],
        # Forward the metadata + input-configuration S3 locations, not their content
        "inputMetadataS3Location": event.get("inputMetadataS3Location", ""),
        "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
        "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
        "status": "STARTING"
    }

def determine_resource_requirements(definition):
    """
    Determine appropriate vCPUs and memory based on job requirements
    """
    # Default resources for basic jobs
    vcpus = 4
    memory = 16384  # 16 GB
    
    # Check if this is a complex job requiring more resources
    stage = definition["stages"][0]
    input_file = stage.get("inputFile", {})
    filename = input_file.get("objectKey", "")
    
    # Estimate complexity based on file size indicators or job parameters
    if "large" in filename.lower() or "4k" in filename.lower():
        vcpus = 16
        memory = 65536  # 64 GB
    elif "medium" in filename.lower() or "hd" in filename.lower():
        vcpus = 8
        memory = 32768  # 32 GB
    
    return vcpus, memory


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


def output_viewer_data(event):
    """The stage's ``outputViewerData`` block: where the workflow's output step lands this run's files (the
    output asset's database, id and location in its bucket, and the run's output path extension), the
    auxiliary bucket and viewer subfolder their viewer data goes to, and the run's workflow execution, from
    the fields vamsExecute resolved from the manifest. The container writes the camera file of each splat
    output into that output's viewer data and records the asset and execution in it, so a viewer uses it only
    for a file the run wrote. None when the event names no auxiliary bucket, output asset or execution (a run
    without a manifest, a run whose outputs go to no asset, an event from an older Lambda): the definition
    then carries no block, as before the block existed, and the container writes no camera file."""
    block = {
        "bucketName": event.get("auxBucket") or "",
        "databaseId": event.get("outputTargetDatabaseId") or "",
        "assetId": event.get("outputTargetAssetId") or "",
        "assetRootS3Key": event.get("outputTargetAssetRootS3Key") or "",
        "fileBaseExecutionPathExtension": event.get("outputFileBaseExecutionPathExtension") or "/",
        "pipelineSuffix": event.get("auxPreviewPipelineSuffix") or "",
        "executionId": event.get("workflowExecutionId") or "",
    }
    required = ("bucketName", "databaseId", "assetId", "assetRootS3Key", "executionId")
    if not all(block[field] for field in required):
        return None
    return block


def construct_splattoolbox_definition(event) -> dict:
    input_s3_asset_file_uri = event['inputS3AssetFilePath']
    output_s3_asset_files_uri = event.get('outputS3AssetFilesPath', '')
    inputOutput_s3_assetAuxiliary_files_uri = event['inputOutputS3AssetAuxiliaryFilesPath']

    input_s3_asset_file_bucket, input_s3_asset_file_key = input_s3_asset_file_uri.replace("s3://", "").split("/", 1)
    inputOutput_s3_assetAuxiliary_files_bucket, inputOutput_s3_assetAuxiliary_files_key = inputOutput_s3_assetAuxiliary_files_uri.replace("s3://", "").split("/", 1)

    input_s3_asset_file_root, input_s3_asset_extension = os.path.splitext(input_s3_asset_file_key)

    # MUST use outputS3AssetFilesPath from workflow for proper file registration
    if output_s3_asset_files_uri:
        output_s3_asset_files_bucket, output_s3_asset_files_key = output_s3_asset_files_uri.replace("s3://", "").split("/", 1)
        output_bucket = output_s3_asset_files_bucket
        output_dir = output_s3_asset_files_key if output_s3_asset_files_key.endswith('/') else output_s3_asset_files_key + '/'
    else:
        # Fallback for non-workflow execution (direct pipeline invocation)
        output_bucket = input_s3_asset_file_bucket
        output_dir = f"{input_s3_asset_file_root}/3dRecon/splatToolbox/"

    splat_stage = {
        "type": "SPLAT",
        "inputFile": {
            "bucketName": input_s3_asset_file_bucket,
            "objectKey": input_s3_asset_file_key,
            "fileExtension": input_s3_asset_extension,
            # The S3 version the container reads the input at. Written only when there is one, so a
            # no-version definition stays exactly what an image built before the field parses.
            **({"versionId": event["inputVersionId"]} if event.get("inputVersionId") else {}),
        },
        "outputFiles": {
            "bucketName": output_bucket,
            "objectDir": output_dir,
        },
        "outputMetadata": {
            "bucketName": "",
            "objectDir": "",
        },
        "temporaryFiles": {
            "bucketName": inputOutput_s3_assetAuxiliary_files_bucket,
            "objectDir": f"{inputOutput_s3_assetAuxiliary_files_key}/",
        }
    }
    viewer_data = output_viewer_data(event)
    if viewer_data:
        splat_stage["outputViewerData"] = viewer_data

    definition = {
        "jobName": event.get("jobName"),
        "stages": [splat_stage],
        "bucketRegions": bucket_regions(event),
        # Metadata + input-configuration S3 locations travel with the definition, not their content
        "inputMetadataS3Location": event.get("inputMetadataS3Location", ""),
        "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
        "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
    }

    return definition
