#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""OpenPipeline: checks a NVIDIA FoundationFlow run's input and starts its state machine.

Everything that can be refused without a GPU is refused here, before the state machine starts: the
file extensions, the role of each selected file (five-file template), and a bundle's structure, read
from its ZIP central directory with bounded ranged GETs at the run's input version (member count,
names, sizes, compression ratio, encryption, symbolic links, the files the input form needs).
"""

import datetime
import json
import os
import posixpath
import uuid

import boto3
from botocore.config import Config

import manifestHelper
import sceneflow_rules
import zipDirectory
from customLogging.logger import safeLogger

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="OpenFoundationFlowPipeline")

sfn = boto3.client('stepfunctions', region_name=os.environ["AWS_REGION"], config=retry_config)
events_client = boto3.client('events', region_name=os.environ["AWS_REGION"], config=retry_config)

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
# Keep in step with FOUNDATIONFLOW_ALLOWED_INPUT_EXTENSIONS in the construct and the bundle's filters.
ALLOWED_INPUT_FILEEXTENSIONS = os.environ.get(
    "ALLOWED_INPUT_FILEEXTENSIONS", ".zip,.png,.jpg,.jpeg,.npy,.txt,.json")
ORCHESTRATION_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
STATE_MACHINE_LOG_GROUP_NAME = os.environ.get("STATE_MACHINE_LOG_GROUP_NAME", "")
STATE_MACHINE_LOG_GROUP_ARN = os.environ.get("STATE_MACHINE_LOG_GROUP_ARN", "")
BATCH_JOB_LOG_GROUP_NAME = os.environ.get("BATCH_JOB_LOG_GROUP_NAME", "")
BATCH_JOB_LOG_GROUP_ARN = os.environ.get("BATCH_JOB_LOG_GROUP_ARN", "")
BATCH_JOB_DEFINITION_NAME = os.environ.get("BATCH_JOB_DEFINITION_NAME", "")
# The ASL name of the Batch state, equal to the construct id `FoundationFlowBatchJob-foundationFlowV1`.
BATCH_STATE_NAME = os.environ.get("FOUNDATIONFLOW_BATCH_STATE_NAME", "FoundationFlowBatchJob-foundationFlowV1")
REGISTER_DETAIL_TYPE = "pipeline.execution.register"


class InputRefused(Exception):
    """An input the pipeline cannot run; the message is shown on the execution."""


def abort_external_workflow(error, task_token):
    """Fails the workflow's task with the reason, so the run ends at once with that message."""
    if task_token:
        logger.error("Aborting external task")
        sfn.send_task_failure(
            taskToken=task_token,
            error="Pipeline Failure",
            cause=str(error)[:256],
        )


def batch_container_log_entry(job_definition_name, state_name):
    """The log source of the Batch state's container: AWS Batch's default group, streamed under
    `<jobDefinitionName>/default/`. None when the group, the job definition or the state is not set."""
    if not (BATCH_JOB_LOG_GROUP_NAME or BATCH_JOB_LOG_GROUP_ARN) or not job_definition_name or not state_name:
        return None
    return {
        "logGroupArn": BATCH_JOB_LOG_GROUP_ARN,
        "logGroupName": BATCH_JOB_LOG_GROUP_NAME,
        "logStreamName": "",
        "logStreamPrefix": f"{job_definition_name}/default/",
        "stageName": state_name,
        "sourceType": "batch",
        "label": f"{state_name} container",
    }


