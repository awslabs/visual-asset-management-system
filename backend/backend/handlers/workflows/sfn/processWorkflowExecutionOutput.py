#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import random
import time
import boto3
import json
import uuid
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectionClosedError
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from common.timestamps import utc_now
from boto3.dynamodb.conditions import Key
from common.validators import validate, normalize_userid
from common.assetLocations import (
    NESTED_PATH_REFUSAL, OWN_FILE_OUTPUT_REFUSAL, SHARED_LOCATION_WRITE_REFUSAL, derive_asset_preview_prefix,
    contains, derive_location, is_folder_location, layout_fields, normalize_base_prefix, normalize_location,
    object_key_for_path, object_key_for_request,
)
from common.fileAttribution import live_database_id, nested_locations_of_asset, stored_location
from common.resourceNames import get_resource_name, get_table_name, ResourceKeys, ResourceNameUnavailableError
from common.ssmParameters import read_parameter_value
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    COPY_PRESERVED_HEADER_FIELDS,
    DATABASE_ID_METADATA_KEY,
    UPLOAD_ID_METADATA_KEY,
    VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY,
    replace_metadata_copy_args,
)
from common.s3PathPatterns import (
    ALLOWED_PREVIEW_FILE_EXTENSIONS,
    EXECUTION_OUTPUTS_RESULTS_FILENAME,
    EXECUTION_STATUS_RESULTS_FILENAME,
    PREVIEW_FILE_PATTERN,
)
from common.apiRoutes import (
    API_ASSET_METADATA,
    API_FILE_METADATA,
    API_UPLOAD_COMPLETE_EXTERNAL,
)
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from common.eventLogSummary import event_log_summary, exception_log_summary
from customLogging.auditLogging import audited_handler, log_action
from models.common import success, validation_error, VAMSGeneralErrorResponse, BucketNotConnectedError
from common.bucketRegistrations import require_connected
from common.s3 import validateUnallowedFileExtensionAndContentType, list_all_objects, region_routing_s3_client, region_routing_s3_resource, bucket_region_fields
from models.assetsV3 import AssetUploadTableModel, MAX_FILES_PER_UPLOAD_REQUEST
from common.workflows import executionRecords as er
from common.workflows import executionOutputs as eo
from common.workflows import outputPathExtension as ope
from common.workflows import executionLogCapture as elc
from common.workflows import executionLocks as el
from common.workflows.executeWorkflowInvoke import CONNECTION_ERRORS
from common import largeObjectCopy as loc
from common.constants import SYSTEM_USER_ID

logger = safeLogger(service_name="ProcessWorkflowExecutionOutput")

# Modes of this function. "ingest" (the default, and the only mode a workflow state machine built
# before the large object copy engine invokes) lists and ingests the outputs; when files over the
# async threshold are handed to copy jobs it records an ingestion batch and either returns
# outputIngestionPending (the state machine waits) or, for a definition that does not wait, leaves
# the run RUNNING for the copy engine to finalize. "await" registers the waiting state's task token
# on the batch. "finalize" records the outcome once every copy has finished.
MODE_INGEST = "ingest"
MODE_AWAIT = "await"
MODE_FINALIZE = "finalize"
# Name of the phase-1 state object saved for finalize, under the execution's input folder in the
# run bucket (the reserved pipelines/ area, which no bucket consumer reads).
INGESTION_STATE_FILENAME = "outputIngestionState.json"

# Constants
UPLOAD_EXPIRATION_DAYS = 1  # TTL for upload records for pipeline output
# Cap on PipelineExecutionOutputMetadata rows recorded for one execution (one row per applied
# key). Bounds the sequential DynamoDB writes a metadata-heavy run performs within the lambda
# timeout; rows past the cap are dropped from the provenance record.
MAX_RECORDED_OUTPUT_METADATA_ROWS = 2000
# Cap on PipelineExecutionOutputFiles rows the end-state lambda records for one execution (one row
# per produced file). The rows are written in batches, so this ceiling is ~400 batched requests --
# well inside the lambda timeout -- while keeping an unbounded output block from consuming the whole
# budget. Rows past the cap are dropped and the omission is noted on the execution's log row.
MAX_RECORDED_OUTPUT_FILE_ROWS = 10000
# Cap on PipelineExecutionOutputResults rows recorded for one execution (one row per result file).
MAX_RECORDED_OUTPUT_RESULT_ROWS = 2000
# Aggregate ceiling on result-file CONTENT read into memory for one execution. A results row stores a
# whole file's text, so the row cap alone does not bound memory; collection stops once this budget is
# consumed. Sized well under the lambda's memory so a pipeline that stages large artefacts under
# results/ (rather than files/) cannot exhaust it.
MAX_RECORDED_OUTPUT_RESULT_CONTENT_BYTES = 32 * 1024 * 1024
# Bytes read from one result file: the results row stores at most MAX_TEXT_FIELD_BYTES, so anything
# past that is read and discarded. The margin is one whole UTF-8 character (4 bytes) so the read
# still exceeds the row's budget after a multi-byte character split at the range boundary is
# dropped -- otherwise the stored row would report itself complete when it is not.
RESULT_CONTENT_READ_BYTES = er.MAX_TEXT_FIELD_BYTES + 4
# Note appended to the execution's result log when a recording cap dropped provenance rows, so the
# record says it is partial rather than reading as the complete output set.
OUTPUT_ROWS_TRUNCATED_NOTE = (
    "Some output provenance rows were not recorded: the per-execution recording cap was reached.")
# The run's list of direct writes (EXECUTION_OUTPUTS_RESULTS_FILENAME under the results prefix) is read
# with one ranged GET of at most this many bytes plus one; a longer object fails the run.
EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES = 8 * 1024 * 1024
# Result-log note for manifest entries that are not recorded because they name no file of the output asset.
DIRECT_WRITES_DROPPED_NOTE = (
    "{count} direct-write manifest entries were not recorded: their paths are not files of the output asset.")
# Drop reasons, logged with their counts (never a path).
DIRECT_WRITE_DROP_NOT_A_PATH = "notAPath"
DIRECT_WRITE_DROP_NOT_A_FILE = "notAFile"
DIRECT_WRITE_DROP_EMPTY_SEGMENT = "emptySegment"
DIRECT_WRITE_DROP_BUCKET_NAME = "bucketNameSegment"
DIRECT_WRITE_DROP_SINGLE_FILE_ASSET = "singleFileAsset"
DIRECT_WRITE_DROP_OUTSIDE_LOCATION = "outsideLocation"
DIRECT_WRITE_DROP_NESTED_LOCATION = "nestedLocation"
# Read timeout of the synchronous cross-calls (file completion, metadata service): above the 900 s
# (15 minute) timeout of the invoked functions, so a call is never abandoned while it still runs.
CROSS_CALL_READ_TIMEOUT_SECONDS = 910
# Connect timeout of the same calls. It also bounds which closed connections are sent again: only an
# attempt that failed within this many seconds (_invoke_request_response), so changing it moves that window.
CROSS_CALL_CONNECT_TIMEOUT_SECONDS = 10
# Attempts of a synchronous cross-call that Lambda throttled (refused before the function ran) or whose
# connection failed (CONNECTION_ERRORS), and the base of the jittered backoff between them
# (_cross_call_delay: at most 1, 2 and 4 s).
CROSS_CALL_ATTEMPTS = 4
CROSS_CALL_BACKOFF_SECONDS = 1
# The error type a VAMS function answers with when Parameter Store throttling refused the resource
# names it resolves at import (common.resourceNames): it could not start, so its handler did not run.
# A synchronous callee answering with it ends this step's attempt with the same error, which the
# workflow definition retries (workflowAslBuilder RESOURCE_NAME_UNAVAILABLE_RETRIER), instead of
# recording a failed write-back (_raise_if_refused_at_start).
RESOURCE_NAME_UNAVAILABLE_ERROR = ResourceNameUnavailableError.__name__
# Generic write-back failure summary recorded on the execution when the asset file write-back did
# not land every output file (specifics go to the log).
FILE_WRITE_BACK_FAILURE = "The asset file write-back failed."
# Files the external completion accepts per call (its request model's cap). An output block with
# more files is written back in several calls of at most this many files each; one call with every
# file was refused outright and wrote nothing back.
MAX_FILES_PER_COMPLETION_CALL = MAX_FILES_PER_UPLOAD_REQUEST
# Output files a failed write-back names in the run's error; the rest are counted.
MAX_NAMED_WRITE_BACK_FAILURES = 20
# Per-file refusals of the file ingestion that the user can act on (a shared location: through the
# troubleshooting section the text names). The run's error repeats one by its fixed text after the file it
# refused; any other per-file error stays in the log.
USER_CORRECTABLE_WRITE_BACK_REFUSALS = frozenset({OWN_FILE_OUTPUT_REFUSAL, NESTED_PATH_REFUSAL,
                                                  SHARED_LOCATION_WRITE_REFUSAL})
# Generic write-back failure summary recorded on the execution when a metadata/attribute file
# cannot be read, parsed, or applied (specifics go to the log).
METADATA_WRITE_BACK_FAILURE = "The asset metadata write-back failed."
# Bound on the metadata service's message the write-back failure summary carries behind the
# constant, so a long refusal cannot grow the main row.
METADATA_WRITE_BACK_MESSAGE_MAX_CHARS = 1024
# Bound on the whole executionError summary, in UTF-8 bytes. The summary joins every distinct failure
# of the run, and each refused metadata file can carry its own service message, so the count of
# messages has no bound of its own. Equal to the error handler's MAX_ERROR_FIELD_BYTES
# (handleExecutionError.py), so both terminal writers leave the main row the same budget for its log.
MAX_EXECUTION_ERROR_BYTES = 16 * 1024
# The status values the reserved results object (EXECUTION_STATUS_RESULTS_FILENAME) may report.
# FAILED records the execution FAILED; SUCCEEDED leaves the outcome to the write-back result. A tuple,
# not a set: the value is compared as parsed, and a list or object there must compare unequal rather
# than fail to hash.
EXECUTION_STATUS_FAILED = "FAILED"
EXECUTION_STATUS_SUCCEEDED = "SUCCEEDED"
EXECUTION_STATUS_VALUES = (EXECUTION_STATUS_SUCCEEDED, EXECUTION_STATUS_FAILED)
# Error code recorded when a FAILED status object names none.
EXECUTION_STATUS_DEFAULT_ERROR = "PipelineReportedFailure"
# Upper bounds, in characters, on the error code and the cause text a status object contributes to
# executionError, so a larger value cannot grow the main row.
EXECUTION_STATUS_ERROR_MAX_CHARS = 256
EXECUTION_STATUS_CAUSE_MAX_CHARS = 1024
# Largest status object the step reads, in bytes: the size a results row stores whole, so a status
# object the results collector read is never a truncated prefix. A larger object is not read at all.
EXECUTION_STATUS_FILE_MAX_BYTES = er.MAX_TEXT_FIELD_BYTES
# Generic summaries recorded when the reserved status object exists but cannot be used (specifics go to
# the log): it cannot be read as UTF-8 JSON (empty, malformed, not UTF-8, over the size bound), or it
# parses but is not an object whose status is one of EXECUTION_STATUS_VALUES. Either way the pipeline
# signalled an outcome the step cannot read, so the run is not recorded SUCCEEDED over it.
EXECUTION_STATUS_FILE_UNREADABLE = "The pipeline execution status file could not be read."
EXECUTION_STATUS_FILE_INVALID = (
    "The pipeline execution status file could not be read: it must be a JSON object whose status is "
    "SUCCEEDED or FAILED.")
# Bound on the threads used to stamp staged output objects with their asset/upload provenance.
# An output block can hold thousands of objects and each stamp is a full-object copy, so they run
# in parallel to fit the lambda timeout; the S3 connection pool below is sized to match.
MAX_PARALLEL_S3_WORKERS = 16

try:
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    metadata_service_function = os.environ['METADATA_SERVICE_LAMBDA_FUNCTION_NAME']
    file_upload_function = os.environ['FILE_UPLOAD_LAMBDA_FUNCTION_NAME']
    asset_Database = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_upload_table_name = get_table_name(ResourceKeys.ASSET_UPLOADS_STORAGE_TABLE)
    workflow_execution_database_v2 = get_table_name(ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2)
    pipeline_executions_table = get_table_name(ResourceKeys.PIPELINE_EXECUTIONS_STORAGE_TABLE)
    pipeline_execution_output_files_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE)
    pipeline_execution_output_metadata_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE)
    pipeline_execution_output_results_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE)
    pipeline_execution_logs_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_LOGS_STORAGE_TABLE)
    # Read by the terminal lock release: the workflow row supplies the stored concurrencyRestriction and
    # the input rows the file versions the run held.
    workflow_table_name = get_table_name(ResourceKeys.WORKFLOW_STORAGE_TABLE_V2)
    workflow_execution_inputs_table = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE)
    workflow_execution_locks_table = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE)
    workflow_execution_configuration_table = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE)
    # Shared workflow SFN log group (same group for every workflow). Read from env, not
    # the ASL event, so it applies to executions of workflows that were not redeployed
    # with a newer ASL. Optional: empty string disables CloudWatch log retrieval.
    workflow_execution_log_group_arn = os.environ.get("WORKFLOW_EXECUTION_LOG_GROUP_ARN", "")
    # Orchestration bus + event source prefix for the workflow.execution.completed event (optional:
    # the event is skipped when the bus ARN is unset).
    orchestration_bus_arn = os.environ.get("ORCHESTRATION_BUS_ARN", "")
    orchestration_event_source_prefix = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")
    # The copy engine function name, a resource name this function cannot take as an environment
    # variable (the engine references this function). Resolved here like the table names, so a lookup
    # Parameter Store refuses fails init with ResourceNameUnavailableError, which the workflow retries.
    # "" while the deployment has not published it; _copy_engine_function_name reads it again then,
    # from the parameter itself, since the resolver remembers the miss for five minutes.
    try:
        copy_engine_function_name = get_resource_name(loc.ENGINE_FUNCTION_RESOURCE_KEY)
    except KeyError:
        copy_engine_function_name = ""
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
# Match the connection pool to the worker count so the parallel provenance stamps don't queue
# on a too-small pool (botocore defaults to 10).
s3_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'},
                   max_pool_connections=MAX_PARALLEL_S3_WORKERS)
# The events client publishes a best-effort completion event; bound its connect/read timeouts so an
# unreachable events endpoint fails fast rather than holding the end-state lambda.
events_retry_config = Config(connect_timeout=3, read_timeout=5, retries={'max_attempts': 2})

s3c = region_routing_s3_client()
s3r = region_routing_s3_resource()
# The ledger claims run eo.INGEST_CLAIM_WORKERS puts in parallel; size the pool for them.
dynamodb = boto3.resource('dynamodb', config=Config(
    retries={'max_attempts': 5, 'mode': 'adaptive'},
    max_pool_connections=max(eo.INGEST_CLAIM_WORKERS, MAX_PARALLEL_S3_WORKERS)))
# Asynchronous (Event) invokes only: they return at once and are safe to retry.
client = boto3.client('lambda', config=retry_config)
# Synchronous (RequestResponse) cross-calls to the file completion and the metadata service.
# botocore must neither retry them nor give up on them while they still run: botocore's default 60 s
# read timeout with retries sent a completion that ran longer a second (and third) time in parallel,
# which failed the run although its files had landed. The read timeout is above the invoked functions'
# own timeout, and only a throttle the function never ran for and a failed connection are sent again
# (_invoke_request_response).
invoke_config = Config(retries={'total_max_attempts': 1},
                       read_timeout=CROSS_CALL_READ_TIMEOUT_SECONDS,
                       connect_timeout=CROSS_CALL_CONNECT_TIMEOUT_SECONDS)
invoke_client = boto3.client('lambda', config=invoke_config)
logs_client = boto3.client('logs', config=retry_config)
events_client = boto3.client('events', config=events_retry_config)
asset_upload_table = dynamodb.Table(asset_upload_table_name)
buckets_table = dynamodb.Table(s3_asset_buckets_table)
# Synchronous calls to the copy engine (loc.call_engine). Every engine operation is safe to repeat,
# so the Rule 6 retries are kept; the read timeout is above the engine's own 15-minute timeout.
engine_invoke_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'}, read_timeout=960,
                              connect_timeout=10)
engine_invoke_client = boto3.client('lambda', config=engine_invoke_config)

# The current invocation's context, for the remaining-time bound of an engine call's retries.
_invocation_context = None


def _copy_engine_name_parameter():
    """The full name of the copy engine name parameter: the one CDK sets on this function, else the
    resource-name prefix plus the key (the same parameter). "" when neither is known."""
    parameter = os.environ.get(loc.ENV_ENGINE_FUNCTION_NAME_PARAMETER, "")
    if parameter:
        return parameter
    prefix = os.environ.get("VAMS_RESOURCE_PARAM_PREFIX", "").rstrip("/")
    return f"{prefix}/{loc.ENGINE_FUNCTION_RESOURCE_KEY.param_key}" if prefix else ""


def _copy_engine_function_name():
    """The copy engine function name for loc.call_engine: the one resolved at import, or, when the
    deployment had not published it then (it may still be applying), the name read again now.

    The resolver remembers a key it found missing for MISSING_KEY_TTL_SECONDS (5 minutes), longer than
    call_engine waits for a name (ENGINE_CALL_DEPLOY_WAIT_SECONDS), so on a KeyError the parameter is
    read directly with common.ssmParameters.read_parameter_value(), uncached and bounded. Any failure
    here answers "", which call_engine waits out for its deploy window before it fails."""
    global copy_engine_function_name
    if not copy_engine_function_name:
        try:
            try:
                name = get_resource_name(loc.ENGINE_FUNCTION_RESOURCE_KEY)
            except KeyError:
                parameter = _copy_engine_name_parameter()
                if not parameter:
                    raise
                name = read_parameter_value(parameter)
            copy_engine_function_name = name or ""
        except Exception as e:
            logger.warning(f"The copy engine function name could not be resolved yet ({type(e).__name__})")
            return ""
    return copy_engine_function_name


def _engine(operation, **fields):
    """The copy work of this step, done by the copy engine with its own role: this function holds no
    grant on the copy jobs table, the copy state machine or its executions. Raises
    loc.EngineCallFailed, which fails this step like a failed write of its own, so a run is never
    reported done on a call that did not happen; an engine that could not start because its resource
    names were refused raises ResourceNameUnavailableError instead, which the workflow retries."""
    context = _invocation_context
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    try:
        return loc.call_engine(engine_invoke_client, _copy_engine_function_name,
                               operation, remaining_ms=remaining, **fields)
    except loc.EngineCallFailed as e:
        if getattr(e, "error_type", "") == RESOURCE_NAME_UNAVAILABLE_ERROR:
            raise ResourceNameUnavailableError(
                f"The copy engine could not start for the {operation} call: its resource names were "
                f"refused while Parameter Store was throttled") from e
        raise


def _raise_if_refused_at_start(response, answer, callee):
    """Raise ResourceNameUnavailableError when a synchronous cross-call answered with that function
    error: an unhandled error (``FunctionError`` set) whose ``errorType`` names it. The callee raised
    it while loading (it resolves its names at import, backend Rule 10, and a name its finished init
    cached is never refused), so its handler did not run and nothing was written. Any other answer
    returns, for the caller's own handling."""
    if not (response or {}).get('FunctionError') or not isinstance(answer, dict):
        return
    if answer.get('errorType') != RESOURCE_NAME_UNAVAILABLE_ERROR:
        return
    logger.warning(f"The {callee} function could not start: its resource names were refused")
    raise ResourceNameUnavailableError(
        f"The {callee} function could not start: its resource names were refused while Parameter "
        f"Store was throttled")


class CrossCallThrottled(ResourceNameUnavailableError):
    """A synchronous cross-call was still throttled by Lambda after its in-invocation attempts. The
    callee never ran, so nothing moved: like a refused start, the step releases its ledger claims and
    ends the attempt with this error, and the workflow retries it with the throttle retrier
    (workflowAslBuilder THROTTLE_RETRIER, listed by its class name). It subclasses
    ResourceNameUnavailableError only so that every 'callee did not start' arm of this module handles
    it; Step Functions matches the error type by this class's own name."""


# The jitter source of _cross_call_delay and the clock that times an attempt (module attributes so tests can
# pin them).
_uniform = random.uniform
_monotonic = time.monotonic


def _cross_call_delay(attempt):
    """The wait after attempt ``attempt + 1`` of a synchronous cross-call: CROSS_CALL_BACKOFF_SECONDS *
    2 ** attempt seconds with its upper half jittered, so the runs of a burst that failed together do
    not all send again at the same moment."""
    ceiling = CROSS_CALL_BACKOFF_SECONDS * (2 ** attempt)
    return ceiling / 2 + _uniform(0, ceiling / 2)


