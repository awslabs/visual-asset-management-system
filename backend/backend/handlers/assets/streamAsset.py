#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import base64
import sys
from botocore.exceptions import ClientError
from botocore.config import Config
from boto3.dynamodb.conditions import Key
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.dynamodb import asset_authorization_object
from common.validators import validate, exceeds_s3_object_key_limit
from common.assetLocations import normalize_base_prefix, object_key_for_request, relative_path_in
from common.fileAttribution import nested_locations_of_asset
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import log_file_download_streamed, audited_handler
from common.s3 import (
    validateUnallowedFileExtensionAndContentType,
    region_routing_s3_client,
    bucket_region_fields,
    presigned_get_object_params,
)
from common.compliance.quarantineGuard import (
    QuarantineBlockedResponse, check_quarantine_block, quarantine_refusal,
)
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.bucketRegistrations import require_connected
from common.usageMetricsDownloads import DOWNLOAD_CONTEXTS, CONTEXT_STANDARD, count_download
from common.downloadEligibility import asset_relative_key
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, validation_error_message
from handlers.assets.assetVersions import (
    resolve_file_version_from_asset_version,
    resolve_asset_version_id_from_alias
)

# The S3 client is the Region-routing client from common.s3 (its per-Region clients carry
# S3_ASSET_CLIENT_CONFIG); the DynamoDB resource gets the standard adaptive retries.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

s3_client = region_routing_s3_client()
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="StreamAsset")

# Delivery mode toggle. When True, every file is delivered by 307-redirecting to a short-lived
# S3 presigned URL (the browser fetches bytes directly from S3, which is CORS-enabled). When
# False, only files larger than MAX_STREAMING_SIZE redirect and smaller files are streamed
# inline as a base64-encoded body through API Gateway. Redirecting for all sizes avoids the
# base64 round-trip and the API-level binaryMediaTypes requirement; the inline path is kept so
# this can be toggled back in the future.
ALWAYS_REDIRECT_TO_PRESIGNED = True

try:
    from common.resourceNames import ResourceKeys, get_table_name
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    token_timeout = os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

# Initialize DynamoDB tables
buckets_table = dynamodb.Table(s3_asset_buckets_table_name)
asset_table = dynamodb.Table(asset_storage_table_name)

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
        response = asset_table.query(
            KeyConditionExpression=Key('databaseId').eq(databaseId) & Key('assetId').eq(assetId),
            ScanIndexForward=False
        )
        
        if not response.get('Items'):
            return None
            
        # Return the first (most recent) item
        return response['Items'][0]
    except Exception as e:
        logger.exception(f"Error getting asset details: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving asset.")

def _quarantine_object_key(object_key, version_id, asset_version_id, asset_version_id_alias):
    """The key the quarantine block judges for a stream request: the resolved key for the object's
    current version, None (the whole asset is guarded) when the request pins a version."""
    if version_id or asset_version_id or asset_version_id_alias:
        return None
    return object_key


def resolve_asset_file_path(asset_base_key: str, file_path: str) -> str:
    """The S3 key a stream request's file path names in the asset (common.assetLocations.object_key_for_request).

    The path arrives as the caller sent it: with a leading '/' it is the file's path in the asset (the CLI,
    search results, `/{path}` links); without one it is the file's full key when the asset's location holds
    it (the file list's `key`, which the web viewers send), else the path in the asset. A single-file
    location's paths name its object, its previews and its companion folder {key}/.

    Args:
        asset_base_key: The base key from assetLocation (e.g., "assetId/" or "custom/path/")
        file_path: The file path from the request

    Returns:
        The S3 key, always one the asset's location holds

    Raises:
        VAMSGeneralErrorResponse: the path names no key of the asset
    """
    object_key = object_key_for_request(asset_base_key, file_path)
    if object_key is None:
        raise VAMSGeneralErrorResponse("Requested file is not part of this asset")
    return object_key


