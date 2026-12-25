# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import uuid
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from common.timestamps import utc_now
from typing import Dict, List, Optional, Any, Tuple
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config
from botocore.exceptions import ClientError
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.apiRoutes import (
    API_CREATE_ASSET_VERSION, API_REVERT_ASSET_VERSION,
    API_GET_ASSET_VERSIONS, API_GET_ASSET_VERSION, API_ASSET_VERSION_BY_ID,
    API_ASSET_VERSION_ARCHIVE, API_ASSET_VERSION_UNARCHIVE, API_ASSET_METADATA, API_FILE_METADATA,
)
from common.validators import validate, parse_show_archived, SHOW_ARCHIVED_INVALID_MESSAGE
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from common.eventLogSummary import event_log_summary
from customLogging.auditLogging import audited_handler, log_action
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.bucketRegistrations import require_connected
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, validation_error_message
from models.common import VAMSAuthorizationDeniedResponse, VAMSAssetNotFoundResponse
from common.dynamodb import to_update_expr, query_all_items, get_asset_record, asset_authorization_object
from common.assetProvenance import (
    ASSET_VERSION_STAMPED_FIELDS, close_failed_asset_version_revert, mark_asset_version_revert_started, stamp_asset_version_provenance,
)
from common.assetLocations import (
    NestedLocations, contains, normalize_base_prefix, normalize_location, object_key_for_path, relative_path_in,
    viewer_data_scope,
)
from common.fileAttribution import nested_locations_of_asset
from common.s3MetadataKeys import (
    CHANGE_PROVENANCE_METADATA_KEYS, VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY,
    VAMS_CHANGE_SOURCE_FILE_REVERT, VAMS_CHANGE_SOURCE_METADATA_KEY, VAMS_CHANGE_USER_ID_METADATA_KEY,
    replace_metadata_copy_args, UserMetadataTooLargeError,
)
from common.s3 import is_object_version_archived, list_all_object_versions, region_routing_s3_client, region_routing_s3_resource, bucket_region_fields
from models.assetsV3 import (
    AssetFileVersionItemModel, CreateAssetVersionRequestModel, RevertAssetVersionRequestModel,
    GetAssetVersionRequestModel, GetAssetVersionsRequestModel, AssetVersionFileModel,
    AssetVersionResponseModel, AssetVersionsListResponseModel, AssetVersionOperationResponseModel,
    AssetVersionListItemModel, AssetVersionMetadataItemModel, UpdateAssetVersionRequestModel
)
from common.constants import SYSTEM_USER_ID

# Concurrency for parallel per-file S3 work (e.g. version revert copies). Bounds
# Lambda thread/memory use; the client connection pool below is sized to match so
# threads don't block waiting for a connection.
MAX_PARALLEL_S3_WORKERS = 16

# Attempts allowed when reserving the next asset version ID. Overlapping callers derive the same ID
# from the asset's currentVersionId and all but one lose the conditional write, so the bound only has
# to cover a burst of concurrent writers on a single asset.
MAX_VERSION_ID_RESERVE_ATTEMPTS = 10

# Files a refused revert names in its message; the rest are counted, so the message stays short for a
# version of thousands of files.
MAX_REVERT_SKIPPED_FILES_NAMED = 10

# Pages of the per-asset file-version GSI a version listing will walk to tally every version's file
# count in one read. That GSI spans every version's files, so on an asset carrying many files per
# version it holds far more rows than the listed page needs; past this bound the tally is abandoned
# and each listed version is counted on its own instead.
FILE_COUNT_TALLY_MAX_PAGES = 5

retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    },
    # Match the pool to the worker count so parallel S3 calls don't queue on a
    # too-small connection pool (botocore default is 10).
    max_pool_connections=MAX_PARALLEL_S3_WORKERS
)

# Configure AWS clients
region = os.environ.get('AWS_REGION', 'us-east-1')
dynamodb = boto3.resource('dynamodb', config=retry_config)
dynamodb_client = boto3.client('dynamodb', config=retry_config)
s3_client = region_routing_s3_client()
s3_resource = region_routing_s3_resource()
lambda_client = boto3.client('lambda', config=retry_config)
logger = safeLogger(service_name="AssetVersions")

# Global variables for claims and roles
claims_and_roles = {}

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name, get_bucket_name
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_database = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_file_versions_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSIONS_STORAGE_TABLE)
    try:
        asset_versions_table_name = get_table_name(ResourceKeys.ASSET_VERSIONS_STORAGE_TABLE)
    except Exception:
        asset_versions_table_name = None
    try:
        asset_aux_bucket_name = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)
    except Exception:
        asset_aux_bucket_name = ""
    send_email_function_name = os.environ.get("SEND_EMAIL_FUNCTION_NAME", "")
    try:
        asset_file_metadata_versions_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_VERSIONS_STORAGE_TABLE)
    except Exception:
        asset_file_metadata_versions_table_name = None
    try:
        asset_file_metadata_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    except Exception:
        asset_file_metadata_table_name = None
    try:
        file_attribute_table_name = get_table_name(ResourceKeys.FILE_ATTRIBUTE_STORAGE_TABLE)
    except Exception:
        file_attribute_table_name = None
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# Initialize DynamoDB tables
buckets_table = dynamodb.Table(s3_asset_buckets_table)
asset_table = dynamodb.Table(asset_database)
asset_file_versions_table = dynamodb.Table(asset_file_versions_table_name)
asset_versions_table = dynamodb.Table(asset_versions_table_name)
asset_file_metadata_versions_table = dynamodb.Table(asset_file_metadata_versions_table_name) if asset_file_metadata_versions_table_name else None
asset_file_metadata_table = dynamodb.Table(asset_file_metadata_table_name) if asset_file_metadata_table_name else None
file_attribute_table = dynamodb.Table(file_attribute_table_name) if file_attribute_table_name else None

#######################
# Utility Functions
#######################

# Resolver error text (#1134). Fixed strings: an error reaches the caller through str(e) in the
# download, stream and zip download handlers, so it never echoes the requested asset version id,
# alias or file key; the specifics go to the log.
MSG_ASSET_VERSION_NOT_FOUND = "Asset version not found for asset"
MSG_ASSET_VERSION_NO_FILES = "No files found in the requested asset version"
MSG_ASSET_VERSION_FILE_NOT_FOUND = "File not found in the requested asset version"
MSG_ASSET_VERSION_FILE_NO_VERSION = "No version ID recorded for the file in the requested asset version"
MSG_ASSET_VERSIONS_NONE = "No asset versions found for asset"
MSG_ASSET_VERSION_ALIAS_NOT_FOUND = "No asset version found with the requested alias"
MSG_ASSET_VERSION_ALIAS_AMBIGUOUS = "Ambiguous alias: multiple versions share this alias"


def validate_asset_version_exists(databaseId: str, assetId: str, assetVersionId: str) -> bool:
    """Validate that an asset version exists by checking the asset versions table.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID

    Returns:
        True if version exists

    Raises:
        VAMSGeneralErrorResponse: If version not found or error occurs
    """
    try:
        response = asset_versions_table.get_item(
            Key={
                'databaseId:assetId': f"{databaseId}:{assetId}",
                'assetVersionId': assetVersionId
            }
        )
        if not response.get('Item'):
            # The requested id stays in the log only: error text never echoes caller input (#1134).
            logger.warning(f"Asset version {assetVersionId!r} not found for {databaseId}:{assetId}")
            raise VAMSGeneralErrorResponse(MSG_ASSET_VERSION_NOT_FOUND)
        return True
    except VAMSGeneralErrorResponse:
        raise
    except Exception as e:
        logger.exception(f"Error validating asset version: {e}")
        raise VAMSGeneralErrorResponse("Error validating asset version")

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

def get_asset_with_permissions(databaseId: str, assetId: str, operation: str, claims_and_roles: Dict,
                               include_archived: bool = False) -> Dict:
    """Get asset and verify permissions for the specified operation
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        operation: The operation to check permissions for (GET, POST, PUT, DELETE)
        claims_and_roles: The claims and roles from the request
        include_archived: Also resolve an archived asset's record (read routes asked with
            showArchived); write routes leave it False, so an archived asset stays not found
        
    Returns:
        The asset if found and user has permissions, otherwise raises an exception
        
    Raises:
        VAMSAuthorizationDeniedResponse: If the user doesn't have permissions
        VAMSAssetNotFoundResponse: If the user has permissions and the asset is not found
    """
    try:
        # Get the asset from DynamoDB
        asset = get_asset_record(asset_table, databaseId, assetId, include_archived=include_archived)

        # Fail closed: with no authenticated identity no authorization can be
        # evaluated, so deny rather than return the asset.
        if len(claims_and_roles["tokens"]) == 0:
            raise VAMSAuthorizationDeniedResponse()

        # Authorize before existence, so a refused caller gets the same answer for a missing asset
        # as for an existing one. A found record is checked as an annotated copy, so the returned
        # record, which callers write back, carries no object type; for a missing one the request's
        # identifiers stand in (on a showArchived read, with the archived database id, so a caller
        # refused that database's archived records cannot tell an archived asset from a missing one).
        authorization_object = asset_authorization_object(asset, databaseId, assetId,
                                                          include_archived=include_archived)
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if not casbin_enforcer.enforce(authorization_object, operation):
            raise VAMSAuthorizationDeniedResponse()

        if not asset:
            raise VAMSAssetNotFoundResponse("Asset not found in database")

        return asset
    except Exception as e:
        if isinstance(e, VAMSGeneralErrorResponse):
            raise e
        logger.exception(f"Error getting asset with permissions: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving asset.")

def get_asset_s3_location(asset: Dict) -> Tuple[str, str]:
    """Extract bucket and key from asset location
    
    Args:
        asset: The asset dictionary
        
    Returns:
        Tuple of (bucket, key)
        
    Raises:
        VAMSGeneralErrorResponse: If asset location is missing
    """
    asset_location = asset.get('assetLocation', {})
    
    if not asset_location:
        raise VAMSGeneralErrorResponse("Asset location not found")
    
    
    bucket_details = get_default_bucket_details(asset['bucketId'])
    bucket = bucket_details['bucketName']
    
    # Get key from asset location
    key = asset_location.get('Key')
    
    if not key:
        raise VAMSGeneralErrorResponse("Asset key not found in asset location")
    
    return bucket, key

def is_file_archived(bucket: str, key: str, version_id: str = None) -> bool:
    """Determine if file is archived based on S3 delete markers.

    Delegates to the shared head_object-based helper, which is O(1) per check
    regardless of how many versions the key has.
    """
    return is_object_version_archived(bucket, key, version_id, client=s3_client)

def does_file_version_exist(bucket: str, key: str, version_id: str) -> bool:
    """Check if a specific file version still exists (wasn't permanently deleted)
    
    Args:
        bucket: The S3 bucket name
        key: The S3 object key
        version_id: The specific version ID to check
        
    Returns:
        True if the file version exists, False if it was permanently deleted
    """
    try:
        # Try to get the object with the specific version ID
        s3_client.head_object(Bucket=bucket, Key=key, VersionId=version_id)
        return True  # Version exists (could be a regular file or delete marker)
    except ClientError as e:
        if e.response['Error']['Code'] == 'NoSuchKey':
            # Version was permanently deleted
            return False
        elif e.response['Error']['Code'] == 'MethodNotAllowed':
            # This is a delete marker, but it still exists as a version
            return True
        else:
            # Other errors, assume it doesn't exist
            logger.warning(f"Error checking if file version exists for {key} version {version_id}: {e}")
            return False
    except Exception as e:
        logger.warning(f"Error checking if file version exists for {key} version {version_id}: {e}")
        return False
    
def aux_bucket_asset_file_base(database_id: str, asset_file_key: str) -> str:
    """Auxiliary-bucket base prefix holding the derived data for one asset file.

    Auxiliary objects live under the database-scoped per-file layout
    ``{databaseId}/{assetFileKey}/``, written by
    ``common.workflows.executionRecords.aux_preview_file_prefix``.

    Args:
        database_id: The database ID owning the asset
        asset_file_key: Full asset-bucket key of the file, or a folder key

    Returns:
        The auxiliary-bucket prefix, with a trailing slash
    """
    key = (asset_file_key or "").lstrip('/')
    base = (database_id or '').strip('/')
    if not key:
        return f"{base}/"
    # The prefix is the key as stored: trailing slashes are kept
    return f"{base}/{key}" if key.endswith('/') else f"{base}/{key}/"

