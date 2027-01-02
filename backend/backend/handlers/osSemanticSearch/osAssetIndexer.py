"""
Asset indexer for VAMS dual-index OpenSearch system.
Handles indexing of assets with full data lookups from multiple sources.

Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: Apache-2.0
"""

import os
import boto3
import json
import time
import random
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple, Callable
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.usageMetricsIndex import read_document_fields
from common.usageMetricsRegistry import ENTITY_ASSET
from common.assetLocations import normalize_base_prefix
from common.assetProvenance import PROVENANCE_ONLY_FLAG
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate
from common.batchItemFailures import failed_records_log_line
from common.eventLogSummary import event_log_summary, exception_log_summary
from common.resourceNames import get_table_name, ResourceKeys
from common.deployTimeValues import DeployTimeKeys, resolve_together
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, validation_error_message
from models.indexing import AssetDocumentModel, AssetIndexRequest, IndexOperationResponse
from common.indexing.geoLocation import build_geo_location
from common.indexing.documentIds import build_asset_document_id
from common.indexing.openSearchDocumentWrites import delete_document, index_document
from common.dynamoDbMetadataKeys import is_excluded_metadata_record, is_internal_metadata_field
from common.s3 import bucket_region_fields

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
opensearch_client = boto3.client('opensearchserverless', config=retry_config) if os.environ.get('OPENSEARCH_TYPE') == 'serverless' else boto3.client('opensearch', config=retry_config)
logger = safeLogger(service_name="AssetIndexer")

# Global variables for claims and roles
claims_and_roles = {}

# Load environment variables with error handling
try:
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_file_metadata_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    s3_asset_buckets_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_links_table_name = get_table_name(ResourceKeys.ASSET_LINKS_STORAGE_TABLE_V2)
    asset_versions_table_name = get_table_name(ResourceKeys.ASSET_VERSIONS_STORAGE_TABLE)
    opensearch_asset_index_ssm_param = os.environ["OPENSEARCH_ASSET_INDEX_SSM_PARAM"]
    opensearch_endpoint_ssm_param = os.environ["OPENSEARCH_ENDPOINT_SSM_PARAM"]
    opensearch_type = os.environ.get("OPENSEARCH_TYPE", "serverless")
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

# The asset index name and the OpenSearch endpoint. Read on first use (load_opensearch_settings), not at
# import, which runs inside Lambda's 10-second init limit.
opensearch_asset_index: Optional[str] = None
opensearch_endpoint: Optional[str] = None


def load_opensearch_settings() -> None:
    """Set the asset index name and the OpenSearch endpoint in the module globals the indexing
    functions use. They come from the resource names the import-time table lookup already loaded
    (common.deployTimeValues), with no Parameter Store call; while a deployment is still adding them,
    both are read from aos/* through common.ssmParameters, bounded, cached per container and backing
    off after a throttled read. The handler calls it before it handles any record, so a value that
    cannot be resolved fails the batch before anything is written, and every record of the batch is
    reported failed for redelivery."""
    global opensearch_asset_index, opensearch_endpoint
    opensearch_endpoint, opensearch_asset_index = resolve_together(
        (DeployTimeKeys.OPENSEARCH_ENDPOINT, DeployTimeKeys.OPENSEARCH_ASSET_INDEX_NAME),
        (opensearch_endpoint_ssm_param, opensearch_asset_index_ssm_param))


# Initialize DynamoDB tables
asset_storage_table = dynamodb.Table(asset_storage_table_name)
asset_file_metadata_table = dynamodb.Table(asset_file_metadata_table_name)
s3_asset_buckets_table = dynamodb.Table(s3_asset_buckets_table_name)
asset_links_table = dynamodb.Table(asset_links_table_name)
asset_versions_table = dynamodb.Table(asset_versions_table_name)

#######################
# OpenSearch Client Management
#######################

class AssetIndexOpenSearchManager:
    """Singleton OpenSearch client manager for asset indexing operations"""
    
    _instance = None
    _client = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(AssetIndexOpenSearchManager, cls).__new__(cls)
        return cls._instance
    
    def __init__(self):
        # The client is created on first use (get_client, is_available), since it needs the endpoint.
        pass
    
    def _initialize_client(self):
        """Initialize OpenSearch client with connection pooling"""
        try:
            from opensearchpy import OpenSearch, RequestsHttpConnection, AWSV4SignerAuth

            load_opensearch_settings()
            
            # Create OpenSearch client
            host = opensearch_endpoint.replace('https://', '').replace('http://', '')
            region = os.environ.get('AWS_REGION', 'us-east-1')
            service = 'aoss' if opensearch_type == 'serverless' else 'es'
            
            # Use AWSV4SignerAuth which uses boto3 credentials automatically
            credentials = boto3.Session().get_credentials()
            awsauth = AWSV4SignerAuth(credentials, region, service)
            
            self._client = OpenSearch(
                hosts=[{'host': host, 'port': 443}],
                http_auth=awsauth,
                use_ssl=True,
                verify_certs=True,
                connection_class=RequestsHttpConnection,
                pool_maxsize=20,
                timeout=30,
                max_retries=3,
                retry_on_timeout=True
            )
            
            logger.info(f"Initialized asset index OpenSearch client for index: {opensearch_asset_index}")
        except Exception as e:
            logger.exception(f"Failed to initialize OpenSearch client: {e}")
            raise VAMSGeneralErrorResponse("Failed to initialize search service")
    
    def get_client(self):
        """Get the OpenSearch client instance"""
        if self._client is None:
            self._initialize_client()
        return self._client
    
    def is_available(self) -> bool:
        """Check if OpenSearch client is available, creating it on first use"""
        if self._client is None:
            try:
                self._initialize_client()
            except VAMSGeneralErrorResponse:
                return False
        return self._client is not None

# Global client manager instance
opensearch_manager = AssetIndexOpenSearchManager()