def relative_file_key_in(asset_base_key: str, object_key: str) -> str:
    """The path a version snapshot is searched by for a resolved file key: its path in the asset
    (common.assetLocations.relative_path_in), which the snapshot lookup reads with exactly one leading '/'
    dropped (assetVersions.version_entry_key), so '{location}/x' ('//x') is not '{location}x' ('/x')."""
    return relative_path_in(asset_base_key, object_key) or object_key

def held_by_nested_asset(asset_bucket, asset_base_key, object_key) -> bool:
    """Whether a resolved key is held by another asset's location nested in this asset's location: it is
    that asset's file, and this asset answers it as a missing file."""
    nested = nested_locations_of_asset(asset_table, buckets_table, None, asset_bucket, asset_base_key,
                                       asset_table_name=asset_storage_table_name)
    return nested.holder(object_key) is not None


def _stream_context(query_parameters):
    """The `downloadContext` query parameter (default standard), or None when its value is unknown."""
    value = query_parameters.get('downloadContext') or CONTEXT_STANDARD
    return value if value in DOWNLOAD_CONTEXTS else None


def _stream_is_resume(query_parameters):
    return str(query_parameters.get('isResume') or '').strip().lower() == 'true'


def _count_stream(database_id, asset_id, resolved_key, asset_base_key, query_parameters):
    """Usage metrics: a stream GET that issued its redirect or its body is one file delivery. The
    stream signs without a Range, so each range request is a new redirect and the read is deduplicated
    per user, file and window. HEAD never reaches this. Best effort, never raises."""
    tokens = claims_and_roles.get("tokens") or []
    if not tokens:
        return
    count_download(database_id, asset_id, tokens[0],
                   file_paths=[asset_relative_key(resolved_key, asset_base_key)],
                   context=_stream_context(query_parameters) or CONTEXT_STANDARD,
                   is_resume=_stream_is_resume(query_parameters), dedupe=True)


