#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import datetime
import uuid
from customLogging.logger import safeLogger
import manifestHelper
import lasHeader
import plyHeader
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="OpenPipeline")

sfn = boto3.client(
    'stepfunctions',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)
events_client = boto3.client(
    'events',
    region_name=os.environ["AWS_REGION"],
    config=retry_config
)

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
ALLOWED_INPUT_FILEEXTENSIONS = os.environ["ALLOWED_INPUT_FILEEXTENSIONS"]
# Orchestration bus + log group for optional sub-process registration (empty = skipped)
ORCHESTRATION_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
STATE_MACHINE_LOG_GROUP_NAME = os.environ.get("STATE_MACHINE_LOG_GROUP_NAME", "")
STATE_MACHINE_LOG_GROUP_ARN = os.environ.get("STATE_MACHINE_LOG_GROUP_ARN", "")
# Each converter job definition writes its container output to its own VAMS-owned vended log group
# (`/aws/vendedlogs/Pipelines/PcPotreeViewer{PDAL,Potree}<hash>`); a container log source is
# registered only when that job's group and job definition name are both configured.
PDAL_JOB_LOG_GROUP_NAME = os.environ.get("PDAL_JOB_LOG_GROUP_NAME", "")
PDAL_JOB_LOG_GROUP_ARN = os.environ.get("PDAL_JOB_LOG_GROUP_ARN", "")
PDAL_JOB_DEFINITION_NAME = os.environ.get("PDAL_JOB_DEFINITION_NAME", "")
POTREE_JOB_LOG_GROUP_NAME = os.environ.get("POTREE_JOB_LOG_GROUP_NAME", "")
POTREE_JOB_LOG_GROUP_ARN = os.environ.get("POTREE_JOB_LOG_GROUP_ARN", "")
POTREE_JOB_DEFINITION_NAME = os.environ.get("POTREE_JOB_DEFINITION_NAME", "")
# The two Batch states of this pipeline's state machine (their CDK construct ids).
PDAL_BATCH_STATE_NAME = "PdalConverterBatchJob"
POTREE_BATCH_STATE_NAME = "PotreeConverterBatchJob"
REGISTER_DETAIL_TYPE = "pipeline.execution.register"

# The LAS header read is one or two small ranged GETs whose failure only keeps the direct path, so it
# gets short timeouts and few attempts rather than the adaptive retries above: an unreachable
# endpoint must not hold the launch for minutes. The regional us-east-1 endpoint is used for the same
# reason the container uses it (an interface endpoint's private DNS covers it).
_header_read_config = Config(connect_timeout=5, read_timeout=10,
                             retries={'max_attempts': 2, 'mode': 'standard'},
                             s3={'us_east_1_regional_endpoint': 'regional'})
_s3_clients_by_region = {}

# State-machine input field naming the LAS/LAZ input's point data record format, read from its header
# here; constructPipeline sends a format PotreeConverter cannot read through the PDAL stage. Absent
# (an E57/PLY input, an unreadable header, or an execution started before the field) keeps the route
# chosen by extension.
INPUT_LAS_POINT_FORMAT_KEY = "inputLasPointFormat"
# True when an Extra Bytes descriptor's name or description has no NUL, which PotreeConverter reads
# past (#783); constructPipeline sends such a file through PDAL. Absent keeps the route as above.
INPUT_LAS_UNTERMINATED_EXTRA_BYTES_KEY = "inputLasUnterminatedExtraBytes"


def s3_client_for_region(region):
    """An S3 client for ``region`` (empty is the deployment Region), created once per Region."""
    region = region or os.environ["AWS_REGION"]
    client = _s3_clients_by_region.get(region)
    if client is None:
        client = boto3.client('s3', region_name=region, config=_header_read_config)
        _s3_clients_by_region[region] = client
    return client


