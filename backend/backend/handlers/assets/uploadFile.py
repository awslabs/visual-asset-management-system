# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import uuid
import time
import re
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional
from datetime import timedelta
from common.timestamps import utc_now
from botocore.config import Config
from botocore.utils import percent_encode
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.assetProvenance import asset_change_provenance
from common.assetUploads import (
    UPLOAD_RECORD_NOT_FOUND, completion_refusal, unsupported_file_extension_refusal,
    validate_file_extension_against_database,
)
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    UPLOAD_ID_METADATA_KEY,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
    VAMS_CHANGE_SOURCE_UPLOAD,
    VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY,
    VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY,
    VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
    VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY,
    METADATA_REFUSED_MESSAGE,
    S3_USER_METADATA_LIMIT_BYTES,
    UserMetadataTooLargeError,
    change_fields_from_metadata,
    is_metadata_refusal,
    normalize_history_file_path,
    replace_metadata_copy_args,
    encode_metadata,
    user_metadata_size,
)
from common.s3PathPatterns import (
    PREVIEW_FILE_PATTERN,
    ALLOWED_PREVIEW_FILE_EXTENSIONS,
    PREVIEW_FILE_SIZE_LIMIT_BYTES,
    PREVIEW_PREFIX,
    preview_file_has_allowed_extension,
    legacy_staged_upload_key,
    UPLOAD_STAGING_LAYOUT_PER_UPLOAD,
    max_uploaded_file_key_bytes,
    staged_upload_key,
)
from common.apiRoutes import API_UPLOADS, API_UPLOAD_COMPLETE, API_UPLOAD_COMPLETE_EXTERNAL, API_UPLOAD_STATUS
from common import largeObjectCopy as loc
from common import uploadStatus
from common.usageMetrics import record_upload
from common.dynamodb import to_update_expr
from common.validators import validate, exceeds_s3_object_key_limit
from common.assetLocations import (
    NESTED_PATH_REFUSAL, OWN_FILE_OUTPUT_REFUSAL, SHARED_LOCATION_WRITE_REFUSAL, _is_preview_of, contains,
    derive_asset_preview_prefix, derive_location, held_objects, layout_fields, names_own_object,
    normalize_base_prefix, object_key_for_request, relative_path_in,
)
from common.fileAttribution import nested_locations_for_asset_type, nested_locations_of_asset
from common.workflows.defaultBucket import (
    DEFAULT_BUCKET_UNRESOLVED_MESSAGE, DefaultBucketNotFoundError, resolve_default_bucket)
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action, log_file_upload
from botocore.exceptions import ClientError
from common.s3 import (
    validateS3AssetExtensionsAndContentType,
    uploadHeaderIsExecutable,
    UPLOAD_EXECUTABLE_REFUSAL,
    UPLOAD_HEADER_UNREADABLE_REFUSAL,
    validateUnallowedFileExtensionAndContentType,
    unallowedFileExtension,
    list_all_objects,
    is_object_version_archived,
    region_routing_s3_client,
    bucket_region_fields,
    bucket_region_for_name,
    copy_s3_object_repeat_safe,
)
from models.common import BucketNotConnectedError, UnsupportedFileExtensionError, bucket_not_connected_error
from common.bucketRegistrations import require_connected
from common.storageAccessDenied import StorageAccessDeniedError, STORAGE_ACCESS_DENIED_MESSAGE, raise_if_storage_access_denied
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, commonHeaders, validation_error_message
from models.assetsV3 import (
    InitializeUploadRequestModel, InitializeUploadResponseModel, UploadPartModel, UploadFileResponseModel,
    CompleteUploadRequestModel, CompleteUploadResponseModel, FileCompletionResult,
    CompleteExternalUploadRequestModel, ExternalFileModel,
    AssetUploadTableModel, GetUploadStatusRequestModel, UploadStatusResponseModel,
    MAX_UPLOAD_INITIALIZE_RESPONSE_BYTES, UPLOAD_PART_URL_FIXED_OVERHEAD_BYTES,
    UPLOAD_RESPONSE_FILE_OVERHEAD_BYTES, UPLOAD_RESPONSE_BASE_OVERHEAD_BYTES,
)
from common.constants import SYSTEM_USER_ID

# Configure AWS clients with retry configuration
region = os.environ['AWS_REGION']

# Concurrency for parallel per-file S3 work (e.g. moving completed uploads from
# the temporary to the final location). Bounds Lambda thread/memory use; the
# client connection pool below is sized to match so threads don't block waiting
# for a connection.
MAX_PARALLEL_S3_WORKERS = 16

# Standardized retry configuration merged with existing S3 config
s3_config = Config(
    signature_version='s3v4',
    s3={'addressing_style': 'path'},
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    },
    # Match the pool to the worker count so parallel S3 calls don't queue on a
    # too-small connection pool (botocore default is 10).
    max_pool_connections=MAX_PARALLEL_S3_WORKERS
)

s3 = region_routing_s3_client()
lambda_client = boto3.client('lambda', config=s3_config)
dynamodb = boto3.resource('dynamodb', config=s3_config)
dynamodb_client = boto3.client('dynamodb', config=s3_config)
sqs = boto3.client('sqs', config=s3_config)
sfn_client = boto3.client('stepfunctions', config=Config(retries={'max_attempts': 5, 'mode': 'adaptive'}))
logger = safeLogger(service_name="UploadFile")

# Constants
UPLOAD_EXPIRATION_DAYS = 7  # TTL for upload records and S3 multipart uploads
MAX_PART_SIZE = 150 * 1024 * 1024  # 150MB per part
# Maximum size of an uploaded preview file (5 MiB, the shared limit; a preview of exactly that size is accepted)
MAX_PREVIEW_FILE_SIZE = PREVIEW_FILE_SIZE_LIMIT_BYTES
MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE = 20
# 1 GiB threshold for asynchronous processing, shared with the copy engine and the output step.
LARGE_FILE_THRESHOLD_BYTES = loc.LARGE_FILE_THRESHOLD_BYTES
MAX_PARTS_PER_FILE = 10000  # S3 hard limit on parts per multipart upload object
# Sample size for asset-type detection. This is a best-effort visibility
# classification (empty vs. single-file vs. folder), not a correctness-critical
# read, so it is intentionally capped rather than scanning the entire asset —
# paging every object of a very large asset would add latency to the upload path.
ASSET_TYPE_DETECTION_SAMPLE_SIZE = 1000
allowed_preview_extensions = ALLOWED_PREVIEW_FILE_EXTENSIONS

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    database_storage_table_name = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_upload_table_name = get_table_name(ResourceKeys.ASSET_UPLOADS_STORAGE_TABLE)
    send_email_function_name = os.environ["SEND_EMAIL_FUNCTION_NAME"]
    token_timeout = os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]
    large_file_processing_queue_url = os.environ.get("LARGE_FILE_PROCESSING_QUEUE_URL")
    try:
        asset_file_version_history_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE)
    except Exception:
        asset_file_version_history_table_name = None
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

# Initialize DynamoDB tables
buckets_table = dynamodb.Table(s3_asset_buckets_table)
asset_table = dynamodb.Table(asset_storage_table_name)
asset_upload_table = dynamodb.Table(asset_upload_table_name)
asset_file_version_history_table = (dynamodb.Table(asset_file_version_history_table_name)
                                    if asset_file_version_history_table_name else None)

#######################
# Utility Functions
#######################

def calculate_num_parts(file_size=None, num_parts=None, max_part_size=MAX_PART_SIZE):
    """Calculate the number of parts needed for a multipart upload"""
    if num_parts is not None:
        # User specified parts directly - validate against S3 limits but allow large part sizes
        if num_parts > MAX_PARTS_PER_FILE:
            raise ValueError("Number of parts cannot exceed 10,000 (S3 limit)")
        return num_parts
    elif file_size is not None:
        # Handle zero-byte files
        if file_size == 0:
            return 0
        # Calculate parts using standard 150MB chunks
        return -(-file_size // max_part_size)  # Ceiling division
    else:
        raise ValueError("Either file_size or num_parts must be provided")


RATE_LIMIT_ITEM_SORT_KEY = "VAMS#RATELIMIT"  # not an asset id; keeps counter items apart from upload records
RATE_LIMIT_RETRY_AFTER_SECONDS = 60
RATE_LIMIT_ITEM_TTL_SECONDS = 180  # a minute bucket plus slack for clock skew; removed by the table's TTL
RATE_LIMIT_UNAVAILABLE_MESSAGE = "Upload initialization is temporarily unavailable. Retry shortly."


class UploadRateLimitUnavailable(VAMSGeneralErrorResponse):
    """The per-user limit could not be evaluated; the request is refused (503), never allowed."""


def check_user_rate_limit(user_id: str) -> bool:
    """
    Count one upload initialization against the user's per-minute budget of
    MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE initializations.

    The count is one atomic conditional UpdateItem on a per-user, per-UTC-minute counter item in the
    upload table, so concurrent initializations cannot all read a stale count. Initializations are
    counted, not completed uploads, and a refused call is not counted.

    Returns:
        True if the initialization is within the limit, False if the limit is reached.

    Raises:
        UploadRateLimitUnavailable: the counter could not be updated. The limit fails closed.
    """
    now = utc_now()
    bucket = now.strftime("%Y%m%d%H%M")
    try:
        asset_upload_table.update_item(
            Key={'uploadId': f"RATE#{user_id}#{bucket}", 'assetId': RATE_LIMIT_ITEM_SORT_KEY},
            UpdateExpression="ADD requestCount :one SET expiresAt = :expires",
            ConditionExpression="attribute_not_exists(requestCount) OR requestCount < :limit",
            ExpressionAttributeValues={
                ':one': 1,
                ':limit': MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE,
                ':expires': int(now.timestamp()) + RATE_LIMIT_ITEM_TTL_SECONDS,
            },
        )
        return True
    except ClientError as e:
        code = e.response.get('Error', {}).get('Code')
        if code == 'ConditionalCheckFailedException':
            return False
        logger.error(f"UPLOAD_RATE_LIMIT_UNAVAILABLE: counter update failed ({code})")
        raise UploadRateLimitUnavailable(RATE_LIMIT_UNAVAILABLE_MESSAGE)
    except Exception as e:
        logger.error(f"UPLOAD_RATE_LIMIT_UNAVAILABLE: counter update failed ({type(e).__name__})")
        raise UploadRateLimitUnavailable(RATE_LIMIT_UNAVAILABLE_MESSAGE)

def generate_presigned_url(key, upload_id, part_number, bucket, expiration=token_timeout):
    """Generate a presigned URL for a multipart upload part"""
    url = s3.generate_presigned_url(
        ClientMethod='upload_part',
        Params={
            'Bucket': bucket,
            'Key': key,
            'PartNumber': part_number,
            'UploadId': upload_id
        },
        ExpiresIn=int(expiration)
    )
    return url

def estimate_initialize_response_file_bytes(relative_key, temp_s3_key, num_parts):
    """Upper bound on the bytes one file adds to the serialized upload-initialize response.

    The relativeKey is serialized twice, into the JSON body and then into the Lambda proxy
    envelope, so it is measured that way. Each part's presigned URL carries the temporary key
    percent-encoded as botocore encodes it for the request path, so a key of non-ASCII
    characters costs up to three times its UTF-8 length in every part.
    """
    part_bytes = UPLOAD_PART_URL_FIXED_OVERHEAD_BYTES + len(percent_encode(temp_s3_key, safe='/~'))
    return (UPLOAD_RESPONSE_FILE_OVERHEAD_BYTES + len(json.dumps(json.dumps(relative_key)))
            + num_parts * part_bytes)

def get_database_details(databaseId):
    """Get database details from DynamoDB including file upload restrictions
    
    Args:
        databaseId: The database ID
        
    Returns:
        Database details dictionary with restrictFileUploadsToExtensions field
    """
    try:
        database_table = dynamodb.Table(database_storage_table_name)
        response = database_table.get_item(
            Key={'databaseId': databaseId}
        )
        return response.get('Item')
    except Exception as e:
        logger.exception(f"Error getting database details: {e}")
        raise VAMSGeneralErrorResponse("Error retrieving database configuration")

def external_upload_source(workflow_execution_id, asset_bucket, named_source_bucket=None):
    """The registration ({bucketId, bucketName, ...}) an external completion reads its tempKey files
    from. A workflow execution's write-back reads from the VAMS default asset bucket, where the
    pipelines staged the outputs (the run bucket the launch resolved the same way); any other
    completion reads from the asset's own bucket. Resolved from the registration table, so a caller
    never names the bucket the files are copied from: `named_source_bucket` (the request's
    `sourceBucket`) is only logged when it differs from the resolved one."""
    if not workflow_execution_id:
        source = asset_bucket
    else:
        try:
            run_bucket = resolve_default_bucket(buckets_table)
        except DefaultBucketNotFoundError as e:
            logger.exception(f"The workflow run bucket could not be resolved: {e}")
            raise VAMSGeneralErrorResponse(DEFAULT_BUCKET_UNRESOLVED_MESSAGE)
        source = asset_bucket if run_bucket.get('bucketId') == asset_bucket.get('bucketId') else run_bucket
    if named_source_bucket and named_source_bucket != source.get('bucketName'):
        logger.warning(f"An external completion named source bucket {named_source_bucket}; reading from "
                       f"{source.get('bucketName')}, the bucket it resolves to")
    return source


def get_default_bucket_details(bucketId):
    """Get default S3 bucket details from database default bucket DynamoDB"""
    try:

        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(bucketId),
            Limit=1
        )
        # Use the first item from the query results
        bucket = bucket_response.get("Items", [{}])[0] if bucket_response.get("Items") else {}
        require_connected(bucket)
        bucket_id = bucket.get('bucketId')
        bucket_name = bucket.get('bucketName')
        base_assets_prefix = bucket.get('baseAssetsPrefix')

        #Check to make sure we have what we need
        if not bucket_name or not base_assets_prefix:
            raise VAMSGeneralErrorResponse(f"Error getting database default bucket details.")
        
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
        raise VAMSGeneralErrorResponse(f"Error getting bucket details.")

def get_asset_details(databaseId, assetId):
    """Get asset details from DynamoDB"""
    try:
        response = asset_table.get_item(
            Key={
                'databaseId': databaseId,
                'assetId': assetId
            }
        )
        return response.get('Item')
    except Exception as e:
        logger.exception(f"Error getting asset details: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving asset.")

def upload_authorization_object(asset, databaseId, assetId):
    """The object an upload is authorized against: the stored asset annotated with its object type,
    or, when no asset was found, the identifiers the request supplied."""
    if asset:
        return {**asset, 'object__type': 'asset'}
    return {'databaseId': databaseId, 'assetId': assetId, 'object__type': 'asset'}

def update_asset_attributes(databaseId, assetId, updates, workflow_execution_id=None):
    """Update the named attributes of an existing asset record in DynamoDB, recording the change
    provenance beside them.

    Only the supplied attributes and the provenance attributes are written, so a field another
    writer changed while the upload was in flight is not reverted. Conditional on the record
    still existing so an asset removed during the upload is not recreated. `workflow_execution_id`
    is the execution whose outputs the completion writes into the asset, when it is one.
    """
    keys_map, values_map, expr = to_update_expr(
        {**updates, **asset_change_provenance(workflow_execution_id)})
    try:
        asset_table.update_item(
            Key={
                'databaseId': databaseId,
                'assetId': assetId
            },
            UpdateExpression=expr,
            ExpressionAttributeNames=keys_map,
            ExpressionAttributeValues=values_map,
            ConditionExpression='attribute_exists(databaseId) AND attribute_exists(assetId)'
        )
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            logger.warning(f"Asset {assetId} in database {databaseId} no longer exists, asset record not updated")
            raise VAMSGeneralErrorResponse(f"Error saving asset.")
        logger.exception(f"Error saving asset details: {e}")
        raise VAMSGeneralErrorResponse(f"Error saving asset.")
    except Exception as e:
        logger.exception(f"Error saving asset details: {e}")
        raise VAMSGeneralErrorResponse(f"Error saving asset.")


def legacy_staging_key_for(upload_details, base_assets_prefix, final_s3_key):
    """The per-path staging key (LEGACY STAGING KEY, #1928) an upload may still be open under, or None
    for an upload whose record says it stages per upload, which never staged there."""
    if upload_details.get('stagingLayout') == UPLOAD_STAGING_LAYOUT_PER_UPLOAD:
        return None
    return legacy_staged_upload_key(base_assets_prefix, final_s3_key)


def save_upload_details(upload_data):
    """Save upload details to DynamoDB"""
    try:
        asset_upload_table.put_item(Item=upload_data.to_dict())
    except Exception as e:
        logger.exception(f"Error saving upload details: {e}")
        raise VAMSGeneralErrorResponse(f"Error saving upload details.")

def get_upload_details(uploadId, assetId):
    """Get upload details from DynamoDB
    
    Args:
        uploadId: The upload ID
        assetId: The asset ID (required if the table has a composite key)
        
    Returns:
        The upload details from DynamoDB
    """
    try:

        logger.info(f"Getting upload details for uploadId: {uploadId}, assetId: {assetId}")
        response = asset_upload_table.get_item(
            Key={
                'uploadId': uploadId,
                'assetId': assetId
            }
        )

        if 'Item' not in response:
            raise VAMSGeneralErrorResponse(UPLOAD_RECORD_NOT_FOUND)
        return response['Item']
    except Exception as e:
        if isinstance(e, VAMSGeneralErrorResponse):
            raise e
        logger.exception(f"Error getting upload details: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving upload details.")

