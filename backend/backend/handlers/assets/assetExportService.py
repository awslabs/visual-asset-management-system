# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from common.timestamps import utc_now
from common.pagingToken import bind_request, issue_token, read_token, InvalidPagingTokenError
from typing import Dict, List, Optional, Tuple, Any
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.s3MetadataKeys import VAMS_PRIMARY_TYPE_METADATA_KEY, decode_metadata_value
from common.s3PathPatterns import (
    PREVIEW_FILE_PATTERN,
    preview_file_has_allowed_extension,
    select_newest_preview_file,
)
from common.apiRoutes import API_ASSET_EXPORT
from common.dynamoDbMetadataKeys import HIDDEN_FIELD_PREFIX
from common.dynamodb import query_all_items, batch_get_items
from common.assetLocations import (
    contains, is_folder_location, normalize_base_prefix, normalize_location, relative_path_in,
)
from common.s3 import validateUnallowedFileExtensionAndContentType
from common.validators import validate
from common.s3 import region_routing_s3_client, bucket_region_fields, presigned_get_object_params
from common.compliance.quarantineGuard import (
    QuarantineBlockedResponse, check_quarantine_block, quarantine_refusal,
)
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from common.usageMetricsDownloads import count_download
from customLogging.auditLogging import audited_handler, log_action, log_file_download_bulk
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.bucketRegistrations import require_connected
from common.bucketOwnerMismatch import bucket_owner_mismatch_seen
from common.fileAttribution import nested_locations_of_asset
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, commonHeaders, validation_error_message
from models.common import VAMSAuthorizationDeniedResponse, VAMSAssetNotFoundResponse
from models.assetExport import (
    AssetExportRequestModel,
    AssetExportResponseModel,
    AssetExportAssetModel,
    AssetExportUnauthorizedAssetModel,
    AssetExportRelationshipModel,
    AssetExportFileModel,
    AssetExportMetadataItemModel
)

# Configure AWS clients with retry configuration
region = os.environ.get('AWS_REGION', 'us-east-1')

# Standardized retry configuration for all AWS clients
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

s3_client = region_routing_s3_client()
dynamodb = boto3.resource('dynamodb', config=retry_config)
dynamodb_client = boto3.client('dynamodb', config=retry_config)
lambda_client = boto3.client('lambda', config=retry_config)
logger = safeLogger(service_name="AssetExportService")

# Global variables for claims and roles
claims_and_roles = {}

# Bucket cache for performance optimization
bucket_cache = {}

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name, get_bucket_name
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_versions_table_name = get_table_name(ResourceKeys.ASSET_VERSIONS_STORAGE_TABLE)
    asset_file_versions_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSIONS_STORAGE_TABLE)
    asset_file_metadata_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    file_attribute_table_name = get_table_name(ResourceKeys.FILE_ATTRIBUTE_STORAGE_TABLE)
    asset_links_table_name = get_table_name(ResourceKeys.ASSET_LINKS_STORAGE_TABLE_V2)
    asset_links_metadata_table_name = get_table_name(ResourceKeys.ASSET_LINKS_METADATA_STORAGE_TABLE)
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_auxiliary_bucket_name = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)
    asset_links_function_name = os.environ["ASSET_LINKS_FUNCTION_NAME"]
    presigned_url_timeout = os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

# Initialize DynamoDB tables
asset_table = dynamodb.Table(asset_storage_table_name)
asset_versions_table = dynamodb.Table(asset_versions_table_name)
asset_file_versions_table = dynamodb.Table(asset_file_versions_table_name)
asset_links_table = dynamodb.Table(asset_links_table_name)
asset_links_metadata_table = dynamodb.Table(asset_links_metadata_table_name)
buckets_table = dynamodb.Table(s3_asset_buckets_table_name)

# Constants
# Export payloads at or below this size are returned inline as the JSON response body. Larger
# payloads are staged in the asset auxiliary bucket and delivered by redirecting to a presigned
# URL, the same delivery the download and stream APIs use. The REST API returns a Lambda response
# carrying isBase64Encoded as literal text, so a compressed base64 body is not readable by a
# client, and an inline body is additionally bounded by the 6 MB Lambda response limit.
INLINE_RESPONSE_MAX_BYTES = 102400  # 100KB
# Auxiliary-bucket prefix holding staged export payloads. The function's S3 put/get grant and the
# bucket's lifecycle expiry for staged payloads are scoped to this prefix
# (ASSET_EXPORT_STAGING_PREFIX in infra/config/config.ts), so the two values move together. The
# bucket's preview and viewer data sits under {databaseId}/, and the dot is a character no database
# ID can contain, so the expiry on this prefix never reaches a database's auxiliary data.
EXPORT_STAGING_PREFIX = "vams.assetExports/"
# Concurrency cap for parallel per-asset export work. Bounds Lambda memory; not a data cap.
MAX_PARALLEL_EXPORT_WORKERS = 10
# Concurrency cap for the per-file S3 calls within one asset. The two pools multiply, so an
# export issues at most MAX_PARALLEL_EXPORT_WORKERS * MAX_PARALLEL_FILE_WORKERS concurrent
# S3 calls. Bounds Lambda memory and thread usage; not a data cap.
MAX_PARALLEL_FILE_WORKERS = 10
# Per-call page size for the object-versions listing. A round-trip batch size, not a cap.
S3_LISTING_PAGE_SIZE = 1000
# Page cap for the asset-wide metadata and attribute reads. A query page is capped at 1 MB, so
# this admits far more rows than an asset carries in practice while keeping the loop bounded.
# Reaching it falls back to the per-file reads: an export that dropped the metadata of the rows
# past the cap reads, to a consumer of the bundle, as metadata the files never had.
ASSET_ROW_PREFETCH_MAX_PAGES = 25

#######################
# Utility Functions
#######################

def get_default_bucket_details(bucketId: str) -> Dict:
    """Get default S3 bucket details from database default bucket DynamoDB with caching"""
    global bucket_cache
    
    # Check cache first
    if bucketId in bucket_cache:
        logger.debug(f"Using cached bucket details for {bucketId}")
        return bucket_cache[bucketId]
    
    try:
        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(bucketId),
            Limit=1
        )
        bucket = bucket_response.get("Items", [{}])[0] if bucket_response.get("Items") else {}
        require_connected(bucket)
        bucket_id = bucket.get('bucketId')
        bucket_name = bucket.get('bucketName')
        base_assets_prefix = bucket.get('baseAssetsPrefix')

        if not bucket_name or not base_assets_prefix:
            raise VAMSGeneralErrorResponse("Database configuration invalid")
        
        base_assets_prefix = normalize_base_prefix(base_assets_prefix)

        bucket_details = {
            'bucketId': bucket_id,
            'bucketName': bucket_name,
            'baseAssetsPrefix': base_assets_prefix,
            **bucket_region_fields(bucket)
        }
        
        # Cache the result
        bucket_cache[bucketId] = bucket_details
        logger.debug(f"Cached bucket details for {bucketId}")
        
        return bucket_details
    except VAMSGeneralErrorResponse as e:
        raise e
    except Exception as e:
        logger.exception(f"Error getting bucket details: {e}")
        raise VAMSGeneralErrorResponse("Error retrieving bucket configuration")

def get_asset_with_permissions(databaseId: str, assetId: str, operation: str, claims_and_roles: Dict) -> Dict:
    """Get asset and verify permissions for the specified operation.

    Authorization is decided before existence, so a refused caller gets the same answer for a
    missing asset as for an existing one; for a missing one the request's identifiers stand in.
    """
    try:
        response = asset_table.get_item(Key={'databaseId': databaseId, 'assetId': assetId})
        asset = response.get('Item', {})
        
        # Fail closed: with no authenticated identity no authorization can be
        # evaluated, so deny rather than return the asset.
        if len(claims_and_roles["tokens"]) == 0:
            raise VAMSAuthorizationDeniedResponse("Not Authorized to access asset")

        if asset:
            asset["object__type"] = "asset"
            authorization_object = asset
        else:
            authorization_object = {'databaseId': databaseId, 'assetId': assetId, 'object__type': 'asset'}

        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if not casbin_enforcer.enforce(authorization_object, operation):
            raise VAMSAuthorizationDeniedResponse("Not Authorized to access asset")

        if not asset:
            raise VAMSAssetNotFoundResponse("Asset not found")

        return asset
    except VAMSGeneralErrorResponse as e:
        raise e
    except Exception as e:
        logger.exception(f"Error getting asset with permissions: {e}")
        raise VAMSGeneralErrorResponse("Error retrieving asset")

# The purpose an export continuation token is issued for, so it is read only by this export.
EXPORT_TOKEN_PURPOSE = "assetExport"

def create_pagination_token(last_index: int, asset_tree: List[Dict],
                            file_resume_after_key: Optional[str] = None) -> str:
    """Create pagination token

    Args:
        last_index: Index in the tree of the last asset this page finished.
        asset_tree: The flattened tree, carried so later pages need no second tree read.
        file_resume_after_key: Set when the page stopped part way through the NEXT asset's
            files; that asset's listing resumes after this key.
    """
    token_data = {
        'lastAssetIndex': last_index,
        'assetTree': asset_tree,
        'timestamp': utc_now().isoformat()
    }
    if file_resume_after_key:
        token_data['fileResumeAfterKey'] = file_resume_after_key
    return issue_token(token_data, purpose=EXPORT_TOKEN_PURPOSE)

def parse_pagination_token(token: str) -> Dict:
    """Read a pagination token this export issued for this caller and asset (common.pagingToken).
    Any other token is answered 400 "Invalid pagination token"."""
    token_data = read_token(token, purpose=EXPORT_TOKEN_PURPOSE)
    if not isinstance(token_data, dict):
        raise InvalidPagingTokenError()
    return token_data

