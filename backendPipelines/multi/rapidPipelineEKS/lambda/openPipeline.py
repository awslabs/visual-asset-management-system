#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import datetime
import time
import uuid
from customLogging.logger import safeLogger
import manifestHelper
from taskFailureBounds import bounded_task_failure
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="OpenPipelineEKS")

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

# State Machine ARN for starting pipeline execution
STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
ALLOWED_INPUT_FILEEXTENSIONS = os.environ["ALLOWED_INPUT_FILEEXTENSIONS"]
# Orchestration bus + state-machine log group for optional sub-process registration
ORCHESTRATION_BUS_NAME = os.environ.get("ORCHESTRATION_BUS_NAME", "")
STATE_MACHINE_LOG_GROUP_NAME = os.environ.get("STATE_MACHINE_LOG_GROUP_NAME", "")
STATE_MACHINE_LOG_GROUP_ARN = os.environ.get("STATE_MACHINE_LOG_GROUP_ARN", "")
REGISTER_DETAIL_TYPE = "pipeline.execution.register"


def register_sub_execution(orchestration_bus_name, orchestration_event_prefix,
                           sub_execution_arn, state_machine_arn):
    # Best-effort: report this sub-SFN execution to the orchestration bus; failures are swallowed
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
            "label": "RapidPipeline EKS processing",
        },
    }
    if STATE_MACHINE_LOG_GROUP_NAME or STATE_MACHINE_LOG_GROUP_ARN:
        detail["logs"] = [{
            "logGroupArn": STATE_MACHINE_LOG_GROUP_ARN,
            "logGroupName": STATE_MACHINE_LOG_GROUP_NAME,
            "logStreamName": "",
            "sourceType": "stateMachine",
            "label": "RapidPipeline EKS state machine",
        }]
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