def delete_upload_details(uploadId, assetId):
    """Delete upload details from DynamoDB
    
    Args:
        uploadId: The upload ID
        assetId: The asset ID (required if the table has a composite key)
    """
    try:
        # If assetId is provided, use it as part of the key

        logger.info(f"Deleting upload details for uploadId: {uploadId}, assetId: {assetId}")
        asset_upload_table.delete_item(
            Key={
                'uploadId': uploadId,
                'assetId': assetId
            }
        )

    except Exception as e:
        logger.exception(f"Error deleting upload details: {e}")
        # Don't raise here, just log the error

def get_initialized_file_keys(upload_details, uploadId):
    """Return the set of relativeKeys the upload was initialized with, or None.

    Completion accepts a submitted relativeKey only if initialization recorded it. A record saved
    before the list was stored has no 'files' attribute; such an upload is completed without the
    membership check (the blocklist checks still run) and the gap is logged. The gap is bounded
    by complete_upload refusing a record whose expiresAt has passed:
    a record without the list is completed without the membership check until it expires, seven
    days after it was initialized. External (workflow-output) records never carry the list and
    are refused by complete_upload before this helper is consulted.
    """
    initialized_files = upload_details.get('files')
    if initialized_files is None:
        logger.warning(f"Upload record {uploadId} carries no initialized file list; completing without the membership check")
        return None
    return set(initialized_files)

def record_completion_status(uploadId, assetId, file_results, has_failures):
    """Record the upload's status once its completion ran. An upload with files accepted for
    asynchronous ingestion keeps its record (processing_async), so the outcome of those files can be
    read later (GET /uploads/{uploadId}); otherwise a fully successful upload's record is deleted and
    one with failures is marked completed_with_errors, as before. Never raises."""
    try:
        async_keys = uploadStatus.async_relative_keys(file_results)
        if async_keys:
            uploadStatus.begin_async_tracking(asset_upload_table, uploadId, assetId, async_keys,
                                              has_failures)
        elif has_failures:
            # Use both uploadId and assetId as the key
            asset_upload_table.update_item(
                Key={
                    'uploadId': uploadId,
                    'assetId': assetId
                },
                UpdateExpression="SET #status = :status",
                ExpressionAttributeNames={'#status': 'status'},
                ExpressionAttributeValues={':status': 'completed_with_errors'}
            )
        else:
            # Delete upload record if all successful
            delete_upload_details(uploadId, assetId)
    except Exception as e:
        logger.warning(f"Failed to update upload status: {e}")


#######################
# External completion: once per upload id
#######################

# Status of an external upload record. initialized (created by the output step) -> processing (a
# call claimed the completion) -> completed / completed_with_errors / processing_async, or failed
# when the completion raised. The record is kept once completed, carrying the completion's result,
# until the table's TTL removes it (expiresAt), so a repeated call can answer with that result.
EXTERNAL_COMPLETION_INITIALIZED = "initialized"
EXTERNAL_COMPLETION_PROCESSING = "processing"
EXTERNAL_COMPLETION_FAILED = "failed"
# Largest stored completion result (the response body, zlib-compressed), in bytes; well under the
# 400 KB DynamoDB item limit. A larger result is not stored, and a repeated call is answered 409.
MAX_STORED_COMPLETION_RESULT_BYTES = 200 * 1024
# How a repeated call waits for the first call's result while that call still runs.
REPEATED_COMPLETION_POLL_SECONDS = 2
REPEATED_COMPLETION_WAIT_MARGIN_SECONDS = 15
REPEATED_COMPLETION_DEFAULT_WAIT_SECONDS = 60
REPEATED_COMPLETION_IN_PROGRESS = "The upload completion is already in progress."
REPEATED_COMPLETION_RESULT_UNAVAILABLE = "The upload completion already ran; its result is not available."

# The invocation's Lambda context, set by lambda_handler, so a repeated completion waits no longer
# than the function may run.
_invocation_context = None


def claim_external_completion(uploadId, assetId):
    """Claim an external upload's completion for this call. True for exactly one call per upload id
    (the record is still initialized); False when another call claimed it. Raises when the record
    cannot be written."""
    try:
        asset_upload_table.update_item(
            Key={'uploadId': uploadId, 'assetId': assetId},
            UpdateExpression="SET #status = :processing, completionStartedAt = :now",
            ConditionExpression=("attribute_exists(uploadId) AND "
                                 "(attribute_not_exists(#status) OR #status = :initialized)"),
            ExpressionAttributeNames={'#status': 'status'},
            ExpressionAttributeValues={':processing': EXTERNAL_COMPLETION_PROCESSING,
                                       ':initialized': EXTERNAL_COMPLETION_INITIALIZED,
                                       ':now': utc_now().isoformat()},
        )
        return True
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            logger.warning(f"External upload {uploadId} completion was already claimed; answering "
                           f"with the first call's result")
            return False
        logger.exception(f"Error claiming the completion of upload {uploadId}: {e}")
        raise VAMSGeneralErrorResponse("Error updating upload status.")


def record_external_completion_status(uploadId, assetId, file_results, has_failures):
    """Record an external upload's status once its completion ran. Like record_completion_status,
    except that the record is kept (not deleted) on success, so a repeated call finds the result.
    Never raises."""
    try:
        async_keys = uploadStatus.async_relative_keys(file_results)
        if async_keys:
            uploadStatus.begin_async_tracking(asset_upload_table, uploadId, assetId, async_keys,
                                              has_failures)
            return
        asset_upload_table.update_item(
            Key={'uploadId': uploadId, 'assetId': assetId},
            UpdateExpression="SET #status = :status",
            ConditionExpression="attribute_exists(uploadId)",
            ExpressionAttributeNames={'#status': 'status'},
            ExpressionAttributeValues={':status': (uploadStatus.STATUS_COMPLETED_WITH_ERRORS if has_failures
                                                   else uploadStatus.STATUS_COMPLETED)},
        )
    except Exception as e:
        logger.warning(f"Failed to update upload status: {e}")


def store_external_completion_result(uploadId, assetId, status_code, body, status=None):
    """Store the completion's answer (status code and response body) on its upload record, and the
    record's status when given. Never raises: a result that is not stored only makes a repeated
    call answer 409 instead of the result."""
    try:
        values = {':code': int(status_code), ':at': utc_now().isoformat()}
        expression = "SET completionStatusCode = :code, completedAt = :at"
        compressed = zlib.compress(json.dumps(body, default=str).encode('utf-8'))
        if len(compressed) <= MAX_STORED_COMPLETION_RESULT_BYTES:
            values[':result'] = compressed
            expression += ", completionResult = :result"
        else:
            logger.warning(f"Completion result of upload {uploadId} is {len(compressed)} bytes "
                           f"compressed; not stored")
        names = {}
        if status:
            values[':status'] = status
            names['#status'] = 'status'
            expression += ", #status = :status"
        kwargs = {
            'Key': {'uploadId': uploadId, 'assetId': assetId},
            'UpdateExpression': expression,
            'ConditionExpression': "attribute_exists(uploadId)",
            'ExpressionAttributeValues': values,
        }
        if names:
            kwargs['ExpressionAttributeNames'] = names
        asset_upload_table.update_item(**kwargs)
    except Exception as e:
        logger.warning(f"Could not store the completion result of upload {uploadId}: {e}")


def _repeated_completion_wait_seconds():
    """Seconds a repeated completion may wait for the first call's result."""
    try:
        remaining = _invocation_context.get_remaining_time_in_millis() / 1000.0
        return max(0.0, remaining - REPEATED_COMPLETION_WAIT_MARGIN_SECONDS)
    except Exception:
        return REPEATED_COMPLETION_DEFAULT_WAIT_SECONDS


def _stored_completion_response(record, event):
    """The answer the first call returned, from its upload record."""
    stored = record.get('completionResult')
    if stored is None:
        return general_error(status_code=409, body={'message': REPEATED_COMPLETION_RESULT_UNAVAILABLE},
                             event=event)
    raw = stored.value if hasattr(stored, 'value') else bytes(stored)
    body = json.loads(zlib.decompress(raw).decode('utf-8'))
    status_code = int(record.get('completionStatusCode', 200))
    if status_code == 200:
        return success(body=body)
    if status_code >= 500:
        return internal_error(event=event)
    return general_error(status_code=status_code, body=body, event=event)


def answer_repeated_external_completion(uploadId, assetId, event):
    """Answer a repeated external completion with the first call's result: at once when the first
    call finished, otherwise once it does (polling the record), or 409 when it does not finish
    within this invocation's time or ran before results were stored."""
    deadline = time.monotonic() + _repeated_completion_wait_seconds()
    while True:
        record = asset_upload_table.get_item(
            Key={'uploadId': uploadId, 'assetId': assetId}, ConsistentRead=True).get('Item')
        if not record:
            raise VAMSGeneralErrorResponse("Upload record not found")
        if 'completionStatusCode' in record:
            return _stored_completion_response(record, event)
        if record.get('status') != EXTERNAL_COMPLETION_PROCESSING:
            # Completed by code that stored no result.
            return general_error(status_code=409, body={'message': REPEATED_COMPLETION_RESULT_UNAVAILABLE},
                                 event=event)
        if time.monotonic() + REPEATED_COMPLETION_POLL_SECONDS > deadline:
            return general_error(status_code=409, body={'message': REPEATED_COMPLETION_IN_PROGRESS},
                                 event=event)
        time.sleep(REPEATED_COMPLETION_POLL_SECONDS)


def deny_upload_completion(event, databaseId, assetId, uploadId, uploadType, files, reason):
    """Audit-log a denied completion for every submitted file, then refuse the request.

    Used for a refusal that applies to the upload record as a whole (expired, wrong route) rather
    than to one file; the audit log is the operator's record of the attempt and is written per
    file, as the per-file denials are. `reason` is the generic client message and is raised as
    the response.
    """
    for file in files:
        log_file_upload(
            event,
            databaseId,
            assetId,
            file.relativeKey,
            True,  # Upload denied
            reason,
            {
                "uploadId": uploadId,
                "uploadType": uploadType
            }
        )
    raise VAMSGeneralErrorResponse(reason)

def is_file_archived(bucket: str, key: str, version_id: str = None) -> bool:
    """Determine if file is archived based on S3 delete markers.

    Delegates to the shared head_object-based helper, which is O(1) per check
    regardless of how many versions the key has.
    """
    return is_object_version_archived(bucket, key, version_id, client=s3)

def determine_asset_type(assetId, bucket, prefix, nested=None):
    """Determine the asset type based on S3 contents: the keys the asset owns (a nested asset's keys left out)"""
    try:
        
        logger.info(f"Determining asset type from bucket: {bucket}, prefix: {prefix}")

        # Sample objects under the prefix to classify the asset (empty / single
        # file / folder). Capped at ASSET_TYPE_DETECTION_SAMPLE_SIZE — this is a
        # best-effort visibility classification, so a sample is sufficient and
        # avoids adding upload latency by scanning a very large asset in full.
        contents = list(held_objects(prefix, lambda list_prefix, cap: list_all_objects(
            bucket, list_prefix, client=s3,
            max_objects=min(cap or ASSET_TYPE_DETECTION_SAMPLE_SIZE, ASSET_TYPE_DETECTION_SAMPLE_SIZE))))
        
        # Filter out archived files
        non_archived_files = []
        file_count = 0
        for item in contents:
            if item['Key'].endswith('/') or not contains(prefix, item['Key']) or (nested and not nested.keep(item['Key'])):
                # Skip folder markers, keys the location does not hold and keys a nested asset's location holds
                continue
                
            try:
                # Check if file is archived using the new method
                if not is_file_archived(bucket, item['Key']):
                    non_archived_files.append(item)
                    file_count += 1
                    
                    # Short circuit if we've found more than one file
                    if file_count > 1:
                        logger.info(f"Found multiple files, short-circuiting and returning 'folder'")
                        return 'folder'
            except Exception as e:
                logger.warning(f"Error checking if file {item['Key']} is archived: {e}")
                # If we can't check archive status, include the file by default
                non_archived_files.append(item)
                file_count += 1
                
                # Short circuit if we've found more than one file
                if file_count > 1:
                    logger.info(f"Found multiple files, short-circuiting and returning 'folder'")
                    return 'folder'
        
        # At this point, we have 0 or 1 files
        logger.info(f"Found {file_count} non-archived files in {bucket}/{prefix} (total objects: {len(contents)})")
        
        # Determine asset type
        if file_count == 0:
            logger.info("No non-archived files found, returning None")
            return None  # No files found
        else:  # file_count == 1
            # Extract file extension from the single file
            file_key = non_archived_files[0]['Key']
            file_name = os.path.basename(file_key)
            
            # Skip if the file is just a folder marker
            if file_name == '':
                logger.info("Single object is a folder marker, returning 'folder'")
                return 'folder'
                
            if '.' in file_name:
                extension = '.' + file_name.split('.')[-1].lower()  # Convert to lowercase for consistency
                logger.info(f"Determined asset type as file with extension: {extension}")
                return extension
            else:
                logger.info("Determined asset type as unknown (no file extension)")
                return 'unknown'
    except Exception as e:
        logger.exception(f"Error determining asset type: {e}")
        return None

def send_subscription_email(database_id, asset_id):
    """Send email notifications to subscribers when an asset is updated"""
    try:
        payload = {
            'databaseId': database_id,
            'assetId': asset_id,
        }
        lambda_client.invoke(
            FunctionName=send_email_function_name,
            InvocationType='Event',
            Payload=json.dumps(payload)
        )
    except Exception as e:
        logger.exception(f"Error invoking send_email Lambda function: {e}")

# The version the last copy_s3_object() call of THIS thread wrote (None: unknown, an unversioned
# bucket or the multipart path). copy_s3_object keeps its bool answer, so callers and test doubles
# that patch it are unchanged; a caller that records the asset version resets this with
# reset_landed_copy_version() before the call and reads landed_copy_version() after it (#1929).
_landed_copy = threading.local()


def reset_landed_copy_version():
    _landed_copy.version_id = None


def landed_copy_version():
    """The VersionId of the object the last successful copy_s3_object() of this thread wrote, or None."""
    return getattr(_landed_copy, 'version_id', None)


def copy_s3_object(source_bucket, source_key, dest_bucket, dest_key, database_id, asset_id, extra_metadata=None, source_head=None):
    """Copy an object from one S3 location to another with replaced metadata

    The copy is the final write of an upload or a workflow output, so it must not be written twice:
    Amazon S3 can store the new version and still answer a retryable error. The metadata carries a
    fresh write token (VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY), counted in the 2 KB limit, and
    common.s3.copy_s3_object_repeat_safe() retries only after checking that no attempt landed.

    Args:
        source_bucket: Source S3 bucket name
        source_key: Source S3 object key
        dest_bucket: Destination S3 bucket name
        dest_key: Destination S3 object key
        database_id: Database ID to set in metadata
        asset_id: Asset ID to set in metadata
        extra_metadata: Optional dict of additional metadata fields to merge
        source_head: Optional head_object response for the source object; fetched when not given

    Returns:
        True if successful, False otherwise
    """
    try:
        metadata = {
            DATABASE_ID_METADATA_KEY: database_id,
            ASSET_ID_METADATA_KEY: asset_id
        }
        if extra_metadata:
            metadata.update(extra_metadata)
        # One token per copy (never the upload id: one upload completes several files).
        write_token = uuid.uuid4().hex
        metadata[VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY] = write_token

        # The final object keeps the content headers of the object it is copied from
        if source_head is None:
            source_head = s3.head_object(Bucket=source_bucket, Key=source_key)

        extra_args = {
            **replace_metadata_copy_args(source_head, metadata),
            # Grant the bucket owner full control so the finalized object written into a
            # cross-account asset bucket is owned/readable by that account.
            'ACL': 'bucket-owner-full-control'
        }

        landed_version = copy_s3_object_repeat_safe(
            source_bucket, source_key, dest_bucket, dest_key,
            extra_args=extra_args,
            write_token=write_token,
            source_size=source_head.get('ContentLength'),
        )
        _landed_copy.version_id = landed_version if isinstance(landed_version, str) and landed_version else None
        return True
    except Exception as e:
        logger.exception(f"Error copying S3 object from {source_key} to {dest_key}: {e}")
        return False

def delete_s3_object(bucket, key):
    """Delete a staged upload object, removing its current version rather than hiding it.

    On a versioned bucket a delete without a version ID only adds a delete marker and keeps the
    staged copy as a noncurrent version, so the current version is deleted by its ID. A key with
    no current version needs no delete; a refused versioned delete falls back to a plain delete."""
    try:
        try:
            version_id = s3.head_object(Bucket=bucket, Key=key).get('VersionId')
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NotFound'):
                return True
            raise
        if version_id:
            try:
                s3.delete_object(Bucket=bucket, Key=key, VersionId=version_id)
                return True
            except ClientError as e:
                if e.response.get('Error', {}).get('Code') != 'AccessDenied':
                    raise
                logger.warning(f"Version delete of staged object {key} refused; deleting without a version ID")
        s3.delete_object(Bucket=bucket, Key=key)
        return True
    except Exception as e:
        logger.exception(f"Error deleting S3 object {key}: {e}")
        return False