def stage_export_payload(payload_bytes: bytes, databaseId: str, assetId: str) -> str:
    """Write an export payload to the auxiliary bucket and return a presigned URL for it"""
    object_key = f"{EXPORT_STAGING_PREFIX}{databaseId}/{assetId}/{uuid.uuid4().hex}.json"
    try:
        s3_client.put_object(
            Bucket=asset_auxiliary_bucket_name,
            Key=object_key,
            Body=payload_bytes,
            ContentType='application/json'
        )
        return s3_client.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': asset_auxiliary_bucket_name,
                'Key': object_key
            },
            ExpiresIn=int(presigned_url_timeout)
        )
    except Exception as e:
        logger.exception(f"Error staging export payload: {e}")
        raise VAMSGeneralErrorResponse("Error preparing the export payload for download")

def build_export_response(response_dict: Dict, databaseId: str, assetId: str) -> Dict:
    """Return the export payload inline, or redirect to a presigned URL when it is too large"""
    json_str = json.dumps(response_dict)
    payload_bytes = json_str.encode('utf-8')

    if len(payload_bytes) <= INLINE_RESPONSE_MAX_BYTES:
        return {
            'statusCode': 200,
            'headers': commonHeaders(),
            'body': json_str
        }

    logger.info(f"Staging export payload for presigned delivery (size: {len(payload_bytes)} bytes)")
    presigned_url = stage_export_payload(payload_bytes, databaseId, assetId)

    # 303 rather than 307: the export route is a POST, and 303 is the status that tells a client to
    # fetch the result with a GET. A 307 preserves the method, so the client would re-POST to the
    # presigned URL, which is signed for a GET and rejects it.
    return {
        'statusCode': 303,
        'headers': {
            **commonHeaders(),
            'Location': presigned_url
        },
        'body': json.dumps({
            'message': 'Export payload exceeds the inline response size and is available at the redirect target',
            'presignedExportPayloadUrl': presigned_url,
            'presignedExportPayloadExpiresIn': int(presigned_url_timeout)
        })
    }

#######################
# Asset Tree Functions
#######################

def get_asset_tree_via_lambda(databaseId: str, assetId: str, event: Dict, fetch_entire_subtrees: bool = False) -> Dict:
    """Cross-invoke asset links lambda to get child tree with permissions
    
    Args:
        databaseId: Database ID
        assetId: Asset ID
        event: Lambda event
        fetch_entire_subtrees: If True, fetch full tree. If False, only root + 1 level
    """
    try:
        # Create a proper API Gateway event structure for the asset links lambda
        # The asset links service expects a GET request with path and query parameters
        request_context = event['requestContext'].copy()
        
        # Override the HTTP method to GET (asset links service only handles GET requests)
        request_context['http'] = request_context.get('http', {}).copy()
        request_context['http']['method'] = 'GET'
        request_context['http']['path'] = f"/database/{databaseId}/assets/{assetId}/links"
        
        payload = {
            "pathParameters": {
                "databaseId": databaseId,
                "assetId": assetId
            },
            "queryStringParameters": {
                "childTreeView": "true" if fetch_entire_subtrees else "false"
            },
            "requestContext": request_context
        }
        
        # Identifiers and flags only: the payload embeds the request context, whose authorizer
        # block carries the caller's decoded token claims. Rendering it into the message puts
        # them past safeLogger, whose redaction walks the log record's keys.
        logger.info(
            f"Invoking asset links service {asset_links_function_name} for tree retrieval of "
            f"{databaseId}:{assetId} (full_tree={fetch_entire_subtrees})")

        response = lambda_client.invoke(
            FunctionName=asset_links_function_name,
            InvocationType='RequestResponse',
            Payload=json.dumps(payload).encode('utf-8')
        )
        
        # Log the raw response for debugging
        logger.info(f"Lambda invocation response status: {response.get('StatusCode')}")
        
        # Check for function errors
        if response.get('FunctionError'):
            logger.error(f"Lambda function error: {response.get('FunctionError')}")
            logger.error(f"Full response: {response}")
        
        stream = response.get('Payload', "")
        if not stream:
            logger.error("No payload in lambda response")
            raise VAMSGeneralErrorResponse("Error retrieving asset relationships: No response payload")
        
        # Read and parse the response
        response_str = stream.read().decode("utf-8")
        logger.info(f"Asset links response payload size: {len(response_str)} bytes")

        json_response = json.loads(response_str)
        status_code = json_response.get('statusCode')
        
        if status_code == 200:
            body = json.loads(json_response['body'])
            logger.info(f"Successfully retrieved asset tree with {len(body.get('children', []))} children")
            return body
        else:
            # Log detailed error information
            error_body = json_response.get('body', '')
            logger.error(f"Asset links service returned status {status_code}")
            logger.error(f"Error response body: {error_body}")
            
            # Try to parse error message from body
            try:
                error_details = json.loads(error_body) if isinstance(error_body, str) else error_body
                error_message = error_details.get('message', 'Unknown error')
                logger.error(f"Error message: {error_message}")
                raise VAMSGeneralErrorResponse(f"Error retrieving asset relationships")
            except:
                raise VAMSGeneralErrorResponse(f"Error retrieving asset relationships")
        
    except VAMSGeneralErrorResponse as e:
        raise e
    except json.JSONDecodeError as e:
        logger.exception(f"Failed to parse lambda response JSON: {e}")
        raise VAMSGeneralErrorResponse("Error retrieving asset relationships")
    except Exception as e:
        logger.exception(f"Error invoking asset links service: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving asset relationships")

def flatten_tree_to_list(tree_data: Dict, root_asset_id: str, root_database_id: str) -> List[Dict]:
    """Flatten tree structure to list of asset identifiers"""
    asset_list = []
    
    # Add root asset first
    asset_list.append({
        'assetId': root_asset_id,
        'databaseId': root_database_id,
        'isRoot': True
    })
    
    # Recursively add children
    def add_children(children_list: List[Dict]):
        for child in children_list:
            asset_list.append({
                'assetId': child['assetId'],
                'databaseId': child['databaseId'],
                'isRoot': False
            })
            if child.get('children'):
                add_children(child['children'])
    
    # Process children from tree
    if tree_data.get('children'):
        add_children(tree_data['children'])
    
    return asset_list

#######################
# Data Retrieval Functions
#######################

def batch_get_assets(asset_identifiers: List[Dict]) -> Dict[str, Dict]:
    """Batch get asset details for multiple assets.

    Keys the batch read leaves unresolved after its retry budget are read individually, so a
    throttled batch degrades to slower reads rather than to an export missing those assets.
    """
    asset_details = {}

    keys = [
        {
            'databaseId': item['databaseId'],
            'assetId': item['assetId']
        }
        for item in asset_identifiers
    ]

    try:
        rows, unresolved_keys = batch_get_items(dynamodb, asset_storage_table_name, keys)

        for item in rows:
            key = f"{item['databaseId']}:{item['assetId']}"
            asset_details[key] = item

        if unresolved_keys:
            logger.warning(
                f"{len(unresolved_keys)} asset keys unretrieved by batch get; reading them individually")
            asset_details.update(_get_assets_individually(unresolved_keys))

    except Exception as e:
        logger.exception(f"Error in batch get assets: {e}")
        # Fall back to individual gets
        asset_details.update(_get_assets_individually(keys))

    return asset_details


def _get_assets_individually(keys: List[Dict]) -> Dict[str, Dict]:
    """One get_item per key, keyed by ``databaseId:assetId``; a failed read is logged and skipped."""
    asset_details = {}
    for key in keys:
        try:
            response = asset_table.get_item(
                Key={'databaseId': key['databaseId'], 'assetId': key['assetId']}
            )
            if 'Item' in response:
                asset_details[f"{key['databaseId']}:{key['assetId']}"] = response['Item']
        except Exception as inner_e:
            logger.warning(f"Error getting asset {key['assetId']}: {inner_e}")
    return asset_details

# How many metadata keys one aggregated log line names. Rule 9: a metadata key is an identifier,
# so naming it is safe where rendering its value would not be -- but one asset can hold a great
# many rows, and a line that grows with the data is the same volume problem in another shape. The
# count is always reported in full.
ABSENT_FIELD_LOG_KEY_SAMPLE = 25


def log_absent_stored_fields(absent_keys_by_field: Dict[str, List[str]], subject: str) -> None:
    """Report one entity's malformed stored metadata rows in one line per absent attribute.

    An export is what a customer takes off the platform, so a row that could not be read in full
    has to be findable afterwards. Reporting per row emitted a line for every legacy row of every
    exported asset, so the log volume scaled with the export; the count, plus enough keys to begin
    repairing them, is what an operator needs and neither requires a line per row.

    Args:
        absent_keys_by_field: Stored attribute name -> metadata keys of the rows that lack it.
        subject: Identifiers of the entity the rows belong to.
    """
    for field_name in sorted(absent_keys_by_field):
        keys = absent_keys_by_field[field_name]
        if not keys:
            continue
        sample = [str(key) for key in keys[:ABSENT_FIELD_LOG_KEY_SAMPLE]]
        remainder = len(keys) - len(sample)
        more = f" (+{remainder} more)" if remainder > 0 else ""
        logger.warning(
            f"{len(keys)} stored metadata row(s) for {subject} carry no {field_name}; exported "
            f"with that attribute null. Keys: {', '.join(sample)}{more}")

