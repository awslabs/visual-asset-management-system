"""
Garnet Framework File Indexer for VAMS.

This Lambda function processes file change events and converts file data
to NGSI-LD format for ingestion into the Garnet Framework knowledge graph.

Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: Apache-2.0
"""

import os
import json
import boto3
import uuid
import urllib.parse
from decimal import Decimal
from datetime import datetime
from typing import Dict, Any, Optional, List, Tuple
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.resourceNames import get_table_name, ResourceKeys
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from common.batchItemFailures import (
    all_batch_item_failures,
    batch_item_identifier,
    with_batch_item_failures,
)
from common.syncTracking import (
    SYNC_OBJECT_TYPE_ASSET_FILE,
    SYNC_ACTION_CREATE,
    SYNC_ACTION_DELETE,
    SYNC_ACTION_MODIFY,
    SYNC_STATUS_FAILED,
    SYNC_STATUS_SUCCESS,
    write_outbound_sync_record,
)
from common.validators import validate
from common.eventLogSummary import event_log_summary
from common.dynamodb import query_all_items
from common.s3MetadataKeys import (
    SEARCHABLE_VAMS_METADATA_KEYS,
    decode_metadata_value,
    is_system_metadata_key,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_RELOCATION_VALUES,
)
from common.s3 import S3_VERSIONS_PAGE_SIZE, is_object_version_archived, list_all_object_versions, region_routing_s3_client, bucket_region_fields
from common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS, EXCLUDED_FILE_PATH_PATTERNS
from common.systemFolders import SYSTEM_OWNED_FOLDERS
from common.assetLocations import layout_fields, normalize_base_prefix, object_key_for_path
from common.fileAttribution import AMBIGUOUS, attribute_object, binding_of, stored_location
from common.bucketRegistrations import REGISTRATION_DUPLICATE_OF_FIELD
from common.indexerEvents import UnreadableMessages, carry_bucket_id_stamp, stamped_bucket_id
from common.dynamoDbMetadataKeys import is_excluded_metadata_record
from models.common import VAMSGeneralErrorResponse

# Helper function to convert Decimal to int/float for JSON serialization
def decimal_to_number(obj):
    """Convert Decimal objects to int or float for JSON serialization"""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
s3_client = region_routing_s3_client()
sqs = boto3.client('sqs', config=retry_config)
logger = safeLogger(service_name="GarnetFileIndexer")
# The Consumer dimension of the count of the bodies this function cannot read.
UNREADABLE_CONSUMER = "garnetDataIndexFile"

# System type identifier for outbound sync tracking records.
SYNC_SYSTEM_TYPE = "garnetFramework"


def _sync_action_for_stream_event(event_name: str) -> str:
    """Map a DynamoDB stream event name onto a sync-tracking action.

    Mirrors the asset and database indexers: a first-time index (INSERT) is a
    create and a removed metadata record is a delete. The Garnet entity itself is
    re-sent with the archived flag rather than removed from the broker, so the
    action describes what happened to the VAMS record.
    """
    if event_name == 'INSERT':
        return SYNC_ACTION_CREATE
    if event_name == 'REMOVE':
        return SYNC_ACTION_DELETE
    return SYNC_ACTION_MODIFY


def _sync_action_for_s3_event(event_name: str) -> str:
    """Map an S3 notification event name onto a sync-tracking action."""
    if event_name.startswith('ObjectCreated'):
        return SYNC_ACTION_CREATE
    if event_name.startswith('ObjectRemoved'):
        return SYNC_ACTION_DELETE
    return SYNC_ACTION_MODIFY


def _record_sync(object_type, action, success, database_id, asset_id=None,
                 file_path=None, s3_version_id=None, entity_id=None):
    """Best-effort outbound sync tracking record, and the audit record of this one entity. Success
    means the entity was queued onto the Garnet ingestion queue; broker delivery is asynchronous."""
    ctx = current_audit_context()
    if ctx is not None:
        log_action(ctx.event, "garnetFileSync", outcome="success" if success else "failed",
                   reason=None if success else "internal", database_id=database_id, asset_id=asset_id,
                   file_path=file_path, details={"operation": action, "objectType": object_type,
                                                 "entityId": entity_id})
    write_outbound_sync_record(
        object_type,
        database_id,
        SYNC_SYSTEM_TYPE,
        garnet_ingestion_queue_url,
        action,
        SYNC_STATUS_SUCCESS if success else SYNC_STATUS_FAILED,
        asset_id=asset_id,
        file_path=file_path,
        s3_version_id=s3_version_id,
        error_message=None if success else "Failed to send entity to Garnet ingestion queue",
        sync_system_entity_id=entity_id,
    )


# Excluded patterns or prefixes from file paths to exclude
excluded_prefixes = RESERVED_S3_PREFIX_FOLDERS | SYSTEM_OWNED_FOLDERS
excluded_patterns = EXCLUDED_FILE_PATH_PATTERNS