def destination_written_by_execution(bucket, key, workflow_execution_id):
    """Whether the current version at ``key`` was written by workflow execution ``workflow_execution_id``.

    A workflow run writes each of its outputs into the asset once, through its end-state step. That step
    is retried on a timeout, and an attempt cut short after an output's copy landed but before its staged
    source was deleted leaves the source for the retry to hand over again. A destination whose current
    version carries this run's change provenance is that output, already written, so the retry must not
    write a second version. Any other answer, including an unreadable destination, is False and the
    move goes ahead as before."""
    if not workflow_execution_id:
        return False
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') not in ('404', 'NoSuchKey', 'NotFound'):
            logger.warning(f"Could not read destination {key} before the move (non-critical): {e}")
        return False
    except Exception as e:
        logger.warning(f"Could not read destination {key} before the move (non-critical): {e}")
        return False
    metadata = head.get('Metadata') or {}
    return metadata.get(VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY) == workflow_execution_id


def current_version_id(bucket, key):
    """The VersionId of the current object at ``key`` (None when unversioned, missing or unreadable)."""
    try:
        return s3.head_object(Bucket=bucket, Key=key).get('VersionId') or None
    except Exception as e:
        logger.warning(f"Could not read the version of {key} (non-critical): {e}")
        return None


def build_upload_change_metadata(user_id):
    """Build the change-provenance metadata for a user-initiated upload.

    Args:
        user_id: Acting user id; ``None`` falls back to "SYSTEM_USER".

    Returns:
        Dict of vams-change* S3 metadata keys describing an "upload" change.
    """
    return {
        VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_UPLOAD,
        VAMS_CHANGE_USER_ID_METADATA_KEY: user_id or SYSTEM_USER_ID,
    }

def build_workflow_change_metadata(change_user_id, workflow_id, execution_id):
    """Build change-provenance metadata for a workflow-execution output file.

    Returns an empty dict when no workflow context is supplied so non-workflow
    external uploads keep their default change source.
    """
    if not workflow_id and not execution_id:
        return {}
    return {
        VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
        VAMS_CHANGE_USER_ID_METADATA_KEY: change_user_id or SYSTEM_USER_ID,
        VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY: workflow_id or "",
        VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY: execution_id or "",
    }

# A single-file asset's own object is the key its location names. A user upload at its path writes a new
# version of it, as for any other file; a workflow output never replaces it.
OWN_FILE_PATH_MESSAGE = OWN_FILE_OUTPUT_REFUSAL


def upload_key_too_long_message(max_key_bytes):
    """The refusal of an upload whose file key is longer than `max_key_bytes`
    (common/s3PathPatterns.max_uploaded_file_key_bytes for the bucket). Names the bound, not the key."""
    return (f"File key is too long to upload: a file key, including its asset location, "
            f"may be at most {max_key_bytes} bytes")


def upload_path_refusal(asset, bucket_name, asset_base_key, final_s3_key) -> Optional[str]:
    """Why neither a user upload nor a workflow output may write `final_s3_key` through this asset, or None.
    A key in the location of another asset nested in this asset's is that asset's (NESTED_PATH_REFUSAL); a key
    of a location another live asset also holds belongs to neither for bucket sync, which sends its record to
    the rejected-record queue (SHARED_LOCATION_WRITE_REFUSAL). Read from the location index once it is ready."""
    nested = nested_locations_of_asset(asset_table, buckets_table, asset, bucket_name, asset_base_key,
                                       include_shared=True, asset_table_name=asset_storage_table_name)
    if nested.holder(final_s3_key) is None:
        return None
    return SHARED_LOCATION_WRITE_REFUSAL if nested.is_shared_key(final_s3_key) else NESTED_PATH_REFUSAL


def normalize_s3_path(asset_base_key, file_path):
    """The S3 key an upload's file path names in the asset (common.assetLocations.object_key_for_request).

    A path with a leading '/' is the file's path in the asset; a path without one is the file's full key
    when the asset's location holds it, else the path in the asset. In a single-file location the file
    name names the object, its preview name its own preview, and any other path lands in its companion
    folder.

    Args:
        asset_base_key: The base key from assetLocation (e.g., "assetId/" or "custom/path/")
        file_path: The file path from the request

    Returns:
        The S3 key, always one the asset's location holds

    Raises:
        VAMSGeneralErrorResponse: the path names no key of the asset
    """
    resolved = object_key_for_request(asset_base_key, file_path)
    if resolved is None:
        raise VAMSGeneralErrorResponse("Invalid file path")
    return resolved

def is_preview_file(file_path: str) -> bool:
    """Check if file is a preview file (.previewFile.X pattern)
    
    Args:
        file_path: The file path to check
        
    Returns:
        True if the file is a preview file, False otherwise
    """
    return PREVIEW_FILE_PATTERN in file_path

def get_base_file_path(preview_file_path: str) -> str:
    """Extract base file path from preview file path
    
    Args:
        preview_file_path: The preview file path
        
    Returns:
        The base file path
    """
    if not is_preview_file(preview_file_path):
        return preview_file_path
    
    # Split at .previewFile. and take the first part
    return preview_file_path.split(PREVIEW_FILE_PATTERN)[0]

def validate_preview_files_with_base_files(files_in_request, asset_base_key, bucket_name):
    """Validate that all preview files in the request have corresponding base files
    
    This function checks if all .previewFile. files in the request have their associated
    base files either in the same request or already existing in S3.
    
    Args:
        files_in_request: List of file details in the current request
        asset_base_key: The base key for the asset in S3
        bucket_name: The S3 bucket name
        
    Returns:
        Tuple of (is_valid, error_message, invalid_files)
        - is_valid: True if all preview files have valid base files, False otherwise
        - error_message: Error message if validation fails, None otherwise
        - invalid_files: List of preview files that failed validation
    """
    # Extract all preview files and their base paths
    preview_files = []
    base_files_in_request = set()
    invalid_files = []
    
    # First pass: identify all files in the request
    for file in files_in_request:
        relative_key = file.get('relativeKey')
        if is_preview_file(relative_key):
            preview_files.append(file)
        else:
            # Add to the set of base files in this request
            base_files_in_request.add(relative_key)
    
    # If no preview files, validation passes
    if not preview_files:
        return True, None, []
    
    # Second pass: validate each preview file
    for preview_file in preview_files:
        preview_relative_key = preview_file.get('relativeKey')
        base_file_path = get_base_file_path(preview_relative_key)
        
        # Check if base file exists in the current request
        if base_file_path in base_files_in_request:
            continue
        
        # If not in request, check if it exists in S3
        base_file_key = normalize_s3_path(asset_base_key, base_file_path)
        try:
            s3.head_object(Bucket=bucket_name, Key=base_file_key)
            # Base file exists in S3, so this preview file is valid
        except ClientError as e:
            if e.response['Error']['Code'] == 'NoSuchKey':
                # Base file doesn't exist in S3 or in the current request
                invalid_files.append(preview_relative_key)
                logger.warning(f"Preview file {preview_relative_key} is missing its base file {base_file_path}")
            else:
                # Other error occurred, log and continue
                logger.warning(f"Error checking if base file {base_file_key} exists: {e}")
                # Conservatively mark as invalid if we can't verify
                invalid_files.append(preview_relative_key)
    
    # If any invalid files were found, return validation failure
    if invalid_files:
        error_message = f"Preview files are missing their base files."
        return False, error_message, invalid_files
    
    return True, None, []

def check_preview_file_size(bucket_name, key, file_path):
    """Check if a preview file exceeds the maximum allowed size
    
    Args:
        bucket_name: The S3 bucket name
        key: The S3 object key
        file_path: The file path for error reporting
        
    Returns:
        Tuple of (is_valid, error_message)
        - is_valid: True if file size is valid, False otherwise
        - error_message: Error message if validation fails, None otherwise
    """
    try:
        head_response = s3.head_object(Bucket=bucket_name, Key=key)
        file_size = head_response.get('ContentLength', 0)
        
        if file_size > MAX_PREVIEW_FILE_SIZE:
            error_message = f"Preview files exceeds maximum allowed size of 5 MiB (5,242,880 bytes)"
            return False, error_message
        
        return True, None
    except Exception as e:
        logger.warning(f"Error checking size of preview file {key}: {e}")
        return False, f"Error checking size of preview files"

def validate_preview_file_extension(file_path: str) -> bool:
    """Validate preview file has allowed extension
    
    Args:
        file_path: The file path to check
        
    Returns:
        True if the file has an allowed extension, False otherwise
    """
    
    # The extension after each .previewFile. marker, the last one included
    if PREVIEW_FILE_PATTERN in file_path:
        return preview_file_has_allowed_extension(file_path)

    # For direct assetPreview uploads, check the file extension
    file_extension = os.path.splitext(file_path)[1].lower()
    return file_extension in allowed_preview_extensions

def find_existing_preview_files(bucket: str, base_file_key: str) -> List[str]:
    """Find existing preview files for a base file
    
    Args:
        bucket: The S3 bucket name
        base_file_key: The base file key
        
    Returns:
        List of preview file keys
    """
    preview_files = []
    
    try:
        # The prefix is the base file's own key, so a same-named file in a subfolder does not match
        prefix = f"{base_file_key}{PREVIEW_FILE_PATTERN}"

        paginator = s3.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get('Contents', []):
                # A preview is {base key}.previewFile.{ext}; a longer key that only shares the prefix is not one
                if _is_preview_of(base_file_key, obj['Key']):
                    preview_files.append(obj['Key'])
        
        # Sort the preview files alphabetically
        preview_files.sort()
        
    except Exception as e:
        logger.warning(f"Error finding preview files for {base_file_key}: {e}")
    
    return preview_files

def record_preview_marker(marker_history: Dict, preview_file: str, marker_version_id: str) -> None:
    """Record the delete marker the external completion leaves on a replaced preview file of another extension in
    the file version history, with the completion's change fields, so it does not read as a delete made straight in
    Amazon S3 (#2151). It replaces any row bucket sync wrote for the marker first. Best-effort: never raises.

    Reached only from _complete_claimed_external_upload, whose one caller, the workflow output step, always sends
    the workflow and execution ids, so the row is workflowExecution. The completion falls back to upload change
    metadata for an external completion without them, which no caller sends today; this writer records whatever
    the completion stamps. The API completion (complete_upload) replaces no preview of another extension."""
    if not asset_file_version_history_table or not marker_version_id or marker_version_id == "null":
        return
    relative_path = relative_path_in(marker_history["location"], preview_file)
    if relative_path is None:
        return
    relative_path = normalize_history_file_path(relative_path)
    database_id, asset_id = marker_history["databaseId"], marker_history["assetId"]
    try:
        asset_file_version_history_table.put_item(Item={
            "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{relative_path}",
            "versionId": marker_version_id,
            "databaseId:assetId": f"{database_id}:{asset_id}",
            "databaseId": database_id,
            "assetId": asset_id,
            "filePath": relative_path,
            "recordCreated": utc_now().isoformat() + "Z",
            "s3LastModified": "",
            **change_fields_from_metadata(marker_history["changeMetadata"]),
        })
    except Exception as e:
        logger.warning(f"Could not record the delete marker of replaced preview file {preview_file}: {e}")


def delete_existing_preview_files(bucket: str, base_file_key: str, keep: Optional[str] = None,
                                  marker_history: Optional[Dict] = None) -> List[str]:
    """Delete existing preview files for a base file
    
    Args:
        bucket: The S3 bucket name
        base_file_key: The base file key
        keep: A preview key the caller is about to overwrite; it is not deleted
        marker_history: databaseId, assetId, location (the asset's location key) and changeMetadata (the upload's
            change metadata) of the delete markers to record in the file version history (optional)
        
    Returns:
        List of deleted preview file keys
    """
    deleted_files = []
    
    # Find existing preview files
    preview_files = find_existing_preview_files(bucket, base_file_key)
    
    # Delete each preview file
    for preview_file in preview_files:
        if preview_file == keep:
            # The copy that follows writes a new version of this key. A delete marker before it
            # raises an S3 removal whose provenance cannot be read (a HEAD of a delete marker answers
            # 405), which the compliance trigger would evaluate as a user change.
            continue
        try:
            # Add delete marker (soft delete)
            response = s3.delete_object(Bucket=bucket, Key=preview_file)
            deleted_files.append(preview_file)
            if marker_history and (response or {}).get('DeleteMarker'):
                record_preview_marker(marker_history, preview_file, response.get('VersionId'))
            logger.info(f"Deleted preview file: {preview_file}")
        except Exception as e:
            logger.warning(f"Error deleting preview file {preview_file}: {e}")
    
    return deleted_files

def create_zero_byte_file(bucket_name: str, key: str, upload_id: str, database_id: str, asset_id: str, user_id: str = None) -> bool:
    """Create a zero-byte file in S3

    Args:
        bucket_name: The S3 bucket name
        key: The S3 object key
        upload_id: The upload ID for metadata
        database_id: The database ID for metadata
        asset_id: The asset ID for metadata
        user_id: The acting user ID for provenance metadata (optional)

    Returns:
        True if successful, False otherwise
    """
    try:
        s3.put_object(
            Bucket=bucket_name,
            Key=key,
            Body=b'',  # Empty content for zero-byte file
            ContentType='application/octet-stream',
            # Grant the bucket owner full control so a zero-byte file written into a
            # cross-account asset bucket is owned/readable by that account.
            ACL='bucket-owner-full-control',
            Metadata=encode_metadata({
                DATABASE_ID_METADATA_KEY: database_id,
                ASSET_ID_METADATA_KEY: asset_id,
                UPLOAD_ID_METADATA_KEY: upload_id,
                **build_upload_change_metadata(user_id),
            })
        )
        logger.info(f"Created zero-byte file: {key}")
        return True
    except Exception as e:
        logger.exception(f"Error creating zero-byte file {key}: {e}")
        return False

def get_completed_file_size(bucket_name: str, key: str) -> int:
    """Get the size of a completed file in S3
    
    Args:
        bucket_name: The S3 bucket name
        key: The S3 object key
        
    Returns:
        The file size in bytes, or 0 if file doesn't exist or error occurs
    """
    try:
        if not bucket_name or not key:
            logger.warning(f"Invalid parameters for get_completed_file_size: bucket_name='{bucket_name}', key='{key}'")
            return 0
            
        head_response = s3.head_object(Bucket=bucket_name, Key=key)
        file_size = head_response.get('ContentLength')
        
        if file_size is None:
            logger.warning(f"ContentLength is None for file {key}, defaulting to 0")
            return 0
            
        return file_size
        
    except ClientError as e:
        error_code = e.response.get('Error', {}).get('Code', 'Unknown')
        if error_code == 'NoSuchKey':
            logger.warning(f"File {key} not found in bucket {bucket_name}")
        elif error_code == 'NoSuchBucket':
            logger.warning(f"Bucket {bucket_name} not found")
        else:
            logger.warning(f"AWS ClientError getting file size for {key}: {error_code} - {e.response.get('Error', {}).get('Message', str(e))}")
        return 0
    except Exception as e:
        logger.warning(f"Unexpected error getting file size for {key}: {e}")
        return 0

def should_process_asynchronously(file_size: int) -> bool:
    """Determine if file should be processed asynchronously based on size
    
    Args:
        file_size: The file size in bytes
        
    Returns:
        True if file should be processed asynchronously, False otherwise
    """
    try:
        # Validate file_size parameter
        if file_size is None:
            logger.warning("File size is None, defaulting to synchronous processing")
            return False
            
        if not isinstance(file_size, (int, float)):
            logger.warning(f"File size is not a number ({type(file_size)}), defaulting to synchronous processing")
            return False
            
        if file_size < 0:
            logger.warning(f"File size is negative ({file_size}), defaulting to synchronous processing")
            return False
            
        # Check against threshold
        return file_size > LARGE_FILE_THRESHOLD_BYTES
        
    except Exception as e:
        logger.warning(f"Error in should_process_asynchronously: {e}")
        # Default to synchronous processing on any error
        return False

def queue_large_file_for_processing(file_info: dict, sqs_queue_url: str) -> bool:
    """Queue a large file for asynchronous processing
    
    Args:
        file_info: Dictionary containing file processing information
        sqs_queue_url: The SQS queue URL for large file processing
        
    Returns:
        True if successfully queued, False otherwise
    """
    try:
        if not sqs_queue_url:
            logger.warning("Large file processing queue URL not configured")
            return False
            
        # Validate required file info fields
        required_fields = ['relativeKey', 'uploadIdS3', 'tempS3Key', 'finalS3Key', 'bucketName', 'databaseId', 'assetId', 'uploadId', 'uploadType']
        for field in required_fields:
            if field not in file_info:
                logger.error(f"Missing required field '{field}' in file_info for SQS message")
                return False
        
        # Create SQS message payload
        message_body = {
            "fileInfo": file_info
        }
        
        # Send message to SQS queue with retry handling
        try:
            response = sqs.send_message(
                QueueUrl=sqs_queue_url,
                MessageBody=json.dumps(message_body)
            )
            
            message_id = response.get('MessageId')
            if not message_id:
                logger.error(f"SQS send_message returned no MessageId for file {file_info.get('relativeKey')}")
                return False
                
            logger.info(f"Successfully queued large file for processing: {file_info.get('relativeKey')} (MessageId: {message_id})")
            return True
            
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            error_message = e.response.get('Error', {}).get('Message', str(e))
            logger.error(f"AWS ClientError queuing file {file_info.get('relativeKey')} to SQS: {error_code} - {error_message}")
            return False
        except Exception as e:
            logger.error(f"Unexpected error queuing file {file_info.get('relativeKey')} to SQS: {e}")
            return False
        
    except Exception as e:
        logger.exception(f"Error in queue_large_file_for_processing for file {file_info.get('relativeKey', 'unknown')}: {e}")
        return False