def get_asset_metadata(databaseId: str, assetId: str) -> Dict:
    """Get asset-level metadata using new table structure"""
    try:
        # Composite key for asset metadata: databaseId:assetId:/
        composite_key = f"{databaseId}:{assetId}:/"
        
        # Query using GSI
        response = dynamodb_client.query(
            TableName=asset_file_metadata_table_name,
            IndexName='DatabaseIdAssetIdFilePathIndex',
            KeyConditionExpression='#pk = :pkValue',
            ExpressionAttributeNames={'#pk': 'databaseId:assetId:filePath'},
            ExpressionAttributeValues={':pkValue': {'S': composite_key}}
        )
        
        # Deserialize and convert to dict. Stored attributes are read with .get: a row written by
        # an earlier release can carry no metadataValue, and subscripting one raised a KeyError the
        # handler below answered with an empty dict -- so ONE such row exported the asset as though
        # it held no metadata at all, which is what a consumer of the bundle would then believe. A
        # row is kept with what it has and reported, matching the metadata GET, which returns an
        # absent attribute as null rather than inventing a value for it.
        #
        # The stored value TYPE is carried out alongside the value rather than dropped, because the
        # export bundle has to report it and cannot recover it later. Defaulting it at the bundle
        # boundary labels a row of unknown type as 'string', which is a claim about the data that
        # nothing checked -- see the asset-link path and assetVersions.get_asset_metadata_version,
        # both of which report an absent type as null.
        metadata = {}
        absent_keys_by_field = {}
        deserializer = TypeDeserializer()
        for item in response.get('Items', []):
            deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
            metadata_key = deserialized.get('metadataKey')
            if metadata_key is None:
                logger.warning(
                    f"Skipping a stored metadata row with no metadataKey for {databaseId}:{assetId}")
                continue
            for field_name in ('metadataValue', 'metadataValueType'):
                if field_name not in deserialized:
                    absent_keys_by_field.setdefault(field_name, []).append(metadata_key)
            metadata[metadata_key] = {
                'value': deserialized.get('metadataValue'),
                'valueType': deserialized.get('metadataValueType'),
            }

        log_absent_stored_fields(absent_keys_by_field, f"{databaseId}:{assetId}")
        return metadata
    except Exception as e:
        logger.exception(f"Error reading asset metadata for {databaseId}:{assetId}: {e}")
        return {}

def deserialize_stored_rows(items: List[Dict]) -> List[Dict]:
    """Convert low-level DynamoDB rows to plain dicts"""
    deserializer = TypeDeserializer()
    return [{k: deserializer.deserialize(v) for k, v in item.items()} for item in items]


def build_metadata_block(rows: List[Dict], subject: str,
                         absent_keys_by_field: Optional[Dict[str, List[str]]] = None) -> Dict:
    """Build one entity's exported metadata block from its stored rows.

    Read with .get, and carry the stored value type out alongside the value, for the same
    reasons as the asset-level metadata above: one row lacking metadataValue used to empty the
    file's whole metadata block in the exported bundle, and a type defaulted at the bundle
    boundary asserts a type the row never had.

    Args:
        rows: Deserialized stored rows for one entity.
        subject: Identifiers of the entity the rows belong to, for logging.
        absent_keys_by_field: When supplied, the malformed rows accumulate here and the caller
            reports them. An asset-wide read reports once for the asset instead of once per file
            path, so the log volume does not grow with the asset's file count.
    """
    metadata = {}
    report_here = absent_keys_by_field is None
    if report_here:
        absent_keys_by_field = {}
    for deserialized in rows:
        metadata_key = deserialized.get('metadataKey')
        if metadata_key is None:
            logger.warning(
                f"Skipping a stored metadata row with no metadataKey for {subject}")
            continue
        for field_name in ('metadataValue', 'metadataValueType'):
            if field_name not in deserialized:
                absent_keys_by_field.setdefault(field_name, []).append(metadata_key)
        metadata[metadata_key] = {
            'value': deserialized.get('metadataValue'),
            'valueType': deserialized.get('metadataValueType'),
        }

    if report_here:
        log_absent_stored_fields(absent_keys_by_field, subject)
    return metadata


def build_attribute_block(rows: List[Dict]) -> Dict:
    """Build one file's exported attribute block from its stored rows.

    Handles both attributeKey and metadataKey field names for compatibility. The stored value
    type is carried out with the value so the export bundle reports the row's own type instead
    of defaulting it -- an absent type is null, as everywhere else.
    """
    attributes = {}
    for deserialized in rows:
        key = deserialized.get('attributeKey', deserialized.get('metadataKey'))
        value = deserialized.get('attributeValue', deserialized.get('metadataValue'))
        value_type = deserialized.get(
            'attributeValueType', deserialized.get('metadataValueType'))
        if key:
            attributes[key] = {'value': value, 'valueType': value_type}

    return attributes


def query_asset_file_rows(table_name: str, databaseId: str, assetId: str) -> Optional[List[Dict]]:
    """Read every stored row of one asset from the DatabaseIdAssetIdIndex GSI.

    One paginated query reads a whole table's rows for the asset, so the read cost of an asset is
    independent of how many files it holds.

    Returns:
        The asset's deserialized rows, or None when the row set could not be read in full --
        the caller answers that by reading each file individually rather than exporting a
        metadata block that is missing rows.
    """
    query_kwargs = {
        'TableName': table_name,
        'IndexName': 'DatabaseIdAssetIdIndex',
        'KeyConditionExpression': '#pk = :pkValue',
        'ExpressionAttributeNames': {'#pk': 'databaseId:assetId'},
        'ExpressionAttributeValues': {':pkValue': {'S': f"{databaseId}:{assetId}"}}
    }
    items = []
    pages = 0
    try:
        while True:
            response = dynamodb_client.query(**query_kwargs)
            items.extend(response.get('Items', []))
            pages += 1
            # Presence, not value: DynamoDB omits the key entirely on the final page.
            if 'LastEvaluatedKey' not in response:
                return deserialize_stored_rows(items)
            if pages >= ASSET_ROW_PREFETCH_MAX_PAGES:
                logger.warning(
                    f"Asset-wide row read for {databaseId}:{assetId} stopped at the "
                    f"{ASSET_ROW_PREFETCH_MAX_PAGES}-page cap with pages remaining; reading "
                    f"the page's files individually instead")
                return None
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    except Exception as e:
        logger.exception(
            f"Error reading stored rows for {databaseId}:{assetId} from {table_name}: {e}")
        return None


def group_rows_by_file_path(rows: List[Dict]) -> Dict[str, List[Dict]]:
    """Group an asset's stored rows by the filePath component of their composite key"""
    grouped = {}
    for deserialized in rows:
        composite = deserialized.get('databaseId:assetId:filePath', '')
        parts = composite.split(':', 2)
        if len(parts) != 3:
            continue
        grouped.setdefault(parts[2], []).append(deserialized)
    return grouped


def prefetch_file_metadata(databaseId: str, assetId: str) -> Optional[Dict[str, Dict]]:
    """Read an asset's file metadata in one query, keyed by asset-relative file path"""
    rows = query_asset_file_rows(asset_file_metadata_table_name, databaseId, assetId)
    if rows is None:
        return None
    absent_keys_by_field = {}
    blocks = {
        file_path: build_metadata_block(
            path_rows, f"{databaseId}:{assetId}:{file_path}", absent_keys_by_field)
        for file_path, path_rows in group_rows_by_file_path(rows).items()
    }
    log_absent_stored_fields(absent_keys_by_field, f"the files of {databaseId}:{assetId}")
    return blocks


def prefetch_file_attributes(databaseId: str, assetId: str) -> Optional[Dict[str, Dict]]:
    """Read an asset's file attributes in one query, keyed by asset-relative file path"""
    rows = query_asset_file_rows(file_attribute_table_name, databaseId, assetId)
    if rows is None:
        return None
    return {
        file_path: build_attribute_block(path_rows)
        for file_path, path_rows in group_rows_by_file_path(rows).items()
    }


def get_file_metadata(databaseId: str, assetId: str, relative_path: str,
                      prefetched: Optional[Dict[str, Dict]] = None) -> Dict:
    """Get file-specific metadata using new table structure

    Args:
        databaseId: The database ID
        assetId: The asset ID
        relative_path: The asset-relative file path
        prefetched: The asset's metadata blocks keyed by file path, as
            prefetch_file_metadata returns them. Supplied, the block is an in-memory lookup
            and no query is issued.
    """
    try:
        # Ensure relative_path starts with /
        if not relative_path.startswith('/'):
            relative_path = '/' + relative_path

        if prefetched is not None:
            return prefetched.get(relative_path, {})

        # Composite key for file metadata: databaseId:assetId:/path/to/file
        composite_key = f"{databaseId}:{assetId}:{relative_path}"

        # Query using GSI
        response = dynamodb_client.query(
            TableName=asset_file_metadata_table_name,
            IndexName='DatabaseIdAssetIdFilePathIndex',
            KeyConditionExpression='#pk = :pkValue',
            ExpressionAttributeNames={'#pk': 'databaseId:assetId:filePath'},
            ExpressionAttributeValues={':pkValue': {'S': composite_key}}
        )

        return build_metadata_block(
            deserialize_stored_rows(response.get('Items', [])),
            f"{databaseId}:{assetId}:{relative_path}")
    except Exception as e:
        logger.exception(
            f"Error reading file metadata for {databaseId}:{assetId}:{relative_path}: {e}")
        return {}