def register_sub_execution(orchestration_bus_name, orchestration_event_prefix, sub_execution_arn,
                           state_machine_arn):
    """Best-effort: reports this run's state machine execution and its log sources to the VAMS
    execution, so abort reaches it and the execution shows its stages and logs."""
    if not orchestration_bus_name or not orchestration_event_prefix:
        logger.info("Orchestration bus/prefix not configured; skipping sub-process registration")
        return
    pipeline_execution_id = manifestHelper.pipeline_execution_id_from_event_prefix(orchestration_event_prefix)
    if not pipeline_execution_id:
        logger.warning("Could not derive pipelineExecutionId from event prefix; skipping registration")
        return
    detail = {
        "pipelineExecutionId": pipeline_execution_id,
        "subExecution": {
            "stateMachineArn": state_machine_arn or "",
            "executionArn": sub_execution_arn or "",
            "label": "FoundationFlow processing",
        },
    }
    logs = []
    if STATE_MACHINE_LOG_GROUP_NAME or STATE_MACHINE_LOG_GROUP_ARN:
        logs.append({
            "logGroupArn": STATE_MACHINE_LOG_GROUP_ARN,
            "logGroupName": STATE_MACHINE_LOG_GROUP_NAME,
            "logStreamName": "",
            "sourceType": "stateMachine",
            "label": "FoundationFlow state machine",
        })
    container_log = batch_container_log_entry(BATCH_JOB_DEFINITION_NAME, BATCH_STATE_NAME)
    if container_log:
        logs.append(container_log)
    if logs:
        detail["logs"] = logs
    try:
        events_client.put_events(Entries=[{
            "EventBusName": orchestration_bus_name,
            "Source": orchestration_event_prefix,
            "DetailType": REGISTER_DETAIL_TYPE,
            "Detail": json.dumps(detail),
        }])
        logger.info(f"Registered sub-execution for pipeline execution {pipeline_execution_id}")
    except Exception as e:  # nosec B110 - registration is best-effort; never fail the pipeline
        logger.warning(f"Sub-process registration failed (non-critical): {e}")


def build_job_name(orchestration_event_prefix):
    """The name of this run's state machine execution: derived from the pipeline execution id, so a
    retried invocation does not start a second GPU run; a timestamp and random suffix without one."""
    prefix = "foundationflow-"
    pipeline_execution_id = manifestHelper.pipeline_execution_id_from_event_prefix(orchestration_event_prefix)
    if pipeline_execution_id:
        return f"{prefix}{pipeline_execution_id}"[:80]
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
    return f"{prefix}{stamp}-{uuid.uuid4().hex[:8]}"[:80]


def _extension(uri):
    return posixpath.splitext(uri.rsplit("/", 1)[-1])[1].lower()


def check_extension(uri, allowed):
    if uri.endswith("/"):
        raise InputRefused("The input cannot be a folder: select the bundle (.zip) or the five pair files")
    extension = _extension(uri)
    if not extension or extension not in allowed:
        raise InputRefused(
            f"{uri.rsplit('/', 1)[-1]} has a file type this pipeline does not read. Allowed: {', '.join(allowed)}")
    return extension


def check_bundle(s3_client, input_uri, version_id, input_form, options):
    """Reads the bundle's central directory and applies the bundle rules. Raises InputRefused."""
    bucket, key = manifestHelper.parse_s3_uri(input_uri)
    name = key.rsplit("/", 1)[-1]
    try:
        entries = zipDirectory.read_entries(
            s3_client, bucket, key, version_id,
            max_entries=sceneflow_rules.max_members(input_form))
    except zipDirectory.ZipDirectoryError as error:
        raise InputRefused(f"{name}: {error}")
    try:
        sceneflow_rules.check_archive_entries(entries, input_form, options, bundle_name=name)
    except sceneflow_rules.RuleError as error:
        raise InputRefused(str(error))
    return len(entries)


def validate_inputs(event, allowed_extensions):
    """Checks the run's input against its form. Returns a short description for the log."""
    input_form = event.get("inputForm") or sceneflow_rules.INPUT_FORM_PAIR_BUNDLE
    if input_form not in sceneflow_rules.INPUT_FORMS:
        raise InputRefused(f"Unknown input form {input_form!r}")
    try:
        options = sceneflow_rules.parse_options(event.get("options") or {})
    except sceneflow_rules.RuleError as error:
        raise InputRefused(f"Run option refused: {error}")
    if input_form == sceneflow_rules.INPUT_FORM_PAIR_FILES:
        files = event.get("inputFiles") or []
        if len(files) != len(sceneflow_rules.PAIR_ROLES):
            raise InputRefused(
                f"The five-file template needs exactly {len(sceneflow_rules.PAIR_ROLES)} input files (rgb1, "
                f"rgb2, depth1, depth2, K), {len(files)} were selected")
        for entry in files:
            check_extension(entry.get("uri", ""), allowed_extensions)
        try:
            roles = sceneflow_rules.pair_file_roles([entry.get("uri", "") for entry in files])
        except sceneflow_rules.RuleError as error:
            raise InputRefused(str(error))
        return f"five pair files ({', '.join(sorted(roles))})"
    input_uri = event.get("inputS3AssetFilePath", "")
    if not input_uri:
        raise InputRefused("An input file is required")
    extension = check_extension(input_uri, allowed_extensions)
    if extension not in sceneflow_rules.BUNDLE_EXTENSIONS:
        raise InputRefused(
            f"{input_uri.rsplit('/', 1)[-1]} is not a bundle: this template reads one .zip bundle. Use the "
            "five-file template to select loose pair files")
    members = check_bundle(
        manifestHelper.s3_client_for_region(event.get("inputBucketRegion", "")), input_uri,
        event.get("inputVersionId", ""), input_form, options)
    return f"{input_form} with {members} members"