def _cross_call_time_allows(delay):
    """True when this invocation can wait ``delay`` seconds and still keep the safety margin
    (loc.INVOCATION_SAFETY_MARGIN_MS) for the next attempt and the rest of the step; True when no
    invocation context is known."""
    remaining = getattr(_invocation_context, "get_remaining_time_in_millis", None)
    return remaining is None or remaining() - loc.INVOCATION_SAFETY_MARGIN_MS >= delay * 1000


def _invoke_request_response(function_name, payload):
    """Invoke a function synchronously. Two failures are sent again, at most CROSS_CALL_ATTEMPTS
    attempts in all, after a jittered backoff (_cross_call_delay) that never runs into the invocation's
    safety margin (_cross_call_time_allows):

    - A throttle (TooManyRequestsException): Lambda refused the invoke before the function ran. Still
      throttled after the last attempt, it is raised as CrossCallThrottled for the workflow to retry.
    - A connection failure (CONNECTION_ERRORS, the classes #1521 retries): no connection was made, or
      the connection closed before any response, typically a pooled connection the network dropped
      while it was idle (#2949). urllib3 discards that connection, so the next attempt opens a new one.
      A closed connection may still have delivered the call; both callees answer a repeat safely. The
      metadata service writes the same rows again (puts, and for replace_all the deletes of keys the
      file does not list), and the external file completion runs once per upload id and answers a
      repeat with the first call's stored result. A closed connection is sent again only when its
      attempt failed within CROSS_CALL_CONNECT_TIMEOUT_SECONDS, the fast drop #2949 shows: after a
      longer delivered call, a repeat of the completion would wait for the first call's result, which
      can run past this step's time. The last connection failure is raised, as before.

    Anything else is raised at once and never repeated: another ClientError, and a read timeout, which
    with CROSS_CALL_READ_TIMEOUT_SECONDS cannot come before this function's own 15-minute timeout. A
    function error is an answer, not an exception, and the caller handles it."""
    body = json.dumps(payload).encode('utf-8')
    for attempt in range(CROSS_CALL_ATTEMPTS):
        started = _monotonic()
        try:
            return invoke_client.invoke(
                FunctionName=function_name, InvocationType='RequestResponse', Payload=body)
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') != 'TooManyRequestsException':
                raise
            error, reason = e, "was throttled"
        except CONNECTION_ERRORS as e:
            # shortcut: the bound times this client's attempt, not the callee's run, so a fast close of a
            # delivered long completion is still sent again and its repeat can wait past this step's time
            # (the step then times out and the workflow's retry ingests the rest once). Upgrade when that
            # shows up: send the step's deadline with the completion so its repeat wait stops in time.
            if isinstance(e, ConnectionClosedError):
                elapsed = _monotonic() - started
                if elapsed > CROSS_CALL_CONNECT_TIMEOUT_SECONDS:
                    logger.warning(f"Invoke of {function_name} failed on its connection (ConnectionClosedError) "
                                   f"after {elapsed:.1f} s, over {CROSS_CALL_CONNECT_TIMEOUT_SECONDS} s; not "
                                   f"sending it again (attempt {attempt + 1} of {CROSS_CALL_ATTEMPTS})")
                    raise
            error, reason = e, f"failed on its connection ({type(e).__name__})"
        delay = _cross_call_delay(attempt)
        if attempt == CROSS_CALL_ATTEMPTS - 1 or not _cross_call_time_allows(delay):
            if isinstance(error, ClientError):
                raise CrossCallThrottled(
                    f"Invoke of {function_name} was still throttled after {attempt + 1} attempts; "
                    f"nothing ran") from error
            raise error
        logger.warning(f"Invoke of {function_name} {reason}; sending it again in {delay:.1f} s "
                       f"(attempt {attempt + 2} of {CROSS_CALL_ATTEMPTS})")
        time.sleep(delay)


def emit_workflow_execution_completed(workflow_execution_id, workflow_database_id, workflow_id,
                                      execution_status, started_at, completed_at,
                                      execution_group_id=""):
    """This lambda's `workflow.execution.completed` announcement: the shared emitter bound to the
    events client and bus configuration resolved at import. Best-effort — skipped (logged) when no
    bus is configured, and a publish failure is logged rather than failing the terminal-status write
    that precedes it."""
    return eo.emit_workflow_execution_completed(
        events_client, orchestration_bus_arn, orchestration_event_source_prefix,
        workflow_execution_id, workflow_database_id, workflow_id, execution_status,
        started_at, completed_at, execution_group_id=execution_group_id)


def _lambda_metadata_service(payload):
    """Invoke metadata service lambda"""
    return _invoke_request_response(metadata_service_function, payload)


def _lambda_file_ingestion(payload):
    """Invoke file upload lambda"""
    return _invoke_request_response(file_upload_function, payload)


def get_default_bucket_details(bucketId):
    """Get default S3 bucket details from database default bucket DynamoDB"""
    try:

        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(bucketId),
            Limit=1
        )
        # Use the first item from the query results
        bucket = bucket_response.get("Items", [{}])[0] if bucket_response.get("Items") else {}
        # A run that started before its asset's registration was disconnected fails here with the clear message
        require_connected(bucket)
        bucket_id = bucket.get('bucketId')
        bucket_name = bucket.get('bucketName')
        base_assets_prefix = bucket.get('baseAssetsPrefix')

        #Check to make sure we have what we need
        if not bucket_name or not base_assets_prefix:
            raise Exception(f"Error getting database default bucket details: missing bucket_name or base_assets_prefix")
        
        base_assets_prefix = normalize_base_prefix(base_assets_prefix)

        return {
            'bucketId': bucket_id,
            'bucketName': bucket_name,
            'baseAssetsPrefix': base_assets_prefix,
            **layout_fields(bucket),
            **bucket_region_fields(bucket)
        }
    except BucketNotConnectedError:
        raise
    except Exception as e:
        logger.exception(f"Error getting bucket details: {e}")
        raise Exception(f"Error getting bucket details.")

# A HEAD answer meaning the listed object no longer exists.
_GONE_ERROR_CODES = ('404', 'NoSuchKey', 'NotFound', 'NoSuchVersion')


def _head_listed_objects(bucketName: str, objects):
    """HEAD every listed object once, annotating each with its 'ContentType', 'VersionId',
    'Metadata' and 'ContentHeaders' (the system-defined headers a metadata-replacing copy restates).

    One HEAD per object serves the executable-type check below, the recorded output descriptors and
    the provenance stamp, so an output block costs a single HEAD per object however many consumers
    read it. The heads run in a bounded pool because a listing can hold thousands of objects."""
    def _head_one(obj):
        try:
            head = s3c.head_object(Bucket=bucketName, Key=obj['Key'])
        except ClientError as e:
            # Listed, then moved by an overlapping attempt of this step before this HEAD (#1271 D2):
            # it is no longer staged, which is what the listing would have said a moment later.
            if e.response.get('Error', {}).get('Code') in _GONE_ERROR_CODES:
                obj['_gone'] = True
                return
            raise
        obj['ContentType'] = head.get('ContentType', '') or ''
        obj['VersionId'] = head.get('VersionId', '') or ''
        obj['Metadata'] = head.get('Metadata', {}) or {}
        obj['ContentHeaders'] = {f: head[f] for f in COPY_PRESERVED_HEADER_FIELDS if head.get(f)}

    if not objects:
        return
    max_workers = min(MAX_PARALLEL_S3_WORKERS, len(objects))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        # list() drains the iterator so a head failure surfaces here rather than being dropped.
        list(executor.map(_head_one, objects))


def verify_get_path_objects(bucketName: str, pathPrefix: str):

    # Page the listing to exhaustion: an output block can hold more objects than a single
    # list_objects_v2 page returns. The result mirrors the list_objects_v2 response shape
    # ('Contents' present only when objects exist) that the callers read.
    objects = list_all_objects(bucketName, pathPrefix, client=s3c)

    #Do MIME check on whatever is uploaded to S3 at this point for this asset, before we do DynamoDB insertion, to validate it's not malicious
    _head_listed_objects(bucketName, objects)
    gone = [obj['Key'] for obj in objects if obj.get('_gone')]
    if gone:
        logger.info(f"{len(gone)} listed objects were moved before they could be read; skipped")
        objects = [obj for obj in objects if not obj.get('_gone')]
    for obj in objects:
        if not validateUnallowedFileExtensionAndContentType(obj['Key'], obj.get('ContentType', '')):
            raise Exception("Pipeline uploaded objects contains a potentially malicious executable type object. Unable to process asset upload.")

    all_outputs = {'Contents': objects} if objects else {}
    logger.info(all_outputs)

    return all_outputs

def lookup_existing_asset(database_id, asset_id):
    asset_table = dynamodb.Table(asset_Database)
    asset = asset_table.get_item(
        Key={'databaseId': database_id, 'assetId': asset_id})
    if 'Item' in asset:
        return asset['Item']
    else:
        return None

def create_external_upload_record(asset_id, database_id, upload_type, baseFileKeyPrefix):
    """Create an external upload record in DynamoDB"""
    try:
        # Generate upload ID
        upload_id = f"y{str(uuid.uuid4())}"
        
        # Calculate expiration time (7 days from now)
        now = utc_now()
        expires_at = int((now + timedelta(days=UPLOAD_EXPIRATION_DAYS)).timestamp())
        
        # Create upload record
        upload_record = AssetUploadTableModel(
            uploadId=upload_id,
            assetId=asset_id,
            databaseId=database_id,
            uploadType=upload_type,
            createdAt=now.isoformat(),
            expiresAt=expires_at,
            totalFiles=0,  # Will be updated later
            totalParts=0,  # Not relevant for external uploads
            status="initialized",
            isExternalUpload=True,
            temporaryPrefix=baseFileKeyPrefix
        )
        
        # Save to DynamoDB
        asset_upload_table.put_item(Item=upload_record.to_dict())
        
        return upload_id
    except Exception as e:
        logger.exception(f"Error creating external upload record: {e}")
        raise e

def update_s3_object_metadata(key, asset_id, database_id, upload_id, bucket_name,
                              content_type=None, existing_metadata=None, content_headers=None):
    """Update S3 object metadata with asset and upload information.

    content_type/existing_metadata/content_headers carry the object's already-read HEAD so a caller
    that listed the object does not re-read it; content_type or existing_metadata being unset falls
    back to a head_object here."""
    try:
        # Get current object metadata
        if content_type is None or existing_metadata is None:
            head_response = s3c.head_object(Bucket=bucket_name, Key=key)
            content_type = head_response.get('ContentType', 'application/octet-stream')
            existing_metadata = head_response.get('Metadata', {})
            content_headers = head_response

        # Merge existing metadata with new metadata
        metadata = {**existing_metadata, DATABASE_ID_METADATA_KEY: database_id, ASSET_ID_METADATA_KEY: asset_id, UPLOAD_ID_METADATA_KEY: upload_id}

        # Use boto3 resource copy() which automatically handles multipart for large files
        copy_source = {
            'Bucket': bucket_name,
            'Key': key
        }
        extra_args = replace_metadata_copy_args(content_headers or {}, metadata)
        extra_args['ContentType'] = content_type
        # Grant the bucket owner full control so a version written into a
        # cross-account asset bucket is owned/readable by that account.
        extra_args['ACL'] = 'bucket-owner-full-control'
        s3r.Object(bucket_name, key).copy(copy_source, ExtraArgs=extra_args)

        return True
    except Exception as e:
        logger.exception(f"Error updating S3 object metadata: {e}")
        return False


def _stamp_output_objects(objects, asset_id, database_id, upload_id, bucket_name):
    """Stamp every staged output object with its asset/upload provenance metadata, in a bounded pool
    so a thousand-file output completes within the lambda timeout.

    Each object carries the content type and user metadata read when it was listed, so no additional
    head_object is issued. Returns True only when every stamp succeeded; ingesting an unstamped
    object would land a file in the asset with no provenance."""
    if not objects:
        return True

    def _stamp_one(obj):
        return update_s3_object_metadata(
            obj['Key'], asset_id, database_id, upload_id, bucket_name,
            content_type=obj.get('ContentType') or None,
            existing_metadata=obj.get('Metadata'),
            content_headers=obj.get('ContentHeaders'))

    max_workers = min(MAX_PARALLEL_S3_WORKERS, len(objects))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(_stamp_one, objects))
    return all(results)


def _ingestion_outcome(result):
    """Read a file-ingestion response body as (all_succeeded, ingested_relative_keys).

    The ingestion API answers 200 whenever at least ONE file succeeded, reporting the all-succeeded
    flag in overallSuccess and per-file outcomes in fileResults, so a partially failed write-back is
    only visible in the body. ingested_relative_keys is None when the body carries no per-file
    results (nothing to narrow the recorded outputs by)."""
    if not result:
        return False, None
    all_succeeded = bool(result.get('overallSuccess', True))
    file_results = result.get('fileResults')
    if not isinstance(file_results, list):
        return all_succeeded, None
    ingested = {_result_relative_key(entry) for entry in file_results
                if isinstance(entry, dict) and entry.get('success')}
    return all_succeeded, ingested


def _landed_asset_versions(result):
    """{relativeKey: VersionId} of the asset files a file-ingestion response wrote (#1929). A file
    whose version the completion did not know (unversioned bucket, a copy job) is not listed."""
    file_results = (result or {}).get('fileResults')
    if not isinstance(file_results, list):
        return {}
    return {_result_relative_key(entry): entry['versionId']
            for entry in file_results
            if isinstance(entry, dict) and entry.get('success') and entry.get('versionId')
            and not entry.get('ingestionJobId')}


def _pending_ingestion_jobs(result):
    """{relativeKey: copy job id} of the files a file-ingestion response handed to copy jobs."""
    file_results = (result or {}).get('fileResults')
    if not isinstance(file_results, list):
        return {}
    return {_result_relative_key(entry): entry.get('ingestionJobId')
            for entry in file_results
            if isinstance(entry, dict) and entry.get('success') and entry.get('ingestionJobId')}


def _result_relative_key(entry):
    """A file-ingestion result's relativeKey in the form this step keys its outputs by
    (er.output_file_record_path: no leading '/', except a path with an empty segment right after the
    asset's location, '//x.glb', kept whole).

    The completion echoes each file's relativeKey as it was sent, and an asset file is sent with a
    leading '/' (_completion_request_key)."""
    return er.output_file_record_path(entry.get('relativeKey') or '')


def _completion_request_key(relative_key, upload_type):
    """The relativeKey the external completion is sent for an output: an asset file's path in the asset
    with a leading '/', so the upload handler reads it as a path and never as one of the asset's keys
    (common.assetLocations.object_key_for_request; an output written into a subfolder named like the
    location lands in that subfolder, and '//x.glb' names the key with an empty segment right after the
    location, #2126); a preview's basename as it is."""
    if upload_type != "assetFile":
        return relative_key
    return er.normalize_file_key(relative_key)


def _output_file_path(relative, extension="/"):
    """The relativeFilePath (er.output_file_record_path) of an asset file output staged at `relative`
    below the output files folder, with the output base-execution path extension inserted before its
    own filename (common.workflows.outputPathExtension).

    The key below the folder is the output's path in the asset without its leading '/', as
    relative_path_in reads an asset key: 'files/x.glb' is written to '/x.glb' and 'files//x.glb' to
    '//x.glb', the file whose key has an empty segment right after the asset's location (#2126). The
    extension helper drops every leading '/', so the ones the key starts with are put back."""
    leading = relative[:len(relative) - len(relative.lstrip("/"))]
    return er.output_file_record_path(
        "/" + leading + ope.apply_output_path_extension(relative, extension))


def _completion_relative_key(file_key, upload_type, baseFileKeyPrefix, extension="/"):
    """The asset-relative key the external completion lands a staged output file under, in the form this
    step keys its outputs by (_output_file_path; _completion_request_key adds the leading '/' on the wire).

    An asset file keeps its path below the output folder, an empty segment included, with the output
    base-execution path extension inserted before its own filename; a preview lands under its basename."""
    if upload_type != "assetFile":
        return os.path.basename(file_key)
    file_name = file_key[len(baseFileKeyPrefix):] if file_key.startswith(baseFileKeyPrefix) else file_key
    return _output_file_path(file_name, extension)


def _completion_chunks(objects, max_files=MAX_FILES_PER_COMPLETION_CALL):
    """Split listed output objects into completion calls of at most max_files objects, in listing
    order. A '.previewFile.' object travels in the same call as its base file (the completion
    checks a preview's base file in the same request, or in the asset once it landed), so the
    objects are grouped by base file first and whole groups are packed into calls."""
    groups = {}
    for obj in objects:
        groups.setdefault(obj['Key'].split(PREVIEW_FILE_PATTERN)[0], []).append(obj)
    chunks, current = [], []
    for group in groups.values():
        if current and len(current) + len(group) > max_files:
            chunks.append(current)
            current = []
        # A group larger than a whole call (thousands of previews of one file) is split; its
        # previews past the first call find the base file in the asset once it landed.
        while len(group) > max_files:
            chunks.append(group[:max_files])
            group = group[max_files:]
        current.extend(group)
    if current:
        chunks.append(current)
    return chunks


def _refused_write_back_reasons(result):
    """{relativeKey: reason} of the files a file-ingestion response refused for a reason the user can
    correct (USER_CORRECTABLE_WRITE_BACK_REFUSALS)."""
    file_results = (result or {}).get('fileResults')
    if not isinstance(file_results, list):
        return {}
    return {_result_relative_key(entry): entry.get('error')
            for entry in file_results
            if isinstance(entry, dict) and not entry.get('success')
            and entry.get('error') in USER_CORRECTABLE_WRITE_BACK_REFUSALS}


def _named_write_back_failures(relative_keys, reasons=None):
    """Run-error entries naming the output files the write-back did not land: the first
    MAX_NAMED_WRITE_BACK_FAILURES by name, each followed by its refusal when the ingestion refused it
    for a reason the user can correct, the rest counted."""
    keys = sorted(relative_keys)
    reasons = reasons or {}
    entries = [f"Writing output file '{key}' into the asset failed: {reasons[key]}" if reasons.get(key)
               else f"Writing output file '{key}' into the asset failed."
               for key in keys[:MAX_NAMED_WRITE_BACK_FAILURES]]
    if len(keys) > MAX_NAMED_WRITE_BACK_FAILURES:
        entries.append(f"{len(keys) - MAX_NAMED_WRITE_BACK_FAILURES} more output files were not "
                       f"written into the asset.")
    return entries


# A retried attempt can overlap the attempt it retries: a state timeout ends the attempt for Step
# Functions while its Lambda keeps running. Before it decides what to ingest, an attempt waits (bounded
# by these limits and its own remaining time, keeping EARLIER_INGESTION_WAIT_MARGIN_SECONDS for its own
# work) while another live attempt holds outputs `moving`, re-reading the ledger as it goes, so it takes
# over nothing that attempt is about to settle. A holder whose upload has finished but whose rows stay
# `moving` for EARLIER_INGESTION_SETTLE_GRACE_SECONDS more is treated as gone.
EARLIER_INGESTION_WAIT_MAX_SECONDS = 600
EARLIER_INGESTION_WAIT_MARGIN_SECONDS = 300
EARLIER_INGESTION_POLL_SECONDS = 5
EARLIER_INGESTION_SETTLE_GRACE_SECONDS = 60
# The margin and grace scale down with a shorter function timeout (#1271 D3): at most these fractions
# of the time the attempt started with, so an attempt with a short timeout can still wait and take over.
EARLIER_INGESTION_MARGIN_FRACTION = 1 / 3
EARLIER_INGESTION_GRACE_FRACTION = 1 / 6
UPLOAD_STATUS_PROCESSING = "processing"


class EarlierIngestionInProgress(Exception):
    """Another live attempt of this run still holds outputs `moving` when this attempt's wait budget is
    spent. Raised instead of ingesting those outputs a second time; the outputs that attempt holds are
    left to it. The state's Catch records the run FAILED unless a later attempt runs (see #1290 for the
    errors the process-output retrier lists)."""


def _wait_sleep(seconds):
    time.sleep(seconds)


def _now_epoch():
    return time.time()


def _attempt_holder(context):
    """This attempt's ledger holder id: its Lambda request id, unique per invocation."""
    return str(getattr(context, "aws_request_id", "") or "") or f"attempt-{uuid.uuid4()}"


def _read_ingest_ledger(workflow_execution_id):
    """The run's ingest ledger (see common.workflows.executionOutputs), or {} when it cannot be read: a
    failed read leaves the attempt recording what it still finds staged, as before the ledger."""
    try:
        return eo.read_ingest_ledger(dynamodb, pipeline_execution_output_files_table, workflow_execution_id)
    except Exception as e:
        logger.warning(f"Could not read the run's ingest ledger (non-critical): {e}")
        return {}