def get_file_attributes(databaseId: str, assetId: str, relative_path: str,
                        prefetched: Optional[Dict[str, Dict]] = None) -> Dict:
    """Get file attributes using new file attributes table

    Args:
        databaseId: The database ID
        assetId: The asset ID
        relative_path: The asset-relative file path
        prefetched: The asset's attribute blocks keyed by file path, as
            prefetch_file_attributes returns them. Supplied, the block is an in-memory lookup
            and no query is issued.
    """
    try:
        # Ensure relative_path starts with /
        if not relative_path.startswith('/'):
            relative_path = '/' + relative_path

        if prefetched is not None:
            return prefetched.get(relative_path, {})

        # Composite key for file attributes: databaseId:assetId:/path/to/file
        composite_key = f"{databaseId}:{assetId}:{relative_path}"

        # Query using GSI
        response = dynamodb_client.query(
            TableName=file_attribute_table_name,
            IndexName='DatabaseIdAssetIdFilePathIndex',
            KeyConditionExpression='#pk = :pkValue',
            ExpressionAttributeNames={'#pk': 'databaseId:assetId:filePath'},
            ExpressionAttributeValues={':pkValue': {'S': composite_key}}
        )

        return build_attribute_block(deserialize_stored_rows(response.get('Items', [])))
    except Exception as e:
        logger.warning(f"Error getting file attributes for {relative_path}: {e}")
        return {}

def get_asset_version_info(databaseId: str, assetId: str, versionId: str) -> Optional[Dict]:
    """Get asset version information using the table PK (databaseId:assetId is now the table PK)"""
    try:
        composite_key = f"{databaseId}:{assetId}"
        response = asset_versions_table.query(
            KeyConditionExpression=Key('databaseId:assetId').eq(composite_key) & Key('assetVersionId').eq(versionId),
            Limit=1
        )

        items = response.get('Items', [])
        return items[0] if items else None
    except Exception as e:
        logger.warning(f"Error getting version info for {databaseId}:{assetId} version {versionId}: {e}")
        return None

def version_entry_key(file_key) -> str:
    """The key a version entry is compared and deduplicated by: its path with exactly one leading '/'
    removed, the key's part after the asset's location. The same rule as assetVersions.version_entry_key:
    'x' and the legacy '/x' name one file, '//x' names the key with an empty segment after the location."""
    file_key = str(file_key or '')
    return file_key[1:] if file_key.startswith('/') else file_key


def stored_version_entry_key(file_key) -> str:
    """The form a version entry is stored and handed out in ('x', or '//x' for a key whose first segment
    after the location is empty), as assetVersions.stored_version_entry_key."""
    key = version_entry_key(file_key)
    return '/' + key if key.startswith('/') else key


def names_no_file(file_key) -> bool:
    """Whether a version entry's key is made only of '/' (or is empty): the asset root, not a file."""
    return not str(file_key or '').strip('/')


def collapse_version_entries(items: List[Dict]) -> List[Dict]:
    """The rows of an asset version's files, one per file, keyed by version_entry_key.

    A version a file list created before #1795 can name one file both as '/a.txt' and 'a.txt' (D1),
    and can hold a '/' row that names no file. The row stored in the current form
    (stored_version_entry_key) wins, the first one read otherwise, and a row that names no file is
    left out. '//a.txt' is another file and stays its own entry.
    """
    chosen: Dict[str, Dict] = {}
    for item in items:
        stored_key = str(item.get('fileKey') or '')
        if names_no_file(stored_key):
            continue
        relative_key = version_entry_key(stored_key)
        if relative_key not in chosen or stored_key == stored_version_entry_key(stored_key):
            chosen[relative_key] = item
    return list(chosen.values())


def get_asset_file_versions(databaseId: str, assetId: str, assetVersionId: str) -> Optional[Dict]:
    """Get file versions for a specific asset version using the table PK (databaseId:assetId:assetVersionId is now the table PK)

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID

    Returns:
        Dictionary with file versions or None if not found
    """
    try:
        # Create composite key for the table PK query (no IndexName needed)
        version_composite_key = f"{databaseId}:{assetId}:{assetVersionId}"

        # Page to exhaustion: a version snapshot can hold more files than fit in one
        # 1 MB query page, and a partial list would drop files from the export.
        items = query_all_items(
            asset_file_versions_table,
            KeyConditionExpression=Key('databaseId:assetId:assetVersionId').eq(version_composite_key)
        )

        if not items:
            return None

        # The key is handed out in the form new entries are stored in (stored_version_entry_key), once
        # per file; an entry stored before #1795 can carry a leading slash ('/x' for 'x').
        files = []
        for item in collapse_version_entries(items):
            file_info = {
                'relativeKey': stored_version_entry_key(item.get('fileKey')),
                'versionId': item.get('versionId'),
                'size': item.get('size'),
                'lastModified': item.get('lastModified'),
                'etag': item.get('etag')
            }
            files.append(file_info)
        
        return {
            'assetId': assetId,
            'assetVersionId': assetVersionId,
            'files': files,
            'createdAt': items[0].get('createdAt') if items else utc_now().isoformat()
        }
        
    except Exception as e:
        logger.exception(f"Error getting asset file versions: {e}")
        return None

def list_s3_files(bucket: str, prefix: str, max_objects: Optional[int] = None,
                  start_after_key: Optional[str] = None,
                  exclude_folders: bool = False, nested=None) -> List[Dict]:
    """List the current version of every object under an asset prefix

    A single paginated list_object_versions walk carries VersionId inline for each key, so the
    listing costs no per-object call (the pattern assetVersions.list_s3_files_with_versions
    uses). Only the IsLatest content version of a key is returned, so a key whose latest entry is
    a delete marker is not listed. primaryType lives in the object's own metadata and is filled
    in separately.

    Args:
        bucket: The S3 bucket name
        prefix: The asset's S3 key prefix
        max_objects: Optional ceiling on the objects listed. One object beyond the ceiling is
            returned when more remain, so a caller can tell a full page from the last one.
        start_after_key: Resume the listing after this key, as returned by a previous page.
        exclude_folders: Drop folder-marker rows (keys ending in '/') from the result, and do not
            count them against `max_objects`. Set this when the caller is going to discard folders
            anyway: a marker that is listed, counted, and then filtered out has spent a unit of the
            caller's budget and returned nothing for it. Every asset prefix carries at least its own
            root marker, which is why the export was returning exactly one fewer file than requested
            at every page size.

        nested: The asset's ``NestedLocations``. A key another asset's location holds is that asset's
            file, not this asset's: it is left out before it is built or counted against
            `max_objects`, as every file route leaves it out.

    Returns:
        List of file dictionaries in S3 key order.
    """
    files = []

    try:
        # The listing prefix is the location key without a stored leading '/', the keys uploads write and the
        # file routes act on (#2240); a single-file location also matches keys that only share its
        # characters, so each listed key is kept only when the location holds it
        location = prefix = normalize_location(prefix)
        single_file = not is_folder_location(location)

        list_kwargs = {'Bucket': bucket, 'Prefix': prefix, 'MaxKeys': S3_LISTING_PAGE_SIZE}
        if start_after_key:
            list_kwargs['KeyMarker'] = start_after_key

        limit = None if max_objects is None else max_objects + 1
        # Rows counted against `limit`. Tracked separately from len(files) because a listed row that
        # the caller never receives as a file entry must not consume the caller's budget.
        spending_count = 0

        while True:
            response = s3_client.list_object_versions(**list_kwargs)

            for version in response.get('Versions', []):
                # The current state of a key is its IsLatest entry; every other entry is an
                # older version of a key already accounted for.
                if not version.get('IsLatest'):
                    continue

                key = version['Key']
                # KeyMarker is exclusive, so this only guards a resumed listing against
                # repeating the key the previous page stopped on.
                if start_after_key and key <= start_after_key:
                    continue

                if single_file and not contains(location, key):
                    continue

                if nested is not None and not nested.keep(key):
                    continue

                is_folder = key.endswith('/')

                # Dropped before the row is built, so it is neither returned nor counted against
                # the limit below. Skipping it after the count is what produced the shortfall.
                if is_folder and exclude_folders:
                    continue

                relative_path = key
                if single_file:
                    relative_path = relative_path_in(location, key)
                elif relative_path.startswith(prefix):
                    # One '/' added after the folder, so a key with an empty segment right after it is
                    # '//x', the path that names it (#1977)
                    relative_path = relative_path_in(location, relative_path) or '/' + relative_path[len(prefix):]

                item = {
                    'fileName': os.path.basename(key),
                    'key': key,
                    'relativePath': relative_path,
                    'isFolder': is_folder,
                    'dateCreatedCurrentVersion': version['LastModified'].isoformat(),
                    'storageClass': version.get('StorageClass', 'STANDARD'),
                    'versionId': version.get('VersionId', 'null'),
                    'isArchived': False,
                    'primaryType': None
                }

                if not is_folder:
                    item['size'] = version.get('Size')

                files.append(item)

                # The ceiling counts rows the CALLER will get a file entry for, not rows listed. A
                # `.previewFile.` companion is listed (its base file's entry needs it) but folded into
                # that entry, so counting it here starved the budget by one file per companion.
                if spends_file_budget(item, include_folders=not exclude_folders):
                    spending_count += 1

                if limit is not None and spending_count >= limit:
                    return files

            if not response.get('IsTruncated'):
                break

            list_kwargs['KeyMarker'] = response.get('NextKeyMarker')
            list_kwargs['VersionIdMarker'] = response.get('NextVersionIdMarker')

    except Exception as e:
        logger.exception(f"Error listing S3 files: {e}")
        # A listing S3 refused on the bucket owner is not an empty asset: the export answers the 403
        if bucket_owner_mismatch_seen():
            raise

    return files