def abort_external_workflow(error, task_token, context_info=None):
    """
    Abort external workflow with enhanced error reporting and retry logic
    """
    try:
        if task_token and task_token.strip():
            logger.info(f"Aborting external workflow (task token {len(task_token)} characters)")

            # Enhanced error message with context
            error_message = f'Pipeline Failure: {error}'
            cause_message = 'See AWS CloudWatch logs for detailed error cause.'

            if context_info:
                cause_message += f' Context: {context_info}'

            failure_error, failure_cause = bounded_task_failure(error_message, cause_message)

            # Add retry logic for task failure notification
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    sfn.send_task_failure(
                        taskToken=task_token,
                        error=failure_error,
                        cause=failure_cause
                    )
                    logger.info(f"Successfully sent task failure notification on attempt {attempt + 1}")
                    break

                except Exception as e:
                    logger.warning(f"Failed to send task failure notification (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    if attempt == max_retries - 1:
                        logger.error(f"Failed to notify external workflow after {max_retries} attempts: {str(e)}")
                    else:
                        import time
                        time.sleep(2 ** attempt)  # Exponential backoff
        else:
            logger.info("No external task token provided, skipping workflow abort notification")

    except Exception as e:
        logger.exception(f"Error in abort_external_workflow: {str(e)}")
        # Don't re-raise as this is a cleanup function

def validate_required_parameters(event, required_params):
    """
    Validate that all required parameters are present in the event
    """
    missing_params = []
    invalid_params = []

    for param in required_params:
        if param not in event:
            missing_params.append(param)
        elif event[param] is None:
            invalid_params.append(f"{param} (null)")
        elif isinstance(event[param], str) and not event[param].strip():
            invalid_params.append(f"{param} (empty)")

    if missing_params or invalid_params:
        error_details = []
        if missing_params:
            error_details.append(f"Missing: {', '.join(missing_params)}")
        if invalid_params:
            error_details.append(f"Invalid: {', '.join(invalid_params)}")
        return False, "; ".join(error_details)

    return True, None

def validate_s3_uri(uri, param_name):
    """
    Validate S3 URI format and structure
    """
    if not uri or not isinstance(uri, str):
        return False, f"{param_name}: S3 URI cannot be empty"

    if not uri.startswith('s3://'):
        return False, f"{param_name}: Must be a valid S3 URI starting with 's3://'"

    # Basic structure validation
    parts = uri.replace('s3://', '').split('/')
    if len(parts) < 2 or not parts[0]:
        return False, f"{param_name}: Invalid S3 URI format, must include bucket and key"

    # We now accept paths with trailing slashes - they'll be handled
    # appropriately when the path is used

    return True, None

def lambda_handler(event, context):
    """
    OpenPipelineEKS - Starts StepFunctions State Machine for EKS processing with comprehensive error handling
    """
    # Initialize execution context
    execution_id = context.aws_request_id if context else "unknown"
    start_time = datetime.datetime.now()

    logger.info(f"OpenPipelineEKS execution started - Request ID: {execution_id}")
    logger.info(f"Function name: {context.function_name if context else 'unknown'}")
    logger.info(f"Remaining time: {context.get_remaining_time_in_millis() if context else 'unknown'}ms")

    # Variable for external task token (for abort_external_workflow)
    external_sfn_task_token = ""

    if event:
        external_sfn_task_token = event.get('sfnExternalTaskToken', '')

    try:
        # Enhanced event logging
        try:
            event_str = json.dumps(event) if event else "null"
            event_size = len(event_str.encode('utf-8'))
            logger.info(f"Event size: {event_size} bytes")

            if isinstance(event, dict):
                logger.info(f"Event keys: {list(event.keys())}")

            # Log full event if small enough
            if event_size < 2000:
                logger.info("Event", event=event)
            else:
                logger.info("Event too large to log in full")

        except Exception as log_error:
            logger.warning(f"Could not log event details: {log_error}")

        # Validate event is not None or empty
        if not event:
            error_msg = "Event is null or empty"
            logger.error(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "event_validation"})
            return {
                'statusCode': 400,
                'body': {
                    "message": error_msg,
                    "requestId": execution_id
                }
            }

        # Validate required parameters
        required_params = [
            'inputS3AssetFilePath',
            'outputS3AssetFilesPath',
            'outputS3AssetPreviewPath',
            'outputS3AssetMetadataPath',
            'inputOutputS3AssetAuxiliaryFilesPath',
        ]

        is_valid, error_message = validate_required_parameters(event, required_params)
        if not is_valid:
            error_msg = f"Parameter validation failed: {error_message}"
            logger.error(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "parameter_validation"})
            return {
                'statusCode': 400,
                'body': {
                    "message": "Bad Request - Missing or invalid parameters",
                    "error": error_message,
                    "requestId": execution_id
                }
            }

        # Extract and validate parameters with enhanced error handling
        try:
            # Get optional parameters with defaults
            input_metadata_s3_location = event.get('inputMetadataS3Location', '')
            input_configuration_s3_location = event.get('inputConfigurationS3Location', '')
            orchestration_event_prefix = event.get('orchestrationEventPrefix', '')
            asset_id = event.get('assetId', '')
            # The S3 version the run reads its input at; "" reads the current object.
            input_version_id = event.get('inputVersionId', '')
            # The input's asset-relative path (manifest relativePath); "" from an older Lambda.
            input_relative_path = event.get('inputRelativePath', '')
            external_sfn_task_token = event.get('sfnExternalTaskToken', '')

            # Get required parameters
            input_s3_asset_files_uri = event['inputS3AssetFilePath']
            output_s3_asset_files_uri = event['outputS3AssetFilesPath']
            output_s3_asset_preview_uri = event['outputS3AssetPreviewPath']
            output_s3_asset_metadata_uri = event['outputS3AssetMetadataPath']
            inputOutput_s3_assetAuxiliary_files_uri = event['inputOutputS3AssetAuxiliaryFilesPath']
            # outputType now travels in the input configuration (read by consolidated_handler);
            # the threaded value is a transition fallback and may be empty.
            output_file_type = event.get('outputFileType', '')

            logger.info(f"External task token present: {bool(external_sfn_task_token)}")
            logger.info(f"Input file: {input_s3_asset_files_uri}")
            logger.info(f"Output type: {output_file_type}")

        except KeyError as e:
            error_msg = f"Missing required parameter: {str(e)}"
            logger.error(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "parameter_extraction"})
            return {
                'statusCode': 400,
                'body': {
                    "message": "Bad Request - Missing required parameter",
                    "error": error_msg,
                    "requestId": execution_id
                }
            }

        # Validate S3 URIs
        s3_uris_to_validate = [
            (input_s3_asset_files_uri, 'inputS3AssetFilePath'),
            (output_s3_asset_files_uri, 'outputS3AssetFilesPath'),
            (output_s3_asset_preview_uri, 'outputS3AssetPreviewPath'),
            (output_s3_asset_metadata_uri, 'outputS3AssetMetadataPath'),
            (inputOutput_s3_assetAuxiliary_files_uri, 'inputOutputS3AssetAuxiliaryFilesPath')
        ]

        for uri, param_name in s3_uris_to_validate:
            is_valid, error_message = validate_s3_uri(uri, param_name)
            if not is_valid:
                logger.error(error_message)
                abort_external_workflow(error_message, external_sfn_task_token, {"function": "openPipeline", "stage": "s3_validation"})
                return {
                    'statusCode': 400,
                    'body': {
                        "message": "Bad Request - Invalid S3 URI",
                        "error": error_message,
                        "requestId": execution_id
                    }
                }

        # Extract and validate file extension
        try:
            file_root, extension = os.path.splitext(input_s3_asset_files_uri)
            logger.info(f"Input file extension: {extension}")

            # Validate file extension
            if not extension or extension == '':
                error_msg = f"Input file has no extension: {input_s3_asset_files_uri}"
                logger.error(error_msg)
                abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "extension_validation"})
                return {
                    'statusCode': 400,
                    'body': {
                        "message": "Bad Request - File has no extension",
                        "error": error_msg,
                        "requestId": execution_id
                    }
                }

            # Check allowed file extensions
            allowed_extensions = [ext.strip().lower() for ext in ALLOWED_INPUT_FILEEXTENSIONS.split(',')]
            if extension.lower() not in allowed_extensions:
                error_msg = f"Unsupported file extension '{extension}'. Allowed extensions: {', '.join(allowed_extensions)}"
                logger.error(error_msg)
                abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "extension_validation"})
                return {
                    'statusCode': 400,
                    'body': {
                        "message": "Bad Request - Unsupported file type",
                        "error": error_msg,
                        "supportedExtensions": allowed_extensions,
                        "requestId": execution_id
                    }
                }

        except Exception as e:
            error_msg = f"Error processing file extension: {str(e)}"
            logger.exception(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "extension_processing"})
            return {
                'statusCode': 500,
                'body': {
                    "message": "Internal Server Error - File processing failed",
                    "error": error_msg,
                    "requestId": execution_id
                }
            }

        # Generate job name with enhanced uniqueness
        try:
            timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]  # Include milliseconds
            job_name = f"PipelineJobEKS_{timestamp}_{uuid.uuid4().hex[:8]}"
            logger.info(f"Generated job name: {job_name}")

        except Exception as e:
            error_msg = f"Error generating job name: {str(e)}"
            logger.exception(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "job_name_generation"})
            return {
                'statusCode': 500,
                'body': {
                    "message": "Internal Server Error - Job name generation failed",
                    "error": error_msg,
                    "requestId": execution_id
                }
            }

        # Validate environment variables
        try:
            if not STATE_MACHINE_ARN:
                error_msg = "STATE_MACHINE_ARN not configured"
                logger.error(error_msg)
                abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "environment_validation"})
                return {
                    'statusCode': 500,
                    'body': {
                        "message": "Internal Server Error - Configuration missing",
                        "error": error_msg,
                        "requestId": execution_id
                    }
                }

            logger.info(f"Using State Machine ARN: {STATE_MACHINE_ARN}")

        except Exception as e:
            error_msg = f"Error validating environment: {str(e)}"
            logger.exception(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "environment_validation"})
            return {
                'statusCode': 500,
                'body': {
                    "message": "Internal Server Error - Environment validation failed",
                    "error": error_msg,
                    "requestId": execution_id
                }
            }

        # Create StateMachine Execution Input with validation
        try:
            sfn_input = {
                "jobName": job_name,
                "inputS3AssetFilePath": input_s3_asset_files_uri,
                "outputS3AssetFilesPath": output_s3_asset_files_uri,
                "outputS3AssetPreviewPath": output_s3_asset_preview_uri,
                "outputS3AssetMetadataPath": output_s3_asset_metadata_uri,
                "inputOutputS3AssetAuxiliaryFilesPath": inputOutput_s3_assetAuxiliary_files_uri,
                "inputMetadataS3Location": input_metadata_s3_location,
                "inputConfigurationS3Location": input_configuration_s3_location,
                "assetId": asset_id,
                "inputVersionId": input_version_id,
                "inputRelativePath": input_relative_path,
                "externalSfnTaskToken": external_sfn_task_token,
                "outputFileType": output_file_type
            }

            # Validate SFN input size
            sfn_input_str = json.dumps(sfn_input)
            sfn_input_size = len(sfn_input_str.encode('utf-8'))
            logger.info(f"SFN input size: {sfn_input_size} bytes")

            # Step Functions has a 256KB limit for input
            if sfn_input_size > 256 * 1024:
                error_msg = f"SFN input size ({sfn_input_size} bytes) exceeds 256KB limit"
                logger.error(error_msg)
                abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "sfn_input_validation"})
                return {
                    'statusCode': 400,
                    'body': {
                        "message": "Bad Request - Input too large",
                        "error": error_msg,
                        "requestId": execution_id
                    }
                }

        except Exception as e:
            error_msg = f"Error creating SFN input: {str(e)}"
            logger.exception(error_msg)
            abort_external_workflow(error_msg, external_sfn_task_token, {"function": "openPipeline", "stage": "sfn_input_creation"})
            return {
                'statusCode': 500,
                'body': {
                    "message": "Internal Server Error - SFN input creation failed",
                    "error": error_msg,
                    "requestId": execution_id
                }
            }

        # Start the Step Functions state machine with retry logic
        try:
            logger.info(f"Starting EKS SFN State Machine: {STATE_MACHINE_ARN}")
            logger.info(f"Job name: {job_name}")

            # Add retry logic for Step Functions start_execution
            max_retries = 3
            last_error = None

            for attempt in range(max_retries):
                try:
                    logger.info(f"SFN start attempt {attempt + 1}/{max_retries}")

                    sfn_response = sfn.start_execution(
                        stateMachineArn=STATE_MACHINE_ARN,
                        name=job_name,
                        input=sfn_input_str
                    )

                    logger.info(f"SFN execution started successfully: {sfn_response['executionArn']}")

                    # Best-effort: register this sub-SFN execution with the VAMS execution
                    register_sub_execution(
                        ORCHESTRATION_BUS_NAME, orchestration_event_prefix,
                        sfn_response.get("executionArn", ""), STATE_MACHINE_ARN)
                    break

                except Exception as e:
                    last_error = e
                    logger.warning(f"SFN start attempt {attempt + 1} failed: {str(e)}")

                    if attempt == max_retries - 1:
                        raise last_error

                    # Exponential backoff
                    import time
                    wait_time = 2 ** attempt
                    logger.info(f"Waiting {wait_time}s before retry")
                    time.sleep(wait_time)

            # Format response datetime for JSON serialization
            if 'startDate' in sfn_response:
                sfn_response["startDate"] = sfn_response["startDate"].strftime('%m-%d-%Y %H:%M:%S')

            # Calculate execution time
            execution_time = (datetime.datetime.now() - start_time).total_seconds()
            logger.info(f"OpenPipeline execution completed successfully in {execution_time:.2f} seconds")

            # Success response
            return {
                'statusCode': 200,
                'body': {
                    "message": "Starting Asset Processing State Machine with EKS",
                    "execution": sfn_response,
                    "jobName": job_name,
                    "requestId": execution_id,
                    "executionTime": execution_time
                }
            }

        except Exception as e:
            error_msg = f"Failed to start Step Functions execution: {str(e)}"
            logger.exception(error_msg)

            # Enhanced error context
            error_context = {
                "function": "openPipeline",
                "stage": "sfn_execution",
                "state_machine_arn": STATE_MACHINE_ARN,
                "job_name": job_name,
                "input_file": input_s3_asset_files_uri
            }

            abort_external_workflow(error_msg, external_sfn_task_token, error_context)

            return {
                'statusCode': 500,
                'body': {
                    "message": "Internal Server Error - Failed to start processing",
                    "error": error_msg,
                    "requestId": execution_id,
                    "context": error_context
                }
            }

    except Exception as e:
        # Top-level exception handler
        execution_time = (datetime.datetime.now() - start_time).total_seconds()

        logger.exception(f"Unexpected error in OpenPipelineEKS: {str(e)}")
        logger.error(f"Error type: {type(e).__name__}")
        logger.error(f"Execution time before error: {execution_time:.2f} seconds")

        # Enhanced error context
        error_context = {
            "function": "openPipeline",
            "stage": "top_level_handler",
            "execution_time": execution_time,
            "error_type": type(e).__name__
        }

        abort_external_workflow(f"Unexpected error: {str(e)}", external_sfn_task_token, error_context)

        return {
            'statusCode': 500,
            'body': {
                "message": "Internal Server Error",
                "error": str(e),
                "errorType": type(e).__name__,
                "requestId": execution_id,
                "executionTime": execution_time,
                "context": error_context
            }
        }
