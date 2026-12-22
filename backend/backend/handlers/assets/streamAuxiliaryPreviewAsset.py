#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import base64
from typing import Optional
from botocore.exceptions import ClientError
from botocore.config import Config
from boto3.dynamodb.conditions import Key
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate, exceeds_s3_object_key_limit
from common.assetLocations import AssetFilePaths
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import log_file_download_streamed
from common.s3 import validateUnallowedFileExtensionAndContentType, presigned_get_object_params
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, validation_error_message

# Set environment variable for S3 client configuration
# 'regional' set to add region descriptor to presigned urls for us-east-1 (ignored for non us-east-1 regions)
os.environ["AWS_S3_US_EAST_1_REGIONAL_ENDPOINT"] = "regional"

# Standardized retry configuration merged with existing S3 config
s3_config = Config(
    signature_version='s3v4', 
    s3={'addressing_style': 'path'},
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

s3_client = boto3.client('s3', config=s3_config)
dynamodb = boto3.resource('dynamodb', config=s3_config)
logger = safeLogger(service_name="StreamAuxiliaryPreviewAsset")

# Delivery mode toggle. When True, every file is delivered by 307-redirecting to a short-lived
# S3 presigned URL (the browser fetches bytes directly from S3, which is CORS-enabled). When
# False, only files larger than MAX_STREAMING_SIZE redirect and smaller files are streamed
# inline as a base64-encoded body through API Gateway. Redirecting for all sizes avoids the
# base64 round-trip and the API-level binaryMediaTypes requirement; the inline path is kept so
# this can be toggled back in the future.
ALWAYS_REDIRECT_TO_PRESIGNED = True

try:
    from common.resourceNames import ResourceKeys, get_table_name, get_bucket_name
    auxasset_bucket_name = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    token_timeout = os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

# Initialize DynamoDB tables
asset_table = dynamodb.Table(asset_storage_table_name)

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
        raise VAMSGeneralErrorResponse("Error retrieving asset")

# The refusal of a path that names nothing in the asset's auxiliary data ('..' segments, or outside it).
# A fixed message: it echoes no part of the request.
FILE_PATH_NOT_IN_ASSET_MESSAGE = "The file path does not name a file in this asset."


def resolve_aux_preview_key(database_id: str, location_key: str, object_key: str) -> Optional[str]:
    """The auxiliary-bucket key of a viewer data path ``{file}/preview/...`` in one asset, or None.

    ``common.assetLocations.AssetFilePaths.aux_stream_key_for``: a path with a leading ``/`` is the file's
    asset-relative path; a path without one is the file's full S3 key (the ``key`` the file list returns, what
    the web viewers send), the auxiliary key ``{databaseId}/{location}/...``, or the asset-relative path. The
    result is always under ``{databaseId}/`` plus a key the asset's location holds. This function reads no
    asset-bucket object, so the mapping is the one that needs no S3 read.
    """
    return AssetFilePaths(location_key).aux_stream_key_for(database_id, object_key)


def handle_head_request(event, claims_and_roles):
    """Handle HEAD requests to check file availability and permissions
    
    Returns metadata headers without file content, following HTTP best practices.
    HEAD requests do not check file size thresholds or generate redirects.
    """
    path_parameters = event.get('pathParameters', {})
    
    # Get the object key which comes after the base path of the API Call
    assetId = path_parameters.get('assetId', "") 
    databaseId = path_parameters.get('databaseId', "") 
    object_key = path_parameters.get('proxy', "")
    
    # Error if no object key in path
    if not object_key or object_key == None or object_key == "":
        message = "No Auxiliary Preview File Object Key Provided in Path"
        logger.error(message)
        return validation_error(body={'message': message}, event=event)
    
    logger.info("Validating parameters for HEAD request")
    (valid, message) = validate({
        'databaseId': {
            'value': databaseId,
            'validator': 'ID'
        },
        'assetId': {
            'value': assetId,
            'validator': 'ASSET_ID'
        },
        'auxiliaryPreviewAssetPathKey': {
            'value': object_key,
            'validator': 'ASSET_AUXILIARYPREVIEW_PATH'
        },
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)
    
    # Get asset details; existence and the distributable flag are answered only after authorization,
    # so a refused caller gets the same 403 for a missing asset as for an existing one. A found
    # record is checked as an annotated copy; for a missing one the request's ids stand in.
    asset_object = get_asset_details(databaseId, assetId)
    if asset_object:
        authorization_object = {**asset_object, 'object__type': 'asset'}
    else:
        authorization_object = {'databaseId': databaseId, 'assetId': assetId, 'object__type': 'asset'}

    # Check authorization
    operation_allowed_on_asset = False
    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforceAPI(event, "GET"):
            if casbin_enforcer.enforce(authorization_object, "GET"):
                operation_allowed_on_asset = True

    if not operation_allowed_on_asset:
        return authorization_error()

    if not asset_object:
        message = f"Asset not found in database"
        logger.error(message)
        return general_error(body={'message': message}, status_code=404, event=event)

    # Check if asset is distributable
    if not asset_object.get('isDistributable', False):
        message = "Asset is not currently allowing file distribution"
        logger.error(message)
        return general_error(body={'message': message}, status_code=403, event=event)

    # Get the location of the base asset key
    assetLocationKey = asset_object.get('assetLocation', {}).get("Key")
    if not assetLocationKey:
        message = "Asset location not found"
        logger.error(message)
        return general_error(body={'message': message}, status_code=404, event=event)
    
    # Auxiliary preview objects live under the database-scoped per-file layout
    # {databaseId}/{file key}/preview/... . The resolve keeps every key under {databaseId}/ plus a key
    # this asset's location holds, so a caller cannot fetch files outside this asset.
    object_key = resolve_aux_preview_key(databaseId, assetLocationKey, object_key)
    if object_key is None:
        logger.error(f"Auxiliary stream path names no key of asset {databaseId}/{assetId}")
        return validation_error(body={'message': FILE_PATH_NOT_IN_ASSET_MESSAGE}, event=event)

    # The validator bounded the asset-relative part; the resolved key carries the database and asset
    # prefix as well and is what S3 measures. Refuse it here so an over-long key never reaches head_object.
    if exceeds_s3_object_key_limit(object_key):
        message = "File key exceeds the maximum S3 object key length"
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    try:
        # Use head_object to get metadata without downloading file content
        head_response = s3_client.head_object(
            Bucket=auxasset_bucket_name,
            Key=object_key
        )
        
        # Validate file extension and content type
        content_type = head_response.get('ContentType', 'application/octet-stream')
        if not validateUnallowedFileExtensionAndContentType(object_key, content_type):
            message = "Unallowed file extension or content type in auxiliary preview file"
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

def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for auxiliary preview asset streaming APIs"""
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

        # Get the object key which comes after the base path of the API Call
        assetId = path_parameters.get('assetId', "") 
        databaseId = path_parameters.get('databaseId', "") 
        object_key = path_parameters.get('proxy', "")  

        # Error if no object key in path
        if not object_key or object_key == None or object_key == "":
            message = "No Auxiliary Preview File Object Key Provided in Path"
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

        logger.info("Validating parameters")
        (valid, message) = validate({
            'databaseId': {
                'value': databaseId,
                'validator': 'ID'
            },
            'assetId': {
                'value': assetId,
                'validator': 'ASSET_ID'
            },
            'auxiliaryPreviewAssetPathKey': {
                'value': object_key,
                'validator': 'ASSET_AUXILIARYPREVIEW_PATH'
            },
        })
        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

        operation_allowed_on_asset = False

        # Get asset details; existence and the distributable flag are answered only after
        # authorization, so a refused caller gets the same 403 for a missing asset as for an
        # existing one. A found record is checked as an annotated copy; for a missing one the
        # request's ids stand in.
        asset_object = get_asset_details(databaseId, assetId)
        if asset_object:
            authorization_object = {**asset_object, 'object__type': 'asset'}
        else:
            authorization_object = {'databaseId': databaseId, 'assetId': assetId, 'object__type': 'asset'}

        # Check API authorization
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event, http_method):
                # Check object-level authorization
                if casbin_enforcer.enforce(authorization_object, http_method):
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

            logger.info(asset_object)

            # Check if asset is distributable
            if not asset_object.get('isDistributable', False):
                message = "Asset is not currently allowing file distribution"
                logger.error(message)
                streaming_headers = {
                    'Access-Control-Allow-Headers': 'Range',
                    'Access-Control-Allow-Origin': '*',
                }
                error_response = general_error(body={"message": message}, status_code=403, event=event)
                error_response['headers'].update(streaming_headers)
                return error_response

            try:
                # Get the location of the base asset key and normalize the object_key we are passing in
                # (also ensures security of not fetching asset key files outside of provided asset ID)
                assetLocationKey = asset_object.get('assetLocation', {}).get("Key")
                if not assetLocationKey:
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

                # Auxiliary preview objects live under the database-scoped per-file layout
                # {databaseId}/{file key}/preview/... . The resolve keeps every key under {databaseId}/ plus a
                # key this asset's location holds, so a caller cannot fetch files outside this asset.
                object_key = resolve_aux_preview_key(databaseId, assetLocationKey, object_key)
                if object_key is None:
                    logger.error(f"Auxiliary stream path names no key of asset {databaseId}/{assetId}")
                    streaming_headers = {
                        'Access-Control-Allow-Headers': 'Range',
                        'Access-Control-Allow-Origin': '*',
                        'Cache-Control': 'no-cache, no-store',
                    }
                    error_response = validation_error(body={'message': FILE_PATH_NOT_IN_ASSET_MESSAGE}, event=event)
                    error_response['headers'].update(streaming_headers)
                    return error_response

                # The validator bounded the asset-relative part; the resolved key carries the database and
                # asset prefix as well and is what S3 measures. Refuse it here so an over-long key never
                # reaches get_object.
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

                # Prepare the S3 GetObject request parameters
                s3_params = {
                    'Bucket': auxasset_bucket_name,
                    'Key': object_key
                }

                # Add the "Range" header to the S3 GetObject request if it exists
                if range_header and range_header != None and range_header != "":
                    s3_params['Range'] = range_header

                # Fetch the file metadata from S3 first
                s3_response = s3_client.get_object(**s3_params)
                logger.info(s3_response)

                # Validate file extension and content type using the ContentType from S3 response
                content_type = s3_response.get('ContentType', 'application/octet-stream')
                if not validateUnallowedFileExtensionAndContentType(object_key, content_type):
                    message = "Unallowed file extension or content type in auxiliary preview file"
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
                    
                    # AUDIT LOG: Auxiliary preview stream (presigned URL redirect)
                    log_file_download_streamed(
                        event,
                        databaseId,
                        assetId,
                        object_key,
                        {
                            "streamType": "auxiliary_preview_presigned_url_redirect",
                            "fileSize": content_length,
                            "rangeHeader": range_header if range_header else None
                        }
                    )
                    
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
                # AUDIT LOG: Auxiliary preview stream (direct streaming)
                log_file_download_streamed(
                    event,
                    databaseId,
                    assetId,
                    object_key,
                    {
                        "streamType": "auxiliary_preview_direct_stream",
                        "fileSize": content_length,
                        "rangeHeader": range_header if range_header else None
                    }
                )
                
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
                    message = "Error Fetching Auxiliary Preview File from Path Provided"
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
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)