def delete_assetAuxiliary_files(prefix, keep=None):
    """Permanently delete the auxiliary files under a prefix, with every version and delete marker

    The auxiliary bucket is versioned, so a delete that names no VersionId would only hide the data.
    Failures are logged, not raised.

    Args:
        prefix: Auxiliary-bucket prefix (see aux_bucket_asset_file_base); a trailing '/' is added
        keep: Optional predicate (``common.assetLocations.aux_owner_filter``); only the keys it accepts go
    """

    if not prefix:
        return

    # Add the folder delimiter to the end of the key if not already
    if not prefix.endswith('/'):
        prefix = prefix + '/'

    logger.info(f"Deleting Temporary Auxiliary Assets Files Under Folder Prefix: {asset_aux_bucket_name}:{prefix}")

    try:
        # Batch-delete every object version and delete marker under the prefix, page by page
        deleted_count = 0
        paginator = s3_client.get_paginator('list_object_versions')
        for page in paginator.paginate(Bucket=asset_aux_bucket_name, Prefix=prefix):
            entries = [{'Key': entry['Key'], 'VersionId': entry['VersionId']}
                       for entry in page.get('Versions', []) + page.get('DeleteMarkers', [])
                       if keep is None or keep(entry['Key'])]
            for i in range(0, len(entries), 1000):  # DeleteObjects takes at most 1000 entries
                batch = entries[i:i + 1000]
                response = s3_client.delete_objects(
                    Bucket=asset_aux_bucket_name,
                    Delete={'Objects': batch, 'Quiet': True}
                )
                errors = response.get('Errors', [])
                for error in errors:
                    logger.warning(f"Error deleting auxiliary file version {error.get('Key')} ({error.get('VersionId')}): {error.get('Code')}")
                deleted_count += len(batch) - len(errors)
        logger.info(f"Deleted {deleted_count} auxiliary file version(s) and delete marker(s) under {prefix}")

    except Exception as e:
        logger.exception(f"Error deleting auxiliary files (they may not exist in the first place): {e}")

    return

def nested_locations_for(asset: Dict, bucket: str, prefix: str, destructive: bool = False) -> NestedLocations:
    """The stored locations of other assets nested in this asset's location: their files are theirs, so a
    version of this asset neither records nor reverts them."""
    return nested_locations_of_asset(asset_table, buckets_table, asset, bucket, prefix, destructive=destructive,
                                     asset_table_name=asset_database)


def list_s3_files_with_versions(bucket: str, prefix: str, include_archived: bool = False,
                                nested: Optional[NestedLocations] = None) -> List[Dict]:
    """List all files in an S3 bucket prefix with their version information

    Uses a single paginated list_object_versions walk (no per-file head_object
    calls). Live current files are always returned with isArchived=False. When
    include_archived is True, archived keys (whose latest entry is a delete
    marker) are additionally returned with isArchived=True and the versionId of
    their most recent content version — this does extra in-memory grouping and
    therefore has a longer runtime than the live-only path.

    Args:
        bucket: The S3 bucket name
        prefix: The S3 key prefix
        include_archived: Whether to also include archived (soft-deleted) files
        nested: The locations of other assets nested in ``prefix``; their files are left out

    Returns:
        List of file dictionaries with version information
    """
    result = []

    try:
        # The listing prefix is the location key without a stored leading '/', the keys uploads write and the
        # file routes act on (#2240); a single-file location also matches keys that only share its
        # characters, so each listed key is kept only when the location holds it
        location = normalize_location(prefix)

        # Use a single paginated list_object_versions walk rather than a
        # head_object per file. list_object_versions returns VersionId + IsLatest
        # inline, so each key's current state is derived without any per-file
        # calls — turning ~2 calls per file into ~one paginated listing.
        versions_data = list_all_object_versions(bucket, location, client=s3_client)
        all_versions = versions_data.get('Versions', [])
        delete_markers = versions_data.get('DeleteMarkers', [])

        # The current state of a key is its IsLatest entry. A live current version
        # appears in Versions; an archived (soft-deleted) key has an IsLatest
        # delete marker.
        for version in all_versions:
            if not version.get('IsLatest'):
                continue

            key = version['Key']
            # Skip folder markers (keys ending with '/')
            if key.endswith('/') or not contains(location, key) or (nested and not nested.keep(key)):
                continue

            # Stored form (stored_version_entry_key): 'x' for '{location}x', '//x' for '{location}/x', so
            # the two are two entries (#1977)
            relative_key = stored_version_entry_key(relative_path_in(location, key))
            result.append({
                'relativeKey': relative_key,
                'key': key,
                'versionId': version.get('VersionId', 'null'),
                'size': version.get('Size', 0),
                'lastModified': version['LastModified'].isoformat(),
                'etag': version.get('ETag', '').strip('"'),
                'isArchived': False
            })

        # When requested, also include archived (soft-deleted) keys — those whose
        # IsLatest entry is a delete marker. This branch does extra in-memory work
        # (and so a longer runtime) to resolve each archived key's most recent
        # content version from the same listing — still no per-file S3 calls.
        if include_archived:
            # Group all non-current content versions by key so the newest one
            # behind each delete marker can be surfaced.
            content_versions_by_key = {}
            for version in all_versions:
                if version.get('IsLatest') or version['Key'].endswith('/'):
                    continue
                content_versions_by_key.setdefault(version['Key'], []).append(version)

            for marker in delete_markers:
                if not marker.get('IsLatest'):
                    continue

                key = marker['Key']
                # Skip folder markers (keys ending with '/')
                if key.endswith('/') or not contains(location, key) or (nested and not nested.keep(key)):
                    continue

                relative_key = stored_version_entry_key(relative_path_in(location, key))
                # Most recent content version behind the delete marker (if any).
                candidates = content_versions_by_key.get(key, [])
                latest_content = max(candidates, key=lambda v: v['LastModified'], default=None)

                result.append({
                    'relativeKey': relative_key,
                    'key': key,
                    'versionId': latest_content.get('VersionId', 'null') if latest_content else 'null',
                    'size': latest_content.get('Size', 0) if latest_content else 0,
                    'lastModified': (latest_content['LastModified'] if latest_content
                                     else marker['LastModified']).isoformat(),
                    'etag': latest_content.get('ETag', '').strip('"') if latest_content else '',
                    'isArchived': True
                })

    except Exception as e:
        logger.exception(f"Error listing S3 files: {e}")
        raise VAMSGeneralErrorResponse(f"Error listing files.")

    return result

def validate_s3_files_exist(bucket: str, prefix: str, files: List[AssetFileVersionItemModel]) -> List[str]:
    """Validate that all specified files exist in S3 and are not archived
    
    Args:
        bucket: The S3 bucket name
        prefix: The S3 key prefix
        files: List of files with version IDs
        
    Returns:
        List of files that don't exist or are archived
    """
    invalid_files = []
    
    for file in files:
        full_key = object_key_for_path(prefix, file.relativeKey)
        
        try:
            # Check if file exists with specified version
            response = s3_client.head_object(
                Bucket=bucket,
                Key=full_key,
                VersionId=file.versionId
            )
            
            # Check if file is archived
            if is_file_archived(bucket, full_key, file.versionId) and not file.isArchived:
                invalid_files.append(file.relativeKey)
                
        except Exception as e:
            logger.warning(f"Error validating file {full_key}: {e}")
            invalid_files.append(file.relativeKey)
    
    return invalid_files

def copy_s3_object_version(source_bucket: str, source_key: str, source_version_id: str, 
                          dest_bucket: str, dest_key: str, change_user_id: Optional[str] = None) -> Optional[str]:
    """Copy a specific version of an S3 object
    
    The new version keeps the source version's metadata and is stamped as a file revert
    (fileRevert, the acting user and the source version), so its history does not show the
    change source of the version it was copied from.

    Args:
        source_bucket: Source bucket name
        source_key: Source object key
        source_version_id: Source object version ID
        dest_bucket: Destination bucket name
        dest_key: Destination object key
        change_user_id: Acting user id; None records SYSTEM_USER_ID
        
    Returns:
        New version ID if successful, None otherwise
    """
    try:
        source_head = s3_client.head_object(Bucket=source_bucket, Key=source_key, VersionId=source_version_id)
        # Every provenance key is restated, so none of the source version's values carry forward
        metadata = dict(source_head.get('Metadata') or {})
        metadata.update({key: "" for key in CHANGE_PROVENANCE_METADATA_KEYS})
        metadata.update({
            VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_FILE_REVERT,
            VAMS_CHANGE_USER_ID_METADATA_KEY: change_user_id or SYSTEM_USER_ID,
            VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY: source_version_id,
        })

        # Copy the object with the specified version using managed transfer for large files
        s3_resource.meta.client.copy(
            CopySource={
                'Bucket': source_bucket,
                'Key': source_key,
                'VersionId': source_version_id
            },
            Bucket=dest_bucket,
            Key=dest_key,
            ExtraArgs={
                **replace_metadata_copy_args(source_head, metadata),
                # Grant the bucket owner full control so a version written into a
                # cross-account asset bucket is owned/readable by that account.
                'ACL': 'bucket-owner-full-control'
            }
        )
        
        # Get the new version ID by checking the object after copy
        response = s3_client.head_object(Bucket=dest_bucket, Key=dest_key)
        return response.get('VersionId')
        
    except UserMetadataTooLargeError as e:
        logger.warning(f"Error copying S3 object version: {e}")
        return None
    except Exception as e:
        logger.exception(f"Error copying S3 object version: {e}")
        return None


def save_asset_file_versions(databaseId: str, assetId: str, assetVersionId: str, files: List[Dict]) -> bool:
    """Save file version mappings to DynamoDB

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID
        files: List of file dictionaries with version information

    Returns:
        True if successful, False otherwise
    """
    try:
        # Create partition key in the format {databaseId}:{assetId}:{assetVersionId}
        partition_key = f"{databaseId}:{assetId}:{assetVersionId}"
        created_at = utc_now().isoformat()

        # Create individual records for each file. Two entries of one file (an older version can hold
        # '/a.txt' and 'a.txt', which a revert copies) are one row: the batch keeps the last one,
        # where DynamoDB would refuse the whole batch.
        with asset_file_versions_table.batch_writer(
                overwrite_by_pkeys=['databaseId:assetId:assetVersionId', 'fileKey']) as batch:
            for file in files:
                # The sort key is the file's path in its stored form (stored_version_entry_key): 'x' for
                # '/x' or 'x', '//x' for '//x', however the caller wrote it (#1795).
                raw_key = file.get('relativeKey')
                if names_no_file(raw_key):
                    # Only an entry an earlier release stored for the asset root can get here (a revert
                    # copies it); it names no file.
                    logger.warning(f"Skipping a version entry that names no file in {partition_key}")
                    continue
                file_key = stored_version_entry_key(raw_key)

                # Create item for DynamoDB
                item = {
                    'databaseId:assetId:assetVersionId': partition_key,
                    'fileKey': file_key,
                    'databaseId:assetId': f"{databaseId}:{assetId}",
                    'versionId': file.get('versionId'),
                    'size': file.get('size'),
                    'lastModified': file.get('lastModified'),
                    'etag': file.get('etag'),
                    'createdAt': created_at
                }

                # Save to DynamoDB
                batch.put_item(Item=item)

        return True

    except Exception as e:
        logger.exception(f"Error saving asset file versions: {e}")
        return False


def version_entry_key(file_key) -> str:
    """The key a version entry is compared and deduplicated by: its path with exactly one leading '/'
    removed, which is the key's part after the asset's location ('x' for '{location}x', '/x' for the key
    with an empty segment right after the location, '{location}/x').

    A leading '/' marks a path in the asset, so 'x' and the legacy '/x' name one file and '//x' names
    another. Stripping every leading '/' would make '//x' and '/x' one entry.
    """
    file_key = str(file_key or '')
    return file_key[1:] if file_key.startswith('/') else file_key


def stored_version_entry_key(file_key) -> str:
    """The form a version entry is stored and handed out in: 'x' for '{location}x' and '//x' for
    '{location}/x' (never '/x', which legacy rows store for '{location}x'). Every reader resolves it
    with exactly one leading '/' dropped, as it resolves the path the caller wrote."""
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
    left out, so the version detail lists the file once and a revert copies it once. '//a.txt' is
    another file ('{location}/a.txt') and stays its own entry.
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


def get_asset_file_versions(databaseId: str, assetId: str, assetVersionId: str,
                            raise_errors: bool = False) -> Optional[Dict]:
    """Get file versions for a specific asset version

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID
        raise_errors: Re-raise a failed read instead of answering None, for a caller that must
            tell a read failure from a snapshot with no files

    Returns:
        Dictionary with file versions or None if not found (or, without raise_errors, unreadable)
    """
    try:
        # Query using the table PK (databaseId:assetId:assetVersionId is now the table PK)
        version_composite_key = f"{databaseId}:{assetId}:{assetVersionId}"

        # Page to exhaustion: a version snapshot can hold more files than fit in one
        # 1 MB query page, and a partial file list would misreport the version.
        items = query_all_items(
            asset_file_versions_table,
            KeyConditionExpression=Key('databaseId:assetId:assetVersionId').eq(version_composite_key)
        )

        # If no items found, return None
        if not items:
            return None

        # Reconstruct the file versions structure. The key is handed out in the form new entries are
        # stored in (stored_version_entry_key), once per file, so an entry a file list stored with the
        # slash before #1795 reads the same way: in the version detail, a revert and every lookup.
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
        
        # Return in the original format for backward compatibility
        logger.info(f"Returning asset file versions: {files}")
        return {
            'assetId': assetId,
            'assetVersionId': assetVersionId,
            'files': files,
            'createdAt': items[0].get('createdAt') if items else utc_now().isoformat()
        }
        
    except Exception as e:
        logger.exception(f"Error getting asset file versions: {e}")
        if raise_errors:
            raise
        return None