def _write_ingest_ledger(workflow_execution_id, descriptors, state, upload_id=""):
    """Best-effort ledger write (used to settle `ingested`, which is true whoever wrote the row)."""
    try:
        eo.write_ingest_ledger(dynamodb, pipeline_execution_output_files_table, workflow_execution_id,
                               descriptors, state, upload_id=upload_id)
    except Exception as e:
        logger.warning(f"Could not write the run's ingest ledger (non-critical): {e}")


def _claim_ingest_rows(workflow_execution_id, descriptors, holder, upload_id, takeover):
    """The outputs this attempt may hand to ingestion: those it marked `moving` with a conditional put.
    Without a run id there is no ledger and every output is handed over as before. A ledger that cannot
    be written falls back to the same (best-effort, as every ledger call): the upload handler still
    writes no second version of an output this run already wrote (destination_written_by_execution)."""
    if not workflow_execution_id:
        return list(descriptors)
    try:
        return eo.claim_ingest_rows(dynamodb, pipeline_execution_output_files_table, workflow_execution_id,
                                    descriptors, holder, upload_id, _now_epoch(), takeover=takeover)
    except Exception as e:
        logger.warning(f"Could not claim outputs in the run's ingest ledger; handing all over (non-critical): {e}")
        return list(descriptors)


def _drop_ingest_ledger_rows(workflow_execution_id, descriptors, holder=None):
    try:
        eo.drop_ingest_ledger_rows(dynamodb, pipeline_execution_output_files_table, workflow_execution_id,
                                   descriptors, holder=holder)
    except Exception as e:
        logger.warning(f"Could not update the run's ingest ledger (non-critical): {e}")


def _destination_key(descriptor, asset, registration):
    """Where the upload handler writes an output in the asset (mirrors uploadFile.complete_external_upload):
    a file under the asset's location at its path in the asset (the completion is sent the path with a
    leading '/', _completion_request_key), a preview under the asset's previews folder by basename. The
    registration (the bucket details) gives the prefix and the layout those folders follow."""
    asset_id = asset.get('assetId', '')
    database_id = live_database_id(asset.get('databaseId'))
    relative = descriptor.get("relativeFilePath") or ""
    if descriptor.get("fileType") == "preview":
        return derive_asset_preview_prefix(registration, database_id, asset_id) + os.path.basename(relative)
    base = (asset.get('assetLocation') or {}).get('Key') or derive_location(registration, database_id, asset_id)
    # Resolved as the upload handler resolves the path (common.assetLocations); a single-file asset's
    # own file path names its object, and '//x.glb' its key with an empty segment (#2126)
    return object_key_for_request(base, er.normalize_file_key(relative)) or normalize_location(base)


def _written_by_execution(bucket, key, workflow_execution_id):
    """Whether the current version at `key` was written by this run (its change provenance names it),
    the same evidence the upload handler uses to skip a second copy. Unreadable counts as no."""
    if not workflow_execution_id:
        return False
    try:
        head = s3c.head_object(Bucket=bucket, Key=key)
    except Exception as e:
        if not (isinstance(e, ClientError)
                and e.response.get('Error', {}).get('Code') in _GONE_ERROR_CODES):
            logger.warning(f"Could not read destination {key} (non-critical): {e}")
        return False
    return (head.get('Metadata') or {}).get(VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY) \
        == workflow_execution_id


def _landed_takeovers(claimed, prior_ledger, holder, asset, bucket_name, registration,
                      workflow_execution_id):
    """Split claimed outputs into (already landed, still to ingest).

    An output this attempt took over from another holder (its row was `moving` under someone else)
    may have been written by that holder's ingestion before it was killed: when one ingestion call
    outlasts the function timeout, every attempt dies mid-call and re-running it would never finish.
    When the destination's current version carries this run's provenance, the output landed; it is
    recorded from that evidence instead of being handed to ingestion again. Outputs with no such
    evidence, and outputs no one held before, are ingested."""
    def _check(d):
        row = prior_ledger.get(eo.ingest_ledger_sort_key(d)) or {}
        taken_over = (row.get("ingestState") == eo.INGEST_STATE_MOVING
                      and row.get("ingestHolder") != holder)
        if taken_over and _written_by_execution(
                bucket_name, _destination_key(d, asset, registration), workflow_execution_id):
            # The holder listed the version it stamped; delete that one too once it is not current.
            return {**d, "_priorStagedVersionId": row.get("s3VersionId") or ""}
        return None

    # The destination checks are independent HEADs: run them in the stamp step's bounded pool (#1271 D4).
    checked = _in_s3_pool(_check, claimed)
    landed = [c for c in checked if c is not None]
    to_ingest = [d for d, c in zip(claimed, checked) if c is None]
    if landed:
        logger.info(f"{len(landed)} taken-over outputs had already landed; recorded without re-ingesting")
    return landed, to_ingest


def _finish_landed_takeovers(landed, workflow_execution_id, holder, source_bucket):
    """Remove the staged versions of taken-over outputs that already landed, then settle them
    `ingested` (the order the normal path uses, see D2). Returns the descriptors to record."""
    clean = [{k: v for k, v in d.items() if k != "_priorStagedVersionId"} for d in landed]
    extra = {eo.ingest_ledger_sort_key(c): {**c, "s3VersionId": d["_priorStagedVersionId"]}
             for c, d in zip(clean, landed)
             if d.get("_priorStagedVersionId") and d["_priorStagedVersionId"] != c.get("s3VersionId")}
    _remove_then_settle(workflow_execution_id, clean, clean, holder, source_bucket, extra)
    return clean


# Outputs settled per batch: each batch's staged versions are removed, then its rows marked `ingested`,
# so an attempt killed part-way leaves every finished batch recorded (#1271 D4).
SETTLE_BATCH_SIZE = 100


def _in_s3_pool(fn, items):
    """map(fn, items) in the bounded S3 worker pool the provenance stamp uses, in order."""
    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_S3_WORKERS, len(items))) as executor:
        return list(executor.map(fn, items))


def _remove_then_settle(workflow_execution_id, descriptors, landed, holder, source_bucket,
                        extra_versions=None):
    """For the outputs that landed, batch by batch: delete their listed staged versions (plus any
    `extra_versions` by sort key), then mark them `ingested`. Delete-before-mark holds per output (D2,
    #1291); an attempt killed mid-way keeps the batches it finished. Finally drop this holder's rows
    of the outputs that did not land."""
    extra_versions = extra_versions or {}
    for i in range(0, len(landed), SETTLE_BATCH_SIZE):
        batch = landed[i:i + SETTLE_BATCH_SIZE]
        _remove_listed_staged_versions(
            batch + [extra_versions[k] for k in (eo.ingest_ledger_sort_key(d) for d in batch)
                     if k in extra_versions], source_bucket)
        _write_ingest_ledger(workflow_execution_id, batch, eo.INGEST_STATE_INGESTED)
    landed_keys = {eo.ingest_ledger_sort_key(d) for d in landed}
    _drop_ingest_ledger_rows(
        workflow_execution_id,
        [d for d in descriptors if eo.ingest_ledger_sort_key(d) not in landed_keys], holder=holder)


def _release_refused_call(workflow_execution_id, claimed, stamped_keys, holder, source_bucket):
    """Undo this attempt's part of a write-back call whose function could not start (it answered
    ResourceNameUnavailableError, so nothing moved and no copy job started).

    The provenance stamp already wrote a full copy of each stamped object as its current version, so
    the version this attempt listed is deleted (as after a move, #1291): its content stays staged in
    the stamped copy, which the retried attempt lists, stamps and ingests, and no older version is left
    behind. A listed version is deleted only while the key's current version is another one, so the
    copy holding the content is never the one removed. Then this holder's `moving` rows are released,
    so the retry claims those outputs again. An unstamped object (a large file a copy job would read)
    keeps its listed version."""
    def _superseded(d):
        listed = d.get("s3VersionId") or ""
        if listed in ("", "null"):
            return None
        try:
            current = s3c.head_object(Bucket=d.get("s3Bucket") or source_bucket, Key=d.get("s3Key") or "")
        except Exception as e:
            logger.warning(f"Could not read the staged {d.get('s3Key')} (non-critical): {e}")
            return None
        return d if (current.get("VersionId") or listed) != listed else None

    stamped = [d for d in claimed if d.get("s3Key") in stamped_keys]
    _remove_listed_staged_versions([d for d in _in_s3_pool(_superseded, stamped) if d], source_bucket)
    _drop_ingest_ledger_rows(workflow_execution_id, claimed, holder=holder)


def _remove_listed_staged_versions(descriptors, default_bucket):
    """After outputs landed, delete the staged object VERSION each was listed at (#1291).

    The provenance stamp copies each staged object onto itself, which on a versioned bucket writes a
    NEW version, and the move deletes only the current (stamped) version, so the version the pipeline
    wrote became current again and the output stayed staged. The listed version id is immutable and is
    never the one the stamp wrote, so deleting exactly that version removes the original and nothing
    else: not the stamped version a queued large-file copy still reads (the copy deletes it when done),
    not another key's, not another version of this key. An unversioned bucket lists no id ('' or
    'null' for a version written while versioning was off, which the stamp overwrote in place), and
    nothing is deleted here. Best-effort: a failed delete leaves a staged copy behind, as before."""
    def _delete(d):
        version_id = d.get("s3VersionId") or ""
        key = d.get("s3Key") or ""
        if not key or version_id in ("", "null"):
            return
        try:
            s3c.delete_object(Bucket=d.get("s3Bucket") or default_bucket, Key=key, VersionId=version_id)
        except Exception as e:
            logger.warning(f"Could not remove the staged version of {key} (non-critical): {e}")

    # Independent deletes: the stamp step's bounded pool (#1271 D4).
    _in_s3_pool(_delete, descriptors)


def _already_ingested(descriptor, ledger):
    row = ledger.get(eo.ingest_ledger_sort_key(descriptor))
    return bool(row) and row.get("ingestState") == eo.INGEST_STATE_INGESTED


def _remaining_seconds(context):
    try:
        return int(context.get_remaining_time_in_millis()) / 1000.0
    except Exception:
        return 0.0


def _attempt_limits(context, start_seconds=None):
    """(wait margin, settle grace) in seconds for this attempt: the fixed limits, capped at a fraction
    of the time the attempt started with (`start_seconds`, else its remaining time now)."""
    start = _remaining_seconds(context) if start_seconds is None else start_seconds
    margin = min(EARLIER_INGESTION_WAIT_MARGIN_SECONDS, start * EARLIER_INGESTION_MARGIN_FRACTION)
    grace = min(EARLIER_INGESTION_SETTLE_GRACE_SECONDS,
                max(EARLIER_INGESTION_POLL_SECONDS, start * EARLIER_INGESTION_GRACE_FRACTION))
    return margin, grace


def _upload_processing(upload_id, asset_id):
    """Whether an upload record is still 'processing' (an unreadable record counts as processing)."""
    try:
        item = asset_upload_table.get_item(Key={'uploadId': upload_id, 'assetId': asset_id}).get('Item')
    except Exception as e:
        logger.warning(f"Could not read an earlier attempt's upload record (non-critical): {e}")
        return True
    return bool(item) and item.get('status') == UPLOAD_STATUS_PROCESSING


def _await_earlier_ingestion(workflow_execution_id, asset_id, context, holder, start_seconds=None):
    """Wait, bounded, while another live attempt holds outputs `moving`; return the ledger as read at
    the end and the takeover map ({sort key: (holder, movingSince)}) of rows whose holder is gone (its
    upload finished EARLIER_INGESTION_SETTLE_GRACE_SECONDS ago and it never settled them).

    Rows still held by a live attempt when the wait ends stay in the ledger as `moving`; the caller
    leaves them to that attempt."""
    ledger = _read_ingest_ledger(workflow_execution_id)
    margin, grace = _attempt_limits(context, start_seconds)
    budget = min(EARLIER_INGESTION_WAIT_MAX_SECONDS, _remaining_seconds(context) - margin)
    waited = 0.0
    finished_at = {}
    while True:
        now = _now_epoch()
        live = {k: r for k, r in ledger.items() if eo.is_live_moving_row(r, holder, now)}
        takeover, pending = {}, 0
        for upload_id in sorted({r.get("uploadId", "") for r in live.values()}):
            rows = {k: r for k, r in live.items() if r.get("uploadId", "") == upload_id}
            if upload_id and not _upload_processing(upload_id, asset_id):
                finished_at.setdefault(upload_id, waited)
                if waited - finished_at[upload_id] >= grace:
                    takeover.update({k: (r.get("ingestHolder"), r.get("movingSince")) for k, r in rows.items()})
                    continue
            pending += len(rows)
        if not pending or waited + EARLIER_INGESTION_POLL_SECONDS > budget:
            if pending:
                logger.warning(f"{pending} outputs are still held by another live attempt after {waited:.0f}s")
            return ledger, takeover
        _wait_sleep(EARLIER_INGESTION_POLL_SECONDS)
        waited += EARLIER_INGESTION_POLL_SECONDS
        ledger = _read_ingest_ledger(workflow_execution_id)


class _NothingClaimed(Exception):
    """Every output this attempt meant to hand over was claimed by another attempt first."""


def _await_held_outputs(workflow_execution_id, held, context, holder, start_seconds=None):
    """Wait, bounded by the attempt's remaining time, until every output another live attempt held is
    `ingested`; return the ledger as last read. Raises EarlierIngestionInProgress when the budget is
    spent first, or when an output that attempt held was released un-ingested (its ingestion failed),
    so the step is retried and the output claimed then, instead of this attempt recording the run
    without it or ingesting it a second time beside the holder."""
    keys = {eo.ingest_ledger_sort_key(d) for d in held}
    margin, _grace = _attempt_limits(context, start_seconds)
    budget = _remaining_seconds(context) - margin
    waited = 0.0
    while True:
        ledger = _read_ingest_ledger(workflow_execution_id)
        now = _now_epoch()
        open_keys = {k for k in keys if (ledger.get(k) or {}).get("ingestState") != eo.INGEST_STATE_INGESTED}
        if not open_keys:
            return ledger
        if any(not eo.is_live_moving_row(ledger.get(k), holder, now) for k in open_keys):
            raise EarlierIngestionInProgress(
                "An output another attempt of this run held was not ingested; retry to ingest it")
        if waited + EARLIER_INGESTION_POLL_SECONDS > budget:
            raise EarlierIngestionInProgress(
                f"{len(open_keys)} outputs are still being ingested by another attempt of this run")
        _wait_sleep(EARLIER_INGESTION_POLL_SECONDS)
        waited += EARLIER_INGESTION_POLL_SECONDS


def _partition_for_ingest(descriptors, ledger, holder, takeover):
    """Split listed outputs into (to_claim, already_ingested, held_by_live_attempt, with_the_engine).

    An output an earlier attempt handed to the large object copy engine (`engine-copying`) is neither
    claimed nor waited on here: its job, whose id is derived from the run and the file, is folded back
    into this attempt's batch from the jobs table (_merge_earlier_attempts), and FinalizeOutputs
    settles its row once the copy ended. The takeover age rules apply to `moving` rows only; an engine
    copy is bounded by the run's maximum output-ingestion wait instead."""
    now = _now_epoch()
    to_claim, earlier, held, engine = [], [], [], []
    for d in descriptors:
        key = eo.ingest_ledger_sort_key(d)
        row = ledger.get(key)
        state = (row or {}).get("ingestState")
        if state == eo.INGEST_STATE_INGESTED:
            earlier.append(d)
        elif state == eo.INGEST_STATE_ENGINE_COPYING:
            engine.append(d)
        elif eo.is_live_moving_row(row, holder, now) and key not in takeover:
            held.append(d)
        else:
            to_claim.append(d)
    return to_claim, earlier, held, engine


def _mark_engine_copying(workflow_execution_id, descriptors, job_ids, holder):
    """Move this attempt's `moving` rows of the outputs a call handed to copy jobs to `engine-copying`
    with their job ids. Best-effort, as every ledger call: a row left `moving` is taken over later and
    handed to the same job again (the job id is deterministic, so no second job starts)."""
    if not workflow_execution_id or not descriptors:
        return
    try:
        eo.mark_engine_copying(dynamodb, pipeline_execution_output_files_table, workflow_execution_id,
                               descriptors, job_ids, holder)
    except Exception as e:
        logger.warning(f"Could not record the engine hand-off in the run's ingest ledger (non-critical): {e}")


def _settle_engine_rows(workflow_execution_id, outcomes):
    """FinalizeOutputs: settle the run's ledger rows of outputs the copy engine copied from the copy
    jobs' outcomes (`outcomes`: {relativeKey: job row}). A SUCCEEDED copy's row becomes `ingested`; any
    other end (failed, cancelled, not reported) releases the row, and the run records that file as
    failed (#1123). Covers the `engine-copying` rows and a `moving` row the engine copied whose
    attempt died before it recorded the hand-off (matched by the job's source key, after the job
    ended; eo.settle_engine_rows). Best-effort."""
    if not workflow_execution_id:
        return
    rows = [row for row in (outcomes or {}).values() if row.get("jobId")]
    status_by_job = {row["jobId"]: row.get("status") for row in rows}
    jobs_by_source_key = {row["sourceKey"]: (row["jobId"], row.get("status")) for row in rows
                          if row.get("sourceKey")}
    try:
        ledger = eo.read_ingest_ledger(dynamodb, pipeline_execution_output_files_table, workflow_execution_id)
        eo.settle_engine_rows(dynamodb, pipeline_execution_output_files_table, workflow_execution_id,
                              ledger, status_by_job, loc.STATUS_SUCCEEDED,
                              jobs_by_source_key=jobs_by_source_key,
                              terminal_statuses=loc.TERMINAL_JOB_STATUSES)
    except Exception as e:
        logger.warning(f"Could not settle the engine rows of the run's ingest ledger (non-critical): {e}")


def _merge_earlier_outputs(collected_output_files, ledger, staged_keys_by_type):
    """Add to the collected outputs the ones an earlier attempt of this run ingested.

    A row in `ingested` landed. A row still `moving` belongs to an attempt that ended before it saw the
    ingestion response: its output landed when its staged source is gone, because ingestion deletes the
    staged source only after the copy into the asset succeeded. That inference is drawn only for an
    output type whose staged listing this attempt read (`staged_keys_by_type` holds a set for it); a
    type whose listing failed or was not read adds nothing from `moving` rows."""
    seen = {eo.ingest_ledger_sort_key(d) for d in collected_output_files}
    for sort_key, row in ledger.items():
        if sort_key in seen:
            continue
        state = row.get("ingestState")
        if state == eo.INGEST_STATE_INGESTED:
            landed = True
        elif state == eo.INGEST_STATE_MOVING:
            staged = staged_keys_by_type.get(row.get("fileType", "file"))
            landed = staged is not None and row.get("s3Key", "") not in staged
        else:
            landed = False
        if landed:
            collected_output_files.append(eo.ledger_row_descriptor(row))
            seen.add(sort_key)