#######################
# OpenSearch Retry Logic
#######################

def opensearch_operation_with_retry(operation_func: Callable, max_retries: int = 5, operation_name: str = "operation") -> Any:
    """
    Execute OpenSearch operation with exponential backoff retry for 429 errors
    
    Args:
        operation_func: Lambda/function that performs the OpenSearch operation
        max_retries: Maximum number of retry attempts (default: 5)
        operation_name: Name of operation for logging
    
    Returns:
        Result from the operation function
        
    Raises:
        TransportError: If operation fails after all retries or for non-429 errors
    """
    from opensearchpy.exceptions import TransportError
    
    for attempt in range(max_retries):
        try:
            return operation_func()
        except TransportError as e:
            if e.status_code == 429 and attempt < max_retries - 1:
                # Calculate exponential backoff with jitter
                wait_time = (2 ** attempt) + random.uniform(0, 1)
                logger.warning(
                    f"Rate limited (429) during {operation_name}, "
                    f"retrying in {wait_time:.2f}s (attempt {attempt + 1}/{max_retries})"
                )
                # Backoff after an OpenSearch 429. Must be the last comment line before the
                # call -- semgrep attaches `nosemgrep` to the next line only.
                # nosemgrep: arbitrary-sleep
                time.sleep(wait_time)
            else:
                # Re-raise if not 429 or max retries reached
                raise

#######################
# Metadata Normalization
#######################

def normalize_metadata_value(value: str, value_type: Optional[str] = None) -> Any:
    """
    Normalize metadata values for OpenSearch indexing with type detection.
    Handles dates, booleans, numbers, and strings with fallback to string.
    
    Args:
        value: The metadata value to normalize (from DynamoDB)
        value_type: Optional type hint from metadataValueType field
        
    Returns:
        Normalized value in the appropriate type, or string if parsing fails
    """
    import re
    
    if not isinstance(value, str):
        return value
    
    # If we have a type hint, try to use it
    if value_type:
        try:
            if value_type == 'boolean' or value_type == 'bool':
                # Handle boolean values
                if value.lower() in ('true', '1', 'yes', 'on'):
                    return True
                elif value.lower() in ('false', '0', 'no', 'off'):
                    return False
                else:
                    return value  # Return as string if not parseable
                    
            elif value_type in ('number', 'integer', 'int'):
                # Try integer first
                try:
                    return int(value)
                except ValueError:
                    # Try float
                    try:
                        return float(value)
                    except ValueError:
                        return value  # Return as string if not parseable
                        
            elif value_type in ('float', 'double'):
                try:
                    return float(value)
                except ValueError:
                    return value  # Return as string if not parseable
                    
            elif value_type in ('date', 'datetime'):
                # Handle datetime - strip microseconds
                datetime_pattern = r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)(Z|[+-]\d{2}:\d{2})'
                match = re.match(datetime_pattern, value)
                if match:
                    base_datetime = match.group(1)
                    timezone = match.group(3)
                    return f"{base_datetime}{timezone}"
                else:
                    return value  # Return as-is if already in correct format
                    
        except Exception as e:
            logger.warning(f"Error parsing metadata value with type hint '{value_type}': {e}")
            # Fall through to auto-detection
    
    # Auto-detection if no type hint or type hint parsing failed
    
    # 1. Try to detect and normalize datetime with microseconds
    datetime_pattern = r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)(Z|[+-]\d{2}:\d{2})'
    match = re.match(datetime_pattern, value)
    if match:
        base_datetime = match.group(1)
        timezone = match.group(3)
        normalized = f"{base_datetime}{timezone}"
        logger.debug("Normalized a datetime metadata value (fractional seconds removed)")
        return normalized
    
    # 2. Try boolean detection
    if value.lower() in ('true', 'false'):
        return value.lower() == 'true'
    
    # 3. Try number detection
    try:
        # Try integer first (no decimal point or scientific notation)
        if '.' not in value and 'e' not in value.lower():
            return int(value)
    except ValueError:
        pass
    
    try:
        # Try float
        return float(value)
    except ValueError:
        pass
    
    # 4. Default: return as string
    return value

#######################
# Utility Functions
#######################

def query_all_pages(table, **query_kwargs) -> List[Dict[str, Any]]:
    """Query a table, following LastEvaluatedKey, and return every matching item.

    A single DynamoDB query returns at most 1 MB of items, so a caller that reads
    only the first page silently truncates the result set.
    """
    items: List[Dict[str, Any]] = []
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get('Items', []))

        # DynamoDB omits LastEvaluatedKey on the last page, so the end of the walk is the key's
        # ABSENCE. Reading its value instead never terminates against an under-stubbed reader,
        # whose every ``get`` answers truthily.
        if 'LastEvaluatedKey' not in response:
            return items
        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def query_has_match(table, **query_kwargs) -> bool:
    """Return True as soon as a page of a query yields an item.

    DynamoDB applies a FilterExpression after the 1 MB read cap, so an existence
    check decided from one page is a false negative whenever the matching item
    sits beyond it -- an asset with thousands of links can return an empty first
    page while the one link of the filtered type is on a later one.
    """
    while True:
        response = table.query(**query_kwargs)
        if response.get('Items'):
            return True

        # Paged on the key's ABSENCE, which is how DynamoDB signals the last page.
        if 'LastEvaluatedKey' not in response:
            return False
        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def get_bucket_details(bucket_id: str) -> Optional[Dict[str, Any]]:
    """Get S3 bucket details from database"""
    try:
        bucket_response = s3_asset_buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(bucket_id),
            Limit=1
        )
        
        items = bucket_response.get("Items", [])
        if not items:
            logger.warning(f"No bucket found for bucketId: {bucket_id}")
            return None
            
        bucket = items[0]
        bucket_name = bucket.get('bucketName')
        base_assets_prefix = normalize_base_prefix(bucket.get('baseAssetsPrefix', '/'))

        if not bucket_name:
            logger.error(f"Bucket name missing for bucketId: {bucket_id}")
            return None

        return {
            'bucketId': bucket_id,
            'bucketName': bucket_name,
            'baseAssetsPrefix': base_assets_prefix,
            **bucket_region_fields(bucket)
        }
    except Exception as e:
        logger.exception(f"Error getting bucket details for {bucket_id}: {e}")
        return None