# HeadObject error codes for a key or version that does not exist. A HeadObject error
# carries no body, so botocore reports the HTTP status as the code.
S3_NOT_FOUND_ERROR_CODES = ('NoSuchKey', '404', 'NotFound')

try:
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_file_metadata_storage_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    file_attribute_storage_table_name = get_table_name(ResourceKeys.FILE_ATTRIBUTE_STORAGE_TABLE)
    s3_asset_buckets_storage_table_name = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    garnet_ingestion_queue_url = os.environ["GARNET_INGESTION_QUEUE_URL"]
    garnet_api_endpoint = os.environ["GARNET_API_ENDPOINT"]
except Exception as e:
    logger.exception("Failed loading environment variables and resource names")
    raise e

asset_storage_table = dynamodb.Table(asset_storage_table_name)
asset_file_metadata_table = dynamodb.Table(asset_file_metadata_storage_table_name)
file_attribute_table = dynamodb.Table(file_attribute_storage_table_name)
s3_asset_buckets_table = dynamodb.Table(s3_asset_buckets_storage_table_name)

#######################
# Utility Functions
#######################

def extract_file_extension(file_path: str) -> Optional[str]:
    """Extract file extension from file path.

    Read from the basename, so a dot in a parent folder name (`/folder.v2/LICENSE`)
    is not mistaken for an extension. A file with no extension has none.
    """
    if file_path.endswith('/'):
        return None
    basename = os.path.basename(file_path)
    if '.' not in basename:
        return None
    return basename.split('.')[-1].lower()

def is_folder_path(file_path: str) -> bool:
    """Check if path represents a folder.

    Folder-ness is decided from the key shape alone. A missing filename extension
    does not mean a folder: `LICENSE`, `Dockerfile`, `Makefile` and extension-less
    data exports are ordinary files, and upload validation accepts them.
    """
    return file_path.endswith('/')

def should_skip_file(s3_key: str) -> bool:
    """Check if file should be skipped based on excluded patterns/prefixes"""
    # Skip folder markers
    if s3_key.endswith('/'):
        return True
    
    # Check if s3_key contains any excluded patterns
    if any(pattern in s3_key for pattern in excluded_patterns):
        return True
    
    # Check if any path component is a reserved excluded folder.
    path_parts = s3_key.split('/')
    for part in path_parts:
        if part in excluded_prefixes:
            return True

    return False

#######################
# Data Retrieval Functions
#######################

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

        details = {
            'bucketId': bucket_id,
            'bucketName': bucket_name,
            'baseAssetsPrefix': base_assets_prefix,
            **layout_fields(bucket),
            **bucket_region_fields(bucket)
        }
        # The registration this row duplicates, so the attribution check treats both as one.
        if bucket.get(REGISTRATION_DUPLICATE_OF_FIELD):
            details[REGISTRATION_DUPLICATE_OF_FIELD] = bucket[REGISTRATION_DUPLICATE_OF_FIELD]
        return details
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