def process_external_upload(upload_id, asset_id, database_id, upload_type, files, baseFileKeyPrefix, request_context, workflow_id=None, execution_id=None, change_user_id=None, file_base_execution_path_extension="/", source_bucket=None, mfa_enabled=None, ingestion_batch_id=None, workflow_database_id=None):
    """Process an external upload using the fileIngestion Lambda.

    file_base_execution_path_extension is inserted into each output file's relative path immediately
    before the final filename (see common.workflows.outputPathExtension), so each pipeline's own
    output folder structure is preserved and the extension names the leaf folder. It defaults to '/'
    (no extra path segment). It applies to asset FILE outputs, whose key is path-structured; preview
    outputs are basename-only and are unaffected.

    mfa_enabled is the launching end user's MFA state, propagated on the cross-call so the
    delegated write is authorized with the same MFA-gated roles the launch was. None leaves it
    unset, which the cross-call treats as an MFA-satisfied system call."""
    extension = file_base_execution_path_extension
    try:
        # Prepare the request payload
        file_list = [{"relativeKey": _completion_request_key(
                          _completion_relative_key(file_key, upload_type, baseFileKeyPrefix, extension), upload_type),
                      "tempKey": file_key}
                     for file_key in files]

        # Create the request body. sourceBucket tells fileIngestion to READ the tempKey files from
        # the run bucket (where the pipelines staged them) while still writing to the asset bucket.
        body = {
            "assetId": asset_id,
            "databaseId": database_id,
            "uploadType": upload_type,
            "files": file_list,
            "workflowId": workflow_id,
            "workflowExecutionId": execution_id,
            "changeUserId": change_user_id
        }
        if source_bucket:
            body["sourceBucket"] = source_bucket
        # Files over the async threshold are then handed to copy jobs in this batch, which this
        # step waits on, instead of the large-file queue.
        if ingestion_batch_id:
            body["ingestionBatchId"] = ingestion_batch_id
            if workflow_database_id:
                body["workflowDatabaseId"] = workflow_database_id
        
        # Create the Lambda payload to simulate an API Gateway request. The write-back is a
        # system action attributed to the executing user (SYSTEM_USER for auto-triggers), so
        # identity travels as a lambdaCrossCall rather than relying on the stored execution
        # request context, which carries no authorizer claims for trigger-launched executions.
        # A cross-call on behalf of an end user carries that user's MFA state so MFA-gated roles
        # are not activated for a non-MFA session.
        cross_call = {"userName": change_user_id or SYSTEM_USER_ID}
        if mfa_enabled is not None:
            cross_call["mfaEnabled"] = bool(mfa_enabled)
        lambda_payload = {
            "requestContext": request_context,
            "pathParameters": {
                "uploadId": upload_id
            },
            "body": json.dumps(body),
            "lambdaCrossCall": cross_call,
        }
        # Synthetic internal route -- must match API_UPLOAD_COMPLETE_EXTERNAL in
        # common/apiRoutes.py, which the uploadFile dispatcher matches against.
        lambda_payload["requestContext"]["http"]["path"] = API_UPLOAD_COMPLETE_EXTERNAL.path.replace(
            "{uploadId}", upload_id
        )
        lambda_payload["requestContext"]["http"]["method"] = "POST"
        
        # Invoke the Lambda function
        response = _lambda_file_ingestion(lambda_payload)
        
        # Process the response
        if response and 'Payload' in response:
            stream = response['Payload']
            if stream:
                json_response = json.loads(stream.read().decode("utf-8"))
                logger.info("fileIngestion response:")
                logger.info(json_response)
                _raise_if_refused_at_start(response, json_response, "file ingestion")

                if "statusCode" in json_response and json_response["statusCode"] == 200:
                    if "body" in json_response:
                        return json.loads(json_response["body"])
                    else:
                        logger.error("No body in fileIngestion response")
                        return None
                else:
                    logger.error(f"Error in fileIngestion response: {json_response}")
                    return None
            else:
                logger.error("No payload stream in fileIngestion response")
                return None
        else:
            logger.error("Invalid response from fileIngestion Lambda")
            return None
    except ResourceNameUnavailableError:
        # Nothing was written: the caller releases its claims and ends the attempt (retried).
        raise
    except Exception as e:
        logger.exception(f"Error processing external upload: {e}")
        return None


def filter_metadata_files(objects_list):
    """Filter S3 objects to only include files ending with .metadata.json
    
    Excludes directory markers (keys ending with /) and includes files in subdirectories.
    """
    filtered = []
    for obj in objects_list:
        key = obj['Key']
        # Exclude directory markers (keys ending with /)
        if key.endswith('/'):
            continue
        # Include files ending with .metadata.json
        if key.endswith('.metadata.json'):
            filtered.append(obj)
    return filtered


def filter_attribute_files(objects_list):
    """Filter S3 objects to only include files ending with .attribute.json
    
    Excludes directory markers (keys ending with /) and includes files in subdirectories.
    """
    filtered = []
    for obj in objects_list:
        key = obj['Key']
        # Exclude directory markers (keys ending with /)
        if key.endswith('/'):
            continue
        # Include files ending with .attribute.json
        if key.endswith('.attribute.json'):
            filtered.append(obj)
    return filtered


def extract_file_path_from_metadata_filename(s3_key, metadata_path_key,
                                             file_base_execution_path_extension="/"):
    """
    Extract the target file path from metadata/attribute filename.
    Example: 'prefix/folder1/folder2/boopy.glb.metadata.json' -> 'folder1/folder2/boopy.glb'

    The output base-execution path extension is applied to the result, so the derived path is where
    the file output actually landed in the asset. Defaults to '/' (no extra segment).

    The path is read as a file output's is (_output_file_path): 'prefix//boopy.glb.metadata.json' names
    '//boopy.glb', the file whose key has an empty segment right after the asset's location, not
    '/boopy.glb' (#2126).
    """
    try:
        # Remove the metadata_path_key prefix
        if s3_key.startswith(metadata_path_key):
            relative_path = s3_key[len(metadata_path_key):]
        else:
            relative_path = s3_key

        # Remove '.metadata.json' or '.attribute.json' suffix
        if relative_path.endswith('.metadata.json'):
            relative_path = relative_path[:-len('.metadata.json')]
        elif relative_path.endswith('.attribute.json'):
            relative_path = relative_path[:-len('.attribute.json')]

        return _output_file_path(relative_path, file_base_execution_path_extension)
    except Exception as e:
        logger.exception(f"Error parsing file path from metadata filename: {e}")
        return None


def _metadata_value_text(value):
    """Render a metadata/attribute value as the string the output-metadata row stores,
    trimmed to the single-field byte budget."""
    if not isinstance(value, str):
        try:
            value = json.dumps(value)
        except (TypeError, ValueError):
            value = str(value)
    text, _truncated = er.truncate_text(value)
    return text


def _applied_metadata_entries(metadata_items):
    """Extract the {metadataKey, metadataValue} pairs a metadata/attribute file applies, skipping
    entries with no key (nothing to record against)."""
    entries = []
    for item in metadata_items:
        if not isinstance(item, dict):
            continue
        key = item.get('metadataKey') or item.get('attributeKey') or ""
        if not key:
            continue
        value = item.get('metadataValue', item.get('attributeValue', ""))
        entries.append({"metadataKey": key, "metadataValue": _metadata_value_text(value)})
    return entries


class MetadataWriteBackRejection:
    """What process_metadata_file returns in place of the applied entries when the metadata service
    refused the write. Carries the service's message (bounded; "" when the response carried none) so
    the recorded failure can say what was refused, for example a value that does not match its
    declared type."""
    __slots__ = ("message",)

    def __init__(self, message):
        self.message = message


def _bounded_field_text(value, max_chars):
    """One parsed JSON value as text for executionError: a string as given and any other value as its
    JSON text, stripped, cut to at most ``max_chars`` characters, and made encodable as UTF-8. "" for
    None.

    The cut counts characters, not bytes, so it never splits a multi-byte character. The UTF-8 pass
    replaces a lone surrogate -- which a JSON ``\\ud83d`` escape decodes to and which no UTF-8 encoder
    accepts -- with ``?``; without it the summary would fail to encode where it is truncated and
    where the main row is written."""
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            value = str(value)
    return value.strip()[:max_chars].encode("utf-8", errors="replace").decode("utf-8")


def _service_error_message(json_response):
    """The message a non-200 metadata-service response carries -- ``message`` or ``error`` in its JSON
    body, whichever the service returned -- bounded to METADATA_WRITE_BACK_MESSAGE_MAX_CHARS characters.
    "" when the response has no body, the body is not a JSON object, or it carries neither key."""
    body = json_response.get('body') if isinstance(json_response, dict) else None
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return ""
    if not isinstance(body, dict):
        return ""
    message = body.get('message') or body.get('error') or ""
    return _bounded_field_text(message, METADATA_WRITE_BACK_MESSAGE_MAX_CHARS)


def _metadata_write_back_failure(result):
    """The failure summary recorded for a process_metadata_file result that applied nothing: the
    generic constant, followed by the metadata service's message when the service returned one."""
    if isinstance(result, MetadataWriteBackRejection) and result.message:
        return f"{METADATA_WRITE_BACK_FAILURE.rstrip('.')}: {result.message}"
    return METADATA_WRITE_BACK_FAILURE


def process_metadata_file(bucket_name, s3_key, metadata_path_key, database_id, asset_id, file_path, metadata_type, request_context, workflow_execution_id=None):
    """Process metadata or attribute file from pipeline output.

    Returns the {metadataKey, metadataValue} entries the file applied (empty when the file carried
    no keys) so the caller can record them as output provenance; a MetadataWriteBackRejection carrying
    the service's message when the metadata service refused the write; or None when the file could not
    be read/parsed or the cross-call itself failed.

    `workflow_execution_id` travels on the cross-call as `lambdaCrossCall.workflowExecutionId`, so
    the metadata service records the write on the asset row as the execution's
    (`lastChangeSource: workflowExecution`) and the compliance trigger does not re-evaluate the asset
    on a pipeline rule's own metadata output."""
    try:
        logger.info(f"Processing {metadata_type} file: {s3_key}")
        
        # Read JSON file from S3
        objectResponse = s3c.get_object(Bucket=bucket_name, Key=s3_key)
        objectData = objectResponse['Body'].read().decode("utf-8")
        
        try:
            data = json.loads(objectData)
            logger.info(f"{metadata_type.capitalize()} file content loaded")
            
            # Validate and auto-correct type field
            file_type = data.get('type', metadata_type)
            if file_type != metadata_type:
                logger.warning(f"Type mismatch in {s3_key}: expected '{metadata_type}', got '{file_type}'. Auto-correcting.")
                data['type'] = metadata_type
            
            # Extract updateType (defaults to 'update')
            update_type = data.get('updateType', 'update')
            if update_type not in ['update', 'replace_all']:
                logger.warning(f"Invalid updateType '{update_type}' in {s3_key}. Defaulting to 'update'.")
                update_type = 'update'
            
            # Validate metadata array exists
            if 'metadata' not in data or not isinstance(data['metadata'], list):
                logger.error(f"Invalid metadata structure in {s3_key}: missing or invalid 'metadata' array")
                return None

            # Build request body for metadata service
            request_body = {
                'metadata': data['metadata'],
                'updateType': update_type
            }
            
            # Add filePath and type for file metadata/attributes. The path is the file's path in the
            # asset, sent with a leading '/' so the metadata service reads it as a path and never as one
            # of the asset's keys (a file in a subfolder named like the location keeps its own records)
            if file_path:
                request_body['filePath'] = er.normalize_file_key(file_path)
                request_body['type'] = metadata_type
            
            # Build Lambda event for metadata service PUT endpoint. The synthetic route is built
            # from the master ApiRoute constants metadataService dispatches on, so a template
            # rename cannot silently stop matching.
            route = API_FILE_METADATA if file_path else API_ASSET_METADATA
            path = route.path.replace("{databaseId}", database_id).replace("{assetId}", asset_id)

            event = {
                'requestContext': {
                    'http': {
                        'path': path,
                        'method': 'PUT'
                    },
                    #'authorizer': request_context['authorizer']
                },
                'pathParameters': {
                    'databaseId': database_id,
                    'assetId': asset_id
                },
                'body': json.dumps(request_body),
                'lambdaCrossCall': {
                    'userName': SYSTEM_USER_ID,
                    **({'workflowExecutionId': workflow_execution_id}
                       if workflow_execution_id else {}),
                }
            }
            
            # Invoke metadata service
            logger.info(f"Invoking metadata service with updateType={update_type}")
            response = _lambda_metadata_service(event)
            
            # Process response
            if response and 'Payload' in response:
                stream = response['Payload']
                json_response = json.loads(stream.read().decode("utf-8"))
                _raise_if_refused_at_start(response, json_response, "metadata service")

                if json_response.get('statusCode') == 200:
                    body = json.loads(json_response['body'])
                    logger.info(f"Successfully processed {metadata_type} with updateType={update_type}: {body.get('message')}")
                    return _applied_metadata_entries(data['metadata'])
                else:
                    logger.error(f"Error processing {metadata_type}: {json_response}")
                    return MetadataWriteBackRejection(_service_error_message(json_response))

        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in {s3_key}: {e}")
    except ResourceNameUnavailableError:
        # The metadata service could not start and wrote nothing: the step's attempt ends (retried).
        raise
    except Exception as e:
        logger.exception(f"Error processing {metadata_type} file {s3_key}: {e}")
    return None


def _record_applied_metadata(collected, target_file_path, source_key, entries, metadata_type):
    """Append one output-metadata descriptor per applied key onto `collected`, capped at
    MAX_RECORDED_OUTPUT_METADATA_ROWS for the whole execution. target_file_path is '/' for
    asset-level metadata and the asset-relative path (leading slash) for file-level; metadata_type
    ('metadata' or 'attribute') keeps a key written to one file as both kinds in two rows."""
    for entry in entries:
        if len(collected) >= MAX_RECORDED_OUTPUT_METADATA_ROWS:
            logger.warning(
                f"Reached the {MAX_RECORDED_OUTPUT_METADATA_ROWS}-row output-metadata recording "
                f"cap; remaining keys from {source_key} are not recorded")
            return
        collected.append({
            "targetFilePath": target_file_path,
            "metadataKey": entry["metadataKey"],
            "metadataValue": entry["metadataValue"],
            "metadataType": metadata_type,
            "sourceMetadataFileRelativePath": source_key,
        })


def _collect_output_descriptors(objects_found, file_type, prefix, bucket_name,
                                file_base_execution_path_extension="/"):
    """Build OutputFiles descriptors from an S3 listing relative to `prefix`, carrying each object's
    contentType and S3 versionId from the HEAD verify_get_path_objects already performed, so a large
    output block costs one HEAD per object rather than one per consumer. A listing that was not
    annotated falls back to a best-effort per-object head_object (empty on failure).

    The recorded relativeFilePath reflects where the output lands in the asset, so the output
    base-execution path extension (inserted before the final filename) is applied here too, keeping
    the recorded provenance aligned with the actual write location (and with the asset file
    version-history join). Defaults to '/' (no extra segment)."""
    descriptors = []
    for obj in objects_found.get('Contents', []):
        key = obj['Key']
        if key.endswith('/'):
            continue
        relative = key[len(prefix):] if key.startswith(prefix) else key
        if file_type == "file":
            # Recorded at the path the file is written to, an empty segment included (#2126)
            relative = _output_file_path(relative, file_base_execution_path_extension)
        else:
            relative = ope.apply_output_path_extension(
                relative, file_base_execution_path_extension)
        content_type = obj.get('ContentType', '') or ''
        version_id = obj.get('VersionId', '') or ''
        if 'VersionId' not in obj:
            try:
                head = s3c.head_object(Bucket=bucket_name, Key=key)
                content_type = head.get('ContentType', '') or ''
                version_id = head.get('VersionId', '') or ''
            except Exception as e:
                logger.info(f"Could not read S3 version for {key} (non-critical): {e}")
        descriptors.append({
            "fileType": file_type,
            "relativeFilePath": relative,
            # s3Key/s3VersionId are the LISTED object's locator, so the bucket recorded with them
            # is the bucket they were listed in (the run I/O bucket), which may differ from the
            # output asset's bucket.
            "s3Bucket": bucket_name,
            "s3Key": key,
            "fileSize": obj.get('Size', 0),
            "contentType": content_type,
            "s3VersionId": version_id,
        })
    return descriptors


def _read_result_content(bucket_name, result_key, listed_size=None):
    """Read one pipeline result file as the text its results row stores.

    Never reads more than RESULT_CONTENT_READ_BYTES: an object the listing reports as larger than the
    row's text budget is fetched with a ranged GET, since everything past the budget is discarded by
    build_output_result_record anyway. A ranged read can split a multi-byte character at its final
    byte, so that one partial character is dropped; anything else that does not decode is the file
    rather than the range, so a file that is not text fails the read at any size."""
    if listed_size is not None and listed_size <= er.MAX_TEXT_FIELD_BYTES:
        return s3c.get_object(Bucket=bucket_name, Key=result_key)['Body'].read().decode("utf-8")
    body = s3c.get_object(
        Bucket=bucket_name, Key=result_key,
        Range=f"bytes=0-{RESULT_CONTENT_READ_BYTES - 1}")['Body'].read()
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as e:
        # A UTF-8 sequence is at most 4 bytes, so only the last character can be cut by the range
        # boundary; an error starting earlier than that is the object's own content.
        if e.start < len(body) - 3:
            raise
        return body[:e.start].decode("utf-8")


def _collect_result_outputs(bucket_name, results_path_key, objects_found):
    """Read the structured result files under the execution's results folder into output-result
    descriptors. Returns (descriptors, failures).

    Bounded three ways so a results folder holding large or numerous artefacts cannot exhaust the
    end-state lambda: each file is read only up to the row's stored text budget, at most
    MAX_RECORDED_OUTPUT_RESULT_ROWS rows are collected, and collection stops once
    MAX_RECORDED_OUTPUT_RESULT_CONTENT_BYTES of content has been read. Shared by the normal and the
    results-only terminal paths so both are bounded identically."""
    descriptors = []
    failures = []
    content_bytes = 0
    capped = False
    for obj in objects_found.get('Contents', []):
        result_key = obj['Key']
        if result_key.endswith('/'):
            continue
        if (len(descriptors) >= MAX_RECORDED_OUTPUT_RESULT_ROWS
                or content_bytes >= MAX_RECORDED_OUTPUT_RESULT_CONTENT_BYTES):
            capped = True
            break
        try:
            content = _read_result_content(bucket_name, result_key, obj.get('Size'))
        except Exception as e:
            logger.exception(f"Error reading result file {result_key}: {e}")
            # The status object's own reader records why it could not be used, so a failed read of
            # it here adds no second summary.
            if result_key != results_path_key + EXECUTION_STATUS_RESULTS_FILENAME:
                failures.append("Reading a pipeline results file failed.")
            continue
        content_bytes += len(content.encode("utf-8"))
        # Path relative to the results folder, asset-relative with a leading slash.
        relative_file_path = "/" + result_key[len(results_path_key):].lstrip("/")
        descriptors.append({
            "relativeFilePath": relative_file_path,
            "resultsContent": content,
            "s3Key": result_key,
        })
    if capped:
        logger.warning(
            f"Reached the output-results recording cap "
            f"({MAX_RECORDED_OUTPUT_RESULT_ROWS} rows / "
            f"{MAX_RECORDED_OUTPUT_RESULT_CONTENT_BYTES} content bytes) under {results_path_key}; "
            f"the remaining result files are not recorded")
    return descriptors, failures


def _is_non_negative_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_execution_outputs_manifest(body):
    """The v1 execution outputs manifest in ``body`` (bytes), checked; fields outside v1 are ignored.
    Raises ValueError naming the first violation (never a value of the manifest)."""
    try:
        text = body.decode("utf-8")
        manifest = json.loads(text[1:] if text.startswith("\ufeff") else text)
    except (UnicodeDecodeError, ValueError):
        raise ValueError("the manifest is not UTF-8 JSON")
    if not isinstance(manifest, dict):
        raise ValueError("the manifest is not an object")
    version = manifest.get("schemaVersion")
    if isinstance(version, bool) or version != 1:
        raise ValueError("schemaVersion is not 1")
    entries = manifest.get("directWrites")
    if not isinstance(entries, list):
        raise ValueError("directWrites is not a list")
    parsed = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"directWrites[{index}] is not an object")
        for field in ("relativeFileKey", "versionId"):
            if not isinstance(entry.get(field), str) or not entry.get(field):
                raise ValueError(f"directWrites[{index}].{field} is not a non-empty string")
        row = {"relativeFileKey": entry["relativeFileKey"], "versionId": entry["versionId"]}
        if "unchangedCopy" in entry:
            if not isinstance(entry["unchangedCopy"], bool):
                raise ValueError(f"directWrites[{index}].unchangedCopy is not a boolean")
            row["unchangedCopy"] = entry["unchangedCopy"]
        if "bytes" in entry:
            if not _is_non_negative_int(entry["bytes"]):
                raise ValueError(f"directWrites[{index}].bytes is not a non-negative integer")
            row["bytes"] = entry["bytes"]
        parsed.append(row)
    result = {"schemaVersion": 1, "directWrites": parsed}
    if "directWritesOmitted" in manifest:
        if not _is_non_negative_int(manifest["directWritesOmitted"]):
            raise ValueError("directWritesOmitted is not a non-negative integer")
        result["directWritesOmitted"] = manifest["directWritesOmitted"]
    return result


def _read_execution_outputs_manifest(bucket, results_path_key, objects_found):
    """``(manifest, None)`` for the run's execution outputs manifest, ``(None, None)`` when the results
    listing carries none. A file of that name that cannot be used as the list (over
    EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES, not valid JSON in the v1 schema, or not readable) is an ordinary
    results file, as before the name was reserved: ``(None, None)`` and one log line, never a failed run. One
    ranged GET; the content is never logged."""
    if not results_path_key:
        return None, None
    key = results_path_key + EXECUTION_OUTPUTS_RESULTS_FILENAME
    if not any(obj.get('Key') == key for obj in objects_found.get('Contents', [])):
        return None, None
    try:
        body = s3c.get_object(
            Bucket=bucket, Key=key, Range=f"bytes=0-{EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES}")['Body'].read()
        if len(body) > EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES:
            raise ValueError(f"the manifest is over {EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES} bytes")
        return _parse_execution_outputs_manifest(body), None
    except ValueError as e:
        logger.warning(f"The execution outputs file under the results prefix is not a manifest, so it is kept as "
                       f"an ordinary results file: {e}")
    except Exception as e:
        logger.warning(f"The execution outputs file under the results prefix could not be read as a manifest, "
                       f"so it is kept as an ordinary results file: {exception_log_summary(e)}")
    return None, None