def handle_head_request(event, claims_and_roles):
    """Handle HEAD requests to check file availability and permissions
    
    Returns metadata headers without file content, following HTTP best practices.
    HEAD requests do not check file size thresholds or generate redirects.
    Supports optional versionId query parameter to check a specific S3 version.
    """
    path_parameters = event.get('pathParameters', {})
    query_parameters = event.get('queryStringParameters', {}) or {}

    # Get the object key which comes after the base path of the API Call
    assetId = path_parameters.get('assetId', "")
    databaseId = path_parameters.get('databaseId', "")
    object_key = path_parameters.get('proxy', "")
    version_id = query_parameters.get('versionId')
    asset_version_id = query_parameters.get('assetVersionId')
    asset_version_id_alias = query_parameters.get('assetVersionIdAlias')

    # Validate mutual exclusion of version parameters
    version_params = [p for p in [version_id, asset_version_id, asset_version_id_alias] if p]
    if len(version_params) > 1:
        message = "Only one of versionId, assetVersionId, or assetVersionIdAlias can be specified"
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    # Error if no object key in path
    if not object_key or object_key == None or object_key == "":
        message = "No Asset File Object Key Provided in Path"
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    # The path keeps the caller's form: a leading '/' marks a path in the asset (resolve_asset_file_path).
    # The validator reads a path with one, so it checks a copy that has it.
    validated_path = object_key if object_key.startswith('/') else '/' + object_key

    logger.info("Validating parameters for HEAD request")
    validation_params = {
        'databaseId': {
            'value': databaseId,
            'validator': 'ID'
        },
        'assetId': {
            'value': assetId,
            'validator': 'ASSET_ID'
        },
        'assetFilePathKey': {
            'value': validated_path,
            'validator': 'RELATIVE_FILE_PATH'
        },
    }

    # Validate versionId if provided
    if version_id:
        validation_params['versionId'] = {
            'value': version_id,
            'validator': 'STRING_256',
            'optional': True
        }

    (valid, message) = validate(validation_params)
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)
    
    # Get asset details; existence and the distributable flag are answered only after authorization,
    # so a refused caller gets the same 403 for a missing asset as for an existing one (the
    # request's ids stand in for a missing record).
    asset_object = get_asset_details(databaseId, assetId)

    # Check authorization
    operation_allowed_on_asset = False
    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforceAPI(event, "GET"):
            if casbin_enforcer.enforce(asset_authorization_object(asset_object, databaseId, assetId), "GET"):
                operation_allowed_on_asset = True

    if not operation_allowed_on_asset:
        return authorization_error()

    if not asset_object:
        message = f"Asset not found in database"
        logger.error(message)
        return general_error(body={'message': message}, status_code=404, event=event)

    # Check if asset is distributable
    if not asset_object.get('isDistributable', False):
        message = "Asset not distributable"
        logger.error(message)
        return authorization_error(body={'message': message})

    # Get asset location
    asset_location = asset_object.get('assetLocation')
    if not asset_location:
        message = "Asset location not found"
        logger.error(message)
        return general_error(body={'message': message}, status_code=404, event=event)
    
    # Get bucket details from bucketId
    bucketDetails = get_default_bucket_details(asset_object.get('bucketId'))
    asset_bucket = bucketDetails['bucketName']
    asset_base_key = asset_location.get('Key')
    
    # Resolve the full S3 key
    object_key = resolve_asset_file_path(asset_base_key, object_key)

    # The validator bounded the asset-relative part; the resolved key carries the asset prefix as
    # well and is what S3 measures. Refuse it here so an over-long key never reaches head_object.
    if exceeds_s3_object_key_limit(object_key):
        message = "File key exceeds the maximum S3 object key length"
        logger.error(message)
        return validation_error(body={'message': message}, event=event)
    if held_by_nested_asset(asset_bucket, asset_base_key, object_key):
        return general_error(body={'message': 'File not found'}, status_code=404, event=event)

    # The quarantine block is evaluated only for an authorized caller, so a denied caller
    # cannot learn the asset's compliance state from the response. It applies to the resolved key:
    # a preview companion at its current version is served for a quarantined asset (#1495).
    check_quarantine_block(databaseId, assetId, object_key=_quarantine_object_key(
        object_key, version_id, asset_version_id, asset_version_id_alias))

    # Resolve assetVersionId/alias to S3 versionId
    if asset_version_id_alias or asset_version_id:
        # The key the version snapshot records for the resolved file
        relative_file_key = relative_file_key_in(asset_base_key, object_key)

        if asset_version_id_alias:
            resolved_asset_version_id = resolve_asset_version_id_from_alias(databaseId, assetId, asset_version_id_alias)
            version_id = resolve_file_version_from_asset_version(databaseId, assetId, resolved_asset_version_id, relative_file_key)
        elif asset_version_id:
            version_id = resolve_file_version_from_asset_version(databaseId, assetId, asset_version_id, relative_file_key)

    try:
        # Build head_object parameters
        head_params = {
            'Bucket': asset_bucket,
            'Key': object_key
        }

        # Add versionId if provided to fetch specific version
        if version_id:
            head_params['VersionId'] = version_id
            logger.info(f"HEAD request for specific version: {version_id}")
        
        # Use head_object to get metadata without downloading file content
        head_response = s3_client.head_object(**head_params)
        
        # Validate file extension and content type
        content_type = head_response.get('ContentType', 'application/octet-stream')
        if not validateUnallowedFileExtensionAndContentType(object_key, content_type):
            message = "Unallowed file extension or content type in asset file"
            logger.error(message)
            return validation_error(body={'message': message}, event=event)
        
        # Build response headers following HTTP best practices
        response_headers = {
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Headers': 'Range',
            # Lets a cross-origin browser caller read the metadata headers below
            'Access-Control-Expose-Headers': 'ETag, Last-Modified, Accept-Ranges, x-amz-version-id, x-amz-storage-class',
            'Cache-Control': 'no-cache, no-store',
            'Content-Type': content_type,
            'Content-Length': str(head_response.get('ContentLength', 0)),
            'Accept-Ranges': 'bytes',
        }
        
        # Add optional headers if available
        if 'LastModified' in head_response:
            response_headers['Last-Modified'] = head_response['LastModified'].strftime('%a, %d %b %Y %H:%M:%S GMT')
        
        if 'ETag' in head_response:
            response_headers['ETag'] = head_response['ETag']
        
        if 'VersionId' in head_response:
            response_headers['x-amz-version-id'] = head_response['VersionId']
        
        if 'StorageClass' in head_response:
            response_headers['x-amz-storage-class'] = head_response['StorageClass']
        
        logger.info(f"HEAD request successful for {object_key}")
        return {
            'statusCode': 200,
            'headers': response_headers,
            'body': ''  # Always empty for HEAD requests
        }
        
    except ClientError as e:
        error_code = e.response['Error']['Code']
        if error_code == '404' or error_code == 'NoSuchKey':
            logger.error(f"File not found: {object_key}")
            return general_error(body={'message': 'File not found'}, status_code=404, event=event)
        else:
            logger.exception(f"S3 ClientError during HEAD request: {e}")
            return internal_error(event=event)


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for asset streaming APIs"""
    global claims_and_roles

    try:
        claims_and_roles = request_to_claims(event)
        
        # Detect HTTP method
        http_method = event['requestContext']['http']['method']
        
        # Handle HEAD requests
        if http_method == 'HEAD':
            logger.info("Processing HEAD request")
            return handle_head_request(event, claims_and_roles)
        
        # Handle GET requests (existing logic)
        # Get the request headers from the API Gateway event
        try:
            request_headers = event['headers']
        except:
            request_headers = ""

        # Get the "Range" header from the request headers. Header keys arrive with the casing
        # the client sent, so fold them to lowercase before matching.
        try:
            lower_headers = {k.lower(): v for k, v in request_headers.items() if isinstance(k, str)}
            range_header = lower_headers.get('range')
        except:
            range_header = ""

        path_parameters = event.get('pathParameters', {})
        query_parameters = event.get('queryStringParameters', {}) or {}

        # Get the object key which comes after the base path of the API Call
        assetId = path_parameters.get('assetId', "")
        databaseId = path_parameters.get('databaseId', "")
        object_key = path_parameters.get('proxy', "")
        version_id = query_parameters.get('versionId')
        asset_version_id = query_parameters.get('assetVersionId')
        asset_version_id_alias = query_parameters.get('assetVersionIdAlias')

        # The usage metrics label is a statistics value, never an authorization input; an unknown
        # value is refused before anything else.
        if _stream_context(query_parameters) is None:
            message = "downloadContext must be one of standard, viewer or preview"
            logger.error(message)
            error_response = validation_error(body={'message': message}, event=event)
            error_response['headers'].update({
                'Access-Control-Allow-Headers': 'Range',
                'Access-Control-Allow-Origin': '*',
                'Cache-Control': 'no-cache, no-store',
            })
            return error_response

        # Validate mutual exclusion of version parameters
        version_params = [p for p in [version_id, asset_version_id, asset_version_id_alias] if p]
        if len(version_params) > 1:
            message = "Only one of versionId, assetVersionId, or assetVersionIdAlias can be specified"
            logger.error(message)
            streaming_headers = {
                'Access-Control-Allow-Headers': 'Range',
                'Access-Control-Allow-Origin': '*',
                'Cache-Control': 'no-cache, no-store',
            }
            error_response = validation_error(body={'message': message}, event=event)
            error_response['headers'].update(streaming_headers)
            return error_response

        # Error if no object key in path
        if not object_key or object_key == None or object_key == "":
            message = "No Asset File Object Key Provided in Path"
            logger.error(message)
            # Create custom headers for streaming response
            streaming_headers = {
                'Access-Control-Allow-Headers': 'Range',
                'Access-Control-Allow-Origin': '*',
                'Cache-Control': 'no-cache, no-store',
            }
            error_response = validation_error(body={'message': message}, event=event)
            error_response['headers'].update(streaming_headers)
            return error_response

        # The path keeps the caller's form: a leading '/' marks a path in the asset (resolve_asset_file_path).
        # The validator reads a path with one, so it checks a copy that has it.
        validated_path = object_key if object_key.startswith('/') else '/' + object_key

        logger.info("Validating parameters")
        validation_params = {
            'databaseId': {
                'value': databaseId,
                'validator': 'ID'
            },
            'assetId': {
                'value': assetId,
                'validator': 'ASSET_ID'
            },
            'assetFilePathKey': {
                'value': validated_path,
                'validator': 'RELATIVE_FILE_PATH'
            },
        }
        
        # Validate versionId if provided
        if version_id:
            validation_params['versionId'] = {
                'value': version_id,
                'validator': 'STRING_256',
                'optional': True
            }
            logger.info(f"GET request for specific version: {version_id}")
        
        (valid, message) = validate(validation_params)
        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

        operation_allowed_on_asset = False

        # Get asset details; existence and the distributable flag are answered only after
        # authorization, so a refused caller gets the same 403 for a missing asset as for an
        # existing one (the request's ids stand in for a missing record).
        asset_object = get_asset_details(databaseId, assetId)

        # Check API authorization
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event, http_method):
                # Check object-level authorization
                if casbin_enforcer.enforce(asset_authorization_object(asset_object, databaseId, assetId), http_method):
                    operation_allowed_on_asset = True

        if operation_allowed_on_asset:
            if not asset_object:
                message = f"Asset not found in database"
                logger.error(message)
                # Create custom headers for streaming response
                streaming_headers = {
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                }
                error_response = general_error(body={"message": message}, status_code=404, event=event)
                error_response['headers'].update(streaming_headers)
                return error_response

            # Check if asset is distributable (same as downloadAsset.py)
            if not asset_object.get('isDistributable', False):
                message = "Asset not distributable"
                logger.error(message)
                # Create custom headers for streaming response
                streaming_headers = {
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                }
                error_response = authorization_error(body={"message": message})
                error_response['headers'].update(streaming_headers)
                return error_response

            logger.info(f"Asset loaded: databaseId={asset_object.get('databaseId')}, assetId={asset_object.get('assetId')}")

            # Get asset location
            asset_location = asset_object.get('assetLocation')
            if not asset_location:
                message = "Asset location not found"
                logger.error(message)
                # Create custom headers for streaming response
                streaming_headers = {
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                }
                error_response = general_error(body={"message": message}, status_code=404, event=event)
                error_response['headers'].update(streaming_headers)
                return error_response

            # Get bucket details from bucketId (same as downloadAsset.py)
            bucketDetails = get_default_bucket_details(asset_object.get('bucketId'))
            asset_bucket = bucketDetails['bucketName']
            asset_base_key = asset_location.get('Key')

            # Resolve the full S3 key
            object_key = resolve_asset_file_path(asset_base_key, object_key)
            if held_by_nested_asset(asset_bucket, asset_base_key, object_key):
                error_response = general_error(body={"message": "File not found"}, status_code=404, event=event)
                error_response['headers'].update({
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                })
                return error_response

            # The validator bounded the asset-relative part; the resolved key carries the asset prefix
            # as well and is what S3 measures. Refuse it here so an over-long key never reaches get_object.
            if exceeds_s3_object_key_limit(object_key):
                message = "File key exceeds the maximum S3 object key length"
                logger.error(message)
                streaming_headers = {
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                    'Cache-Control': 'no-cache, no-store',
                }
                error_response = validation_error(body={'message': message}, event=event)
                error_response['headers'].update(streaming_headers)
                return error_response

            # The quarantine block is evaluated only for an authorized caller, so a denied
            # caller cannot learn the asset's compliance state from the response. It applies to
            # the resolved key: a preview companion at its current version is served for a
            # quarantined asset (#1495).
            check_quarantine_block(databaseId, assetId, object_key=_quarantine_object_key(
                object_key, version_id, asset_version_id, asset_version_id_alias))

            # Resolve assetVersionId/alias to S3 versionId
            if asset_version_id_alias or asset_version_id:
                # The key the version snapshot records for the resolved file
                relative_file_key = relative_file_key_in(asset_base_key, object_key)

                if asset_version_id_alias:
                    resolved_asset_version_id = resolve_asset_version_id_from_alias(databaseId, assetId, asset_version_id_alias)
                    version_id = resolve_file_version_from_asset_version(databaseId, assetId, resolved_asset_version_id, relative_file_key)
                elif asset_version_id:
                    version_id = resolve_file_version_from_asset_version(databaseId, assetId, asset_version_id, relative_file_key)

            # Prepare the S3 GetObject request parameters
            s3_params = {
                'Bucket': asset_bucket,
                'Key': object_key
            }

            # Add versionId if provided to fetch specific version
            if version_id:
                s3_params['VersionId'] = version_id

            # Add the "Range" header to the S3 GetObject request if it exists
            if range_header and range_header != None and range_header != "":
                s3_params['Range'] = range_header

            try:
                # Fetch the file metadata from S3 first
                s3_response = s3_client.get_object(**s3_params)
                logger.info(s3_response)

                # Validate file extension and content type using the ContentType from S3 response
                content_type = s3_response.get('ContentType', 'application/octet-stream')
                if not validateUnallowedFileExtensionAndContentType(object_key, content_type):
                    message = "Unallowed file extension or content type in asset file"
                    logger.error(message)
                    # Create custom headers for streaming response
                    streaming_headers = {
                        'Access-Control-Allow-Headers': 'Range',
                        'Access-Control-Allow-Origin': '*',
                    }
                    error_response = validation_error(body={"message": message}, event=event)
                    error_response['headers'].update(streaming_headers)
                    return error_response

                # Get the content length from S3 metadata
                content_length = s3_response.get('ContentLength', 0)
                
                # Set conservative limit for streaming (4.4MB raw = ~5.87MB base64 encoded, safely under 6MB Lambda limit)
                MAX_STREAMING_SIZE = int(4.4 * 1024 * 1024)  # 4.4MB

                # Redirect to a presigned URL either when the delivery mode forces it for all
                # files, or (in inline mode) when the file exceeds the base64 streaming limit.
                if ALWAYS_REDIRECT_TO_PRESIGNED or content_length > MAX_STREAMING_SIZE:
                    logger.info(f"Delivering file ({content_length / (1024*1024):.2f}MB) via presigned URL redirect.")

                    # Generate presigned URL WITHOUT the Range header. A Range in the presigned
                    # params is added to SignedHeaders, forcing the client to send that exact
                    # Range and 403ing otherwise. Signing without it (SignedHeaders=host) lets the
                    # client (and range-based octree / 3D tile streaming viewers) send any Range
                    # on the follow-up request to S3, which serves partial content natively.
                    # SVG keys also get the image/svg+xml type and an attachment disposition.
                    presigned_params = {k: v for k, v in s3_params.items() if k != 'Range'}
                    presigned_url = s3_client.generate_presigned_url(
                        'get_object',
                        Params=presigned_get_object_params(presigned_params),
                        ExpiresIn=int(token_timeout)
                    )
                    
                    # AUDIT LOG: File stream (presigned URL redirect)
                    log_file_download_streamed(
                        event,
                        databaseId,
                        assetId,
                        object_key,
                        {
                            "streamType": "presigned_url_redirect",
                            "fileSize": content_length,
                            "rangeHeader": range_header if range_header else None,
                            "versionId": version_id if version_id else None
                        }
                    )
                    
                    _count_stream(databaseId, assetId, object_key, asset_base_key, query_parameters)

                    # Return 307 redirect to presigned URL
                    return {
                        'statusCode': 307,
                        'headers': {
                            'Location': presigned_url,
                            'Access-Control-Allow-Headers': 'Range',
                            'Access-Control-Allow-Origin': '*',
                            # Lets a cross-origin browser caller read the redirect target
                            'Access-Control-Expose-Headers': 'Location',
                            'Cache-Control': 'no-cache, no-store',
                        },
                        'body': ''
                    }

                # For files 4MB and under, stream with base64 encoding
                # AUDIT LOG: File stream (direct streaming)
                log_file_download_streamed(
                    event,
                    databaseId,
                    assetId,
                    object_key,
                    {
                        "streamType": "direct_stream",
                        "fileSize": content_length,
                        "rangeHeader": range_header if range_header else None,
                        "versionId": version_id if version_id else None
                    }
                )
                
                _count_stream(databaseId, assetId, object_key, asset_base_key, query_parameters)

                # Extract the file data
                file_data = s3_response['Body'].read()

                # Prepare the API Gateway response
                api_gateway_response = {
                    'statusCode': 200,
                    'body': '',
                    'headers': {
                            'Access-Control-Allow-Headers': 'Range',
                            'Access-Control-Allow-Origin': '*',
                            # Lets a cross-origin browser caller read the range/encoding metadata below
                            'Access-Control-Expose-Headers': 'Accept-Ranges, Content-Range, Content-Encoding',
                            'Cache-Control': 'no-cache, no-store',
                            'Accept-Ranges': s3_response['ResponseMetadata']['HTTPHeaders']['accept-ranges'],
                            'Content-Type': s3_response['ResponseMetadata']['HTTPHeaders']['content-type'],
                            'Content-Length': s3_response['ResponseMetadata']['HTTPHeaders']['content-length'],
                    }
                }

                # Add the "Range" header if returned
                try:
                    response_header_range = s3_response['ResponseMetadata']['HTTPHeaders']['content-range']
                except:
                    response_header_range = ""

                if response_header_range != None and response_header_range != "":
                    api_gateway_response['headers']['Content-Range'] = response_header_range

                # Add the "ContentEncoding" header if returned
                try:
                    response_header_content_encoding = s3_response['ResponseMetadata']['HTTPHeaders']['content-encoding']
                except:
                    response_header_content_encoding = ""

                if response_header_content_encoding != None and response_header_content_encoding != "":
                    api_gateway_response['headers']['Content-Encoding'] = response_header_content_encoding

                # If returned data is binary, return the file contents as a base64 encoded string in the body
                if isinstance(file_data, bytes):
                    api_gateway_response['body'] = base64.b64encode(file_data).decode('utf-8')
                    api_gateway_response['isBase64Encoded'] = True
                    logger.info("Return is Binary so BaseEncode64")
                else:
                    # else return as regular string
                    api_gateway_response['body'] = file_data.decode('utf-8')

                return api_gateway_response

            except ClientError as e:
                if e.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NoSuchVersion'):
                    logger.error(f"File not found: {object_key}")
                    message = "File not found"
                    status_code = 404
                else:
                    logger.exception(f"S3 ClientError: {e}")
                    message = "Error Fetching Asset File from Path Provided"
                    status_code = 400
                # Create custom headers for streaming response
                streaming_headers = {
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                    'Cache-Control': 'no-cache, no-store',
                }
                error_response = general_error(body={"message": message}, status_code=status_code, event=event)
                error_response['headers'].update(streaming_headers)
                return error_response
        else:
            return authorization_error()
            
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except QuarantineBlockedResponse as refusal:
        # An expected refusal: one INFO line, no traceback (D174).
        return quarantine_refusal(refusal, event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)