def enrich_files_with_primary_type(bucket: str, files: List[Dict]) -> None:
    """Fill in each listed file's primaryType from its S3 object metadata

    primaryType is stored in the object's user metadata, which no listing returns, so it takes
    one HeadObject per file -- one of the two per-file S3 calls the export makes, the other being
    the blocklist head a file about to be signed pays. The calls run through a bounded pool.
    Folder markers carry no primary type and are skipped.
    """
    targets = [file for file in files if not file['isFolder']]
    if not targets:
        return

    def _read_primary_type(file_item):
        try:
            version_info = s3_client.head_object(Bucket=bucket, Key=file_item['key'])
            metadata = version_info.get('Metadata', {})
            primary_type = decode_metadata_value(metadata.get(VAMS_PRIMARY_TYPE_METADATA_KEY, ''))
            file_item['primaryType'] = primary_type if primary_type else None
        except Exception as e:
            logger.warning(f"Error getting object metadata for {file_item['key']}: {e}")
            file_item['primaryType'] = None

    max_workers = min(MAX_PARALLEL_FILE_WORKERS, len(targets))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        list(executor.map(_read_primary_type, targets))

def file_type_allowed_for_download(bucket: str, key: str, version_id: str,
                                   database_id: str, asset_id: str) -> bool:
    """Whether a file about to receive an export download URL passes the executable blocklist.

    The check `downloadAsset.py` makes before it signs: one HeadObject on the version
    `generate_presigned_url` pins (an unversioned bucket lists 'null', which is not a VersionId),
    then `validateUnallowedFileExtensionAndContentType` on the key and the reported ContentType.
    False withholds the URL -- for a blocklisted file, and for a file whose head failed, so a
    type that cannot be verified is never read as a pass. Both are logged with identifiers and
    the file's extension only, never the key or file name. A failed head withholds this file
    alone, whatever raised: the pass over the asset continues, the way the primaryType read's does.
    """
    params = {
        'Bucket': bucket,
        'Key': key
    }

    if version_id and version_id != 'null':
        params['VersionId'] = version_id

    try:
        head = s3_client.head_object(**params)
    except Exception as e:
        # An S3 error is named by its code, anything else -- a botocore timeout or connection
        # error that outlived the retries -- by its class. Neither carries the key; the message
        # of a transport error names the request URL, which does.
        reason = (e.response.get('Error', {}).get('Code', 'ClientError')
                  if isinstance(e, ClientError) else type(e).__name__)
        logger.warning(
            f"Export did not sign a file of asset {asset_id} in database {database_id}: "
            f"HeadObject failed with {reason}")
        return False

    if validateUnallowedFileExtensionAndContentType(key, head.get('ContentType', '')):
        return True

    logger.warning(
        f"Export withheld download URL for blocklisted file type: asset {asset_id} in database "
        f"{database_id}, extension '{os.path.splitext(key)[1].lower()}'")
    return False

def mark_files_allowed_for_download(bucket: str, files: List[Dict],
                                    database_id: str, asset_id: str) -> None:
    """Set each live file's downloadAllowed from the executable blocklist, through a bounded pool.

    The HeadObject behind `file_type_allowed_for_download` is paid once per file the signing
    loop will consider -- a non-folder, non-archived file -- and the calls run through the same
    pool as the primaryType read, the way `downloadAsset.py` fans the identical head out for a
    bulk download: an asset holds thousands of files and serial round trips exceed the API
    Gateway integration timeout. A file the pass does not visit carries no flag, which the loop
    reads as not allowed, so a file is signed only when its own head and check passed.
    """
    targets = [file for file in files
               if not file['isFolder'] and not file.get('isArchived', False)]
    if not targets:
        return

    def _mark(file_item):
        file_item['downloadAllowed'] = file_type_allowed_for_download(
            bucket, file_item['key'], file_item['versionId'], database_id, asset_id)

    max_workers = min(MAX_PARALLEL_FILE_WORKERS, len(targets))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        list(executor.map(_mark, targets))

def generate_presigned_url(bucket: str, key: str, version_id: str) -> Optional[str]:
    """Generate presigned URL for file download"""
    try:
        params = {
            'Bucket': bucket,
            'Key': key
        }
        
        if version_id and version_id != 'null':
            params['VersionId'] = version_id

        # A download URL saves the file under its own name (an attachment disposition); SVG keys
        # also get the image/svg+xml type (common.s3)
        url = s3_client.generate_presigned_url(
            'get_object',
            Params=presigned_get_object_params(params, attachment=True),
            ExpiresIn=int(presigned_url_timeout)
        )
        
        return url
    except Exception as e:
        logger.warning(f"Error generating presigned URL for {key}: {e}")
        return None

def get_asset_link_metadata(assetLinkId: str) -> Dict:
    """Get all metadata for an asset link"""
    try:
        response = asset_links_metadata_table.query(
            KeyConditionExpression=Key('assetLinkId').eq(assetLinkId)
        )
        
        # Stored attributes are read with .get: a row written by an earlier release can carry no
        # metadataValue or metadataValueType, and subscripting either raised a KeyError the handler
        # below answered with an empty dict -- so ONE such row exported the link as though it
        # carried no metadata. Absent is reported as null, matching the metadata GET.
        metadata = {}
        absent_keys_by_field = {}
        for item in response.get('Items', []):
            metadata_key = item.get('metadataKey')
            if metadata_key is None:
                logger.warning(
                    f"Skipping a stored asset link metadata row with no metadataKey for link "
                    f"{assetLinkId}")
                continue
            for field_name in ('metadataValue', 'metadataValueType'):
                if field_name not in item:
                    absent_keys_by_field.setdefault(field_name, []).append(metadata_key)
            metadata[metadata_key] = {
                'valueType': item.get('metadataValueType'),
                'value': item.get('metadataValue')
            }

        log_absent_stored_fields(absent_keys_by_field, f"asset link {assetLinkId}")
        return metadata
    except Exception as e:
        logger.exception(f"Error reading asset link metadata for link {assetLinkId}: {e}")
        return {}

def is_preview_file(file_path: str) -> bool:
    """Determine if a file is a preview file based on its path"""
    return PREVIEW_FILE_PATTERN in file_path

def get_base_file_for_preview(preview_file_path: str) -> str:
    """Get the base file path for a preview file"""
    return preview_file_path.split(PREVIEW_FILE_PATTERN)[0]

def is_allowed_preview_extension(file_path: str) -> bool:
    """Check if a preview file has an allowed extension (after each .previewFile. marker)"""
    return preview_file_has_allowed_extension(file_path)

def spends_file_budget(file: Dict, include_folders: bool = False) -> bool:
    """Whether a listed row costs the caller one unit of `maxFiles`.

    A row costs budget exactly when the caller gets a file entry back for it. Two kinds may not:

    * **`.previewFile.` companions** never do. They ARE listed — `preview_lookup` needs them to
      attach a `previewFile` to their base file's entry — but are then folded into that entry rather
      than returned as files of their own.
    * **folder markers** do only when the request asked for them. With `includeFolderFiles` false
      they are excluded from the listing outright (`list_s3_files(exclude_folders=...)`) so they never
      reach here; with it true they are returned as entries and legitimately cost budget.

    `include_folders` must therefore track `request_model.includeFolderFiles` at every call site. A
    predicate that excluded folders unconditionally let an `includeFolderFiles=True` page return more
    rows than `maxFiles`, which the export's own tests caught.

    MEASURED on a 4,100-file asset carrying one companion: `maxFiles=3` returned 2 and `maxFiles=10`
    returned 9, the companion visible only as
    `previewFile: /group000/sub0/part00000.glb.previewFile.png` on its base file's entry.

    Both tests read the key alone, so this costs nothing and cannot page unboundedly: a companion
    exists only alongside a base file, which bounds the uncounted rows at one per counted row.
    """
    if is_preview_file(file['key']):
        return False
    if file['isFolder']:
        return include_folders
    return True


def row_count_for_budget(files: List[Dict], budget: int,
                         include_folders: bool = False) -> int:
    """How many listed ROWS to take so that `budget` budget-spending files are included.

    The budget is counted in files the caller receives; the list is indexed in rows. Trailing rows
    that spend nothing are pulled in with the file they belong to, which is what keeps a base file
    and its previews together — a companion left behind would be dropped entirely, because the next
    page holds no base file to attach it to.
    """
    if budget <= 0:
        return 0
    spent = 0
    for index, file in enumerate(files):
        if spends_file_budget(file, include_folders):
            spent += 1
            if spent == budget:
                end = index + 1
                while end < len(files) and not spends_file_budget(files[end], include_folders):
                    end += 1
                return end
    return len(files)


def cut_before_preview_group(files: List[Dict], cut: int) -> int:
    """Move a truncation point back so a file is not separated from its preview files

    A preview key is its base file's key plus the preview suffix, so S3 lists the previews
    immediately after the file they belong to. A cut inside that run exports the base file with
    no preview and drops the preview entirely, because the page that carries it holds no base
    file to attach it to. Backing the cut up to the start of the run defers the whole group to
    the next page. A cut that would leave the page with no files is kept as it is: an empty page
    cannot advance the listing.
    """
    boundary = cut
    while 0 < boundary < len(files) and is_preview_file(files[boundary]['key']):
        boundary -= 1
    return boundary if boundary > 0 else cut

#######################
# Main Export Logic
#######################