def resolve_file_version_from_asset_version(databaseId: str, assetId: str, assetVersionId: str, fileKey: str) -> str:
    """Resolve the S3 versionId for a specific file within an asset version's snapshot.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID (e.g., "1", "2")
        fileKey: The file's relative key (e.g., "/model.glb" or "subfolder/model.glb")

    Returns:
        The S3 versionId string for the matching file

    Raises:
        VAMSGeneralErrorResponse: If asset version not found or file not in version snapshot
    """
    # Validate the asset version exists
    validate_asset_version_exists(databaseId, assetId, assetVersionId)

    # Get the file versions for this asset version
    file_versions = get_asset_file_versions(databaseId, assetId, assetVersionId)
    if not file_versions or not file_versions.get('files'):
        logger.warning(f"No files recorded in asset version {assetVersionId!r} of {databaseId}:{assetId}")
        raise VAMSGeneralErrorResponse(MSG_ASSET_VERSION_NO_FILES)

    # Build a lookup map by version_entry_key: exactly one leading '/' removed, so '//x' and 'x' stay
    # two files
    file_map = {version_entry_key(f['relativeKey']): f for f in file_versions['files']}

    # The requested file by the same rule
    normalized_key = version_entry_key(fileKey)

    # Look up the file
    file_entry = file_map.get(normalized_key)

    if not file_entry:
        logger.warning(f"File not in asset version {assetVersionId!r} of {databaseId}:{assetId}")
        raise VAMSGeneralErrorResponse(MSG_ASSET_VERSION_FILE_NOT_FOUND)

    version_id = file_entry.get('versionId')
    if not version_id:
        logger.warning(f"No S3 version recorded for a file in asset version {assetVersionId!r} of "
                       f"{databaseId}:{assetId}")
        raise VAMSGeneralErrorResponse(MSG_ASSET_VERSION_FILE_NO_VERSION)

    return version_id


def resolve_asset_version_id_from_alias(databaseId: str, assetId: str, alias: str) -> str:
    """Resolve an assetVersionId from a version alias.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        alias: The version alias to look up (exact match)

    Returns:
        The matching assetVersionId

    Raises:
        VAMSGeneralErrorResponse: If no match found or multiple matches (ambiguous)
    """
    all_versions = get_all_asset_versions(databaseId, assetId)
    if not all_versions:
        raise VAMSGeneralErrorResponse(MSG_ASSET_VERSIONS_NONE)

    # Filter for versions matching the alias (exact match)
    matches = [v for v in all_versions if v.get('versionAlias') == alias]

    if len(matches) == 0:
        logger.warning(f"No asset version of {databaseId}:{assetId} has alias {alias!r}")
        raise VAMSGeneralErrorResponse(MSG_ASSET_VERSION_ALIAS_NOT_FOUND)
    elif len(matches) > 1:
        logger.warning(f"Alias {alias!r} matches {len(matches)} versions of {databaseId}:{assetId}")
        raise VAMSGeneralErrorResponse(MSG_ASSET_VERSION_ALIAS_AMBIGUOUS)

    return matches[0]['assetVersionId']


def count_version_files(file_keys) -> int:
    """The number of files a version's rows name: one per version_entry_key, a row that names no file
    ('/') left out. The version detail lists the same set (collapse_version_entries)."""
    return len({version_entry_key(file_key) for file_key in file_keys if not names_no_file(file_key)})


def get_asset_version_file_count(databaseId: str, assetId: str, assetVersionId: str) -> int:
    """Get count of available files for a specific asset version

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID

    Returns:
        The number of files the version's detail lists (get_asset_version_details): one per path
        without its leading slash, a row that names no file left out (count_version_files), and
        every other row counted, including ones marked isPermanentlyDeleted. No such filter is
        applied, so an assertion against it must compare with the unfiltered file list.
    """
    try:
        # Query using the table PK (databaseId:assetId:assetVersionId is now the table PK)
        version_composite_key = f"{databaseId}:{assetId}:{assetVersionId}"
        version_key_condition = Key('databaseId:assetId:assetVersionId').eq(version_composite_key)

        # A row stored with a leading slash exists only in a version a file list created before
        # #1795, where it can name a file another row names too, or name no file ('/'). Such a
        # version is counted from its keys; any other is counted without reading them. The probe is
        # a key condition on the sort key, so it reads only those rows.
        slashed_query = {
            'KeyConditionExpression': version_key_condition & Key('fileKey').begins_with('/'),
            'ProjectionExpression': '#fileKey',
            'ExpressionAttributeNames': {'#fileKey': 'fileKey'},
            'Limit': 1
        }
        if asset_file_versions_table.query(**slashed_query).get('Items'):
            file_keys = [item.get('fileKey') for item in query_all_items(
                asset_file_versions_table, KeyConditionExpression=version_key_condition,
                ProjectionExpression='#fileKey', ExpressionAttributeNames={'#fileKey': 'fileKey'})]
            return count_version_files(file_keys)

        # A COUNT query is bounded by the same 1 MB scan limit as any other query, so page to
        # exhaustion or a version holding many files reports a short count.
        query_kwargs = {
            'KeyConditionExpression': version_key_condition,
            'Select': 'COUNT'
        }
        count = 0
        while True:
            response = asset_file_versions_table.query(**query_kwargs)
            count += response.get('Count', 0)

            if 'LastEvaluatedKey' not in response:
                return count
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']

    except Exception as e:
        logger.exception(f"Error getting asset version file count: {e}")
        return 0

def tally_asset_version_file_counts(databaseId: str, assetId: str) -> Optional[Dict[str, int]]:
    """Count every version's files from one walk of the asset's file-version GSI

    Args:
        databaseId: The database ID
        assetId: The asset ID

    Returns:
        Mapping of assetVersionId to file count (count_version_files), or None when the walk
        exceeded FILE_COUNT_TALLY_MAX_PAGES and the tally would be partial
    """
    composite_key = f"{databaseId}:{assetId}"
    version_key_prefix = f"{composite_key}:"
    keys_by_version: Dict[str, List] = {}

    # Only the version each row belongs to and its key are needed, which keeps the pages small
    # enough to deserialize on an asset holding many files. The key is read because a version a
    # file list created before #1795 can name one file both with and without the leading slash.
    query_kwargs = {
        'IndexName': 'databaseIdAssetIdIndex',
        'KeyConditionExpression': Key('databaseId:assetId').eq(composite_key),
        'ProjectionExpression': '#versionPk, #fileKey',
        'ExpressionAttributeNames': {'#versionPk': 'databaseId:assetId:assetVersionId', '#fileKey': 'fileKey'}
    }

    try:
        for _page in range(FILE_COUNT_TALLY_MAX_PAGES):
            response = asset_file_versions_table.query(**query_kwargs)
            for item in response.get('Items', []):
                version_key = item.get('databaseId:assetId:assetVersionId') or ''
                if version_key.startswith(version_key_prefix):
                    version_id = version_key[len(version_key_prefix):]
                    keys_by_version.setdefault(version_id, []).append(item.get('fileKey'))

            if 'LastEvaluatedKey' not in response:
                return {version_id: count_version_files(keys) for version_id, keys in keys_by_version.items()}
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']

        logger.info(
            f"File-version tally for asset {assetId} exceeded {FILE_COUNT_TALLY_MAX_PAGES} pages, "
            "counting each listed version on its own")
        return None

    except Exception as e:
        logger.exception(f"Error tallying asset version file counts: {e}")
        return None

def save_asset_version_metadata(assetId: str, assetVersionId: str,
                               comment: str, description: str, created_by: str, isCurrent: bool,
                               databaseId: str, versionAlias: str = '',
                               require_new: bool = False) -> bool:
    """Save asset version metadata to the asset versions table

    Args:
        assetId: The asset ID
        assetVersionId: The asset version ID (e.g., "v1", "v2")
        comment: Version comment
        description: Version description
        created_by: Username who created the version
        isCurrent: Whether this is the current version
        databaseId: The database ID (for GSI lookups)
        versionAlias: Optional alias for the version
        require_new: Write only when no record already holds this version ID

    Returns:
        True if successful, False otherwise

    Raises:
        ClientError: When require_new is set and the version ID is already taken
    """
    try:
        now = utc_now().isoformat()

        # Create version record
        version_record = {
            'databaseId': databaseId,
            'databaseId:assetId': f"{databaseId}:{assetId}",
            'assetId': assetId,
            'assetVersionId': assetVersionId,
            'dateCreated': now,
            'comment': comment,
            'description': description,
            'createdBy': created_by,
            'isCurrentVersion': isCurrent,
            'isArchived': False,
            'versionAlias': versionAlias or '',
        }
        # Save to asset versions table
        put_kwargs = {'Item': version_record}
        if require_new:
            put_kwargs['ConditionExpression'] = 'attribute_not_exists(assetVersionId)'
        asset_versions_table.put_item(**put_kwargs)
        return True
    except ClientError as e:
        # A taken version ID is the caller's to resolve, not a write failure.
        if require_new and e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            raise
        logger.exception(f"Error saving asset version metadata: {e}")
        return False
    except Exception as e:
        logger.exception(f"Error saving asset version metadata: {e}")
        return False


def reserve_next_asset_version(databaseId: str, assetId: str, asset: Dict, comment: Optional[str],
                               created_by: str, versionAlias: str = '') -> str:
    """Reserve the next asset version ID by writing its version record conditionally

    The ID is derived from the asset's currentVersionId, so two overlapping callers derive the
    same value. The write is conditional on no record holding that ID, so only one of them keeps
    it and the other derives the next one — before either has written file or metadata snapshot
    rows under it.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        asset: The asset dictionary, supplying the first candidate's currentVersionId
        comment: Optional comment for the version
        created_by: Username who created the version
        versionAlias: Optional alias for the version

    Returns:
        The reserved asset version ID

    Raises:
        VAMSGeneralErrorResponse: If no version ID could be reserved
    """
    #strip out all letters from current version. If the stripped version cannot be converted to an integer, assume the currentVersionId is 0.
    current_number = parse_asset_version_number(asset.get('currentVersionId', '0'))
    if current_number < 0:
        current_number = 0
        logger.warning(f"Could not parse existing version number, setting current to: {current_number}")
    logger.info(f"Current version: {current_number}")

    for _attempt in range(MAX_VERSION_ID_RESERVE_ATTEMPTS):
        candidate = f"{current_number + 1}"
        try:
            # isCurrentVersion is flipped by mark_assetVersion_as_current once the version's rows
            # are written, so a version whose write does not complete never reads as the current one.
            saved = save_asset_version_metadata(
                assetId,
                candidate,
                comment if comment else f"Version {candidate}",
                asset.get('description', ''),
                created_by,
                False,
                databaseId=databaseId,
                versionAlias=versionAlias,
                require_new=True
            )
            if not saved:
                raise VAMSGeneralErrorResponse("Failed to save version metadata")
            logger.info(f"Reserved asset version {candidate} for asset {assetId}")
            return candidate
        except ClientError:
            logger.info(f"Asset version {candidate} is already taken, deriving the next one")

        # The taken candidate bounds the next one from below. The asset's counter and the highest
        # ID already recorded can each jump further ahead — a concurrent winner having finished, or
        # a version whose write never completed — but neither goes back behind an ID already taken,
        # which is what keeps the walk moving forward.
        refreshed = asset_table.get_item(
            Key={'databaseId': databaseId, 'assetId': assetId}
        ).get('Item') or {}
        # The recorded ids only let the walk skip past a drifted counter, so a failed listing
        # costs the hint and nothing more — the conditional write is what keeps the walk off
        # an ID that already exists.
        try:
            recorded_numbers = [
                parse_asset_version_number(version.get('assetVersionId'))
                for version in get_all_asset_versions(databaseId, assetId)
            ]
        except Exception as e:
            logger.warning(
                f"Could not list recorded versions of asset {assetId} while reserving the next "
                f"version ID: {e}")
            recorded_numbers = []
        current_number = max(
            current_number + 1,
            parse_asset_version_number(refreshed.get('currentVersionId', '0')),
            max(recorded_numbers) if recorded_numbers else -1
        )

    raise VAMSGeneralErrorResponse("Could not reserve a new asset version. Retry the request.")


def release_reserved_asset_version(databaseId: str, assetId: str, assetVersionId: str) -> bool:
    """Delete the version record reserve_next_asset_version wrote, while it is not the current version

    For an operation that reserved a version number and then wrote nothing under it. Returns False when
    the record could not be deleted (it is left as a version record no current pointer names).
    """
    try:
        asset_versions_table.delete_item(
            Key={'databaseId:assetId': f"{databaseId}:{assetId}", 'assetVersionId': assetVersionId},
            ConditionExpression='attribute_exists(assetVersionId) AND isCurrentVersion = :notCurrent',
            ExpressionAttributeValues={':notCurrent': False},
        )
        return True
    except Exception as e:
        logger.warning(f"Could not release reserved asset version {assetVersionId} of asset {assetId}: {e}")
        return False