def accepted_asynchronously(file_results) -> bool:
    """True when any file was accepted for asynchronous ingestion (queued for the large-file consumer
    or handed to a copy job). Such a file is not in successful_files, which holds only the files this
    function copies itself, so a completion must not be failed for lacking those."""
    return any(result.success and result.largeFileAsynchronousHandling for result in file_results)


def landed_synchronously(file_results) -> bool:
    """True when any file was copied into the asset by this function. Asynchronously ingested files
    update the asset type and notify subscribers once they land."""
    return any(result.success and not result.largeFileAsynchronousHandling for result in file_results)


def counted_upload_key(file_results):
    """The relative key of a file this completion stored itself that can count as an upload, or None
    when there is none. A file accepted for asynchronous ingestion counts where it lands, and a preview
    companion file (`.previewFile.` in its path) never counts, whatever the upload type."""
    for result in file_results:
        if result.success and not result.largeFileAsynchronousHandling and not is_preview_file(result.relativeKey):
            return result.relativeKey
    return None


def claim_usage_count(uploadId, assetId) -> bool:
    """Claim the usage count of an upload id: True for the first completion that counts, False for a
    repeat (a `completed_with_errors` upload completed again, or a retry after an error that followed
    the count). The claim is a conditional write on the upload record, so it is made once per upload id.
    Best effort: a failure other than "already claimed" counts rather than risks losing the upload."""
    try:
        asset_upload_table.update_item(
            Key={'uploadId': uploadId, 'assetId': assetId},
            UpdateExpression="SET usageCountedAt = :t",
            ConditionExpression="attribute_exists(uploadId) AND attribute_not_exists(usageCountedAt)",
            ExpressionAttributeValues={':t': utc_now().isoformat()})
        return True
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            return False
        logger.warning(f"Usage count claim failed ({type(e).__name__}); counting the upload")
        return True
    except Exception as e:
        logger.warning(f"Usage count claim failed ({type(e).__name__}); counting the upload")
        return True


_copy_jobs_table = None


def copy_jobs_table():
    """The large object copy jobs table, resolved on first use (only workflow output ingestion
    needs it)."""
    global _copy_jobs_table
    if _copy_jobs_table is None:
        _copy_jobs_table = dynamodb.Table(get_table_name(ResourceKeys.LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE))
    return _copy_jobs_table


def start_output_copy_job(file_info: dict, head_response: dict, change_metadata: dict, batch_id: str,
                          workflow_database_id: str) -> str:
    """Start the large object copy job that ingests one workflow output file and return its job id.

    The job carries the final object's complete user metadata (asset identity plus the workflow
    change provenance the synchronous path stamps) and the staged object's pinned version and ETag,
    so the engine sets everything once, on the final object, and a source that changes during the
    copy fails it instead of producing a mixed object. Raises when the job cannot be started."""
    job = loc.build_job(
        kind=loc.KIND_WORKFLOW_OUTPUT,
        source={
            "bucket": file_info["sourceBucketName"],
            "key": file_info["tempS3Key"],
            "region": file_info.get("sourceBucketRegion") or "",
            "versionId": head_response.get("VersionId") or "",
            "etag": head_response.get("ETag") or "",
            "size": int(head_response.get("ContentLength", 0) or 0),
        },
        dest={
            "bucket": file_info["bucketName"],
            "key": file_info["finalS3Key"],
            "region": file_info.get("bucketRegion") or "",
        },
        metadata={
            DATABASE_ID_METADATA_KEY: file_info["databaseId"],
            ASSET_ID_METADATA_KEY: file_info["assetId"],
            **(change_metadata or {}),
        },
        content_headers={},
        database_id=file_info["databaseId"],
        asset_id=file_info["assetId"],
        upload_id=file_info["uploadId"],
        upload_type=file_info["uploadType"],
        # The output step keys its outputs, and the job id that makes a repeated start a no-op, by the
        # path without its leading '/', which it sends on the wire to mark a path in the asset
        relative_key=file_info["relativeKey"].lstrip("/"),
        change_user_id=file_info.get("changeUserId"),
        scope_id=batch_id,
        workflow_id=file_info.get("workflowId") or "",
        workflow_execution_id=file_info.get("workflowExecutionId") or "",
        workflow_database_id=workflow_database_id or "",
        batch_id=batch_id,
        delete_source_on_success=True,
    )
    # A throttle or the deploy window's AccessDenied is waited out briefly (the caller is an API
    # completion or the output step's cross-call; #1123 L1).
    loc.start_copy_job(copy_jobs_table(), sfn_client, loc.state_machine_arn(), job,
                       max_wait_seconds=loc.API_CALLER_WAIT_SECONDS)
    return job["jobId"]

def calculate_total_file_size_from_parts(bucket_name: str, key: str, upload_id: str, expected_parts: list,
                                         raise_errors: bool = False) -> tuple:
    """Calculate total file size by listing parts of an incomplete multipart upload
    
    Args:
        bucket_name: The S3 bucket name
        key: The S3 object key
        upload_id: The multipart upload ID
        expected_parts: List of expected part objects with PartNumber and ETag
        raise_errors: Raise a failed read's exception instead of logging it and returning it as the
            error message, for a caller that decides how to log it
        
    Returns:
        Tuple of (total_size, success, error_message)
    """
    try:
        # ListParts returns at most 1,000 parts per call, so page with PartNumberMarker
        uploaded_parts = []
        list_parts_kwargs = {
            'Bucket': bucket_name,
            'Key': key,
            'UploadId': upload_id
        }
        while True:
            list_parts_response = s3.list_parts(**list_parts_kwargs)
            uploaded_parts.extend(list_parts_response.get('Parts', []))
            if not list_parts_response.get('IsTruncated'):
                break
            list_parts_kwargs['PartNumberMarker'] = list_parts_response['NextPartNumberMarker']
        
        # Calculate total size from all uploaded parts
        total_file_size = 0
        
        # Verify all requested parts are uploaded and calculate size
        uploaded_part_numbers = {part['PartNumber'] for part in uploaded_parts}
        requested_part_numbers = {p.PartNumber for p in expected_parts}
        
        if uploaded_part_numbers != requested_part_numbers:
            missing_parts = requested_part_numbers - uploaded_part_numbers
            extra_parts = uploaded_part_numbers - requested_part_numbers
            error_msg = f"Part mismatch."
            if missing_parts:
                error_msg += f" Missing parts: {sorted(missing_parts)}."
            if extra_parts:
                error_msg += f" Extra parts: {sorted(extra_parts)}."
            return 0, False, error_msg
        
        # Calculate total size
        for part in uploaded_parts:
            total_file_size += part['Size']
        
        return total_file_size, True, None
        
    except Exception as e:
        if raise_errors:
            raise
        logger.exception(f"Error calculating file size from parts: {e}")
        return 0, False, f"Error verifying upload parts: {str(e)}"


def _is_no_such_upload(error) -> bool:
    return isinstance(error, ClientError) and error.response.get('Error', {}).get('Code') == 'NoSuchUpload'


def multipart_upload_exists(bucket_name: str, key: str, upload_id_s3: str) -> bool:
    """Whether the multipart upload `upload_id_s3` is open under `key`. S3 binds an upload id to the
    key it was created under, so only that key answers."""
    try:
        s3.list_parts(Bucket=bucket_name, Key=key, UploadId=upload_id_s3, MaxParts=1)
        return True
    except ClientError as e:
        if not _is_no_such_upload(e):
            logger.warning(f"Could not read multipart upload {upload_id_s3}: {e}")
        return False


def abort_staged_multipart_upload(bucket_name: str, temp_s3_key: str, upload_id_s3: str,
                                  legacy_temp_s3_key: Optional[str] = None):
    """Abort the multipart upload `upload_id_s3` of a file staged under `temp_s3_key`.

    LEGACY STAGING KEY (#1928, see common/s3PathPatterns.legacy_staged_upload_key): an upload
    initialized before per-upload staging created its multipart upload under the per-path key. When
    the upload is not open under `temp_s3_key` but is under `legacy_temp_s3_key`, the abort is sent
    there. Decided by ListParts, not by the abort's answer: S3 answers 204 to an abort of an upload
    it no longer holds open (one already completed, #1123), so an abort's answer does not say where
    the upload is. Raises what S3 raised; the callers log it and carry on."""
    key = temp_s3_key
    if (legacy_temp_s3_key and not multipart_upload_exists(bucket_name, temp_s3_key, upload_id_s3)
            and multipart_upload_exists(bucket_name, legacy_temp_s3_key, upload_id_s3)):
        logger.info(f"Multipart upload {upload_id_s3} was initialized before per-upload staging, "
                    f"so it is aborted under its per-path staging key")
        key = legacy_temp_s3_key
    s3.abort_multipart_upload(Bucket=bucket_name, Key=key, UploadId=upload_id_s3)


def locate_staged_multipart_upload(bucket_name: str, temp_s3_key: str, legacy_temp_s3_key: Optional[str],
                                   upload_id_s3: str, expected_parts: list) -> tuple:
    """The staging key of the multipart upload `upload_id_s3` and its parts' total size, as
    (key, total_size, success, error_message).

    The parts are read under the per-upload key `temp_s3_key`. Only when that read fails is
    `legacy_temp_s3_key` tried (LEGACY STAGING KEY, #1928): an upload initialized before per-upload
    staging still completes after the upgrade. The legacy key is used only when the upload's own S3
    upload id is open under it, so a file staged there by another upload is never taken for this
    one. An upload open under neither key keeps the first read's error.

    The first read's S3 error is logged at ERROR only when it stands. For an upload completed under
    the legacy key, the first read answers NoSuchUpload by design (#1971), so that error is not
    logged; any other first-read error that the legacy key then recovers is logged as a warning."""
    first_read_error = None
    try:
        total_size, success, error = calculate_total_file_size_from_parts(
            bucket_name, temp_s3_key, upload_id_s3, expected_parts, raise_errors=True)
    except Exception as e:
        first_read_error = e
        total_size, success, error = 0, False, f"Error verifying upload parts: {str(e)}"
    if success or not legacy_temp_s3_key or not multipart_upload_exists(bucket_name, legacy_temp_s3_key, upload_id_s3):
        if first_read_error is not None:
            logger.error(f"Error calculating file size from parts: {first_read_error}", exc_info=first_read_error)
        return temp_s3_key, total_size, success, error
    if first_read_error is not None and not _is_no_such_upload(first_read_error):
        logger.warning(f"Reading the parts of multipart upload {upload_id_s3} under its per-upload staging "
                       f"key failed: {first_read_error}")
    logger.info(f"Multipart upload {upload_id_s3} was initialized before per-upload staging, "
                f"so it is completed under its per-path staging key")
    total_size, success, error = calculate_total_file_size_from_parts(
        bucket_name, legacy_temp_s3_key, upload_id_s3, expected_parts)
    return legacy_temp_s3_key, total_size, success, error

#######################
# API Implementations
#######################

def initialize_upload(request_model: InitializeUploadRequestModel, claims_and_roles):
    """Initialize a multipart upload for asset files or preview"""
    assetId = request_model.assetId
    databaseId = request_model.databaseId
    uploadType = request_model.uploadType
    
    # Extract user ID and check rate limit
    user_id = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]
    
    if not check_user_rate_limit(user_id):
        # Return 429 Too Many Requests
        raise VAMSGeneralErrorResponse(f"Rate limit exceeded. Maximum {MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE} upload initializations per user per minute allowed.")
    
    # Verify asset exists
    asset = get_asset_details(databaseId, assetId)
    if not asset:
        raise VAMSGeneralErrorResponse("Asset not found")
    
    # Get database details to check file upload restrictions
    database = get_database_details(databaseId)
    if not database:
        raise VAMSGeneralErrorResponse("Database not found")
    
    allowed_extensions = database.get('restrictFileUploadsToExtensions', '')
    
    # Validate file extensions if restrictions are configured
    # Only apply to regular asset files, not asset previews or file preview files
    if allowed_extensions and allowed_extensions.strip() != "" and uploadType == "assetFile":
        for file in request_model.files:
            # Skip validation for .previewFile. files (they have their own extension restrictions)
            if not is_preview_file(file.relativeKey):
                is_valid, error_message = validate_file_extension_against_database(
                    file.relativeKey, 
                    allowed_extensions
                )
                if not is_valid:
                    raise VAMSGeneralErrorResponse(error_message)

    # Get bucket details from asset's bucketId. Fetched ahead of the per-file checks because the
    # key-length rule below reads each key as S3 will see it, which carries the bucket's asset prefix.
    bucketDetails = get_default_bucket_details(asset['bucketId'])
    bucket_name = bucketDetails['bucketName']
    baseAssetsPrefix = bucketDetails['baseAssetsPrefix']

    # Generate the upload ID ahead of the per-file checks too: each file is staged in a folder named
    # for it, and the key-length rule measures that staging key.
    uploadId = f"y{str(uuid.uuid4())}"
    # The longest final key a file uploaded into this bucket area can have: its staging key must fit
    # the S3 object key limit.
    max_upload_key_bytes = max_uploaded_file_key_bytes(baseAssetsPrefix)

    # Every remaining per-file rule is checked here, before any upload is initiated. Each reads only
    # relativeKey, file_size, uploadType and the asset's location, so none of it depends on the
    # per-file work below. Run inside that loop instead, a rejection on the second or later file leaves
    # the earlier files with multipart uploads already created in S3 and no upload record to find them
    # by, so they linger until the bucket lifecycle rule expires them.
    # The blocked-extension rule runs over every file first, so one refusal names all the refused
    # files: by the blocklist entries they match and their positions in the request, never by name.
    refusal = unsupported_file_extension_refusal(
        [file.relativeKey for file in request_model.files], unallowedFileExtension)
    if refusal:
        # Positions and blocklist entries, not the keys: payload values stay out of log lines.
        logger.warning(
            f"Upload initialization for asset {assetId} in database {databaseId} refused "
            f"{len(refusal.indexes)} of {len(request_model.files)} files for blocked extensions "
            f"{refusal.extensions} at positions {refusal.indexes}")
        raise UnsupportedFileExtensionError(refusal.message, refusal.indexes)

    temp_s3_keys = []
    file_num_parts = []
    estimated_response_bytes = UPLOAD_RESPONSE_BASE_OVERHEAD_BYTES
    for file in request_model.files:
        # Validate the extension of an asset preview and of a .previewFile. file
        if uploadType == "assetPreview" or is_preview_file(file.relativeKey):
            if not validate_preview_file_extension(file.relativeKey):
                raise VAMSGeneralErrorResponse(f"Preview files must have one of the allowed extensions: .png, .jpg, .jpeg, .svg, .gif, .webp, .bmp")

        # Validate file size for preview files
        if uploadType == "assetPreview" and file.file_size > MAX_PREVIEW_FILE_SIZE:
            raise VAMSGeneralErrorResponse(f"Preview files exceeds maximum allowed size of 5 MiB (5,242,880 bytes) per file")

        # Determine final S3 key based on upload type
        if uploadType == "assetFile":
            # Get the asset's base key from assetLocation
            asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))
            final_s3_key = normalize_s3_path(asset_base_key, file.relativeKey)
            refusal = upload_path_refusal(asset, bucket_name, asset_base_key, final_s3_key)
            if refusal:
                raise VAMSGeneralErrorResponse(refusal)
        else:  # assetPreview
            #We only want the filename and none of the path if there is a path
            filename = os.path.basename(file.relativeKey)
            final_s3_key = derive_asset_preview_prefix(bucketDetails, databaseId, assetId) + filename

        # The file is staged in this upload's own folder under the temp-uploads prefix, so a concurrent
        # upload of the same path stages elsewhere and neither completion touches the other's file.
        temp_s3_key = staged_upload_key(baseAssetsPrefix, uploadId, final_s3_key)

        # The request model bounded relativeKey; the keys S3 measures carry the asset prefix and, for
        # the temporary object, the temp-uploads prefix and the upload's folder as well, so a relativeKey
        # inside the limit can resolve to a key S3 refuses. A final key over the upload bound is refused
        # here with a message that names the bound and does not echo the key, so S3's KeyTooLongError
        # never surfaces as a 500 after an earlier file's multipart upload has already been created. The
        # staging key is checked against the S3 limit too; the two agree by construction (both derive
        # from staged_upload_key's layout).
        if (exceeds_s3_object_key_limit(final_s3_key, max_upload_key_bytes)
                or exceeds_s3_object_key_limit(temp_s3_key)):
            raise VAMSGeneralErrorResponse(upload_key_too_long_message(max_upload_key_bytes))

        num_parts = calculate_num_parts(file.file_size, file.num_parts)
        estimated_response_bytes += estimate_initialize_response_file_bytes(
            file.relativeKey, temp_s3_key, num_parts)
        temp_s3_keys.append(temp_s3_key)
        file_num_parts.append(num_parts)

    # The response carries one presigned URL per part, and each URL carries its file's key, so the
    # total-parts cap alone does not keep the response under the Lambda response limit. Refuse a
    # request whose estimated response is over the budget here, before any multipart upload exists,
    # with a message that does not echo the keys.
    if estimated_response_bytes > MAX_UPLOAD_INITIALIZE_RESPONSE_BYTES:
        raise VAMSGeneralErrorResponse("Upload request too large; split the files across several requests")

    # Additional business logic validation
    if uploadType == "assetPreview" and asset.get('previewLocation'):
        logger.info(f"Asset {assetId} already has a preview. The existing preview will be replaced.")
    
    # Calculate expiration time (7 days from now)
    now = utc_now()
    expires_at = int((now + timedelta(days=UPLOAD_EXPIRATION_DAYS)).timestamp())
    
    # The staged objects' user metadata is the same for every file. It is encoded for storage (a non-ASCII
    # asset or user ID is stored encoded) and its size checked here, before any multipart upload exists,
    # together with the final copy's (copy_s3_object: no upload id, a 32-character write token instead).
    staged_metadata = encode_metadata({
        DATABASE_ID_METADATA_KEY: databaseId,
        ASSET_ID_METADATA_KEY: assetId,
        UPLOAD_ID_METADATA_KEY: uploadId,  # Store the overall uploadId in S3 metadata
        **build_upload_change_metadata(user_id),
    })
    final_metadata = encode_metadata({
        DATABASE_ID_METADATA_KEY: databaseId,
        ASSET_ID_METADATA_KEY: assetId,
        **build_upload_change_metadata(user_id),
        VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY: uuid.uuid4().hex,
    })
    if max(user_metadata_size(staged_metadata), user_metadata_size(final_metadata)) > S3_USER_METADATA_LIMIT_BYTES:
        raise VAMSGeneralErrorResponse(METADATA_REFUSED_MESSAGE)

    # Process files
    file_responses = []
    total_parts = 0

    # Every file has already passed validation above, so no rejection can occur once the first
    # multipart upload has been created.
    for file, temp_s3_key, num_parts in zip(request_model.files, temp_s3_keys, file_num_parts):
        total_parts += num_parts
        
        # Handle zero-byte files differently - don't create them yet, just return special response
        if num_parts == 0:
            # Add to response with special uploadIdS3 to identify zero-byte files
            # Zero-byte file will be created during completion
            file_responses.append(UploadFileResponseModel(
                relativeKey=file.relativeKey,
                uploadIdS3="zero-byte",  # Special identifier for zero-byte files
                numParts=0,
                partUploadUrls=[]  # No presigned URLs needed
            ))
        else:
            # Create multipart upload in temporary location with uploadId in metadata
            try:
                resp = s3.create_multipart_upload(
                    Bucket=bucket_name,
                    Key=temp_s3_key,
                    ContentType='application/octet-stream',
                    # Grant the bucket owner full control so an object uploaded into a
                    # cross-account asset bucket is owned/readable by that account. The
                    # ACL is set on the multipart upload; completed parts inherit it.
                    ACL='bucket-owner-full-control',
                    Metadata=staged_metadata,
                )
            except ClientError as e:
                raise_if_storage_access_denied(e, "an upload initialization")
                raise
            s3_upload_id = resp['UploadId']
            
            # Generate presigned URLs for parts
            part_urls = []
            for part_number in range(1, num_parts + 1):
                url = generate_presigned_url(
                    temp_s3_key, 
                    s3_upload_id, 
                    part_number, 
                    bucket_name
                )
                part_urls.append(UploadPartModel(
                    PartNumber=part_number,
                    UploadUrl=url
                ))
            
            # Add to response
            file_responses.append(UploadFileResponseModel(
                relativeKey=file.relativeKey,
                uploadIdS3=s3_upload_id,
                numParts=num_parts,
                partUploadUrls=part_urls
            ))
    
    # Save summary upload details to DynamoDB. The relativeKeys are recorded so completion can
    # accept only the files this initialization validated and bind each submitted key to them.
    upload_record = AssetUploadTableModel(
        uploadId=uploadId,
        assetId=assetId,
        databaseId=databaseId,
        uploadType=uploadType,
        createdAt=now.isoformat(),
        expiresAt=expires_at,
        totalFiles=len(request_model.files),
        totalParts=total_parts,
        status="initialized",
        UserId=user_id,  # Include user ID for rate limiting
        files=[file.relativeKey for file in request_model.files],
        stagingLayout=UPLOAD_STAGING_LAYOUT_PER_UPLOAD,
    )
    save_upload_details(upload_record)
    
    # Return response
    return InitializeUploadResponseModel(
        uploadId=uploadId,
        files=file_responses,
        message="Upload initialized successfully"
    )