def apply_file_filters(files: List[Dict], request_model: AssetExportRequestModel,
                       defer_primary_type_filter: bool = False) -> List[Dict]:
    """Apply filtering to files based on request parameters

    Args:
        files: The listed files
        request_model: The parsed export request
        defer_primary_type_filter: Skip the filter that selects on primaryType. Every other
            filter reads only what the listing carries, so deferring this one leaves a set that
            can be filtered before primaryType has been read for it.
    """
    filtered_files = []

    for file in files:
        # Filter 1: Exclude folders if not requested
        if file['isFolder'] and not request_model.includeFolderFiles:
            continue

        # Filter 2: Include only files with primaryType if requested
        if (not defer_primary_type_filter and request_model.includeOnlyPrimaryTypeFiles
                and not file.get('primaryType')):
            continue

        # Filter 3: Filter by extensions if provided
        if request_model.fileExtensions and not file['isFolder']:
            file_ext = os.path.splitext(file['fileName'])[1].lower()
            if file_ext not in [ext.lower() if ext.startswith('.') else f".{ext.lower()}" for ext in request_model.fileExtensions]:
                continue
        
        # Filter 4: Exclude archived files unless explicitly requested
        if file.get('isArchived', False) and not request_model.includeArchivedFiles:
            continue
        
        filtered_files.append(file)
    
    return filtered_files