def get_asset_version_metadata(databaseId: str, assetId: str, assetVersionId: str) -> Optional[Dict]:
    """Get asset version metadata from the asset versions table

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID

    Returns:
        Dictionary with version metadata or None if not found
    """
    try:
        response = asset_versions_table.get_item(
            Key={
                'databaseId:assetId': f"{databaseId}:{assetId}",
                'assetVersionId': assetVersionId
            }
        )
        
        return response.get('Item')
        
    except Exception as e:
        logger.exception(f"Error getting asset version metadata: {e}")
        return None

def parse_asset_version_number(assetVersionId) -> int:
    """Numeric value of an asset version ID, -1 when it is not a number

    Args:
        assetVersionId: The asset version ID (e.g. "3", "v3")

    Returns:
        The version number, or -1 when the ID does not parse as one after stripping 'v'
    """
    try:
        return int(str(assetVersionId).replace('v', ''))
    except (TypeError, ValueError):
        return -1

def asset_version_sort_key(version: Dict) -> int:
    """Numeric ordering value for a version record, -1 for an ID that is not a number

    Args:
        version: The version record

    Returns:
        The version number, or -1 when the version ID does not parse as one
    """
    return parse_asset_version_number(version.get('assetVersionId', '0'))

def get_all_asset_versions(databaseId: str, assetId: str) -> List[Dict]:
    """Get all versions for an asset from the asset versions table

    Args:
        databaseId: The database ID
        assetId: The asset ID

    Returns:
        List of version dictionaries, sorted by version number descending. An empty list
        means the asset has no versions.

    Raises:
        Exception: The read failed. A failure is distinct from an empty version set, so it
            is raised rather than returned as one: callers use the listing to resolve an
            alias, filter archived versions and set the current-version flag, and each of
            those silently produces a wrong answer when a failed read reads as "no versions".
    """
    try:
        composite_key = f"{databaseId}:{assetId}"
        # Page to exhaustion: alias resolution, the archived-version filter and the
        # current-version flag each read the complete set, and a truncated page reports a
        # version that exists as absent.
        versions = query_all_items(
            asset_versions_table,
            KeyConditionExpression=Key('databaseId:assetId').eq(composite_key),
            ScanIndexForward=False  # Get newest first
        )

        # Sort by version number (descending). A version ID that is not a number sorts last
        # rather than raising, which would discard every version.
        versions.sort(key=asset_version_sort_key, reverse=True)

        return versions

    except Exception as e:
        logger.exception(f"Error getting all asset versions: {e}")
        raise


def update_asset_current_version_reference(asset: Dict, new_assetVersionId: str) -> bool:
    """Record new_assetVersionId as the asset's current version, together with the version
    provenance the caller stamped on `asset` (stamp_asset_version_provenance), as a targeted
    update of those attributes on the live row.

    The row is not written back whole: `asset` was read when the version operation began, and
    writing that copy back would revert attributes written since (an upload completion's
    lastUploadAt, an edit) and recreate an asset archived meanwhile. The update is conditional on
    the live row still existing.

    Args:
        asset: The asset dictionary
        new_assetVersionId: The new current asset version ID

    Returns:
        True if successful, False otherwise
    """
    try:
        asset['currentVersionId'] = new_assetVersionId
        asset.pop('currentVersion', None)
        asset.pop('versions', None)

        updates = {'currentVersionId': new_assetVersionId}
        updates.update({field: asset[field] for field in ASSET_VERSION_STAMPED_FIELDS if field in asset})
        # Legacy version fields, and the workflow execution id the stamp drops.
        removed = ['currentVersion', 'versions']
        if 'lastChangeWorkflowExecutionId' not in asset:
            removed.append('lastChangeWorkflowExecutionId')
        names = {f"#s{n}": name for n, name in enumerate(updates)}
        values = {f":s{n}": updates[name] for n, name in enumerate(updates)}
        remove_names = {f"#r{n}": name for n, name in enumerate(removed)}
        names.update(remove_names)
        asset_table.update_item(
            Key={'databaseId': asset['databaseId'], 'assetId': asset['assetId']},
            UpdateExpression=(f"SET {', '.join(f'#s{n} = :s{n}' for n in range(len(updates)))} "
                              f"REMOVE {', '.join(remove_names)}"),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ConditionExpression="attribute_exists(assetId)",
        )
        return True

    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            logger.warning(f"Asset {asset.get('assetId')} no longer exists; its current version "
                           f"{new_assetVersionId} was not recorded on it")
            return False
        logger.exception(f"Error updating current version reference: {e}")
        return False
    except Exception as e:
        logger.exception(f"Error updating current version reference: {e}")
        return False

def mark_assetVersion_as_current(databaseId: str, assetId: str, new_assetVersionId: str) -> bool:
    """Mark a version as current and unmark previous current version
    
    Args:
        assetId: The asset ID
        new_assetVersionId: The version ID to mark as current
        
    Returns:
        True if successful, False otherwise
    """
    try:
        # Get all versions for the asset
        versions = get_all_asset_versions(databaseId, assetId)

        # Update isCurrentVersion flag for all versions
        marked_new_current = False
        for version in versions:
            version_id = version['assetVersionId']
            is_current = (version_id == new_assetVersionId)
            if is_current:
                marked_new_current = True

            # Change only the records we need to. A record written without the flag reads as
            # not current rather than raising.
            if is_current != version.get('isCurrentVersion', False):

                # Update the version record
                asset_versions_table.update_item(
                    Key={
                        'databaseId:assetId': f"{databaseId}:{assetId}",
                        'assetVersionId': version_id
                    },
                    UpdateExpression='SET isCurrentVersion = :is_current',
                    ExpressionAttributeValues={
                        ':is_current': is_current
                    }
                )

        if not marked_new_current:
            logger.error(
                f"Version {new_assetVersionId} is not among the listed versions of asset "
                f"{assetId}, so previously current versions may still be flagged as current")

            # The listing is eventually consistent, so a record written moments earlier can be
            # absent from it. The new version's key is known, so flag it from that key rather
            # than leaving the asset pointing at a version that reads as not current. The
            # condition keeps this a flag update on an existing record rather than an upsert.
            asset_versions_table.update_item(
                Key={
                    'databaseId:assetId': f"{databaseId}:{assetId}",
                    'assetVersionId': new_assetVersionId
                },
                UpdateExpression='SET isCurrentVersion = :is_current',
                ConditionExpression='attribute_exists(assetVersionId)',
                ExpressionAttributeValues={
                    ':is_current': True
                }
            )
            return False

        return True

    except Exception as e:
        logger.exception(f"Error marking version as current: {e}")
        return False

def finalize_asset_version(asset: Dict, new_assetVersionId: str, databaseId: str = None) -> Dict:
    """Make a reserved asset version the asset's current version

    Args:
        asset: The asset dictionary
        new_assetVersionId: The reserved asset version ID
        databaseId: The database ID (for GSI lookups)

    Returns:
        Updated asset dictionary
    """
    asset_id = asset['assetId']
    db_id = databaseId or asset.get('databaseId')

    # Mark previous current version as not current in asset versions table
    if not mark_assetVersion_as_current(db_id, asset_id, new_assetVersionId):
        logger.error(
            f"Could not flag version {new_assetVersionId} of asset {asset_id} as the current version")

    # Update asset's tables current version reference
    update_asset_current_version_reference(asset, new_assetVersionId)

    return asset


def versioned_metadata_paths(files_to_version: List[Dict]) -> set:
    """The metadata ``filePath`` of each file a version holds, and ``/`` for the asset's own record.

    A file's metadata is keyed by its listed path, which is ``/`` + its version entry with exactly one leading
    ``/`` removed (``version_entry_key``): ``x`` and a legacy ``/x`` are ``/x``, and ``//x`` (the key with an
    empty segment after the location) is ``//x`` (#1977). An entry that starts with the asset ID is a path in
    the asset like any other (``A1/x`` is ``/A1/x``, the file of a subfolder named like the asset, #1943); it
    was read as ``/x``, so a version kept or restored the root file's metadata for it.
    """
    paths = {"/"}
    for file in files_to_version:
        paths.add("/" + version_entry_key(file['relativeKey']))
    return paths


def save_asset_metadata_version(databaseId: str, assetId: str, assetVersionId: str, 
                               files_to_version: List[Dict]) -> bool:
    """Save a snapshot of current asset and file metadata/attributes for a version
    
    Only saves metadata for files that are actually being versioned.
    Asset-level metadata (filePath="/") is always included.
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID
        files_to_version: List of files being versioned (with relativeKey)
        
    Returns:
        True if successful, False otherwise
    """
    logger.info(f"=== START save_asset_metadata_version for asset {assetId} version {assetVersionId} ===")
    logger.info(f"Files to version: {len(files_to_version)} files")
    
    if not asset_file_metadata_versions_table:
        logger.warning("Asset file metadata versions table not available")
        return False
    
    try:
        # The metadata filePath of each versioned file, plus the asset-level record
        versioned_file_paths = versioned_metadata_paths(files_to_version)
        
        logger.info(f"Versioning metadata for {len(versioned_file_paths)} file paths (including asset-level)")
        logger.info(f"Versioned file paths: {versioned_file_paths}")
        
        # Composite key for querying all metadata/attributes for this asset
        composite_key = f"{databaseId}:{assetId}"
        created_at = utc_now().isoformat()
        
        # Partition key for the version table
        version_pk = f"{databaseId}:{assetId}:{assetVersionId}"
        
        items_to_write = []
        filtered_count = 0
        
        # 1. Fetch all asset and file metadata from assetFileMetadataStorageTable using GSI query
        logger.info(f"Fetching metadata from assetFileMetadataStorageTable for composite key: {composite_key}")
        if asset_file_metadata_table:
            try:
                paginator = dynamodb_client.get_paginator('query')
                page_iterator = paginator.paginate(
                    TableName=asset_file_metadata_table_name,
                    IndexName='DatabaseIdAssetIdIndex',
                    KeyConditionExpression='#pk = :pkValue',
                    ExpressionAttributeNames={'#pk': 'databaseId:assetId'},
                    ExpressionAttributeValues={':pkValue': {'S': composite_key}}
                ).build_full_result()
                
                deserializer = TypeDeserializer()
                metadata_count = 0
                for item in page_iterator.get('Items', []):
                    deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
                    metadata_count += 1
                    
                    # Extract filePath from composite key
                    file_path_composite = deserialized.get('databaseId:assetId:filePath', '')
                    # Format: "databaseId:assetId:filePath"
                    parts = file_path_composite.split(':', 2)
                    file_path = parts[2] if len(parts) == 3 else '/'
                    
                    # Filter: always include asset-level metadata, otherwise check against versioned files
                    if file_path != "/" and file_path not in versioned_file_paths:
                        filtered_count += 1
                        logger.debug(f"Filtering out metadata for file path: {file_path}")
                        continue
                    
                    # Create sort key: type:filePath:metadataKey
                    sort_key = f"metadata:{file_path}:{deserialized['metadataKey']}"
                    
                    # Prepare item for version table. `metadataValue` and `metadataValueType` are
                    # carried only when the stored row holds them: a row written by an earlier
                    # release can lack either, and subscripting one raised a KeyError that the
                    # enclosing `except` two dozen lines below logged as a WARNING before carrying on
                    # to the attribute section — so the version was created with NO metadata at all,
                    # permanently, because a version snapshot is immutable history. The attribute
                    # branch further down omits its equivalents for the same reason, and
                    # `get_asset_metadata_version` reports an absent attribute as null on read
                    # rather than inventing one, so an omitted attribute round-trips.
                    version_item = {
                        'databaseId:assetId:assetVersionId': {'S': version_pk},
                        'type:filePath:metadataKey': {'S': sort_key},
                        'databaseId:assetId': {'S': composite_key},
                        'metadataKey': {'S': deserialized['metadataKey']},
                        'createdAt': {'S': created_at}
                    }
                    if deserialized.get('metadataValue') is not None:
                        version_item['metadataValue'] = {'S': deserialized['metadataValue']}
                    if deserialized.get('metadataValueType') is not None:
                        version_item['metadataValueType'] = {
                            'S': deserialized['metadataValueType']
                        }
                    
                    items_to_write.append({'PutRequest': {'Item': version_item}})
                
                logger.info(f"Fetched {metadata_count} metadata items from assetFileMetadataStorageTable")
                    
            except Exception as e:
                logger.warning(f"Error fetching asset/file metadata: {e}")
        
        # 2. Fetch all file attributes from fileAttributeStorageTable using GSI query
        logger.info(f"Fetching attributes from fileAttributeStorageTable for composite key: {composite_key}")
        if file_attribute_table:
            try:
                paginator = dynamodb_client.get_paginator('query')
                page_iterator = paginator.paginate(
                    TableName=file_attribute_table_name,
                    IndexName='DatabaseIdAssetIdIndex',
                    KeyConditionExpression='#pk = :pkValue',
                    ExpressionAttributeNames={'#pk': 'databaseId:assetId'},
                    ExpressionAttributeValues={':pkValue': {'S': composite_key}}
                ).build_full_result()
                
                deserializer = TypeDeserializer()
                attribute_count = 0
                for item in page_iterator.get('Items', []):
                    deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
                    attribute_count += 1
                    
                    # Extract filePath from composite key
                    file_path_composite = deserialized.get('databaseId:assetId:filePath', '')
                    parts = file_path_composite.split(':', 2)
                    file_path = parts[2] if len(parts) == 3 else '/'
                    
                    # Filter: only include if filePath matches versioned files
                    if file_path not in versioned_file_paths:
                        filtered_count += 1
                        logger.debug(f"Filtering out attribute for file path: {file_path}")
                        continue
                    
                    # Get attribute key (handle both old and new field names)
                    attribute_key = deserialized.get('attributeKey', deserialized.get('metadataKey', ''))
                    # The value and its type are carried only when the stored row holds one.
                    # A row written by an earlier release can carry neither, and a snapshot is
                    # immutable history, so a default recorded here becomes a value the row never
                    # had for as long as the version exists. The metadata branch above omits them
                    # for the same reason.
                    attribute_value = deserialized.get(
                        'attributeValue', deserialized.get('metadataValue'))
                    attribute_value_type = deserialized.get(
                        'attributeValueType', deserialized.get('metadataValueType'))

                    # Create sort key: type:filePath:metadataKey
                    sort_key = f"attribute:{file_path}:{attribute_key}"

                    # Prepare item for version table
                    version_item = {
                        'databaseId:assetId:assetVersionId': {'S': version_pk},
                        'type:filePath:metadataKey': {'S': sort_key},
                        'databaseId:assetId': {'S': composite_key},
                        'metadataKey': {'S': attribute_key},
                        'createdAt': {'S': created_at}
                    }
                    if attribute_value is not None:
                        version_item['metadataValue'] = {'S': attribute_value}
                    if attribute_value_type is not None:
                        version_item['metadataValueType'] = {'S': attribute_value_type}
                    
                    items_to_write.append({'PutRequest': {'Item': version_item}})
                
                logger.info(f"Fetched {attribute_count} attribute items from fileAttributeStorageTable")
                    
            except Exception as e:
                logger.warning(f"Error fetching file attributes: {e}")
        
        # 3. Batch write all items to version table
        logger.info(f"Total items to write: {len(items_to_write)}, filtered count: {filtered_count}")
        if items_to_write:
            logger.info(f"Saving {len(items_to_write)} metadata/attribute items for version {assetVersionId}, filtered out {filtered_count} items for files not in version")
            
            for i in range(0, len(items_to_write), 25):
                batch = items_to_write[i:i+25]
                try:
                    dynamodb_client.batch_write_item(
                        RequestItems={
                            asset_file_metadata_versions_table_name: batch
                        }
                    )
                except Exception as e:
                    logger.exception(f"Error in batch write for metadata versions: {e}")
                    return False
            
            logger.info(f"Successfully saved all {len(items_to_write)} metadata/attribute items to version table")
        else:
            logger.info(f"No metadata/attributes found to version for asset {assetId}")
        
        logger.info(f"=== END save_asset_metadata_version - SUCCESS ===")
        return True
        
    except Exception as e:
        logger.exception(f"Error saving asset metadata version: {e}")
        return False