def complete_external_upload(uploadId: str, request_model: CompleteExternalUploadRequestModel, event):
    """Complete an external upload and update the asset"""
    assetId = request_model.assetId
    databaseId = request_model.databaseId
    uploadType = request_model.uploadType

    # Extract user ID for provenance
    user_id = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Extract validated workflow provenance fields from request model
    workflow_id = request_model.workflowId
    workflow_execution_id = request_model.workflowExecutionId
    change_user_id = request_model.changeUserId

    # Build change metadata: prefer workflow provenance, fallback to upload provenance
    change_metadata = build_workflow_change_metadata(change_user_id, workflow_id, workflow_execution_id)
    if not change_metadata:
        change_metadata = build_upload_change_metadata(change_user_id or user_id)

    # Get upload details from DynamoDB
    upload_details = get_upload_details(uploadId, assetId)
    
    # Verify asset exists
    asset = get_asset_details(databaseId, assetId)
    if not asset:
        raise VAMSGeneralErrorResponse("Asset not found")
    
    # Verify upload details match request
    if upload_details['assetId'] != assetId or upload_details['databaseId'] != databaseId:
        raise VAMSGeneralErrorResponse("Upload details do not match request")
        
    # Verify upload type matches
    if upload_details['uploadType'] != uploadType:
        raise VAMSGeneralErrorResponse(f"Upload type mismatch.")
    
    # Verify this is an external upload
    if not upload_details.get('isExternalUpload', False):
        raise VAMSGeneralErrorResponse("This upload was not initialized as an external upload")
    
    # Verify temporary prefix is present
    if 'temporaryPrefix' not in upload_details:
        raise VAMSGeneralErrorResponse("Missing temporary prefix in upload details")
    
    # Claim the completion: only the first call for an upload id runs it. A repeated call (a client
    # that gave up waiting and retried, a duplicate delivery) runs nothing and answers with the
    # first call's result, so the files are not processed twice in parallel and the repeat is not
    # refused for a record the first call settled.
    if not claim_external_completion(uploadId, assetId):
        return answer_repeated_external_completion(uploadId, assetId, event)
    try:
        response = _complete_claimed_external_upload(
            uploadId, request_model, event, upload_details, asset, user_id, change_metadata)
    except VAMSGeneralErrorResponse as e:
        store_external_completion_result(uploadId, assetId, 400, {'message': str(e)},
                                         status=EXTERNAL_COMPLETION_FAILED)
        raise
    except Exception:
        store_external_completion_result(uploadId, assetId, 500, {'message': 'Internal Server Error'},
                                         status=EXTERNAL_COMPLETION_FAILED)
        raise
    if isinstance(response, dict) and 'statusCode' in response and 'body' in response:
        store_external_completion_result(uploadId, assetId, response['statusCode'],
                                         json.loads(response['body']))
    else:
        store_external_completion_result(uploadId, assetId, 200,
                                         json.loads(json.dumps(response.dict(), default=str)))
    return response