def process_asset_batch(
    asset_identifiers: List[Dict],
    request_model: AssetExportRequestModel,
    claims_and_roles: Dict,
    event: Dict,
    file_budget: Optional[int] = None,
    start_after_key: Optional[str] = None
) -> Tuple[List[Dict], Dict]:
    """Process a batch of assets and gather all related data

    Files are listed before any of them is read, so the page's file budget is spent on the
    assets that fit it and an asset the page has no room for is never read at all. An asset
    holding more files than the budget is exported across successive pages: its entry reports
    files_truncated, and the returned page state names the key its listing resumes after.

    Presigned download URLs are issued only for a distributable asset's files, only for a file
    whose extension and content type pass the executable blocklist, and every URL issued is
    written to the file download audit log -- the controls the dedicated download routes apply.
    A non-distributable asset is still exported, with its files carrying no URL and its entry
    reporting isdistributable false; a blocklisted file stays in the listing with no URL.

    Args:
        asset_identifiers: The assets to process, in tree order
        request_model: The parsed export request
        claims_and_roles: The caller's claims
        event: The API Gateway event, which the download audit entries attribute to the caller
        file_budget: Maximum files this page may export across the whole batch. None exports
            every file of every asset in the batch.

            Spent on LISTED rows. Folder markers are excluded from the listing when the request
            does not ask for them, so `maxFiles=N` yields exactly N files for an ordinary request
            — previously each asset's own root marker consumed a unit and was then filtered out,
            costing exactly one file per asset at every page size.

            Two filters still consume budget from rows they later drop, and neither can be moved
            into the listing the way folders were:

            * `fileExtensions` reads the key, so it COULD be applied at listing time, but doing so
              makes the walk unbounded — an asset whose keys all fail the filter would be paged end
              to end to fill one page. Left as is deliberately.
            * `includeOnlyPrimaryTypeFiles` cannot be known from a listing at all; primaryType is
              per-object metadata read by `enrich_files_with_primary_type` after the budget is
              spent.

            So a request carrying either of those may return fewer than `maxFiles` items. The
            remainder is not lost — the continuation token carries it.
        start_after_key: Resume the FIRST asset's file listing after this key. Only meaningful
            when the batch holds the single asset a previous page stopped part way through.

    Returns:
        (exported assets in batch order, page state). Page state carries
        'lastCompletedPosition' -- the batch position of the last asset the page finished, -1
        when none did -- and 'resumeAfterKey', set when the last exported asset's file list is
        partial.
    """

    # Step 1: Batch get all asset details
    logger.info(f"Processing batch of {len(asset_identifiers)} assets")
    asset_details = batch_get_assets(asset_identifiers)

    # Step 2: Create enforcer once and run Casbin checks (sequential, CPU-bound)
    casbin_enforcer = CasbinEnforcer(claims_and_roles) if len(claims_and_roles["tokens"]) > 0 else None

    authorized_assets = {}      # batch position -> (asset_info, asset) for parallel I/O
    entries = {}                # batch position -> exported entry
    resolved_positions = set()  # positions that consume no file budget: missing or unauthorized

    for position, asset_info in enumerate(asset_identifiers):
        asset_key = f"{asset_info['databaseId']}:{asset_info['assetId']}"
        asset = asset_details.get(asset_key)

        if not asset:
            logger.warning(f"Asset not found: {asset_info['assetId']}")
            resolved_positions.add(position)
            continue

        asset["object__type"] = "asset"
        # Default deny: only authorize if enforcer exists AND grants access
        if casbin_enforcer and casbin_enforcer.enforce(asset, "GET"):
            # Single choke point for the quarantine block: every asset whose files are about to
            # be signed passes here once, after its Tier-2 check. A quarantined asset without a
            # granted exception fails the whole export before any presigned GET URL is minted.
            # An export that mints no file URLs delivers no file bytes and is not blocked.
            if request_model.generatePresignedUrls:
                check_quarantine_block(asset_info['databaseId'], asset_info['assetId'])
            authorized_assets[position] = (asset_info, asset)
        else:
            logger.warning(f"Permission denied for asset {asset_info['assetId']}")
            resolved_positions.add(position)
            entries[position] = {
                'assetId': asset_info['assetId'],
                'databaseId': asset_info['databaseId'],
                'unauthorizedAsset': True
            }

    # Step 3: List each authorized asset's files, in batch position order and a worker-pool
    # chunk at a time. Listing stops after the chunk that fills the file budget, so the page
    # lists at most one chunk beyond what it can export.
    def _list_single_asset(position):
        """List one authorized asset's files (I/O-bound, suitable for threading)."""
        asset_info, asset = authorized_assets[position]
        bucket_details = get_default_bucket_details(asset['bucketId'])
        asset_location_key = asset.get('assetLocation', {}).get('Key', '')
        # Files a nested asset's location holds are that asset's: they are neither listed nor signed here
        nested = nested_locations_of_asset(asset_table, buckets_table, asset, bucket_details['bucketName'],
                                           asset_location_key, asset_table_name=asset_storage_table_name)
        files = list_s3_files(
            bucket_details['bucketName'],
            asset_location_key,
            nested=nested,
            max_objects=file_budget,
            start_after_key=start_after_key if position == 0 else None,
            # Folders the request is going to discard must not be counted against the budget the
            # step below spends. Kept in step with `apply_file_filters` Filter 1: when folders ARE
            # requested they are exported, so they legitimately cost budget.
            exclude_folders=not request_model.includeFolderFiles
        )
        return bucket_details, files

    listings = {}   # batch position -> (bucket_details, files)
    positions_to_list = sorted(authorized_assets)
    listed_file_count = 0

    for chunk_start in range(0, len(positions_to_list), MAX_PARALLEL_EXPORT_WORKERS):
        chunk = positions_to_list[chunk_start:chunk_start + MAX_PARALLEL_EXPORT_WORKERS]
        with ThreadPoolExecutor(max_workers=len(chunk)) as executor:
            futures = {
                executor.submit(_list_single_asset, position): position
                for position in chunk
            }
            for future in as_completed(futures):
                position = futures[future]
                try:
                    listings[position] = future.result()
                except BucketNotConnectedError:
                    # The asset's bucket registration is not connected: the export answers the 409 (D3),
                    # never an empty page
                    raise
                except Exception as e:
                    logger.exception(
                        f"Error listing files for asset "
                        f"{authorized_assets[position][0]['assetId']}: {e}")
                    if bucket_owner_mismatch_seen():
                        # The route's error answer becomes the owner-mismatch 403, never an empty page
                        raise
                    resolved_positions.add(position)

        # Counted in budget-spending files, matching the ceiling the listing itself applies. Counting
        # raw rows here stopped the listing loop early on an asset carrying companions, so a later
        # asset the budget could still afford was never listed and silently deferred a page.
        listed_file_count += sum(
            sum(1 for file in listings[position][1]
                if spends_file_budget(file, request_model.includeFolderFiles))
            for position in chunk if position in listings)
        if file_budget is not None and listed_file_count > file_budget:
            break

    # Step 4: Spend the file budget in batch position order. An asset is exported whole while
    # the budget allows; the first asset that does not fit is truncated and ends the page, and
    # an asset the remaining budget cannot start is left for the next page.
    included = {}   # batch position -> (bucket_details, files, files_truncated)
    remaining = file_budget
    last_completed_position = -1
    truncated_position = None
    resume_after_key = None

    for position in range(len(asset_identifiers)):
        if position in resolved_positions:
            last_completed_position = position
            continue

        listing = listings.get(position)
        if listing is None:
            # Not listed: the budget was already spent before this asset was reached.
            break

        if remaining is not None and remaining <= 0:
            break

        bucket_details, files = listing
        # Both the fit test and the spend are in budget-SPENDING files rather than listed rows, so a
        # `.previewFile.` companion — listed, but folded into its base file's entry rather than
        # returned as a file — no longer costs the caller one of their `maxFiles`.
        spending_files = sum(1 for file in files
                             if spends_file_budget(file, request_model.includeFolderFiles))
        files_truncated = remaining is not None and spending_files > remaining
        if files_truncated:
            # row_count_for_budget pulls each base file's trailing companions in with it, which is the
            # same guarantee cut_before_preview_group provided by backing a cut up out of a preview
            # run. It is applied afterwards anyway, so a cut that would still split a group is caught.
            cut = row_count_for_budget(files, remaining, request_model.includeFolderFiles)
            files = files[:cut_before_preview_group(files, cut)]
            spending_files = sum(1 for file in files
                                 if spends_file_budget(file, request_model.includeFolderFiles))

        included[position] = (bucket_details, files, files_truncated)

        if files_truncated:
            truncated_position = position
            resume_after_key = files[-1]['key']
            break

        if remaining is not None:
            remaining -= spending_files
        last_completed_position = position

    # Step 5: Build the export entry for each included asset with parallelized I/O
    def _process_single_asset(position):
        """Process a single authorized asset (I/O-heavy, suitable for threading)."""
        asset_info, asset = authorized_assets[position]
        bucket_details, files, files_truncated = included[position]
        try:
            bucket_name = bucket_details['bucketName']
            bucket_prefix = bucket_details['baseAssetsPrefix']

            # Get version info
            current_version_id = asset.get('currentVersionId', '0')
            version_info = get_asset_version_info(asset_info['databaseId'], asset['assetId'], current_version_id)

            # Get asset metadata if requested
            asset_metadata = {}
            if request_model.includeAssetMetadata:
                raw_metadata = get_asset_metadata(asset_info['databaseId'], asset_info['assetId'])
                for key, stored in raw_metadata.items():
                    if not key.startswith(HIDDEN_FIELD_PREFIX):
                        # A row carrying no stored value is exported with its key and a null
                        # value, so it stays visible instead of reading as absent. The type is
                        # the row's own -- null when the row does not carry one, never defaulted.
                        value = stored.get('value')
                        asset_metadata[key] = {
                            'valueType': stored.get('valueType'),
                            'value': None if value is None else str(value)
                        }

            # Without a stored leading '/', as the listing reads it, so each preview maps to its path (#2240)
            asset_location_key = normalize_location(asset.get('assetLocation', {}).get('Key', ''))

            # Download URLs are issued only for a distributable asset, the same check the
            # dedicated download routes make before signing anything.
            distributable = bool(asset.get('isDistributable', False))
            sign_files = request_model.generatePresignedUrls and distributable
            signed_files = []
            signed_paths = []

            # Filter on what the listing carries, read the survivors' primaryType, then apply
            # the one filter that selects on it. primaryType lives only in the object's own
            # metadata, so a file another filter drops costs no read.
            candidate_files = apply_file_filters(
                files, request_model, defer_primary_type_filter=True)
            enrich_files_with_primary_type(bucket_name, candidate_files)

            # Apply filters
            filtered_files = apply_file_filters(candidate_files, request_model)

            # Get file versions for version mismatch check
            file_versions = get_asset_file_versions(asset_info['databaseId'], asset['assetId'], current_version_id)
            file_version_lookup = {}
            if file_versions and file_versions.get('files'):
                for fv in file_versions['files']:
                    file_version_lookup[fv['relativeKey']] = fv

            # Separate preview files from base files
            preview_files_list = []
            base_files_list = []

            for file in filtered_files:
                if is_preview_file(file['key']):
                    preview_files_list.append(file)
                else:
                    base_files_list.append(file)

            # Preview candidates by base file key: (key, lastModified, isArchived), so the export
            # attaches the same preview as the file listings (select_newest_preview_file).
            preview_lookup = {}
            for preview_file in preview_files_list:
                base_key = get_base_file_for_preview(preview_file['key'])
                preview_lookup.setdefault(base_key, []).append((
                    preview_file['key'],
                    preview_file.get('dateCreatedCurrentVersion'),
                    preview_file.get('isArchived', False),
                ))

            # The executable blocklist check the download and stream routes make before they
            # hand out content, run on the version about to be signed for every file the loop
            # below would sign. One pooled pass per asset, so the loop itself stays free of S3
            # calls; nothing is read when no file would be signed. A blocklisted file, or one
            # whose type cannot be verified, stays in the listing with no URL and no download
            # audit entry.
            if sign_files:
                mark_files_allowed_for_download(
                    bucket_name, base_files_list, asset['databaseId'], asset['assetId'])

            # One asset-wide read each for metadata and attributes, keyed by file path, so the
            # per-file blocks below are in-memory lookups rather than two queries per file. None
            # means the row set could not be read in full and the per-file reads run instead.
            prefetched_metadata = None
            prefetched_attributes = None
            if request_model.includeFileMetadata and any(
                    not file['isFolder'] for file in base_files_list):
                prefetched_metadata = prefetch_file_metadata(
                    asset_info['databaseId'], asset_info['assetId'])
                prefetched_attributes = prefetch_file_attributes(
                    asset_info['databaseId'], asset_info['assetId'])

            # Process each base file
            export_files = []
            for file in base_files_list:
                # Check version mismatch. The entry is looked up in its stored form, so '//x.glb' reads its
                # own entry, not the entry 'x.glb' of the other file '/x.glb'
                relative_key = stored_version_entry_key(file['relativePath'])
                matching_version = file_version_lookup.get(relative_key)

                if file['isFolder']:
                    version_mismatch = False
                elif file.get('isArchived'):
                    version_mismatch = True
                elif matching_version and matching_version.get('versionId') == file['versionId']:
                    version_mismatch = False
                else:
                    version_mismatch = True

                file['currentAssetVersionFileVersionMismatch'] = version_mismatch

                # Get file metadata if requested
                file_metadata = {}
                file_attributes = {}
                if request_model.includeFileMetadata and not file['isFolder']:
                    raw_file_metadata = get_file_metadata(
                        asset_info['databaseId'],
                        asset_info['assetId'],
                        file['relativePath'],
                        prefetched=prefetched_metadata
                    )
                    if raw_file_metadata:
                        for key, stored in raw_file_metadata.items():
                            if not key.startswith(HIDDEN_FIELD_PREFIX):
                                value = stored.get('value')
                                file_metadata[key] = {
                                    'valueType': stored.get('valueType'),
                                    'value': None if value is None else str(value)
                                }

                    raw_file_attributes = get_file_attributes(
                        asset_info['databaseId'],
                        asset_info['assetId'],
                        file['relativePath'],
                        prefetched=prefetched_attributes
                    )
                    if raw_file_attributes:
                        for key, stored in raw_file_attributes.items():
                            if not key.startswith(HIDDEN_FIELD_PREFIX):
                                value = stored.get('value')
                                file_attributes[key] = {
                                    'valueType': stored.get('valueType'),
                                    'value': None if value is None else str(value)
                                }

                # Generate presigned URL if requested (skip for non-distributable assets, folders and archived files)
                presigned_url = None
                presigned_expires = None
                if sign_files and not file['isFolder'] and not file.get('isArchived', False):
                    # downloadAllowed is the pre-pass verdict for this file; a file it did not
                    # visit, or that it withheld, carries no truthy flag and is not signed.
                    if file.get('downloadAllowed', False):
                        presigned_url = generate_presigned_url(
                            bucket_name,
                            file['key'],
                            file['versionId']
                        )
                    if presigned_url:
                        presigned_expires = int(presigned_url_timeout)
                        signed_files.append({"filePath": file['key'], "versionId": file['versionId']})
                        signed_paths.append(file['relativePath'])

                # Find preview file for this base file
                preview_file_path = ''
                if not file['isFolder']:
                    base_file_key = file['key']
                    top_preview = select_newest_preview_file(preview_lookup.get(base_file_key, []))
                    # The path the file list gives the preview key, so '{location}//x.glb.previewFile.png'
                    # is '//x.glb.previewFile.png', not the preview path of the other file '/x.glb'
                    if top_preview:
                        preview_file_path = relative_path_in(asset_location_key, top_preview) or ''

                export_file = {
                    'fileName': file['fileName'],
                    'key': file['key'],
                    'relativePath': file['relativePath'],
                    'isFolder': file['isFolder'],
                    'size': file.get('size'),
                    'dateCreatedCurrentVersion': file['dateCreatedCurrentVersion'],
                    'versionId': file['versionId'],
                    'storageClass': file['storageClass'],
                    'isArchived': file.get('isArchived', False),
                    'currentAssetVersionFileVersionMismatch': version_mismatch,
                    'primaryType': file.get('primaryType'),
                    'previewFile': preview_file_path,
                    'metadata': file_metadata,
                    'attributes': file_attributes,
                    'presignedFileDownloadUrl': presigned_url,
                    'presignedFileDownloadExpiresIn': presigned_expires
                }
                export_files.append(export_file)

            # The refusal is recorded once per asset so the attempt has a server-side trace, the
            # way the dedicated download route's refusal does. Identifiers and a count only: the
            # line carries no file key and no payload value.
            if request_model.generatePresignedUrls and not distributable:
                withheld_count = sum(
                    1 for file in base_files_list
                    if not file['isFolder'] and not file.get('isArchived', False))
                logger.info(
                    f"Presigned URLs withheld for non-distributable asset {asset['assetId']} "
                    f"in database {asset['databaseId']}: {withheld_count} file(s) not signed")

            # AUDIT LOG: File download - one entry per file that received a download URL, in a
            # single batched CloudWatch write per asset.
            if signed_files:
                log_file_download_bulk(
                    event,
                    asset['databaseId'],
                    asset['assetId'],
                    signed_files,
                    {"downloadType": "export"}
                )
                # USAGE METRICS: an export that issued file URLs is one standard download action for
                # the asset, every URL a file delivery (the staged JSON payload is not one). An export
                # that issued no URL counts nothing. Best effort; never raises.
                count_download(asset['databaseId'], asset['assetId'],
                               (claims_and_roles.get("tokens") or [""])[0], file_paths=signed_paths,
                               file_count=len(signed_paths))

            # Build export asset model
            return {
                'is_root_lookup_asset': asset_info.get('isRoot', False),
                'id': asset['assetId'],
                'databaseid': asset['databaseId'],
                'assetid': asset['assetId'],
                'bucketid': asset['bucketId'],
                'assetname': asset.get('assetName', ''),
                'bucketname': bucket_name,
                'bucketprefix': bucket_prefix,
                'assettype': asset.get('assetType', 'none'),
                'description': asset.get('description', ''),
                'isdistributable': distributable,
                'tags': asset.get('tags', []),
                'asset_version_id': current_version_id,
                'asset_version_createdate': version_info.get('dateCreated', '') if version_info else '',
                'asset_version_comment': version_info.get('comment', '') if version_info else '',
                'archived': asset.get('status') == 'archived',
                'metadata': asset_metadata,
                'files': export_files,
                'files_truncated': files_truncated
            }

        except Exception as e:
            logger.exception(f"Error processing asset {asset_info['assetId']}: {e}")
            return None

    if included:
        max_workers = min(MAX_PARALLEL_EXPORT_WORKERS, len(included))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(_process_single_asset, position): position
                for position in sorted(included)
            }
            for future in as_completed(futures):
                result = future.result()
                if result is not None:
                    entries[futures[future]] = result

    # Positions past where the page stopped were resolved for authorization but not exported;
    # the next page starts at the first of them.
    limit_position = (truncated_position if truncated_position is not None
                      else last_completed_position)
    processed_assets = [entries[position] for position in sorted(entries)
                        if position <= limit_position]

    return processed_assets, {
        'lastCompletedPosition': last_completed_position,
        'resumeAfterKey': resume_after_key
    }