# Stored version-snapshot attributes a read tolerates as absent, and the placeholder each is
# validated with before being reported as null. AssetVersionMetadataItemModel declares both as
# str, so the placeholder is what lets the rest of the row still be validated; it never reaches a
# caller. The null survives being nested in AssetVersionResponseModel because pydantic v1 copies
# a nested value that is already an instance of the declared class rather than re-validating it.
TOLERATED_ABSENT_VERSION_FIELDS = ('metadataValue', 'metadataValueType')
ABSENT_VERSION_FIELD_PLACEHOLDER = ''
# How many metadata keys one aggregated log line names. The count is always reported in full.
ABSENT_FIELD_LOG_KEY_SAMPLE = 25


def get_asset_metadata_version(databaseId: str, assetId: str, assetVersionId: str) -> List[AssetVersionMetadataItemModel]:
    """Get metadata/attributes snapshot for a specific asset version
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID
        
    Returns:
        List of AssetVersionMetadataItemModel sorted by type then filePath
    """
    if not asset_file_metadata_versions_table:
        logger.warning("Asset file metadata versions table not available")
        return []
    
    try:
        # Partition key for querying
        version_pk = f"{databaseId}:{assetId}:{assetVersionId}"
        
        # Query all metadata/attributes for this version
        paginator = dynamodb_client.get_paginator('query')
        page_iterator = paginator.paginate(
            TableName=asset_file_metadata_versions_table_name,
            KeyConditionExpression='#pk = :pkValue',
            ExpressionAttributeNames={'#pk': 'databaseId:assetId:assetVersionId'},
            ExpressionAttributeValues={':pkValue': {'S': version_pk}}
        ).build_full_result()
        
        # Process items
        metadata_items = []
        absent_keys_by_field = {}
        deserializer = TypeDeserializer()
        
        for item in page_iterator.get('Items', []):
            deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
            
            # Parse sort key: type:filePath:metadataKey
            sort_key = deserialized.get('type:filePath:metadataKey', '')
            parts = sort_key.split(':', 2)
            
            if len(parts) == 3:
                item_type = parts[0]  # "metadata" or "attribute"
                file_path = parts[1]  # "/" or "/path/to/file"
                metadata_key = parts[2]
                
                # A stored version row can carry no metadataValue or metadataValueType --
                # the snapshot write omits either when the source row lacked it, which is the
                # shape a pre-upgrade write leaves behind. Absent is reported as null rather than
                # defaulted, so the same key reads the same way here as it does on the metadata
                # GET; defaulting the type to "string" made one deployment answer two different
                # shapes for one key. The rest of the row is still validated: the absent field is
                # validated with a placeholder that is replaced by None before the item is
                # returned, so no placeholder reaches a caller.
                fields = {
                    'type': item_type,
                    'filePath': file_path,
                    'metadataKey': metadata_key,
                    'metadataValue': deserialized.get('metadataValue'),
                    'metadataValueType': deserialized.get('metadataValueType')
                }
                absent = [name for name in TOLERATED_ABSENT_VERSION_FIELDS
                          if fields[name] is None]
                if absent:
                    for field_name in absent:
                        absent_keys_by_field.setdefault(field_name, []).append(metadata_key)
                    validated = AssetVersionMetadataItemModel(**dict(
                        fields,
                        **{name: ABSENT_VERSION_FIELD_PLACEHOLDER for name in absent}))
                    metadata_items.append(
                        validated.copy(update={name: None for name in absent}))
                else:
                    metadata_items.append(AssetVersionMetadataItemModel(**fields))

        # One line per absent attribute rather than per row: an upgraded asset can hold many
        # legacy rows, and a line that grows with the data is a volume problem of its own. Rule 9:
        # a metadata key is an identifier, so naming it is safe where rendering its value is not.
        for field_name in sorted(absent_keys_by_field):
            keys = absent_keys_by_field[field_name]
            sample = [str(key) for key in keys[:ABSENT_FIELD_LOG_KEY_SAMPLE]]
            more = f" (+{len(keys) - len(sample)} more)" if len(keys) > len(sample) else ""
            logger.warning(
                f"{len(keys)} stored metadata row(s) in version "
                f"{databaseId}:{assetId}:{assetVersionId} carry no {field_name}; reported as null "
                f"so the row stays visible for repair. Keys: {', '.join(sample)}{more}")

        # Sort by type first (attribute < metadata), then by filePath
        metadata_items.sort(key=lambda x: (x.type, x.filePath))
        
        return metadata_items
        
    except Exception as e:
        logger.exception(f"Error getting asset metadata version: {e}")
        return []


def revert_asset_metadata_version(databaseId: str, assetId: str, target_assetVersionId: str, 
                                 new_assetVersionId: str, files_to_version: List[Dict]) -> bool:
    """Revert asset and file metadata/attributes to a previous version
    
    Only reverts metadata for files that were successfully reverted (non-skipped).
    Asset-level metadata (filePath="/") is always included.
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        target_assetVersionId: The version ID to revert to
        new_assetVersionId: The new version ID being created
        files_to_version: List of files successfully reverted (non-skipped)
        
    Returns:
        True if successful, False otherwise
    """
    logger.info(f"=== START revert_asset_metadata_version ===")
    logger.info(f"Target version: {target_assetVersionId}, New version: {new_assetVersionId}")
    logger.info(f"Files to revert metadata for: {len(files_to_version)} files")
    
    if not asset_file_metadata_versions_table:
        logger.warning("Asset file metadata versions table not available")
        return False
    
    try:
        # The metadata filePath of each versioned file, plus the asset-level record
        versioned_file_paths = versioned_metadata_paths(files_to_version)
        
        logger.info(f"Reverting metadata for {len(versioned_file_paths)} file paths (including asset-level)")
        logger.info(f"Versioned file paths: {versioned_file_paths}")
        
        # 1. Fetch target version metadata
        logger.info(f"Fetching target version metadata from version {target_assetVersionId}")
        target_metadata = get_asset_metadata_version(databaseId, assetId, target_assetVersionId)
        
        if not target_metadata:
            logger.info(f"No metadata found for version {target_assetVersionId}, skipping metadata revert")
            return True  # Not an error - version may not have metadata
        
        logger.info(f"Found {len(target_metadata)} metadata/attribute items in version {target_assetVersionId}")
        
        # 2. Delete the current metadata/attributes the restore replaces: the reverted files' rows
        # and the asset-level record. A file the revert does not restore keeps its own rows.
        composite_key = f"{databaseId}:{assetId}"
        row_path_prefix = f"{composite_key}:"
        logger.info(f"Starting deletion of current metadata/attributes for composite key: {composite_key}")
        
        # Delete from assetFileMetadataStorageTable using GSI query
        if asset_file_metadata_table:
            logger.info(f"Querying assetFileMetadataStorageTable for items to delete")
            try:
                paginator = dynamodb_client.get_paginator('query')
                page_iterator = paginator.paginate(
                    TableName=asset_file_metadata_table_name,
                    IndexName='DatabaseIdAssetIdIndex',
                    KeyConditionExpression='#pk = :pkValue',
                    ExpressionAttributeNames={'#pk': 'databaseId:assetId'},
                    ExpressionAttributeValues={':pkValue': {'S': composite_key}}
                ).build_full_result()
                
                items_to_delete = []
                deserializer = TypeDeserializer()
                
                for item in page_iterator.get('Items', []):
                    deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
                    row_path = deserialized['databaseId:assetId:filePath'][len(row_path_prefix):]
                    if row_path not in versioned_file_paths:
                        continue
                    items_to_delete.append({
                        'DeleteRequest': {
                            'Key': {
                                'metadataKey': {'S': deserialized['metadataKey']},
                                'databaseId:assetId:filePath': {'S': deserialized['databaseId:assetId:filePath']}
                            }
                        }
                    })
                
                # Delete in batches of 25
                for i in range(0, len(items_to_delete), 25):
                    batch = items_to_delete[i:i+25]
                    dynamodb_client.batch_write_item(
                        RequestItems={asset_file_metadata_table_name: batch}
                    )
                
                logger.info(f"Deleted {len(items_to_delete)} metadata items from assetFileMetadataStorageTable")
                
            except Exception as e:
                logger.exception(f"Error deleting current metadata: {e}")
        else:
            logger.info("assetFileMetadataStorageTable not available, skipping metadata deletion")
        
        # Delete from fileAttributeStorageTable using GSI query
        if file_attribute_table:
            logger.info(f"Querying fileAttributeStorageTable for items to delete")
            try:
                paginator = dynamodb_client.get_paginator('query')
                page_iterator = paginator.paginate(
                    TableName=file_attribute_table_name,
                    IndexName='DatabaseIdAssetIdIndex',
                    KeyConditionExpression='#pk = :pkValue',
                    ExpressionAttributeNames={'#pk': 'databaseId:assetId'},
                    ExpressionAttributeValues={':pkValue': {'S': composite_key}}
                ).build_full_result()
                
                items_to_delete = []
                deserializer = TypeDeserializer()
                
                for item in page_iterator.get('Items', []):
                    deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
                    row_path = deserialized['databaseId:assetId:filePath'][len(row_path_prefix):]
                    if row_path not in versioned_file_paths:
                        continue
                    items_to_delete.append({
                        'DeleteRequest': {
                            'Key': {
                                'attributeKey': {'S': deserialized['attributeKey']},
                                'databaseId:assetId:filePath': {'S': deserialized['databaseId:assetId:filePath']}
                            }
                        }
                    })
                
                # Delete in batches of 25
                for i in range(0, len(items_to_delete), 25):
                    batch = items_to_delete[i:i+25]
                    dynamodb_client.batch_write_item(
                        RequestItems={file_attribute_table_name: batch}
                    )
                
                logger.info(f"Deleted {len(items_to_delete)} attribute items from fileAttributeStorageTable")
                
            except Exception as e:
                logger.exception(f"Error deleting current attributes: {e}")
        else:
            logger.info("fileAttributeStorageTable not available, skipping attribute deletion")
        
        # 3. Restore metadata/attributes from target version (filtered by versioned files)
        logger.info(f"Starting restoration of metadata/attributes from version {target_assetVersionId}")
        items_to_restore = []
        asset_composite_key = f"{databaseId}:{assetId}"
        filtered_count = 0
        
        for metadata_item in target_metadata:
            # Construct composite key for current tables
            file_path_composite = f"{databaseId}:{assetId}:{metadata_item.filePath}"
            
            if metadata_item.type == "metadata":
                # Filter: always include asset-level metadata, otherwise check against versioned files
                if metadata_item.filePath != "/" and metadata_item.filePath not in versioned_file_paths:
                    filtered_count += 1
                    logger.warning(f"Skipping metadata for file '{metadata_item.filePath}' - file not in version")
                    continue
                
                # Restore to assetFileMetadataStorageTable
                if asset_file_metadata_table:
                    # metadataValue / metadataValueType are carried only when the snapshot
                    # row holds them. get_asset_metadata_version reports an absent attribute as
                    # None, and boto3 rejects {'S': None} before the batch is sent, so one row
                    # written by an earlier release would otherwise fail the whole revert.
                    # Omitting restores the row in the shape it was snapshotted in.
                    restore_item = {
                        'metadataKey': {'S': metadata_item.metadataKey},
                        'databaseId:assetId:filePath': {'S': file_path_composite},
                        'databaseId:assetId': {'S': asset_composite_key}
                    }
                    if metadata_item.metadataValue is not None:
                        restore_item['metadataValue'] = {'S': metadata_item.metadataValue}
                    if metadata_item.metadataValueType is not None:
                        restore_item['metadataValueType'] = {
                            'S': metadata_item.metadataValueType
                        }
                    items_to_restore.append({
                        'table': asset_file_metadata_table_name,
                        'item': {'PutRequest': {'Item': restore_item}}
                    })
            else:  # attribute
                  # Attributes always have full file paths, so always check against versioned files
                  if metadata_item.filePath not in versioned_file_paths:
                      filtered_count += 1
                      logger.warning(f"Skipping attribute for file '{metadata_item.filePath}' - file not in version")
                      continue
                  
                  # Restore to fileAttributeStorageTable
                  if file_attribute_table:
                      # attributeValue / attributeValueType are carried only when the
                      # snapshot row holds them, matching the metadata branch above.
                      restore_item = {
                          'attributeKey': {'S': metadata_item.metadataKey},
                          'databaseId:assetId:filePath': {'S': file_path_composite},
                          'databaseId:assetId': {'S': asset_composite_key}
                      }
                      if metadata_item.metadataValue is not None:
                          restore_item['attributeValue'] = {'S': metadata_item.metadataValue}
                      if metadata_item.metadataValueType is not None:
                          restore_item['attributeValueType'] = {
                              'S': metadata_item.metadataValueType
                          }
                      items_to_restore.append({
                          'table': file_attribute_table_name,
                          'item': {'PutRequest': {'Item': restore_item}}
                      })
        
        # 4. Batch write restored items grouped by table
        logger.info(f"Total items to restore: {len(items_to_restore)}, filtered: {filtered_count}")
        metadata_items = [item for item in items_to_restore if item['table'] == asset_file_metadata_table_name]
        attribute_items = [item for item in items_to_restore if item['table'] == file_attribute_table_name]
        
        logger.info(f"Metadata items to restore: {len(metadata_items)}, Attribute items to restore: {len(attribute_items)}")
        
        # Write metadata items
        if metadata_items:
            logger.info(f"Writing {len(metadata_items)} metadata items to assetFileMetadataStorageTable")
            metadata_batch = [item['item'] for item in metadata_items]
            for i in range(0, len(metadata_batch), 25):
                batch = metadata_batch[i:i+25]
                try:
                    dynamodb_client.batch_write_item(
                        RequestItems={asset_file_metadata_table_name: batch}
                    )
                except Exception as e:
                    logger.exception(f"Error restoring metadata: {e}")
                    return False
            
            logger.info(f"Successfully restored {len(metadata_items)} metadata items to assetFileMetadataStorageTable")
        else:
            logger.info("No metadata items to restore")
        
        # Write attribute items
        if attribute_items:
            logger.info(f"Writing {len(attribute_items)} attribute items to fileAttributeStorageTable")
            attribute_batch = [item['item'] for item in attribute_items]
            for i in range(0, len(attribute_batch), 25):
                batch = attribute_batch[i:i+25]
                try:
                    dynamodb_client.batch_write_item(
                        RequestItems={file_attribute_table_name: batch}
                    )
                except Exception as e:
                    logger.exception(f"Error restoring attributes: {e}")
                    return False
            
            logger.info(f"Successfully restored {len(attribute_items)} attribute items to fileAttributeStorageTable")
        else:
            logger.info("No attribute items to restore")
        
        logger.info(f"=== END revert_asset_metadata_version - SUCCESS ===")
        return True
        
    except Exception as e:
        logger.exception(f"Error reverting asset metadata version: {e}")
        return False