def _complete_claimed_external_upload(uploadId: str, request_model: CompleteExternalUploadRequestModel,
                                      event, upload_details, asset, user_id, change_metadata):
    """The external completion once this call claimed it (complete_external_upload)."""
    assetId = request_model.assetId
    databaseId = request_model.databaseId
    uploadType = request_model.uploadType
    workflow_id = request_model.workflowId
    workflow_execution_id = request_model.workflowExecutionId
    change_user_id = request_model.changeUserId

    # Get bucket details from asset's bucketId. bucket_name is the DESTINATION (the asset's own
    # bucket). source_bucket is where the tempKey files are read from: it equals bucket_name for a
    # normal upload, but a workflow-execution completion stages its outputs in the VAMS default run
    # bucket, which can differ from the output asset's bucket. That registration is resolved here,
    # never taken from the caller.
    bucketDetails = get_default_bucket_details(asset['bucketId'])
    bucket_name = bucketDetails['bucketName']
    baseAssetsPrefix = bucketDetails['baseAssetsPrefix']
    source_registration = external_upload_source(workflow_execution_id, bucketDetails, request_model.sourceBucket)
    source_bucket = source_registration['bucketName']

    # Get database details to check file upload restrictions
    database = get_database_details(databaseId)
    if not database:
        raise VAMSGeneralErrorResponse("Database not found")

    allowed_extensions = database.get('restrictFileUploadsToExtensions', '')

    # Track file completion results
    file_results = []
    successful_files = []
    has_failures = False

    # Process each file in the request
    for file in request_model.files:
        try:
            # The object is created under a key derived from relativeKey, while the content check
            # further down inspects the staged tempKey object, so the destination name itself is
            # run through the blocklist here before anything is copied.
            if not validateUnallowedFileExtensionAndContentType(file.relativeKey, ""):
                log_file_upload(
                    event,
                    databaseId,
                    assetId,
                    file.relativeKey,
                    True,  # Upload denied
                    "File contains potentially malicious executable type",
                    {
                        "uploadId": uploadId,
                        "uploadType": uploadType
                    }
                )
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3="external",
                    success=False,
                    error="File contains a potentially malicious executable type object"
                ))
                has_failures = True
                continue

            # Validate the extension of an asset preview and of a .previewFile. file
            if uploadType == "assetPreview" or is_preview_file(file.relativeKey):
                if not validate_preview_file_extension(file.relativeKey):
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3="external",
                        success=False,
                        error=f"Preview file must have one of the allowed extensions: .png, .jpg, .jpeg, .svg, .gif, .webp, .bmp"
                    ))
                    has_failures = True
                    continue

            # Validate file extension if restrictions are configured
            # Only apply to regular asset files, not asset previews or file preview files
            if allowed_extensions and allowed_extensions.strip() != "" and uploadType == "assetFile":
                # Skip validation for .previewFile. files (they have their own extension restrictions)
                if not is_preview_file(file.relativeKey):
                    is_valid, error_message = validate_file_extension_against_database(
                        file.relativeKey, 
                        allowed_extensions
                    )
                    if not is_valid:
                        file_results.append(FileCompletionResult(
                            relativeKey=file.relativeKey,
                            uploadIdS3="external",
                            success=False,
                            error=error_message
                        ))
                        has_failures = True
                        continue
            
            # Verify the temporary key starts with the expected prefix
            if not file.tempKey.startswith(upload_details['temporaryPrefix']):
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3="external",  # External uploads don't have S3 upload IDs
                    success=False,
                    error=f"File temporary key {file.tempKey} does not start with expected prefix {upload_details['temporaryPrefix']}"
                ))
                has_failures = True
                continue
            
            # Determine final S3 key based on upload type
            if uploadType == "assetFile":
                # Get the asset's base key from assetLocation
                asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))
                if names_own_object(asset_base_key, file.relativeKey):
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3="external",  # External uploads don't have S3 upload IDs
                        success=False,
                        error=OWN_FILE_PATH_MESSAGE
                    ))
                    has_failures = True
                    continue
                final_s3_key = normalize_s3_path(asset_base_key, file.relativeKey)
                refusal = upload_path_refusal(asset, bucket_name, asset_base_key, final_s3_key)
                if refusal:
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3="external",  # External uploads don't have S3 upload IDs
                        success=False,
                        error=refusal
                    ))
                    has_failures = True
                    continue
            else:  # assetPreview
                #We only want the filename and none of the path if there is a path
                filename = os.path.basename(file.relativeKey)
                final_s3_key = derive_asset_preview_prefix(bucketDetails, databaseId, assetId) + filename
            
            # Verify the file exists in S3 (in the SOURCE bucket, which may be the run bucket).
            try:
                head_response = s3.head_object(
                    Bucket=source_bucket,
                    Key=file.tempKey
                )

                # Get file size with error handling
                file_size = 0
                try:
                    file_size = head_response.get('ContentLength', 0)
                    if file_size is None:
                        logger.warning(f"ContentLength is None for external file {file.relativeKey}, defaulting to 0")
                        file_size = 0
                except Exception as size_error:
                    logger.warning(f"Error getting file size for external file {file.relativeKey}: {size_error}")
                    # Default to 0 for unknown file sizes (will process synchronously)
                    file_size = 0
                
                # Check file size for preview files - both assetPreview type and .previewFile. files
                if (uploadType == "assetPreview" or is_preview_file(file.relativeKey)) and file_size > MAX_PREVIEW_FILE_SIZE:
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3="external",
                        success=False,
                        error=f"Preview file {file.relativeKey} exceeds maximum allowed size of 5 MiB (5,242,880 bytes)"
                    ))
                    has_failures = True
                    continue
                
                # Executable header check, before the size routing so an output handed to the large
                # object copy engine is read too.
                try:
                    executable_header = uploadHeaderIsExecutable(source_bucket, file.tempKey)
                except Exception as e:
                    logger.exception(f"Could not read the header of {file.tempKey}: {e}")
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3="external",
                        success=False,
                        error=UPLOAD_HEADER_UNREADABLE_REFUSAL
                    ))
                    has_failures = True
                    continue
                if executable_header:
                    log_file_upload(
                        event,
                        databaseId,
                        assetId,
                        file.relativeKey,
                        True,  # Upload denied
                        UPLOAD_EXECUTABLE_REFUSAL,
                        {
                            "uploadId": uploadId,
                            "uploadType": uploadType
                        }
                    )
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3="external",
                        success=False,
                        error=UPLOAD_EXECUTABLE_REFUSAL
                    ))
                    has_failures = True
                    continue

                # Check if file should be processed asynchronously based on size
                process_async = False
                try:
                    # An output this workflow run already wrote takes the synchronous path, which only
                    # removes its staged source (see destination_written_by_execution), rather than
                    # queueing a second copy.
                    process_async = should_process_asynchronously(file_size) and not (
                        destination_written_by_execution(bucket_name, final_s3_key, workflow_execution_id))
                except Exception as e:
                    logger.warning(f"Error determining if external file {file.relativeKey} should be processed asynchronously: {e}")
                    # Default to synchronous processing for unknown file sizes
                    process_async = False
                
                if process_async:
                    logger.info(f"External file {file.relativeKey} ({file_size} bytes) will be processed asynchronously")

                    # Create file info for SQS message. sourceBucketName is where the temp file is
                    # read from (may differ from the destination bucketName for workflow outputs).
                    # workflowId/workflowExecutionId carry the same change provenance the
                    # synchronous move path stamps, so the async copy resolves the identical
                    # change source.
                    file_info = {
                        "relativeKey": file.relativeKey,
                        "uploadIdS3": "external",
                        "parts": [],  # External uploads don't have parts
                        "tempS3Key": file.tempKey,
                        "finalS3Key": final_s3_key,
                        "bucketName": bucket_name,
                        # The registrations the consumer checks the two names against.
                        "bucketId": asset['bucketId'],
                        "sourceBucketId": source_registration.get('bucketId') or asset['bucketId'],
                        "bucketRegion": bucketDetails.get('bucketRegion'),
                        "sourceBucketName": source_bucket,
                        "sourceBucketRegion": (bucketDetails.get('bucketRegion')
                                               if source_bucket == bucket_name
                                               else bucket_region_for_name(source_bucket)),
                        "databaseId": databaseId,
                        "assetId": assetId,
                        "uploadId": uploadId,
                        "uploadType": uploadType,
                        "changeUserId": change_user_id or user_id,
                        "workflowId": workflow_id,
                        "workflowExecutionId": workflow_execution_id
                    }

                    # A workflow output whose caller waits on an ingestion batch is copied by the
                    # large object copy engine, which has no time limit and resumes after a
                    # failure. There is no synchronous fallback: a file this size does not fit a
                    # copy inside this function, so a job that cannot be started fails the file.
                    if request_model.ingestionBatchId:
                        try:
                            job_id = start_output_copy_job(
                                file_info, head_response, change_metadata,
                                request_model.ingestionBatchId, request_model.workflowDatabaseId)
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3="external",
                                success=True,
                                largeFileAsynchronousHandling=True,
                                ingestionJobId=job_id,
                            ))
                            logger.info(f"Large external file {file.relativeKey} handed to copy job {job_id}")
                        except Exception as e:
                            logger.exception(f"Could not start the copy job for {file.relativeKey}: {e}")
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3="external",
                                success=False,
                                error=loc.REASON_START_FAILED,
                            ))
                            has_failures = True
                        continue

                    # Track the file before it is queued, so an outcome the consumer records while
                    # this completion still runs is kept.
                    uploadStatus.track_async_file(asset_upload_table, uploadId, assetId, file.relativeKey)

                    # Try to queue the file for asynchronous processing with comprehensive error handling
                    try:
                        if queue_large_file_for_processing(file_info, large_file_processing_queue_url):
                            # Successfully queued - mark as successful with async flag
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3="external",
                                success=True,
                                largeFileAsynchronousHandling=True
                            ))
                            logger.info(f"Large external file {file.relativeKey} queued for asynchronous processing")
                            continue
                        else:
                            # Failed to queue - fall back to synchronous processing
                            logger.warning(f"Failed to queue large external file {file.relativeKey}, falling back to synchronous processing")
                            uploadStatus.untrack_async_file(asset_upload_table, uploadId, assetId, file.relativeKey)
                            process_async = False
                    except Exception as e:
                        # SQS queuing error - fall back to synchronous processing
                        logger.warning(f"Error queuing large external file {file.relativeKey} for asynchronous processing: {e}")
                        logger.info(f"Falling back to synchronous processing for external file {file.relativeKey}")
                        uploadStatus.untrack_async_file(asset_upload_table, uploadId, assetId, file.relativeKey)
                        process_async = False
                
            except Exception as e:
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3="external",
                    success=False,
                    error=f"File not found in S3."
                ))
                has_failures = True
                continue
            
            # Validate file content type (the temp file is in the source bucket).
            if not validateS3AssetExtensionsAndContentType(source_bucket, file.tempKey):
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3="external",
                    success=False,
                    error="File contains a potentially malicious executable type object"
                ))
                has_failures = True
                continue
                
            # Check if this is a preview file in an assetFile upload
            if uploadType == "assetFile" and is_preview_file(file.relativeKey):
                # Get the base file path
                base_file_path = get_base_file_path(file.relativeKey)
                base_file_key = normalize_s3_path(asset_base_key, base_file_path)
                
                # Check if the base file exists in the current request
                base_file_in_request = False
                for other_file in request_model.files:
                    if other_file.relativeKey == base_file_path:
                        base_file_in_request = True
                        break
                
                # If not in the current request, check if it exists in S3
                if not base_file_in_request:
                    try:
                        s3.head_object(Bucket=bucket_name, Key=base_file_key)
                    except ClientError as e:
                        # head_object reports a missing key as '404'; 'NoSuchKey' is what get_object
                        # raises (measured against S3). Matching 'NoSuchKey' alone made this branch
                        # unreachable, so a genuinely missing base file took the generic
                        # "Error verifying base file" path and the accurate message naming the missing
                        # file was never emitted.
                        if e.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
                            # Base file doesn't exist in S3 or in the current request
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3="external",
                                success=False,
                                error=f"Base file {base_file_path} does not exist for preview file {file.relativeKey}"
                            ))
                            logger.warning(f"Preview file {file.relativeKey} is missing its base file {base_file_path}")
                            has_failures = True
                            continue
                        else:
                            # Other error occurred, log and conservatively reject the file
                            logger.warning(f"Error checking if base file {base_file_key} exists: {e}")
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3="external",
                                success=False,
                                error=f"Error verifying base file for preview file {file.relativeKey}"
                            ))
                            has_failures = True
                            continue
            
            # Create a file_detail dictionary with the information we need
            file_detail = {
                'relativeKey': file.relativeKey,
                'temp_s3_key': file.tempKey,
                'final_s3_key': final_s3_key,
                'uploadIdS3': "external",
                'source_head': head_response
            }
            
            # Add to successful files list
            successful_files.append(file_detail)
            file_results.append(FileCompletionResult(
                relativeKey=file.relativeKey,
                uploadIdS3="external",
                success=True,
                largeFileAsynchronousHandling=False
            ))
            
        except Exception as e:
            logger.exception(f"Error processing external file {file.relativeKey}: {e}")
            file_results.append(FileCompletionResult(
                relativeKey=file.relativeKey,
                uploadIdS3="external",
                success=False,
                error=str(e)
            ))
            has_failures = True
    
    # Files accepted for asynchronous ingestion (queued, or handed to a copy job) count as accepted
    # here, so a completion whose every file is over the async threshold is not reported as failed
    # while its files land.
    has_async_accepted = accepted_asynchronously(file_results)

    # If no files were successfully uploaded, return error
    if not successful_files and not has_async_accepted:
        record_external_completion_status(uploadId, assetId, file_results, True)
        # Check if any file has largeFileAsynchronousHandling=true
        has_async_files = any(result.largeFileAsynchronousHandling for result in file_results)
        return CompleteUploadResponseModel(
            message="No files were successfully uploaded",
            uploadId=uploadId,
            assetId=assetId,
            fileResults=file_results,
            overallSuccess=False,
            largeFileAsynchronousHandling=has_async_files
        )
    
    # Only for assetFile uploads, validate that .previewFile. files have corresponding base files
    if uploadType == "assetFile" and successful_files:
        asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))
        
        # Check if there are any .previewFile. files in the successful files
        preview_files = [file_detail for file_detail in successful_files if is_preview_file(file_detail['relativeKey'])]
        
        if preview_files:
            # Create a list of file details for validation
            files_for_validation = [{'relativeKey': file_detail['relativeKey']} for file_detail in successful_files]
            
            # Validate preview files have base files
            is_valid, error_message, invalid_files = validate_preview_files_with_base_files(
                files_for_validation, 
                asset_base_key, 
                bucket_name
            )
            
            if not is_valid:
                # Mark invalid files as failed
                for file_detail in successful_files[:]:
                    if file_detail['relativeKey'] in invalid_files:
                        # Delete the staged temporary file (it lives in the source bucket)
                        delete_s3_object(source_bucket, file_detail['temp_s3_key'])

                        # Update file result
                        for result in file_results:
                            if result.relativeKey == file_detail['relativeKey'] and result.success:
                                result.success = False
                                result.error = f"Base file does not exist for preview file {file_detail['relativeKey']}"
                                has_failures = True
                        
                        # Remove from successful files
                        successful_files.remove(file_detail)
                
                # If no files remain successful, return error
                if not successful_files and not has_async_accepted:
                    record_external_completion_status(uploadId, assetId, file_results, True)
                    # Check if any file has largeFileAsynchronousHandling=true
                    has_async_files = any(result.largeFileAsynchronousHandling for result in file_results)
                    return CompleteUploadResponseModel(
                        message="No files were successfully uploaded",
                        uploadId=uploadId,
                        assetId=assetId,
                        fileResults=file_results,
                        overallSuccess=False,
                        largeFileAsynchronousHandling=has_async_files
                    )
    
            # Copy successful files from temporary to final location.
    # Each file's move (optional preview cleanup + copy + temp delete) is an
    # independent, order-independent set of S3 calls, so run them in parallel to
    # keep multi-file completions within the Lambda runtime. The pure S3 work is
    # threaded; result-list mutation is applied single-threaded afterward.
    def _move_one_file(file_detail):
        """Move a completed upload from temp to final. Returns (relativeKey, success)."""
        try:
            # A retried workflow end-state step can hand over an output this run already wrote (its
            # copy landed, its staged source was not yet deleted): finish that move without a second
            # version. Checked before the preview clean-up below, which would delete that output.
            if destination_written_by_execution(bucket_name, file_detail['final_s3_key'], workflow_execution_id):
                logger.info(f"{file_detail['final_s3_key']} already written by this workflow execution; "
                            "removing the staged source only")
                delete_s3_object(source_bucket, file_detail['temp_s3_key'])
                return file_detail['relativeKey'], True, current_version_id(bucket_name, file_detail['final_s3_key'])

            logger.info(f"Copying file from {file_detail['temp_s3_key']} to {file_detail['final_s3_key']}")

            # If this is a preview file in an assetFile upload, delete any existing preview files for
            # the base file, except the key the copy below overwrites
            if uploadType == "assetFile" and is_preview_file(file_detail['relativeKey']):
                base_file_path = get_base_file_path(file_detail['relativeKey'])
                base_file_key = normalize_s3_path(asset_base_key, base_file_path)
                deleted_files = delete_existing_preview_files(
                    bucket_name, base_file_key, keep=file_detail['final_s3_key'],
                    marker_history={'databaseId': databaseId, 'assetId': assetId, 'location': asset_base_key,
                                    'changeMetadata': change_metadata})
                if deleted_files:
                    logger.info(f"Deleted {len(deleted_files)} existing preview files for {base_file_path}")

            reset_landed_copy_version()
            copy_success = copy_s3_object(
                source_bucket,
                file_detail['temp_s3_key'],
                bucket_name,
                file_detail['final_s3_key'],
                databaseId,
                assetId,
                extra_metadata=change_metadata,
                source_head=file_detail.get('source_head')
            )

            if not copy_success:
                logger.error(f"Failed to copy file from {file_detail['temp_s3_key']} to {file_detail['final_s3_key']}")
                return file_detail['relativeKey'], False, None
            landed_version = landed_copy_version()

            # Delete the temporary source file after a successful copy (in the source bucket).
            delete_s3_object(source_bucket, file_detail['temp_s3_key'])
            return file_detail['relativeKey'], True, landed_version
        except Exception as e:
            logger.exception(f"Error moving file {file_detail['relativeKey']} to final location: {e}")
            return file_detail['relativeKey'], False, None

    if successful_files:
        max_workers = min(MAX_PARALLEL_S3_WORKERS, len(successful_files))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            move_results = list(executor.map(_move_one_file, successful_files))

        # Apply copy failures to the result list single-threaded (no shared-state races).
        failed_keys = {rel_key for rel_key, ok, _version in move_results if not ok}
        # The asset-file version each file landed as (absent = unknown), for the workflow output record.
        landed_versions = {rel_key: version for rel_key, ok, version in move_results if ok and version}
        for result in file_results:
            if result.success and landed_versions.get(result.relativeKey):
                result.versionId = landed_versions[result.relativeKey]
        if failed_keys:
            for result in file_results:
                if result.relativeKey in failed_keys and result.success:
                    result.success = False
                    result.error = "Failed to copy file to final location"
                    has_failures = True
    
    # Update asset record based on upload type. Only files that landed here count: a file ingested
    # asynchronously updates the asset type and notifies subscribers once it lands.
    if uploadType == "assetFile" and landed_synchronously(file_results):
        # Determine asset type using the asset's bucket and key location
        nested = nested_locations_for_asset_type(asset_table, asset, bucket_name, asset_base_key,
                                                 asset_table_name=asset_storage_table_name)
        assetType = determine_asset_type(assetId, bucket_name, asset_base_key, nested=nested)
        logger.info(f"Asset type determined for asset {assetId}: {assetType}")
        
        
        # Update asset type - ensure we're not overriding with None
        if assetType:
            asset['assetType'] = assetType
        elif 'assetType' not in asset or not asset.get('assetType'):
            asset['assetType'] = 'none'
        # If asset already has a type and assetType is None, keep the existing type
        
        # Save updated asset
        update_asset_attributes(databaseId, assetId, {'assetType': asset['assetType']},
                                workflow_execution_id=workflow_execution_id)
        
        # Send notification to subscribers
        send_subscription_email(databaseId, assetId)
        
    elif uploadType == "assetPreview" and file_results[0].success:
        # Find the successful preview file
        successful_preview = next((f for f in successful_files if f['relativeKey'] == file_results[0].relativeKey), None)
        if successful_preview:
            # Update asset with preview location
            asset['previewLocation'] = {
                'Key': successful_preview['final_s3_key']
            }
            
            # Save updated asset
            update_asset_attributes(databaseId, assetId, {'previewLocation': asset['previewLocation']},
                                    workflow_execution_id=workflow_execution_id)
    
    # Usage metrics: one upload action for a user's external completion; workflow outputs (a workflow
    # or execution id) are never counted. Files accepted for asynchronous ingestion count where they land.
    counted_key = counted_upload_key(file_results)
    if counted_key is not None:
        record_upload(databaseId, assetId, user_id, workflow_execution_id=workflow_execution_id,
                      workflow_id=workflow_id, upload_type=uploadType, relative_key=counted_key)

    # Update upload status in DynamoDB
    record_external_completion_status(uploadId, assetId, file_results, has_failures)
    
    # Check if all files failed
    all_files_failed = all(not result.success for result in file_results)
    
    # Check if any file has largeFileAsynchronousHandling=true
    has_async_files = any(result.largeFileAsynchronousHandling for result in file_results)
    
    # Create response model
    response = CompleteUploadResponseModel(
        message="External upload completed" + (" with some failures" if has_failures else " successfully"),
        uploadId=uploadId,
        assetId=assetId,
        assetType=asset.get('assetType'),
        fileResults=file_results,
        overallSuccess=not has_failures,
        largeFileAsynchronousHandling=has_async_files
    )
    
    # AUDIT LOG: Upload completed - log all successful files
    if successful_files:
        successful_file_paths = [f['relativeKey'] for f in successful_files]
        log_file_upload(
            event,
            databaseId,
            assetId,
            ", ".join(successful_file_paths),
            False,  # Not denied
            None,
            {
                "uploadId": uploadId,
                "uploadType": uploadType,
                "status": "completed",
                "successfulFiles": len(successful_files),
                "totalFiles": len(request_model.files),
                "hasFailures": has_failures
            }
        )
    
    # Return 409 status if all files failed, otherwise return 200
    if all_files_failed:
        return general_error(status_code=409, body=response.dict(), event=event)
    else:
        return response