def export_assets(
    databaseId: str,
    assetId: str,
    request_model: AssetExportRequestModel,
    claims_and_roles: Dict,
    event: Dict
) -> Dict:
    """Main export function with pagination support"""
    
    is_first_page = request_model.startingToken is None
    
    # SINGLE ASSET MODE: Skip relationship fetching entirely
    if not request_model.fetchAssetRelationships:
        logger.info("Single asset mode - skipping relationship fetching")

        # Only process the root asset
        asset_tree = [{
            'assetId': assetId,
            'databaseId': databaseId,
            'isRoot': True
        }]

        # An asset holding more files than one page's budget is exported over successive pages,
        # each resuming its file listing where the last one stopped.
        resume_after_key = None
        if not is_first_page:
            resume_after_key = parse_pagination_token(
                request_model.startingToken).get('fileResumeAfterKey')

        # Process single asset
        assets, page_state = process_asset_batch(
            asset_tree,
            request_model,
            claims_and_roles,
            event,
            file_budget=request_model.maxFiles,
            start_after_key=resume_after_key
        )

        next_token = None
        if page_state['resumeAfterKey']:
            next_token = create_pagination_token(
                -1, asset_tree, file_resume_after_key=page_state['resumeAfterKey'])

        return {
            'assets': assets,
            'relationships': None,
            'NextToken': next_token,
            'totalAssetsInTree': 1,
            'assetsInThisPage': len(assets)
        }

    if is_first_page:
        # FIRST PAGE: Get tree and relationships
        logger.info("First page request - retrieving asset tree")
        
        # Get tree via lambda (handles permissions)
        # Pass fetchEntireChildrenSubtrees to control tree depth
        tree_data = get_asset_tree_via_lambda(
            databaseId, 
            assetId, 
            event, 
            fetch_entire_subtrees=request_model.fetchEntireChildrenSubtrees
        )
        
        # Flatten tree to list
        asset_tree = flatten_tree_to_list(tree_data, assetId, databaseId)
        
        logger.info(f"Asset tree contains {len(asset_tree)} assets")
        
        # Extract relationships
        relationships = []
        if request_model.includeAssetLinkMetadata:
            # Get relationships from tree children
            def extract_rels(parent_id, parent_db_id, children):
                for child in children:
                    rel = {
                        'parentAssetId': parent_id,
                        'parentAssetDatabaseId': parent_db_id,
                        'childAssetId': child['assetId'],
                        'childAssetDatabaseId': child['databaseId'],
                        'assetLinkType': 'parentChild',
                        'assetLinkId': child.get('assetLinkId', ''),
                        'assetLinkAliasId': child.get('assetLinkAliasId')
                    }
                    
                    # Get link metadata
                    if child.get('assetLinkId'):
                        link_metadata = get_asset_link_metadata(child['assetLinkId'])
                        if link_metadata:
                            rel['metadata'] = link_metadata
                    
                    relationships.append(rel)
                    
                    if child.get('children'):
                        extract_rels(child['assetId'], child['databaseId'], child['children'])
            
            if tree_data.get('children'):
                extract_rels(assetId, databaseId, tree_data['children'])
            
            # Filter out parent relationships if includeParentRelationships is False
            # Use getattr with default for backwards compatibility
            include_parent_rels = getattr(request_model, 'includeParentRelationships', False)
            if not include_parent_rels:
                # Remove relationships where the root asset is the child (i.e., parent relationships)
                relationships = [
                    rel for rel in relationships 
                    if not (rel['childAssetId'] == assetId and rel['childAssetDatabaseId'] == databaseId)
                ]
                logger.info(f"Filtered parent relationships. Remaining relationships: {len(relationships)}")
        
        # Process first batch
        start_idx = 0
        resume_after_key = None

    else:
        # SUBSEQUENT PAGE: Use stored tree from token
        logger.info("Subsequent page request - using stored tree")
        token_data = parse_pagination_token(request_model.startingToken)
        asset_tree = token_data['assetTree']
        start_idx = token_data['lastAssetIndex'] + 1
        resume_after_key = token_data.get('fileResumeAfterKey')
        relationships = None

    # A page resuming inside an asset carries that asset alone, so the rest of its files are
    # exported before the page moves on to its siblings.
    if resume_after_key:
        end_idx = min(start_idx + 1, len(asset_tree))
    else:
        end_idx = min(start_idx + request_model.maxAssets, len(asset_tree))

    # Process assets in current batch
    batch_asset_ids = asset_tree[start_idx:end_idx]
    assets, page_state = process_asset_batch(
        batch_asset_ids,
        request_model,
        claims_and_roles,
        event,
        file_budget=request_model.maxFiles,
        start_after_key=resume_after_key
    )

    # Create next token if more assets, or more of the current asset's files, remain
    next_token = None
    if page_state['resumeAfterKey']:
        # The last exported asset's file list is partial; the next page resumes in that asset.
        next_token = create_pagination_token(
            start_idx + page_state['lastCompletedPosition'], asset_tree,
            file_resume_after_key=page_state['resumeAfterKey'])
    elif page_state['lastCompletedPosition'] >= 0:
        last_completed_index = start_idx + page_state['lastCompletedPosition']
        if last_completed_index < len(asset_tree) - 1:
            next_token = create_pagination_token(last_completed_index, asset_tree)
    elif batch_asset_ids:
        # No asset finished and none is resumable, so a token would repeat this page verbatim.
        logger.error(
            f"Export page starting at asset index {start_idx} finished no asset; returning it "
            f"without a NextToken rather than a token that cannot advance")

    # Build response
    response = {
        'assets': assets,
        'totalAssetsInTree': len(asset_tree),
        'assetsInThisPage': len(assets)
    }
    
    if is_first_page:
        response['relationships'] = relationships
    
    if next_token:
        response['NextToken'] = next_token
    
    return response

#######################
# Request Handlers
#######################


def _exported_files(asset) -> List:
    files = asset.get('files') if isinstance(asset, dict) else getattr(asset, 'files', None)
    return files if isinstance(files, list) else []


def handle_post_export(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /export requests"""
    try:
        # Get path parameters
        path_params = event.get('pathParameters', {})
        if 'databaseId' not in path_params:
            return validation_error(body={'message': "No database ID in API Call"}, event=event)
        
        if 'assetId' not in path_params:
            return validation_error(body={'message': "No asset ID in API Call"}, event=event)
        
        # Validate path parameters
        (valid, message) = validate({
            'databaseId': {
                'value': path_params['databaseId'],
                'validator': 'ID'
            },
            'assetId': {
                'value': path_params['assetId'],
                'validator': 'ASSET_ID'
            },
        })
        
        if not valid:
            return validation_error(body={'message': message}, event=event)
        
        # Parse request body with enhanced error handling (Pattern 2: Optional Body)
        body = event.get('body', {})
        
        # If body exists, parse it safely
        if body:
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
                logger.error("Request body is not a string or dict")
                return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
        
        # Now body is always a dict (either parsed or empty)
        # Parse request model (works with both empty and populated body)
        request_model = parse(body, model=AssetExportRequestModel)
        
        # Verify root asset permissions
        get_asset_with_permissions(
            path_params['databaseId'],
            path_params['assetId'],
            "GET",
            claims_and_roles
        )
        
        # Process export
        response_data = export_assets(
            path_params['databaseId'],
            path_params['assetId'],
            request_model,
            claims_and_roles,
            event
        )
        
        exported = response_data.get('assets') or []
        log_action(event, "assetExport", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   item_count=len(exported),
                   file_count=sum(len(_exported_files(asset)) for asset in exported),
                   request_parameters=request_model.dict(exclude_none=True))

        # Deliver inline, or redirect to a presigned URL when the payload is too large
        return build_export_response(
            response_data,
            path_params['databaseId'],
            path_params['assetId']
        )
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except VAMSAssetNotFoundResponse:
        return general_error(status_code=404, body={'message': 'Asset not found'}, event=event)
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

#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for asset export operations"""
    global claims_and_roles, bucket_cache
    claims_and_roles = request_to_claims(event)
    bind_request(event, claims_and_roles)
    
    # Clear bucket cache for each new request
    bucket_cache = {}
    
    try:
        # Get API path and method
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True
        
        if not method_allowed_on_api:
            return authorization_error()
        
        # Route to appropriate handler based on the master API route definitions
        if method == 'POST' and API_ASSET_EXPORT.matches(path):
            return handle_post_export(event, context)
        else:
            return validation_error(body={'message': "Invalid API path or method"}, event=event)
    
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
        logger.exception(f"Unhandled error in lambda_handler: {e}")
        return internal_error(event=event)