#######################
# Business Logic Functions
#######################

def create_asset_version(databaseId: str, assetId: str, request_model: CreateAssetVersionRequestModel, 
                        claims_and_roles: Dict) -> AssetVersionOperationResponseModel:
    """Create a new asset version
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        request_model: The request model with version details
        claims_and_roles: The claims and roles from the request
        
    Returns:
        AssetVersionOperationResponseModel with the result
    """
    # Get asset and verify permissions
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Get asset location
    bucket, prefix = get_asset_s3_location(asset)

    #Get user of request
    username = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Get files based on request
    files_to_version = []
    skipped_files = []
    
    # The files of an asset nested in this asset's location are that asset's: not part of this version
    nested = nested_locations_for(asset, bucket, prefix)

    if request_model.useLatestFiles:
        # Get latest files from S3
        s3_files = list_s3_files_with_versions(bucket, prefix, include_archived=False, nested=nested)
        
        # Format for storage
        for file in s3_files:
            files_to_version.append({
                'relativeKey': file['relativeKey'],
                'versionId': file['versionId'],
                'size': file['size'],
                'lastModified': file['lastModified'],
                'etag': file['etag']
            })
            
    else:
        # Validate provided files (not archived for the version provided and not permanently deleted)
        invalid_files = validate_s3_files_exist(bucket, prefix, request_model.files)
        invalid_files.extend(file.relativeKey for file in request_model.files
                             if file.relativeKey not in invalid_files
                             and not nested.keep(object_key_for_path(prefix, file.relativeKey) or ''))
        
        # Add valid files to version
        for file in request_model.files:
            if file.relativeKey not in invalid_files:
                # Get additional metadata
                try:
                    full_key = object_key_for_path(prefix, file.relativeKey)
                    response = s3_client.head_object(
                        Bucket=bucket,
                        Key=full_key,
                        VersionId=file.versionId
                    )
                    
                    files_to_version.append({
                        'relativeKey': file.relativeKey,
                        'versionId': file.versionId,
                        'size': response.get('ContentLength'),
                        'lastModified': response.get('LastModified').isoformat(),
                        'etag': response.get('ETag', '').strip('"')
                    })
                    
                except Exception as e:
                    logger.warning(f"Error getting metadata for {file.relativeKey}: {e}")
                    invalid_files.append(file.relativeKey)
            
        skipped_files = invalid_files


    # Reserve the next version number before any rows are written under it, so two overlapping
    # callers cannot snapshot into the same version
    new_assetVersionId = reserve_next_asset_version(
        databaseId, assetId, asset, request_model.comment, username,
        versionAlias=request_model.versionAlias or ''
    )

    # Save file versions to DynamoDB
    if not save_asset_file_versions(databaseId, assetId, new_assetVersionId, files_to_version):
        raise VAMSGeneralErrorResponse("Failed to save file versions")

    # Save metadata snapshot for this version (only for versioned files)
    metadata_saved = save_asset_metadata_version(databaseId, assetId, new_assetVersionId, files_to_version)
    if not metadata_saved:
        logger.warning(f"Failed to save metadata snapshot for version {new_assetVersionId}")

    # Make the reserved version the asset's current version (with databaseId for GSI). The asset
    # row records it, with the new version as its latest change, in a targeted update.
    stamp_asset_version_provenance(asset)
    finalize_asset_version(asset, new_assetVersionId, databaseId=databaseId)

    #Send email for new version
    send_subscription_email(databaseId, assetId)

    # Return response
    now = utc_now().isoformat()
    return AssetVersionOperationResponseModel(
        success=True,
        message=f"Successfully created version {new_assetVersionId} with {len(files_to_version)} files",
        assetId=assetId,
        assetVersionId=new_assetVersionId,
        operation="create",
        timestamp=now,
        skippedFiles=skipped_files if skipped_files else None
    )

def metadata_route_event(event: Dict, route, databaseId: str, assetId: str) -> Dict:
    """The request event with its path set to one of this asset's metadata routes, for that route's
    check."""
    path = route.path.replace('{databaseId}', databaseId).replace('{assetId}', assetId)
    request_context = event.get('requestContext') or {}
    return {**event, 'requestContext': {
        **request_context, 'http': {**(request_context.get('http') or {}), 'path': path}}}


def revert_asset_version(databaseId: str, assetId: str, request_model: RevertAssetVersionRequestModel,
                        claims_and_roles: Dict, event: Optional[Dict] = None) -> AssetVersionOperationResponseModel:
    """Revert to a previous asset version (see `_revert_asset_version`). A revert that fails after it
    recorded its start closes that record with a best-effort stamp and re-raises its own error, so the
    compliance trigger evaluates what the revert copied instead of holding it back."""
    progress = {'marked': False}
    try:
        return _revert_asset_version(databaseId, assetId, request_model, claims_and_roles, progress, event)
    except BaseException:
        if progress['marked']:
            close_failed_asset_version_revert(asset_table, databaseId, assetId)
        raise