def _direct_write_drop_reason(raw_key, relative, location, key, bucket_names):
    """Why a manifest entry names no file of the output asset (a DIRECT_WRITE_DROP_* value), or None.
    The nested-location rule is applied by the caller."""
    if "://" in raw_key or raw_key.startswith("s3:"):
        return DIRECT_WRITE_DROP_NOT_A_PATH
    segments = relative[1:].split("/")
    if relative == "/" or relative.endswith("/") or ".." in segments:
        return DIRECT_WRITE_DROP_NOT_A_FILE
    if "//" in relative:
        return DIRECT_WRITE_DROP_EMPTY_SEGMENT
    if segments[0] in bucket_names:
        return DIRECT_WRITE_DROP_BUCKET_NAME
    if not is_folder_location(location):
        return DIRECT_WRITE_DROP_SINGLE_FILE_ASSET
    if not key or not contains(location, key):
        return DIRECT_WRITE_DROP_OUTSIDE_LOCATION
    return None


def _direct_write_descriptors(manifest, asset, registration, asset_bucket, bucket_names):
    """Output-file descriptors for the manifest's direct writes into the output asset, in manifest order,
    and the number of entries dropped because they name no file of the asset. Drops are logged per reason
    with their counts, never a path. The nested asset locations are read once, and only for a manifest
    with entries."""
    entries = (manifest or {}).get("directWrites") or []
    if not entries:
        return [], 0
    location = stored_location(asset, registration)
    nested = None
    rows = []
    dropped = {}
    for entry in entries:
        raw_key = entry["relativeFileKey"]
        relative = er.normalize_file_key(raw_key)
        key = object_key_for_path(location, relative) if is_folder_location(location) else None
        reason = _direct_write_drop_reason(raw_key, relative, location, key, bucket_names)
        if reason is None:
            if nested is None:
                nested = nested_locations_of_asset(dynamodb.Table(asset_Database), buckets_table, asset,
                                                   asset_bucket)
            if not nested.keep(key):
                reason = DIRECT_WRITE_DROP_NESTED_LOCATION
        if reason is not None:
            dropped[reason] = dropped.get(reason, 0) + 1
            continue
        row = {
            "fileType": (er.OUTPUT_FILE_TYPE_DIRECT_WRITE_COPY if entry.get("unchangedCopy")
                         else er.OUTPUT_FILE_TYPE_DIRECT_WRITE),
            "relativeFilePath": er.output_file_record_path(relative),
            "s3Bucket": asset_bucket,
            "s3Key": key,
            "s3VersionId": entry["versionId"],
            "assetFileVersionId": entry["versionId"],
        }
        if "bytes" in entry:
            row["fileSize"] = entry["bytes"]
        rows.append(row)
    for reason, count in sorted(dropped.items()):
        logger.warning(f"Dropped {count} direct-write manifest entries ({reason})")
    return rows, sum(dropped.values())


def _read_status_object(bucket_name, status_key):
    """Fetch the reserved status object as text with a ranged GET that never reads more than one byte
    past EXECUTION_STATUS_FILE_MAX_BYTES, whatever the object has grown to since it was listed. Raises
    when the object is over the bound or is not UTF-8."""
    body = s3c.get_object(
        Bucket=bucket_name, Key=status_key,
        Range=f"bytes=0-{EXECUTION_STATUS_FILE_MAX_BYTES}")['Body'].read()
    if len(body) > EXECUTION_STATUS_FILE_MAX_BYTES:
        raise ValueError(f"the object is over {EXECUTION_STATUS_FILE_MAX_BYTES} bytes")
    return body.decode("utf-8")


def _reported_execution_failure(bucket_name, results_path_key, objects_found, result_descriptors):
    """The failure a pipeline reported through the reserved results object
    (EXECUTION_STATUS_RESULTS_FILENAME directly under the results prefix), as the text executionError
    records: ``"<error>: <cause>"``, the error alone when the cause is empty, or ``""`` when the listing
    carries no such object or it reports SUCCEEDED.

    The object is looked up in the listing already taken for the results rows, and its text is taken
    from the results row the collector already read (the status object is one of them), so the report
    costs no S3 read of its own. It is fetched only when the listing carries it but the collector did
    not read it -- the recording cap or a failed read -- and then with a bounded ranged GET. An object
    over EXECUTION_STATUS_FILE_MAX_BYTES is not read at all.

    A status object that exists but cannot be used is itself reported as a failure, because the
    pipeline signalled an outcome the step cannot read and recording SUCCEEDED over it would hide that
    signal: EXECUTION_STATUS_FILE_UNREADABLE when it is empty, malformed, not UTF-8 or over the bound,
    and EXECUTION_STATUS_FILE_INVALID when it parses to anything but an object whose ``status`` is one
    of EXECUTION_STATUS_VALUES. A leading UTF-8 byte order mark is accepted. ``error`` and ``cause``
    are bounded to EXECUTION_STATUS_ERROR_MAX_CHARS / EXECUTION_STATUS_CAUSE_MAX_CHARS characters; a
    non-string value is recorded as its JSON text."""
    if not results_path_key:
        return ""
    status_key = results_path_key + EXECUTION_STATUS_RESULTS_FILENAME
    listed = next((obj for obj in objects_found.get('Contents', []) if obj.get('Key') == status_key), None)
    if listed is None:
        return ""
    listed_size = listed.get('Size')
    if listed_size is not None and listed_size > EXECUTION_STATUS_FILE_MAX_BYTES:
        logger.error(f"The pipeline execution status object {status_key} is {listed_size} bytes, over "
                     f"the {EXECUTION_STATUS_FILE_MAX_BYTES}-byte limit; it is not read")
        return EXECUTION_STATUS_FILE_UNREADABLE
    try:
        collected = [d for d in result_descriptors if d.get('s3Key') == status_key]
        if collected:
            body = collected[0]['resultsContent']
        else:
            body = _read_status_object(bucket_name, status_key)
        if len(body.encode("utf-8")) > EXECUTION_STATUS_FILE_MAX_BYTES:
            raise ValueError(f"the object is over {EXECUTION_STATUS_FILE_MAX_BYTES} bytes")
        status = json.loads(body[1:] if body.startswith("\ufeff") else body)
    except Exception as e:
        logger.exception(f"Error reading the pipeline execution status object {status_key}: {e}")
        return EXECUTION_STATUS_FILE_UNREADABLE
    if not isinstance(status, dict) or status.get('status') not in EXECUTION_STATUS_VALUES:
        logger.error(f"The pipeline execution status object {status_key} is not a JSON object whose "
                     f"status is one of {', '.join(EXECUTION_STATUS_VALUES)}")
        return EXECUTION_STATUS_FILE_INVALID
    if status['status'] != EXECUTION_STATUS_FAILED:
        return ""
    error = (_bounded_field_text(status.get('error'), EXECUTION_STATUS_ERROR_MAX_CHARS)
             or EXECUTION_STATUS_DEFAULT_ERROR)
    cause = _bounded_field_text(status.get('cause'), EXECUTION_STATUS_CAUSE_MAX_CHARS)
    logger.error(f"The pipeline reported a failed execution through {status_key}: {error}")
    return f"{error}: {cause}" if cause else error


def _log_group_name_from_arn(log_group_arn):
    """Extract the CloudWatch log group NAME from its ARN.
    ARN shape: arn:partition:logs:region:acct:log-group:NAME(:*). Returns '' if unparseable.
    (Log group names cannot contain ':' so trimming a trailing ':*' is safe.)"""
    if not log_group_arn:
        return ""
    parts = log_group_arn.split(":log-group:")
    if len(parts) < 2:
        return ""
    name = parts[1]
    if name.endswith(":*"):
        name = name[:-2]
    return name


# Bounds on the completion-time log read: FilterLogEvents calls, and seconds spent following
# nextToken. Well inside the 15-minute function timeout.
EXECUTION_LOG_CAPTURE_MAX_PAGES = 50
EXECUTION_LOG_CAPTURE_BUDGET_SECONDS = 60
# Seconds the log refresh after the completion write may spend waiting for CloudWatch Logs to
# ingest the run's events, also well inside the function timeout.
EXECUTION_LOG_SETTLE_BUDGET_SECONDS = 30


# The log refresh is skipped when less than its budget plus this margin remains: the record is already
# written, and being killed during an optional refresh would fail the attempt (#1271 D4).
EXECUTION_LOG_REFRESH_MARGIN_SECONDS = 10


def _refresh_execution_log(workflow_execution_id, workflow_database_id, workflow_id,
                           execution_start_date, stored_log, context=None):
    """After the completion write, re-read the run's log until two full reads agree on its events
    (common.workflows.executionLogCapture), and store that read when it differs from the one the
    completion write stored. Runs after the status is recorded, so the wait never delays the run
    showing as finished. Best-effort: logs and returns on failure."""
    log_group_name = _log_group_name_from_arn(workflow_execution_log_group_arn)
    if not log_group_name or not workflow_execution_id:
        return
    budget = EXECUTION_LOG_SETTLE_BUDGET_SECONDS
    if context is not None:
        remaining = _remaining_seconds(context)
        if remaining < EXECUTION_LOG_SETTLE_BUDGET_SECONDS + EXECUTION_LOG_REFRESH_MARGIN_SECONDS:
            logger.info(f"Skipping the execution log refresh: {remaining:.0f}s left in this attempt")
            return
    try:
        text, _stream = elc.capture_settled_execution_log(
            logs_client, log_group_name, workflow_execution_id,
            start_time_ms=elc.log_capture_start_ms(execution_start_date),
            max_pages=EXECUTION_LOG_CAPTURE_MAX_PAGES,
            deadline=time.monotonic() + budget,
            sleep=_settle_sleep,
        )
        if text and text != (stored_log or ""):
            eo.refresh_main_row_log(dynamodb, workflow_execution_database_v2, workflow_execution_id,
                                    workflow_database_id, workflow_id, text)
    except Exception as e:
        logger.info(f"Could not refresh the stored execution log (non-critical): {e}")


def _settle_sleep(seconds):
    time.sleep(seconds)


def _execution_start_date(workflow_execution_id, workflow_database_id, workflow_id):
    """The main row's executionStartDate, which anchors the log read; "" when it cannot be read."""
    try:
        item = dynamodb.Table(workflow_execution_database_v2).get_item(
            Key={"workflowExecutionId": workflow_execution_id,
                 "workflowDatabaseId:workflowId": er.workflow_composite_key(
                     workflow_database_id, workflow_id)},
            ProjectionExpression="executionStartDate",
        ).get("Item") or {}
        return item.get("executionStartDate", "") or ""
    except Exception as e:
        logger.info(f"Could not read the execution start date (non-critical): {e}")
        return ""


def _fetch_execution_logs(log_group_arn, execution_id, execution_start_date=""):
    """Best-effort capture of ONE workflow execution's CloudWatch log for its execution record.

    All workflow state machines log to one shared group, so the read is scoped to this execution by
    its id, anchored on its start date, and follows nextToken past empty pages
    (common.workflows.executionLogCapture). The text keeps the newest events within the stored bound
    and is redacted. Returns (text, stream_name); ('', '') on any failure or when logging is not
    configured (logs are non-critical)."""
    log_group_name = _log_group_name_from_arn(log_group_arn)
    if not log_group_name or not execution_id:
        return "", ""
    try:
        return elc.capture_execution_log(
            logs_client, log_group_name, execution_id,
            start_time_ms=elc.log_capture_start_ms(execution_start_date),
            max_pages=EXECUTION_LOG_CAPTURE_MAX_PAGES,
            deadline=time.monotonic() + EXECUTION_LOG_CAPTURE_BUDGET_SECONDS,
        )
    except Exception as e:
        logger.info(f"Could not fetch CloudWatch logs (non-critical): {e}")
        return "", ""


def record_execution_outputs(dynamo, workflow_execution_id, end_state_pipeline_execution_id,
                             workflow_database_id, workflow_id, bucket_name,
                             output_files, output_metadata, output_results, result_log, execution_log,
                             log_group_arn, log_stream_name, execution_status, execution_error="",
                             direct_writes_omitted=0):
    """Write end-state pipeline output/metadata/log rows and set completion status
    on the end-state PipelineExecutions row and the V2 main execution row.

    The end-state lambda runs on normal workflow completion, so it captures the full
    execution log (`execution_log`) onto the main row's executionLog field for every
    completed run (success or failure), not just failures.

    bucket_name is the fallback bucket for output-file rows; a descriptor carrying its own
    's3Bucket' (the bucket its s3Key/s3VersionId were listed in) wins, so the stored
    (bucket, key, versionId) triple always resolves.

    execution_error carries the write-back failure summary for a non-success status; it is
    written to the main row's executionError field so the UI/CLI surface why the run did not
    fully succeed.

    The output/metadata/result rows are written in batches, so recording time scales with the number
    of BATCHES rather than with the row count, and output-file rows are capped at
    MAX_RECORDED_OUTPUT_FILE_ROWS. A run whose output is large enough to be truncated says so on its
    log row rather than presenting a partial set as complete. ``direct_writes_omitted`` (the count the
    pipeline's execution outputs manifest says it did not list) marks the record partial the same way.

    The run's concurrency locks are released after the recording, and also when a recording step
    raises: this is the run's last step, so its locks must not outlive it because a row write failed.
    The error still propagates to the caller. The completion event is published after that release,
    so a consumer that relaunches on it (the compliance callback's waiting pipeline rules) finds the
    locks free rather than refused again by the run it was told had ended.

    No-op when no execution context is present (non-workflow/direct invocations).

    Returns False when the main row already held a status this write may not replace (the abort or
    error path ended the run, or an overlapping attempt of this step already recorded it), else True.
    """
    if not workflow_execution_id or not end_state_pipeline_execution_id:
        logger.info("No workflow execution context; skipping execution-output recording")
        return True

    announcement = None
    try:
        announcement = _write_execution_outputs(
            dynamo, workflow_execution_id, end_state_pipeline_execution_id, workflow_database_id,
            workflow_id, bucket_name, output_files, output_metadata, output_results, result_log,
            execution_log, log_group_arn, log_stream_name, execution_status, execution_error,
            direct_writes_omitted=direct_writes_omitted)
    finally:
        # The run is terminal, so a launch under a locking restriction may now take the same assets,
        # files or file versions. A no-op under `none`; best-effort by contract (an unreleased row
        # expires through the table's TTL).
        el.release_locks_for_execution(
            dynamo, locks_table_name=workflow_execution_locks_table,
            workflow_table_name=workflow_table_name, inputs_table_name=workflow_execution_inputs_table,
            workflow_execution_id=workflow_execution_id, workflow_database_id=workflow_database_id,
            workflow_id=workflow_id)

    # The terminal status is stored and the locks are free, so announce it. Only the writer that won
    # the terminal guard announces, so a run finished by the error handler is announced once, by that
    # handler, and of overlapping attempts of this step only the one whose write landed announces
    # (#1271).
    if announcement:
        emit_workflow_execution_completed(**announcement)
    return announcement is not None