def complete_upload(uploadId: str, request_model: CompleteUploadRequestModel, event):
    """Complete a multipart upload and update the asset"""
    assetId = request_model.assetId
    databaseId = request_model.databaseId
    uploadType = request_model.uploadType

    # Extract user ID for provenance
    user_id = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Get upload details from DynamoDB (just for basic validation)
    upload_details = get_upload_details(uploadId, assetId)
    
    # Verify asset exists
    asset = get_asset_details(databaseId, assetId)
    if not asset:
        raise VAMSGeneralErrorResponse("Asset not found")
    
    # Refuse a record that does not belong to this request, was initialized for another upload
    # type, is past its expiresAt, or is an external (workflow-output) record (see
    # common/assetUploads.py, shared with the ingest-asset complete stage). The expiry check is
    # also what bounds a record saved before the initialized file list was stored (no 'files'
    # attribute): it is completable without the membership check only until it expires. External
    # records carry no initialized file list by design and must only be completed by the internal
    # route that reads the staged tempKeys, the mirror of the check complete_external_upload makes.
    refusal = completion_refusal(upload_details, databaseId, assetId, uploadType)
    if refusal:
        if refusal.audited:
            deny_upload_completion(event, databaseId, assetId, uploadId, uploadType,
                                   request_model.files, refusal.reason)
        raise VAMSGeneralErrorResponse(refusal.reason)

    # A record kept to report its asynchronously ingested files has been completed already. Files are
    # tracked while a completion runs, before it marks the record, so only a record marked kept
    # (processing_async, or settled from it) with tracked files counts.
    if upload_details.get('asyncFiles') and upload_details.get('status') in (
            uploadStatus.STATUS_PROCESSING_ASYNC, uploadStatus.STATUS_COMPLETED,
            uploadStatus.STATUS_COMPLETED_WITH_ERRORS):
        deny_upload_completion(event, databaseId, assetId, uploadId, uploadType,
                               request_model.files, "Upload has already been completed.")
    
    # Update upload status in DynamoDB
    try:
        # Use both uploadId and assetId as the key
        asset_upload_table.update_item(
            Key={
                'uploadId': uploadId,
                'assetId': assetId
            },
            UpdateExpression="SET #status = :status",
            ExpressionAttributeNames={'#status': 'status'},
            ExpressionAttributeValues={':status': 'processing'}
        )
    except Exception as e:
        logger.warning(f"Failed to update upload status: {e}")

    # Get bucket details from asset's bucketId
    bucketDetails = get_default_bucket_details(asset['bucketId'])
    bucket_name = bucketDetails['bucketName']
    baseAssetsPrefix = bucketDetails['baseAssetsPrefix']
    
    # Get database details to check file upload restrictions
    database = get_database_details(databaseId)
    if not database:
        raise VAMSGeneralErrorResponse("Database not found")
    
    allowed_extensions = database.get('restrictFileUploadsToExtensions', '')
    
    # Files recorded at initialization; None for a record that predates the list (see helper).
    initialized_keys = get_initialized_file_keys(upload_details, uploadId)
    
    # Track file completion results
    file_results = []
    successful_files = []
    has_failures = False
    
    # Complete multipart uploads for each file
    for file in request_model.files:
        try:
            # Accept only files this upload was initialized with. Initialization validated every
            # recorded key, so a key outside the set has passed no check; nothing in S3 is touched
            # for it because no upload was created under this uploadId for that key.
            if initialized_keys is not None and file.relativeKey not in initialized_keys:
                log_file_upload(
                    event,
                    databaseId,
                    assetId,
                    file.relativeKey,
                    True,  # Upload denied
                    "File was not part of the initialized upload",
                    {
                        "uploadId": uploadId,
                        "uploadType": uploadType
                    }
                )
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error="File was not part of the initialized upload"
                ))
                has_failures = True
                continue

            # Validate file extension if restrictions are configured
            # Only apply to regular asset files, not asset previews or file preview files
            if allowed_extensions and allowed_extensions.strip() != "" and uploadType == "assetFile":
                # Skip validation for .previewFile. files (they have their own extension restrictions)
                if not is_preview_file(file.relativeKey):
                    is_valid, error_message = validate_file_extension_against_database(
                        file.relativeKey, 
                        allowed_extensions
                    )
                    if not is_valid:
                        # Mark this file as failed
                        file_results.append(FileCompletionResult(
                            relativeKey=file.relativeKey,
                            uploadIdS3=file.uploadIdS3,
                            success=False,
                            error=error_message
                        ))
                        has_failures = True
                        
                        # Abort the multipart upload if it exists
                        if file.uploadIdS3 != "zero-byte":
                            try:
                                # Construct temp key to abort the upload
                                asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))
                                final_s3_key = normalize_s3_path(asset_base_key, file.relativeKey)
                                temp_s3_key = staged_upload_key(baseAssetsPrefix, uploadId, final_s3_key)
                                
                                abort_staged_multipart_upload(
                                    bucket_name, temp_s3_key, file.uploadIdS3,
                                    legacy_staging_key_for(upload_details, baseAssetsPrefix, final_s3_key))
                            except Exception as abort_error:
                                logger.warning(f"Error aborting multipart upload for invalid extension: {abort_error}")
                        continue
            
            # Construct the temporary S3 key directly (same logic as initialization)
            if uploadType == "assetFile":
                # Get the asset's base key from assetLocation
                asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))
                final_s3_key = normalize_s3_path(asset_base_key, file.relativeKey)
                refusal = upload_path_refusal(asset, bucket_name, asset_base_key, final_s3_key)
                if refusal:
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error=refusal
                    ))
                    has_failures = True
                    if file.uploadIdS3 != "zero-byte":
                        try:
                            abort_staged_multipart_upload(
                                bucket_name, staged_upload_key(baseAssetsPrefix, uploadId, final_s3_key),
                                file.uploadIdS3, legacy_staging_key_for(upload_details, baseAssetsPrefix, final_s3_key))
                        except Exception as abort_error:
                            logger.warning(f"Error aborting multipart upload for a refused path: {abort_error}")
                    continue
            else:  # assetPreview
                #We only want the filename and none of the path if there is a path
                filename = os.path.basename(file.relativeKey)
                final_s3_key = derive_asset_preview_prefix(bucketDetails, databaseId, assetId) + filename
                
            # The file's staging key in this upload's own folder (as initialization built it), and, for
            # an upload initialized before per-upload staging, the per-path key it used (LEGACY STAGING
            # KEY, #1928): a multipart upload found only under the legacy key is completed or aborted
            # there. An upload initialized since has no legacy key.
            # A zero-byte file is created by this completion, so it always uses the per-upload key.
            temp_s3_key = staged_upload_key(baseAssetsPrefix, uploadId, final_s3_key)
            legacy_temp_s3_key = legacy_staging_key_for(upload_details, baseAssetsPrefix, final_s3_key)
            
            # The branches below can create an object under final_s3_key -- the zero-byte branch
            # writes one directly, the multipart branch completes one -- so the name-level
            # blocklist and preview-extension rules run here, before any of them, on the submitted
            # name. The multipart branch additionally re-checks the completed object's content type.
            name_check_error = None
            if not validateUnallowedFileExtensionAndContentType(file.relativeKey, ""):
                name_check_error = "File contains a potentially malicious executable type object"
            elif (uploadType == "assetPreview" or is_preview_file(file.relativeKey)) \
                    and not validate_preview_file_extension(file.relativeKey):
                name_check_error = "Preview file must have one of the allowed extensions: .png, .jpg, .jpeg, .svg, .gif, .webp, .bmp"
            
            if name_check_error:
                # AUDIT LOG: upload denied on the file name before any object was created
                log_file_upload(
                    event,
                    databaseId,
                    assetId,
                    file.relativeKey,
                    True,  # Upload denied
                    name_check_error,
                    {
                        "uploadId": uploadId,
                        "uploadType": uploadType
                    }
                )
                
                # Abort the multipart upload if one exists (zero-byte files never created one)
                if file.uploadIdS3 != "zero-byte":
                    try:
                        abort_staged_multipart_upload(bucket_name, temp_s3_key, file.uploadIdS3, legacy_temp_s3_key)
                    except Exception as abort_error:
                        logger.warning(f"Error aborting multipart upload for rejected file name: {abort_error}")
                
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=name_check_error
                ))
                has_failures = True
                continue
            
            # Handle zero-byte files (identified by uploadIdS3 = "zero-byte")
            if file.uploadIdS3 == "zero-byte":
                # Create zero-byte file now during completion
                logger.info(f"Creating zero-byte file {file.relativeKey} during completion")

                if create_zero_byte_file(bucket_name, temp_s3_key, uploadId, databaseId, assetId, user_id):
                    # Create file detail for zero-byte file
                    file_detail = {
                        'relativeKey': file.relativeKey,
                        'temp_s3_key': temp_s3_key,
                        'final_s3_key': final_s3_key,
                        'uploadIdS3': file.uploadIdS3
                    }
                    
                    successful_files.append(file_detail)
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=True,
                        largeFileAsynchronousHandling=False
                    ))
                    continue
                else:
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error="Failed to create zero-byte file"
                    ))
                    has_failures = True
                    continue
            
            # Cancelled uploads (a multipart upload completed with no parts): abort the
            # multipart upload and store nothing, so an existing object at the key is untouched
            if not file.parts or len(file.parts) == 0:
                logger.info(f"No parts provided for file {file.relativeKey}, cancelling its upload")
                
                try:
                    abort_staged_multipart_upload(bucket_name, temp_s3_key, file.uploadIdS3, legacy_temp_s3_key)
                except Exception as abort_error:
                    logger.warning(f"Error aborting multipart upload for cancelled file: {abort_error}")
                
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error="Upload cancelled: no parts were provided; nothing was stored"
                ))
                has_failures = True
                continue
            
            # Regular multipart upload - first check file size before completing
            actual_parts = sorted([p.PartNumber for p in file.parts])
            
            # Check for duplicates in part numbers
            if len(actual_parts) != len(set(actual_parts)):
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=f"Duplicate part numbers provided"
                ))
                has_failures = True
                continue
            
            # Log the parts we received
            logger.info(f"Received {len(actual_parts)} parts for file {file.relativeKey}: {actual_parts}")
            
            # Calculate total file size by listing parts before completing upload. This also settles
            # the staging key: from here on temp_s3_key is the key the multipart upload is open under,
            # the legacy per-path key for an upload initialized before per-upload staging.
            temp_s3_key, total_file_size, size_calc_success, size_calc_error = locate_staged_multipart_upload(
                bucket_name, temp_s3_key, legacy_temp_s3_key, file.uploadIdS3, file.parts
            )
            legacy_temp_s3_key = None  # settled: the aborts below need no fallback
            
            if not size_calc_success:
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=size_calc_error
                ))
                has_failures = True
                continue
                
            logger.info(f"File {file.relativeKey} total size: {total_file_size} bytes")
            
            # Check file size for preview files - both assetPreview type and .previewFile. files
            if (uploadType == "assetPreview" or is_preview_file(file.relativeKey)) and total_file_size > MAX_PREVIEW_FILE_SIZE:
                # Abort the multipart upload since it exceeds the size limit
                try:
                    s3.abort_multipart_upload(
                        Bucket=bucket_name,
                        Key=temp_s3_key,
                        UploadId=file.uploadIdS3
                    )
                except Exception as abort_error:
                    logger.warning(f"Error aborting multipart upload for oversized preview file: {abort_error}")
                
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=f"Preview file exceeds maximum allowed size of 5 MiB (5,242,880 bytes)"
                ))
                has_failures = True
                continue
            
            # Check if file should be processed asynchronously based on size
            process_async = should_process_asynchronously(total_file_size)
            
            if process_async:
                logger.info(f"File {file.relativeKey} ({total_file_size} bytes) will be processed asynchronously")

                # Create file info for SQS message - DO NOT complete the multipart upload yet
                file_info = {
                    "relativeKey": file.relativeKey,
                    "uploadIdS3": file.uploadIdS3,
                    "parts": [{"PartNumber": p.PartNumber, "ETag": p.ETag} for p in file.parts],
                    "tempS3Key": temp_s3_key,
                    "finalS3Key": final_s3_key,
                    "bucketName": bucket_name,
                    # The registration the consumer checks bucketName against.
                    "bucketId": bucketDetails.get('bucketId'),
                    "bucketRegion": bucketDetails.get('bucketRegion'),
                    "databaseId": databaseId,
                    "assetId": assetId,
                    "uploadId": uploadId,
                    "uploadType": uploadType,
                    "totalFileSize": total_file_size,
                    "changeUserId": user_id
                }
                
                # Track the file before it is queued, so an outcome the consumer records while this
                # completion still runs is kept.
                uploadStatus.track_async_file(asset_upload_table, uploadId, assetId, file.relativeKey)

                # Try to queue the file for asynchronous processing
                if queue_large_file_for_processing(file_info, large_file_processing_queue_url):
                    # Successfully queued - mark as successful with async flag
                    # DO NOT add to successful_files since we haven't completed the upload yet
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=True,
                        largeFileAsynchronousHandling=True
                    ))
                    logger.info(f"Large file {file.relativeKey} queued for asynchronous processing")
                    continue
                else:
                    # Failed to queue - fall back to synchronous processing
                    logger.warning(f"Failed to queue large file {file.relativeKey}, falling back to synchronous processing")
                    uploadStatus.untrack_async_file(asset_upload_table, uploadId, assetId, file.relativeKey)
                    process_async = False
            
            # Complete multipart upload synchronously (for small files or fallback)
            try:
                s3.complete_multipart_upload(
                    Bucket=bucket_name,
                    Key=temp_s3_key,
                    UploadId=file.uploadIdS3,
                    MultipartUpload={'Parts': [{'PartNumber': p.PartNumber, 'ETag': p.ETag} for p in file.parts]}
                )
            except Exception as e:
                logger.exception(f"Error completing multipart upload for {file.relativeKey}: {e}")
                
                # Abort the multipart upload to clean up S3 resources
                try:
                    s3.abort_multipart_upload(
                        Bucket=bucket_name,
                        Key=temp_s3_key,
                        UploadId=file.uploadIdS3
                    )
                except Exception as abort_error:
                    logger.exception(f"Error aborting multipart upload: {abort_error}")
                
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=f"Error completing multipart upload."
                ))
                has_failures = True
                continue
            
            # Now verify the metadata of the completed object
            try:
                head_response = s3.head_object(
                    Bucket=bucket_name,
                    Key=temp_s3_key
                )
                
                # Extract metadata
                metadata = head_response.get('Metadata', {})
                s3_upload_id = metadata.get(UPLOAD_ID_METADATA_KEY)
                
                # Get file size with error handling
                file_size = 0
                try:
                    file_size = head_response.get('ContentLength', 0)
                    if file_size is None:
                        logger.warning(f"ContentLength is None for file {file.relativeKey}, defaulting to 0")
                        file_size = 0
                except Exception as size_error:
                    logger.warning(f"Error getting file size for {file.relativeKey}: {size_error}")
                    # Default to 0 for unknown file sizes (will process synchronously)
                    file_size = 0
                
                # Verify the uploadId matches. The staged object is under this upload's own key, so
                # another upload's id here means the object was not written by this upload's parts;
                # it is refused and deleted, which removes only this upload's staged object. (An
                # upload completed under its LEGACY per-path key is handled as before per-upload
                # staging.)
                if s3_upload_id != uploadId:
                    delete_s3_object(bucket_name, temp_s3_key)
                    
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error=f"Upload ID mismatch."
                    ))
                    has_failures = True
                    continue
                
                # Check file size for preview files - both assetPreview type and .previewFile. files
                if (uploadType == "assetPreview" or is_preview_file(file.relativeKey)) and file_size > MAX_PREVIEW_FILE_SIZE:
                    # Delete the uploaded file since it exceeds the size limit
                    delete_s3_object(bucket_name, temp_s3_key)
                    
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error=f"Preview file exceeds maximum allowed size of 5 MiB (5,242,880 bytes)"
                    ))
                    has_failures = True
                    continue
                
                # At this point, we've already completed the multipart upload synchronously
                # (large files would have been queued earlier and continued)
                
            except Exception as e:
                # Delete the uploaded file since we couldn't verify metadata
                delete_s3_object(bucket_name, temp_s3_key)
                
                logger.exception(f"Error verifying file metadata: {e}")
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=f"Error verifying file metadata."
                ))
                has_failures = True
                continue
            
            # Create a file_detail dictionary with the information we need
            file_detail = {
                'relativeKey': file.relativeKey,
                'temp_s3_key': temp_s3_key,
                'final_s3_key': final_s3_key,
                'uploadIdS3': file.uploadIdS3,
                'source_head': head_response
            }
            
            # Validate file content type
            executable_header = False
            extension_allowed = validateS3AssetExtensionsAndContentType(bucket_name, temp_s3_key)
            if extension_allowed:
                try:
                    executable_header = uploadHeaderIsExecutable(
                        bucket_name, temp_s3_key, head_response.get('ContentLength'))
                except Exception as e:
                    # A read error is not a verdict on the content: the file fails and the staged
                    # object stays, but this upload cannot be completed again (a completed
                    # multipart upload answers NoSuchUpload), so the file is uploaded again.
                    logger.exception(f"Could not read the header of {temp_s3_key}: {e}")
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error=UPLOAD_HEADER_UNREADABLE_REFUSAL
                    ))
                    has_failures = True
                    continue
            if executable_header:
                delete_s3_object(bucket_name, temp_s3_key)
                log_file_upload(
                    event,
                    databaseId,
                    assetId,
                    file.relativeKey,
                    True,  # Upload denied
                    UPLOAD_EXECUTABLE_REFUSAL,
                    {
                        "uploadId": uploadId,
                        "uploadType": uploadType
                    }
                )
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error=UPLOAD_EXECUTABLE_REFUSAL
                ))
                has_failures = True
                continue
            if not extension_allowed:
                # Delete the uploaded file
                delete_s3_object(bucket_name, temp_s3_key)
                
                # AUDIT LOG: Malicious file detected and upload denied
                log_file_upload(
                    event,
                    databaseId,
                    assetId,
                    file.relativeKey,
                    True,  # Upload denied
                    "File contains potentially malicious executable type",
                    {
                        "uploadId": uploadId,
                        "uploadType": uploadType
                    }
                )
                
                file_results.append(FileCompletionResult(
                    relativeKey=file.relativeKey,
                    uploadIdS3=file.uploadIdS3,
                    success=False,
                    error="File contains a potentially malicious executable type object"
                ))
                has_failures = True
                continue
            
            # Additional validation for preview files
            if uploadType == "assetPreview":
                # Validate preview file extension
                if not validate_preview_file_extension(file.relativeKey):
                    # Delete the uploaded file
                    delete_s3_object(bucket_name, temp_s3_key)
                    
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error=f"Preview file must have one of the allowed extensions: .png, .jpg, .jpeg, .svg, .gif, .webp, .bmp"
                    ))
                    has_failures = True
                    continue
            
            # Check if this is a preview file in an assetFile upload
            if uploadType == "assetFile" and is_preview_file(file.relativeKey):
                # Validate preview file extension
                if not validate_preview_file_extension(file.relativeKey):
                    # Delete the uploaded file
                    delete_s3_object(bucket_name, temp_s3_key)
                    
                    file_results.append(FileCompletionResult(
                        relativeKey=file.relativeKey,
                        uploadIdS3=file.uploadIdS3,
                        success=False,
                        error=f"Preview file must have one of the allowed extensions: .png, .jpg, .jpeg, .svg, .gif, .webp, .bmp"
                    ))
                    has_failures = True
                    continue
                
                # Get the base file path
                base_file_path = get_base_file_path(file.relativeKey)
                base_file_key = normalize_s3_path(asset_base_key, base_file_path)
                
                # Check if the base file exists in the current request
                base_file_in_request = False
                for other_file in request_model.files:
                    if other_file.relativeKey == base_file_path:
                        base_file_in_request = True
                        break
                
                # If not in the current request, check if it exists in S3
                if not base_file_in_request:
                    try:
                        s3.head_object(Bucket=bucket_name, Key=base_file_key)
                    except ClientError as e:
                        # head_object reports a missing key as '404'; 'NoSuchKey' is what get_object
                        # raises (measured against S3). Matching 'NoSuchKey' alone made this branch
                        # unreachable, so a genuinely missing base file took the generic
                        # "Error verifying base file" path and the accurate message naming the missing
                        # file was never emitted.
                        if e.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
                            # Base file doesn't exist in S3 or in the current request
                            # Delete the uploaded file
                            delete_s3_object(bucket_name, temp_s3_key)
                            
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3=file.uploadIdS3,
                                success=False,
                                error=f"Base files does not exist for all preview files"
                            ))
                            logger.warning(f"Preview file {file.relativeKey} is missing its base file {base_file_path}")
                            has_failures = True
                            continue
                        else:
                            # Other error occurred, log and conservatively reject the file
                            logger.warning(f"Error checking if base file {base_file_key} exists: {e}")
                            delete_s3_object(bucket_name, temp_s3_key)
                            
                            file_results.append(FileCompletionResult(
                                relativeKey=file.relativeKey,
                                uploadIdS3=file.uploadIdS3,
                                success=False,
                                error=f"Error verifying base file for preview file"
                            ))
                            has_failures = True
                            continue
            
            # Add to successful files list
            successful_files.append(file_detail)
            file_results.append(FileCompletionResult(
                relativeKey=file.relativeKey,
                uploadIdS3=file.uploadIdS3,
                success=True,
                largeFileAsynchronousHandling=False
            ))
            
        except Exception as e:
            logger.exception(f"Error completing multipart upload for {file.relativeKey}: {e}")
            
            # Abort the multipart upload to clean up S3 resources (temp_s3_key is defined in the outer
            # try block; legacy_temp_s3_key is None once the staging key was settled)
            try:
                abort_staged_multipart_upload(bucket_name, temp_s3_key, file.uploadIdS3, legacy_temp_s3_key)
            except Exception as abort_error:
                logger.exception(f"Error aborting multipart upload: {abort_error}")
            
            file_results.append(FileCompletionResult(
                relativeKey=file.relativeKey,
                uploadIdS3=file.uploadIdS3,
                success=False,
                error=str(e)
            ))
            has_failures = True
    
    # Files queued for asynchronous processing count as accepted: a completion whose every file is
    # over the async threshold is not reported as failed while its files land.
    has_async_accepted = accepted_asynchronously(file_results)

    # If no files were successfully uploaded, return error
    if not successful_files and not has_async_accepted:
        delete_upload_details(uploadId, assetId)
        # Check if any file has largeFileAsynchronousHandling=true
        has_async_files = any(result.largeFileAsynchronousHandling for result in file_results)
        return CompleteUploadResponseModel(
            message="No files were successfully uploaded",
            uploadId=uploadId,
            assetId=assetId,
            fileResults=file_results,
            overallSuccess=False,
            largeFileAsynchronousHandling=has_async_files
        )
    
    # Get the asset's specified bucket and key location
    asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))
    
    # Only for assetFile uploads, validate that .previewFile. files have corresponding base files
    if uploadType == "assetFile":
        # Check if there are any .previewFile. files in the successful files
        preview_files = [file_detail for file_detail in successful_files if is_preview_file(file_detail['relativeKey'])]
        
        if preview_files:
            # Create a list of file details for validation
            files_for_validation = [{'relativeKey': file_detail['relativeKey']} for file_detail in successful_files]
            
            # Validate preview files have base files
            is_valid, error_message, invalid_files = validate_preview_files_with_base_files(
                files_for_validation, 
                asset_base_key, 
                bucket_name
            )
            
            if not is_valid:
                # Mark invalid files as failed
                for file_detail in successful_files[:]:
                    if file_detail['relativeKey'] in invalid_files:
                        # Delete the uploaded file
                        delete_s3_object(bucket_name, file_detail['temp_s3_key'])
                        
                        # Update file result
                        for result in file_results:
                            if result.relativeKey == file_detail['relativeKey'] and result.success:
                                result.success = False
                                result.error = f"Base files does not exist for all preview files"
                                has_failures = True
                        
                        # Remove from successful files
                        successful_files.remove(file_detail)
                
                # If no files remain successful, return error
                if not successful_files and not has_async_accepted:
                    delete_upload_details(uploadId, assetId)
                    # Check if any file has largeFileAsynchronousHandling=true
                    has_async_files = any(result.largeFileAsynchronousHandling for result in file_results)
                    return CompleteUploadResponseModel(
                        message="No files were successfully uploaded",
                        uploadId=uploadId,
                        assetId=assetId,
                        fileResults=file_results,
                        overallSuccess=False,
                        largeFileAsynchronousHandling=has_async_files
                    )
    
    # Copy successful files from temporary to final location.
    # Each file's move is independent and order-independent, so run them in
    # parallel to keep multi-file completions within the Lambda runtime. The
    # pure S3 work is threaded; result-list mutation is applied afterward.
    change_metadata = build_upload_change_metadata(user_id)

    def _move_one_file(file_detail):
        """Move a completed upload from temp to final. Returns (relativeKey, success)."""
        try:
            logger.info(f"Copying file from {file_detail['temp_s3_key']} to {file_detail['final_s3_key']}")
            copy_success = copy_s3_object(
                bucket_name,
                file_detail['temp_s3_key'],
                bucket_name,
                file_detail['final_s3_key'],
                databaseId,
                assetId,
                extra_metadata=change_metadata,
                source_head=file_detail.get('source_head')
            )
            if not copy_success:
                logger.error(f"Failed to copy file from {file_detail['temp_s3_key']} to {file_detail['final_s3_key']}")
                return file_detail['relativeKey'], False
            delete_s3_object(bucket_name, file_detail['temp_s3_key'])
            return file_detail['relativeKey'], True
        except Exception as e:
            logger.exception(f"Error moving file {file_detail['relativeKey']} to final location: {e}")
            return file_detail['relativeKey'], False

    if successful_files:
        max_workers = min(MAX_PARALLEL_S3_WORKERS, len(successful_files))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            move_results = list(executor.map(_move_one_file, successful_files))

        failed_keys = {rel_key for rel_key, ok in move_results if not ok}
        if failed_keys:
            for result in file_results:
                if result.relativeKey in failed_keys and result.success:
                    result.success = False
                    result.error = "Failed to copy file to final location"
                    has_failures = True

    # Update asset record based on upload type. A queued file updates the asset type and notifies
    # subscribers once it lands (the large-file consumer does both).
    if uploadType == "assetFile" and landed_synchronously(file_results):
        # Determine asset type using the asset's bucket and key location
        nested = nested_locations_for_asset_type(asset_table, asset, bucket_name, asset_base_key,
                                                 asset_table_name=asset_storage_table_name)
        assetType = determine_asset_type(assetId, bucket_name, asset_base_key, nested=nested)
        logger.info(f"Asset type determined for asset {assetId}: {assetType}")


        # Update asset type - ensure we're not overriding with None
        if assetType:
            asset['assetType'] = assetType
        elif 'assetType' not in asset or not asset.get('assetType'):
            asset['assetType'] = 'none'
        # If asset already has a type and assetType is None, keep the existing type
        
        # Save updated asset
        update_asset_attributes(databaseId, assetId, {'assetType': asset['assetType']})
        
        # Send notification to subscribers
        send_subscription_email(databaseId, assetId)
        
    elif uploadType == "assetPreview" and file_results[0].success:
        # Find the successful preview file
        successful_preview = next((f for f in successful_files if f['relativeKey'] == file_results[0].relativeKey), None)
        if successful_preview:
            # Update asset with preview location
            asset['previewLocation'] = {
                'Key': successful_preview['final_s3_key']
            }
            
            # Save updated asset
            update_asset_attributes(databaseId, assetId, {'previewLocation': asset['previewLocation']})
    
    # Usage metrics: one upload action per completed request that stored a file here. Files queued for
    # the large-file path count where they land (sqsUploadFileLarge, largeObjectCopy).
    counted_key = counted_upload_key(file_results)
    if counted_key is not None and claim_usage_count(uploadId, assetId):
        record_upload(databaseId, assetId, user_id, upload_type=uploadType, relative_key=counted_key)

    # Update upload status in DynamoDB
    record_completion_status(uploadId, assetId, file_results, has_failures)
    
    # Check if all files failed
    all_files_failed = all(not result.success for result in file_results)
    
    # Check if any file has largeFileAsynchronousHandling=true
    has_async_files = any(result.largeFileAsynchronousHandling for result in file_results)
    
    # Create response model
    response = CompleteUploadResponseModel(
        message="Upload completed" + (" with some failures" if has_failures else " successfully"),
        uploadId=uploadId,
        assetId=assetId,
        assetType=asset.get('assetType'),
        fileResults=file_results,
        overallSuccess=not has_failures,
        largeFileAsynchronousHandling=has_async_files
    )
    
    # AUDIT LOG: Upload completed - log all successful files
    if successful_files:
        successful_file_paths = [f['relativeKey'] for f in successful_files]
        log_file_upload(
            event,
            databaseId,
            assetId,
            ", ".join(successful_file_paths),
            False,  # Not denied
            None,
            {
                "uploadId": uploadId,
                "uploadType": uploadType,
                "status": "completed",
                "successfulFiles": len(successful_files),
                "totalFiles": len(request_model.files),
                "hasFailures": has_failures
            }
        )
    
    # Return 409 status if all files failed, otherwise return 200
    if all_files_failed:
        return general_error(status_code=409, body=response.dict(), event=event)
    else:
        return response