def _revert_asset_version(databaseId: str, assetId: str, request_model: RevertAssetVersionRequestModel,
                          claims_and_roles: Dict, progress: Dict,
                          event: Optional[Dict] = None) -> AssetVersionOperationResponseModel:
    """Revert to a previous asset version
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        request_model: The request model with version details
        claims_and_roles: The claims and roles from the request
        event: The request event, for the file metadata route check a revert that restores the
            metadata of files makes; without it such a revert is refused
        
    Returns:
        AssetVersionOperationResponseModel with the result
    """
    # Get asset and verify permissions
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)

    # Removing metadata keys is what the metadata routes' DELETE does, so a revert that restores metadata
    # also needs DELETE on the asset (checked before any write)
    if request_model.revertMetadata and not CasbinEnforcer(claims_and_roles).enforce(
            asset_authorization_object(asset, databaseId, assetId), "DELETE"):
        raise VAMSAuthorizationDeniedResponse()
    
    # Get asset location
    bucket, prefix = get_asset_s3_location(asset)
    # A file a nested asset's location holds is that asset's: the revert skips it and reports it
    nested = nested_locations_for(asset, bucket, prefix)
    
    # First check if the version metadata exists
    version_metadata = get_asset_version_metadata(databaseId, assetId, request_model.assetVersionId)
    if not version_metadata:
        raise VAMSGeneralErrorResponse("Version not found")
    
    # Get target version files - but don't error if no files exist
    target_version = get_asset_file_versions(databaseId, assetId, request_model.assetVersionId)
    if not target_version:
        # Create an empty target_version structure if none exists
        target_version = {'files': []}

    # Restoring metadata also replaces the metadata and attributes of every file the version holds (the
    # files its version list counts), which is what the file metadata route's DELETE does: that route's
    # check decides it too, before any write
    if request_model.revertMetadata and count_version_files(
            f.get('relativeKey') for f in target_version.get('files', [])):
        file_metadata_delete_allowed = False
        if event is not None and len(claims_and_roles.get("tokens", [])) > 0:
            file_metadata_delete_allowed = bool(CasbinEnforcer(claims_and_roles).enforceAPI(
                metadata_route_event(event, API_FILE_METADATA, databaseId, assetId), 'DELETE'))
        if not file_metadata_delete_allowed:
            raise VAMSAuthorizationDeniedResponse()
    
    #Get user of request
    username = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Version comment carries the [REVERTED FROM Vx] prefix
    if request_model.comment:
        comment = f"[REVERTED FROM v{request_model.assetVersionId}] {request_model.comment}"
    else:
        comment = f"[REVERTED FROM v{request_model.assetVersionId}] Reverted to version {request_model.assetVersionId}"

    # Reserve the next version number before any rows are written under it, so two overlapping
    # callers cannot snapshot into the same version
    new_assetVersionId = reserve_next_asset_version(
        databaseId, assetId, asset, comment, username
    )

    # Record that the revert is copying, so the compliance trigger leaves the evaluation to the
    # closing stamp below instead of judging the part of the version copied so far
    progress['marked'] = mark_asset_version_revert_started(asset_table, databaseId, assetId)

    # Process files. Each file's revert (existence check + version copy + aux
    # cleanup) is an independent, order-independent set of S3 calls, so run them
    # in parallel to keep large reverts within the Lambda runtime. Per-file
    # failures are isolated and reported via skipped_files.
    files_to_version = []
    skipped_files = []

    def _revert_one_file(file):
        """Revert a single file's version. Returns (entry, None) on success or
        (None, relative_key) when the file should be skipped."""
        relative_key = file['relativeKey']
        source_version_id = file['versionId']
        # Exactly one leading '/' is dropped: a stored '//x' is '{location}/x', 'x' and a legacy '/x' are
        # '{location}x' (#1977)
        full_key = object_key_for_path(prefix, relative_key)
        if not full_key or not nested.keep(full_key):
            return None, relative_key

        try:
            # Check if the file version still exists (wasn't permanently deleted)
            if not does_file_version_exist(bucket, full_key, source_version_id):
                return None, relative_key

            # Copy the file version to make it current
            new_version_id = copy_s3_object_version(
                bucket, full_key, source_version_id,
                bucket, full_key, change_user_id=username
            )

            if not new_version_id:
                return None, relative_key

            # Delete the file's own viewer data, which no longer matches the reverted version. It is in
            # {db}/{key}/preview/; the rest of {db}/{key}/, and a folder named preview inside it, holds the
            # data of other files in a folder named like this file (companion entries, or a nested asset's).
            aux_prefix, aux_keep = viewer_data_scope(databaseId, full_key)
            delete_assetAuxiliary_files(aux_prefix, keep=aux_keep)

            return {
                'relativeKey': relative_key,
                'versionId': new_version_id,
                'size': file.get('size'),
                'lastModified': utc_now().isoformat(),
                'etag': file.get('etag')
            }, None
        except Exception as e:
            logger.warning(f"Error reverting file {relative_key}: {e}")
            return None, relative_key

    target_files = target_version.get('files', [])
    if target_files:
        max_workers = min(MAX_PARALLEL_S3_WORKERS, len(target_files))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for entry, skipped_key in executor.map(_revert_one_file, target_files):
                if entry is not None:
                    files_to_version.append(entry)
                elif skipped_key is not None:
                    skipped_files.append(skipped_key)

    # A version that names no file reverts to an empty file list. A version that names files of which
    # none was restored writes no version: the reserved number is released and the current version
    # stays as it is.
    if count_version_files(f.get('relativeKey') for f in target_files) and not count_version_files(
            f.get('relativeKey') for f in files_to_version):
        release_reserved_asset_version(databaseId, assetId, new_assetVersionId)
        not_restored = [key for key in skipped_files if not names_no_file(key)]
        named = ", ".join(not_restored[:MAX_REVERT_SKIPPED_FILES_NAMED])
        more = len(not_restored) - MAX_REVERT_SKIPPED_FILES_NAMED
        raise VAMSGeneralErrorResponse(
            f"No file of version {request_model.assetVersionId} could be restored, so no version was "
            f"created and the current version is unchanged. Files not restored: {named}"
            + (f" and {more} more" if more > 0 else ""))

    # Save file versions to DynamoDB
    if not save_asset_file_versions(databaseId, assetId, new_assetVersionId, files_to_version):
        raise VAMSGeneralErrorResponse("Failed to save file versions")

    # Revert metadata if requested (only for successfully reverted files)
    logger.info(f"Metadata revert requested: {request_model.revertMetadata}")
    if request_model.revertMetadata:
        logger.info(f"Starting metadata revert from version {request_model.assetVersionId} to new version {new_assetVersionId}")
        metadata_reverted = revert_asset_metadata_version(
            databaseId, assetId, request_model.assetVersionId, new_assetVersionId, files_to_version
        )
        if not metadata_reverted:
            logger.warning(f"Failed to revert metadata for version {request_model.assetVersionId}")
    else:
        logger.info(f"Metadata revert not requested, keeping current metadata")
    
    # Always save a snapshot of the current metadata state for the new version
    logger.info(f"Saving metadata snapshot for new version {new_assetVersionId}")
    metadata_saved = save_asset_metadata_version(databaseId, assetId, new_assetVersionId, files_to_version)
    if not metadata_saved:
        logger.warning(f"Failed to save metadata snapshot for reverted version {new_assetVersionId}")
    else:
        logger.info(f"Successfully saved metadata snapshot for reverted version {new_assetVersionId}")
    
    # Make the reserved version the asset's current version. The asset row records it, with the
    # new version as its latest change, in a targeted update.
    stamp_asset_version_provenance(asset, revert=True)
    finalize_asset_version(asset, new_assetVersionId, databaseId=databaseId)
    # The closing stamp is written: a later failure has nothing left to close
    progress['marked'] = False

    #Send email for asset version change
    send_subscription_email(databaseId, assetId)

    # The files the new version stores: one entry per version_entry_key, as save_asset_file_versions
    # writes them
    stored_file_count = count_version_files(f.get('relativeKey') for f in files_to_version)

    # Return response
    now = utc_now().isoformat()
    return AssetVersionOperationResponseModel(
        success=True,
        message=f"Successfully reverted to version {request_model.assetVersionId} with {stored_file_count} files",
        assetId=assetId,
        assetVersionId=new_assetVersionId,
        operation="revert",
        timestamp=now,
        skippedFiles=skipped_files if skipped_files else None
    )

def get_asset_versions(databaseId: str, assetId: str, query_params: Dict, 
                      claims_and_roles: Dict) -> AssetVersionsListResponseModel:
    """Get all versions for an asset with proper DynamoDB pagination
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        query_params: Query parameters for pagination (pageSize, startingToken)
        claims_and_roles: The claims and roles from the request
        
    Returns:
        AssetVersionsListResponseModel with versions list and optional NextToken
    """
    # Get asset and verify permissions. showArchived also resolves an archived asset, whose
    # versions stay keyed by its original database id.
    asset = get_asset_with_permissions(databaseId, assetId, "GET", claims_and_roles,
                                       include_archived=bool(query_params.get('showArchived', False)))
    
    # Build query parameters for DynamoDB using the table PK (databaseId:assetId is now the table PK)
    composite_key = f"{databaseId}:{assetId}"
    query_params_dict = {
        'TableName': asset_versions_table_name,
        'KeyConditionExpression': '#pk = :pk',
        'ExpressionAttributeNames': {
            '#pk': 'databaseId:assetId'
        },
        'ExpressionAttributeValues': {
            ':pk': {'S': composite_key}
        },
        'ScanIndexForward': False,  # Newest first
        'Limit': int(query_params.get('pageSize', 1000))
    }

    # Add ExclusiveStartKey if startingToken provided (decode base64)
    if query_params.get('startingToken'):
        try:
            decoded_token = base64.b64decode(query_params['startingToken']).decode('utf-8')
            query_params_dict['ExclusiveStartKey'] = json.loads(decoded_token)
        except (json.JSONDecodeError, base64.binascii.Error, UnicodeDecodeError) as e:
            logger.exception(f"Invalid startingToken format: {e}")
            raise VAMSGeneralErrorResponse("Invalid pagination token")

    response = dynamodb_client.query(**query_params_dict)
    
    # Check showArchived parameter
    show_archived = query_params.get('showArchived', False)

    # Process items
    items = response.get('Items', [])

    # One tally of the asset's file-version GSI covers every version on the page. It returns None
    # when the asset holds more file rows than the walk is bounded to read, in which case each
    # version's count is queried on its own below.
    file_counts = tally_asset_version_file_counts(databaseId, assetId) if items else {}

    authorized_versions = []
    deserializer = TypeDeserializer()
    for item in items:
        # Deserialize the item
        deserialized_item = {k: deserializer.deserialize(v) for k, v in item.items()}

        # Skip archived versions if showArchived is False
        if not show_archived and deserialized_item.get('isArchived', False):
            continue

        try:
            # Get file count for this version
            version_id = deserialized_item.get('assetVersionId')
            if file_counts is not None:
                file_count = file_counts.get(version_id, 0)
            else:
                file_count = get_asset_version_file_count(databaseId, assetId, version_id)

            # Build version display comment with alias if present
            version_alias = deserialized_item.get('versionAlias', '') or ''
            version_comment = deserialized_item.get('comment', '')

            # Create version item model
            version_item = AssetVersionListItemModel(
                Version=deserialized_item.get('assetVersionId', '0'),
                DateModified=deserialized_item.get('dateCreated', ''),
                Comment=version_comment,
                description=deserialized_item.get('description', ''),
                createdBy=deserialized_item.get('createdBy', SYSTEM_USER_ID),
                isCurrent=deserialized_item.get('isCurrentVersion', False),
                fileCount=file_count,
                versionAlias=version_alias if version_alias else None,
                isArchived=deserialized_item.get('isArchived', False),
                assetId=deserialized_item.get('assetId', assetId),
                databaseId=deserialized_item.get('databaseId', databaseId)
            )
            authorized_versions.append(version_item)
        except Exception as e:
            logger.warning(f"Error creating version item model for version {deserialized_item.get('assetVersionId', 'unknown')}: {e}")
            # Skip invalid versions
            continue
    
    # Sort by DateModified descending (newest first)
    authorized_versions.sort(
        key=lambda v: v.DateModified if v.DateModified else '',
        reverse=True
    )

    # Determine NextToken from LastEvaluatedKey (base64 encoded)
    next_token = None
    if 'LastEvaluatedKey' in response:
        json_str = json.dumps(response['LastEvaluatedKey'])
        next_token = base64.b64encode(json_str.encode('utf-8')).decode('utf-8')

    # Return response model
    return AssetVersionsListResponseModel(
        versions=authorized_versions,
        NextToken=next_token
    )

def get_asset_version_details(databaseId: str, assetId: str, request_model: GetAssetVersionRequestModel, 
                             claims_and_roles: Dict) -> AssetVersionResponseModel:
    """Get details for a specific asset version
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        request_model: The request model with version details
        claims_and_roles: The claims and roles from the request
        
    Returns:
        AssetVersionResponseModel with the version details
    """
    # Get asset and verify permissions
    asset = get_asset_with_permissions(databaseId, assetId, "GET", claims_and_roles,
                                       include_archived=bool(request_model.showArchived))
    
    # Get version information from asset
    version_info = None
    version_id = request_model.assetVersionId
    
    # Try to get from new asset versions table
    version_metadata = get_asset_version_metadata(databaseId, assetId, version_id)
    if version_metadata:
        version_info = {
            'Version': version_metadata.get('assetVersionId', version_id),
            'DateModified': version_metadata.get('dateCreated', ''),
            'Comment': version_metadata.get('comment', ''),
            'description': version_metadata.get('description', ''),
            'createdBy': version_metadata.get('createdBy', SYSTEM_USER_ID)
        }
    
    if not version_info:
        raise VAMSGeneralErrorResponse("Version not found")
    
    # Get file versions from DynamoDB
    file_versions = get_asset_file_versions(databaseId, assetId, version_id)
    
    if not file_versions:
        # For asset versions that might not have entries in the file versions table
        file_versions = {'files': []}
    
    # Get asset location for checking file existence
    bucket, prefix = get_asset_s3_location(asset)
    
    # Resolve every file's existence and archive state from ONE paginated
    # list_object_versions walk of the asset prefix rather than two head_object calls
    # per file. The listing carries each version's id plus IsLatest inline, so both
    # answers are derived in memory:
    #   - a snapshot version still exists if its versionId appears in the listing
    #     (as a content version or a delete marker)
    #   - the key's current state is archived when its IsLatest entry is a delete marker
    # This turns 2N sequential S3 calls into a single listing, which is what kept this
    # endpoint inside the API timeout on assets with many files.
    # A snapshot taken before nested assets were left out can name a nested asset's files; they are not shown
    nested = nested_locations_for(asset, bucket, prefix)
    snapshot_files = [file for file in file_versions.get('files', [])
                      if not nested or nested.keep(object_key_for_path(prefix, file.get('relativeKey', '')) or '')]
    existing_version_ids = set()
    archived_keys = set()

    if snapshot_files:
        # Under the location without a stored leading '/', where the version's files are (#2240)
        versions_data = list_all_object_versions(bucket, normalize_location(prefix), client=s3_client)
        for version in versions_data.get('Versions', []):
            existing_version_ids.add(version.get('VersionId'))
        for marker in versions_data.get('DeleteMarkers', []):
            # A delete marker is itself a version, so a snapshot entry pointing at one
            # has not been permanently deleted.
            existing_version_ids.add(marker.get('VersionId'))
            if marker.get('IsLatest'):
                archived_keys.add(marker['Key'])

    # Format response
    files = []
    for file in snapshot_files:
        # Construct full S3 key
        full_key = object_key_for_path(prefix, file['relativeKey'])

        files.append(AssetVersionFileModel(
            relativeKey=file['relativeKey'],
            versionId=file['versionId'],
            isPermanentlyDeleted=file['versionId'] not in existing_version_ids,
            isLatestVersionArchived=full_key in archived_keys,
            size=file.get('size'),
            lastModified=file.get('lastModified'),
            etag=file.get('etag')
        ))

    # Get versioned metadata
    versioned_metadata = get_asset_metadata_version(databaseId, assetId, version_id)
    
    # Return response
    return AssetVersionResponseModel(
        assetId=assetId,
        assetVersionId=version_id,
        databaseId=databaseId,
        dateCreated=version_info.get('DateModified', ''),
        comment=version_info.get('Comment', ''),
        files=files,
        createdBy=version_info.get('createdBy'),
        versionedMetadata=versioned_metadata
    )

#######################
# API Route Handlers
#######################


def _version_count(response):
    """The number of versions a listing returned (a count, never the versions)."""
    for field in ("versions", "Items", "items"):
        value = getattr(response, field, None)
        if isinstance(value, list):
            return len(value)
    return None