def lambda_handler(event, context):
    """Checks the input and starts the FoundationFlow state machine."""
    logger.info("Event", event=event)

    external_sfn_task_token = event.get('sfnExternalTaskToken', '')
    orchestration_event_prefix = event.get('orchestrationEventPrefix', '')
    allowed_extensions = [ext.strip().lower() for ext in ALLOWED_INPUT_FILEEXTENSIONS.split(',') if ext.strip()]

    try:
        description = validate_inputs(event, allowed_extensions)
        logger.info(f"Input accepted: {description}")
    except InputRefused as refused:
        message = str(refused)
        logger.warning(f"Input refused: {message}")
        abort_external_workflow(message, external_sfn_task_token)
        return {'statusCode': 400, 'body': {"message": message}}
    except Exception as e:
        logger.exception(e)
        abort_external_workflow("The input could not be checked; see the pipeline logs", external_sfn_task_token)
        return {'statusCode': 500, 'body': {"message": "Internal Server Error"}}

    job_name = build_job_name(orchestration_event_prefix)
    sfn_input = {
        "jobName": job_name,
        "modelType": "foundationflow",
        "inputForm": event.get("inputForm") or sceneflow_rules.INPUT_FORM_PAIR_BUNDLE,
        "options": event.get("options") or {},
        "inputFiles": event.get("inputFiles") or [],
        "inputS3AssetFilePath": event.get('inputS3AssetFilePath', ''),
        "outputS3AssetFilesPath": event.get('outputS3AssetFilesPath', ''),
        "outputS3AssetPreviewPath": event.get('outputS3AssetPreviewPath', ''),
        "outputS3AssetMetadataPath": event.get('outputS3AssetMetadataPath', ''),
        "outputS3AssetResultsPath": event.get('outputS3AssetResultsPath', ''),
        "inputOutputS3AssetAuxiliaryFilesPath": event.get('inputOutputS3AssetAuxiliaryFilesPath', ''),
        "assetId": event.get('assetId', ''),
        "databaseId": event.get('databaseId', ''),
        "inputBucketRegion": event.get("inputBucketRegion", ""),
        "inputVersionId": event.get("inputVersionId", ""),
        "inputRelativePath": event.get("inputRelativePath", ""),
        "inputAssetRootS3Key": event.get("inputAssetRootS3Key", ""),
        "inputAssetRootBucket": event.get("inputAssetRootBucket", ""),
        "outputBucketRegion": event.get("outputBucketRegion", ""),
        "inputMetadataS3Location": event.get('inputMetadataS3Location', ''),
        "inputConfigurationS3Location": event.get('inputConfigurationS3Location', ''),
        "inputManifestS3Location": event.get('inputManifestS3Location', ''),
        "externalSfnTaskToken": external_sfn_task_token,
    }

    try:
        logger.info(f"Starting SFN State Machine: {STATE_MACHINE_ARN}")
        sfn_response = sfn.start_execution(
            stateMachineArn=STATE_MACHINE_ARN, name=job_name, input=json.dumps(sfn_input))
        register_sub_execution(
            ORCHESTRATION_BUS_NAME, orchestration_event_prefix,
            sfn_response.get("executionArn", ""), STATE_MACHINE_ARN)
        sfn_response["startDate"] = sfn_response["startDate"].strftime('%m-%d-%Y %H:%M:%S')
    except Exception as e:
        logger.exception(e)
        abort_external_workflow("Internal Server Error", external_sfn_task_token)
        return {'statusCode': 500, 'body': {"message": "Internal Server Error"}}

    return {
        'statusCode': 200,
        'body': {
            "message": "Starting NVIDIA FoundationFlow Pipeline State Machine",
            "execution": sfn_response,
        },
    }