def get_asset_details_any_state(database_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    """Get asset details from the live partition, falling back to the archived one.

    Archiving an asset moves its record to the `{databaseId}#deleted` partition, while
    its files keep the live database id in their S3 metadata.
    """
    asset_details = get_asset_details(database_id, asset_id)
    if asset_details or database_id.endswith('#deleted'):
        return asset_details
    return get_asset_details(f"{database_id}#deleted", asset_id)

def _asset_row_for_attribution(database_id: str, asset_id: str, include_archived: bool):
    """(row, archived) for `common.fileAttribution`: the live row, else (when asked) the archived one."""
    live = get_asset_details(database_id, asset_id)
    if live and live.get('status') != 'archived':
        return live, False
    if include_archived:
        archived = get_asset_details(f"{database_id}#deleted", asset_id)
        if archived:
            return archived, True
        if live:
            return live, True
    return None, False

def get_file_metadata(database_id: str, asset_id: str, file_path: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Get file-specific metadata AND attributes from schema tables.
    Returns separate dictionaries for metadata and attributes with value and type information.
    
    Returns:
        Tuple of (metadata_dict, attributes_dict)
    """
    try:
        # Build composite key for new schema
        composite_key = f"{database_id}:{asset_id}:{file_path}"
        
        metadata = {}
        attributes = {}
        
        # Query assetFileMetadataStorageTable for metadata fields
        metadata_items = query_all_items(
            asset_file_metadata_table,
            IndexName='DatabaseIdAssetIdFilePathIndex',
            KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
        )

        for item in metadata_items:
            metadata_key = item.get('metadataKey')
            metadata_value = item.get('metadataValue')
            metadata_value_type = item.get('metadataValueType', 'string')
            
            # Skip system metadata records
            if is_excluded_metadata_record(metadata_key):
                logger.debug(f"Skipping system metadata: {metadata_key}")
                continue
            
            if metadata_key and metadata_value:
                metadata[metadata_key] = {
                    'value': metadata_value,
                    'type': metadata_value_type
                }
        
        # Query fileAttributeStorageTable for attribute fields
        attribute_items = query_all_items(
            file_attribute_table,
            IndexName='DatabaseIdAssetIdFilePathIndex',
            KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
        )

        for item in attribute_items:
            attribute_key = item.get('attributeKey')
            attribute_value = item.get('attributeValue')
            attribute_value_type = item.get('attributeValueType', 'string')
            
            if attribute_key and attribute_value:
                attributes[attribute_key] = {
                    'value': attribute_value,
                    'type': attribute_value_type
                }
        
        return metadata, attributes
    except Exception as e:
        logger.exception(f"Error getting file metadata for {database_id}/{asset_id}/{file_path}: {e}")
        return {}, {}

def file_info_from_head(response: Dict[str, Any]) -> Dict[str, Any]:
    """File information carried on a HeadObject response"""
    file_info = {
        'size': response.get('ContentLength'),
        'lastModified': response.get('LastModified').isoformat() if response.get('LastModified') else None,
        'etag': response.get('ETag', '').strip('"'),
        'versionId': response.get('VersionId', 'null'),
        'contentType': response.get('ContentType')
    }

    # Extract additional metadata from S3 object metadata
    s3_metadata = response.get('Metadata', {})
    for key, value in s3_metadata.items():
        # A non-ASCII value is stored as RFC 2047 encoded words (encode_metadata);
        # index its text, as sys_file.s3Metadata records it
        if key in SEARCHABLE_VAMS_METADATA_KEYS or not is_system_metadata_key(key):
            file_info[f"s3_{key}"] = decode_metadata_value(value)

    return file_info

def get_s3_object_head(bucket_name: str, s3_key: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Get the HeadObject response that describes a key, and whether the key is archived.

    A live key is described by its current version. A key whose current version is a
    delete marker is archived and is described by its newest remaining version
    (ListObjectVersions lists a key's versions newest first). Only the first page of that
    listing is read; the key's own entries lead it, ahead of any longer sibling key. A key
    with no remaining version returns (None, False). A HeadObject error other than
    not-found is raised. The archive check (is_object_version_archived) is best-effort, so
    an error inside it reads as a key with no remaining version.
    """
    try:
        return s3_client.head_object(Bucket=bucket_name, Key=s3_key), False
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') not in S3_NOT_FOUND_ERROR_CODES:
            raise

    if not is_object_version_archived(bucket_name, s3_key, client=s3_client):
        return None, False

    versions = list_all_object_versions(
        bucket_name, s3_key, client=s3_client, max_keys=S3_VERSIONS_PAGE_SIZE
    ).get('Versions', [])
    newest = next((version for version in versions if version.get('Key') == s3_key), None)
    if newest is None:
        return None, False

    try:
        return s3_client.head_object(
            Bucket=bucket_name, Key=s3_key, VersionId=newest['VersionId']), True
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') not in S3_NOT_FOUND_ERROR_CODES:
            raise
        return None, False

def get_s3_file_info(bucket_name: str, s3_key: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Get S3 file information and archive status"""
    try:
        head_response, is_archived = get_s3_object_head(bucket_name, s3_key)
    except Exception as e:
        logger.exception(f"Error getting S3 file info for {bucket_name}/{s3_key}: {e}")
        return None, False

    if head_response is None:
        return None, False
    return file_info_from_head(head_response), is_archived

#######################
# NGSI-LD Conversion Functions
#######################

def convert_file_to_ngsi_ld(
    database_id: str,
    asset_id: str,
    file_path: str,
    asset_data: Dict[str, Any],
    bucket_details: Dict[str, Any],
    file_metadata: Dict[str, Any],
    file_attributes: Dict[str, Any],
    s3_file_info: Optional[Dict[str, Any]],
    is_archived: bool
) -> Dict[str, Any]:
    """
    Convert VAMS file data to NGSI-LD format for Garnet Framework.
    
    NGSI-LD Reference: https://garnet-framework.tech/docs/getting-started/ngsi-ld
    
    Args:
        database_id: The database ID
        asset_id: The asset ID
        file_path: The relative file path
        asset_data: Parent asset information
        bucket_details: S3 bucket details
        file_metadata: File metadata dictionary
        file_attributes: File attributes dictionary
        s3_file_info: S3 file information
        is_archived: Whether file is archived
        
    Returns:
        NGSI-LD formatted entity
    """
    try:
        # URL encode the file path for the entity ID
        encoded_file_path = urllib.parse.quote(file_path, safe='')
        
        # Create base NGSI-LD entity
        ngsi_ld_entity = {
            "id": f"urn:vams:file:{database_id}:{asset_id}:{encoded_file_path}",
            "type": "VAMSFile",
            "scope": [f"/Database/{database_id}/Asset/{asset_id}/File/{encoded_file_path}"],
            # "@context": [
            #     "https://uri.etsi.org/ngsi-ld/v1/ngsi-ld-core-context.jsonld",
            #     {
            #         "vams": "https://vams.aws.com/ontology/",
            #         "VAMSFile": "vams:File",
            #         "filePath": "vams:filePath",
            #         "fileExtension": "vams:fileExtension",
            #         "fileSize": "vams:fileSize",
            #         "lastModified": "vams:lastModified",
            #         "contentType": "vams:contentType",
            #         "etag": "vams:etag",
            #         "s3VersionId": "vams:s3VersionId",
            #         "s3Key": "vams:s3Key",
            #         "bucketName": "vams:bucketName",
            #         "assetName": "vams:assetName",
            #         "isArchived": "vams:isArchived",
            #         "belongsToAsset": "vams:belongsToAsset"
            #     }
            # ]
        }
        
        # Add file path property
        ngsi_ld_entity["filePath"] = {
            "type": "Property",
            "value": file_path
        }
        
        # Add file extension if available
        file_ext = extract_file_extension(file_path)
        if file_ext:
            ngsi_ld_entity["fileExtension"] = {
                "type": "Property",
                "value": file_ext
            }
        
        # Add S3 file information if available
        if s3_file_info:
            if s3_file_info.get('size') is not None:
                ngsi_ld_entity["fileSize"] = {
                    "type": "Property",
                    "value": s3_file_info['size']
                }
            
            if s3_file_info.get('lastModified'):
                ngsi_ld_entity["lastModified"] = {
                    "type": "Property",
                    "value": {
                        "@type": "DateTime",
                        "@value": s3_file_info['lastModified']
                    }
                }
            
            if s3_file_info.get('contentType'):
                ngsi_ld_entity["contentType"] = {
                    "type": "Property",
                    "value": s3_file_info['contentType']
                }
            
            if s3_file_info.get('etag'):
                ngsi_ld_entity["etag"] = {
                    "type": "Property",
                    "value": s3_file_info['etag']
                }
            
            if s3_file_info.get('versionId'):
                ngsi_ld_entity["s3VersionId"] = {
                    "type": "Property",
                    "value": s3_file_info['versionId']
                }
        
        # Add bucket information
        if bucket_details:
            if bucket_details.get('bucketName'):
                ngsi_ld_entity["bucketName"] = {
                    "type": "Property",
                    "value": bucket_details['bucketName']
                }
            
            # Calculate full S3 key. The path is the one relative_path_in gives the key, so the key is that
            # function's inverse, which drops exactly one leading slash: in the folder A1/, /x names A1/x and
            # //x names A1//x, another file (#2128).
            s3_key = object_key_for_path(stored_location({**asset_data, 'assetId': asset_id}, bucket_details),
                                         file_path) or ''
            
            ngsi_ld_entity["s3Key"] = {
                "type": "Property",
                "value": s3_key
            }
        
        # Add asset name for context
        if asset_data.get('assetName'):
            ngsi_ld_entity["assetName"] = {
                "type": "Property",
                "value": asset_data['assetName']
            }
        
        # Add archived status
        ngsi_ld_entity["isArchived"] = {
            "type": "Property",
            "value": is_archived
        }
        
        # Add custom metadata as properties using metadataValueType
        if file_metadata:
            for key, metadata_info in file_metadata.items():
                # Prefix custom metadata to avoid conflicts
                metadata_key = f"metadata_{key}"
                
                # Extract value and type from metadata info
                metadata_value = metadata_info.get('value')
                metadata_type = metadata_info.get('type', 'string').lower()
                
                # Use metadataValueType to determine NGSI-LD property type
                if metadata_type in ['geopoint', 'geojson']:
                    # Parse the value as JSON for GeoJSON types
                    try:
                        geo_value = json.loads(metadata_value) if isinstance(metadata_value, str) else metadata_value
                        ngsi_ld_entity[metadata_key] = {
                            "type": "GeoProperty",
                            "value": geo_value
                        }
                    except (json.JSONDecodeError, TypeError) as e:
                        logger.warning(f"Failed to parse GeoJSON metadata {key}: {e}, using as Property")
                        ngsi_ld_entity[metadata_key] = {
                            "type": "Property",
                            "value": metadata_value
                        }
                
                elif metadata_type == 'json':
                    # Parse the value as JSON for JSON type
                    try:
                        json_value = json.loads(metadata_value) if isinstance(metadata_value, str) else metadata_value
                        ngsi_ld_entity[metadata_key] = {
                            "type": "JsonProperty",
                            "json": json_value
                        }
                    except (json.JSONDecodeError, TypeError) as e:
                        logger.warning(f"Failed to parse JSON metadata {key}: {e}, using as Property")
                        ngsi_ld_entity[metadata_key] = {
                            "type": "Property",
                            "value": metadata_value
                        }
                
                elif metadata_type in ['xyz', 'wxyz', 'matrix4x4', 'lla']:
                    # These are JSON structures but should be stored as JsonProperty
                    try:
                        json_value = json.loads(metadata_value) if isinstance(metadata_value, str) else metadata_value
                        ngsi_ld_entity[metadata_key] = {
                            "type": "JsonProperty",
                            "json": json_value
                        }
                    except (json.JSONDecodeError, TypeError) as e:
                        logger.warning(f"Failed to parse {metadata_type} metadata {key}: {e}, using as Property")
                        ngsi_ld_entity[metadata_key] = {
                            "type": "Property",
                            "value": metadata_value
                        }
                
                else:
                    # All other types (string, number, boolean, date, etc.) use Property
                    ngsi_ld_entity[metadata_key] = {
                        "type": "Property",
                        "value": metadata_value
                    }
        
        # Add custom attributes as properties using attributeValueType
        # Note: File attributes only support STRING type per VAMS validation
        if file_attributes:
            for key, attribute_info in file_attributes.items():
                # Prefix custom attributes to avoid conflicts
                attribute_key = f"attribute_{key}"
                
                # Extract value and type from attribute info
                attribute_value = attribute_info.get('value')
                attribute_type = attribute_info.get('type', 'string').lower()
                
                # File attributes are always strings per VAMS validation, use Property
                ngsi_ld_entity[attribute_key] = {
                    "type": "Property",
                    "value": attribute_value
                }
        
        # Add relationship to parent asset
        ngsi_ld_entity["belongsToAsset"] = {
            "type": "Relationship",
            "object": f"urn:vams:asset:{database_id}:{asset_id}"
        }
        
        return ngsi_ld_entity
        
    except Exception as e:
        logger.exception(f"Error converting file to NGSI-LD: {e}")
        raise VAMSGeneralErrorResponse("Error converting file data to NGSI-LD format")

#######################
# Garnet Integration Functions
#######################

def send_to_garnet_ingestion_queue(ngsi_ld_entity: Dict[str, Any]) -> bool:
    """
    Send NGSI-LD entity to Garnet Framework ingestion queue.
    
    Args:
        ngsi_ld_entity: The NGSI-LD formatted entity
        
    Returns:
        True if successful, False otherwise
    """
    try:
        # Name the entity, never its attribute values: they are the asset's field and metadata values
        logger.info(
            f"Sending NGSI-LD entity {ngsi_ld_entity.get('id')} ({ngsi_ld_entity.get('type')}, "
            f"{len(ngsi_ld_entity)} field(s)) to Garnet ingestion queue"
        )
        
        # Send NGSI-LD entity directly to SQS queue (use decimal_to_number for serialization)
        response = sqs.send_message(
            QueueUrl=garnet_ingestion_queue_url,
            MessageBody=json.dumps(ngsi_ld_entity, default=decimal_to_number),
            MessageAttributes={
                'entityType': {
                    'StringValue': 'VAMSFile',
                    'DataType': 'String'
                },
                'source': {
                    'StringValue': 'vams-file-indexer',
                    'DataType': 'String'
                }
            }
        )
        
        logger.info(f"Successfully sent file entity to Garnet ingestion queue: {ngsi_ld_entity['id']}, MessageId: {response.get('MessageId')}")
        return True
        
    except Exception as e:
        logger.exception(f"Error sending entity to Garnet ingestion queue: {e}")
        return False

#######################
# Business Logic Functions
#######################

def handle_s3_notification(event_record: Dict[str, Any]) -> bool:
    """
    Handle S3 bucket notification for file indexing.
    Uses same pattern as OpenSearch fileIndexer.py handle_s3_notification().
    
    Note: S3 events come through sqsBucketSync lambda which adds ASSET_BUCKET_NAME/PREFIX
    
    Args:
        event_record: S3 event record
        
    Returns:
        True if successful, False otherwise
    """
    try:
        # Extract S3 information from event
        s3_info = event_record.get('s3', {})
        bucket_name = s3_info.get('bucket', {}).get('name')
        s3_key = s3_info.get('object', {}).get('key')
        event_name = event_record.get('eventName', '')
        
        if not bucket_name or not s3_key:
            logger.error("Missing S3 bucket or key information")
            return False
        
        # URL decode the S3 key
        s3_key = urllib.parse.unquote_plus(s3_key)
        
        # Skip folder markers
        if s3_key.endswith('/'):
            logger.info(f"Skipping folder marker: {s3_key}")
            return True
        
        # Skip excluded prefixes and patterns
        if any(pattern in s3_key for pattern in excluded_patterns):
            logger.info(f"Ignoring file with excluded pattern: {s3_key}")
            return True
        
        # Excluded prefixes are reserved directory segment names, so match a whole path
        # segment exactly - a base filename like "preview.jpg" must NOT be excluded, while
        # a reserved folder like ".../preview/..." still is.
        path_parts = s3_key.split('/')
        for part in path_parts:
            if part in excluded_prefixes:
                logger.info(f"Ignoring excluded prefix file: {s3_key}")
                return True

        logger.info(f"Processing S3 event: {event_name} for {s3_key}")
        
        # Resolve the key from S3 rather than from the event: the current version of a
        # live key, or the newest remaining version of a key whose current version is a
        # delete marker. A key with no remaining version was permanently deleted, and the
        # ingestion queue cannot delete an entity, so the record is acknowledged unchanged.
        try:
            s3_response, is_archived = get_s3_object_head(bucket_name, s3_key)
        except ClientError as e:
            logger.warning(f"Error getting S3 object metadata for {s3_key}: {e}")
            return False

        if s3_response is None:
            logger.info(f"No version of {s3_key} remains; Garnet entity left unchanged")
            return True

        # The asset (live or archived) whose stored location holds the key in this bucket: the
        # record's binding, the location index, then before the index is ready the stamp and the
        # first folder, each checked against the bucket and the location.
        attribution = attribute_object(
            bucket_name, s3_key,
            asset_table=asset_storage_table,
            buckets_table=s3_asset_buckets_table,
            binding=binding_of(event_record),
            include_archived=True,
            read_stamp=lambda: s3_response.get('Metadata', {}),
            asset_table_name=asset_storage_table_name,
            get_row=_asset_row_for_attribution,
            get_registration=lambda bucket_id: get_bucket_details(bucket_id),
            registration_bucket_id=stamped_bucket_id(event_record),
        )
        if not attribution.attributed:
            reason = 'claimed by several assets' if attribution.status == AMBIGUOUS else 'in no asset location'
            logger.warning(f"S3 file {s3_key} is {reason}; skipping")
            return True  # Skip, not an error
        database_id = attribution.database_id
        asset_id = attribution.asset_id
        asset_details = attribution.asset_row
        relative_path = attribution.relative_path

        change_source = (s3_response.get('Metadata') or {}).get(VAMS_CHANGE_SOURCE_METADATA_KEY)
        if event_name.startswith('ObjectCreated') and change_source in VAMS_CHANGE_SOURCE_RELOCATION_VALUES:
            # A relocation (the upgrade step that moves a single-file asset's file into its own folder) copies
            # every version the file held to a new key at the same asset path. The entity is keyed by that
            # path; the step's search re-index of the path, through the file metadata stream, sends it once
            # with the new key and the newest version, so no entity is sent per copied version here.
            logger.info(f"Not sending {database_id}/{asset_id}{relative_path} to Garnet: the object was "
                        f"written by '{change_source}', which relocates a stored version")
            return True

        # Get bucket details
        bucket_details = get_bucket_details(asset_details.get('bucketId'))
        if not bucket_details:
            logger.warning(f"Bucket details not found for asset: {asset_id}")
            return True  # Skip, not an error
        
        # Get file metadata and attributes
        file_metadata, file_attributes = get_file_metadata(database_id, asset_id, relative_path)
        
        # S3 file information from the version resolved above
        s3_file_info = file_info_from_head(s3_response)
        
        # Convert to NGSI-LD format
        ngsi_ld_entity = convert_file_to_ngsi_ld(
            database_id,
            asset_id,
            relative_path,
            asset_details,
            bucket_details,
            file_metadata,
            file_attributes,
            s3_file_info,
            is_archived
        )
        
        # Send to Garnet ingestion queue
        success = send_to_garnet_ingestion_queue(ngsi_ld_entity)
        if success:
            logger.info(f"Successfully sent file to Garnet from S3 event: {database_id}/{asset_id}{relative_path}")
        else:
            logger.error(f"Failed to send file to Garnet from S3 event: {database_id}/{asset_id}{relative_path}")
        _record_sync(SYNC_OBJECT_TYPE_ASSET_FILE,
                     _sync_action_for_s3_event(event_name), success,
                     database_id, asset_id=asset_id, file_path=relative_path,
                     s3_version_id=(s3_file_info or {}).get("versionId"),
                     entity_id=ngsi_ld_entity["id"])
        return success
        
    except Exception as e:
        logger.exception(f"Error handling S3 notification: {e}")
        return False

def handle_file_metadata_stream(event_record: Dict[str, Any]) -> bool:
    """
    Handle DynamoDB file metadata/attribute table stream for Garnet indexing.
    Uses same pattern as OpenSearch fileIndexer.py handle_metadata_stream().
    
    Args:
        event_record: DynamoDB stream record
        
    Returns:
        True if successful, False otherwise
    """
    try:
        event_name = event_record.get('eventName', '')
        dynamodb_data = event_record.get('dynamodb', {})
        
        # Extract composite key
        composite_key = None
        
        if event_name == 'REMOVE':
            # For REMOVE events, use Keys
            keys = dynamodb_data.get('Keys', {})
            composite_key = keys.get('databaseId:assetId:filePath', {}).get('S')
        else:
            # For INSERT/MODIFY events, use NewImage
            record_data = dynamodb_data.get('NewImage', {})
            composite_key = record_data.get('databaseId:assetId:filePath', {}).get('S')
        
        if not composite_key:
            logger.warning("Missing composite key in file metadata stream")
            return True  # Skip, not an error
        
        # Parse composite key
        parts = composite_key.split(':', 2)
        if len(parts) != 3:
            logger.warning(f"Invalid composite key format: {composite_key}")
            return True  # Skip, not an error
        
        database_id, asset_id, file_path = parts
        
        # Skip asset-level metadata (file_path = "/")
        if file_path == '/':
            logger.info("Asset-level metadata, skipping for file indexer")
            return True  # Skip, not an error
        
        # Skip folder paths
        if is_folder_path(file_path):
            logger.info(f"Folder path metadata, skipping: {file_path}")
            return True  # Skip, not an error
        
        logger.info(f"Processing {event_name} event for file metadata: {database_id}/{asset_id}{file_path}")
        
        # For any metadata/attribute change, re-index the entire file
        asset_details = get_asset_details(database_id, asset_id)
        if not asset_details:
            logger.warning(f"Asset not found for file metadata indexing: {database_id}/{asset_id}")
            return True  # Not an error, asset might have been deleted
        
        # Get bucket details
        bucket_id = asset_details.get('bucketId')
        if not bucket_id:
            logger.warning(f"No bucket ID found for asset: {asset_id}")
            return True  # Skip, not an error
        
        bucket_details = get_bucket_details(bucket_id)
        if not bucket_details:
            logger.warning(f"Bucket details not found for bucket: {bucket_id}")
            return True  # Skip, not an error
        
        # Get file metadata and attributes
        file_metadata, file_attributes = get_file_metadata(database_id, asset_id, file_path)
        
        # Get S3 file information, from the key of the record's path (relative_path_in's inverse, as above)
        s3_key = object_key_for_path(stored_location({**asset_details, 'assetId': asset_id}, bucket_details),
                                     file_path)
        if not s3_key:
            logger.warning(f"File path {file_path} names no single file of asset {database_id}/{asset_id}")
            return True  # Skip, not an error
        
        s3_file_info = None
        is_archived = False
        if bucket_details.get('bucketName'):
            s3_file_info, s3_is_archived = get_s3_file_info(bucket_details['bucketName'], s3_key)
            if s3_is_archived:
                is_archived = True
        
        # Convert to NGSI-LD format
        ngsi_ld_entity = convert_file_to_ngsi_ld(
            database_id,
            asset_id,
            file_path,
            asset_details,
            bucket_details,
            file_metadata,
            file_attributes,
            s3_file_info,
            is_archived
        )
        
        # Send to Garnet ingestion queue
        success = send_to_garnet_ingestion_queue(ngsi_ld_entity)
        if success:
            logger.info(f"Successfully sent file to Garnet after metadata change: {database_id}/{asset_id}{file_path}")
        else:
            logger.error(f"Failed to send file to Garnet after metadata change: {database_id}/{asset_id}{file_path}")
        _record_sync(SYNC_OBJECT_TYPE_ASSET_FILE,
                     _sync_action_for_stream_event(event_name), success,
                     database_id, asset_id=asset_id, file_path=file_path,
                     s3_version_id=(s3_file_info or {}).get("versionId"),
                     entity_id=ngsi_ld_entity["id"])
        return success
        
    except Exception as e:
        logger.exception(f"Error handling file metadata stream: {e}")
        return False

#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> Dict[str, Any]:
    """
    Lambda handler for Garnet Framework file indexing.
    Uses same pattern as OpenSearch fileIndexer.py lambda_handler().
    
    Handles both DynamoDB metadata streams AND S3 bucket sync events. A configured bucket's and a run-time
    registered bucket's file indexer messages have the same envelope (bucket sync writes a run-time bucket's
    event into the configured path's SNS notification). A body this function cannot read is logged once with
    its shape and counted (`UnreadableMessages`), never dropped silently.
    """
    unreadable = UnreadableMessages(UNREADABLE_CONSUMER, logger)
    try:
        logger.info(f"Processing file indexing event: {event_log_summary(event)}")
        
        successful_records = 0
        failed_records = 0
        # Identifiers of records the event-source mapping must redrive. Counting alone left a
        # failed record deleted from the queue and its document never indexed.
        batch_failures = []
        
        # Extract bucket info from top-level event (if present from sqsBucketSync)
        asset_bucket_name = event.get('ASSET_BUCKET_NAME')
        asset_bucket_prefix = event.get('ASSET_BUCKET_PREFIX', '/')
        
        # Handle different event sources (same pattern as OpenSearch indexers)
        if 'Records' in event:
            for record in event['Records']:
                event_source = record.get('eventSource', '')
                
                if event_source == 'aws:sqs':
                    # SQS message (may contain SNS message with S3 event or DynamoDB stream)
                    try:
                        # Parse SQS message body
                        body = record.get('body', '')
                        if isinstance(body, str):
                            body = json.loads(body)
                        
                        # Check if this is an SNS message
                        if isinstance(body, dict) and body.get('Type') == 'Notification' and body.get('Message'):
                            # Parse SNS message
                            sns_message = body.get('Message')
                            if isinstance(sns_message, str):
                                sns_message = json.loads(sns_message)
                            
                            if not isinstance(sns_message, dict):
                                unreadable.note("SNS Message", sns_message)
                                failed_records += 1
                                batch_failures.append({'itemIdentifier': batch_item_identifier(record)})

                            # Check if SNS message is a direct DynamoDB stream record
                            elif sns_message.get('eventSource') == 'aws:dynamodb' or \
                               sns_message.get('eventName') in ['INSERT', 'MODIFY', 'REMOVE']:
                                # Direct DynamoDB stream record from SNS queuing Lambda
                                success = handle_file_metadata_stream(sns_message)
                                if success:
                                    successful_records += 1
                                else:
                                    failed_records += 1
                                    batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                            
                            # Check if SNS message contains Records array (nested from sqsBucketSync)
                            elif 'Records' in sns_message:
                                for inner_record in sns_message['Records']:
                                    inner_event_source = inner_record.get('eventSource', '') if isinstance(inner_record, dict) else ''
                                    
                                    if inner_event_source == 'aws:s3':
                                        # S3 record in SNS message
                                        if asset_bucket_name:
                                            inner_record['ASSET_BUCKET_NAME'] = asset_bucket_name
                                            inner_record['ASSET_BUCKET_PREFIX'] = asset_bucket_prefix
                                        carry_bucket_id_stamp(inner_record, sns_message, event)
                                        success = handle_s3_notification(inner_record)
                                        if success:
                                            successful_records += 1
                                        else:
                                            failed_records += 1
                                            batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                                    
                                    elif inner_event_source == 'aws:sqs':
                                        # Nested SQS record (from sqsBucketSync)
                                        try:
                                            inner_body = inner_record.get('body', '')
                                            if isinstance(inner_body, str):
                                                inner_body = json.loads(inner_body)
                                            
                                            if isinstance(inner_body, dict) and inner_body.get('Type') == 'Notification' \
                                                    and inner_body.get('Message'):
                                                inner_sns_message = inner_body.get('Message')
                                                if isinstance(inner_sns_message, str):
                                                    inner_sns_message = json.loads(inner_sns_message)
                                                
                                                if isinstance(inner_sns_message, dict) and \
                                                        isinstance(inner_sns_message.get('Records'), list):
                                                    for s3_record in inner_sns_message['Records']:
                                                        if isinstance(s3_record, dict) and s3_record.get('eventSource') == 'aws:s3':
                                                            nested_bucket_name = inner_sns_message.get('ASSET_BUCKET_NAME', asset_bucket_name)
                                                            nested_bucket_prefix = inner_sns_message.get('ASSET_BUCKET_PREFIX', asset_bucket_prefix)
                                                            
                                                            if nested_bucket_name:
                                                                s3_record['ASSET_BUCKET_NAME'] = nested_bucket_name
                                                                s3_record['ASSET_BUCKET_PREFIX'] = nested_bucket_prefix
                                                            carry_bucket_id_stamp(s3_record, inner_sns_message, sns_message, event)
                                                            
                                                            success = handle_s3_notification(s3_record)
                                                            if success:
                                                                successful_records += 1
                                                            else:
                                                                failed_records += 1
                                                                batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                                                        else:
                                                            unreadable.note("record of the S3 event in the file indexer message",
                                                                            s3_record)
                                                else:
                                                    unreadable.note("S3 event in the file indexer message", inner_sns_message)
                                            else:
                                                unreadable.note("SQS body in the file indexer message", inner_body)
                                        except json.JSONDecodeError:
                                            unreadable.note("SQS body in the file indexer message", inner_record.get('body'))
                                            failed_records += 1
                                            batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                                    
                                    else:
                                        unreadable.note("record of the file indexer message", inner_record)
                                        failed_records += 1
                                        batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                            
                            else:
                                unreadable.note("SNS Message", sns_message)
                                failed_records += 1
                                batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                        else:
                            unreadable.note("SQS body", body)
                            failed_records += 1
                            batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                    except json.JSONDecodeError:
                        unreadable.note("SQS body", record.get('body'))
                        failed_records += 1
                        batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
                        
                else:
                    logger.warning(f"Unknown event source: {event_source}")
                    failed_records += 1
                    batch_failures.append({'itemIdentifier': batch_item_identifier(record)})
        
        unreadable_records = unreadable.report()
        logger.info(f"Garnet file indexing completed: {successful_records} successful, {failed_records} failed, "
                    f"{unreadable_records} unreadable")
        
        return with_batch_item_failures({
            'statusCode': 200,
            'body': {
                'message': 'Garnet file indexing completed',
                'successful_records': successful_records,
                'failed_records': failed_records,
                'unreadable_records': unreadable_records,
            }
        }, event, batch_failures)
        
    except Exception as e:
        logger.exception(f"Error in Garnet file indexer lambda handler: {e}")
        unreadable.report()
        return with_batch_item_failures({
            'statusCode': 500,
            'body': {
                'message': 'Error processing Garnet file indexing',
                'error': str(e)
            }
        }, event, all_batch_item_failures(event))