def handle_create_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /createVersion requests
    
    Args:
        event: The API Gateway event
        context: The Lambda context
        
    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()
        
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
        
        # Parse request model
        request_model = parse(body, model=CreateAssetVersionRequestModel)
        
        # Process request
        response = create_asset_version(
            path_params['databaseId'],
            path_params['assetId'],
            request_model,
            claims_and_roles
        )
        
        log_action(event, "assetVersionCreate", database_id=path_params['databaseId'],
                   asset_id=path_params['assetId'], assetVersionId=response.assetVersionId,
                   file_count=len(request_model.files) if request_model.files is not None else None,
                   changes={field: value for field, value in request_model.dict(exclude_none=True).items()
                            if field != "files"})
        return success(body=response.dict())
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)

def handle_revert_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /revertVersion/{assetVersionId} requests
    
    Args:
        event: The API Gateway event
        context: The Lambda context
        
    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()
        
        # Get path parameters
        path_params = event.get('pathParameters', {})
        if 'databaseId' not in path_params:
            return validation_error(body={'message': "No database ID in API Call"}, event=event)
        
        if 'assetId' not in path_params:
            return validation_error(body={'message': "No asset ID in API Call"}, event=event)
            
        if 'assetVersionId' not in path_params:
            return validation_error(body={'message': "No asset version ID in API Call"}, event=event)
        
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
            'assetVersionId': {
                'value': path_params['assetVersionId'],
                'validator': 'NUMBER'
            },
        })
        
        if not valid:
            return validation_error(body={'message': message}, event=event)
        
        # Get request body for optional comment
        body = {}
        if event.get('body'):
            # Parse request body with enhanced error handling
            body = event.get('body')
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
        
        # Create request model with assetVersionId from path parameter and body fields
        request_model = RevertAssetVersionRequestModel(
            assetVersionId=path_params['assetVersionId'],
            comment=body.get('comment'),
            revertMetadata=body.get('revertMetadata', False)
        )

        # A revert that restores metadata removes metadata keys: the asset metadata route's DELETE is
        # needed too. The same route check decides it (and records the denial). The file metadata route's
        # DELETE is checked once the version's files are read, before any write.
        if request_model.revertMetadata:
            metadata_event = metadata_route_event(
                event, API_ASSET_METADATA, path_params['databaseId'], path_params['assetId'])
            if not CasbinEnforcer(claims_and_roles).enforceAPI(metadata_event, 'DELETE'):
                return authorization_error(event=event)
        
        logger.info(f"Parsed request model - revertMetadata: {request_model.revertMetadata}, comment provided: {bool(request_model.comment)}")
        
        # Process request
        response = revert_asset_version(
            path_params['databaseId'],
            path_params['assetId'],
            request_model,
            claims_and_roles,
            event=event
        )
        
        log_action(event, "assetVersionRevert", database_id=path_params['databaseId'],
                   asset_id=path_params['assetId'], assetVersionId=response.assetVersionId,
                   changes=request_model.dict(exclude_none=True))
        return success(body=response.dict())
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)

def handle_get_versions(event, context) -> APIGatewayProxyResponseV2:
    """Handle GET /getVersions requests
    
    Args:
        event: The API Gateway event
        context: The Lambda context
        
    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()
        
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
        
        # Get query parameters
        query_params = event.get('queryStringParameters', {}) or {}
        
        # Parse request model
        request_model = parse(query_params, model=GetAssetVersionsRequestModel)
        
        # Process request
        response = get_asset_versions(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.dict(),
            claims_and_roles
        )
        
        log_action(event, "assetVersionList", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   item_count=_version_count(response),
                   request_parameters=request_model.dict(exclude_none=True))
        return success(body=response.dict())
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except VAMSAssetNotFoundResponse:
        return general_error(status_code=404, body={'message': 'Asset not found'}, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)

def handle_get_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle GET /getVersion/{assetVersionId} requests
    
    Args:
        event: The API Gateway event
        context: The Lambda context
        
    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()
        
        # Get path parameters
        path_params = event.get('pathParameters', {})
        if 'databaseId' not in path_params:
            return validation_error(body={'message': "No database ID in API Call"}, event=event)
        
        if 'assetId' not in path_params:
            return validation_error(body={'message': "No asset ID in API Call"}, event=event)
            
        if 'assetVersionId' not in path_params:
            return validation_error(body={'message': "No asset version ID in API Call"}, event=event)
        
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
        
        show_archived = parse_show_archived(event.get('queryStringParameters') or {})
        if show_archived is None:
            return validation_error(body={'message': SHOW_ARCHIVED_INVALID_MESSAGE}, event=event)

        # Create request model with assetVersionId from path parameter
        request_model = GetAssetVersionRequestModel(assetVersionId=path_params['assetVersionId'],
                                                    showArchived=show_archived)
        
        # Process request
        response = get_asset_version_details(
            path_params['databaseId'],
            path_params['assetId'],
            request_model,
            claims_and_roles
        )
        
        log_action(event, "assetVersionGet", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   assetVersionId=request_model.assetVersionId,
                   request_parameters={"showArchived": request_model.showArchived})
        return success(body=response.dict())
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except VAMSAssetNotFoundResponse:
        return general_error(status_code=404, body={'message': 'Asset not found'}, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)

def handle_update_asset_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle PUT /assetversions/{assetVersionId} requests to update comment and/or alias

    Args:
        event: The API Gateway event
        context: The Lambda context

    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)

        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        # Get path parameters
        path_params = event.get('pathParameters', {})
        if 'databaseId' not in path_params:
            return validation_error(body={'message': "No database ID in API Call"}, event=event)

        if 'assetId' not in path_params:
            return validation_error(body={'message': "No asset ID in API Call"}, event=event)

        if 'assetVersionId' not in path_params:
            return validation_error(body={'message': "No asset version ID in API Call"}, event=event)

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
            'assetVersionId': {
                'value': path_params['assetVersionId'],
                'validator': 'NUMBER'
            },
        })

        if not valid:
            return validation_error(body={'message': message}, event=event)

        databaseId = path_params['databaseId']
        assetId = path_params['assetId']
        assetVersionId = path_params['assetVersionId']

        # Get asset and verify object-level permissions
        asset = get_asset_with_permissions(databaseId, assetId, "PUT", claims_and_roles)

        # Verify version exists
        validate_asset_version_exists(databaseId, assetId, assetVersionId)

        # Parse request body
        body = event.get('body')
        if not body:
            return validation_error(body={'message': "Request body is required"}, event=event)

        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError as e:
                logger.exception(f"Invalid JSON in request body: {e}")
                return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
        elif not isinstance(body, dict):
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)

        # Parse with Pydantic model
        request_model = parse(body, model=UpdateAssetVersionRequestModel)

        # Build update expression
        # comment: only included if provided (non-None, non-empty enforced by model)
        # versionAlias: included if provided (empty string allowed to clear alias)
        update_fields = {}
        if request_model.comment is not None:
            update_fields['comment'] = request_model.comment
        if request_model.versionAlias is not None:
            update_fields['versionAlias'] = request_model.versionAlias

        # Update DynamoDB
        keys_map, values_map, expr = to_update_expr(update_fields)
        asset_versions_table.update_item(
            Key={
                'databaseId:assetId': f"{databaseId}:{assetId}",
                'assetVersionId': assetVersionId
            },
            UpdateExpression=expr,
            ExpressionAttributeNames=keys_map,
            ExpressionAttributeValues=values_map
        )

        log_action(event, "assetVersionUpdate", database_id=databaseId, asset_id=assetId,
                   assetVersionId=assetVersionId, changes=update_fields)

        now = utc_now().isoformat()
        return success(body=AssetVersionOperationResponseModel(
            success=True,
            message=f"Successfully updated version {assetVersionId}",
            assetId=assetId,
            assetVersionId=assetVersionId,
            operation="update",
            timestamp=now
        ).dict())

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)


def handle_archive_asset_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST .../assetversions/{assetVersionId}/archive requests

    Args:
        event: The API Gateway event
        context: The Lambda context

    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)

        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        # Get path parameters
        path_params = event.get('pathParameters', {})
        if 'databaseId' not in path_params:
            return validation_error(body={'message': "No database ID in API Call"}, event=event)

        if 'assetId' not in path_params:
            return validation_error(body={'message': "No asset ID in API Call"}, event=event)

        if 'assetVersionId' not in path_params:
            return validation_error(body={'message': "No asset version ID in API Call"}, event=event)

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
            'assetVersionId': {
                'value': path_params['assetVersionId'],
                'validator': 'NUMBER'
            },
        })

        if not valid:
            return validation_error(body={'message': message}, event=event)

        databaseId = path_params['databaseId']
        assetId = path_params['assetId']
        assetVersionId = path_params['assetVersionId']

        # Get asset and verify object-level permissions
        asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)

        # Verify version exists
        validate_asset_version_exists(databaseId, assetId, assetVersionId)

        # Check that the version is NOT the current version
        current_version_id = asset.get('currentVersionId')
        if current_version_id and str(current_version_id) == str(assetVersionId):
            return validation_error(
                body={'message': "Cannot archive the current version. Set a different version as current first."},
                event=event
            )

        # Set isArchived to True in DynamoDB
        asset_versions_table.update_item(
            Key={
                'databaseId:assetId': f"{databaseId}:{assetId}",
                'assetVersionId': assetVersionId
            },
            UpdateExpression='SET isArchived = :archived',
            ExpressionAttributeValues={
                ':archived': True
            }
        )

        log_action(event, "assetVersionArchive", database_id=databaseId, asset_id=assetId,
                   assetVersionId=assetVersionId, changes={"isArchived": True})

        now = utc_now().isoformat()
        return success(body=AssetVersionOperationResponseModel(
            success=True,
            message=f"Successfully archived version {assetVersionId}",
            assetId=assetId,
            assetVersionId=assetVersionId,
            operation="archive",
            timestamp=now
        ).dict())

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)


def handle_unarchive_asset_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST .../assetversions/{assetVersionId}/unarchive requests

    Args:
        event: The API Gateway event
        context: The Lambda context

    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    try:
        # Get claims and roles
        claims_and_roles = request_to_claims(event)

        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        # Get path parameters
        path_params = event.get('pathParameters', {})
        if 'databaseId' not in path_params:
            return validation_error(body={'message': "No database ID in API Call"}, event=event)

        if 'assetId' not in path_params:
            return validation_error(body={'message': "No asset ID in API Call"}, event=event)

        if 'assetVersionId' not in path_params:
            return validation_error(body={'message': "No asset version ID in API Call"}, event=event)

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
            'assetVersionId': {
                'value': path_params['assetVersionId'],
                'validator': 'NUMBER'
            },
        })

        if not valid:
            return validation_error(body={'message': message}, event=event)

        databaseId = path_params['databaseId']
        assetId = path_params['assetId']
        assetVersionId = path_params['assetVersionId']

        # Get asset and verify object-level permissions
        asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)

        # Verify version exists
        validate_asset_version_exists(databaseId, assetId, assetVersionId)

        # Set isArchived to False in DynamoDB
        asset_versions_table.update_item(
            Key={
                'databaseId:assetId': f"{databaseId}:{assetId}",
                'assetVersionId': assetVersionId
            },
            UpdateExpression='SET isArchived = :archived',
            ExpressionAttributeValues={
                ':archived': False
            }
        )

        log_action(event, "assetVersionUnarchive", database_id=databaseId, asset_id=assetId,
                   assetVersionId=assetVersionId, changes={"isArchived": False})

        now = utc_now().isoformat()
        return success(body=AssetVersionOperationResponseModel(
            success=True,
            message=f"Successfully unarchived version {assetVersionId}",
            assetId=assetId,
            assetVersionId=assetVersionId,
            operation="unarchive",
            timestamp=now
        ).dict())

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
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
    """Lambda handler for asset version operations
    
    Args:
        event: The API Gateway event
        context: The Lambda context
        
    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    
    try:
        # Get API path and method
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']
        
        # Log incoming request
        logger.info(f"Asset versions lambda handler invoked: {method} {path}")
        logger.debug(f"Event: {event_log_summary(event)}")
        
        # Route to appropriate handler based on the master API route definitions
        if method == 'POST' and API_CREATE_ASSET_VERSION.matches(path):
            return handle_create_version(event, context)
        elif method == 'POST' and API_REVERT_ASSET_VERSION.matches(path):
            return handle_revert_version(event, context)
        elif method == 'POST' and API_ASSET_VERSION_ARCHIVE.matches(path):
            return handle_archive_asset_version(event, context)
        elif method == 'POST' and API_ASSET_VERSION_UNARCHIVE.matches(path):
            return handle_unarchive_asset_version(event, context)
        elif method == 'PUT' and API_ASSET_VERSION_BY_ID.matches(path):
            return handle_update_asset_version(event, context)
        elif method == 'GET' and API_GET_ASSET_VERSIONS.matches(path):
            return handle_get_versions(event, context)
        elif method == 'GET' and API_GET_ASSET_VERSION.matches(path):
            return handle_get_version(event, context)
        else:
            return validation_error(body={'message': "Invalid API path or method"}, event=event)
    
    except Exception as e:
        logger.exception(f"Unhandled error in lambda_handler: {e}")
        return internal_error(event=event)