def input_las_routing_facts(input_s3_uri, bucket_region="", version_id=""):
    """The routing facts of a .las/.laz input from its header (lasHeader.read_routing_facts:
    ``pointFormat``, ``unterminatedExtraBytes``); empty for another file type or when the header
    cannot be read."""
    if os.path.splitext(input_s3_uri)[1].lower() not in lasHeader.LAS_INPUT_EXTENSIONS:
        return {}
    if not input_s3_uri.startswith("s3://") or "/" not in input_s3_uri[len("s3://"):]:
        return {}
    bucket_name, object_key = input_s3_uri[len("s3://"):].split("/", 1)
    return lasHeader.read_routing_facts(
        s3_client_for_region(bucket_region), bucket_name, object_key, version_id)

def input_ply_vertex_count(input_s3_uri, bucket_region="", version_id=""):
    """The number of vertices a .ply input's header declares (plyHeader.read_vertex_count); None for
    another file type or when the header cannot be read."""
    if os.path.splitext(input_s3_uri)[1].lower() not in plyHeader.PLY_INPUT_EXTENSIONS:
        return None
    if not input_s3_uri.startswith("s3://") or "/" not in input_s3_uri[len("s3://"):]:
        return None
    bucket_name, object_key = input_s3_uri[len("s3://"):].split("/", 1)
    return plyHeader.read_vertex_count(
        s3_client_for_region(bucket_region), bucket_name, object_key, version_id)


def abort_external_workflow(error, task_token):
    if (task_token != None and task_token != ""):
        logger.error("Aborting external task")
        sfn.send_task_failure(
            taskToken=task_token,
            error='Pipeline Failure: ' + error,
            cause='See AWS cloudwatch logs for error cause.'
        )


def batch_container_log_entry(log_group_name, log_group_arn, job_definition_name, state_name):
    """The log source for one Batch state's container: that job's vended group, streamed under
    `<jobDefinitionName>/default/` (the job definition's awslogs stream prefix is its own name).
    None when the group or the job definition is not configured."""
    if not (log_group_name or log_group_arn) or not job_definition_name:
        return None
    return {
        "logGroupArn": log_group_arn,
        "logGroupName": log_group_name,
        "logStreamName": "",
        "logStreamPrefix": f"{job_definition_name}/default/",
        "stageName": state_name,
        "sourceType": "batch",
        "label": f"{state_name} container",
    }


def register_sub_execution(orchestration_bus_name, orchestration_event_prefix,
                           sub_execution_arn, state_machine_arn):
    """Best-effort: register this sub-SFN execution + its log sources with the orchestration bus; failures are swallowed."""
    if not orchestration_bus_name or not orchestration_event_prefix:
        logger.info("Orchestration bus/prefix not configured; skipping sub-process registration")
        return
    pipeline_execution_id = manifestHelper.pipeline_execution_id_from_event_prefix(
        orchestration_event_prefix)
    if not pipeline_execution_id:
        logger.warning("Could not derive pipelineExecutionId from event prefix; skipping registration")
        return
    detail = {
        "pipelineExecutionId": pipeline_execution_id,
        "subExecution": {
            "stateMachineArn": state_machine_arn or "",
            "executionArn": sub_execution_arn or "",
            "label": "Potree viewer processing",
        },
    }
    logs = []
    if STATE_MACHINE_LOG_GROUP_NAME or STATE_MACHINE_LOG_GROUP_ARN:
        logs.append({
            "logGroupArn": STATE_MACHINE_LOG_GROUP_ARN,
            "logGroupName": STATE_MACHINE_LOG_GROUP_NAME,
            "logStreamName": "",
            "sourceType": "stateMachine",
            "label": "Potree viewer state machine",
        })
    for log_group_name, log_group_arn, job_definition_name, state_name in (
            (PDAL_JOB_LOG_GROUP_NAME, PDAL_JOB_LOG_GROUP_ARN,
             PDAL_JOB_DEFINITION_NAME, PDAL_BATCH_STATE_NAME),
            (POTREE_JOB_LOG_GROUP_NAME, POTREE_JOB_LOG_GROUP_ARN,
             POTREE_JOB_DEFINITION_NAME, POTREE_BATCH_STATE_NAME)):
        container_log = batch_container_log_entry(
            log_group_name, log_group_arn, job_definition_name, state_name)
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
    except Exception as e:  # nosec B110 - registration is best-effort
        logger.warning(f"Sub-process registration failed (non-critical): {e}")