UPLOAD_NOT_FOUND_MESSAGE = "Upload not found"


def get_upload_status(event):
    """GET /uploads/{uploadId}?assetId=&databaseId=: the upload's status and the outcome of each file
    it accepted for asynchronous ingestion.

    Tier 1 (the route) is decided before the parameters are validated, and Tier 2 (GET on the
    upload's asset) before the record is read. A missing record, a record of another database, a
    missing asset and a refused asset all answer the same 404, so the route cannot tell an upload
    that does not exist from one the caller may not see. One GetItem on the asset and one on the
    upload record."""
    # Fail closed: with no authenticated identity no authorization can be evaluated.
    if len(claims_and_roles["tokens"]) == 0:
        return authorization_error()
    casbin_enforcer = CasbinEnforcer(claims_and_roles)
    if not casbin_enforcer.enforceAPI(event):
        return authorization_error()

    params = event.get('queryStringParameters') or {}
    request_model = parse({
        'uploadId': (event.get('pathParameters') or {}).get('uploadId', ''),
        'assetId': params.get('assetId', ''),
        'databaseId': params.get('databaseId', ''),
    }, model=GetUploadStatusRequestModel)

    not_found = general_error(status_code=404, body={'message': UPLOAD_NOT_FOUND_MESSAGE}, event=event)
    asset = get_asset_details(request_model.databaseId, request_model.assetId)
    authorization_object = upload_authorization_object(asset, request_model.databaseId, request_model.assetId)
    if not casbin_enforcer.enforce(authorization_object, "GET") or not asset:
        return not_found

    record = asset_upload_table.get_item(
        Key={'uploadId': request_model.uploadId, 'assetId': request_model.assetId}).get('Item')
    if not record or record.get('databaseId') != request_model.databaseId:
        return not_found
    body = UploadStatusResponseModel(**uploadStatus.status_view(record)).dict()
    log_action(event, "uploadStatusGet", database_id=request_model.databaseId,
               asset_id=request_model.assetId, request_parameters={"uploadId": request_model.uploadId})
    return success(body=body)


#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for file upload APIs"""
    global claims_and_roles, _invocation_context
    _invocation_context = context
    claims_and_roles = request_to_claims(event)
    
    try:
        # The status read has no body.
        request_http = (event.get('requestContext') or {}).get('http') or {}
        if request_http.get('method') == 'GET' and API_UPLOAD_STATUS.matches(request_http.get('path', '')):
            return get_upload_status(event)

        # Parse request body with enhanced error handling
        body = event.get('body')
        if not body:
            return validation_error(body={'message': "Request body is required"}, event=event)
        
        # Parse JSON body safely
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError as e:
                logger.exception(f"Invalid JSON in request body: {e}")
                return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
        elif isinstance(body, dict):
            body = body
        else:
            logger.error("Request body is not a string")
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
        
        # Get API path and method
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']
        
        # Determine which API to call based on the master API route definitions
        if method == 'POST' and API_UPLOADS.matches(path):
            # Initialize Upload API
            request_model = parse(body, model=InitializeUploadRequestModel)
            
            # Check authorization before existence, so a refused caller gets the same answer for a
            # missing asset as for an existing one
            asset = get_asset_details(request_model.databaseId, request_model.assetId)

            # Fail closed: with no authenticated identity no authorization can be
            # evaluated, so deny rather than fall through to the upload.
            if len(claims_and_roles["tokens"]) == 0:
                return authorization_error()

            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            authorization_object = upload_authorization_object(asset, request_model.databaseId, request_model.assetId)
            if not (casbin_enforcer.enforce(authorization_object, "POST") and casbin_enforcer.enforceAPI(event)):
                return authorization_error()

            if not asset:
                return validation_error(body={'message': "Asset not found"}, event=event)

            # Process request
            response = initialize_upload(request_model, claims_and_roles)
            
            # AUDIT LOG: Upload initialized
            log_file_upload(
                event,
                request_model.databaseId,
                request_model.assetId,
                f"{len(request_model.files)} files",
                False,  # Not denied
                None,
                {
                    "uploadId": response.uploadId,
                    "uploadType": request_model.uploadType,
                    "status": "initialized",
                    "fileCount": len(request_model.files)
                }
            )
            
            return success(body=response.dict())
            
        elif method == 'POST' and API_UPLOAD_COMPLETE_EXTERNAL.matches(path):
            # External Complete Upload API - Extract uploadId from path parameters
            if not event.get('pathParameters') or not event['pathParameters'].get('uploadId'):
                return validation_error(body={'message': "Missing uploadId in path parameters"}, event=event)
                
            uploadId = event['pathParameters']['uploadId']
            
            # Parse request model
            request_model = parse(body, model=CompleteExternalUploadRequestModel)
            
            # Check authorization before existence, so a refused caller gets the same answer for a
            # missing asset as for an existing one
            asset = get_asset_details(request_model.databaseId, request_model.assetId)

            # Fail closed: with no authenticated identity no authorization can be
            # evaluated, so deny rather than fall through to the upload.
            if len(claims_and_roles["tokens"]) == 0:
                return authorization_error()

            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            authorization_object = upload_authorization_object(asset, request_model.databaseId, request_model.assetId)
            if not (casbin_enforcer.enforce(authorization_object, "POST") and casbin_enforcer.enforceAPI(event)):
                return authorization_error()

            if not asset:
                return validation_error(body={'message': "Asset not found"}, event=event)

            # Process request
            response = complete_external_upload(uploadId, request_model, event)
            # Check if response is already an APIGatewayProxyResponseV2 (error case)
            if isinstance(response, dict) and 'statusCode' in response and 'body' in response:
                return response
            else:
                return success(body=response.dict())
            
        elif method == 'POST' and API_UPLOAD_COMPLETE.matches(path):
            # Complete Upload API - Extract uploadId from path parameters
            if not event.get('pathParameters') or not event['pathParameters'].get('uploadId'):
                return validation_error(body={'message': "Missing uploadId in path parameters"}, event=event)
                
            uploadId = event['pathParameters']['uploadId']
            
            # Parse request model
            request_model = parse(body, model=CompleteUploadRequestModel)
            
            # Check authorization before existence, so a refused caller gets the same answer for a
            # missing asset as for an existing one
            asset = get_asset_details(request_model.databaseId, request_model.assetId)

            # Fail closed: with no authenticated identity no authorization can be
            # evaluated, so deny rather than fall through to the upload.
            if len(claims_and_roles["tokens"]) == 0:
                return authorization_error()

            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            authorization_object = upload_authorization_object(asset, request_model.databaseId, request_model.assetId)
            if not (casbin_enforcer.enforce(authorization_object, "POST") and casbin_enforcer.enforceAPI(event)):
                return authorization_error()

            if not asset:
                return validation_error(body={'message': "Asset not found"}, event=event)

            # Process request
            response = complete_upload(uploadId, request_model, event)
            # Check if response is already an APIGatewayProxyResponseV2 (error case)
            if isinstance(response, dict) and 'statusCode' in response and 'body' in response:
                return response
            else:
                return success(body=response.dict())
            
        else:
            return validation_error(body={'message': "Invalid API path or method"}, event=event)
            
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except UserMetadataTooLargeError as v:
        # A ValueError, so ahead of that branch: a metadata refusal answers the one message
        logger.exception(f"Object metadata refused: {type(v).__name__}")
        return validation_error(body={'message': METADATA_REFUSED_MESSAGE}, event=event)
    except ValueError as v:
        logger.exception(f"Value error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except StorageAccessDeniedError:
        return general_error(status_code=403, body={'message': STORAGE_ACCESS_DENIED_MESSAGE}, event=event)
    except UploadRateLimitUnavailable as v:
        return {
            'statusCode': 503,
            'headers': {**commonHeaders(), 'Retry-After': str(RATE_LIMIT_RETRY_AFTER_SECONDS)},
            'body': json.dumps({'message': str(v)})
        }
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        
        # Check if this is a rate limit error
        if "Rate limit exceeded" in str(v):
            return {
                'statusCode': 429,
                'headers': {
                    **commonHeaders(),
                    'Retry-After': '60'  # Suggest retry after 60 seconds
                },
                'body': json.dumps({'message': str(v)})
            }
        body = {'message': str(v)}
        if isinstance(v, UnsupportedFileExtensionError):
            # Positions in the request's files list, so a client names its own refused files.
            body['refusedFileIndexes'] = v.refused_file_indexes
        return general_error(body=body, event=event)
    except Exception as e:
        if is_metadata_refusal(e):
            logger.exception(f"Object metadata refused: {type(e).__name__}")
            return validation_error(body={'message': METADATA_REFUSED_MESSAGE}, event=event)
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)