def _write_execution_outputs(dynamo, workflow_execution_id, end_state_pipeline_execution_id,
                             workflow_database_id, workflow_id, bucket_name,
                             output_files, output_metadata, output_results, result_log, execution_log,
                             log_group_arn, log_stream_name, execution_status, execution_error,
                             direct_writes_omitted=0):
    """The row writes of record_execution_outputs, in order; see that function. Returns the
    completion announcement's arguments when this call's terminal write landed, None when another
    writer had already finished the run."""
    stop_date = er.iso_now()
    rows_truncated = direct_writes_omitted > 0

    # Output files (file + preview)
    if output_files:
        recorded_files = output_files[:MAX_RECORDED_OUTPUT_FILE_ROWS]
        if len(output_files) > len(recorded_files):
            rows_truncated = True
            logger.warning(
                f"Reached the {MAX_RECORDED_OUTPUT_FILE_ROWS}-row output-file recording cap; "
                f"{len(output_files) - len(recorded_files)} rows are not recorded")
        of_table = dynamo.Table(pipeline_execution_output_files_table)
        # overwrite_by_pkeys keeps the last write for a repeated key, matching what the per-item
        # put_item did; without it a duplicate key inside one batch is rejected by DynamoDB and the
        # whole recording is lost.
        with of_table.batch_writer(
                overwrite_by_pkeys=["pipelineExecutionId", "fileType:relativeFilePath"]) as batch:
            for f in recorded_files:
                batch.put_item(Item=er.build_output_file_record(
                    pipeline_execution_id=end_state_pipeline_execution_id,
                    file_type=f.get("fileType", "file"),
                    relative_file_path=f.get("relativeFilePath", ""),
                    s3_bucket=f.get("s3Bucket") or bucket_name, s3_key=f.get("s3Key", ""),
                    file_size=f.get("fileSize"), content_type=f.get("contentType", ""),
                    s3_version_id=f.get("s3VersionId", ""),
                    ingestion_status=f.get("ingestionStatus", ""),
                    asset_file_version_id=f.get("assetFileVersionId", ""),
                ))

    # Output metadata
    if output_metadata:
        om_table = dynamo.Table(pipeline_execution_output_metadata_table)
        with om_table.batch_writer(
                overwrite_by_pkeys=["pipelineExecutionId", "targetFilePath:metadataKey"]) as batch:
            for m in output_metadata:
                batch.put_item(Item=er.build_output_metadata_record(
                    pipeline_execution_id=end_state_pipeline_execution_id,
                    target_file_path=m.get("targetFilePath", "/"),
                    metadata_key=m.get("metadataKey", ""), metadata_value=m.get("metadataValue", ""),
                    source_metadata_file_relative_path=m.get("sourceMetadataFileRelativePath", ""),
                    metadata_type=m.get("metadataType") or er.OUTPUT_METADATA_TYPE_METADATA,
                ))

    # Output results (structured pipeline result files)
    if output_results:
        or_table = dynamo.Table(pipeline_execution_output_results_table)
        with or_table.batch_writer(
                overwrite_by_pkeys=["pipelineExecutionId", "relativeFilePath"]) as batch:
            for r in output_results:
                batch.put_item(Item=er.build_output_result_record(
                    pipeline_execution_id=end_state_pipeline_execution_id,
                    relative_file_path=r.get("relativeFilePath", ""),
                    results_content=r.get("resultsContent", ""),
                    s3_key=r.get("s3Key", ""),
                ))

    # Derive and record the execution's output types on its configuration row (UPDATE; the row is
    # created at launch). Best-effort and isolated so a config-row write failure never fails the run:
    # a missing write leaves the launch-time [] in place, which every reader treats as "no output
    # types". Both the normal and results-only terminal paths route through here, so results-only
    # (output_files=output_metadata=[], output_results=collected) correctly writes ["Result"]/[].
    try:
        output_types = er.derive_output_types(
            bool(output_files), bool(output_metadata), bool(output_results))
        er.update_execution_output_types(
            dynamo, workflow_execution_configuration_table, workflow_execution_id, output_types)
    except Exception as e:
        logger.exception(f"Error recording execution output types (non-critical): {e}")

    # Logs summary row (per-pipeline logs table)
    logs_table = dynamo.Table(pipeline_execution_logs_table)
    logs_table.put_item(Item=er.build_log_record(
        pipeline_execution_id=end_state_pipeline_execution_id, log_type="summary",
        result_log=f"{result_log} {OUTPUT_ROWS_TRUNCATED_NOTE}" if rows_truncated else result_log,
        error_log=execution_log,
        log_group_arn=log_group_arn, log_stream_name=log_stream_name,
    ))

    # Completion status on the end-state pipeline-execution row, conditioned on the row not being
    # terminal already so an in-flight task cannot regress a row the abort/error path finished.
    eo.set_pipeline_status(dynamo, pipeline_executions_table, end_state_pipeline_execution_id,
                           workflow_execution_id, execution_status, stop_date=stop_date, end_state=True)

    # Completion status + full execution log on the main V2 row, under the same terminal guard. The
    # log is captured on every completed run (success or failure) for later debugging by limited
    # roles.
    main_table = dynamo.Table(workflow_execution_database_v2)
    expression = "SET executionStopDate = :s, executionStatus = :st, executionLog = :lg"
    values = {":s": stop_date, ":st": execution_status, ":lg": execution_log or ""}
    if execution_error:
        expression += ", executionError = :er"
        values[":er"] = execution_error
    # Attempts of this step can overlap (#1271 D2): a SUCCEEDED replaces a FAILED an earlier-finishing
    # attempt of this step wrote, never one the error handler or the abort path wrote.
    set_extra, remove_extra, condition = eo.end_state_status_write(values, execution_status)
    expression += set_extra
    # One REMOVE clause: a run that waited on its large outputs leaves the ingestion phase as it ends
    # (a no-op for one that never entered it), and a SUCCEEDED clears an earlier attempt's FAILED mark.
    removed = list(eo.INGESTION_PHASE_ATTRIBUTES)
    if remove_extra and not execution_error:
        removed += [a.strip() for a in remove_extra.replace("REMOVE", "").split(",")]
    expression += " REMOVE " + ", ".join(removed)
    try:
        response = main_table.update_item(
            Key={"workflowExecutionId": workflow_execution_id,
                 "workflowDatabaseId:workflowId": er.workflow_composite_key(workflow_database_id, workflow_id)},
            UpdateExpression=expression,
            ConditionExpression=condition,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
    except Exception as e:
        if not eo.is_conditional_check_failure(e):
            raise
        logger.info("Main execution row already holds a terminal status; completion write skipped")
        return None

    # The terminal status is now stored; record_execution_outputs announces it once the locks are
    # released. Of overlapping attempts of this step only the one whose write landed gets here (#1271).
    attributes = (response or {}).get("Attributes") or {}
    return {"workflow_execution_id": workflow_execution_id,
            "workflow_database_id": workflow_database_id, "workflow_id": workflow_id,
            "execution_status": execution_status,
            "started_at": attributes.get("executionStartDate", ""), "completed_at": stop_date,
            "execution_group_id": attributes.get("executionGroupId", "")}


def _terminal_status(output_failures):
    """Map the failure list to the (executionStatus, executionError) recorded for the run. Any failed
    ingestion or output listing means the execution did not deliver its outputs, and a failure the
    pipeline reported through the reserved results object means it did not finish its work, so either
    is recorded FAILED with a deduplicated summary rather than SUCCEEDED. The summary is bounded to
    MAX_EXECUTION_ERROR_BYTES, keeping the failures listed first (a reported failure heads it)."""
    if not output_failures:
        return "SUCCEEDED", ""
    unique = list(dict.fromkeys(output_failures))
    summary, _truncated = er.truncate_text(" ".join(unique), limit=MAX_EXECUTION_ERROR_BYTES)
    return "FAILED", summary


def _validation_failure(event, message):
    """Answer an input/lookup validation failure in the form the invoker acts on. RAISES for a
    workflow-execution invocation.

    An event carrying a workflowExecutionId arrives from the ProcessOutput state of a workflow state
    machine, which invokes this lambda as a plain task and does not inspect the returned payload: a
    returned error records the run SUCCEEDED with no outputs ingested and the execution rows left
    non-terminal. Such a failure is raised so the state's Catch routes to the error-handler state,
    which stamps executionStatus FAILED with the error. A direct invocation carries no execution
    context and no Catch to route to, so it keeps the 400 payload."""
    logger.error(message)
    if event.get('workflowExecutionId'):
        raise VAMSGeneralErrorResponse(message)
    return validation_error(body={"message": message})


_OUTPUT_PATH_KEYS = ('filesPathKey', 'metadataPathKey', 'previewPathKey', 'resultsPathKey')


def _resolve_output_path_keys(event):
    """Join the run bucket's VAMS-owned area onto the four output path keys, in place.

    The state machine supplies them relative to that area — anchored at 'pipelines/' — which is the
    shape ASSET_PATH_PIPELINE validates, so this runs AFTER validation. Joining first would fail every
    prefixed run's validation outright and ingest no outputs at all, which is why the two steps are
    ordered rather than combined. Absent or empty keys are left alone: an unset path key must not
    become the prefix itself.

    Called exactly once per invocation on each of the two terminal paths (results-only and the asset
    write-back), so no key is joined twice.
    """
    base_prefix = er.normalize_base_prefix(
        event.get('workflowExecutionS3InputOutputBasePrefix', ''))
    if not base_prefix:
        return
    for key_name in _OUTPUT_PATH_KEYS:
        if event.get(key_name):
            event[key_name] = er.run_bucket_key(base_prefix, event[key_name])


def _process_results_only(event, context=None):
    """End-state processing for a results-only execution (outputLocationType 'none'): no output asset,
    no file/metadata ingestion. Reads the pipeline's results text from the run I/O bucket and records
    only results + logs + completion status against the execution transaction. Used by pipelines that
    return a textual response (e.g. LLM-style) rather than asset files."""
    logger.info("Results-only execution (outputLocationType 'none'); recording results + logs, no asset ingestion")
    # This path runs before the path-key validation below, so it resolves its own key.
    _resolve_output_path_keys(event)
    source_bucket = event.get('workflowExecutionS3InputOutputBucket', '')

    collected_output_results = []
    output_failures = []
    results_path_key = event.get('resultsPathKey', '')
    if results_path_key and source_bucket:
        objects_found = {}
        try:
            objects_found = verify_get_path_objects(source_bucket, results_path_key)
        except Exception as e:
            logger.exception(f"Error listing result objects: {e}")
            output_failures.append("Listing the pipeline results output failed.")
        collected_output_results, read_failures = _collect_result_outputs(
            source_bucket, results_path_key, objects_found)
        output_failures.extend(read_failures)
        # Taken from the results rows just collected, so the status object is recorded like any other
        # result and read once; the reported failure heads the recorded summary.
        reported = _reported_execution_failure(
            source_bucket, results_path_key, objects_found, collected_output_results)
        if reported:
            output_failures.insert(0, reported)

    try:
        log_group_arn = workflow_execution_log_group_arn
        workflow_execution_id = event.get('workflowExecutionId', '')
        end_state_pipeline_execution_id = event.get('endStatePipelineExecutionId', '')
        execution_start_date = _execution_start_date(
            workflow_execution_id, event.get('workflowDatabaseId', ''), event.get('workflowId', ''))
        execution_log, stream_name = _fetch_execution_logs(
            log_group_arn, workflow_execution_id, execution_start_date=execution_start_date)
        status, error_summary = _terminal_status(output_failures)
        record_execution_outputs(
            dynamo=dynamodb,
            workflow_execution_id=workflow_execution_id,
            end_state_pipeline_execution_id=end_state_pipeline_execution_id,
            workflow_database_id=event.get('workflowDatabaseId', ''),
            workflow_id=event.get('workflowId', ''),
            bucket_name="",
            output_files=[], output_metadata=[],
            output_results=collected_output_results,
            result_log="Workflow Execution Output Processing Complete (results-only)",
            execution_log=execution_log,
            log_group_arn=log_group_arn, log_stream_name=stream_name,
            execution_status=status, execution_error=error_summary,
        )
        if workflow_execution_id and end_state_pipeline_execution_id:
            _refresh_execution_log(
                workflow_execution_id, event.get('workflowDatabaseId', ''), event.get('workflowId', ''),
                execution_start_date, execution_log, context=context)
    except Exception as e:
        logger.exception(f"Error recording results-only execution outputs (non-critical): {e}")

    return success(body={"message": "Workflow Execution Output Processing Complete (results-only)"})


def _normalized_relative(path):
    # shortcut: matches copy-job outcomes and pending copies by the path with every leading '/' dropped,
    # the form uploadFile.start_output_copy_job keys a job by. When one run stages both '//x' and '/x' and
    # at least one of them is over the copy threshold, the other file follows that copy: its file-level
    # metadata waits for the copy, and when the copy fails its row and metadata are dropped and the
    # failure is named 'x' (#2126). Key jobs and this match by er.output_file_record_path (uploadFile
    # then keeps the '/') when that case has to work.
    return (path or "").lstrip("/")


def _targets_pending_file(file_path, pending_jobs):
    """True when a file-level metadata/attribute file targets a file still being copied."""
    if not pending_jobs:
        return False
    target = _normalized_relative(file_path)
    return any(_normalized_relative(rel) == target for rel in pending_jobs)


def _ingest_response(pending, batch_id=""):
    """The ingest-mode response. outputIngestionPending tells the state machine (a definition that
    waits) to wait for the batch; a definition that does not wait ignores it."""
    response = success(body={"message": "Workflow Execution Output Processing Complete"})
    response["outputIngestionPending"] = bool(pending)
    if batch_id:
        response["batchId"] = batch_id
    return response


def _record_and_finish(event, bucket_name, collected_output_files, collected_output_metadata,
                       collected_output_results, output_failures, context=None, audit_event=None,
                       result_log_notes=(), direct_writes_omitted=0):
    """Record the end-state pipeline outputs and the run's completion status, then refresh its stored
    log. Shared by the ingest mode (no large outputs pending) and the finalize mode. Non-critical to
    the asset write-back: a recording error is logged.

    With the entrypoint's ``audit_event`` the run's ingest and its end are recorded (audit contract:
    the entrypoint's own event object). A run whose large outputs were handed to copy jobs records
    them here once, from the finalize mode. The end is recorded only when this call's status write
    took effect: an overlapping attempt whose write was refused (another attempt, the abort or the
    error path recorded the end) records its ingest, not a second end (#1271)."""
    execution_start_date = ""
    end_recorded = True
    try:
        # The workflow SFN log group is the same for every workflow; read it from
        # env (not the ASL event) so this works even for workflows not redeployed
        # with a newer ASL. Scope the log read to THIS execution within the group.
        log_group_arn = workflow_execution_log_group_arn
        workflow_execution_id = event.get('workflowExecutionId', '')
        end_state_pipeline_execution_id = event.get('endStatePipelineExecutionId', '')
        # Full execution log for this run, captured on completion regardless of
        # success/failure (stored on the main row's executionLog field).
        execution_start_date = _execution_start_date(
            workflow_execution_id, event.get('workflowDatabaseId', ''),
            event.get('workflowId', ''))
        execution_log, stream_name = _fetch_execution_logs(
            log_group_arn, workflow_execution_id, execution_start_date=execution_start_date)
        # Attribute to the end-state pipeline only the output files new or version-changed
        # vs the prior pipelines' baseline; preview rows have no baseline, kept as-is.
        prior_ids = [pid for pid in (event.get('priorPipelineExecutionIds') or [])
                     if pid and pid != end_state_pipeline_execution_id]
        baseline = eo.recorded_output_versions(
            dynamodb, pipeline_execution_output_files_table, prior_ids)
        file_descriptors = [f for f in collected_output_files if f.get("fileType") == "file"]
        preview_descriptors = [f for f in collected_output_files if f.get("fileType") != "file"]
        attributed_files = [
            f for f in file_descriptors
            if baseline.get(f.get("s3Key", "")) is None
            or baseline.get(f.get("s3Key", "")) != f.get("s3VersionId", "")
        ]
        status, error_summary = _terminal_status(output_failures)
        end_recorded = record_execution_outputs(
            dynamo=dynamodb,
            workflow_execution_id=workflow_execution_id,
            end_state_pipeline_execution_id=end_state_pipeline_execution_id,
            workflow_database_id=event.get('workflowDatabaseId', ''),
            workflow_id=event.get('workflowId', ''),
            bucket_name=bucket_name,
            output_files=attributed_files + preview_descriptors,
            output_metadata=collected_output_metadata,
            output_results=collected_output_results,
            result_log=" ".join(["Workflow Execution Output Processing Complete", *result_log_notes]),
            execution_log=execution_log,
            log_group_arn=log_group_arn, log_stream_name=stream_name,
            execution_status=status, execution_error=error_summary,
            direct_writes_omitted=direct_writes_omitted,
        )
        if workflow_execution_id and end_state_pipeline_execution_id:
            _refresh_execution_log(
                workflow_execution_id, event.get('workflowDatabaseId', ''),
                event.get('workflowId', ''), execution_start_date, execution_log, context=context)
    except Exception as e:
        # Output recording is non-critical to the upload pipeline; log and continue.
        logger.exception(f"Error recording execution outputs (non-critical): {e}")
    if audit_event is not None:
        final_status, _ = _terminal_status(output_failures)
        log_action(audit_event, "workflowOutputIngest",
                   outcome="success" if not output_failures else "failed",
                   reason="internal" if output_failures else None, on_behalf_of=_initiator(event),
                   **_execution_ids(event), file_count=len(collected_output_files),
                   item_count=len(collected_output_metadata) + len(collected_output_results))
        if end_recorded:
            _log_execution_end(audit_event, event, final_status, execution_start_date)


# Event fields the finalize step needs back (recording, deferred metadata, the run's identity).
_STATE_EVENT_FIELDS = (
    'workflowExecutionId', 'workflowDatabaseId', 'workflowId', 'endStatePipelineExecutionId',
    'priorPipelineExecutionIds', 'databaseId', 'assetId', 'metadataPathKey',
    # The user the run ran for: its ingest and end records name them (onBehalfOf).
    'executingUserName',
)


def _main_row_key(event):
    return {"workflowExecutionId": event.get('workflowExecutionId', ''),
            "workflowDatabaseId:workflowId": er.workflow_composite_key(
                event.get('workflowDatabaseId', ''), event.get('workflowId', ''))}


def _mark_ingesting(event, files_total, bytes_total, files_done=0, bytes_done=0):
    """Put the main row in the INGESTING_OUTPUTS phase (still RUNNING). Returns False when the row is
    already terminal: the run was aborted or failed while this step ran. A retried output step passes
    the copies an earlier attempt already finished as done."""
    values = {":p": loc.EXECUTION_PHASE_INGESTING_OUTPUTS, ":d": er.iso_now(),
              ":oi": {"filesTotal": int(files_total), "filesDone": int(files_done),
                      "bytesTotal": int(bytes_total), "bytesDone": int(bytes_done)}}
    condition = eo.not_terminal_condition(values)
    try:
        dynamodb.Table(workflow_execution_database_v2).update_item(
            Key=_main_row_key(event),
            UpdateExpression=("SET executionPhase = :p, outputIngestionStartedDate = :d, "
                              "outputIngestion = :oi"),
            ConditionExpression=condition,
            ExpressionAttributeValues=values,
        )
        return True
    except Exception as e:
        if not eo.is_conditional_check_failure(e):
            raise
        return False


def _read_ingestion_state(bucket, key):
    """The ingestion state an earlier attempt of this step saved, or {} when there is none."""
    try:
        return json.loads(s3c.get_object(Bucket=bucket, Key=key)['Body'].read().decode("utf-8")) or {}
    except Exception as e:
        logger.info(f"No earlier output ingestion state at {key} ({e.__class__.__name__})")
        return {}


def _merge_earlier_attempts(execution_id, source_bucket, state_key, pending_jobs,
                            collected_output_files, pending_bytes):
    """Fold the copy jobs an earlier attempt of this step started into this attempt's view.

    A retried output step (a timeout or Lambda fault) does not list a file whose copy already
    finished: the copy deletes its staged source. Each such job is added back (with the descriptor
    the earlier attempt saved, when it saved one), so the batch waits for every job and finalize
    records every file. Returns (pending_jobs, collected_output_files, pending_bytes, files_done,
    bytes_done), the last two counting the merged jobs that already finished."""
    pending_jobs = dict(pending_jobs or {})
    collected_output_files = list(collected_output_files or [])
    recorded = _engine(loc.OUTPUT_STEP_RECORDED_JOBS, workflowExecutionId=execution_id).get("jobs") or {}
    if not recorded:
        return pending_jobs, collected_output_files, pending_bytes, 0, 0
    current = {_normalized_relative(rel) for rel in pending_jobs}
    described = {_normalized_relative(d.get("relativeFilePath")) for d in collected_output_files
                 if d.get("fileType") == "file"}
    prior = _read_ingestion_state(source_bucket, state_key)
    prior_descriptors = {_normalized_relative(d.get("relativeFilePath")): d
                         for d in (prior.get("collectedOutputFiles") or []) if d.get("fileType") == "file"}
    files_done = 0
    bytes_done = 0
    for job_id, row in sorted(recorded.items()):
        rel = _normalized_relative(row.get("relativeKey"))
        size = int(row.get("sourceSize") or 0)
        if row.get("counted"):
            files_done += 1
            bytes_done += size if row.get("status") == loc.STATUS_SUCCEEDED else 0
        if rel in current:
            continue
        pending_jobs[row.get("relativeKey") or rel] = job_id
        current.add(rel)
        pending_bytes += size
        if rel not in described and rel in prior_descriptors:
            collected_output_files.append(prior_descriptors[rel])
            described.add(rel)
        logger.info(f"Execution {execution_id}: output '{rel}' was handed to copy job {job_id} by an "
                    f"earlier attempt of the output step")
    return pending_jobs, collected_output_files, pending_bytes, files_done, bytes_done


def _earlier_attempt_started_copies(event):
    """True when this is a retried attempt of the output step (outputStepAttempt > 0, ASL v2) and an
    earlier attempt recorded copy jobs for the run. The first attempt does not query."""
    try:
        attempt = int(event.get('outputStepAttempt') or 0)
    except (TypeError, ValueError):
        attempt = 0
    if attempt <= 0 or not event.get('awaitOutputIngestion'):
        return False
    execution_id = event.get('workflowExecutionId', '')
    return bool(execution_id and _engine(loc.OUTPUT_STEP_RECORDED_JOBS,
                                         workflowExecutionId=execution_id).get("jobs"))


def _job_asset_version(row):
    """{"assetFileVersionId": ...} for a copy job that landed its object (destVersionId), else {} (#1929)."""
    version_id = row.get("destVersionId")
    return {"assetFileVersionId": version_id} if isinstance(version_id, str) and version_id else {}


def _descriptor_from_job(row):
    """An output file descriptor for a copied file no attempt's listing described (its staged
    source was deleted before the attempt that recorded the batch listed the outputs)."""
    return {
        "fileType": "file",
        # Relative to the files folder like a listed descriptor (no leading slash).
        "relativeFilePath": _normalized_relative(row.get("relativeKey")),
        "s3Bucket": row.get("sourceBucket", ""),
        "s3Key": row.get("sourceKey", ""),
        "fileSize": int(row.get("sourceSize") or 0),
        "contentType": "",
        "s3VersionId": row.get("sourceVersionId", ""),
    }


def _begin_waiting_for_ingestion(event, bucket_name, source_bucket, collected_output_files,
                                 collected_output_metadata, collected_output_results, output_failures,
                                 pending_jobs, pending_bytes, deferred_metadata, audit_event=None,
                                 result_log_notes=(), direct_writes_omitted=0):
    """Save what the finalize step needs, record the ingestion batch and put the run in the
    INGESTING_OUTPUTS phase. A waiting definition (awaitOutputIngestion) then waits on the batch;
    for one that does not wait the copy engine invokes finalize when the last copy finishes, or this
    call finalizes at once when every copy already has. The run's locks are held until finalize."""
    execution_id = event.get('workflowExecutionId', '')
    waits = bool(event.get('awaitOutputIngestion'))
    base_prefix = er.normalize_base_prefix(event.get('workflowExecutionS3InputOutputBasePrefix', ''))
    state_key = er.run_bucket_key(base_prefix, er.execution_input_prefix(execution_id) + INGESTION_STATE_FILENAME)
    pending_jobs, collected_output_files, pending_bytes, files_done, bytes_done = _merge_earlier_attempts(
        execution_id, source_bucket, state_key, pending_jobs, collected_output_files, pending_bytes)
    state = {
        "event": {field: event.get(field) for field in _STATE_EVENT_FIELDS},
        "bucketName": bucket_name,
        "sourceBucket": source_bucket,
        "collectedOutputFiles": collected_output_files,
        "collectedOutputMetadata": collected_output_metadata,
        "collectedOutputResults": collected_output_results,
        "outputFailures": output_failures,
        "pendingJobs": pending_jobs,
        "deferredMetadata": deferred_metadata,
        "resultLogNotes": list(result_log_notes),
        "directWritesOmitted": int(direct_writes_omitted),
    }
    s3c.put_object(Bucket=source_bucket, Key=state_key, ContentType="application/json",
                   Body=json.dumps(state, default=str).encode("utf-8"))

    if not _mark_ingesting(event, len(pending_jobs), pending_bytes, files_done, bytes_done):
        # Ended while this step ran (an abort or the error path): stop the copies it just started.
        logger.warning(f"Execution {execution_id} is already terminal; cancelling its output copies")
        _engine(loc.OUTPUT_STEP_CANCEL, workflowExecutionId=execution_id)
        return _ingest_response(pending=False)

    context = {
        "workflowExecutionId": execution_id,
        "workflowDatabaseId": event.get('workflowDatabaseId', ''),
        "workflowId": event.get('workflowId', ''),
        "stateBucket": source_bucket,
        "stateKey": state_key,
        "legacy": not waits,
    }
    recorded = _engine(loc.OUTPUT_STEP_RECORD_BATCH, batchId=execution_id,
                       jobIds=list(pending_jobs.values()), context=context, claim=not waits)
    logger.info(f"Execution {execution_id}: {len(pending_jobs)} output file(s) handed to copy jobs; "
                f"{'waiting' if waits else 'the copy engine finalizes the run'}")
    if not waits:
        if recorded.get("claimed"):
            # Every copy finished before the batch was recorded: finalize now.
            _finalize_ingestion({"batchId": execution_id, "workflowExecutionId": execution_id},
                                audit_event=audit_event)
        return _ingest_response(pending=False)
    return _ingest_response(pending=True, batch_id=execution_id)


def _await_ingestion(event):
    """Await mode: register the waiting state's task token on the batch, then report the batch at
    once if every copy has already finished (no later notify would). The state machine ignores the
    return value; it continues when the token is answered."""
    batch_id = event.get('batchId', '')
    token = event.get('taskToken', '')
    if not batch_id or not token:
        raise VAMSGeneralErrorResponse("Output ingestion wait requires a batch and a task token")
    # The engine stores the token and, when every copy already ended, answers it at once; otherwise
    # the last copy's notify answers it. Either way the token is answered only once every copy job of
    # the batch is counted terminal (loc.claim_notification).
    _engine(loc.OUTPUT_STEP_REGISTER_TOKEN, batchId=batch_id, taskToken=token)
    return {"registered": True}


def _finalize_ingestion(event, audit_event=None):
    """Finalize mode: read every copy job's outcome, apply the deferred file-level metadata of the
    files that landed, and record the run like the ingest mode does. A file whose copy failed is
    left out of the output rows and named in the run's error, so the run ends FAILED; the outputs
    that landed are kept."""
    batch_id = event.get('batchId') or event.get('workflowExecutionId') or ''
    answer = _engine(loc.OUTPUT_STEP_BATCH_OUTCOMES, batchId=batch_id,
                     workflowExecutionId=event.get('workflowExecutionId') or batch_id)
    batch = answer.get("batch") or {}
    if not batch:
        raise VAMSGeneralErrorResponse("No output ingestion batch is recorded for this execution")
    context = batch.get("context") or {}
    state = json.loads(s3c.get_object(Bucket=context["stateBucket"], Key=context["stateKey"])['Body']
                       .read().decode("utf-8"))
    state_event = state.get("event") or {}
    if context.get("workflowExecutionId") and context["workflowExecutionId"] != (
            event.get('workflowExecutionId') or batch_id):
        answer = _engine(loc.OUTPUT_STEP_BATCH_OUTCOMES, batchId=batch_id,
                         workflowExecutionId=context["workflowExecutionId"])
    outcomes = {_normalized_relative(rel): row for rel, row in (answer.get("outcomes") or {}).items()}
    outcomes_by_rel = answer.get("outcomes") or {}

    succeeded = {}
    failed = {}
    # Every job the batch recorded counts, not only those of the attempt that saved the state.
    expected = {_normalized_relative(rel) for rel in (state.get("pendingJobs") or {})} | set(outcomes)
    for rel in sorted(expected):
        row = outcomes.get(rel) or {}
        if row.get("status") == loc.STATUS_SUCCEEDED:
            succeeded[rel] = row
        else:
            failed[rel] = row.get("error") or loc.REASON_NOT_REPORTED

    described = {_normalized_relative(d.get("relativeFilePath"))
                 for d in (state.get("collectedOutputFiles") or []) if d.get("fileType") == "file"}
    output_files = []
    for rel in sorted(set(succeeded) - described):
        output_files.append({**_descriptor_from_job(succeeded[rel]),
                             "ingestionStatus": loc.STATUS_SUCCEEDED,
                             **_job_asset_version(succeeded[rel])})
    for descriptor in state.get("collectedOutputFiles") or []:
        rel = _normalized_relative(descriptor.get("relativeFilePath"))
        if descriptor.get("fileType") == "file" and rel in failed:
            continue
        if descriptor.get("fileType") == "file" and rel in succeeded:
            # The asset file version it created is joined from version history on read, as for
            # every other output file.
            descriptor = {**descriptor, "ingestionStatus": loc.STATUS_SUCCEEDED,
                          **_job_asset_version(succeeded[rel])}
        output_files.append(descriptor)

    output_failures = list(state.get("outputFailures") or [])
    for rel in sorted(failed):
        output_failures.append(f"Ingesting output file '{rel}' into the asset failed: {failed[rel]}")

    output_metadata = list(state.get("collectedOutputMetadata") or [])
    for deferred in state.get("deferredMetadata") or []:
        if _normalized_relative(deferred.get("filePath")) not in succeeded:
            continue
        metadata_type = deferred.get("type") or 'metadata'
        try:
            # Written as the execution's, as on the ingest path: the metadata service records the
            # write as the run's (lastChangeSource workflowExecution), so the compliance trigger does
            # not re-evaluate the asset on a pipeline rule's own output.
            applied = process_metadata_file(
                state.get("sourceBucket"), deferred["key"], state_event.get('metadataPathKey', ''),
                state_event.get('databaseId'), state_event.get('assetId'), deferred["filePath"],
                metadata_type, None,
                workflow_execution_id=state_event.get('workflowExecutionId') or batch_id)
            if applied is None or isinstance(applied, MetadataWriteBackRejection):
                output_failures.append(_metadata_write_back_failure(applied))
            else:
                _record_applied_metadata(
                    output_metadata, er.normalize_file_key(deferred["filePath"]), deferred["key"], applied,
                    er.OUTPUT_METADATA_TYPE_ATTRIBUTE if metadata_type == 'attribute'
                    else er.OUTPUT_METADATA_TYPE_METADATA)
        except ResourceNameUnavailableError:
            # Nothing recorded yet: the FinalizeOutputs state is retried and re-applies the same values.
            raise
        except Exception as e:
            logger.exception(f"Error applying deferred {metadata_type} {deferred.get('key')}: {e}")
            output_failures.append(METADATA_WRITE_BACK_FAILURE)

    # The ledger rows of the engine's copies settle on the outcome just read: `ingested` only for a
    # copy that landed (#1271 + #1123).
    _settle_engine_rows(state_event.get('workflowExecutionId') or batch_id, outcomes_by_rel)
    _record_and_finish(state_event, state.get("bucketName", ""), output_files, output_metadata,
                       state.get("collectedOutputResults") or [], output_failures,
                       context=_invocation_context, audit_event=audit_event,
                       result_log_notes=state.get("resultLogNotes") or (),
                       direct_writes_omitted=int(state.get("directWritesOmitted") or 0))
    logger.info(f"Finalized output ingestion of execution {state_event.get('workflowExecutionId')}: "
                f"{len(succeeded)} landed, {len(failed)} failed")
    return {"finalized": True, "failedFiles": len(failed)}


def _duration_ms(start_date):
    """Milliseconds from an ISO 8601 start date until now, or None when it cannot be read."""
    try:
        started = datetime.fromisoformat(str(start_date).replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - started).total_seconds() * 1000))
    except (TypeError, ValueError):
        return None