def lambda_handler(event, context):
    """
    OpenPipeline
    Starts StepFunctions State Machine for processing 
    """

    logger.info("Event", event=event)
    logger.info(f"Context: {context}")

    responses = []

    # Get the input metadata + input-configuration S3 locations if defined
    input_metadata_s3_location = event.get('inputMetadataS3Location', '')
    input_configuration_s3_location = event.get('inputConfigurationS3Location', '')

    # Orchestration event prefix for optional sub-process registration
    orchestration_event_prefix = event.get('orchestrationEventPrefix', '')

    # Get any given additional outer/external task token to report back to (when using this pipeline as part of another state machine)
    if ('sfnExternalTaskToken' in event):
        external_sfn_task_token = event['sfnExternalTaskToken']
    else:
        external_sfn_task_token = ''

    input_s3_asset_files_uri = event['inputS3AssetFilePath']
    output_s3_asset_files_uri = event['outputS3AssetFilesPath']
    output_s3_asset_preview_uri = event['outputS3AssetPreviewPath']
    output_s3_asset_metadata_uri = event['outputS3AssetMetadataPath']
    inputOutput_s3_assetAuxiliary_files_uri = event['inputOutputS3AssetAuxiliaryFilesPath']

    #Folder check
    if (input_s3_asset_files_uri.endswith("/")):
        abort_external_workflow("Input S3 URI cannot be a folder for this pipeline", external_sfn_task_token)
        return {
            'statusCode': 400,
            'body': {
                "message": "Input S3 URI cannot be a folder"
            }
        }

    # Extract the root name and extension from the input key
    file_root, extension = os.path.splitext(input_s3_asset_files_uri)

    logger.info(f"Checking for valid file")
    # Validate the extension against exact members of the comma-separated allow list. A containment
    # test against the joined string accepts any prefix of a listed extension ('.la' against
    # '.las,.laz'), which admits a file the container cannot read.
    allowed_extensions = [ext.strip().lower() for ext in ALLOWED_INPUT_FILEEXTENSIONS.split(',')
                          if ext.strip()]

    if (not extension or extension.lower() not in allowed_extensions):
        abort_external_workflow("Pipeline cannot process file type provided", external_sfn_task_token)
        return {
            'statusCode': 400,
            'body': {
                "message": "Pipeline cannot process file type provided"
            }
        }

    # A .ply whose header declares fewer than two vertices is refused here, before the state machine
    # and its Batch jobs start (#2230): PotreeConverter exits with code 123 on a point cloud with no
    # extent. Faces play no part; a mesh with two or more vertices previews as the cloud of its
    # vertices. The header read is advisory: only a count that was read refuses the run, so an
    # unreadable header starts the run as before.
    try:
        ply_vertex_count = input_ply_vertex_count(
            input_s3_asset_files_uri, event.get("inputBucketRegion", ""), event.get("inputVersionId", ""))
    except Exception as e:  # nosec B110 - advisory read; the run starts as it did without the check
        logger.warning(f"PLY header read skipped: {e}")
        ply_vertex_count = None
    ply_refusal_message = plyHeader.too_few_points_message(ply_vertex_count)
    if ply_refusal_message:
        logger.info(f"Input PLY declares {ply_vertex_count} vertices; refusing the run")
        abort_external_workflow(ply_refusal_message, external_sfn_task_token)
        return {
            'statusCode': 400,
            'body': {
                "message": ply_refusal_message
            }
        }

    # Generate new job name
    job_name = f"PipelineJob_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{uuid.uuid4().hex[:8]}"

    # StateMachine Execution Input
    sfn_input = {
        "jobName": job_name,
        "inputS3AssetFilePath": input_s3_asset_files_uri,
        "outputS3AssetFilesPath": output_s3_asset_files_uri,
        "outputS3AssetPreviewPath": output_s3_asset_preview_uri,
        "outputS3AssetMetadataPath": output_s3_asset_metadata_uri,
        "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_uri,
        "inputMetadataS3Location": input_metadata_s3_location,
        "inputConfigurationS3Location": input_configuration_s3_location,
        # Regions of the input and output asset buckets (empty = deployment Region); constructPipeline
        # hands them to the container, which signs each bucket's requests for its Region.
        "inputBucketRegion": event.get("inputBucketRegion", ""),
        "outputBucketRegion": event.get("outputBucketRegion", ""),
        # The S3 version of the input the run reads (empty reads the current object).
        "inputVersionId": event.get("inputVersionId", ""),
        "externalSfnTaskToken": external_sfn_task_token
    }

    # A LAS/LAZ input's point data record format, from its header. Added only when it was read, so an
    # input whose header cannot be read starts exactly as it did before the field existed.
    # The same holds for the Extra Bytes check (#783): the flag is added only when it was established.
    try:
        facts = input_las_routing_facts(
            input_s3_asset_files_uri, event.get("inputBucketRegion", ""), event.get("inputVersionId", ""))
    except Exception as e:  # nosec B110 - advisory read; the run keeps the route chosen by extension
        logger.warning(f"LAS header read skipped: {e}")
        facts = {}
    if facts.get("pointFormat") is not None:
        logger.info(f"Input LAS point data record format: {facts['pointFormat']}")
        sfn_input[INPUT_LAS_POINT_FORMAT_KEY] = facts["pointFormat"]
    if facts.get("unterminatedExtraBytes") is True:
        logger.info("Input LAS Extra Bytes descriptor has an unterminated name or description")
        sfn_input[INPUT_LAS_UNTERMINATED_EXTRA_BYTES_KEY] = True

    try:
        # Start the Step Functions state machine with the bucket key and name
        logger.info(f"Starting SFN State Machine: {STATE_MACHINE_ARN}")
        logger.info(f"SFN Input: {json.dumps(sfn_input)}")

        sfn_response = sfn.start_execution(
            stateMachineArn=STATE_MACHINE_ARN,
            name=job_name,
            input=json.dumps(sfn_input)
        )

        logger.info(f"SFN Response: {sfn_response}")

        # Best-effort: register this sub-SFN execution with the VAMS execution
        register_sub_execution(
            ORCHESTRATION_BUS_NAME, orchestration_event_prefix,
            sfn_response.get("executionArn", ""), STATE_MACHINE_ARN)

        # response datetime not JSON serializable
        sfn_response["startDate"] = sfn_response["startDate"].strftime('%m-%d-%Y %H:%M:%S')

        responses.append({
            'statusCode': 200,
            'body': {
                "message": "Starting Asset Processing State Machine",
                "execution": sfn_response
            }
        })
    except Exception as e:
        logger.exception(e)
        abort_external_workflow("Internal Server Error", external_sfn_task_token)
        responses.append({
            'statusCode': 500,
            'body': {
                "message": "Internal Server Error",
            }
        })

    logger.info(f"Responses: {responses}")

    # Loop through responses and see if any have errors; If so return 500 error response
    for response in responses:
        # Keyed on the status code, not on an "error" key. Every failure route above appends a
        # body carrying only "message", so the key test matched nothing and execution fell
        # through to the success return below -- which dereferences sfn_response, unbound
        # whenever the failure happened before it was assigned.
        if response.get('statusCode', 200) >= 400:
            return response

    # Return success 200 response
    return {
        'statusCode': 200,
        'body': {
            "message": "Starting Asset Processing State Machine",
            "execution": sfn_response
        }
    }
