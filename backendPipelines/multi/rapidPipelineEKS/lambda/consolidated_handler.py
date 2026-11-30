#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Consolidated Lambda handler for EKS pipeline operations.
This single handler replaces multiple Lambda functions by using an operation parameter
to route requests to the appropriate handler logic.
"""

import os
import boto3
import json
import re
import shlex
import uuid
import time
import sys
from botocore.exceptions import ClientError

from botocore.config import Config
from taskFailureBounds import bounded_task_failure

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

# Initialize Step Functions client for task token callbacks
sfn = boto3.client('stepfunctions', config=retry_config)

# Import custom logging utilities
from customLogging.logger import safeLogger
logger = safeLogger(service="ConsolidatedEksHandler")

import manifestHelper

# Import Kubernetes utilities
from kubernetes_utils import (
    get_k8s_client,
    create_job,
    check_job_status,
    get_pod_logs_for_job,
    delete_job,
    with_retries
)
# Initialize AWS clients
s3 = boto3.client('s3', config=retry_config)
sfn = boto3.client('stepfunctions', config=retry_config)

# Get environment variables with defaults
CLUSTER_NAME = os.environ.get('EKS_CLUSTER_NAME')
# Maximum pod runtime. The default matches the shipped useEks.jobTimeout so a deployment whose Lambda
# predates this variable behaves exactly as before rather than falling back to something shorter.
JOB_TIMEOUT_SECONDS = int(os.environ.get('EKS_JOB_TIMEOUT_SECONDS') or 7200)
# The rest of the job spec. Every default below is the literal this handler used to hardcode, and
# each equals the shipped useEks value -- so a Lambda predating these variables, or a deployment
# that has not tuned them, produces a byte-identical job spec.
JOB_MEMORY = os.environ.get('EKS_JOB_MEMORY') or '16Gi'
JOB_CPU = os.environ.get('EKS_JOB_CPU') or '2000m'
JOB_BACKOFF_LIMIT = int(os.environ.get('EKS_JOB_BACKOFF_LIMIT') or 2)
JOB_TTL_SECONDS_AFTER_FINISHED = int(
    os.environ.get('EKS_JOB_TTL_SECONDS_AFTER_FINISHED') or 600)
CONTAINER_IMAGE_URI = os.environ.get('CONTAINER_IMAGE_URI')
# Labels naming the pipeline (vams/pipeline) for the Job and its pods, as a JSON object set by the CDK
# construct, as the other pipelines tag their AWS Batch jobs and ECS tasks.
PIPELINE_JOB_LABELS = json.loads(os.environ.get('PIPELINE_JOB_LABELS') or '{}')
NAMESPACE = os.environ.get('KUBERNETES_NAMESPACE', 'default')
REGION = os.environ.get('AWS_REGION', 'us-west-2')
ALLOWED_INPUT_FILEEXTENSIONS = os.environ.get('ALLOWED_INPUT_FILEEXTENSIONS',
                                             '.glb,.gltf,.fbx,.obj,.stl,.ply,.usd,.usdz,.dae,.abc')

# The run-ended marker: an object PIPELINE_END writes before it deletes the run's Kubernetes job, and
# RUN_JOB looks for after it creates one (see handle_run_job). It is keyed by the Kubernetes job name,
# which CONSTRUCT_PIPELINE makes unique per run, so neither payload carries its location. The bucket is
# the auxiliary bucket, named in RUN_ENDED_MARKER_BUCKET; its lifecycle rule for this prefix expires the
# markers, so nothing here deletes them.
RUN_ENDED_MARKER_PREFIX = "pipelines/rapid-pipeline-eks/run-ended/"
# The k8sJobName values PIPELINE_END is handed when no job was created.
NO_JOB_NAMES = frozenset({'failure-before-creation', 'unknown'})
# A Kubernetes object name (a DNS subdomain), so a marker key stays a single segment under the prefix.
# Matched with fullmatch, so a trailing newline does not pass.
K8S_OBJECT_NAME_PATTERN = re.compile(r'[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?')

# The run-jobs records: one empty object per job name CONSTRUCT_PIPELINE puts in a manifest, under the
# Step Functions execution's name, in the same bucket as the markers. They are how EXECUTION_END_CLEANUP
# finds the jobs of an execution that ended without PIPELINE_END; their lifecycle rule expires them.
RUN_JOBS_RECORD_PREFIX = "pipelines/rapid-pipeline-eks/run-jobs/"
# The execution names a record is kept under: what VAMS starts executions with
# (PipelineJobEKS_<timestamp>_<hex>), within Step Functions' 80-character limit, and never a key separator.
EXECUTION_NAME_PATTERN = re.compile(r'[A-Za-z0-9_-]{1,80}')
# The execution statuses EXECUTION_END_CLEANUP acts on. A SUCCEEDED run went through PipelineEndSuccess,
# and a RUNNING one is still using its job.
EXECUTION_END_STATUSES = frozenset({'ABORTED', 'TIMED_OUT', 'FAILED'})


def run_ended_marker_location(k8s_job_name):
    """
    The (bucket, key) of the run-ended marker for a Kubernetes job.

    Returns None when no marker bucket is configured, or when the name is a no-job placeholder or not
    a Kubernetes object name.
    """
    bucket = os.environ.get('RUN_ENDED_MARKER_BUCKET', '')
    if (not bucket or not isinstance(k8s_job_name, str) or k8s_job_name in NO_JOB_NAMES
            or not K8S_OBJECT_NAME_PATTERN.fullmatch(k8s_job_name)):
        return None
    return bucket, f"{RUN_ENDED_MARKER_PREFIX}{k8s_job_name}"


def run_jobs_record_prefix(execution_name):
    """
    The (bucket, key prefix) of an execution's run-jobs records, or None when no bucket is configured or
    the name is not one a record is kept under.
    """
    bucket = os.environ.get('RUN_ENDED_MARKER_BUCKET', '')
    if (not bucket or not isinstance(execution_name, str)
            or not EXECUTION_NAME_PATTERN.fullmatch(execution_name)):
        return None
    return bucket, f"{RUN_JOBS_RECORD_PREFIX}{execution_name}/"


def write_run_job_record(execution_name, k8s_job_name):
    """
    Record that this execution may create this Kubernetes job. Never raises: a record that cannot be
    written is logged, and the run goes on (a stopped execution's job then runs until its deadline).

    Returns:
        bool: whether the record was written
    """
    location = run_jobs_record_prefix(execution_name)
    if location is None or not K8S_OBJECT_NAME_PATTERN.fullmatch(str(k8s_job_name)):
        logger.warning(f"No run-jobs record written for execution {execution_name}: "
                       "RUN_ENDED_MARKER_BUCKET is not set or a name is not usable")
        return False

    bucket, prefix = location
    key = f"{prefix}{k8s_job_name}"
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=b"")
        logger.info(f"Wrote run-jobs record s3://{bucket}/{key}")
        return True
    except Exception as e:
        logger.error(f"Could not write run-jobs record s3://{bucket}/{key}: {str(e)}")
        return False


def list_run_job_names(execution_name):
    """
    The Kubernetes job names recorded for an execution. Raises if the records cannot be listed.
    """
    bucket, prefix = run_jobs_record_prefix(execution_name)
    names = []
    token = None
    while True:
        request = {'Bucket': bucket, 'Prefix': prefix}
        if token:
            request['ContinuationToken'] = token
        page = s3.list_objects_v2(**request)
        for entry in page.get('Contents') or []:
            name = entry.get('Key', '')[len(prefix):]
            if name not in NO_JOB_NAMES and K8S_OBJECT_NAME_PATTERN.fullmatch(name):
                names.append(name)
            else:
                logger.warning(f"Skipping run-jobs record s3://{bucket}/{entry.get('Key', '')}: "
                               "not a Kubernetes job name")
        token = page.get('NextContinuationToken')
        if not page.get('IsTruncated') or not token:
            return names


def write_run_ended_marker(k8s_job_name):
    """
    Record that the run of this Kubernetes job has ended. Never raises: a marker that cannot be written
    is logged, and the caller still deletes the job.

    Returns:
        bool: whether the marker was written
    """
    location = run_ended_marker_location(k8s_job_name)
    if location is None:
        logger.warning(f"No run-ended marker written for job {k8s_job_name}: "
                       "RUN_ENDED_MARKER_BUCKET is not set or the name is not a job name")
        return False

    bucket, key = location
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=b"")
        logger.info(f"Wrote run-ended marker s3://{bucket}/{key}")
        return True
    except Exception as e:
        logger.error(f"Could not write run-ended marker s3://{bucket}/{key}: {str(e)}")
        return False


def run_ended_marker_present(k8s_job_name):
    """
    Whether PIPELINE_END has recorded that the run of this Kubernetes job has ended. A check that cannot
    be made is logged and answered False, so the job is kept.
    """
    location = run_ended_marker_location(k8s_job_name)
    if location is None:
        logger.warning(f"Run-ended marker not checked for job {k8s_job_name}: "
                       "RUN_ENDED_MARKER_BUCKET is not set or the name is not a job name")
        return False

    bucket, key = location
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        if str(e.response.get('Error', {}).get('Code', '')) in ('404', 'NoSuchKey', 'NotFound'):
            return False
        logger.warning(f"Could not check run-ended marker s3://{bucket}/{key}, keeping job "
                       f"{k8s_job_name}: {str(e)}")
        return False
    except Exception as e:
        logger.warning(f"Could not check run-ended marker s3://{bucket}/{key}, keeping job "
                       f"{k8s_job_name}: {str(e)}")
        return False


# How many times RUN_JOB calls delete_job for a job created after its run ended. One call is one round
# of with_retries (three requests); a round that fails is followed by another, as PIPELINE_END follows a
# failed cleanup with a second delete.
LATE_JOB_DELETE_ROUNDS = 2


def delete_late_job(k8s_job_name):
    """
    Delete a job RUN_JOB created, or may have created, after its run ended. Nothing else deletes such a
    job, so a failed delete is tried again. Never raises.

    Returns:
        bool: whether the job was deleted (or did not exist)
    """
    for round_number in range(1, LATE_JOB_DELETE_ROUNDS + 1):
        try:
            if delete_job(k8s_job_name, namespace=NAMESPACE):
                return True
        except Exception as e:
            logger.warning(f"Deleting job {k8s_job_name} raised: {str(e)}")
        logger.warning(f"Deleting job {k8s_job_name} failed (round {round_number} of "
                       f"{LATE_JOB_DELETE_ROUNDS})")
    logger.error(f"Could not delete job {k8s_job_name}, created after its run ended; it runs until "
                 "activeDeadlineSeconds")
    return False


def validate_required_parameters(event, required_params, operation_name):
    """
    Utility function to validate required parameters for any operation.

    Args:
        event: The event dictionary
        required_params: List of required parameter names
        operation_name: Name of the operation for error messages

    Returns:
        tuple: (is_valid, error_message, missing_params)
    """
    if not isinstance(event, dict):
        return False, f"{operation_name}: Event must be a dictionary", []

    missing_params = []
    for param in required_params:
        if param not in event or event[param] is None:
            missing_params.append(param)
        elif isinstance(event[param], str) and not event[param].strip():
            missing_params.append(f"{param} (empty string)")

    if missing_params:
        error_msg = f"{operation_name}: Missing or empty required parameters: {', '.join(missing_params)}"
        return False, error_msg, missing_params

    return True, None, []

def validate_s3_uri(uri, param_name):
    """
    Validate S3 URI format.

    Args:
        uri: The S3 URI to validate
        param_name: Parameter name for error messages

    Returns:
        tuple: (is_valid, error_message)
    """
    if not uri or not isinstance(uri, str):
        return False, f"{param_name}: S3 URI cannot be empty"

    if not uri.startswith('s3://'):
        return False, f"{param_name}: Must be a valid S3 URI starting with 's3://'"

    parts = uri.replace('s3://', '').split('/')
    if len(parts) < 2 or not parts[0]:  # Must have bucket and at least one path component
        return False, f"{param_name}: Invalid S3 URI format, must include bucket and key"

    return True, None

def extract_s3_components(s3_uri):
    """
    Extract bucket and key from S3 URI.

    Args:
        s3_uri: The S3 URI to parse

    Returns:
        tuple: (bucket, key) or (None, None) if invalid
    """
    try:
        if not s3_uri.startswith('s3://'):
            return None, None
        parts = s3_uri.replace('s3://', '').split('/', 1)
        if len(parts) != 2:
            return None, None

        bucket = parts[0]
        key = parts[1]

        return bucket, key
    except Exception:
        return None, None

def validate_file_extension(file_path, allowed_extensions_str):
    """
    Validate file extension against allowed extensions.

    Args:
        file_path: Path to the file
        allowed_extensions_str: Comma-separated string of allowed extensions

    Returns:
        tuple: (is_valid, error_message, extension)
    """
    if not file_path:
        return False, "File path cannot be empty", None

    _, extension = os.path.splitext(file_path)
    extension = extension.lower()

    allowed_extensions = [ext.strip().lower() for ext in allowed_extensions_str.split(',')]

    if extension not in allowed_extensions:
        return False, f"Unsupported file extension '{extension}'. Allowed: {', '.join(allowed_extensions)}", extension

    return True, None, extension

def create_error_response(status_code, operation, error_message, details=None):
    """
    Create standardized error response.

    Args:
        status_code: HTTP status code
        operation: Operation name
        error_message: Error message
        details: Additional details (optional)

    Returns:
        dict: Standardized error response
    """
    response = {
        'statusCode': status_code,
        'body': {
            "operation": operation,
            "message": error_message
        }
    }

    if details:
        response['body']['details'] = details

    return response

class ExecutionEndCleanupIncomplete(Exception):
    """An EXECUTION_END_CLEANUP that did not complete, raised out of lambda_handler (see there)."""


def lambda_handler(event, context):
    """
    Lambda entry point: runs the operation the event names (see route_operation) and returns its result.

    An EXECUTION_END_CLEANUP that did not complete (a 5xx result: the records could not be listed, a
    job could not be deleted, or the handler failed) is raised as ExecutionEndCleanupIncomplete instead.
    Amazon EventBridge invokes that operation asynchronously, and Lambda retries an asynchronous
    invocation only when the function fails, so a returned error would end it with the job still
    running. The cleanup is idempotent, so the retry runs all of it again. Its 403 and 400 rejections
    are returned: a retry would be rejected the same way. The exception text carries only the status,
    not the event. Every other operation is a Step Functions task, invoked synchronously, whose Catch
    and Choice states read the returned body, so those results are always returned.
    """
    result = route_operation(event, context)
    operation = event.get('operation') if isinstance(event, dict) else None
    status = result.get('statusCode') if isinstance(result, dict) else None
    if (isinstance(operation, str) and operation.strip().upper() == 'EXECUTION_END_CLEANUP'
            and isinstance(status, int) and status >= 500):
        logger.error(f"EXECUTION_END_CLEANUP returned status {status}; failing the invocation so that "
                     "Lambda retries it")
        raise ExecutionEndCleanupIncomplete(
            f"EXECUTION_END_CLEANUP did not complete (status {status}); failed so that Lambda retries "
            "the asynchronous invocation")
    return result


def route_operation(event, context):
    """
    Main handler that routes operations to the appropriate function with comprehensive error handling
    based on the 'operation' parameter in the event.
    """
    # Initialize execution context
    execution_id = context.aws_request_id if context else "unknown"
    start_time = time.time()

    logger.info(f"ConsolidatedEksHandler execution started - Request ID: {execution_id}")
    logger.info(f"Function name: {context.function_name if context else 'unknown'}")
    logger.info(f"Function version: {context.function_version if context else 'unknown'}")
    logger.info(f"Remaining time: {context.get_remaining_time_in_millis() if context else 'unknown'}ms")

    try:
        # Enhanced event logging with size validation
        try:
            if event is None:
                logger.error("Event is None")
                return create_error_response(400, "UNKNOWN", "Event is null", {"requestId": execution_id})

            event_str = json.dumps(event)
            event_size = len(event_str.encode('utf-8'))
            logger.info(f"Event size: {event_size} bytes")

            # Log event structure
            if isinstance(event, dict):
                event_keys = list(event.keys())
                logger.info(f"Event keys: {event_keys}")
            else:
                logger.info(f"Event type: {type(event)}")

            # Log full event if small enough
            if event_size < 2000:
                logger.info("Received event", event=event)
            else:
                logger.info("Event too large to log in full")

        except Exception as log_error:
            logger.warning(f"Could not log event details: {log_error}")
            # Continue processing even if logging fails

        # Validate event structure
        if not isinstance(event, dict):
            error_msg = f"Event must be a dictionary, got {type(event)}"
            logger.error(error_msg)
            return create_error_response(400, "UNKNOWN", error_msg, {"requestId": execution_id})

        # Extract operation from event with validation
        operation = event.get('operation')
        if not operation:
            error_msg = "Missing 'operation' parameter in event"
            logger.error(error_msg)
            return create_error_response(400, "UNKNOWN", error_msg, {"requestId": execution_id})

        if not isinstance(operation, str):
            error_msg = f"Operation must be a string, got {type(operation)}"
            logger.error(error_msg)
            return create_error_response(400, "UNKNOWN", error_msg, {"requestId": execution_id})

        operation = operation.strip().upper()
        logger.info(f"Operation: {operation}")

        # Validate operation is supported
        supported_operations = ['CONSTRUCT_PIPELINE', 'RUN_JOB', 'CHECK_JOB', 'PIPELINE_END',
                                'EXECUTION_END_CLEANUP']
        if operation not in supported_operations:
            error_msg = f"Unknown operation: {operation}. Supported operations: {', '.join(supported_operations)}"
            logger.error(error_msg)
            return create_error_response(400, operation, error_msg, {
                "supportedOperations": supported_operations,
                "requestId": execution_id
            })

        # Check remaining execution time before processing
        if context:
            remaining_time = context.get_remaining_time_in_millis()
            if remaining_time < 30000:  # Less than 30 seconds
                logger.warning(f"Low remaining execution time: {remaining_time}ms for operation {operation}")

        # Route to the appropriate handler with enhanced error handling
        logger.info(f"Routing to handler for operation: {operation}")

        try:
            if operation == 'CONSTRUCT_PIPELINE':
                result = handle_construct_pipeline(event)
            elif operation == 'RUN_JOB':
                result = handle_run_job(event)
            elif operation == 'CHECK_JOB':
                result = handle_check_job(event)
            elif operation == 'PIPELINE_END':
                result = handle_pipeline_end(event)
            elif operation == 'EXECUTION_END_CLEANUP':
                result = handle_execution_end_cleanup(event)
            else:
                # This should not happen due to validation above, but keeping for safety
                error_msg = f"Unhandled operation: {operation}"
                logger.error(error_msg)
                return create_error_response(500, operation, error_msg, {"requestId": execution_id})

            # Validate and enhance result
            if not isinstance(result, dict):
                logger.warning(f"Handler returned non-dict result: {type(result)}")
                result = {"statusCode": 200, "body": result}

            # Add execution metadata to successful responses
            if result.get('statusCode', 200) < 400:
                execution_time = time.time() - start_time
                if isinstance(result.get('body'), dict):
                    result['body']['requestId'] = execution_id
                    result['body']['executionTime'] = execution_time
                    result['body']['operation'] = operation

                logger.info(f"Operation {operation} completed successfully in {execution_time:.2f} seconds")
            else:
                logger.warning(f"Operation {operation} returned error status: {result.get('statusCode')}")

            return result

        except ValueError as ve:
            # Handle validation and configuration errors
            error_msg = f"Validation error in {operation}: {str(ve)}"
            logger.error(error_msg)
            return create_error_response(400, operation, error_msg, {
                "errorType": "ValidationError",
                "requestId": execution_id
            })

        except ClientError as ce:
            # Handle AWS service errors
            error_code = ce.response.get('Error', {}).get('Code', 'Unknown')
            error_msg = f"AWS service error in {operation}: {str(ce)}"
            logger.error(error_msg)
            logger.error(f"AWS Error Code: {error_code}")

            return create_error_response(500, operation, error_msg, {
                "errorType": "AWSServiceError",
                "awsErrorCode": error_code,
                "requestId": execution_id
            })

        except Exception as e:
            # Handle unexpected errors from operation handlers
            error_msg = f"Unexpected error in {operation}: {str(e)}"
            logger.exception(error_msg)

            # Add detailed error context
            error_context = {
                "operation": operation,
                "errorType": type(e).__name__,
                "requestId": execution_id,
                "executionTime": time.time() - start_time
            }

            return create_error_response(500, operation, error_msg, error_context)

    except Exception as e:
        # Top-level exception handler for critical errors
        execution_time = time.time() - start_time

        logger.exception(f"Critical error in ConsolidatedEksHandler: {str(e)}")
        logger.error(f"Error type: {type(e).__name__}")
        logger.error(f"Execution time before error: {execution_time:.2f} seconds")

        # Log system information for debugging
        try:
            import sys
            system_info = {
                "python_version": sys.version,
                "lambda_runtime": os.environ.get('AWS_EXECUTION_ENV', 'unknown'),
                "memory_limit": os.environ.get('AWS_LAMBDA_FUNCTION_MEMORY_SIZE', 'unknown'),
                "function_name": os.environ.get('AWS_LAMBDA_FUNCTION_NAME', 'unknown'),
                "region": os.environ.get('AWS_REGION', 'unknown')
            }
            logger.error(f"System information: {system_info}")
        except Exception as sys_error:
            logger.warning(f"Could not gather system information: {sys_error}")

        # Return comprehensive error response
        return {
            'statusCode': 500,
            'body': {
                "message": "Critical system error",
                "error": str(e),
                "errorType": type(e).__name__,
                "operation": "UNKNOWN",
                "requestId": execution_id,
                "executionTime": execution_time,
                "details": "A critical error occurred in the consolidated handler"
            }
        }

def input_relative_subdir_of(event, input_s3_asset_file_key):
    """The input file's folder within the asset as a key prefix ('parts/housing/', or ''): the folder of
    its manifest relativePath (``inputRelativePath``) when the event carries one, which holds for an
    asset created on an existing bucket folder and for a chained step's input alike; else located by
    the threaded assetId (``relative_subdir_from_asset_id``). Only the path's first '/' is removed and
    empty segments are kept: '//pump.glb' is its own file in the empty-named folder ('/'), not
    '/pump.glb'."""
    relative = event.get('inputRelativePath') or ''
    relative = (relative[1:] if relative.startswith('/') else relative).rstrip('/')
    if relative:
        return relative.rsplit('/', 1)[0] + '/' if '/' in relative else ''
    return relative_subdir_from_asset_id(input_s3_asset_file_key, event.get('assetId', ''))


def relative_subdir_from_asset_id(input_s3_asset_file_key, asset_id):
    """The input file's folder within the asset as a key prefix, located by the threaded assetId within
    the file's full S3 key ('base/xidM/parts/housing/pump.glb' + 'xidM' -> 'parts/housing/'). Yields ''
    when the assetId names no segment of the key, so an asset whose base location key does not
    contain it writes at the output root rather than at a guessed depth.

    The asset-relative part of a key is not recoverable from the key alone: an asset's root prefix
    within its bucket is configurable per bucket (baseAssetsPrefix) and per asset (assetLocation).
    The assetId is a workflow state variable, threaded from the manifest through vamsExecute and
    openPipeline, and is empty for a direct invoke that carries no workflow context.
    """
    if not asset_id:
        return ""
    segments = (input_s3_asset_file_key or "").split("/")
    if asset_id not in segments:
        return ""
    return "".join(segment + "/" for segment in segments[segments.index(asset_id) + 1:-1])


# The folder a converted file is written under when the conversion does not change the file
# extension, so an optimize-in-place run is a sibling of its source rather than a new version of it.
SAME_FORMAT_OUTPUT_SUBDIR = "optimized"


def output_relative_subdir(relative_subdir, input_extension, output_extension):
    """The subdirectory the converted file is written under, relative to the output-files prefix:
    the input file's own subdirectory within the asset, plus a trailing `optimized` folder when the
    output cannot be told apart from the input by name.

    rpdx optimizes as well as converts, so the output extension can equal the input's — a template
    that targets the input's own format, or a run that names no output type and falls back to it.
    The output then keeps both the input's subdirectory and its file name, so its ASSET-RELATIVE
    path equals the input's; the workflow's process-output step writes each staged output back to
    the output asset at exactly that relative path, so the write-back would land a new version of
    the operator's source object rather than a sibling file. The extra folder is what keeps the two
    apart, and it is a folder rather than a changed file name because the name is what identifies
    the converted model.

    An `.all` run takes the folder unconditionally: it produces every supported format, one of which
    is the input's own, and its upload loop globs the working directory — which also holds the
    downloaded input file — so the uploaded set always contains an object at the input's own name.

    A format-changing conversion still lands directly beside its source, and the folder is constant
    per format, so it separates the output from the input rather than separating runs from each other
    (the workflow's own output path extension does that).

    Both the input's and the returned subdirectory are key prefixes ('' at the root, else ending in
    '/'); a leading or doubled '/' is an empty-named folder and is kept.
    """
    subdir = relative_subdir or ""
    if subdir and not subdir.endswith("/"):
        subdir += "/"
    # Both comparisons run on the extension without its leading dot and case-folded, because the
    # input's extension is derived from the S3 key while the output's is whatever `outputType`
    # carries - caller data, which the shipped templates write as ".glb" and a caller may write as
    # "glb". Compared raw, those read as a format CHANGE, the folder is skipped, and the write-back
    # resolves onto the operator's own source object. The same applies to the all-formats value: a
    # dotless "all" would otherwise miss the unconditional-folder branch.
    normalized_output = (output_extension or "").lstrip(".").lower()
    if (normalized_output != "all"
            and (input_extension or "").lstrip(".").lower() != normalized_output):
        return subdir
    return f"{subdir}{SAME_FORMAT_OUTPUT_SUBDIR}/"


def output_object_prefix(output_s3_asset_files_key, relative_subdir):
    """The output destination prefix: the workflow's output-files prefix followed by the output
    file's own subdirectory within the asset, so a converted file lands beside its source instead of
    at the asset root. The subdirectory is a key prefix ('' at the root, else ending in '/') appended
    as it is, so a prefix that already ends in '/' and a file at the asset root compose without an
    extra separator, while an empty-named folder ('/' for '//pump.glb') is kept."""
    prefix = output_s3_asset_files_key or ""
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    subdir = relative_subdir or ""
    if subdir and not subdir.endswith("/"):
        subdir += "/"
    return f"{prefix}{subdir}"


def input_fetch_command(bucket, key, local_name, version_id=""):
    """The shell step that downloads the input file into the job's working directory.

    With a version it reads that exact version (`aws s3 cp` cannot take one), writing to the name
    `aws s3 cp <object> .` would have chosen, the key's last segment, so the rpdx step that follows
    reads the same file either way. Without one it is the plain copy of the current object. Every
    value is shell-quoted.
    """
    if version_id:
        return (f"aws s3api get-object --bucket {shlex.quote(bucket)} --key {shlex.quote(key)} "
                f"--version-id {shlex.quote(version_id)} {shlex.quote(local_name)} > /dev/null")
    return f"aws s3 cp {shlex.quote(f's3://{bucket}/{key}')} ."


def handle_construct_pipeline(event):
    """
    Handler for constructing pipeline definition
    Transforms input parameters into a Kubernetes job manifest
    """
    logger.info("Starting CONSTRUCT_PIPELINE operation")

    # Validate required parameters
    required_params = [
        'inputS3AssetFilePath',
        'outputS3AssetFilesPath'
    ]

    is_valid, error_message, missing_params = validate_required_parameters(event, required_params, "CONSTRUCT_PIPELINE")
    if not is_valid:
        logger.error(error_message)
        return {
            "error": {
                "Error": "ConstructPipelineParameterError",
                "Cause": error_message
            }
        }

    # Validate S3 URIs
    for param in required_params:
        is_valid, error_message = validate_s3_uri(event[param], param)
        if not is_valid:
            logger.error(error_message)
            return {
                "error": {
                    "Error": "ConstructPipelineParameterError",
                    "Cause": error_message
                }
            }

    try:
        # Extract parameters with validation
        job_name = event.get("jobName")
        if not job_name or not job_name.strip():
            job_name = f"job-{time.strftime('%Y%m%d-%H%M%S')}"

        input_s3_asset_file_uri = event['inputS3AssetFilePath']
        output_s3_asset_files_uri = event['outputS3AssetFilesPath']

        # Parse S3 URIs with validation
        input_s3_asset_file_bucket, input_s3_asset_file_key = extract_s3_components(input_s3_asset_file_uri)
        if not input_s3_asset_file_bucket or not input_s3_asset_file_key:
            raise ValueError(f"Invalid S3 URI format for inputS3AssetFilePath: {input_s3_asset_file_uri}")

        output_s3_asset_files_bucket, output_s3_asset_files_key = extract_s3_components(output_s3_asset_files_uri)
        if not output_s3_asset_files_bucket or not output_s3_asset_files_key:
            raise ValueError(f"Invalid S3 URI format for outputS3AssetFilesPath: {output_s3_asset_files_uri}")

        # Get file information
        input_s3_asset_file_root, input_s3_asset_extension = os.path.splitext(input_s3_asset_file_key)
        input_s3_asset_file_filename = os.path.basename(input_s3_asset_file_root)

        # The converted file keeps the input file's subdirectory within the asset, so the workflow's
        # process-output step places it beside its source rather than at the asset root - where two
        # sources sharing a basename in different folders would overwrite each other.
        input_relative_subdir = input_relative_subdir_of(event, input_s3_asset_file_key)

        # Get auxiliary bucket information with validation
        inputOutput_s3_assetAuxiliary_files_uri = event.get('inputOutputS3AssetAuxiliaryFilesPath', '')
        if inputOutput_s3_assetAuxiliary_files_uri:
            is_valid, error_message = validate_s3_uri(inputOutput_s3_assetAuxiliary_files_uri, 'inputOutputS3AssetAuxiliaryFilesPath')
            if not is_valid:
                raise ValueError(error_message)
            inputOutput_s3_assetAuxiliary_files_bucket, inputOutput_s3_assetAuxiliary_files_key = extract_s3_components(inputOutput_s3_assetAuxiliary_files_uri)
            if not inputOutput_s3_assetAuxiliary_files_bucket or not inputOutput_s3_assetAuxiliary_files_key:
                raise ValueError(f"Invalid S3 URI format for inputOutputS3AssetAuxiliaryFilesPath: {inputOutput_s3_assetAuxiliary_files_uri}")
        else:
            # Default to input bucket if not provided
            inputOutput_s3_assetAuxiliary_files_bucket = input_s3_asset_file_bucket
            inputOutput_s3_assetAuxiliary_files_key = "auxiliary"

        # Read the input configuration (rp_config) from its S3 location, with inline fallback for
        # executions whose ASL predates the S3 input-configuration delivery.
        input_configuration = manifestHelper.fetch_input_configuration(
            s3, event.get('inputConfigurationS3Location', '')) or {}
        if not input_configuration:
            inline_parameters = event.get('inputParameters', '')
            if inline_parameters:
                input_configuration = json.loads(inline_parameters) if isinstance(inline_parameters, str) else inline_parameters

        # outputType is a VAMS-reserved key in the input configuration: it selects the output file
        # extension and is removed before the remainder is written as the rpdx rp_config.json. Fall
        # back to the threaded outputFileType, then to the input file's own extension so the written
        # object always carries one — rpdx then optimizes the model without changing its format.
        output_s3_asset_extension = input_configuration.pop('outputType', None) \
            or event.get('outputFileType', '') \
            or input_s3_asset_extension

        # Handle .all format to generate all supported output formats
        is_all_formats = (output_s3_asset_extension == '.all')

        # A conversion that does not change the file extension gains one further folder, so the
        # write-back cannot resolve to the input's own key. The workflow's own output path extension
        # is inserted immediately before the file name at write-back, giving {subdir}/{extension}/
        # {name}.
        relative_subdir = output_relative_subdir(
            input_relative_subdir, input_s3_asset_extension, output_s3_asset_extension)

        # Determine output filename
        if is_all_formats:
            output_s3_asset_file_filename = input_s3_asset_file_filename + '*'
            output_path_base = output_object_prefix(output_s3_asset_files_key,
                                                    relative_subdir)
        elif input_s3_asset_extension == output_s3_asset_extension:
            output_s3_asset_file_filename = input_s3_asset_file_filename + output_s3_asset_extension
        else:
            output_s3_asset_file_filename = input_s3_asset_file_filename + '-' + output_s3_asset_extension.replace(".", "") + output_s3_asset_extension

        # Build container command with output path. A prefix destination takes the output
        # subdirectory and the output file name; a destination that is already a full object key is
        # used verbatim.
        if not is_all_formats:
            if output_s3_asset_files_key.endswith('/'):
                output_path = (output_object_prefix(output_s3_asset_files_key, relative_subdir)
                               + output_s3_asset_file_filename)
            else:
                output_path = output_s3_asset_files_key

        # Every value interpolated into the shell command below originates from asset filenames /
        # S3 keys / caller-supplied parameters, so each is shell-quoted with shlex.quote(). The
        # command runs under /bin/sh (it chains steps with &&), so untrusted values must be inert
        # single-quoted literals to prevent command injection (e.g. a filename containing $(...),
        # backticks, or ';').
        # The input is read at the version the run recorded at launch; "" reads the current object.
        fetch_input = input_fetch_command(
            input_s3_asset_file_bucket, input_s3_asset_file_key,
            f"{input_s3_asset_file_filename}{input_s3_asset_extension}",
            event.get("inputVersionId") or "")
        q_input_file = shlex.quote(f"{input_s3_asset_file_filename}{input_s3_asset_extension}")

        # Format standard RapidPipeline command string
        if is_all_formats:
            # Generate all formats and upload using shell globbing. The filename stem is quoted and
            # the '*' left outside the quotes so it still expands as a glob.
            q_output_stem = shlex.quote(input_s3_asset_file_filename)
            q_output_prefix = shlex.quote(f"s3://{output_s3_asset_files_bucket}/{output_path_base}")
            standard_command_with_config = f"{fetch_input} && /rpdx/rpdx --read_config rp_config.json -i {q_input_file} -c && for file in {q_output_stem}*; do aws s3 cp \"$file\" {q_output_prefix}\"$file\"; done"
            standard_command_no_config = f"{fetch_input} && /rpdx/rpdx -i {q_input_file} -c && for file in {q_output_stem}*; do aws s3 cp \"$file\" {q_output_prefix}\"$file\"; done"
        else:
            q_output_file = shlex.quote(output_s3_asset_file_filename)
            q_output_object = shlex.quote(f"s3://{output_s3_asset_files_bucket}/{output_path}")
            standard_command_with_config = f"{fetch_input} && /rpdx/rpdx --read_config rp_config.json -i {q_input_file} -c -e {q_output_file} && aws s3 cp {q_output_file} {q_output_object}"
            standard_command_no_config = f"{fetch_input} && /rpdx/rpdx -i {q_input_file} -c -e {q_output_file} && aws s3 cp {q_output_file} {q_output_object}"

        # Handle custom configurations using config.json file (outputType already removed above).
        processing_command = standard_command_no_config
        if input_configuration:
            # Write config json file to S3
            s3.put_object(
                Body=json.dumps(input_configuration),
                Bucket=inputOutput_s3_assetAuxiliary_files_bucket,
                Key=f"{inputOutput_s3_assetAuxiliary_files_key}/rp_config.json"
            )
            # Download config file from S3, read config file, then execute standard command
            q_config_object = shlex.quote(
                f"s3://{inputOutput_s3_assetAuxiliary_files_bucket}/{inputOutput_s3_assetAuxiliary_files_key}/rp_config.json")
            processing_command = f"aws s3 cp {q_config_object} rp_config.json && {standard_command_with_config}"

        # A random 128-bit job id, unique per run: create_job adopts an existing job with this name and
        # job-id label as this run's own job. The name (51 characters) and the label value (32) stay
        # within Kubernetes' 63-character limits.
        job_id = uuid.uuid4().hex

        # Validate container image URI configuration
        if not CONTAINER_IMAGE_URI or CONTAINER_IMAGE_URI == "CONTAINER_IMAGE_PLACEHOLDER":
            raise ValueError(f"Invalid container image URI: {CONTAINER_IMAGE_URI}. Please check CONTAINER_IMAGE_URI environment variable.")

        logger.info(f"Using container image: {CONTAINER_IMAGE_URI}")

        # Create enhanced Kubernetes job manifest with proper resource allocation and service account
        job_manifest = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": f"rapid-pipeline-job-{job_id}",
                "labels": {
                    "app": "rapid-pipeline",
                    "jobName": job_name or "unknown",
                    "createdBy": "vams",
                    "pipeline-type": "rapidPipelineEKS",
                    "job-id": job_id,
                    **PIPELINE_JOB_LABELS,
                },
                "annotations": {
                    "vams.aws.amazon.com/pipeline-type": "rapidPipelineEKS",
                    "vams.aws.amazon.com/job-id": job_id,
                    "vams.aws.amazon.com/input-file": input_s3_asset_file_key,
                    "vams.aws.amazon.com/output-type": output_s3_asset_extension
                }
            },
            "spec": {
                "ttlSecondsAfterFinished": JOB_TTL_SECONDS_AFTER_FINISHED,
                # From the same configuration value the state machine derives its poll ceiling from
                # (useEks.jobTimeout), so a pod cannot outlive the poll that watches it — which reported
                # the execution FAILED while the pod carried on writing output.
                "activeDeadlineSeconds": JOB_TIMEOUT_SECONDS,
                "template": {
                    "metadata": {
                        "labels": {
                            "app": "rapid-pipeline",
                            "job-id": job_id,
                            **PIPELINE_JOB_LABELS,
                        }
                    },
                    "spec": {
                        "serviceAccountName": os.environ.get("KUBERNETES_SERVICE_ACCOUNT", "rapid-pipeline-sa"),  # Service account for S3 access
                        "containers": [{
                            "name": "rapid-pipeline",
                            "image": CONTAINER_IMAGE_URI,
                            "imagePullPolicy": "Always",
                            "command": ["/bin/sh", "-c"],
                            "args": [processing_command],
                            "resources": {
                                # limits match requests, which is what gives the pod Guaranteed
                                # QoS -- so both sides read the same values and cannot drift.
                                "requests": {
                                    "memory": JOB_MEMORY,
                                    "cpu": JOB_CPU
                                },
                                "limits": {
                                    "memory": JOB_MEMORY,
                                    "cpu": JOB_CPU
                                }
                            },
                            "env": [
                                {
                                    "name": "externalSfnTaskToken",
                                    "value": event.get("externalSfnTaskToken", "")
                                },
                                {
                                    "name": "AWS_DEFAULT_REGION",
                                    "value": REGION
                                },
                                {
                                    "name": "JOB_ID",
                                    "value": job_id
                                },
                                {
                                    "name": "INPUT_FILE_TYPE",
                                    "value": input_s3_asset_extension
                                },
                                {
                                    "name": "OUTPUT_FILE_TYPE",
                                    "value": output_s3_asset_extension
                                }
                            ],
                            # Add volume mounts for temporary storage if needed
                            "volumeMounts": [{
                                "name": "tmp-storage",
                                "mountPath": "/tmp"
                            }]
                        }],
                        "volumes": [{
                            "name": "tmp-storage",
                            "emptyDir": {
                                "sizeLimit": "10Gi"  # Temporary storage for processing
                            }
                        }],
                        "restartPolicy": "Never",
                        # Add node selector for better resource allocation
                        "nodeSelector": {
                            "role": "pipeline-worker"
                        },
                        # Add tolerations if needed for dedicated nodes
                        "tolerations": []
                    }
                },
                "backoffLimit": JOB_BACKOFF_LIMIT,
                "parallelism": 1,   # Ensure only one pod runs at a time
                "completions": 1    # Job completes when one pod succeeds
            }
        }

        logger.info(f"Created job manifest for {job_name}")

        # Before the manifest is returned, so before any RUN_JOB can create the job: an execution that
        # is stopped from here on finds this job in its records (see handle_execution_end_cleanup). A
        # retried ConstructPipeline records the name each attempt drew. An event without the execution
        # name (a direct invocation) records nothing.
        execution_name = event.get('executionName')
        if execution_name:
            write_run_job_record(execution_name, job_manifest["metadata"]["name"])
        else:
            logger.info("No executionName in the event, so no run-jobs record is written")

        return {
            "jobName": job_name,
            "jobManifest": job_manifest,
            "inputMetadataS3Location": event.get("inputMetadataS3Location", ""),
            "inputConfigurationS3Location": event.get("inputConfigurationS3Location", ""),
            "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
            "status": "STARTING"
        }

    except Exception as e:
        logger.exception(f"Error constructing pipeline: {str(e)}")
        return {
            "error": {
                "Error": "ConstructPipelineError",
                "Cause": str(e)
            }
        }

def handle_run_job(event):
    """
    Handler for running a Kubernetes job
    Creates the job in the EKS cluster using kubernetes_utils
    """
    logger.info("Starting RUN_JOB operation")

    # Validate required parameters
    required_params = ['jobManifest']

    is_valid, error_message, missing_params = validate_required_parameters(event, required_params, "RUN_JOB")
    if not is_valid:
        logger.error(error_message)
        return create_error_response(400, "RUN_JOB", error_message)

    # Validate job manifest structure
    job_manifest = event.get('jobManifest')
    if not isinstance(job_manifest, dict):
        error_message = "Job manifest must be a dictionary"
        logger.error(error_message)
        return create_error_response(400, "RUN_JOB", error_message)

    # Validate essential job manifest fields
    required_manifest_fields = ['apiVersion', 'kind', 'metadata', 'spec']
    missing_fields = [field for field in required_manifest_fields if field not in job_manifest]
    if missing_fields:
        error_message = f"Job manifest missing required fields: {', '.join(missing_fields)}"
        logger.error(error_message)
        return create_error_response(400, "RUN_JOB", error_message)

    try:
        # Create the job using kubernetes_utils
        job_name = create_job(job_manifest, namespace=NAMESPACE)

        logger.info(f"Successfully created job: {job_name}")

        # RunJob's retrier resends this invocation after Step Functions-side client errors, which can
        # be raised while an earlier invocation is still running, so that invocation can create the job
        # after PIPELINE_END has deleted it. PIPELINE_END writes the run-ended marker before its delete,
        # and Amazon S3 reads are strongly consistent after a write. A create that the delete did not
        # remove therefore came after the delete, and this check, made after the create (a fresh one
        # or the 409 adoption), finds the marker. A create before the delete is removed by the delete.
        # The attempt Step Functions is waiting on never finds a marker: the run cannot reach
        # PIPELINE_END until that attempt has ended.
        if run_ended_marker_present(job_name):
            logger.warning(f"The run of job {job_name} had already ended when the job was created, "
                           "deleting the job")
            deleted = delete_late_job(job_name)
            outcome = "the job was deleted" if deleted else "deleting the job failed"
            return {
                'statusCode': 409,
                'body': {
                    "status": "FAILED",
                    "error": {
                        "Error": "RunAlreadyEnded",
                        "Cause": f"The pipeline run had already ended when job {job_name} was "
                                 f"created, so {outcome}"
                    }
                }
            }

        return {
            'statusCode': 200,
            'body': {
                "status": "RUNNING",
                "jobName": event.get("jobName", "unknown"),
                "k8sJobName": job_name,
                "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
                "message": "Job submitted to EKS cluster"
            }
        }

    except Exception as e:
        logger.exception(f"Error creating job: {str(e)}")
        # create_job raises when a create the API server applied is answered 409 and the job cannot
        # then be read back, so the job can exist after a failed create. The attempt Step Functions is
        # waiting on hands the manifest's job name to PIPELINE_END, which deletes it; a later attempt's
        # result is not awaited, and when its run has already ended nothing else deletes the job. So the
        # manifest's job name is checked for the run-ended marker here as well, as after a create, and
        # the job is deleted when it is found (a job that was never created is reported deleted).
        metadata = job_manifest.get('metadata')
        manifest_job_name = metadata.get('name') if isinstance(metadata, dict) else None
        if isinstance(manifest_job_name, str) and run_ended_marker_present(manifest_job_name):
            logger.warning(f"The run of job {manifest_job_name} had already ended when its create "
                           "failed, deleting the job in case the create was applied")
            delete_late_job(manifest_job_name)
        return {
            'statusCode': 500,
            'body': {
                "status": "FAILED",
                "error": {
                    "Error": "JobCreationError",
                    "Cause": str(e)
                }
            }
        }


# The bound kept on a pod log that is carried in a payload rather than only written to the log
# stream: the last lines, each itself capped, then the joined text capped again.
POD_LOG_TAIL_LINES = 80
POD_LOG_TAIL_LINE_CHARS = 2000
POD_LOG_TAIL_MAX_CHARS = 24000
POD_LOG_TRUNCATION_MARKER = "[earlier log output omitted]\n"
# The SendTaskFailure error and cause limits are taskFailureBounds.SEND_TASK_FAILURE_*_MAX_CHARS.
# This tail is sized well inside the cause limit; bounded_task_failure is the final guard on every
# failure callback, and it keeps the head of the cause.


def bounded_log_tail(log_text):
    """The end of a pod log, bounded so it fits every payload it is placed in.

    The text is a job's whole pod log: `get_pod_logs_for_job` concatenates up to 1000 lines per
    container across every pod the job produced (a `backoffLimit` of 2 allows three, each with its
    current and previous logs), and `check_job_status` embeds that same text in the error string it
    returns. Nothing bounds its byte size.

    Unbounded, it exceeds the 32768-character SendTaskFailure cause and the 262144-byte
    SendTaskSuccess output, and Step Functions rejects the call. The rejection is raised inside the
    callback's own `except`, which logs and returns, so the parent workflow's task token is never
    released and a finished job reads RUNNING until its taskTimeout expires - hours later.

    The end is kept because that is where a conversion reports what went wrong; a marker replaces
    what was dropped so the record does not read as a complete log.
    """
    if not log_text:
        return log_text

    raw_lines = str(log_text).splitlines()
    lines = [line[:POD_LOG_TAIL_LINE_CHARS] for line in raw_lines]
    dropped = len(raw_lines) > POD_LOG_TAIL_LINES or any(
        len(line) > POD_LOG_TAIL_LINE_CHARS for line in raw_lines)

    tail = "\n".join(lines[-POD_LOG_TAIL_LINES:])
    if len(tail) > POD_LOG_TAIL_MAX_CHARS:
        tail = tail[-POD_LOG_TAIL_MAX_CHARS:]
        dropped = True

    return POD_LOG_TRUNCATION_MARKER + tail if dropped else tail


def handle_check_job(event):
    """
    Handler for monitoring a Kubernetes job
    Checks job status using kubernetes_utils with enhanced monitoring
    """
    logger.info("Starting CHECK_JOB operation")

    # Validate required parameters
    required_params = ['k8sJobName']

    is_valid, error_message, missing_params = validate_required_parameters(event, required_params, "CHECK_JOB")
    if not is_valid:
        logger.error(error_message)
        return create_error_response(400, "CHECK_JOB", error_message)

    # Validate job name format
    k8s_job_name = event.get('k8sJobName')
    if not isinstance(k8s_job_name, str) or not k8s_job_name.strip():
        error_message = "k8sJobName must be a non-empty string"
        logger.error(error_message)
        return create_error_response(400, "CHECK_JOB", error_message)

    # Extract monitoring context from event
    counter = event.get('counter', 0)
    max_attempts = event.get('maxAttempts', 360)
    start_time = event.get('startTime', '')

    logger.info(f"Checking job {k8s_job_name} - attempt {counter + 1}/{max_attempts}")

    # Check if we have an external task token for Step Functions callback
    external_task_token = event.get("externalSfnTaskToken", "")

    try:
        # Check job status using kubernetes_utils
        status, error_logs = check_job_status(k8s_job_name, namespace=NAMESPACE)

        # Enhanced status mapping with better transitions
        if status == "SUCCEEDED":
            logger.info(f"Job {k8s_job_name} completed successfully after {counter + 1} checks")

            # The pod log goes to this function's own log stream and nowhere else. On a success it has
            # no diagnostic value in the execution record - the run worked - and it is third-party rpdx
            # output, so carrying it in the payloads below would copy it into a durable, broadly
            # readable place. It is still FETCHED, which is what exercises the `pods/log` RBAC verb and
            # what leaves an operator a tail to read.
            try:
                logger.info(
                    f"Pod log tail for {k8s_job_name}:\n"
                    f"{bounded_log_tail(get_pod_logs_for_job(k8s_job_name, NAMESPACE))}"
                )
            except Exception as log_error:
                logger.warning(f"Could not retrieve success logs: {log_error}")

            # If we have an external task token, call back to Step Functions
            if external_task_token:
                logger.info(f"Calling Step Functions task success for external token")
                try:
                    result = {
                        "status": "COMPLETED",
                        "jobName": event.get("jobName", k8s_job_name),
                        "k8sJobName": k8s_job_name,
                        "counter": counter,
                        "maxAttempts": max_attempts,
                        "startTime": start_time,
                        "message": f"Job completed successfully after {counter + 1} status checks"
                    }

                    sfn.send_task_success(
                        taskToken=external_task_token,
                        output=json.dumps(result)
                    )
                    logger.info(f"Successfully notified Step Functions of job completion")
                except Exception as callback_error:
                    logger.error(f"Error calling Step Functions task success: {callback_error}")

            return {
                'statusCode': 200,
                'body': {
                    "status": "COMPLETED",
                    "jobName": event.get("jobName", k8s_job_name),
                    "k8sJobName": k8s_job_name,
                    "externalSfnTaskToken": external_task_token,
                    "counter": counter,
                    "maxAttempts": max_attempts,
                    "startTime": start_time,
                    "message": f"Job completed successfully after {counter + 1} status checks"
                }
            }

        elif status == "FAILED":
            logger.error(f"Job {k8s_job_name} failed after {counter + 1} checks")

            # Enhanced error information. check_job_status already embeds the pod log in the error it
            # returns, so both sources are bounded.
            detailed_error_logs = bounded_log_tail(error_logs) or "No error logs available"
            try:
                # Try to get more detailed logs
                pod_logs = get_pod_logs_for_job(k8s_job_name, NAMESPACE)
                if pod_logs and pod_logs != "No pods found for job":
                    detailed_error_logs = bounded_log_tail(pod_logs)
            except Exception as log_error:
                logger.warning(f"Could not retrieve detailed error logs: {log_error}")

            # If we have an external task token, call back to Step Functions
            if external_task_token:
                logger.info(f"Calling Step Functions task failure for external token")
                try:
                    failure_error, failure_cause = bounded_task_failure(
                        'JobExecutionFailed',
                        f"Job failed after {counter + 1} status checks. Error details: {detailed_error_logs}"
                    )
                    sfn.send_task_failure(
                        taskToken=external_task_token,
                        error=failure_error,
                        cause=failure_cause
                    )
                    logger.info(f"Successfully notified Step Functions of job failure")
                except Exception as callback_error:
                    logger.error(f"Error calling Step Functions task failure: {callback_error}")

            return {
                'statusCode': 500,
                'body': {
                    "status": "FAILED",
                    "jobName": event.get("jobName", k8s_job_name),
                    "k8sJobName": k8s_job_name,
                    "externalSfnTaskToken": external_task_token,
                    "counter": counter,
                    "maxAttempts": max_attempts,
                    "startTime": start_time,
                    "error": {
                        "Error": "JobExecutionFailed",
                        "Cause": f"Job failed after {counter + 1} status checks. Error details: {detailed_error_logs}"
                    },
                    "logs": detailed_error_logs
                }
            }

        elif status == "RUNNING":
            logger.info(f"Job {k8s_job_name} is still running - check {counter + 1}/{max_attempts}")
            return {
                'statusCode': 200,
                'body': {
                    "status": "RUNNING",
                    "jobName": event.get("jobName", k8s_job_name),
                    "k8sJobName": k8s_job_name,
                    "externalSfnTaskToken": external_task_token,
                    "counter": counter,
                    "maxAttempts": max_attempts,
                    "startTime": start_time,
                    "message": f"Job is still running - check {counter + 1}/{max_attempts}"
                }
            }

        elif status == "UNKNOWN":
            logger.warning(f"Job {k8s_job_name} status is unknown - check {counter + 1}/{max_attempts}")
            error_logs = bounded_log_tail(error_logs)
            return {
                'statusCode': 500,
                'body': {
                    "status": "UNKNOWN",
                    "jobName": event.get("jobName", k8s_job_name),
                    "k8sJobName": k8s_job_name,
                    "externalSfnTaskToken": external_task_token,
                    "counter": counter,
                    "maxAttempts": max_attempts,
                    "startTime": start_time,
                    "error": {
                        "Error": "JobStatusUnknown",
                        "Cause": f"Job status is unknown after {counter + 1} status checks. Error details: {error_logs or 'No error details available'}"
                    },
                    "logs": error_logs or "No logs available"
                }
            }

        else:
            logger.error(f"Unexpected job status '{status}' for job {k8s_job_name}")
            return {
                'statusCode': 500,
                'body': {
                    "status": "FAILED",
                    "jobName": event.get("jobName", k8s_job_name),
                    "k8sJobName": k8s_job_name,
                    "externalSfnTaskToken": external_task_token,
                    "counter": counter,
                    "maxAttempts": max_attempts,
                    "startTime": start_time,
                    "error": {
                        "Error": "UnexpectedJobStatus",
                        "Cause": f"Unexpected job status '{status}' after {counter + 1} status checks"
                    }
                }
            }

    except Exception as e:
        logger.exception(f"Error checking job status for {k8s_job_name}: {str(e)}")

        # If we have an external task token, call back to Step Functions with failure
        if external_task_token:
            logger.info(f"Calling Step Functions task failure for external token due to exception")
            try:
                failure_error, failure_cause = bounded_task_failure(
                    'JobCheckError',
                    f"Failed to check job status after {counter + 1} attempts. Error: {str(e)}"
                )
                sfn.send_task_failure(
                    taskToken=external_task_token,
                    error=failure_error,
                    cause=failure_cause
                )
                logger.info(f"Successfully notified Step Functions of job check error")
            except Exception as callback_error:
                logger.error(f"Error calling Step Functions task failure: {callback_error}")

        # Enhanced error handling with context preservation
        return {
            'statusCode': 500,
            'body': {
                "status": "FAILED",
                "jobName": event.get("jobName", k8s_job_name),
                "k8sJobName": k8s_job_name,
                "externalSfnTaskToken": external_task_token,
                "counter": counter,
                "maxAttempts": max_attempts,
                "startTime": start_time,
                "error": {
                    "Error": "JobCheckError",
                    "Cause": f"Failed to check job status after {counter + 1} attempts. Error: {str(e)}"
                }
            }
        }

def handle_pipeline_end(event):
    """
    Handler for pipeline end with comprehensive error handling and cleanup
    Performs final cleanup and notifies external processes if needed
    """
    logger.info("Starting PIPELINE_END operation")

    try:
        # Validate event structure with enhanced validation
        if not isinstance(event, dict):
            error_msg = "PIPELINE_END: Event must be a dictionary"
            logger.error(error_msg)
            return create_error_response(400, "PIPELINE_END", error_msg)

        # Log pipeline end context
        job_name = event.get('jobName', 'unknown')
        k8s_job_name = event.get('k8sJobName', 'unknown')
        has_error = "error" in event
        external_token_present = bool(event.get('externalSfnTaskToken'))

        logger.info(f"Pipeline end context - Job: {job_name}, K8s Job: {k8s_job_name}, Has Error: {has_error}, External Token: {external_token_present}")

        # Handle external task token notification with enhanced error handling
        external_sfn_task_token = event.get('externalSfnTaskToken')
        notification_success = True
        notification_error = None

        if external_sfn_task_token and external_sfn_task_token.strip():
            try:
                logger.info(f"Processing external task token: {external_sfn_task_token[:20]}...")

                # Validate token format (basic validation)
                if len(external_sfn_task_token) < 10:
                    logger.warning(f"External task token appears to be invalid (too short): {len(external_sfn_task_token)} characters")

                # Determine notification type and prepare data
                if has_error:
                    error_info = event.get("error", {})
                    error_type = error_info.get("Error", "PipelineExecutionFailed")
                    error_cause = error_info.get("Cause", "Unknown error in pipeline execution")
                    failure_error, failure_cause = bounded_task_failure(error_type, error_cause)

                    logger.info(f"Sending task failure notification - Error: {failure_error}")

                    # Add retry logic for task failure notification
                    max_retries = 3
                    for attempt in range(max_retries):
                        try:
                            sfn.send_task_failure(
                                taskToken=external_sfn_task_token,
                                error=failure_error,
                                cause=failure_cause
                            )
                            logger.info(f"Task failure notification sent successfully on attempt {attempt + 1}")
                            break
                        except Exception as e:
                            if attempt == max_retries - 1:
                                raise e
                            logger.warning(f"Task failure notification attempt {attempt + 1} failed: {str(e)}")
                            time.sleep(2 ** attempt)  # Exponential backoff
                else:
                    # Prepare success output with pipeline metadata
                    success_output = {
                        'status': 'Success',
                        'jobName': job_name,
                        'k8sJobName': k8s_job_name,
                        'completedAt': time.time()
                    }

                    logger.info(f"Sending task success notification")

                    # Add retry logic for task success notification
                    max_retries = 3
                    for attempt in range(max_retries):
                        try:
                            sfn.send_task_success(
                                taskToken=external_sfn_task_token,
                                output=json.dumps(success_output)
                            )
                            logger.info(f"Task success notification sent successfully on attempt {attempt + 1}")
                            break
                        except Exception as e:
                            if attempt == max_retries - 1:
                                raise e
                            logger.warning(f"Task success notification attempt {attempt + 1} failed: {str(e)}")
                            time.sleep(2 ** attempt)  # Exponential backoff

            except Exception as e:
                notification_success = False
                notification_error = str(e)
                logger.error(f"Failed to send external task notification after retries: {str(e)}")
                logger.error(f"Token (first 20 chars): {external_sfn_task_token[:20] if external_sfn_task_token else 'None'}")

                # Don't fail the entire pipeline end operation due to notification failure
                # This is important for cleanup to still proceed
        else:
            logger.info("No external task token provided, skipping external notification")

        # Enhanced Kubernetes job cleanup with comprehensive error handling
        cleanup_success = True
        cleanup_message = "No cleanup needed"

        if k8s_job_name and k8s_job_name != 'unknown':
            # Written before the delete and after the callback. RUN_JOB checks it after every create
            # (see handle_run_job), so a job this delete does not remove because it is created later
            # is deleted by the invocation that creates it.
            if k8s_job_name not in NO_JOB_NAMES:
                write_run_ended_marker(k8s_job_name)

            try:
                logger.info(f"Starting cleanup for Kubernetes job: {k8s_job_name}")

                # Try to import cleanup function with fallback
                try:
                    from kubernetes_utils import cleanup_completed_job
                    cleanup_function_available = True
                except ImportError as ie:
                    logger.warning(f"Enhanced cleanup function not available: {ie}")
                    cleanup_function_available = False

                if cleanup_function_available:
                    try:
                        # Use enhanced cleanup with force=True since we're in pipeline end
                        success, message = cleanup_completed_job(k8s_job_name, namespace=NAMESPACE, force=True)
                        cleanup_success = success
                        cleanup_message = message

                        if success:
                            logger.info(f"Successfully cleaned up job {k8s_job_name}: {message}")
                        else:
                            logger.warning(f"Job cleanup completed with issues: {message}")

                    except Exception as cleanup_error:
                        cleanup_success = False
                        cleanup_message = f"Enhanced cleanup failed: {str(cleanup_error)}"
                        logger.error(cleanup_message)

                        # Fallback to basic cleanup
                        try:
                            logger.info("Attempting fallback cleanup using basic delete_job")
                            from kubernetes_utils import delete_job
                            delete_job(k8s_job_name, namespace=NAMESPACE)
                            cleanup_message = "Fallback cleanup completed"
                            logger.info(f"Fallback cleanup successful for job {k8s_job_name}")
                        except Exception as fallback_error:
                            cleanup_message = f"All cleanup methods failed: {str(fallback_error)}"
                            logger.error(cleanup_message)
                else:
                    # Basic cleanup without enhanced function
                    try:
                        from kubernetes_utils import delete_job
                        delete_job(k8s_job_name, namespace=NAMESPACE)
                        cleanup_message = "Basic cleanup completed"
                        logger.info(f"Basic cleanup successful for job {k8s_job_name}")
                    except Exception as basic_error:
                        cleanup_success = False
                        cleanup_message = f"Basic cleanup failed: {str(basic_error)}"
                        logger.error(cleanup_message)

            except Exception as e:
                cleanup_success = False
                cleanup_message = f"Cleanup operation failed: {str(e)}"
                logger.exception(f"Critical error during job cleanup: {str(e)}")
        else:
            logger.info("No Kubernetes job name provided, skipping job cleanup")

        # Prepare comprehensive response
        pipeline_status = "FAILED" if has_error else "COMPLETED"

        response_body = {
            "status": pipeline_status,
            "jobName": job_name,
            "k8sJobName": k8s_job_name,
            "cleanup": {
                "success": cleanup_success,
                "message": cleanup_message
            },
            "notification": {
                "success": notification_success,
                "error": notification_error
            },
            "completedAt": time.time()
        }

        if has_error:
            response_body["message"] = "Pipeline failed"
            response_body["error"] = event.get("error")
            logger.error(f"Pipeline completed with error: {event.get('error')}")
        else:
            response_body["message"] = "Pipeline completed successfully"
            logger.info("Pipeline completed successfully")

        # Log final status
        logger.info(f"Pipeline end operation completed - Status: {pipeline_status}")
        logger.info(f"Cleanup success: {cleanup_success}, Notification success: {notification_success}")

        return {
            'statusCode': 200,
            'body': response_body
        }

    except Exception as e:
        # Top-level error handler for pipeline end
        logger.exception(f"Critical error in handle_pipeline_end: {str(e)}")

        # Even if pipeline end fails, try to send failure notification if token exists
        try:
            external_sfn_task_token = event.get('externalSfnTaskToken') if isinstance(event, dict) else None
            if external_sfn_task_token and external_sfn_task_token.strip():
                logger.info("Attempting emergency failure notification")
                failure_error, failure_cause = bounded_task_failure(
                    "PipelineEndError",
                    f"Critical error in pipeline end handler: {str(e)}"
                )
                sfn.send_task_failure(
                    taskToken=external_sfn_task_token,
                    error=failure_error,
                    cause=failure_cause
                )
                logger.info("Emergency failure notification sent")
        except Exception as notification_error:
            logger.error(f"Emergency notification also failed: {str(notification_error)}")

        return {
            'statusCode': 500,
            'body': {
                "status": "FAILED",
                "message": "Critical error in pipeline end operation",
                "error": {
                    "Error": "PipelineEndCriticalError",
                    "Cause": str(e)
                },
                "errorType": type(e).__name__
            }
        }


def handle_execution_end_cleanup(event):
    """
    Handler for a RapidPipeline EKS execution that ended ABORTED, TIMED_OUT or FAILED.

    Stopping the execution (the VAMS execution abort, or a failure elsewhere in the workflow, which
    stops every registered sub-process), its state machine timeout, or an error no Catch routes, ends
    the run without PIPELINE_END, the only state that deletes the job. Amazon EventBridge invokes this
    with that execution's status change, through a rule that matches only this pipeline's state
    machine; the event is checked against it here as well, and against the statuses.

    Every RUN_JOB that can create a job for the execution was started after CONSTRUCT_PIPELINE returned
    the job's manifest, and CONSTRUCT_PIPELINE writes the job's run-jobs record before it returns. The
    execution ended, and sent this event, after that RUN_JOB started, and Amazon S3 lists are strongly
    consistent after a write, so the listing here finds every job a RUN_JOB was given. Each job gets its
    run-ended marker before its delete, as in PIPELINE_END, so a RUN_JOB still running deletes a job it
    creates after the delete (see handle_run_job). A FAILED run that went through PIPELINE_END finds its
    job already deleted. Redriving a stopped execution is not supported: its RunJob would find the
    marker and fail the run.
    """
    operation = "EXECUTION_END_CLEANUP"
    logger.info("Starting EXECUTION_END_CLEANUP operation")

    own_state_machine_arn = os.environ.get('STATE_MACHINE_ARN', '')
    state_machine_arn = event.get('stateMachineArn')
    if not own_state_machine_arn or state_machine_arn != own_state_machine_arn:
        logger.error(f"Rejecting an execution-end event for state machine {state_machine_arn}: "
                     f"this handler cleans up after {own_state_machine_arn or '(STATE_MACHINE_ARN not set)'}")
        return create_error_response(403, operation, "The event is not for this pipeline's state machine")

    status = event.get('status')
    if status not in EXECUTION_END_STATUSES:
        logger.warning(f"Ignoring an execution-end event with status {status}")
        return create_error_response(
            400, operation, f"Execution status {status} is not one of {sorted(EXECUTION_END_STATUSES)}")

    execution_name = event.get('executionName')
    execution_arn = event.get('executionArn')
    own_execution_arn = (own_state_machine_arn.replace(':stateMachine:', ':execution:', 1)
                         + f":{execution_name}")
    if (not isinstance(execution_name, str) or not EXECUTION_NAME_PATTERN.fullmatch(execution_name)
            or execution_arn != own_execution_arn):
        logger.error(f"Rejecting an execution-end event for execution {execution_arn} ({execution_name})")
        return create_error_response(400, operation,
                                     "The event does not name an execution of this pipeline's state machine")

    if run_jobs_record_prefix(execution_name) is None:
        logger.error("RUN_ENDED_MARKER_BUCKET is not set, so the execution's jobs cannot be found")
        return create_error_response(500, operation, "RUN_ENDED_MARKER_BUCKET is not set")

    try:
        job_names = list_run_job_names(execution_name)
    except Exception as e:
        logger.error(f"Could not list the run-jobs records of execution {execution_name}: {str(e)}")
        return create_error_response(500, operation,
                                     f"Could not list the jobs of execution {execution_name}: {str(e)}")

    logger.info(f"Execution {execution_name} ended {status}; recorded jobs: {job_names}")
    jobs = []
    for k8s_job_name in job_names:
        marker_written = write_run_ended_marker(k8s_job_name)
        try:
            deleted = bool(delete_job(k8s_job_name, namespace=NAMESPACE))
        except Exception as e:
            logger.error(f"Could not delete job {k8s_job_name}: {str(e)}")
            deleted = False
        jobs.append({"k8sJobName": k8s_job_name, "markerWritten": marker_written, "deleted": deleted})

    all_deleted = all(job["deleted"] for job in jobs)
    return {
        'statusCode': 200 if all_deleted else 500,
        'body': {
            "status": "COMPLETED" if all_deleted else "FAILED",
            "executionArn": execution_arn,
            "executionStatus": status,
            "jobs": jobs,
            "message": ("Execution-end cleanup completed" if all_deleted
                        else "One or more of the execution's jobs could not be deleted")
        }
    }