def _execution_ids(body):
    return {"database_id": body.get("databaseId") or None, "asset_id": body.get("assetId") or None,
            "workflowId": body.get("workflowId") or None, "executionId": body.get("workflowExecutionId") or None}


def _initiator(body):
    user = body.get("executingUserName")
    return user if user and user != SYSTEM_USER_ID else None


def _log_execution_end(audit_event, body, status, start_date, details=None):
    """Record the end of a workflow execution: its outcome and duration, for the user it ran for."""
    log_action(audit_event, "workflowExecutionEnd", outcome="success" if status == "SUCCEEDED" else "failed",
               reason=None if status == "SUCCEEDED" else "internal", duration_ms=_duration_ms(start_date),
               on_behalf_of=_initiator(body), **_execution_ids(body),
               details={"workflowDatabaseId": body.get("workflowDatabaseId"),
                        "pipelineExecutionId": body.get("endStatePipelineExecutionId"), **(details or {})})


@audited_handler
def lambda_handler(event, context):
    global _invocation_context
    _invocation_context = context
    logger.info(f"Event: {event_log_summary(event)}")
    audit_event = event

    try:
        if 'body' in event:
            if isinstance(event['body'], str):
                try:
                    event['body'] = json.loads(event['body'])
                except json.JSONDecodeError as e:
                    logger.exception(f"Invalid JSON in request body: {e}")
                    return validation_error(body={"message": "Invalid JSON in request body"})
        else:
            message = "No Body in API Call"
            logger.error(message)
            return validation_error(body={"message": message})
        
        #sub in body for event
        event = event["body"]

        # The wait and finalize phases of a run whose large outputs were handed to copy jobs.
        mode = event.get('mode') or MODE_INGEST
        if mode == MODE_AWAIT:
            return _await_ingestion(event)
        if mode == MODE_FINALIZE:
            return _finalize_ingestion(event, audit_event=audit_event)

        # Resolve the OUTPUT TARGET identity: outputs are written to this asset. The output
        # target is threaded explicitly as outputAssetId/outputDatabaseId (it equals the input
        # asset today, but is honored here so a divergent target works without further changes).
        # The rest of this handler keys off event['assetId']/event['databaseId'].
        event['assetId'] = event.get('outputAssetId', '')
        event['databaseId'] = event.get('outputDatabaseId', '')

        # Results-only executions (outputLocationType "none") write no asset files/metadata — only
        # results text + logs recorded against the execution transaction (e.g. an LLM-style pipeline
        # returning a textual response). Handle them before the asset-required validation below.
        if event.get('outputLocationType') == 'none' or (not event['assetId'] and not event['databaseId']):
            response = _process_results_only(event, context)
            _log_execution_end(audit_event, event, "SUCCEEDED", _execution_start_date(
                event.get('workflowExecutionId', ''), event.get('workflowDatabaseId', ''),
                event.get('workflowId', '')), details={"resultsOnly": True})
            return response

        #Input validation
        if not event['databaseId']:
            return _validation_failure(event, "No outputDatabaseId in API Call")

        if not event['assetId']:
            return _validation_failure(event, "No outputAssetId in API Call")

        if 'executingRequestContext' not in event:
            return _validation_failure(event, "No executingRequestContext in API Call")

        if 'executingUserName' not in event:
            return _validation_failure(event, "No executingUserName in API Call")


        logger.info("Validating parameters")
        # The executing identity is attributed to every output this writes, so it carries the same
        # normalized spelling as the identity the execution was started with
        event['executingUserName'] = normalize_userid(event['executingUserName'])

        #required fields
        (valid, message) = validate({
            'databaseId': {
                'value': event['databaseId'],
                'validator': 'ID'
            },
            'assetId': {
                'value': event['assetId'],
                'validator': 'ASSET_ID'
            },
            'executingUserName': {
                'value': event['executingUserName'],
                'validator': 'USERID'
            },
            'assetFilesPathPipelineKey': {
                'value': event.get("filesPathKey", ""),
                'validator': 'ASSET_PATH_PIPELINE',
                'optional': True
            },
            'assetMetadataPathPipelineKey': {
                'value': event.get('metadataPathKey',""),
                'validator': 'ASSET_PATH_PIPELINE',
                'optional': True
            },
            'assetPreviewPathPipelineKey': {
                'value': event.get('previewPathKey', ""),
                'validator': 'ASSET_PATH_PIPELINE',
                'optional': True
            }
        })
        if not valid:
            return _validation_failure(event, message)

        # The path keys are validated in the VAMS-area-relative form the state machine supplies, then
        # resolved against the run bucket's area so the listings below read where the pipelines wrote.
        _resolve_output_path_keys(event)

        requestContext = event['executingRequestContext']
        event["requestContext"] = requestContext
        claims_and_roles = request_to_claims(event)

        # Get existing asset
        asset = lookup_existing_asset(event['databaseId'], event['assetId'])
        if not asset:
            logger.error(f"Asset {event['assetId']} not found in database {event['databaseId']}")
            return _validation_failure(event, "Asset not found in database")

        #ABAC Checks for Asset
        #ABAC Implementation Deviation - Not called through API. Username passed through Pipeline Execution Call.
        asset.update({
            "object__type": "asset",
        })
        logger.info(asset)

        operation_allowed_on_asset = False
        
        # Special handling for SYSTEM_USER (pipeline executions)
        if event.get('executingUserName') == SYSTEM_USER_ID:
            logger.info("SYSTEM_USER detected - bypassing authorization for pipeline execution")
            operation_allowed_on_asset = True
        elif len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforce(asset, "PUT"):
                operation_allowed_on_asset = True
                logger.info("Authorization check passed for user")
            else:
                logger.warning("Authorization check failed for user")
        else:
            logger.warning("No tokens found in claims_and_roles")
        
        if operation_allowed_on_asset:
            # Get bucket details from asset's bucketId. bucket_name is the output asset's own bucket
            # (the write-back destination). source_bucket is where the pipelines actually STAGED the
            # output files/metadata/results/preview — the run I/O bucket threaded from the execute
            # handler (workflowExecutionS3InputOutputBucket). It defaults to the asset bucket for the
            # legacy single-bucket path where the two coincide.
            bucketDetails = get_default_bucket_details(asset['bucketId'])
            bucket_name = bucketDetails['bucketName']
            source_bucket = event.get('workflowExecutionS3InputOutputBucket') or bucket_name

            # The ingestion write-back is delegated on the executing end user's behalf, so it
            # carries that user's MFA state from the launch claims. A SYSTEM_USER execution
            # (trigger-launched) leaves it unset, keeping the system cross-call default.
            write_back_mfa_enabled = (
                None if event.get('executingUserName') == SYSTEM_USER_ID
                else bool(claims_and_roles.get("mfaEnabled", False)))

            # This state is retried on States.Timeout and transient Lambda faults, ingestion MOVES each
            # output out of the staged prefix, and a timed-out attempt can keep running beside its retry.
            # So an attempt first waits (bounded) while another live attempt holds outputs `moving`, then
            # decides from the ledger as read after that wait: outputs already `ingested` are recorded,
            # not ingested again; outputs a live attempt still holds are left to it; the rest are claimed
            # with a conditional write, and only claimed outputs are handed to ingestion.
            ledger_execution_id = event.get('workflowExecutionId', '')
            attempt_holder = _attempt_holder(context)
            attempt_start_seconds = _remaining_seconds(context)
            ingest_ledger, ingest_takeover = _await_earlier_ingestion(
                ledger_execution_id, event['assetId'], context, attempt_holder,
                start_seconds=attempt_start_seconds)
            # Outputs another live attempt still holds when this attempt's wait ended.
            held_by_other_attempt = []
            # Outputs an earlier attempt handed to the copy engine (`engine-copying` ledger rows): this
            # attempt waits on their jobs too, whatever its retry count says.
            engine_held_outputs = []
            # The staged keys this attempt listed per output type; a type whose listing failed is absent.
            staged_keys_by_type = {}

            # Accumulate output descriptors for execution-output recording.
            collected_output_files = []
            collected_output_metadata = []
            collected_output_results = []
            # Generic write-back failure summaries; a non-empty list records the run FAILED.
            output_failures = []
            # Files over the async threshold are ingested by copy jobs in one batch per execution,
            # which this run waits on. Only a workflow execution has a batch; a direct invocation
            # keeps the large-file queue path.
            ingestion_batch_id = event.get('workflowExecutionId', '') or ''
            pending_jobs = {}
            pending_bytes = 0
            # File-level metadata/attribute files whose target is a pending file, applied once it lands.
            deferred_metadata = []

            #Handle preview outputs
            if ('previewPathKey' in event):
                previewPathKey = event['previewPathKey']
                logger.info(f"Processing preview outputs from: {previewPathKey}")

                objectsFound = {}
                try:
                    objectsFound = verify_get_path_objects(source_bucket, previewPathKey)
                    logger.info(f"Found {len(objectsFound.get('Contents', []))} objects in preview path")
                    staged_keys_by_type["preview"] = {
                        x['Key'] for x in objectsFound.get('Contents', [])}
                except Exception as e:
                    logger.exception(f"Error listing preview objects: {e}")
                    output_failures.append("Listing the pipeline preview output failed.")

                if 'Contents' in objectsFound:
                    files = [x['Key'] for x in objectsFound['Contents'] if '/' != x['Key'][-1]]

                    if(len(files) > 1):
                        logger.error("Multiple files present in pipeline output preview folder. Limiting to top 1 for now.")

                    # Filter for image files. ALLOWED_PREVIEW_FILE_EXTENSIONS is lowercase, so
                    # match on a lowercased key -- extensions are case-insensitive in S3 keys.
                    image_files = [f for f in files
                                   if f.lower().endswith(ALLOWED_PREVIEW_FILE_EXTENSIONS)]

                    if image_files:
                        # Only process the first image file
                        preview_file = image_files[0]
                        preview_objects = [obj for obj in objectsFound['Contents']
                                           if obj['Key'] == preview_file]

                        # The preview lands on the asset under its basename, so the recorded
                        # descriptor covers just the ingested image at that flattened path.
                        preview_folder = preview_file.rsplit("/", 1)[0] + "/" if "/" in preview_file else ""
                        preview_descriptors = _collect_output_descriptors(
                            {'Contents': preview_objects}, "preview", preview_folder, source_bucket)

                        # A preview is never copied by the engine (previews are at most 5 MB).
                        preview_to_claim, _preview_earlier, preview_held, _preview_engine = _partition_for_ingest(
                            preview_descriptors, ingest_ledger, attempt_holder, ingest_takeover)
                        held_by_other_attempt.extend(preview_held)
                        if not preview_to_claim:
                            # Ingested by an earlier attempt (recorded from the ledger) or held by a live one.
                            logger.info("Preview output already ingested or held by another attempt")
                        else:
                            claimed = []
                            try:
                                # Create external upload record
                                upload_id = create_external_upload_record(
                                    event['assetId'],
                                    event['databaseId'],
                                    "assetPreview",
                                    previewPathKey
                                )
                                # Claimed before the move, so a retry of an attempt cut short mid-move still
                                # knows this output was handed to ingestion, and no other attempt hands it over.
                                claimed = _claim_ingest_rows(ledger_execution_id, preview_to_claim,
                                                             attempt_holder, upload_id, ingest_takeover)
                                if not claimed:
                                    held_by_other_attempt.extend(preview_to_claim)
                                    raise _NothingClaimed()
                                landed_before, claimed = _landed_takeovers(
                                    claimed, ingest_ledger, attempt_holder, asset, bucket_name,
                                    bucketDetails, ledger_execution_id)
                                if landed_before:
                                    collected_output_files.extend(_finish_landed_takeovers(
                                        landed_before, ledger_execution_id, attempt_holder, source_bucket))
                                if not claimed:
                                    raise _NothingClaimed()

                                # Stamp the staged file (in the source bucket) with its provenance. An
                                # unstamped object would be ingested carrying no asset/upload identity,
                                # so a failed stamp fails the write-back.
                                if not _stamp_output_objects(
                                        preview_objects, event['assetId'], event['databaseId'],
                                        upload_id, source_bucket):
                                    raise VAMSGeneralErrorResponse(
                                        "Stamping the staged preview object failed")

                                # Process the external upload
                                result = process_external_upload(
                                    upload_id,
                                    event['assetId'],
                                    event['databaseId'],
                                    "assetPreview",
                                    [preview_file],
                                    previewPathKey,
                                    requestContext,
                                    workflow_id=event.get('workflowId'),
                                    execution_id=event.get('workflowExecutionId'),
                                    change_user_id=event.get('executingUserName'),
                                    source_bucket=source_bucket,
                                    mfa_enabled=write_back_mfa_enabled
                                )

                                # Ingestion answers 200 when only SOME files landed, so read the
                                # per-file outcome and record rows only for what actually landed.
                                all_ingested, ingested_keys = _ingestion_outcome(result)
                                landed_previews = [
                                    d for d in preview_descriptors
                                    if result and (ingested_keys is None
                                                   or d["relativeFilePath"] in ingested_keys)]
                                collected_output_files.extend(landed_previews)
                                if result:
                                    # Staged versions go first, while the rows are still this attempt's
                                    # `moving`: a waiting attempt never lists a prefix mid-delete (D2).
                                    _remove_then_settle(
                                        ledger_execution_id, preview_descriptors, landed_previews,
                                        attempt_holder, source_bucket)
                                if all_ingested and result:
                                    logger.info("Preview upload completed successfully")
                                else:
                                    logger.error("Preview upload failed")
                                    output_failures.append("The asset preview write-back failed.")
                            except _NothingClaimed:
                                logger.info("Preview output was claimed by another attempt")
                            except ResourceNameUnavailableError:
                                # The ingestion function could not start, so the preview did not move:
                                # release this attempt's claim on it and end the attempt; the retried
                                # step claims and ingests it.
                                _release_refused_call(ledger_execution_id, claimed, {preview_file},
                                                      attempt_holder, source_bucket)
                                raise
                            except Exception as e:
                                logger.exception(f"Error processing preview upload: {e}")
                                output_failures.append("The asset preview write-back failed.")
                    elif files:
                        logger.error("No image files found in preview folder")
                        output_failures.append(
                            "The pipeline preview output contains no recognized image file.")

            #Handle asset file outputs
            if('filesPathKey' in event):
                filesPathKey = event['filesPathKey']
                logger.info(f"Processing asset file outputs from: {filesPathKey}")

                objectsFound = {}
                try:
                    objectsFound = verify_get_path_objects(source_bucket, filesPathKey)
                    logger.info(f"Found {len(objectsFound.get('Contents', []))} objects in files path")
                    staged_keys_by_type["file"] = {
                        x['Key'] for x in objectsFound.get('Contents', [])}
                except Exception as e:
                    logger.exception(f"Error listing file objects: {e}")
                    output_failures.append("Listing the pipeline file output failed.")

                assets = []
                if 'Contents' in objectsFound:
                    file_objects = [x for x in objectsFound['Contents'] if '/' != x['Key'][-1]]
                    files = [x['Key'] for x in file_objects]
                    logger.info("Files present in pipeline output asset folder:")
                    logger.info(files)

                    file_descriptors = _collect_output_descriptors(
                        objectsFound, "file", filesPathKey, source_bucket,
                        file_base_execution_path_extension=event.get('outputFileBaseExecutionPathExtension', '/'))

                    # A staged file an earlier attempt of this run already ingested (its staged source
                    # can outlive the ingest) is recorded from the ledger, one a live attempt still
                    # holds is left to it, and one an earlier attempt handed to the copy engine is the
                    # engine's (its job is folded back in by _begin_waiting_for_ingestion from the jobs
                    # table, so it is waited on and recorded once it lands); none of them is handed to
                    # ingestion by this attempt.
                    to_claim, earlier, held, engine_held = _partition_for_ingest(
                        file_descriptors, ingest_ledger, attempt_holder, ingest_takeover)
                    held_by_other_attempt.extend(held)
                    engine_held_outputs.extend(engine_held)
                    earlier_keys = {d["s3Key"] for d in earlier + held + engine_held}
                    if earlier_keys:
                        logger.info(f"{len(earlier)} staged outputs already ingested, {len(held)} held by "
                                    f"another attempt and {len(engine_held)} with the copy engine")
                    to_claim_keys = {d["s3Key"] for d in to_claim}
                    file_objects = [x for x in file_objects if x['Key'] in to_claim_keys]
                    descriptor_by_key = {d["s3Key"]: d for d in to_claim}

                    if file_objects:
                        extension = event.get('outputFileBaseExecutionPathExtension', '/')
                        # Staged keys of the files that landed or were handed to a copy job, and
                        # the relative keys of those that were not written.
                        landed_keys = set()
                        not_landed_keys = set()
                        refusal_reasons = {}
                        write_back_failed = False
                        chunks = _completion_chunks(file_objects)
                        if len(chunks) > 1:
                            logger.info(f"Writing back {len(file_objects)} output files in "
                                        f"{len(chunks)} completion calls")
                        # The completion accepts at most MAX_FILES_PER_COMPLETION_CALL files, so a
                        # larger output block is written back in several calls. Each call has its
                        # own upload record (a completion settles its record), and its outputs are
                        # claimed in the ledger under that record, so a later attempt's takeover
                        # waits on the right upload. Every large file joins the run's one ingestion
                        # batch: its copy job id is derived from the batch and the file, so a
                        # retried step hands a file to the same job.
                        for chunk_index, chunk in enumerate(chunks):
                            result = None
                            chunk_keys = {}
                            claimed = []
                            stamped_objects = []
                            try:
                                # Create external upload record
                                upload_id = create_external_upload_record(
                                    event['assetId'],
                                    event['databaseId'],
                                    "assetFile",
                                    filesPathKey
                                )
                                # Claimed before the move, so a retry of an attempt cut short mid-move
                                # still knows these outputs were handed to ingestion, and no two
                                # attempts hand the same output over. An output another attempt
                                # claimed first is left to it.
                                chunk_descriptors = [descriptor_by_key[o['Key']] for o in chunk]
                                claimed = _claim_ingest_rows(ledger_execution_id, chunk_descriptors,
                                                             attempt_holder, upload_id, ingest_takeover)
                                claimed_keys = {d["s3Key"] for d in claimed}
                                held_by_other_attempt.extend(
                                    d for d in chunk_descriptors if d["s3Key"] not in claimed_keys)
                                # A taken-over output whose write already landed is recorded, not
                                # re-ingested.
                                landed_before, claimed = _landed_takeovers(
                                    claimed, ingest_ledger, attempt_holder, asset, bucket_name,
                                    bucketDetails, ledger_execution_id)
                                if landed_before:
                                    collected_output_files.extend(_finish_landed_takeovers(
                                        landed_before, ledger_execution_id, attempt_holder, source_bucket))
                                claimed_keys = {d["s3Key"] for d in claimed}
                                chunk = [o for o in chunk if o['Key'] in claimed_keys]
                                if not chunk:
                                    continue
                                chunk_keys = {
                                    o['Key']: _completion_relative_key(o['Key'], "assetFile", filesPathKey, extension)
                                    for o in chunk}

                                # Stamp each staged file (in the source bucket) with its provenance.
                                # An unstamped object would be ingested carrying no asset/upload
                                # identity, so a failed stamp fails the write-back of its call. A
                                # file over the async threshold of a waiting run is not stamped: its
                                # copy job sets the same provenance once, on the final object, so a
                                # full extra copy of it is skipped (the final copy replaces the
                                # stamped metadata in any case).
                                stamped_objects = (
                                    [o for o in chunk if not loc.is_large(o.get('Size'))]
                                    if ingestion_batch_id else chunk)
                                if not _stamp_output_objects(
                                        stamped_objects, event['assetId'], event['databaseId'],
                                        upload_id, source_bucket):
                                    raise VAMSGeneralErrorResponse(
                                        "Stamping the staged output objects failed")

                                # Process the external upload
                                result = process_external_upload(
                                    upload_id,
                                    event['assetId'],
                                    event['databaseId'],
                                    "assetFile",
                                    list(chunk_keys),
                                    filesPathKey,
                                    requestContext,
                                    workflow_id=event.get('workflowId'),
                                    execution_id=event.get('workflowExecutionId'),
                                    change_user_id=event.get('executingUserName'),
                                    file_base_execution_path_extension=extension,
                                    source_bucket=source_bucket,
                                    mfa_enabled=write_back_mfa_enabled,
                                    ingestion_batch_id=ingestion_batch_id,
                                    workflow_database_id=event.get('workflowDatabaseId', ''),
                                )
                            except ResourceNameUnavailableError:
                                # The ingestion function could not start, so nothing of this call
                                # moved or was handed to a copy job: release this attempt's claims on
                                # it and end the attempt. The retried step records from the ledger what
                                # earlier calls of this attempt settled (`ingested`, `engine-copying`)
                                # and claims and ingests the rest.
                                _release_refused_call(ledger_execution_id, claimed,
                                                      {o['Key'] for o in stamped_objects},
                                                      attempt_holder, source_bucket)
                                raise
                            except Exception as e:
                                logger.exception(f"Error processing asset file upload "
                                                 f"(call {chunk_index + 1} of {len(chunks)}): {e}")
                                result = None
                                if not chunk_keys:
                                    # Failed before the call: nothing of this chunk was handed over.
                                    chunk_keys = {
                                        o['Key']: _completion_relative_key(
                                            o['Key'], "assetFile", filesPathKey, extension)
                                        for o in chunk}

                            # Files handed to copy jobs have not landed yet: their rows are kept
                            # only if their copy succeeds (finalize). The batch waits on, and its
                            # progress counts, only the files a job was started for.
                            chunk_pending = _pending_ingestion_jobs(result)
                            pending_jobs.update(chunk_pending)
                            pending_bytes += sum(
                                int(o.get('Size') or 0) for o in chunk
                                if chunk_keys[o['Key']] in chunk_pending)

                            # Ingestion answers 200 when only SOME files landed, so read the
                            # per-file outcome and record rows only for what actually landed.
                            all_ingested, ingested_keys = _ingestion_outcome(result)
                            refusal_reasons.update(_refused_write_back_reasons(result))
                            if not result:
                                landed = set()
                            elif ingested_keys is None:
                                landed = set(chunk_keys)
                            else:
                                landed = {k for k, rel in chunk_keys.items() if rel in ingested_keys}
                            landed_keys |= landed
                            # The ledger, per output of the call (#1271 + #1123): a file handed to
                            # a copy job is `engine-copying` with its job id (not landed: no staged
                            # version is deleted, the job pinned it and deletes it once it lands, and
                            # FinalizeOutputs settles the row); a file the call moved is settled
                            # (staged version removed, then `ingested`); the rest are released.
                            handed = {k: chunk_pending[rel] for k, rel in chunk_keys.items()
                                      if rel in chunk_pending}
                            claimed_here = [descriptor_by_key[k] for k in chunk_keys if k not in handed]
                            if handed:
                                _mark_engine_copying(ledger_execution_id,
                                                     [descriptor_by_key[k] for k in handed],
                                                     list(handed.values()), attempt_holder)
                            moved = [descriptor_by_key[k] for k in chunk_keys
                                     if k in landed and k not in handed]
                            # The asset version each moved file landed as, recorded on its output
                            # row and ledger row (the staged s3VersionId stays the staging copy's).
                            asset_versions = _landed_asset_versions(result)
                            for k, rel in chunk_keys.items():
                                if rel in asset_versions and k in landed and k not in handed:
                                    descriptor_by_key[k]["assetFileVersionId"] = asset_versions[rel]
                            # Staged versions go first, while the rows are still this attempt's
                            # `moving`: a waiting attempt never lists a prefix mid-delete (D2). The
                            # engine rows are no longer `moving`, so the drop leaves them alone.
                            _remove_then_settle(ledger_execution_id, claimed_here, moved,
                                                attempt_holder, source_bucket)
                            if all_ingested and result:
                                logger.info(f"Asset file upload completed successfully "
                                            f"(call {chunk_index + 1} of {len(chunks)})")
                            else:
                                logger.error(f"Asset file upload failed (call {chunk_index + 1} of "
                                             f"{len(chunks)})")
                                write_back_failed = True
                                not_landed_keys |= {rel for k, rel in chunk_keys.items() if k not in landed}

                        # Rows only for the files that landed (or were handed to a copy job),
                        # matched on the staged key each descriptor and each call share.
                        collected_output_files.extend(
                            d for d in to_claim if d["s3Key"] in landed_keys)
                        if write_back_failed:
                            output_failures.append(FILE_WRITE_BACK_FAILURE)
                            output_failures.extend(_named_write_back_failures(not_landed_keys,
                                                                              refusal_reasons))
                    elif not earlier_keys:
                        logger.warning("No files found in asset output folder")

            # Outputs another live attempt holds are its to ingest and record; this attempt neither
            # ingests them again nor records the run without them. A short wait lets that attempt settle
            # them; if it does not in time, the retriable path is taken rather than a second ingestion.
            if held_by_other_attempt:
                ingest_ledger = _await_held_outputs(
                    ledger_execution_id, held_by_other_attempt, context, attempt_holder,
                    start_seconds=attempt_start_seconds)

            #Handle metadata outputs (needs to happen after S3 file processing)
            if('metadataPathKey' in event):
                metadataPathKey = event['metadataPathKey']
                logger.info(f"Processing metadata outputs from: {metadataPathKey}")

                objectsFound = {}
                try:
                    objectsFound = verify_get_path_objects(source_bucket, metadataPathKey)
                    logger.info(f"Found {len(objectsFound.get('Contents', []))} objects in metadata path")
                except Exception as e:
                    logger.exception(f"Error listing metadata objects: {e}")
                    output_failures.append("Listing the pipeline metadata output failed.")

                if 'Contents' in objectsFound:
                    # Log all objects found for debugging
                    all_keys = [obj['Key'] for obj in objectsFound['Contents']]
                    logger.info(f"All objects in metadata path: {all_keys}")
                    
                    # Filter to metadata and attribute JSON files
                    metadata_files = filter_metadata_files(objectsFound['Contents'])
                    attribute_files = filter_attribute_files(objectsFound['Contents'])
                    
                    logger.info(f"Found {len(metadata_files)} metadata files and {len(attribute_files)} attribute files")
                    
                    # Log filtered files for debugging
                    if metadata_files:
                        metadata_keys = [obj['Key'] for obj in metadata_files]
                        logger.info(f"Metadata files: {metadata_keys}")
                    if attribute_files:
                        attribute_keys = [obj['Key'] for obj in attribute_files]
                        logger.info(f"Attribute files: {attribute_keys}")
                    
                    # Check for asset-level metadata (asset.metadata.json)
                    asset_metadata_file = None
                    file_metadata_files = []
                    
                    for file_obj in metadata_files:
                        filename = os.path.basename(file_obj['Key'])
                        if filename == 'asset.metadata.json':
                            asset_metadata_file = file_obj
                            logger.info(f"Found asset-level metadata file: {file_obj['Key']}")
                        else:
                            file_metadata_files.append(file_obj)
                            logger.info(f"Found file-level metadata: {file_obj['Key']}")
                    
                    # Process asset-level metadata (asset.metadata.json). Asset-level rows are
                    # recorded against the '/' target path.
                    if asset_metadata_file:
                        try:
                            applied = process_metadata_file(
                                source_bucket,
                                asset_metadata_file['Key'],
                                metadataPathKey,
                                event['databaseId'],
                                event['assetId'],
                                None,  # No file path for asset-level metadata
                                'metadata',
                                requestContext,
                                workflow_execution_id=event.get('workflowExecutionId')
                            )
                            if applied is None or isinstance(applied, MetadataWriteBackRejection):
                                output_failures.append(_metadata_write_back_failure(applied))
                            else:
                                _record_applied_metadata(
                                    collected_output_metadata, "/", asset_metadata_file['Key'], applied,
                                    er.OUTPUT_METADATA_TYPE_METADATA)
                        except ResourceNameUnavailableError:
                            raise
                        except Exception as e:
                            logger.exception(f"Error processing asset metadata: {e}")
                            output_failures.append(METADATA_WRITE_BACK_FAILURE)

                    # File-level metadata/attributes target the file's placement in the asset, which
                    # includes the output base-execution path extension the file write applied.
                    output_extension = event.get('outputFileBaseExecutionPathExtension', '/')

                    # Process each file-level metadata
                    for file_obj in file_metadata_files:
                        try:
                            # Extract the file path from the metadata filename
                            file_path = extract_file_path_from_metadata_filename(
                                file_obj['Key'],
                                metadataPathKey,
                                file_base_execution_path_extension=output_extension
                            )

                            if file_path and _targets_pending_file(file_path, pending_jobs):
                                # The file is still being copied into the asset: its metadata is
                                # applied once it has landed (finalize), not to a file not there yet.
                                deferred_metadata.append({"key": file_obj['Key'], "filePath": file_path,
                                                          "type": 'metadata'})
                            elif file_path:
                                logger.info(f"Processing metadata for file: {file_path}")
                                applied = process_metadata_file(
                                    source_bucket,
                                    file_obj['Key'],
                                    metadataPathKey,
                                    event['databaseId'],
                                    event['assetId'],
                                    file_path,
                                    'metadata',
                                    requestContext,
                                    workflow_execution_id=event.get('workflowExecutionId')
                                )
                                if applied is None or isinstance(applied, MetadataWriteBackRejection):
                                    output_failures.append(_metadata_write_back_failure(applied))
                                else:
                                    _record_applied_metadata(
                                        collected_output_metadata, er.normalize_file_key(file_path),
                                        file_obj['Key'], applied, er.OUTPUT_METADATA_TYPE_METADATA)
                            else:
                                logger.error(f"Could not extract file path from: {file_obj['Key']}")
                                output_failures.append(METADATA_WRITE_BACK_FAILURE)
                        except ResourceNameUnavailableError:
                            raise
                        except Exception as e:
                            logger.exception(f"Error processing file metadata {file_obj['Key']}: {e}")
                            output_failures.append(METADATA_WRITE_BACK_FAILURE)

                    # Process each file-level attribute
                    for file_obj in attribute_files:
                        try:
                            # Extract the file path from the attribute filename
                            file_path = extract_file_path_from_metadata_filename(
                                file_obj['Key'],
                                metadataPathKey,
                                file_base_execution_path_extension=output_extension
                            )

                            if file_path and _targets_pending_file(file_path, pending_jobs):
                                deferred_metadata.append({"key": file_obj['Key'], "filePath": file_path,
                                                          "type": 'attribute'})
                            elif file_path:
                                logger.info(f"Processing attributes for file: {file_path}")
                                applied = process_metadata_file(
                                    source_bucket,
                                    file_obj['Key'],
                                    metadataPathKey,
                                    event['databaseId'],
                                    event['assetId'],
                                    file_path,
                                    'attribute',
                                    requestContext,
                                    workflow_execution_id=event.get('workflowExecutionId')
                                )
                                if applied is None or isinstance(applied, MetadataWriteBackRejection):
                                    output_failures.append(_metadata_write_back_failure(applied))
                                else:
                                    _record_applied_metadata(
                                        collected_output_metadata, er.normalize_file_key(file_path),
                                        file_obj['Key'], applied, er.OUTPUT_METADATA_TYPE_ATTRIBUTE)
                            else:
                                logger.error(f"Could not extract file path from: {file_obj['Key']}")
                                output_failures.append(METADATA_WRITE_BACK_FAILURE)
                        except ResourceNameUnavailableError:
                            raise
                        except Exception as e:
                            logger.exception(f"Error processing file attribute {file_obj['Key']}: {e}")
                            output_failures.append(METADATA_WRITE_BACK_FAILURE)

            # Handle structured result outputs (read content into the results table)
            outputs_manifest = None
            if('resultsPathKey' in event):
                resultsPathKey = event['resultsPathKey']
                logger.info(f"Processing result outputs from: {resultsPathKey}")

                objectsFound = {}
                try:
                    objectsFound = verify_get_path_objects(source_bucket, resultsPathKey)
                    logger.info(f"Found {len(objectsFound.get('Contents', []))} objects in results path")
                except Exception as e:
                    logger.exception(f"Error listing result objects: {e}")
                    output_failures.append("Listing the pipeline results output failed.")

                if 'Contents' in objectsFound:
                    result_descriptors, read_failures = _collect_result_outputs(
                        source_bucket, resultsPathKey, objectsFound)
                    collected_output_results.extend(result_descriptors)
                    output_failures.extend(read_failures)
                    # Taken after every write-back above, so the attributes, metadata and files the
                    # pipeline wrote before it failed have already landed, and from the results rows
                    # just collected so the object is read once; the reported failure heads the
                    # recorded summary.
                    reported = _reported_execution_failure(
                        source_bucket, resultsPathKey, objectsFound, result_descriptors)
                    if reported:
                        output_failures.insert(0, reported)
                    # The pipeline's list of the files it wrote into the asset itself.
                    outputs_manifest, _manifest_failure = _read_execution_outputs_manifest(
                        source_bucket, resultsPathKey, objectsFound)


            # The outputs earlier attempts of this run ingested are the run's outputs too, though this
            # attempt no longer finds them staged. Merged before the wait branch so the state the
            # finalize step reads carries them.
            _merge_earlier_outputs(
                collected_output_files, _read_ingest_ledger(ledger_execution_id) or ingest_ledger,
                staged_keys_by_type)

            # The files the pipeline wrote into the asset itself, listed after the staged ones.
            direct_rows, direct_dropped = _direct_write_descriptors(
                outputs_manifest, asset, bucketDetails, bucket_name, {bucket_name, source_bucket})
            collected_output_files.extend(direct_rows)
            result_log_notes = [DIRECT_WRITES_DROPPED_NOTE.format(count=direct_dropped)] if direct_dropped else []
            direct_writes_omitted = int((outputs_manifest or {}).get("directWritesOmitted") or 0)

            if pending_jobs or engine_held_outputs or _earlier_attempt_started_copies(event):
                # Large outputs are still being copied (by this attempt, or by an earlier attempt of
                # this step whose copies may all have finished already). The outcome is recorded once
                # every copy has finished, so the run is not reported SUCCEEDED before its outputs
                # landed, and no copied file is left without its output row. The ingest and the end
                # are recorded then, by the finalize mode.
                return _begin_waiting_for_ingestion(
                    event, bucket_name, source_bucket, collected_output_files,
                    collected_output_metadata, collected_output_results, output_failures,
                    pending_jobs, pending_bytes, deferred_metadata, audit_event=audit_event,
                    result_log_notes=result_log_notes, direct_writes_omitted=direct_writes_omitted)

            # Record end-state pipeline outputs + completion status, then the ingest and the end.
            _record_and_finish(event, bucket_name, collected_output_files, collected_output_metadata,
                               collected_output_results, output_failures, context=context,
                               audit_event=audit_event, result_log_notes=result_log_notes,
                               direct_writes_omitted=direct_writes_omitted)

            return _ingest_response(pending=False)

        else:
            # Step Functions invokes this state as a plain lambda task and does not inspect the
            # returned payload, so a failure must surface as a raised error for the state's Catch
            # to route to the error-handler state (which marks the execution rows terminal).
            raise VAMSGeneralErrorResponse(
                "Write-back to the output asset is not authorized for the executing user")
    except Exception as e:
        logger.exception(e)
        # Propagate so the ASL Catch on this state fires; returning an error payload would let
        # the state machine report the run SUCCEEDED with no outputs recorded.
        raise