#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import json
import uuid

import sceneflow_rules
from customLogging.logger import safeLogger

logger = safeLogger(service="ConstructFoundationFlowPipeline")


def bucket_regions(event) -> dict:
    """Bucket name -> Region for the asset buckets this job reads and writes, from the Regions the
    vamsExecute Lambda resolved from the manifest. A bucket in the deployment Region (an empty Region)
    is left out: requests for it use the AWS CLI's default Region, as do the auxiliary and model-cache
    buckets'."""
    regions = {}
    for path_key, region_key in (("inputS3AssetFilePath", "inputBucketRegion"),
                                 ("outputS3AssetFilesPath", "outputBucketRegion")):
        uri, region = event.get(path_key) or "", event.get(region_key) or ""
        if uri.startswith("s3://") and region:
            regions[uri[len("s3://"):].split("/", 1)[0]] = region
    for entry in event.get("inputFiles") or []:
        uri, region = entry.get("uri") or "", entry.get("bucketRegion") or ""
        if uri.startswith("s3://") and region:
            regions[uri[len("s3://"):].split("/", 1)[0]] = region
    return regions


def lambda_handler(event, context):
    """
    ConstructPipeline
    Builds the pipeline definition the FoundationFlow container receives. The options are checked
    again here, so a definition that reaches AWS Batch is one the container accepts.
    """
    logger.info("Event", event=event)

    input_form = event.get("inputForm") or sceneflow_rules.INPUT_FORM_PAIR_BUNDLE
    options = sceneflow_rules.parse_options(event.get("options") or {})
    job_name = f"foundationflow-{str(uuid.uuid4())[:8]}"

    definition = {
        "jobName": job_name,
        "modelType": "foundationflow",
        "inputForm": input_form,
        "options": options,
        "inputS3AssetFilePath": event.get("inputS3AssetFilePath", ""),
        # The five-file template's inputs ({uri, versionId, relativePath}); empty for a bundle.
        "inputFiles": [{key: entry.get(key) or "" for key in ("uri", "versionId", "relativePath")}
                       for entry in event.get("inputFiles") or []],
        "outputS3AssetFilesPath": event.get("outputS3AssetFilesPath", ""),
        "outputS3AssetPreviewPath": event.get("outputS3AssetPreviewPath", ""),
        "outputS3AssetMetadataPath": event.get("outputS3AssetMetadataPath", ""),
        "outputS3AssetResultsPath": event.get("outputS3AssetResultsPath", ""),
        "inputOutputS3AssetAuxiliaryFilesPath": event.get("inputOutputS3AssetAuxiliaryFilesPath", ""),
        "assetId": event.get("assetId", ""),
        "databaseId": event.get("databaseId", ""),
        "bucketRegions": bucket_regions(event),
        "inputRelativePath": event.get("inputRelativePath") or "",
        "inputAssetRootS3Key": event.get("inputAssetRootS3Key") or "",
        "inputAssetRootBucket": event.get("inputAssetRootBucket") or "",
        "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
        # No task token: the container reports through its exit code, and pipelineEnd resolves the
        # workflow's token, so the token stays out of the job's command.
    }
    # The S3 version the container reads the input at; a definition without one reads the current object.
    if event.get("inputVersionId"):
        definition["inputVersionId"] = event["inputVersionId"]

    return {
        "jobName": job_name,
        "definition": ["python", "__main__.py", json.dumps(definition)],
        "inputMetadataS3Location": event.get("inputMetadataS3Location", ""),
        "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
        "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
        "status": "STARTING",
    }
