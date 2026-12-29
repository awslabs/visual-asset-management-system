#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Lambda Function to Call from within VAMS Pipeline and Workflows for Manual Execution
Note: Lambda function name must start with "vams" to allow invoke permissioning from vams.

Runs the NVIDIA FoundationFlow scene-flow pipeline: resolves the run's input and output locations
from the workflow manifest, reads the template's options, and invokes the openPipeline Lambda, which
checks the input and starts the state machine. Every failure route reports the workflow's task as
failed, so a run never waits for its timeout.
"""
import json
import os

import boto3
from botocore.config import Config

import manifestHelper
import sceneflow_rules
from customLogging.logger import safeLogger

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="VamsExecuteFoundationFlowPipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'], config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]


def input_file_entries(resolved):
    """Each manifest input file as {uri, versionId, relativePath}, in manifest order."""
    entries = []
    for entry in resolved.get('inputFiles') or []:
        bucket, key = entry.get('bucket') or "", entry.get('key') or ""
        if not bucket or not key:
            raise Exception("A workflow manifest input file names no S3 object")
        entries.append({
            "uri": f"s3://{bucket}/{key}",
            "versionId": manifestHelper.input_version_id(entry) or "",
            "relativePath": entry.get('relativePath') or "",
            "bucketRegion": manifestHelper.input_file_region(entry) or "",
        })
    return entries


def build_payload(data, resolved, input_form, options):
    """The openPipeline invocation payload: every output path, asset identity and input location."""
    primary = (resolved['inputFiles'] or [None])[0] or {}
    payload = {
        "modelType": "foundationflow",
        "inputForm": input_form,
        "options": options,
        "inputS3AssetFilePath": resolved['inputS3AssetFilePath'],
        "outputS3AssetFilesPath": resolved['outputS3AssetFilesPath'],
        "outputS3AssetPreviewPath": resolved['outputS3AssetPreviewPath'],
        "outputS3AssetMetadataPath": resolved['outputS3AssetMetadataPath'],
        "outputS3AssetResultsPath": resolved.get('outputS3AssetResultsPath', ''),
        "inputOutputS3AssetAuxiliaryFilesPath": resolved['inputOutputS3AssetAuxiliaryFilesPath'],
        "inputMetadataS3Location": resolved['inputMetadataS3Location'],
        "inputConfigurationS3Location": resolved['inputConfigurationS3Location'],
        "inputManifestS3Location": manifestHelper.manifest_location(data) or "",
        "sfnExternalTaskToken": data.get('TaskToken', ''),
        "executingUserName": data.get('executingUserName', ''),
        "executingRequestContext": data.get('executingRequestContext', ''),
        "assetId": resolved['assetId'],
        "databaseId": resolved['databaseId'],
        # The Regions of the input and output asset buckets, from the manifest (empty when a bucket is
        # in the deployment Region), so the Batch container addresses each bucket in its Region.
        "inputBucketRegion": resolved['inputBucketRegion'],
        "outputBucketRegion": resolved['outputBucketRegion'],
        # The S3 version the run reads its input at, recorded at launch; "" reads the current object.
        "inputVersionId": resolved['inputVersionId'],
        # Where the input sits in its asset: its asset-relative path (whose folder is the output
        # subfolder) and the asset root.
        "inputRelativePath": primary.get("relativePath") or "",
        "inputAssetRootS3Key": primary.get("assetRootS3Key") or "",
        "inputAssetRootBucket": primary.get("assetRootBucket") or "",
        "orchestrationEventPrefix": resolved['orchestrationEventPrefix'],
        "inputFiles": [],
    }
    if input_form == sceneflow_rules.INPUT_FORM_PAIR_FILES:
        payload["inputFiles"] = input_file_entries(resolved)
    return payload


def execute_pipeline(payload):
    """Invokes openPipeline and raises when the invocation itself failed."""
    logger.info("Invoking openPipeline Lambda")
    lambda_response = lambda_client.invoke(
        FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
        InvocationType='RequestResponse',
        Payload=json.dumps(payload).encode('utf-8'))
    if 'StatusCode' not in lambda_response or lambda_response['StatusCode'] != 200:
        raise Exception("Invoke Open Pipeline Lambda Failed")
    # A function error still returns StatusCode 200; without this check it would read as success and
    # no task failure would be sent.
    if lambda_response.get('FunctionError'):
        raise Exception("Invoke Open Pipeline Lambda Failed: " + str(lambda_response.get('FunctionError')))


def lambda_handler(event, context):
    logger.info("Event", event=event)

    external_task_token = None

    try:
        if not event.get('body'):
            message = 'Request body is required'
            logger.error(message)
            return {'statusCode': 400, 'body': json.dumps({"message": message})}

        data = json.loads(event['body']) if isinstance(event['body'], str) else event['body']

        if 'TaskToken' in data:
            external_task_token = data['TaskToken']
        else:
            raise Exception(
                "VAMS Workflow TaskToken not found in pipeline input. Make sure to register this pipeline in "
                "VAMS as needing a task token callback.")

        resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)
        input_parameters = manifestHelper.fetch_input_configuration(
            s3_client, resolved['inputConfigurationS3Location']) or data.get('inputParameters', '') or {}
        if isinstance(input_parameters, str):
            input_parameters = json.loads(input_parameters) if input_parameters.strip() else {}

        input_form = sceneflow_rules.input_form_of(input_parameters)
        options = sceneflow_rules.parse_options(input_parameters)

        # The pair and sequence bundles read one file per run; the five-file template reads exactly
        # five, which openPipeline matches to their roles.
        if input_form != sceneflow_rules.INPUT_FORM_PAIR_FILES:
            manifestHelper.enforce_single_input_file(resolved)
        logger.info(f"Resolved pipeline inputs (manifestUsed={resolved['manifestUsed']}, form={input_form})")

        execute_pipeline(build_payload(data, resolved, input_form, options))
        return {'statusCode': 200, 'body': 'Success'}
    except Exception as e:
        logger.exception(e)
        if external_task_token:
            try:
                sfn_client.send_task_failure(
                    taskToken=external_task_token,
                    error="FoundationFlowPipelineError",
                    cause=str(e)[:256],
                )
                logger.info("Sent task failure callback to Step Functions")
            except Exception as sfn_err:
                logger.error(f"Failed to send task failure callback: {sfn_err}")
        return {'statusCode': 500, 'body': json.dumps({"message": str(e)})}