def get_asset_details(database_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    """Get asset details from DynamoDB"""
    try:
        response = asset_storage_table.get_item(
            Key={
                'databaseId': database_id,
                'assetId': asset_id
            }
        )
        
        if 'Item' not in response:
            logger.warning(f"Asset not found: {database_id}/{asset_id}")
            return None
            
        return response['Item']
    except Exception as e:
        logger.exception(f"Error getting asset details for {database_id}/{asset_id}: {e}")
        return None


def asset_row_exists(database_id: str, asset_id: str) -> Optional[bool]:
    """Whether the asset row exists now, read strongly consistent; None when the read failed.

    Unlike get_asset_details, a failed read is not reported as a missing row, so a caller never
    removes a document because DynamoDB could not answer.
    """
    try:
        response = asset_storage_table.get_item(
            Key={'databaseId': database_id, 'assetId': asset_id},
            ConsistentRead=True,
        )
        return 'Item' in response
    except Exception as e:
        logger.exception(f"Error re-reading asset {database_id}/{asset_id}: {e}")
        return None

def get_asset_metadata(database_id: str, asset_id: str) -> Dict[str, Any]:
    """
    Get asset-level metadata from NEW schema table as a flat single-level JSON object.
    Returns metadata without any type prefixes - just field names and values.
    """
    try:
        # Build composite key for asset-level metadata (file_path = "/")
        composite_key = f"{database_id}:{asset_id}:/"
        
        all_metadata = {}
        
        # Query assetFileMetadataStorageTable for metadata fields
        items = query_all_pages(
            asset_file_metadata_table,
            IndexName='DatabaseIdAssetIdFilePathIndex',
            KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
        )

        for item in items:
            metadata_key = item.get('metadataKey')
            metadata_value = item.get('metadataValue')
            metadata_value_type = item.get('metadataValueType')
            
            # Skip system metadata records that conflict with OpenSearch field mappings
            if is_excluded_metadata_record(metadata_key):
                logger.debug(f"Skipping system metadata: {metadata_key}")
                continue  # Skip this metadata, but continue processing others

            # VAMS_ and leading-underscore keys are internal and not indexed
            if metadata_key and is_internal_metadata_field(metadata_key):
                continue
            
            if metadata_key and metadata_value:
                # Normalize the value with type hint
                normalized_value = normalize_metadata_value(metadata_value, metadata_value_type)
                
                # Store as flat single-level JSON: just field name -> value
                # No type prefixes (str_, num_, etc.) - flat object handles all types as strings
                all_metadata[metadata_key] = normalized_value
        
        return all_metadata
    except Exception as e:
        logger.exception(f"Error getting asset metadata for {database_id}/{asset_id}: {e}")
        return {}

def get_asset_version_info(database_id: str, asset_id: str) -> Dict[str, Any]:
    """Get current asset version information using the table PK (databaseId:assetId is now the table PK)"""
    try:
        composite_key = f"{database_id}:{asset_id}"
        items = query_all_pages(
            asset_versions_table,
            KeyConditionExpression=Key('databaseId:assetId').eq(composite_key),
            FilterExpression=boto3.dynamodb.conditions.Attr('isCurrentVersion').eq(True)
        )

        if items:
            # Should only be one current version, but take the first if multiple exist
            version_info = items[0]
            version_alias = version_info.get('versionAlias', '') or ''
            return {
                'versionId': version_info.get('assetVersionId'),
                'createdAt': version_info.get('dateCreated'),
                'comment': version_info.get('comment', ''),
                'versionAlias': version_alias
            }

        return {}
    except Exception as e:
        logger.exception(f"Error getting asset version info for {database_id}:{asset_id}: {e}")
        return {}

def get_asset_relationship_flags(database_id: str, asset_id: str) -> Dict[str, bool]:
    """Get asset relationship flags (children, parents, related)"""
    try:
        asset_key = f"{database_id}:{asset_id}"
        
        # Check for children (where this asset is the 'from' in parentChild relationships)
        has_children = query_has_match(
            asset_links_table,
            IndexName='fromAssetGSI',
            KeyConditionExpression=Key('fromAssetDatabaseId:fromAssetId').eq(asset_key),
            FilterExpression=boto3.dynamodb.conditions.Attr('relationshipType').eq('parentChild'),
        )

        # Check for parents (where this asset is the 'to' in parentChild relationships)
        has_parents = query_has_match(
            asset_links_table,
            IndexName='toAssetGSI',
            KeyConditionExpression=Key('toAssetDatabaseId:toAssetId').eq(asset_key),
            FilterExpression=boto3.dynamodb.conditions.Attr('relationshipType').eq('parentChild'),
        )

        # Check for related assets (where this asset is in 'related' relationships)
        has_related = query_has_match(
            asset_links_table,
            IndexName='fromAssetGSI',
            KeyConditionExpression=Key('fromAssetDatabaseId:fromAssetId').eq(asset_key),
            FilterExpression=boto3.dynamodb.conditions.Attr('relationshipType').eq('related'),
        ) or query_has_match(
            asset_links_table,
            IndexName='toAssetGSI',
            KeyConditionExpression=Key('toAssetDatabaseId:toAssetId').eq(asset_key),
            FilterExpression=boto3.dynamodb.conditions.Attr('relationshipType').eq('related'),
        )


        return {
            'has_children': has_children,
            'has_parents': has_parents,
            'has_related': has_related
        }
        
    except Exception as e:
        logger.exception(f"Error getting asset relationship flags for {database_id}/{asset_id}: {e}")
        return {
            'has_children': False,
            'has_parents': False,
            'has_related': False
        }

def is_asset_archived(asset_details: Dict[str, Any]) -> bool:
    """Check if asset is archived based on #deleted markers"""
    try:
        asset_id = asset_details.get('assetId', '')
        database_id = asset_details.get('databaseId', '')
        
        # Check for #deleted marker in asset ID or database ID
        return '#deleted' in asset_id or '#deleted' in database_id
        
    except Exception as e:
        logger.exception(f"Error checking asset archive status: {e}")
        return False

def build_asset_document(request: AssetIndexRequest, asset_details: Dict[str, Any], 
                        bucket_details: Dict[str, Any], asset_metadata: Dict[str, Any],
                        version_info: Dict[str, Any], relationship_flags: Dict[str, bool],
                        is_archived: bool) -> AssetDocumentModel:
    """Build an asset document for indexing"""
    
    # Normalize databaseId for storage (remove #deleted suffix)
    normalized_database_id = request.databaseId.replace('#deleted', '')
    
    # Create base document
    doc = AssetDocumentModel(
        str_databaseid=normalized_database_id,  # Store normalized version
        str_assetid=request.assetId,
        str_bucketid=bucket_details.get('bucketId'),
        str_assetname=asset_details.get('assetName'),
        str_bucketname=bucket_details.get('bucketName'),
        str_bucketprefix=bucket_details.get('baseAssetsPrefix'),
        str_assettype=asset_details.get('assetType'),
        str_description=asset_details.get('description'),
        bool_isdistributable=asset_details.get('isDistributable'),
        list_tags=asset_details.get('tags', []),
        bool_archived=is_archived
    )
    
    # Add version information
    if version_info:
        version_id = version_info.get('versionId')
        version_alias = version_info.get('versionAlias', '') or ''

        # Format version ID with alias if present (e.g., "3 (Release Candidate 1)")
        if version_alias:
            doc.str_asset_version_id = f"v{version_id} ({version_alias})"
        else:
            doc.str_asset_version_id = version_id

        doc.date_asset_version_createdate = version_info.get('createdAt')
        doc.str_asset_version_comment = version_info.get('comment')
    
    # Add asset location key
    asset_location = asset_details.get('assetLocation', {})
    doc.str_assetlocationkey = asset_location.get('Key') or asset_location.get('key') or ''

    # Add preview file key from asset's previewLocation
    preview_location = asset_details.get('previewLocation', {})
    if preview_location:
        preview_key = preview_location.get('Key') or preview_location.get('key') or ''
        doc.str_previewfilekey = preview_key
    else:
        doc.str_previewfilekey = ''

    # Add relationship flags
    doc.bool_has_asset_children = relationship_flags.get('has_children', False)
    doc.bool_has_asset_parents = relationship_flags.get('has_parents', False)
    doc.bool_has_assets_related = relationship_flags.get('has_related', False)
    
    # Add metadata fields with MD_ prefix
    if asset_metadata:
        doc.add_metadata_fields(asset_metadata)

    # Derive geo_MD_location from metadata (location key takes priority over lat/lon/alt)
    geo_shape = build_geo_location(asset_metadata, f"{normalized_database_id}/{request.assetId}")
    if geo_shape is not None:
        doc.geo_MD_location = geo_shape

    # Usage counters (#3103): a full document carries the current ones, so an edit or a reindex does not wipe
    # them until the next counter change. Never the last actor (D5).
    for name, value in read_document_fields(ENTITY_ASSET, normalized_database_id, request.assetId).items():
        setattr(doc, name, value)

    return doc

#######################
# OpenSearch Operations
#######################

def _is_invalid_geo_shape_error(error: Exception) -> bool:
    """Detect OpenSearch's mapper_parsing_exception for an invalid geo_shape.

    A degenerate polygon (self-intersecting, zero-area, coincident edges) drawn
    in the metadata map editor surfaces as a 400 mapper_parsing_exception. We
    don't want one bad geometry to block the rest of the document from being
    indexed, so callers retry without the geo field.
    """
    msg = str(error)
    return (
        "mapper_parsing_exception" in msg
        and ("invalid_shape_exception" in msg or "geo_shape" in msg)
    )


def index_asset_document(document: AssetDocumentModel) -> bool:
    """Index an asset document in OpenSearch with retry logic for 429 errors.

    If OpenSearch rejects the document because of a malformed geo_MD_location
    shape (e.g. a self-intersecting polygon authored in the metadata map
    editor), we retry once without the geo field so the rest of the document --
    including MD_ metadata -- still lands in the index.
    """
    doc_id = None
    try:
        if not opensearch_manager.is_available():
            raise VAMSGeneralErrorResponse("OpenSearch client not available")

        client = opensearch_manager.get_client()

        # Document id: {databaseId}#{assetId}, the database id carrying #deleted for an archived asset
        doc_id = build_asset_document_id(
            document.str_databaseid, document.str_assetid, document.bool_archived
        )

        # Convert document to dict for indexing
        doc_dict = document.dict(exclude_unset=True)

        # index_document sends the id in the request body, not the path (#2602)
        try:
            response = opensearch_operation_with_retry(
                lambda: index_document(client, opensearch_asset_index, doc_id, doc_dict),
                operation_name=f"index asset {doc_id}",
            )
        except Exception as e:
            if _is_invalid_geo_shape_error(e) and "geo_MD_location" in doc_dict:
                doc_dict.pop("geo_MD_location", None)
                logger.warning(
                    f"OpenSearch rejected geo_MD_location for {doc_id}: {exception_log_summary(e)}. "
                    "Retrying without the geo field"
                )
                response = opensearch_operation_with_retry(
                    lambda: index_document(client, opensearch_asset_index, doc_id, doc_dict),
                    operation_name=f"index asset {doc_id} (geo dropped)",
                )
            else:
                raise

        logger.info(f"Indexed asset document: {doc_id}")
        return response.get('result') in ['created', 'updated']

    except Exception as e:
        logger.error(f"Error indexing asset document {doc_id}: {exception_log_summary(e)}")
        return False

def delete_asset_document(database_id: str, asset_id: str) -> bool:
    """Delete an asset document from OpenSearch with retry logic for 429 errors"""
    # The database id of an archived asset carries #deleted, which the document id then carries too
    return delete_asset_document_id(build_asset_document_id(database_id, asset_id, False))


def delete_asset_document_id(doc_id: str) -> bool:
    """Delete the asset document ``doc_id``; a document already gone counts as deleted."""
    try:
        if not opensearch_manager.is_available():
            raise VAMSGeneralErrorResponse("OpenSearch client not available")
        
        client = opensearch_manager.get_client()
        
        # Delete the document with retry logic; a document already gone counts as deleted
        response = opensearch_operation_with_retry(
            lambda: delete_document(client, opensearch_asset_index, doc_id),
            operation_name=f"delete asset {doc_id}"
        )
        
        logger.info(f"Deleted asset document: {doc_id}")
        return True
        
    except Exception as e:
        logger.error(f"Error deleting asset document {doc_id}: {exception_log_summary(e)}")
        return False

#######################
# Business Logic Functions
#######################

def process_asset_index_request(request: AssetIndexRequest) -> IndexOperationResponse:
    """Process an asset index request with full data lookup"""
    
    try:
        # Validate input parameters using VAMS validators
        # Skip databaseId validation for archived assets (databaseId ends with #deleted)
        if not request.databaseId.endswith('#deleted'):
            (valid, message) = validate({
                'databaseId': {
                    'value': request.databaseId,
                    'validator': 'ID'
                },
                'assetId': {
                    'value': request.assetId,
                    'validator': 'ASSET_ID'
                }
            })
            if not valid:
                logger.error(f"Validation error in asset index request: {message}")
                return IndexOperationResponse(
                    success=False,
                    message="Invalid input parameters",
                    indexName=opensearch_asset_index,
                    operation="validation_error"
                )
        else:
            # For archived assets, only validate the assetId
            (valid, message) = validate({
                'assetId': {
                    'value': request.assetId,
                    'validator': 'ASSET_ID'
                }
            })
            if not valid:
                logger.error(f"Validation error in asset index request: {message}")
                return IndexOperationResponse(
                    success=False,
                    message="Invalid input parameters",
                    indexName=opensearch_asset_index,
                    operation="validation_error"
                )
        
        if request.operation == "delete":
            # Check if asset still exists. Read strongly consistent: the REMOVE event follows the
            # delete closely, and a stale read that still returns the row would index it again.
            if asset_row_exists(request.databaseId, request.assetId) is not True:
                # Asset completely removed, delete from index
                success = delete_asset_document(request.databaseId, request.assetId)
                
                return IndexOperationResponse(
                    success=success,
                    message="Asset document deleted" if success else "Failed to delete asset document",
                    documentId=build_asset_document_id(request.databaseId, request.assetId, False),
                    indexName=opensearch_asset_index,
                    operation="delete"
                )
            else:
                # Asset still exists, treat as update (might be archived)
                request.operation = "index"
        
        if request.operation == "index":
            # Get asset details
            asset_details = get_asset_details(request.databaseId, request.assetId)
            if not asset_details and asset_row_exists(request.databaseId, request.assetId) is False:
                # The row is gone (deleted, or archived and moved to the #deleted partition), so no
                # document may stand for it at this key. Removing it here also cleans up after a
                # write of an earlier event that landed late (#789).
                logger.warning(f"Asset not found for indexing: {request.databaseId}/{request.assetId}; "
                               "removing its document")
                removed = delete_asset_document(request.databaseId, request.assetId)
                return IndexOperationResponse(
                    success=removed,
                    message="Asset not found, document removed" if removed else "Failed to remove asset document",
                    documentId=build_asset_document_id(request.databaseId, request.assetId, False),
                    indexName=opensearch_asset_index,
                    operation="delete"
                )
            if not asset_details:
                logger.warning(f"Asset could not be read for indexing: {request.databaseId}/{request.assetId}")
                return IndexOperationResponse(
                    success=False,
                    message="Asset could not be read, indexing not done",
                    indexName=opensearch_asset_index,
                    operation="error"
                )
            
            # Get bucket details
            bucket_id = asset_details.get('bucketId')
            if not bucket_id:
                logger.warning(f"No bucket ID found for asset: {request.assetId}")
                return IndexOperationResponse(
                    success=True,
                    message="No bucket ID, skipping indexing",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
            
            bucket_details = get_bucket_details(bucket_id)
            if not bucket_details:
                logger.warning(f"Bucket details not found for bucket: {bucket_id}")
                return IndexOperationResponse(
                    success=True,
                    message="Bucket details not found, skipping indexing",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
            
            # Get asset metadata
            asset_metadata = get_asset_metadata(request.databaseId, request.assetId)
            
            # Get version information
            version_info = get_asset_version_info(request.databaseId, request.assetId)
            
            # Get relationship flags
            relationship_flags = get_asset_relationship_flags(request.databaseId, request.assetId)
            
            # Check if asset is archived
            is_archived = is_asset_archived(asset_details) or request.isArchived
            
            # Build document
            document = build_asset_document(
                request, asset_details, bucket_details, 
                asset_metadata, version_info, relationship_flags, is_archived
            )
            
            # Index the document
            success = index_asset_document(document)
            
            doc_id = build_asset_document_id(request.databaseId, request.assetId, False)

            if success:
                # A write can land after the asset is deleted or archived (#789): this function runs
                # in concurrent invocations with nothing ordering one asset's events, and the client
                # re-sends a write that timed out (retry_on_timeout), so the write of an earlier event
                # can complete after a later REMOVE already deleted the document. Re-reading the row,
                # strongly consistent, once the write has completed and removing the document when the
                # row is gone closes that: a row deleted or archived (moved to the #deleted partition)
                # before the write completed is seen as gone here, and one removed later has its own
                # REMOVE event, whose delete then follows the write. A conditional or versioned write
                # (if_seq_no, external versions) is not used because OpenSearch Serverless and
                # provisioned domains do not offer the same document versioning; the re-read works
                # on both.
                written_id = build_asset_document_id(
                    document.str_databaseid, document.str_assetid, document.bool_archived
                )
                still_there = asset_row_exists(request.databaseId, request.assetId)
                if still_there is False:
                    logger.warning(f"Asset {request.databaseId}/{request.assetId} was removed while it was "
                                   f"indexed; removing document {written_id}")
                    removed = delete_asset_document_id(written_id)
                    return IndexOperationResponse(
                        success=removed,
                        message="Asset removed while indexed, document removed" if removed
                        else "Failed to remove the document of a removed asset",
                        documentId=written_id,
                        indexName=opensearch_asset_index,
                        operation="delete"
                    )
                if still_there is None:
                    # Unconfirmed: report a failure so the record is processed again, which re-reads
                    # the row and removes the document if the asset is gone
                    success = False
            
            return IndexOperationResponse(
                success=success,
                message="Asset document indexed" if success else "Failed to index asset document",
                documentId=doc_id,
                indexName=opensearch_asset_index,
                operation="index"
            )
        
        else:
            raise VAMSGeneralErrorResponse(f"Unknown operation: {request.operation}")
            
    except Exception as e:
        logger.exception(f"Error processing asset index request: {e}")
        return IndexOperationResponse(
            success=False,
            message=f"Error processing request: {str(e)}",
            indexName=opensearch_asset_index,
            operation=request.operation
        )

#######################
# Event Handlers
#######################

def handle_asset_stream(event_record: Dict[str, Any]) -> IndexOperationResponse:
    """Handle DynamoDB asset table stream for asset indexing"""
    try:
        event_name = event_record.get('eventName', '')
        dynamodb_data = event_record.get('dynamodb', {})

        # A MODIFY the stream relay flagged as a compliance provenance stamp only changes no field
        # of the asset document, so it is not reindexed (the metadata or link change that caused
        # the stamp was already indexed through its own table's stream).
        if event_record.get(PROVENANCE_ONLY_FLAG) is True:
            logger.info("Skipping provenance-only MODIFY event for asset")
            return IndexOperationResponse(
                success=True,
                message="Provenance-only change, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )

        # For REMOVE events, extract IDs from Keys (always present)
        if event_name == 'REMOVE':
            keys = dynamodb_data.get('Keys', {})
            database_id = keys.get('databaseId', {}).get('S')
            asset_id = keys.get('assetId', {}).get('S')
            
            if not database_id or not asset_id:
                logger.warning("Missing database ID or asset ID in REMOVE event keys")
                return IndexOperationResponse(
                    success=True,
                    message="Missing IDs in keys, skipping",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
            
            logger.info(f"Processing REMOVE event for asset: {database_id}/{asset_id}")
            
            # Create delete request
            request = AssetIndexRequest(
                databaseId=database_id,
                assetId=asset_id,
                operation="delete"
            )
            
            # Process the delete request
            return process_asset_index_request(request)
        
        # For INSERT/MODIFY events, use NewImage
        record_data = dynamodb_data.get('NewImage', {})
        
        if not record_data:
            logger.warning("No record data found in asset stream event")
            return IndexOperationResponse(
                success=True,
                message="No record data, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )
        
        # Extract database ID and asset ID from DynamoDB record
        database_id = record_data.get('databaseId', {}).get('S')
        asset_id = record_data.get('assetId', {}).get('S')
        
        if not database_id or not asset_id:
            logger.warning("Missing database ID or asset ID in asset stream")
            return IndexOperationResponse(
                success=True,
                message="Missing IDs, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )
        
        # For INSERT/MODIFY, always index
        logger.info(f"Processing {event_name} event for asset: {database_id}/{asset_id}")
        
        # Create asset index request
        request = AssetIndexRequest(
            databaseId=database_id,
            assetId=asset_id,
            operation="index"
        )
        
        # Process the request
        return process_asset_index_request(request)
        
    except Exception as e:
        logger.exception(f"Error handling asset stream: {e}")
        return IndexOperationResponse(
            success=False,
            message=f"Error handling asset stream: {str(e)}",
            indexName=opensearch_asset_index,
            operation="error"
        )

def handle_metadata_stream(event_record: Dict[str, Any]) -> IndexOperationResponse:
    """Handle DynamoDB metadata table stream for asset indexing"""
    try:
        event_name = event_record.get('eventName', '')
        dynamodb_data = event_record.get('dynamodb', {})
        
        # For REMOVE events, Keys are always present regardless of StreamViewType
        # We should use Keys directly since OldImage won't exist for NEW_IMAGE stream type
        if event_name == 'REMOVE':
            # Get composite key from Keys (always present for REMOVE)
            keys = dynamodb_data.get('Keys', {})
            if not keys or 'databaseId:assetId:filePath' not in keys:
                logger.warning("Missing Keys in REMOVE event")
                return IndexOperationResponse(
                    success=True,
                    message="Missing Keys in REMOVE event, skipping",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
            
            composite_key = keys.get('databaseId:assetId:filePath', {}).get('S')
            if not composite_key:
                logger.warning("Missing composite key value in REMOVE event")
                return IndexOperationResponse(
                    success=True,
                    message="Missing composite key value, skipping",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
        else:
            # For INSERT/MODIFY, get the record data from NewImage
            record_data = dynamodb_data.get('NewImage', {})
            
            if not record_data:
                logger.warning("No NewImage found in INSERT/MODIFY event")
                return IndexOperationResponse(
                    success=True,
                    message="No NewImage data, skipping",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
            
            # Parse composite key format (databaseId:assetId:filePath)
            composite_key = record_data.get('databaseId:assetId:filePath', {}).get('S')
            
            if not composite_key:
                logger.warning("Missing composite key in metadata stream")
                return IndexOperationResponse(
                    success=True,
                    message="Missing composite key, skipping",
                    indexName=opensearch_asset_index,
                    operation="skip"
                )
        
        # Parse composite key
        parts = composite_key.split(':', 2)
        if len(parts) != 3:
            logger.warning(f"Invalid composite key format: {composite_key}")
            return IndexOperationResponse(
                success=True,
                message="Invalid composite key format, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )
        
        database_id, asset_id, file_path = parts
        
        # Only process if it's asset-level (file_path is "/")
        if file_path != '/':
            logger.info("File-level metadata, skipping for asset index")
            return IndexOperationResponse(
                success=True,
                message="File-level metadata, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )
        
        logger.info(f"Processing {event_name} metadata event for asset: {database_id}/{asset_id}")

        # Create asset index request
        request = AssetIndexRequest(
            databaseId=database_id,
            assetId=asset_id,
            operation="index"  # Always index for metadata changes
        )
        
        # Process the request
        return process_asset_index_request(request)
        
    except Exception as e:
        logger.exception(f"Error handling metadata stream: {e}")
        return IndexOperationResponse(
            success=False,
            message=f"Error handling metadata stream: {str(e)}",
            indexName=opensearch_asset_index,
            operation="error"
        )

def handle_asset_links_stream(event_record: Dict[str, Any]) -> List[IndexOperationResponse]:
    """Handle DynamoDB asset links table stream for asset indexing"""
    try:
        event_name = event_record.get('eventName', '')
        dynamodb_data = event_record.get('dynamodb', {})
        
        # The table is keyed on assetLinkId alone, so a REMOVE record's Keys do not name the
        # two assets; its OldImage (the deleted row) does.
        image_name = 'OldImage' if event_name == 'REMOVE' else 'NewImage'
        record_data = dynamodb_data.get(image_name, {})

        if not record_data:
            asset_link_id = dynamodb_data.get('Keys', {}).get('assetLinkId', {}).get('S')
            logger.warning(f"No {image_name} found in {event_name} event for asset link {asset_link_id}")
            return [IndexOperationResponse(
                success=True,
                message=f"No {image_name} data, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )]

        from_asset_key = record_data.get('fromAssetDatabaseId:fromAssetId', {}).get('S')
        to_asset_key = record_data.get('toAssetDatabaseId:toAssetId', {}).get('S')
        
        if not from_asset_key or not to_asset_key:
            logger.warning("Missing asset keys in asset links stream")
            return [IndexOperationResponse(
                success=True,
                message="Missing asset keys, skipping",
                indexName=opensearch_asset_index,
                operation="skip"
            )]
        
        # Parse asset keys
        from_database_id, from_asset_id = from_asset_key.split(':', 1)
        to_database_id, to_asset_id = to_asset_key.split(':', 1)
        
        results = []
        
        # Update both assets since their relationship flags may have changed
        for database_id, asset_id in [(from_database_id, from_asset_id), (to_database_id, to_asset_id)]:
            request = AssetIndexRequest(
                databaseId=database_id,
                assetId=asset_id,
                operation="index"  # Always index for link changes
            )
            
            result = process_asset_index_request(request)
            results.append(result)
        
        return results
        
    except Exception as e:
        logger.exception(f"Error handling asset links stream: {e}")
        return [IndexOperationResponse(
            success=False,
            message=f"Error handling asset links stream: {str(e)}",
            indexName=opensearch_asset_index,
            operation="error"
        )]

#######################
# Lambda Handler
#######################

def batch_item_identifier(record: Dict[str, Any]) -> Optional[str]:
    """Return the partial-batch identifier for an event-source record.

    An SQS record is identified by its messageId, a DynamoDB stream record by the
    shard record's SequenceNumber. Returns None for a record that carries neither
    (a hand-built or direct invocation), where partial-batch reporting does not
    apply.
    """
    message_id = record.get('messageId')
    if message_id:
        return message_id

    sequence_number = (record.get('dynamodb') or {}).get('SequenceNumber')
    if sequence_number:
        return sequence_number

    return None


def all_batch_item_failures(event) -> List[Dict[str, str]]:
    """Identify every record in the event, for reporting a whole batch as failed.

    Used when the failure is not attributable to one record. Re-processing an
    already-indexed record is harmless (indexing is an upsert keyed by the
    document id), so redriving the whole batch is the safe direction.
    """
    failures = []
    if not isinstance(event, dict):
        return failures
    for record in (event.get('Records') or []):
        identifier = batch_item_identifier(record)
        if identifier:
            failures.append({'itemIdentifier': identifier})
    return failures


def with_batch_item_failures(response, event, failures: List[Dict[str, str]]):
    """Attach the partial-batch failure report to an event-source response.

    A response that carries no `batchItemFailures` is a whole-batch SUCCESS to the
    event-source mapping, so every exit path of an event-source invocation must
    report, including the error ones.
    """
    if isinstance(event, dict) and 'Records' in event:
        if failures:
            logger.warning(failed_records_log_line(failures))
        response['batchItemFailures'] = failures
    return response


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for asset indexing operations"""
    global claims_and_roles

    try:
        logger.info(f"Processing asset indexing event: {event_log_summary(event)}")

        # Before any record: a setting that cannot be read fails the batch here, with nothing written,
        # and the handler below reports every record of it for redelivery.
        load_opensearch_settings()

        results = []
        batch_item_failures: List[Dict[str, str]] = []

        # Handle different event sources
        if 'Records' in event:
            for record in event['Records']:
                record_results_start = len(results)
                event_source = record.get('eventSource', '')

                if event_source == 'aws:dynamodb':
                    # Determine which table based on event source ARN
                    source_arn = record.get('eventSourceARN', '')
                    
                    if asset_storage_table_name in source_arn:
                        # Asset table stream
                        result = handle_asset_stream(record)
                        results.append(result)
                        
                    elif asset_file_metadata_table_name in source_arn:
                        # Metadata table stream
                        result = handle_metadata_stream(record)
                        results.append(result)
                        
                    elif asset_links_table_name in source_arn:
                        # Asset links table stream
                        link_results = handle_asset_links_stream(record)
                        results.extend(link_results)
                        
                    else:
                        logger.warning(f"Unknown DynamoDB table in source ARN: {source_arn}")
                
                elif event_source == 'aws:sqs':
                    # SQS message (contains SNS message with DynamoDB stream record)
                    try:
                        # Parse SQS message body
                        body = record.get('body', '')
                        if isinstance(body, str):
                            body = json.loads(body)
                        
                        # Check if this is an SNS message
                        if body.get('Type') == 'Notification' and body.get('Message'):
                            # Parse SNS message
                            sns_message = body.get('Message')
                            if isinstance(sns_message, str):
                                sns_message = json.loads(sns_message)
                            
                            # First check if SNS message is a direct DynamoDB stream record (from SNS queuing Lambda)
                            # This is the direct SNS→SQS path - check by eventSourceARN or eventName
                            source_arn = sns_message.get('eventSourceARN', '')
                            
                            if asset_storage_table_name in source_arn:
                                # Direct asset table stream from SNS queuing Lambda
                                result = handle_asset_stream(sns_message)
                                results.append(result)
                            elif asset_file_metadata_table_name in source_arn:
                                # Direct metadata table stream from SNS queuing Lambda
                                result = handle_metadata_stream(sns_message)
                                results.append(result)
                            elif asset_links_table_name in source_arn:
                                # Direct asset links table stream from SNS queuing Lambda
                                link_results = handle_asset_links_stream(sns_message)
                                results.extend(link_results)
                            # Fallback: check if it's a DynamoDB stream by eventName and try to determine type
                            elif sns_message.get('eventName') in ['INSERT', 'MODIFY', 'REMOVE']:
                                # This is a DynamoDB stream record, try to determine type by data structure
                                dynamodb_data = sns_message.get('dynamodb', {})
                                new_image = dynamodb_data.get('NewImage', {})
                                old_image = dynamodb_data.get('OldImage', {})
                                keys = dynamodb_data.get('Keys', {})
                                
                                # Check if it has assetLinkId (asset links table)
                                if 'assetLinkId' in new_image or 'assetLinkId' in old_image or 'assetLinkId' in keys:
                                    link_results = handle_asset_links_stream(sns_message)
                                    results.extend(link_results)
                                # Check if it has assetId and databaseId (could be asset or metadata)
                                elif ('assetId' in new_image or 'assetId' in old_image or 'assetId' in keys) and \
                                     ('databaseId' in new_image or 'databaseId' in old_image or 'databaseId' in keys):
                                    # Try to determine if it's asset or metadata by checking assetId format
                                    asset_id_value = new_image.get('assetId', {}).get('S') or \
                                                    old_image.get('assetId', {}).get('S') or \
                                                    keys.get('assetId', {}).get('S')
                                    
                                    if asset_id_value and '/' in asset_id_value:
                                        # Has path, likely metadata
                                        result = handle_metadata_stream(sns_message)
                                        results.append(result)
                                    else:
                                        # No path, likely asset
                                        result = handle_asset_stream(sns_message)
                                        results.append(result)
                                else:
                                    logger.warning(f"Cannot determine DynamoDB table type from SNS message structure")
                            
                            else:
                                logger.warning(f"SNS message does not contain recognized event format (no eventSource, eventName, or Records): {list(sns_message.keys())}")
                        else:
                            logger.warning("SQS message is not an SNS notification")
                    except json.JSONDecodeError as e:
                        logger.exception(f"Error parsing SQS/SNS message: {e}")
                        results.append(IndexOperationResponse(
                            success=False,
                            message=f"Error parsing SQS/SNS message: {str(e)}",
                            indexName=opensearch_asset_index,
                            operation="error"
                        ))
                        
                else:
                    logger.warning(f"Unknown event source: {event_source}")

                if any(not r.success for r in results[record_results_start:]):
                    identifier = batch_item_identifier(record)
                    if identifier:
                        batch_item_failures.append({'itemIdentifier': identifier})
                    else:
                        logger.warning(
                            "Asset indexing failed for a record that carries no messageId or "
                            "SequenceNumber; the failure cannot be reported for redrive"
                        )

        else:
            # Direct invocation with AssetIndexRequest
            try:
                request = parse(event, model=AssetIndexRequest)
                result = process_asset_index_request(request)
                results.append(result)
            except ValidationError as v:
                logger.exception(f"Validation error: {v}")
                return validation_error(body={'message': validation_error_message(v)}, event=event)

        # Summarize results
        successful = sum(1 for r in results if r.success)
        total = len(results)

        response_body = {
            'message': f"Processed {successful}/{total} asset indexing operations successfully",
            'results': [r.dict() for r in results]
        }

        # Partial-batch failure report. The event-source mapping redrives only the
        # records whose indexing failed; without it a failed index write is deleted
        # from the queue as if it had been processed.
        return with_batch_item_failures(
            success(body=response_body), event, batch_item_failures)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return with_batch_item_failures(
            validation_error(body={'message': validation_error_message(v)}, event=event),
            event, all_batch_item_failures(event))
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return with_batch_item_failures(
            general_error(body={'message': str(v)}, event=event),
            event, all_batch_item_failures(event))
    except Exception as e:
        logger.exception(f"Internal error in asset indexer: {e}")
        # The failure is not attributable to one record, so the whole batch is
        # reported: an error response without a failure report deletes every
        # message in it.
        return with_batch_item_failures(
            internal_error(event=event), event, all_batch_item_failures(event))