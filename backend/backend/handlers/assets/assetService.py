# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from common.timestamps import utc_now
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.apiRoutes import API_ARCHIVE_ASSET, API_UNARCHIVE_ASSET, API_DELETE_ASSET
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from handlers.assets.assetCount import update_asset_count
from handlers.assets.assetFiles import (
    delete_s3_prefix_all_versions, aux_bucket_asset_file_base, S3PrefixDeleteIncomplete,
    delete_files_metadata, delete_file_version_records, delete_auxiliary_files_of_keys,
    record_invocation_context,
)
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action
from common.dynamodb import validate_pagination_info, to_update_expr, query_all_items, batch_get_items, BATCH_GET_CHUNK_SIZE, get_asset_record, asset_authorization_object, ARCHIVED_ASSET_DATABASE_SUFFIX
from common.commentSubscriptionKeys import COMMENT_PARTITION_KEY, COMMENT_SORT_KEY, comment_partition, subscription_key
from common.s3 import is_object_version_archived, list_all_object_versions, region_routing_s3_client, bucket_region_fields
from common.s3MetadataKeys import (
    VAMS_CHANGE_SOURCE_ASSET_ARCHIVE,
    VAMS_CHANGE_SOURCE_ASSET_UNARCHIVE,
    normalize_history_file_path,
)
from common.assetProvenance import asset_edit_provenance
from common.auxBaseCollisions import assert_no_cross_bucket_aux_overlap
from common.assetLocations import (
    UNARCHIVE_LOCATION_IN_USE_REFUSAL, NestedLocations, contains, fill_location_attributes, held_objects,
    is_folder_location, normalize_base_prefix, normalize_location, relative_path_in, unarchive_conflicts,
)
from common.assetLocationConversion import (
    MOVE_PENDING_REFUSAL, MovedVersionsDeleteIncomplete, delete_moved_source_versions, is_pending_move,
)
from common.fileAttribution import nested_locations_of_asset
from common import zipDownloads as zd
from common.pagingToken import (
    bind_request,
    issue_token,
    read_token,
    InvalidPagingTokenError,
    PagingTokenUnavailableError,
)
from common.assetHistory import (
    CHANGE_SOURCE_EDIT,
    CHANGE_SOURCE_ARCHIVE,
    CHANGE_SOURCE_UNARCHIVE,
    CHANGE_SOURCE_PERMANENT_DELETE,
    build_asset_snapshot,
    write_asset_history_record,
)
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.bucketRegistrations import bucket_status, require_connected
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, VAMSAssetNotFoundResponse, validation_error_message
from models.assetsV3 import (
    GetAssetRequestModel, GetAssetsRequestModel, UpdateAssetRequestModel,
    ArchiveAssetRequestModel, UnarchiveAssetRequestModel, DeleteAssetRequestModel, 
    AssetResponseModel, AssetOperationResponseModel, CurrentVersionModel, 
    AssetLocationModel, AssetPreviewLocationModel
)
from common.constants import SYSTEM_USER_ID

# Configure AWS clients with retry configuration
region = os.environ.get('AWS_REGION', 'us-east-1')
#lambda_client = boto3.client('lambda')
# Standardized retry configuration for all AWS clients
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
dynamodb_client = boto3.client('dynamodb', config=retry_config)
lambda_client = boto3.client('lambda', config=retry_config)
sns_client = boto3.client('sns', config=retry_config)
sqs_client = boto3.client('sqs', config=retry_config)
s3 = region_routing_s3_client()
logger = safeLogger(service_name="AssetService")

# Worker pool size for per-object S3 operations (archive/unarchive loops);
# bounds Lambda concurrency and matches the S3 client connection pool
MAX_PARALLEL_S3_WORKERS = 10

# Global variables for claims and roles
claims_and_roles = {}

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name, get_bucket_name
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_database = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    db_database = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    s3_assetAuxiliary_bucket = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)
    try:
        asset_upload_table_name = get_table_name(ResourceKeys.ASSET_UPLOADS_STORAGE_TABLE)
    except Exception:
        asset_upload_table_name = None
    try:
        asset_links_table_name = get_table_name(ResourceKeys.ASSET_LINKS_STORAGE_TABLE_V2)
    except Exception:
        asset_links_table_name = None
    try:
        asset_links_metadata_table_name = get_table_name(ResourceKeys.ASSET_LINKS_METADATA_STORAGE_TABLE)
    except Exception:
        asset_links_metadata_table_name = None
    try:
        asset_file_metadata_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    except Exception:
        asset_file_metadata_table_name = None
    try:
        file_attribute_table_name = get_table_name(ResourceKeys.FILE_ATTRIBUTE_STORAGE_TABLE)
    except Exception:
        file_attribute_table_name = None
    try:
        asset_versions_table_name = get_table_name(ResourceKeys.ASSET_VERSIONS_STORAGE_TABLE)
    except Exception:
        asset_versions_table_name = None
    try:
        asset_versions_files_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSIONS_STORAGE_TABLE)
    except Exception:
        asset_versions_files_table_name = None
    try:
        asset_file_metadata_versions_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_VERSIONS_STORAGE_TABLE)
    except Exception:
        asset_file_metadata_versions_table_name = None
    try:
        comment_table_name = get_table_name(ResourceKeys.COMMENT_STORAGE_TABLE)
    except Exception:
        comment_table_name = None
    try:
        asset_file_version_history_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE)
    except Exception:
        asset_file_version_history_table_name = None
    subscription_table_name = get_table_name(ResourceKeys.SUBSCRIPTIONS_STORAGE_TABLE)
    zip_download_requests_table_name = get_table_name(ResourceKeys.ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE)
    send_email_function_name = os.environ["SEND_EMAIL_FUNCTION_NAME"]
    
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# Initialize DynamoDB tables
buckets_table = dynamodb.Table(s3_asset_buckets_table)
asset_table = dynamodb.Table(asset_database)
db_table = dynamodb.Table(db_database)
asset_upload_table = dynamodb.Table(asset_upload_table_name) if asset_upload_table_name else None
asset_links_table = dynamodb.Table(asset_links_table_name) if asset_links_table_name else None
asset_links_metadata_table = dynamodb.Table(asset_links_metadata_table_name) if asset_links_metadata_table_name else None
asset_file_metadata_table = dynamodb.Table(asset_file_metadata_table_name) if asset_file_metadata_table_name else None
file_attribute_table = dynamodb.Table(file_attribute_table_name) if file_attribute_table_name else None
versions_table = dynamodb.Table(asset_versions_table_name) if asset_versions_table_name else None
comment_table = dynamodb.Table(comment_table_name) if comment_table_name else None
asset_versions_files_table = dynamodb.Table(asset_versions_files_table_name) if asset_versions_files_table_name else None
asset_file_metadata_versions_table = dynamodb.Table(asset_file_metadata_versions_table_name) if asset_file_metadata_versions_table_name else None
subscription_table = dynamodb.Table(subscription_table_name) if subscription_table_name else None
asset_file_version_history_table = dynamodb.Table(asset_file_version_history_table_name) if asset_file_version_history_table_name else None
zip_download_requests_table = dynamodb.Table(zip_download_requests_table_name)


class AuthorizationDenied(Exception):
    """Object-level authorization refused the caller.

    Raised rather than returned so a business-logic function has one return type -- its
    response model -- and a denial cannot be mistaken for data by its caller. Translated to
    authorization_error() by the request handler.
    """


#######################
# Version Functions
#######################

def get_default_bucket_details(bucketId, allow_disconnected=False):
    """Get default S3 bucket details from database default bucket DynamoDB.

    Raises BucketNotConnectedError (409) when the registration is not connected, unless `allow_disconnected`
    (the record-only answers: asset get and list, which report `bucketStatus` instead). The returned details
    carry `bucketStatus`."""
    try:

        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(bucketId),
            Limit=1
        )
        # Use the first item from the query results
        bucket = bucket_response.get("Items", [{}])[0] if bucket_response.get("Items") else {}
        if not allow_disconnected:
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
            'bucketStatus': bucket_status(bucket),
            **bucket_region_fields(bucket)
        }
    except BucketNotConnectedError:
        raise
    except Exception as e:
        logger.exception(f"Error getting bucket details: {e}")
        raise VAMSGeneralErrorResponse(f"Error getting bucket details.")

def get_asset_bucket_details(asset, allow_disconnected=False):
    """Get bucket details for an asset record, validating the record carries a bucketId"""
    bucket_id = asset.get('bucketId')
    if not bucket_id:
        logger.error(f"Asset record {asset.get('databaseId')}:{asset.get('assetId')} is missing bucketId")
        raise VAMSGeneralErrorResponse("Asset record is invalid (missing bucket details).")
    return get_default_bucket_details(bucket_id, allow_disconnected=allow_disconnected)

def enrich_asset_listing_page(items):
    """Attach version information and bucketName to one page of listed asset records.

    Version rows are read with BatchGetItem (one call per 100 assets, through the shared
    common.dynamodb.batch_get_items) and bucket details are resolved once per distinct bucketId for
    the page, so a page costs a handful of reads rather than two per asset. Each returned record is
    identical to what the per-asset enhance_asset_with_version_info + get_default_bucket_details pair
    produces. Records without a bucketId are skipped so one malformed item cannot fail the whole
    listing, and a record whose bucket cannot be read is listed with bucketName None.

    Args:
        items: Asset dictionaries for the page, in response order

    Returns:
        Enriched asset copies, in the same order, minus skipped records
    """
    listed_items = []
    for item in items:
        if not item.get('bucketId'):
            logger.error(f"Skipping asset record with missing bucketId: "
                         f"{item.get('databaseId')}:{item.get('assetId')}")
            continue
        listed_items.append(item)

    enhanced_items = enhance_assets_with_version_info(listed_items)

    # Per-request memo: a page typically spans one or two buckets. A bucketId whose bucket record
    # cannot be read is memoized as None, and its assets are listed with a null bucketName.
    bucket_details_by_id = {}
    for enhanced_item in enhanced_items:
        bucket_id = enhanced_item['bucketId']
        if bucket_id not in bucket_details_by_id:
            try:
                bucket_details_by_id[bucket_id] = get_default_bucket_details(bucket_id, allow_disconnected=True)
            except VAMSGeneralErrorResponse:
                logger.error(f"Bucket details unavailable for bucketId {bucket_id}; "
                             f"its assets are listed without a bucketName")
                bucket_details_by_id[bucket_id] = None
        bucket_details = bucket_details_by_id[bucket_id]
        enhanced_item["bucketName"] = bucket_details['bucketName'] if bucket_details else None
        # Where the asset's registration stands ("active" or "disconnected"), from the row read above
        if bucket_details:
            enhanced_item["bucketStatus"] = bucket_details.get('bucketStatus')

    return enhanced_items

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

def _current_version_key(asset):
    """Primary key of the asset's current-version row in the versions table.

    An archived record is stored under "<databaseId>#deleted" while its versions stay keyed by
    the original database id, so the suffix is removed from the key.
    """
    database_id = str(asset['databaseId'])
    while database_id.endswith(ARCHIVED_ASSET_DATABASE_SUFFIX):
        database_id = database_id[:-len(ARCHIVED_ASSET_DATABASE_SUFFIX)]
    return {
        'databaseId:assetId': f"{database_id}:{asset['assetId']}",
        'assetVersionId': asset['currentVersionId']
    }

def _current_version_from_row(version_item):
    """Build the CurrentVersionModel an asset response carries from one versions-table row"""
    return CurrentVersionModel(
        Version=version_item.get('assetVersionId', '0'),
        DateModified=version_item.get('dateCreated', ''),
        Comment=version_item.get('comment', ''),
        description=version_item.get('description', ''),
        createdBy=version_item.get('createdBy', SYSTEM_USER_ID),
        # A version without an alias is stored with '' and reported as null
        versionAlias=version_item.get('versionAlias') or None
    )

def get_current_version_info(asset):
    """Get current version information from asset versions table
    
    Args:
        asset: The asset dictionary
        
    Returns:
        CurrentVersionModel instance or None
    """
    if not asset or 'currentVersionId' not in asset:
        return None
    
    try:
        response = versions_table.get_item(Key=_current_version_key(asset))
        
        if 'Item' in response:
            return _current_version_from_row(response['Item'])
    except Exception as e:
        logger.exception(f"Error fetching current version from versions table: {e}")
    
    return None

def enhance_assets_with_version_info(assets):
    """Batched counterpart of enhance_asset_with_version_info for one listing page.

    Reads every asset's current-version row through the shared common.dynamodb.batch_get_items
    instead of one get_item per asset, calling it once per BATCH_GET_CHUNK_SIZE slice of the keys;
    the helper owns the UnprocessedKeys re-requests. Each enhanced copy is identical to what
    enhance_asset_with_version_info would return for that asset: a key the batch could not resolve
    falls back to the per-item read, and an asset without a currentVersionId (or whose version row
    does not exist) carries no currentVersion. The batch path never raises -- a failed call sends
    only its own chunk's keys to per-item reads, and the other chunks keep their batched rows.

    Args:
        assets: Asset dictionaries, in response order

    Returns:
        List of enhanced asset copies, in the same order as `assets`
    """
    # Only a truthy currentVersionId is batched: BatchGetItem rejects the whole chunk when any key
    # carries an empty or null attribute, so a falsy value takes the per-item read instead
    keyed = {}
    for asset in assets:
        if asset and asset.get('currentVersionId'):
            key = _current_version_key(asset)
            keyed.setdefault((key['databaseId:assetId'], key['assetVersionId']), key)

    versions_by_key = {}
    if keyed and asset_versions_table_name:
        # (rows, unresolved): a key absent from both is a row that does not exist, a key in
        # `unresolved` is a read that did not complete -- only the latter takes the per-item read
        all_keys = list(keyed.values())
        rows, unresolved = [], []
        for start in range(0, len(all_keys), BATCH_GET_CHUNK_SIZE):
            chunk = all_keys[start:start + BATCH_GET_CHUNK_SIZE]
            try:
                chunk_rows, chunk_unresolved = batch_get_items(dynamodb, asset_versions_table_name, chunk)
            except Exception as e:
                logger.warning(f"Batch read of {len(chunk)} asset versions failed "
                               f"(falling back to per-item reads for that chunk): {e}")
                chunk_rows, chunk_unresolved = [], chunk
            rows.extend(chunk_rows)
            unresolved.extend(chunk_unresolved)
        if unresolved:
            logger.info(f"Batch read of asset versions left {len(unresolved)} keys unprocessed; "
                        f"reading them individually")
        for row in rows:
            row_key = (row.get('databaseId:assetId'), row.get('assetVersionId'))
            try:
                versions_by_key[row_key] = _current_version_from_row(row)
            except Exception as e:
                # Same outcome as the per-item read: a row that cannot be modelled carries no version
                logger.exception(f"Error fetching current version from versions table: {e}")
        unresolved_keys = {(key['databaseId:assetId'], key['assetVersionId']) for key in unresolved}
    else:
        unresolved_keys = set(keyed)

    enhanced_assets = []
    for asset in assets:
        if not asset:
            enhanced_assets.append(asset)
            continue
        enhanced_asset = asset.copy()
        if 'currentVersionId' in asset:
            key = _current_version_key(asset)
            key_tuple = (key['databaseId:assetId'], key['assetVersionId'])
            if key_tuple not in keyed or key_tuple in unresolved_keys:
                # Never batched (falsy id) or left unresolved by the batch: the per-item read
                current_version = get_current_version_info(asset)
            else:
                current_version = versions_by_key.get(key_tuple)
            if current_version:
                enhanced_asset['currentVersion'] = current_version
        enhanced_assets.append(enhanced_asset)
    return enhanced_assets

def format_asset_response(record):
    """The response body for one enriched asset record.

    The record is validated as an AssetResponseModel. A stored record without a description or an
    isDistributable flag gets '' and False. A record that still does not validate is returned at the
    top level as stored, without its object__type and with currentVersion as a plain dictionary, so
    it serializes like a validated one.
    """
    try:
        return AssetResponseModel(**record).dict()
    except ValidationError:
        pass
    normalized = {k: v for k, v in record.items() if k != 'object__type'}
    if normalized.get('description') is None:
        normalized['description'] = ''
    if normalized.get('isDistributable') is None:
        normalized['isDistributable'] = False
    if isinstance(normalized.get('currentVersion'), CurrentVersionModel):
        normalized['currentVersion'] = normalized['currentVersion'].dict()
    try:
        return AssetResponseModel(**normalized).dict()
    except ValidationError as v:
        logger.warning(f"Asset {normalized.get('databaseId')}:{normalized.get('assetId')} does not match "
                       f"the response model, returned as stored: {v}")
        return normalized

def enhance_asset_with_version_info(asset):
    """Enhance asset with version information from versions table
    
    Args:
        asset: The asset dictionary
        
    Returns:
        Enhanced asset dictionary with version information and proper location models
    """
    if not asset:
        return asset
    
    enhanced_asset = asset.copy()
    
    # Get current version info
    current_version = get_current_version_info(asset)
    if current_version:
        enhanced_asset['currentVersion'] = current_version
    
    return enhanced_asset

#######################
# Utility Functions
#######################

def is_file_archived(bucket, key, version_id=None):
    """Determine if file is archived based on S3 delete markers.

    Delegates to the shared head_object-based helper, which is O(1) per check
    regardless of how many versions the key has.
    """
    return is_object_version_archived(bucket, key, version_id, client=s3)

def mark_file_as_archived(key, bucket):
    """Mark an S3 object as archived by creating a delete marker
    
    Args:
        key: The S3 object key
        bucket: The S3 bucket name (optional, defaults to asset_bucket_name_default)
        
    Returns:
        The S3 response
    """
    # Use provided bucket or fall back to default
    
    # Delete the object to create a delete marker (archives it in versioned bucket)
    return s3.delete_object(
        Bucket=bucket,
        Key=key
    )

def nested_locations_for(asset, bucket_name):
    """The stored locations of other assets nested in this asset's location, read for an archive, unarchive
    or permanent delete of the asset (``fileAttribution.nested_locations_of_asset``, destructive): the files
    they hold belong to those assets and are left alone."""
    return nested_locations_of_asset(asset_table, buckets_table, asset, bucket_name, destructive=True,
                                     asset_table_name=asset_database)


# The answer to an archive, unarchive or permanent delete of an asset whose stored location is not valid.
# Generic: it names no key or bucket.
INVALID_ASSET_LOCATION_MESSAGE = ("The asset's storage location is not valid, so its files cannot be changed. "
                                  "Nothing was changed.")


def stored_location_model(location, model_cls, database_id=None, asset_id=None):
    """The validated `model_cls` (AssetLocationModel or AssetPreviewLocationModel) of a stored location.

    None when the asset has no such location: the attribute is absent or null, or its `Key` is absent, null
    or empty (earlier releases stored `{"Key": ""}` for an asset without a preview). A non-empty key the model
    refuses, or a value that is not a location at all, raises VAMSGeneralErrorResponse, so the route answers
    an error with nothing changed instead of reporting success with the files left as they were.
    `database_id` and `asset_id` name the asset in the refusal's log line.
    """
    if location is None or isinstance(location, model_cls):
        return location
    owner = f"asset {database_id}:{asset_id}" if (database_id or asset_id) else "asset"
    if isinstance(location, dict):
        if not location.get('Key'):
            return None
        try:
            return model_cls(**location)
        except ValidationError as e:
            logger.error(f"Stored {model_cls.__name__} of {owner} is not valid: {e}")
            raise VAMSGeneralErrorResponse(INVALID_ASSET_LOCATION_MESSAGE)
    logger.error(f"Stored {model_cls.__name__} of {owner} is a {type(location).__name__}, not a location")
    raise VAMSGeneralErrorResponse(INVALID_ASSET_LOCATION_MESSAGE)


def delete_assetAuxiliary_files(databaseId, assetLocation, nested: NestedLocations = None):
    """Delete auxiliary files for an asset

    Args:
        databaseId: The database ID owning the asset
        assetLocation: The asset location object with Key (dict or AssetLocationModel)
        nested: The locations of other assets nested in the asset's location; their auxiliary data is kept

    Raises:
        VAMSGeneralErrorResponse: the location is not valid (stored_location_model)
    """
    location_model = stored_location_model(assetLocation, AssetLocationModel)
    # A key of only slashes names no asset files, like an empty one: its auxiliary prefix would be
    # `{databaseId}/`, the auxiliary data of every asset in the database
    if location_model is None or not normalize_location(location_model.Key):
        return

    # Auxiliary objects live under the database-scoped per-file layout
    key = aux_bucket_asset_file_base(databaseId, location_model.Key)

    logger.info(f"Deleting Temporary Auxiliary Assets Files Under Folder: {s3_assetAuxiliary_bucket}:{key}")

    try:
        # The auxiliary bucket is versioned, so every object version and delete marker under the
        # prefix is batch-deleted; a delete that names no VersionId would only hide the data
        deleted_count = 0
        paginator = s3.get_paginator('list_object_versions')
        for page in paginator.paginate(Bucket=s3_assetAuxiliary_bucket, Prefix=key):
            entries = [{'Key': entry['Key'], 'VersionId': entry['VersionId']}
                       for entry in page.get('Versions', []) + page.get('DeleteMarkers', [])
                       if not nested or nested.keep_aux(databaseId, entry['Key'])]
            for i in range(0, len(entries), 1000):  # DeleteObjects takes at most 1000 entries
                batch = entries[i:i + 1000]
                response = s3.delete_objects(
                    Bucket=s3_assetAuxiliary_bucket,
                    Delete={'Objects': batch, 'Quiet': True}
                )
                errors = response.get('Errors', [])
                for error in errors:
                    logger.warning(f"Error deleting auxiliary file version {error.get('Key')} ({error.get('VersionId')}): {error.get('Code')}")
                deleted_count += len(batch) - len(errors)
        logger.info(f"Deleted {deleted_count} auxiliary asset file version(s) and delete marker(s) under {key}")

    except Exception as e:
        logger.exception(f"Error deleting auxiliary files: {e}")

    return

def build_asset_archive_history_record(database_id, asset_id, relative_file_path,
                                       marker_version_id, user_id, is_folder_marker=False):
    """Build an assetArchive change-history record.

    Asset archive soft-deletes each file via an S3 delete marker, which carries
    no metadata, so sqsBucketSync cannot derive this provenance. The record's
    versionId is the created delete marker's VersionId, letting a selective
    unarchive distinguish markers created by the asset archive from markers a
    user created earlier by archiving individual files.
    """
    relative_file_path = normalize_history_file_path(relative_file_path)
    record = {
        "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{relative_file_path}",
        "versionId": marker_version_id or "null",
        "databaseId:assetId": f"{database_id}:{asset_id}",
        "databaseId": database_id,
        "assetId": asset_id,
        "filePath": relative_file_path,
        "changeSource": VAMS_CHANGE_SOURCE_ASSET_ARCHIVE,
        "changeUserId": user_id or SYSTEM_USER_ID,
        "recordCreated": utc_now().isoformat() + "Z",
        "s3LastModified": "",
    }
    if is_folder_marker:
        # The delete marker of an empty folder's marker object: recorded so an unarchive brings the folder back
        # (#1775). Not a file version; a reader that lists versions looks rows up by (filePath, versionId).
        record["isFolderMarker"] = True
    return record


def get_asset_archive_marker_versions(database_id, asset_id):
    """Return the delete-marker version IDs recorded by this asset's archive.

    Queries the file version history for assetArchive-provenance records and
    maps relative filePath -> set of marker VersionIds. Empty when the asset
    was archived before provenance tracking existed (or the table is not
    configured) — callers must treat that as "restore nothing".
    """
    markers = {}
    if not asset_file_version_history_table:
        return markers
    try:
        query_kwargs = {
            'IndexName': 'DatabaseIdAssetIdIndex',
            'KeyConditionExpression': Key('databaseId:assetId').eq(f"{database_id}:{asset_id}"),
        }
        while True:
            response = asset_file_version_history_table.query(**query_kwargs)
            for item in response.get('Items', []):
                if item.get('changeSource') != VAMS_CHANGE_SOURCE_ASSET_ARCHIVE:
                    continue
                file_path = item.get('filePath', '')
                version_id = item.get('versionId', '')
                if file_path and version_id and version_id != 'null':
                    markers.setdefault(file_path, set()).add(version_id)
            if 'LastEvaluatedKey' not in response:
                break
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    except Exception as e:
        logger.exception(f"Error reading assetArchive history for {asset_id}: {e}")
        return {}
    return markers


class AssetFilesNotArchivedError(Exception):
    """An asset archive could not archive every file in S3; the markers it created were removed."""


def archive_multi_assetFiles(location, bucket, database_id=None, asset_id=None, user_id=None,
                             nested: NestedLocations = None):
    """Archive all files in a multi-file asset

    Each created delete marker is recorded in the file version history with
    assetArchive provenance so a later unarchive can selectively restore only
    the files this operation archived (files a user archived individually
    beforehand keep their own markers and stay archived).

    Args:
        location: The asset location object with Key and optional Bucket (dict or AssetLocationModel)
        bucket: The S3 bucket name
        database_id: The database ID (for provenance records)
        asset_id: The asset ID (for provenance records)
        user_id: The acting user (for provenance records)
        nested: The locations of other assets nested in this location; their files are not archived

    Raises:
        VAMSGeneralErrorResponse: the location is not valid (stored_location_model)
    """
    location_model = stored_location_model(location, AssetLocationModel)
    prefix = location_model.Key if location_model else None
    if not prefix:
        return

    # Get bucket from location or use default
    logger.info(f'Archiving folder with multiple files from bucket: {bucket}')

    paginator = s3.get_paginator('list_objects_v2')
    # A single-file location is listed by its own prefixes (its object, its previews, its companion
    # folder), so keys that only share its characters are never read; held_objects yields each held key once
    def _list(list_prefix, cap):
        for page in paginator.paginate(Bucket=bucket, Prefix=list_prefix,
                                       PaginationConfig={'MaxItems': cap} if cap else {}):
            yield from page.get('Contents', [])

    files = [obj['Key'] for obj in held_objects(prefix, _list) if not nested or nested.keep(obj['Key'])]

    def _archive_one(key):
        """(key, VersionId, is a delete marker, failed) for one key; an object already archived is not a failure."""
        try:
            response = mark_file_as_archived(key, bucket)
            logger.info(f"S3 archive response for {key}: {response}")
            return key, response.get('VersionId'), bool(response.get('DeleteMarker')), False

        except s3.exceptions.InvalidObjectState as ios:
            logger.exception(f"S3 object already archived: {key}")
            logger.exception(ios)
            return key, None, False, False

        except Exception as e:
            logger.exception(f"Error archiving file {key}: {e}")
            return key, None, False, True

    def _remove_marker(entry):
        """True when the delete marker was removed."""
        key, marker_version_id = entry
        try:
            s3.delete_object(Bucket=bucket, Key=key, VersionId=marker_version_id)
            return True
        except Exception as e:
            logger.exception(f"Failed removing the delete marker of {key} after a failed archive: {e}")
            return False

    def _record_marker(entry):
        # Provenance for the created delete marker (best-effort), so a later unarchive restores only what this
        # archive archived. A folder marker is recorded too (`isFolderMarker`), so an empty folder comes back
        # with the asset (#1775)
        key, marker_version_id = entry
        try:
            asset_file_version_history_table.put_item(
                Item=build_asset_archive_history_record(
                    database_id, asset_id, relative_path_in(prefix, key),
                    marker_version_id, user_id,
                    is_folder_marker=key.endswith('/')
                )
            )
        except Exception as he:
            logger.exception(f"Failed writing assetArchive history for {key}: {he}")

    if not files:
        return

    max_workers = min(MAX_PARALLEL_S3_WORKERS, len(files))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(_archive_one, files))

    created = [(key, marker) for key, marker, _is_marker, failed in results if not failed and marker]
    failed_keys = [key for key, _marker, _is_marker, failed in results if failed]
    if failed_keys:
        # A file that could not be archived leaves the asset active, so the delete markers this archive
        # already created are removed again and the asset's files stay as they were. Only a version S3
        # reported as a delete marker is removed, so no object version is ever deleted here
        markers = [(key, marker) for key, marker, is_marker, failed in results if not failed and marker and is_marker]
        logger.error(f"Archive of {len(failed_keys)} of {len(files)} file(s) failed; "
                     f"removing {len(markers)} delete marker(s) this archive created")
        markers_left = 0
        if markers:
            with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_S3_WORKERS, len(markers))) as executor:
                markers_left = len([removed for removed in executor.map(_remove_marker, markers) if not removed])
        message = f"{len(failed_keys)} of {len(files)} file(s) could not be archived"
        if markers_left:
            message += f"; {markers_left} delete marker(s) could not be removed, so the asset may be partly archived"
        raise AssetFilesNotArchivedError(message)

    if asset_file_version_history_table and database_id and asset_id and created:
        with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_S3_WORKERS, len(created))) as executor:
            list(executor.map(_record_marker, created))

def preview_is_archived(key, bucket):
    """Whether the current version of exactly ``key`` is a delete marker, so the preview is already archived.

    A failed read answers False, so the archive goes on as it does for a preview that is not archived.
    """
    try:
        versions_response = list_all_object_versions(bucket, key, client=s3)
    except Exception as e:
        logger.warning(f"Could not read the versions of preview {key}: {e}")
        return False
    return any(marker.get('IsLatest') and marker.get('Key') == key
               for marker in versions_response.get('DeleteMarkers', []))


def archive_file_preview(location, bucket):
    """Archive a single file
    
    Args:
        location: The asset location object with Key and optional Bucket (dict or AssetPreviewLocationModel)

    Raises:
        VAMSGeneralErrorResponse: the location is not valid (stored_location_model)
    """
    location_model = stored_location_model(location, AssetPreviewLocationModel)
    key = location_model.Key if location_model else None
    if not key:
        return
    
    # Get bucket from location or use default
    logger.info(f"Archiving item: {bucket}:{key}")

    # A preview that is already archived gets no second delete marker: unarchive_file_preview removes only
    # the marker that is the current version, so a stacked one would keep the preview archived (as
    # archive_multi_assetFiles lists current objects only, so an archived file gets no second marker)
    if preview_is_archived(key, bucket):
        logger.info(f"Preview already archived, no new delete marker: {bucket}:{key}")
        return

    try:
        response = mark_file_as_archived(key, bucket)
        logger.info(f"S3 archive response: {response}")

    except s3.exceptions.InvalidObjectState as ios:
        logger.exception(f"S3 object already archived: {key}")
        logger.exception(ios)

    except Exception as e:
        logger.exception(f"Error archiving file {key}: {e}")
    return

def _legacy_history_path(path: str) -> str:
    """The file history path an earlier release recorded for ``path``: every leading ``/`` collapsed to one."""
    return "/" + (path or "").lstrip("/")


def unarchive_multi_assetFiles(location, bucket, database_id=None, asset_id=None, user_id=None,
                               nested: NestedLocations = None):
    """Selectively unarchive an asset's files by removing the delete markers
    that the asset archive created.

    Only markers whose VersionId appears in the asset's assetArchive-provenance
    history records are removed — files a user archived individually before the
    asset archive keep their markers and stay archived. When no assetArchive
    provenance exists (asset archived before provenance tracking, or history
    table not configured), no files are restored; users unarchive individual
    files via the file unarchive API. Each restored file gets an assetUnarchive
    history record.

    Args:
        location: The asset location object with Key and optional Bucket (dict or AssetLocationModel)
        bucket: The S3 bucket name
        database_id: The database ID (for provenance lookup/records)
        asset_id: The asset ID (for provenance lookup/records)
        user_id: The acting user (for provenance records)
        nested: The locations of other assets nested in this location; their files are not restored

    Returns:
        Number of files restored.

    Raises:
        VAMSGeneralErrorResponse: the location is not valid (stored_location_model)
    """
    location_model = stored_location_model(location, AssetLocationModel)
    prefix = location_model.Key if location_model else None
    if not prefix:
        return 0
    # Without a stored leading '/', where the archive put its markers (held_objects), for the listing and for
    # the single-file candidate path alike (#2240)
    prefix = normalize_location(prefix)

    archive_markers = get_asset_archive_marker_versions(database_id, asset_id) if (database_id and asset_id) else {}
    if not archive_markers:
        logger.info(
            f"No assetArchive provenance records for {asset_id}; not restoring any files. "
            "Files can be unarchived individually via the file unarchive API."
        )
        return 0

    logger.info(f'Selectively unarchiving {len(archive_markers)} file(s) archived by asset archive from bucket: {bucket}')

    restored_count = 0
    try:
        # List current delete markers and remove only those the asset archive created
        paginator = s3.get_paginator('list_object_versions')
        markers_to_remove = []
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for delete_marker in page.get('DeleteMarkers', []):
                if not delete_marker.get('IsLatest'):
                    continue
                key = delete_marker['Key']
                if not contains(prefix, key) or (nested and not nested.keep(key)):
                    continue
                relative_path = normalize_history_file_path(relative_path_in(prefix, key))
                candidates = [relative_path]
                if not is_folder_location(prefix):
                    # A single-file location's archive may be recorded relative to the bare file
                    # key ('/' for the object, '/.previewFile.png' for a preview)
                    candidates.append(normalize_history_file_path(key[len(prefix):]))
                # An archive before 2.7.0 recorded a path with every leading '/' collapsed to one, so
                # '{location}/x' ('//x') was recorded under '/x' (#1977). Its marker is still matched by
                # its own VersionId, so another file's record under that path restores nothing here.
                candidates += [_legacy_history_path(path) for path in candidates]
                recorded = set()
                for path in dict.fromkeys(candidates):
                    recorded |= archive_markers.get(path, set())
                if delete_marker['VersionId'] in recorded:
                    markers_to_remove.append((key, delete_marker['VersionId'], relative_path))

        def _remove_marker(marker):
            key, version_id, relative_path = marker
            try:
                logger.info(f"Removing assetArchive delete marker for {key}")
                s3.delete_object(Bucket=bucket, Key=key, VersionId=version_id)
                if asset_file_version_history_table:
                    try:
                        record = build_asset_archive_history_record(
                            database_id, asset_id, relative_path, version_id, user_id,
                            is_folder_marker=key.endswith('/')
                        )
                        record['changeSource'] = VAMS_CHANGE_SOURCE_ASSET_UNARCHIVE
                        # New SK so the assetArchive record is preserved as history
                        record['versionId'] = f"unarchive:{version_id}"
                        asset_file_version_history_table.put_item(Item=record)
                    except Exception as he:
                        logger.exception(f"Failed writing assetUnarchive history for {key}: {he}")
                return True
            except Exception as e:
                logger.exception(f"Error removing delete marker for {key}: {e}")
                return False

        if markers_to_remove:
            max_workers = min(MAX_PARALLEL_S3_WORKERS, len(markers_to_remove))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                results = list(executor.map(_remove_marker, markers_to_remove))
            # The count is files: a restored folder marker is not one
            restored_count = sum(1 for ok, marker in zip(results, markers_to_remove)
                                 if ok and not marker[0].endswith('/'))
    except Exception as e:
        logger.exception(f"Error unarchiving files: {e}")

    return restored_count

def unarchive_file_preview(location, bucket):
    """Unarchive a single file by removing delete marker
    
    Args:
        location: The asset location object with Key and optional Bucket (dict or AssetPreviewLocationModel)

    Raises:
        VAMSGeneralErrorResponse: the location is not valid (stored_location_model)
    """
    location_model = stored_location_model(location, AssetPreviewLocationModel)
    key = location_model.Key if location_model else None
    if not key:
        return
    
    logger.info(f"Unarchiving item: {bucket}:{key}")

    try:
        # Page through all versions/markers for this prefix and remove the delete
        # marker that is the current (IsLatest) version of exactly this key. The
        # prior MaxKeys=1 lookup could miss the marker: list_object_versions caps
        # total returned entries across Versions+DeleteMarkers, and the prefix can
        # match sibling keys, so a single entry is not guaranteed to be this key's
        # delete marker.
        versions_response = list_all_object_versions(bucket, key, client=s3)

        # Remove delete marker if it exists
        for delete_marker in versions_response.get('DeleteMarkers', []):
            if delete_marker.get('IsLatest') and delete_marker['Key'] == key:
                logger.info(f"Removing delete marker for {key}")
                s3.delete_object(
                    Bucket=bucket,
                    Key=key,
                    VersionId=delete_marker['VersionId']
                )
    except Exception as e:
        logger.exception(f"Error unarchiving file {key}: {e}")

    return

def delete_s3_objects(prefix, bucket):
    """Delete all S3 objects with the given prefix
    
    Args:
        prefix: The S3 object key prefix
        bucket: The S3 bucket name
        
    Returns:
        List of deleted keys
    """
    deleted_keys = []
    try:
        # List all objects with the prefix
        paginator = s3.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            if 'Contents' in page:
                # Create a list of objects to delete
                objects_to_delete = [{'Key': obj['Key']} for obj in page['Contents']]
                if objects_to_delete:
                    # Delete the objects
                    s3.delete_objects(
                        Bucket=bucket,
                        Delete={'Objects': objects_to_delete}
                    )
                    deleted_keys.extend([obj['Key'] for obj in objects_to_delete])
                    logger.info(f"Deleted {len(objects_to_delete)} objects from {bucket}")
        
        # Delete the prefix folder itself if it still exists
        try:
            # Check if the prefix exists as a folder (with trailing slash)
            folder_key = prefix if prefix.endswith('/') else f"{prefix}/"
            s3.head_object(Bucket=bucket, Key=folder_key)
            # If head_object succeeds, the folder exists, so delete it
            s3.delete_object(Bucket=bucket, Key=folder_key)
            deleted_keys.append(folder_key)
            logger.info(f"Deleted prefix folder: {folder_key} from {bucket}")
        except ClientError as e:
            # If the folder doesn't exist, that's fine
            if e.response['Error']['Code'] != 'NoSuchKey':
                logger.warning(f"Error checking/deleting prefix folder: {e}")
    except Exception as e:
        logger.exception(f"Error deleting S3 objects with prefix {prefix}: {e}")
        raise VAMSGeneralErrorResponse(f"Error deleting S3 objects.")
    
    return deleted_keys

def delete_asset_link_metadata_for_permanent_deletion(asset_link_id: str):
    """Delete all metadata associated with an asset link during permanent asset deletion
    
    Args:
        asset_link_id: The asset link ID
    """
    if not asset_links_metadata_table:
        return
    
    try:
        # Query all metadata for this asset link
        response = asset_links_metadata_table.query(
            KeyConditionExpression=Key('assetLinkId').eq(asset_link_id)
        )
        
        # Delete all metadata items
        for item in response.get('Items', []):
            asset_links_metadata_table.delete_item(
                Key={
                    'assetLinkId': item['assetLinkId'],
                    'metadataKey': item['metadataKey']
                }
            )
        
        logger.info(f"Deleted {len(response.get('Items', []))} metadata items for asset link {asset_link_id}")
        
    except Exception as e:
        logger.exception(f"Error deleting asset link metadata: {e}")
        # Don't fail the whole operation if metadata deletion fails
        pass


def delete_asset_metadata_for_permanent_deletion(database_id: str, asset_id: str):
    """Delete all metadata and file metadata/attributes for an asset during permanent deletion
    
    This deletes:
    - Asset-level metadata (where filePath = '/')
    - All file metadata for files in this asset
    - All file attributes for files in this asset
    
    Args:
        database_id: The database ID
        asset_id: The asset ID
    """
    try:
        # Construct the composite key prefix for querying
        # This will match all metadata for the asset and its files
        composite_key_prefix = f"{database_id}:{asset_id}:"
        
        deleted_metadata_count = 0
        deleted_attribute_count = 0
        
        # Delete from asset_file_metadata_table (asset and file metadata)
        if asset_file_metadata_table:
            try:
                # Use scan with filter to get ALL metadata items for this asset
                # We must use scan because begins_with only works on sort keys, not partition keys
                paginator = dynamodb_client.get_paginator('scan')
                page_iterator = paginator.paginate(
                    TableName=asset_file_metadata_table_name,
                    FilterExpression='begins_with(#sk, :prefix)',
                    ExpressionAttributeNames={
                        '#sk': 'databaseId:assetId:filePath'
                    },
                    ExpressionAttributeValues={
                        ':prefix': {'S': composite_key_prefix}
                    }
                ).build_full_result()
                
                # Delete all metadata items in batches
                items_to_delete = []
                deserializer = TypeDeserializer()
                
                for item in page_iterator.get('Items', []):
                    deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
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
                    try:
                        dynamodb_client.batch_write_item(
                            RequestItems={
                                asset_file_metadata_table_name: batch
                            }
                        )
                        deleted_metadata_count += len(batch)
                    except Exception as e:
                        logger.warning(f"Error in batch delete for metadata: {e}")
                
                if deleted_metadata_count > 0:
                    logger.info(f"Deleted {deleted_metadata_count} metadata items for asset {asset_id}")
                    
            except Exception as e:
                logger.warning(f"Error deleting asset/file metadata: {e}")
        
        # Delete from file_attribute_table (file attributes)
        if file_attribute_table:
            try:
                # Use scan with filter to get ALL attribute items for this asset
                # We must use scan because begins_with only works on sort keys, not partition keys
                paginator = dynamodb_client.get_paginator('scan')
                page_iterator = paginator.paginate(
                    TableName=file_attribute_table_name,
                    FilterExpression='begins_with(#sk, :prefix)',
                    ExpressionAttributeNames={
                        '#sk': 'databaseId:assetId:filePath'
                    },
                    ExpressionAttributeValues={
                        ':prefix': {'S': composite_key_prefix}
                    }
                ).build_full_result()
                
                # Delete all attribute items in batches
                items_to_delete = []
                deserializer = TypeDeserializer()
                
                for item in page_iterator.get('Items', []):
                    deserialized = {k: deserializer.deserialize(v) for k, v in item.items()}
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
                    try:
                        dynamodb_client.batch_write_item(
                            RequestItems={
                                file_attribute_table_name: batch
                            }
                        )
                        deleted_attribute_count += len(batch)
                    except Exception as e:
                        logger.warning(f"Error in batch delete for attributes: {e}")
                
                if deleted_attribute_count > 0:
                    logger.info(f"Deleted {deleted_attribute_count} attribute items for asset {asset_id}")
                    
            except Exception as e:
                logger.warning(f"Error deleting file attributes: {e}")
        
        if deleted_metadata_count == 0 and deleted_attribute_count == 0:
            logger.info(f"No metadata or attributes found for asset {asset_id}")
        
    except Exception as e:
        logger.exception(f"Error deleting asset metadata: {e}")
        # Don't fail the whole operation if metadata deletion fails
        pass

#######################
# Business Logic Functions
#######################

def get_asset_details(databaseId, assetId, showArchived=False):
    """Get asset details from DynamoDB
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        showArchived: Whether to show archived assets
        
    Returns:
        The asset details or None if not found
    """
    try:
        # The live record first; with showArchived, the archived record when no live one exists
        return get_asset_record(asset_table, databaseId, assetId, include_archived=showArchived)
    except Exception as e:
        logger.exception(f"Error getting asset details: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving asset.")

def authorize_single_asset(asset, databaseId, assetId, action, claims_and_roles, include_archived=False):
    """Tier-2 authorization for a single-asset operation, decided before existence and state.

    The verdict is reached before the caller learns anything about the asset, so a refusal
    cannot be told apart from a not-found or a wrong-state rejection. When the asset exists, a
    copy of the stored record annotated with its object type is evaluated, so the record the
    caller goes on to write carries no annotation; when it does not, the identifiers the
    request supplied stand in, so an unauthorized caller is refused rather than
    told the identifiers are unused. An empty token list is no identity to evaluate, so it
    denies without constructing an enforcer.

    Args:
        asset: The stored asset record, or None when no asset was found
        databaseId: The database ID from the request
        assetId: The asset ID from the request
        action: The Casbin action for the operation (GET / PUT / DELETE)
        claims_and_roles: User claims and roles for authorization
        include_archived: The read also resolves archived assets, so a missing asset's stand-in
            carries the archived database id

    Returns:
        True if the caller is authorized for the operation
    """
    if len(claims_and_roles["tokens"]) == 0:
        return False

    authorization_object = asset_authorization_object(asset, databaseId, assetId,
                                                      include_archived=include_archived)
    return CasbinEnforcer(claims_and_roles).enforce(authorization_object, action)

def get_assets(databaseId, query_params, showArchived=False):
    """Get assets for a database
    
    Args:
        databaseId: The database ID
        query_params: Query parameters for pagination
        showArchived: Whether to show archived assets
        
    Returns:
        Dictionary with Items and optional NextToken
    """
    # If showArchived is True, we need to query both active and archived assets
    db_ids = [databaseId]
    if showArchived:
        db_ids.append(f"{databaseId}#deleted")

    # maxItems is the per-response ceiling and pageSize the per-query batch size
    page_size = _listing_limit(query_params)

    # A token carries the LastEvaluatedKey of one partition (common.pagingToken). The listing
    # resumes in that partition, and any partition before it was already read to the end.
    exclusive_start_key = None
    if query_params.get('startingToken'):
        exclusive_start_key = read_token(query_params['startingToken'])
        token_db_id = None
        if isinstance(exclusive_start_key, dict) and isinstance(exclusive_start_key.get('databaseId'), dict):
            token_db_id = exclusive_start_key['databaseId'].get('S')
        if token_db_id not in db_ids:
            logger.warning("startingToken does not belong to the listed database partitions")
            raise VAMSGeneralErrorResponse("Invalid pagination token")
        db_ids = db_ids[db_ids.index(token_db_id):]
    
    all_items = []
    next_token = None
    rows_read = 0
    
    # Query each partition in order (active, then archived), filling one page across them
    for db_id in db_ids:
        try:
            # Build query parameters. A later partition reads only what is left of the page;
            # DynamoDB reports a LastEvaluatedKey whenever it stops at the Limit, so at least
            # one row is left whenever the loop gets here.
            query_params_dict = {
                'TableName': asset_database,
                'KeyConditionExpression': 'databaseId = :dbId',
                'ExpressionAttributeValues': {
                    ':dbId': {'S': db_id}
                },
                'ScanIndexForward': False,
                'Limit': max(page_size - rows_read, 1)
            }
            
            # Resume the partition the token was read from
            if exclusive_start_key is not None:
                query_params_dict['ExclusiveStartKey'] = exclusive_start_key
                exclusive_start_key = None
            
            # Single query call with pagination
            response = dynamodb_client.query(**query_params_dict)
            rows_read += len(response.get('Items', []))
            
            # Process items and check permissions
            # Create enforcer once outside the loop to avoid per-item instantiation overhead
            casbin_enforcer = CasbinEnforcer(claims_and_roles) if len(claims_and_roles["tokens"]) > 0 else None

            for item in response.get('Items', []):
                # Deserialize the item
                deserialized_item = {k: TypeDeserializer().deserialize(v) for k, v in item.items()}

                # Add status field for archived assets if not present
                if db_id.endswith('#deleted') and 'status' not in deserialized_item:
                    deserialized_item['status'] = 'archived'

                # Add object type for Casbin enforcement
                deserialized_item.update({"object__type": "asset"})

                # Check if user has permission to GET the asset
                # Default deny: only allow if enforcer exists AND grants access
                if casbin_enforcer and casbin_enforcer.enforce(deserialized_item, "GET"):
                    all_items.append(deserialized_item)
            
            # A partition that stopped at the Limit ends the page; its key is the next token
            if 'LastEvaluatedKey' in response:
                next_token = issue_token(response['LastEvaluatedKey'])
                break
                
        except PagingTokenUnavailableError:
            raise
        except Exception as e:
            logger.exception(f"Error querying assets for database {db_id}: {e}")
            raise VAMSGeneralErrorResponse(f"Error retrieving assets.")
    
    # Return the combined results
    result = {"Items": all_items}
    if next_token:
        # More assets remain; expose a truncation indicator so callers that do
        # not follow NextToken can detect the result is incomplete.
        result["NextToken"] = next_token
        result["truncated"] = True
        logger.warning("Asset listing truncated; more results available via NextToken")

    return result

def _listing_limit(query_params):
    """Rows one listing response reads: pageSize, capped by maxItems when it is given."""
    limit = int(query_params['pageSize'])
    if query_params.get('maxItems'):
        limit = min(limit, int(query_params['maxItems']))
    return limit

def get_all_assets(query_params, showArchived=False):
    """Get all assets across all databases
    
    Args:
        query_params: Query parameters for pagination
        showArchived: Whether to show archived assets
        
    Returns:
        Dictionary with Items and optional NextToken
    """
    deserializer = TypeDeserializer()
    
    try:
        # Build scan parameters. Archived assets sit under a '#deleted' partition key, so
        # without showArchived they are filtered out; with it, every asset is returned.
        scan_params = {
            'TableName': asset_database,
            'Limit': _listing_limit(query_params)
        }
        if not showArchived:
            scan_params['ScanFilter'] = {
                "databaseId": {
                    "AttributeValueList": [{"S": "#deleted"}],
                    "ComparisonOperator": "NOT_CONTAINS"
                }
            }
        
        # Add ExclusiveStartKey if startingToken provided
        if query_params.get('startingToken'):
            scan_params['ExclusiveStartKey'] = read_token(query_params['startingToken'])
        
        # Single scan call with pagination
        response = dynamodb_client.scan(**scan_params)
        
        # Process results
        items = []

        # Create enforcer once outside the loop to avoid per-item instantiation overhead
        casbin_enforcer = CasbinEnforcer(claims_and_roles) if len(claims_and_roles["tokens"]) > 0 else None

        for item in response.get('Items', []):
            # Deserialize the DynamoDB item
            deserialized_document = {k: deserializer.deserialize(v) for k, v in item.items()}

            # Add status field for archived assets if not present
            if '#deleted' in deserialized_document.get('databaseId', '') and 'status' not in deserialized_document:
                deserialized_document['status'] = 'archived'

            # Add object type for Casbin enforcement
            deserialized_document.update({"object__type": "asset"})

            # Check if user has permission to GET the asset
            # Default deny: only allow if enforcer exists AND grants access
            if casbin_enforcer and casbin_enforcer.enforce(deserialized_document, "GET"):
                items.append(deserialized_document)
        
        # Build response with nextToken
        result = {'Items': items}

        # Return LastEvaluatedKey as nextToken if present (common.pagingToken)
        if 'LastEvaluatedKey' in response:
            # More assets remain; expose a truncation indicator so callers that do
            # not follow NextToken can detect the result is incomplete.
            result['NextToken'] = issue_token(response['LastEvaluatedKey'])
            result['truncated'] = True
            logger.warning("Asset listing truncated; more results available via NextToken")

        return result
        
    except (InvalidPagingTokenError, PagingTokenUnavailableError):
        raise
    except Exception as e:
        logger.exception(f"Error scanning all assets: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving all assets.")


def update_asset(databaseId, assetId, update_data, claims_and_roles, event=None):
    """Update an existing asset with new data
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        update_data: Dictionary with fields to update
        claims_and_roles: User claims and roles for authorization

    Returns:
        Updated asset data

    Raises:
        AuthorizationDenied: If the caller is not authorized to update the asset
    """
    # Get the existing asset
    asset = get_asset_details(databaseId, assetId)

    # Check authorization before existence, so a refused caller cannot use the not-found
    # response to learn which assets exist
    if not authorize_single_asset(asset, databaseId, assetId, "PUT", claims_and_roles):
        raise AuthorizationDenied()

    if not asset:
        raise VAMSGeneralErrorResponse("Asset not found in database")

    # Update the fields
    logger.info(f"Updating asset {assetId} in database {databaseId}")
    
    # The values the edit replaces, taken before the fields below are set on the read copy.
    prior_values = {field: asset.get(field) for field in update_data if field in asset}

    # Update only the editable fields. `edited_attributes` accumulates exactly what this
    # request changes, so the write below touches nothing else on the record but the change
    # provenance. `stored_asset` is the row as read, before the edits below are applied to `asset`.
    stored_asset = dict(asset)
    edited_attributes = {}

    # A name and a tag list can carry object-level authority, so the check above, made against
    # the stored record, is satisfied by the very values the edit replaces. A constraint matches
    # its action exactly (`r.act == p.act`), and a rule that gates visibility is written as a GET
    # rule while the edit itself is a PUT, so a PUT-only check never consults it. A change to
    # either is therefore authorized for GET as well: the caller must already reach the asset they
    # are renaming or retagging, and must still reach the record they are about to write. A name or
    # tag that keeps the asset out of their reach can neither be dropped nor attached. The changed
    # record differs from the stored one only in the changed name and tags, so the decision
    # isolates the edit; PUT on the stored record is established above, and an edit that resubmits
    # the stored name and tags is gated exactly once.
    renamed = 'assetName' in update_data and update_data['assetName'] != stored_asset.get('assetName')
    retagged = 'tags' in update_data and (
        sorted(update_data['tags']) != sorted(stored_asset.get('tags') or []))
    if renamed or retagged:
        stored_record = {**stored_asset, 'object__type': 'asset'}
        changed_record = dict(stored_record)
        if renamed:
            changed_record['assetName'] = update_data['assetName']
        if retagged:
            changed_record['tags'] = update_data['tags']
        change_enforcer = CasbinEnforcer(claims_and_roles)
        for enforced_asset, enforced_action in (
            (stored_record, "GET"),
            (changed_record, "GET"),
            (changed_record, "PUT"),
        ):
            if not change_enforcer.enforce(enforced_asset, enforced_action):
                raise AuthorizationDenied()

    if 'assetName' in update_data:
        asset['assetName'] = update_data['assetName']
        edited_attributes['assetName'] = update_data['assetName']

    if 'description' in update_data:
        asset['description'] = update_data['description']
        edited_attributes['description'] = update_data['description']

    if 'isDistributable' in update_data:
        asset['isDistributable'] = update_data['isDistributable']
        edited_attributes['isDistributable'] = update_data['isDistributable']

    if 'tags' in update_data:
        new_tags = update_data['tags']
        # Tags must resolve within this asset's own database partition plus the shared GLOBAL
        # partition, so an edit cannot adopt another database's tags. Imported lazily to avoid a
        # module-load dependency.
        from handlers.assets.createAsset import (
            validate_tags_exist,
            verify_all_required_tags_satisfied,
        )

        # Only tags the edit ADDS are validated. A tag that was deleted after being applied stays on
        # the asset, and re-submitting it — which every edit does, even one that only changes the
        # description — must not fail. The asset keeps such a tag and the user can remove it; they
        # simply cannot add it again, because it no longer resolves in scope.
        existing_tags = asset.get('tags') or []
        added_tags = [tag for tag in new_tags if tag not in existing_tags]

        # The shared validators raise ValueError, which this handler does not translate — it
        # would surface as a 500. Re-raised as VAMSGeneralErrorResponse so a rejected tag is a
        # 400 with its reason, matching the create path.
        try:
            validate_tags_exist(added_tags, databaseId)

            # Required tag types are enforced only when the tag set actually changes, so an asset whose
            # tags predate a newly-required type is still editable in every other respect.
            if sorted(new_tags) != sorted(existing_tags):
                verify_all_required_tags_satisfied(new_tags, databaseId)

        except ValueError as tag_error:
            logger.warning(f"Asset tag update rejected: {tag_error}")
            raise VAMSGeneralErrorResponse(str(tag_error))
        asset['tags'] = new_tags
        edited_attributes['tags'] = new_tags

    # Save the updated asset. Only the edited attributes are written, so a field another
    # writer changed between the read above and this write — an upload completion setting
    # assetType or previewLocation, a version bump — is not reverted. An edit that changes the
    # name, description or tags also records itself as the asset's latest change
    # (`asset_edit_provenance`), which is what re-evaluates the asset's compliance. Conditional on
    # the record still existing so an asset archived mid-edit is not recreated.
    try:
        if edited_attributes:
            provenance, removed_attributes = asset_edit_provenance(stored_asset, edited_attributes)
            keys_map, values_map, expr = to_update_expr({**edited_attributes, **provenance})
            if removed_attributes:
                removed_names = {f"#r{index}": attribute
                                 for index, attribute in enumerate(removed_attributes)}
                keys_map.update(removed_names)
                expr += " REMOVE " + ", ".join(removed_names)
            asset_table.update_item(
                Key={'databaseId': databaseId, 'assetId': assetId},
                UpdateExpression=expr,
                ExpressionAttributeNames=keys_map,
                ExpressionAttributeValues=values_map,
                ConditionExpression='attribute_exists(databaseId) AND attribute_exists(assetId)'
            )

        # Record edit in asset history (best-effort)
        write_asset_history_record(
            databaseId, assetId, CHANGE_SOURCE_EDIT,
            claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0],
            build_asset_snapshot(asset)
        )
        if event is not None:
            log_action(event, "assetUpdate", database_id=databaseId, asset_id=assetId,
                       changes=edited_attributes,
                       previous={field: prior_values[field] for field in edited_attributes if field in prior_values})

        # Create response
        timestamp = utc_now().isoformat()

        #send email for asset file change
        send_subscription_email(databaseId, assetId)

        return AssetOperationResponseModel(
            success=True,
            message="Asset updated successfully",
            assetId=assetId,
            operation="update",
            timestamp=timestamp
        )
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            logger.warning(f"Asset {assetId} in database {databaseId} no longer exists, asset record not updated")
            raise VAMSGeneralErrorResponse("Asset not found in database")
        logger.exception(f"Error updating asset: {e}")
        raise VAMSGeneralErrorResponse(f"Error updating asset.")
    except Exception as e:
        logger.exception(f"Error updating asset: {e}")
        raise VAMSGeneralErrorResponse(f"Error updating asset.")

def session_head_awaits_cleanup(item):
    """True for a cancelled upload session head whose S3 state the finaliser has not yet verified clean
    (S2-D8). A permanent delete keeps it: it expires by its shortened time to live, and the finaliser's
    cleanup message needs it."""
    return (item.get('resumable') is True and item.get('status') == 'CANCELLED'
            and not item.get('cleanupVerifiedAt'))


SESSIONS_CANCELLED_NOTE = ("The open upload sessions of this asset were cancelled; start a new upload session to "
                           "continue uploading.")


def _with_sessions_note(message):
    """The message followed by the note as a new sentence: joined with a space after terminal punctuation,
    with a period and a space otherwise."""
    text = str(message).rstrip()
    separator = " " if text.endswith((".", "!", "?")) else ". "
    return f"{text}{separator}{SESSIONS_CANCELLED_NOTE}"


def _note_sessions_cancelled(error, cancelled):
    """Say in a failed archive or delete's message that the asset's open upload sessions were cancelled (S2-D13):
    the cancel is the first step and stays when a later step fails. Generic text, no ids. The error keeps its
    class and status."""
    if cancelled and error.args:
        error.args = (_with_sessions_note(error.args[0]),) + tuple(error.args[1:])
        if getattr(error, "user_message", None) is not None:
            error.user_message = _with_sessions_note(error.user_message)
    return error


def cancel_upload_sessions_for_asset(database_id, asset_id):
    """Cancel the resumable upload sessions of an asset that is archived or permanently deleted: abort
    their multipart uploads, delete their staged objects and file items (#1528, R9). Only on a
    deployment with upload sessions (UPLOAD_SESSIONS_ENABLED). The call only marks the sessions CANCELLED
    and sends each a cleanup message to the upload session finaliser (S2-D8), so a 10,000-file asset does
    not wait for S3 work; the finaliser aborts the uploads and deletes the staged objects and retries
    until clean. This function holds no grant on the session files table, so a session whose message
    could not be sent stays CANCELLED and is cleaned by time to live and the stream cleanup function.
    Best effort: the asset operation has committed. Returns how many open sessions this call cancelled (0 when
    there were none, the feature is off or the call failed)."""
    if os.environ.get('UPLOAD_SESSIONS_ENABLED', '').strip().lower() != 'true' or asset_upload_table is None:
        return 0
    try:
        import time as _time
        from common import uploadSessions
        queue_url = os.environ.get('UPLOAD_SESSIONS_FINALISER_QUEUE_URL', '')

        def enqueue(message):
            if not queue_url:
                return False
            try:
                sqs_client.send_message(
                    QueueUrl=queue_url, MessageBody=json.dumps({'v': uploadSessions.MESSAGE_VERSION, **message}))
                return True
            except Exception as send_error:
                logger.warning(f"A session cleanup message was not sent: {type(send_error).__name__}")
                return False

        counts = uploadSessions.cancel_sessions_for_asset(asset_upload_table, None, s3, database_id,
                                                          asset_id, _time.monotonic() + 8, enqueue=enqueue,
                                                          fallback_cleanup=False)
        if counts.get('sessions'):
            logger.info(f"Upload sessions of asset {asset_id} cancelled: {counts.get('cancelled')} of "
                        f"{counts.get('sessions')}, cleanup queued for {counts.get('queued')}")
        return int(counts.get('cancelled') or 0)
    except Exception as e:
        logger.warning(f"Upload sessions of asset {asset_id} were not fully cancelled: {type(e).__name__}")
        return 0


def archive_asset(databaseId, assetId, request_model, claims_and_roles):
    """Archive an asset (soft delete)
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        request_model: ArchiveAssetRequestModel with archive options
        claims_and_roles: User claims and roles for authorization

    Returns:
        AssetOperationResponseModel with operation result

    Raises:
        AuthorizationDenied: If the caller is not authorized to archive the asset
    """
    # Get the existing asset
    asset = get_asset_details(databaseId, assetId)

    # Check authorization before existence and archive state, so a refused caller cannot use
    # the not-found or already-archived response to learn either
    if not authorize_single_asset(asset, databaseId, assetId, "DELETE", claims_and_roles):
        raise AuthorizationDenied()

    if not asset:
        raise VAMSGeneralErrorResponse("Asset not found in database")

    # Check if asset is already archived
    if databaseId.endswith('#deleted') or asset.get('status') == 'archived':
        logger.info(f"Asset {assetId} in database {databaseId} is already archived")
        raise VAMSGeneralErrorResponse("Asset is already archived")

    # Both stored locations are checked before any file is archived, so an invalid one refuses the archive
    # with nothing changed
    asset_location = stored_location_model(asset.get('assetLocation'), AssetLocationModel, databaseId, assetId)
    preview_location = stored_location_model(asset.get('previewLocation'), AssetPreviewLocationModel,
                                             databaseId, assetId)

    #Get bucket details for asset
    bucketDetails = get_asset_bucket_details(asset)
    bucket_name = bucketDetails['bucketName']

    # Archive S3 files
    logger.info(f"Archiving asset {assetId} in database {databaseId}")

    # The asset takes no more uploads, and the first thing that stops them is the cancel of its open upload
    # sessions: while a session is open the finaliser keeps moving completed files into the asset (S2-D9).
    # Before any file or record is touched (best-effort).
    sessions_cancelled = cancel_upload_sessions_for_asset(databaseId, assetId)

    try:
        # Update asset record with archived status
        now = utc_now().isoformat()
        username = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

        # Archive asset files in S3, recording assetArchive provenance per file
        # so unarchive can selectively restore exactly these files
        if asset_location is not None:
            archive_multi_assetFiles(asset_location, bucket_name,
                                     databaseId, assetId, username,
                                     nested=nested_locations_for(asset, bucket_name))

        # Archive preview if exists
        if preview_location is not None:
            archive_file_preview(preview_location, bucket_name)
        
        # Add archive metadata
        asset['status'] = 'archived'
        asset['archivedAt'] = now
        asset['archivedBy'] = username
        if request_model.reason:
            asset['archivedReason'] = request_model.reason
        
        # Move to archived database ID
        archived_db_id = f"{databaseId}#deleted"
        asset['databaseId'] = archived_db_id
        
        # Save to archived location (the whole row: it keeps or gains the location index attributes)
        asset_table.put_item(Item=fill_location_attributes(asset, bucket_name))

        # Delete from original location
        asset_table.delete_item(Key={'databaseId': databaseId, 'assetId': assetId})

        # Record archive in asset history (best-effort)
        write_asset_history_record(
            databaseId, assetId, CHANGE_SOURCE_ARCHIVE, username,
            build_asset_snapshot(asset, archived_reason=request_model.reason)
        )

        # Update asset count (best-effort: the archive has already committed)
        try:
            update_asset_count(db_database, asset_database, {}, databaseId)
        except Exception as e:
            logger.warning(f"Asset count update failed after archiving {assetId}: {e}")

        #send email for asset file change
        send_subscription_email(databaseId, assetId)
        
        # Return success response
        return AssetOperationResponseModel(
            success=True,
            message=f"Asset {assetId} archived successfully",
            assetId=assetId,
            operation="archive",
            timestamp=now
        )
    except BucketNotConnectedError as e:
        raise _note_sessions_cancelled(e, sessions_cancelled)
    except AssetFilesNotArchivedError as e:
        # The text carries only counts, never keys, so the caller can see whether the asset may be partly archived
        logger.exception(f"Error archiving asset: {e}")
        raise _note_sessions_cancelled(VAMSGeneralErrorResponse(f"Error archiving asset: {e}"), sessions_cancelled)
    except Exception as e:
        logger.exception(f"Error archiving asset: {e}")
        raise _note_sessions_cancelled(VAMSGeneralErrorResponse(f"Error archiving asset."), sessions_cancelled)

UNARCHIVE_ID_IN_USE_MESSAGE = ("The database already holds a live asset with this ID. Archive or permanently "
                               "delete that asset before unarchiving this one.")


def unarchive_asset(databaseId, assetId, request_model, claims_and_roles):
    """Unarchive an asset (restore from soft delete)
    
    Args:
        databaseId: The database ID (may contain #deleted suffix)
        assetId: The asset ID
        request_model: UnarchiveAssetRequestModel with unarchive options
        claims_and_roles: User claims and roles for authorization

    Returns:
        AssetOperationResponseModel with operation result

    Raises:
        AuthorizationDenied: If the caller is not authorized to unarchive the asset
    """
    # Normalize databaseId - remove #deleted if present
    original_db_id = databaseId.replace("#deleted", "")
    archived_db_id = f"{original_db_id}#deleted"
    
    # Get the asset from archived location
    asset = get_asset_details(archived_db_id, assetId, showArchived=True)
    if not asset:
        # Try without #deleted suffix in case user provided clean ID
        asset = get_asset_details(original_db_id, assetId, showArchived=True)

    # Check authorization before existence and archive state, so a refused caller cannot use
    # the not-found or not-archived response to learn either. The read includes archived assets,
    # so a missing asset is decided as an archived one would be.
    if not authorize_single_asset(asset, original_db_id, assetId, "PUT", claims_and_roles,
                                  include_archived=True):
        raise AuthorizationDenied()

    if not asset:
        raise VAMSGeneralErrorResponse("Asset not found")

    # Only an archived asset can be unarchived
    if asset.get('status') != 'archived':
        logger.info(f"Asset {assetId} in database {original_db_id} is not in an archived state")
        raise VAMSGeneralErrorResponse("Asset is not archived. Only archived assets can be unarchived.")

    # Only into a database that still exists; a deleted database's archived assets stay archived
    db_response = db_table.get_item(Key={'databaseId': original_db_id}, ConsistentRead=True)
    if 'Item' not in db_response:
        logger.info(f"Database {original_db_id} for asset {assetId} has been deleted; not unarchiving")
        raise VAMSGeneralErrorResponse("The asset's database has been deleted. Re-create the database before unarchiving this asset.")

    # Only while the database holds no live asset with the same id: restoring the archived row over
    # it would replace that asset's record
    live_row = asset_table.get_item(Key={'databaseId': original_db_id, 'assetId': assetId},
                                    ConsistentRead=True).get('Item')
    if live_row and live_row.get('databaseId') == original_db_id:
        logger.info(f"Database {original_db_id} holds a live asset {assetId}; not unarchiving")
        raise VAMSGeneralErrorResponse(UNARCHIVE_ID_IN_USE_MESSAGE)

    # Get bucket details for asset
    bucketDetails = get_asset_bucket_details(asset)
    bucket_name = bucketDetails['bucketName']

    # Not while another live asset is stored at exactly this asset's location: the unarchive would make the
    # location shared again, and bucket sync could not attribute a new file there. A nested pair is no
    # conflict (each key has one deepest owner). Read from the location index once it is ready, before
    # anything is written; the response names neither asset.
    conflicts = unarchive_conflicts(asset_table, asset, bucket_name, asset_table_name=asset_database)
    if conflicts:
        logger.info(f"Not unarchiving asset {assetId} in database {original_db_id}: {len(conflicts)} other live "
                    "asset(s) are stored at its location")
        raise VAMSGeneralErrorResponse(UNARCHIVE_LOCATION_IN_USE_REFUSAL)

    # Nor while a live asset of this database in ANOTHER bucket holds an overlapping auxiliary base: the two
    # would share preview and viewer data. Before anything is written; the response names no other asset.
    assert_no_cross_bucket_aux_overlap(asset_table, buckets_table, asset_database, original_db_id, bucket_name,
                                       normalize_location((asset.get('assetLocation') or {}).get('Key')),
                                       include_archived=False)

    # Restoring files reads both stored locations: they are checked before any file is restored, so an
    # invalid one refuses the unarchive with nothing changed
    asset_location = preview_location = None
    if request_model.unarchiveFiles:
        asset_location = stored_location_model(asset.get('assetLocation'), AssetLocationModel,
                                               original_db_id, assetId)
        preview_location = stored_location_model(asset.get('previewLocation'), AssetPreviewLocationModel,
                                                 original_db_id, assetId)

    # Unarchive the asset record; file restoration is opt-in
    logger.info(f"Unarchiving asset {assetId} from database {archived_db_id}")

    try:
        now = utc_now().isoformat()
        username = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]
        files_restored = 0

        # Optionally restore the files this asset's archive operation archived
        # (assetArchive provenance only — individually archived files stay
        # archived). Default restores the asset record only.
        if request_model.unarchiveFiles:
            if asset_location is not None:
                files_restored = unarchive_multi_assetFiles(
                    asset_location, bucket_name,
                    original_db_id, assetId, username,
                    nested=nested_locations_for(asset, bucket_name)
                )

            # Unarchive preview if exists
            if preview_location is not None:
                unarchive_file_preview(preview_location, bucket_name)
        
        # Remove archive metadata - INCLUDING status field
        asset.pop('status', None)  # Remove status entirely
        asset.pop('archivedAt', None)
        asset.pop('archivedBy', None)
        asset.pop('archivedReason', None)
        
        # Add unarchive metadata
        asset['unarchivedAt'] = now
        asset['unarchivedBy'] = username
        if request_model.reason:
            asset['unarchivedReason'] = request_model.reason
        
        # Move back to original database ID
        asset['databaseId'] = original_db_id
        
        # Save to original location (the whole row: it keeps or gains the location index attributes),
        # conditional on no live row having appeared since the check above
        try:
            asset_table.put_item(Item=fill_location_attributes(asset, bucket_name),
                                 ConditionExpression='attribute_not_exists(assetId)')
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                raise VAMSGeneralErrorResponse(UNARCHIVE_ID_IN_USE_MESSAGE)
            raise

        # Delete from archived location
        asset_table.delete_item(Key={'databaseId': archived_db_id, 'assetId': assetId})

        # Record unarchive in asset history (best-effort)
        write_asset_history_record(
            original_db_id, assetId, CHANGE_SOURCE_UNARCHIVE, username,
            build_asset_snapshot(asset, unarchived_reason=request_model.reason)
        )

        # Update asset count (best-effort: the unarchive has already committed)
        try:
            update_asset_count(db_database, asset_database, {}, original_db_id)
        except Exception as e:
            logger.warning(f"Asset count update failed after unarchiving {assetId}: {e}")

        # Send email notification
        send_subscription_email(original_db_id, assetId)

        # Return success response
        if request_model.unarchiveFiles:
            message = (f"Asset {assetId} unarchived successfully; "
                       f"{files_restored} file(s) archived by the asset archive were restored")
        else:
            message = (f"Asset {assetId} unarchived successfully. "
                       "Files previously archived remain archived; unarchive files "
                       "individually or use the restore-files option.")
        return AssetOperationResponseModel(
            success=True,
            message=message,
            assetId=assetId,
            operation="unarchive",
            timestamp=now
        )
    except VAMSGeneralErrorResponse:
        raise
    except Exception as e:
        logger.exception(f"Error unarchiving asset: {e}")
        raise VAMSGeneralErrorResponse("Error unarchiving asset")


def _delete_asset_links_for_permanent_deletion(databaseId: str, assetId: str, deleted_items: dict):
    """Remove every asset-link row (and its metadata) that has this asset at either end.

    The links table is keyed by `assetLinkId`, with the two ends indexed on `fromAssetGSI`
    (`fromAssetDatabaseId:fromAssetId`) and `toAssetGSI` (`toAssetDatabaseId:toAssetId`), so
    the asset is looked up on both indexes by its `databaseId:assetId` key and each link is
    then deleted by its own id. Both reads page to exhaustion: an asset with many links must
    not keep the ones past the first page.

    A link that cannot be removed is logged and skipped rather than aborting the deletion
    -- the asset row is already gone by this point -- but the lookup itself is not swallowed,
    since a failed lookup here would leave every link behind while the deletion reported
    success.

    The compliance trigger records each removed link on the asset at its other end from the link
    table's stream (the deleted asset's own row is already gone, so only the survivor is stamped);
    nothing is written for it here.
    """
    asset_key = f"{databaseId}:{assetId}"
    link_ids = {}
    for index_name, key_attr in (("fromAssetGSI", "fromAssetDatabaseId:fromAssetId"),
                                 ("toAssetGSI", "toAssetDatabaseId:toAssetId")):
        for item in query_all_items(
            asset_links_table,
            IndexName=index_name,
            KeyConditionExpression=Key(key_attr).eq(asset_key),
        ):
            if item.get("assetLinkId"):
                link_ids[item["assetLinkId"]] = item

    for asset_link_id, item in link_ids.items():
        try:
            delete_asset_link_metadata_for_permanent_deletion(asset_link_id)
            asset_links_table.delete_item(Key={"assetLinkId": asset_link_id})
            deleted_items["dynamodb_tables"].append(
                f"{asset_links_table_name} (assetLinkId={asset_link_id})")
        except Exception as e:
            logger.warning(f"Error deleting asset link {asset_link_id} for asset {assetId}: {e}")
            continue


# The answer to a permanent delete Amazon S3 does not complete. Generic: it names no key or bucket.
ASSET_DELETE_INCOMPLETE_MESSAGE = (
    "Error permanently deleting asset: the asset's storage could not be fully deleted. Check that VAMS "
    "can delete objects in the asset's storage bucket (its permissions and any object lock), then try "
    "again. The asset and its remaining files were kept.")


def _delete_asset_objects_for_permanent_deletion(asset, bucket_name, database_id, asset_id, deleted_items):
    """Delete every object version and delete marker in the asset's file and preview locations.

    Runs before any record of the asset is removed. The keys of another asset nested in the location,
    and every key of a location another live asset also holds, are that asset's: they are neither
    deleted nor reported. When S3 keeps a version or delete marker, the files whose every version is
    gone lose their file records (metadata, attributes and version snapshot rows, as a file delete
    removes) and their auxiliary data, the asset keeps everything else, and the delete raises so it can
    be retried. Each key has its own asset-relative path, so a kept file keeps its records. The records
    are removed in batches, not one file at a time.

    An asset a v2.6 to v2.7 ``move`` converted first loses the old versions the move left at its former file
    key and previews, outside the location (``common.assetLocationConversion``): before the location, whose
    copies name them, so a retry after a refused S3 call still finds them.
    """
    location = None
    removed_keys, kept_keys = [], []
    files_complete, complete = True, True

    # The auxiliary cleanup reads the stored location: it is checked before anything is deleted, so an invalid
    # one refuses the delete with the asset and its files kept, instead of failing after the files are gone
    asset_location = None
    if "assetLocation" in asset and "Key" in asset["assetLocation"]:
        asset_location = stored_location_model(asset["assetLocation"], AssetLocationModel, database_id, asset_id)

    try:
        deleted_items["s3_objects"].extend(delete_moved_source_versions(s3, bucket_name, asset))
    except MovedVersionsDeleteIncomplete:
        logger.error(f"Permanent delete of asset {asset_id} stopped with the asset kept: the old versions of "
                     f"its moved file could not all be deleted")
        raise VAMSGeneralErrorResponse(ASSET_DELETE_INCOMPLETE_MESSAGE)

    if "assetLocation" in asset and "Key" in asset["assetLocation"]:
        location = asset["assetLocation"]["Key"]
        if location:
            logger.info(f"Deleting S3 asset objects and all versions with prefix {location} from bucket {bucket_name}")
            # The files of an asset nested in the location are that asset's and stay
            nested = nested_locations_for(asset, bucket_name)
            try:
                removed_keys = delete_s3_prefix_all_versions(bucket_name, location, location=location,
                                                             nested=nested)
            except S3PrefixDeleteIncomplete as incomplete:
                removed_keys, kept_keys = incomplete.deleted_keys, incomplete.failed_keys
                files_complete = complete = False
            deleted_items["s3_objects"].extend(removed_keys)

            # Also delete any auxiliary files
            if files_complete:
                delete_assetAuxiliary_files(database_id, asset_location, nested=nested)

    if complete and "previewLocation" in asset and "Key" in asset["previewLocation"]:
        prefix = asset["previewLocation"]["Key"]
        if prefix:
            logger.info(f"Deleting S3 preview objects and all versions with prefix {prefix} from bucket {bucket_name}")
            try:
                deleted_items["s3_objects"].extend(delete_s3_prefix_all_versions(bucket_name, prefix, location=prefix))
            except S3PrefixDeleteIncomplete:
                complete = False

    if complete:
        return

    removed_files = [key for key in removed_keys if not key.endswith('/') and relative_path_in(location, key)]
    removed_paths = [relative_path_in(location, key) for key in removed_files]
    delete_files_metadata(database_id, asset_id, removed_paths)
    delete_file_version_records(database_id, asset_id, removed_paths)
    if not files_complete:
        delete_auxiliary_files_of_keys(database_id, removed_files)

    logger.error(f"Permanent delete of asset {asset_id} stopped with the asset kept: {len(removed_keys)} S3 "
                 f"key(s) deleted, {len(kept_keys)} kept, {len(removed_paths)} file record(s) removed")
    raise VAMSGeneralErrorResponse(ASSET_DELETE_INCOMPLETE_MESSAGE)


# The answer to a permanent delete that could not remove every zip download of the asset. Generic.
ASSET_ZIP_DOWNLOADS_DELETE_INCOMPLETE_MESSAGE = (
    "Error permanently deleting asset: the asset's zip downloads could not all be removed. The asset was "
    "kept; try again.")


def _delete_zip_downloads_for_permanent_deletion(database_id, asset_id, deleted_items):
    """Remove every user's zip download jobs of the asset: their rows, open archive uploads and every
    object version under the asset's prepared-downloads prefix (common.zipDownloads.delete_asset_downloads,
    which also stops a job still running and starts its delayed sweep).

    Runs after the asset's own objects and before any record of the asset is removed, so a cleanup that
    leaves something behind keeps the asset and a retry of the delete finishes it."""
    try:
        removed = zd.delete_asset_downloads(zip_download_requests_table, s3, s3_assetAuxiliary_bucket,
                                            database_id, asset_id, logger)
    except zd.AssetDownloadsDeleteIncomplete as incomplete:
        logger.error(f"Permanent delete of asset {asset_id} stopped with the asset kept: {incomplete}")
        raise VAMSGeneralErrorResponse(ASSET_ZIP_DOWNLOADS_DELETE_INCOMPLETE_MESSAGE)
    deleted_items["dynamodb_tables"].append(f"{zip_download_requests_table_name} (zip download jobs)")
    logger.info(f"Removed the zip downloads of asset {asset_id}: {removed}")


def delete_asset_permanent(databaseId, assetId, request_model, claims_and_roles):
    """Permanently delete an asset from all systems
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        request_model: DeleteAssetRequestModel with delete options
        claims_and_roles: User claims and roles for authorization

    Returns:
        AssetOperationResponseModel with operation result

    Raises:
        AuthorizationDenied: If the caller is not authorized to delete the asset
    """
    # Verify confirmPermanentDelete is True
    if not request_model.confirmPermanentDelete:
        raise VAMSGeneralErrorResponse("Permanent deletion requires explicit confirmation")

    # Get the existing asset (including archived)
    asset = get_asset_details(databaseId, assetId, showArchived=True)

    # Check authorization before existence, so a refused caller cannot use the not-found
    # response to learn which assets exist. The read includes archived assets, so a missing
    # asset is decided as an archived one would be.
    if not authorize_single_asset(asset, databaseId, assetId, "DELETE", claims_and_roles,
                                  include_archived=True):
        raise AuthorizationDenied()

    if not asset:
        raise VAMSAssetNotFoundResponse()

    # A v2.6 to v2.7 move still copying the asset's file into its folder holds the file outside the location
    # until it finishes; the delete waits for the upgrade step to finish it
    if is_pending_move(asset):
        raise VAMSGeneralErrorResponse(MOVE_PENDING_REFUSAL)

    #Get bucket details for asset
    bucketDetails = get_asset_bucket_details(asset)
    bucket_name = bucketDetails['bucketName']

    # Capture the last-known asset state for the history record before deletion
    pre_delete_snapshot = build_asset_snapshot(asset)
    delete_user_id = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Begin deletion process
    logger.info(f"Permanently deleting asset {assetId} from database {databaseId}")

    # The first step: cancel the asset's open upload sessions, so the finaliser moves no more files into it
    # while its objects and records are removed, and no later move re-creates it (S2-D9). Best-effort.
    sessions_cancelled = cancel_upload_sessions_for_asset(databaseId.replace("#deleted", ""), assetId)

    try:
        # Track what was deleted for the response
        deleted_items = {
            "s3_objects": [],
            "dynamodb_tables": []
        }

        original_db_id = databaseId.replace("#deleted", "")

        # 1. Delete all S3 objects (assets files and preview) before any record, so a delete S3
        #    refuses keeps the asset for a retry
        _delete_asset_objects_for_permanent_deletion(asset, bucket_name, original_db_id, assetId, deleted_items)

        # Every user's zip download jobs of the asset, also before any record
        _delete_zip_downloads_for_permanent_deletion(original_db_id, assetId, deleted_items)

        # Delete SNS topic if it exists
        if 'snsTopic' in asset and asset['snsTopic']:
            try:
                sns_topic_arn = asset['snsTopic']
                logger.info(f"Deleting SNS topic: {sns_topic_arn}")
                sns_client.delete_topic(TopicArn=sns_topic_arn)
                logger.info(f"Successfully deleted SNS topic: {sns_topic_arn}")
            except Exception as e:
                # Log the error but continue with deletion process
                logger.warning(f"Error deleting SNS topic for asset {assetId}: {e}")
        
        # Delete subscription record if it exists
        if subscription_table:
            try:
                # The asset's own subscription row, keyed by its original database and asset id, so
                # an asset with the same id in another database keeps its subscription
                subscription_table.delete_item(
                    Key=subscription_key('Asset Version Change', 'Asset',
                                         databaseId.replace("#deleted", ""), assetId)
                )
                logger.info(f"Successfully deleted subscription record for asset {assetId}")
            except Exception as e:
                # Log the error but continue with deletion process
                logger.warning(f"Error deleting subscription record for asset {assetId}: {e}")

        # Subscribers are notified when the asset is archived. A permanent delete sends no
        # email: its topic and subscription record are already gone at this point.

        # 2. Delete from asset table (both active and archived locations)
        # First try the original database ID
        asset_table.delete_item(Key={'databaseId': original_db_id, 'assetId': assetId})
        deleted_items["dynamodb_tables"].append(f"{asset_database} (databaseId={original_db_id})")
        
        # Then try the archived version
        archived_db_id = f"{original_db_id}#deleted"
        asset_table.delete_item(Key={'databaseId': archived_db_id, 'assetId': assetId})
        deleted_items["dynamodb_tables"].append(f"{asset_database} (databaseId={archived_db_id})")
        
        # 3. Delete from NEW metadata tables (asset metadata and all file metadata/attributes)
        delete_asset_metadata_for_permanent_deletion(original_db_id, assetId)
        if asset_file_metadata_table:
            deleted_items["dynamodb_tables"].append(f"{asset_file_metadata_table_name} (asset and file metadata)")
        if file_attribute_table:
            deleted_items["dynamodb_tables"].append(f"{file_attribute_table_name} (file attributes)")
        
        # 4. Delete from asset links table if available
        if asset_links_table:
            _delete_asset_links_for_permanent_deletion(databaseId, assetId, deleted_items)

        # 5. Delete from asset uploads table if available. The asset's open upload sessions were cancelled
        # first of all (above), and a cancelled head still awaiting its cleanup stays (below).
        if asset_upload_table:
            try:
                # Query using the GSI to find uploads for this asset, every page: each row found is
                # deleted, so a row past the first page would otherwise be left behind. A row is
                # deleted only when it names this asset's database.
                for item in query_all_items(
                    asset_upload_table,
                    IndexName='AssetIdGSI',
                    KeyConditionExpression=Key('assetId').eq(assetId)
                ):
                    if 'uploadId' in item and item.get('databaseId') in (databaseId, original_db_id):
                        if session_head_awaits_cleanup(item):
                            continue
                        asset_upload_table.delete_item(Key={'uploadId': item['uploadId'], 'assetId': assetId})
                        deleted_items["dynamodb_tables"].append(f"{asset_upload_table_name} (uploadId={item['uploadId']}, assetId={assetId})")
            except Exception as e:
                logger.warning(f"Error deleting asset uploads: {e}")
        
        # 6. Delete from comments table if available: the asset's live and soft-deleted comments, keyed
        # by its original database and asset id, every page (as for the uploads above)
        if comment_table:
            try:
                for deleted in (False, True):
                    partition = comment_partition(original_db_id, assetId, deleted=deleted)
                    for item in query_all_items(
                        comment_table,
                        KeyConditionExpression=Key(COMMENT_PARTITION_KEY).eq(partition)
                    ):
                        if COMMENT_SORT_KEY in item:
                            comment_table.delete_item(Key={
                                COMMENT_PARTITION_KEY: partition,
                                COMMENT_SORT_KEY: item[COMMENT_SORT_KEY]
                            })
                            deleted_items["dynamodb_tables"].append(
                                f"{comment_table_name} ({COMMENT_PARTITION_KEY}={partition}, "
                                f"commentId={item[COMMENT_SORT_KEY]})")
            except Exception as e:
                logger.warning(f"Error deleting asset comments: {e}")
        
        # 7. Delete from asset file versions table if available
        if versions_table and asset_versions_files_table:
            try:
                versions_partition_key = f"{original_db_id}:{assetId}"

                # Paginate to get all asset versions
                all_version_items = []
                query_kwargs = {
                    'KeyConditionExpression': Key('databaseId:assetId').eq(versions_partition_key)
                }
                while True:
                    response = versions_table.query(**query_kwargs)
                    all_version_items.extend(response.get('Items', []))
                    if 'LastEvaluatedKey' in response:
                        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
                    else:
                        break

                # For each version, delete all corresponding file version records
                with asset_versions_files_table.batch_writer() as batch:
                    for version_item in all_version_items:
                        if 'assetVersionId' not in version_item:
                            continue
                        asset_version_id = version_item['assetVersionId']
                        file_versions_pk = f"{original_db_id}:{assetId}:{asset_version_id}"

                        # Paginate file version records for this asset version
                        file_query_kwargs = {
                            'KeyConditionExpression': Key('databaseId:assetId:assetVersionId').eq(file_versions_pk)
                        }
                        while True:
                            file_response = asset_versions_files_table.query(**file_query_kwargs)
                            for file_item in file_response.get('Items', []):
                                if 'fileKey' in file_item:
                                    batch.delete_item(Key={
                                        'databaseId:assetId:assetVersionId': file_versions_pk,
                                        'fileKey': file_item['fileKey']
                                    })
                            if 'LastEvaluatedKey' in file_response:
                                file_query_kwargs['ExclusiveStartKey'] = file_response['LastEvaluatedKey']
                            else:
                                break

                # Delete the version records themselves
                with versions_table.batch_writer() as batch:
                    for version_item in all_version_items:
                        if 'assetVersionId' in version_item:
                            batch.delete_item(Key={
                                'databaseId:assetId': versions_partition_key,
                                'assetVersionId': version_item['assetVersionId']
                            })

                deleted_items["dynamodb_tables"].append(f"{asset_versions_files_table_name} (all file versions)")
                deleted_items["dynamodb_tables"].append(f"{asset_versions_table_name} (all versions)")
            except Exception as e:
                logger.warning(f"Error deleting asset file versions: {e}")

        # 8. Delete from asset file metadata versions table if available
        if asset_file_metadata_versions_table and versions_table:
            try:
                versions_partition_key = f"{original_db_id}:{assetId}"

                # Paginate to get all asset versions
                all_version_items = []
                query_kwargs = {
                    'KeyConditionExpression': Key('databaseId:assetId').eq(versions_partition_key)
                }
                while True:
                    response = versions_table.query(**query_kwargs)
                    all_version_items.extend(response.get('Items', []))
                    if 'LastEvaluatedKey' in response:
                        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
                    else:
                        break

                with asset_file_metadata_versions_table.batch_writer() as batch:
                    for version_item in all_version_items:
                        if 'assetVersionId' not in version_item:
                            continue
                        asset_version_id = version_item['assetVersionId']
                        metadata_pk = f"{original_db_id}:{assetId}:{asset_version_id}"

                        # Paginate metadata version records for this asset version
                        meta_query_kwargs = {
                            'KeyConditionExpression': Key('databaseId:assetId:assetVersionId').eq(metadata_pk)
                        }
                        while True:
                            metadata_response = asset_file_metadata_versions_table.query(**meta_query_kwargs)
                            for metadata_item in metadata_response.get('Items', []):
                                sk_value = metadata_item.get('type:filePath:metadataKey')
                                if sk_value:
                                    batch.delete_item(Key={
                                        'databaseId:assetId:assetVersionId': metadata_pk,
                                        'type:filePath:metadataKey': sk_value
                                    })
                            if 'LastEvaluatedKey' in metadata_response:
                                meta_query_kwargs['ExclusiveStartKey'] = metadata_response['LastEvaluatedKey']
                            else:
                                break

                deleted_items["dynamodb_tables"].append(f"{asset_file_metadata_versions_table_name} (all metadata versions)")
            except Exception as e:
                logger.warning(f"Error deleting asset file metadata versions: {e}")

        # 9. Update asset count (best-effort: the delete has already committed)
        try:
            update_asset_count(db_database, asset_database, {}, original_db_id)
        except Exception as e:
            logger.warning(f"Asset count update failed after permanently deleting {assetId}: {e}")

        # Record permanent delete in asset history (best-effort). History
        # records for the asset are intentionally NOT deleted.
        write_asset_history_record(
            original_db_id, assetId, CHANGE_SOURCE_PERMANENT_DELETE,
            delete_user_id, pre_delete_snapshot
        )

        # Return success response
        now = utc_now().isoformat()
        return AssetOperationResponseModel(
            success=True,
            message=f"Asset {assetId} permanently deleted from all systems",
            assetId=assetId,
            operation="delete",
            timestamp=now
        )
    except VAMSGeneralErrorResponse as e:
        raise _note_sessions_cancelled(e, sessions_cancelled)
    except Exception as e:
        logger.exception(f"Error permanently deleting asset: {e}")
        raise _note_sessions_cancelled(VAMSGeneralErrorResponse(f"Error permanently deleting asset."),
                                       sessions_cancelled)

#######################
# Request Handlers
#######################

def handle_get_request(event):
    """Handle GET requests for assets
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    path_parameters = event.get('pathParameters', {})
    query_parameters = event.get('queryStringParameters', {}) or {}
    
    try:
        # Case 1: Get a specific asset
        if 'assetId' in path_parameters and 'databaseId' in path_parameters:
            logger.info(f"Getting asset {path_parameters['assetId']} from database {path_parameters['databaseId']}")
            
            # Validate parameters
            (valid, message) = validate({
                'databaseId': {
                    'value': path_parameters['databaseId'],
                    'validator': 'ID'
                },
                'assetId': {
                    'value': path_parameters['assetId'],
                    'validator': 'ASSET_ID'
                },
            })
            if not valid:
                logger.error(message)
                return validation_error(body={'message': message}, event=event)
            
            # Parse and validate query parameters using GetAssetRequestModel
            try:
                # Handle boolean parameter conversion for showArchived
                if 'showArchived' in query_parameters:
                    show_archived_value = query_parameters['showArchived']
                    if isinstance(show_archived_value, str):
                        if show_archived_value.lower() in ['true', '1', 'yes']:
                            query_parameters['showArchived'] = True
                        elif show_archived_value.lower() in ['false', '0', 'no', '']:
                            query_parameters['showArchived'] = False
                        else:
                            logger.error(f"Invalid showArchived parameter: {show_archived_value}")
                            return validation_error(body={'message': "showArchived parameter must be a valid boolean value (true/false)"}, event=event)
                
                request_model = parse(query_parameters, model=GetAssetRequestModel)
                show_archived = request_model.showArchived
            except ValidationError as v:
                logger.exception(f"Validation error in query parameters: {v}")
                return validation_error(body={'message': validation_error_message(v)}, event=event)
            
            # Get the asset
            asset = get_asset_details(path_parameters['databaseId'], path_parameters['assetId'], show_archived)

            # Check authorization before existence, so a refused caller cannot use the
            # not-found response to learn which assets exist
            if not authorize_single_asset(asset, path_parameters['databaseId'],
                                          path_parameters['assetId'], "GET", claims_and_roles,
                                          include_archived=show_archived):
                return authorization_error()

            if not asset:
                return general_error(body={"message": "Asset not found"}, status_code=404, event=event)

            # Enhance asset with version information
            enhanced_asset = enhance_asset_with_version_info(asset)

            #Get bucket details for asset
            bucketDetails = get_asset_bucket_details(asset, allow_disconnected=True)
            enhanced_asset["bucketName"] = bucketDetails['bucketName']
            enhanced_asset["bucketStatus"] = bucketDetails.get('bucketStatus')

            log_action(event, "assetGet", database_id=path_parameters['databaseId'],
                       asset_id=path_parameters['assetId'], request_parameters={"showArchived": show_archived})
            # Convert to AssetResponseModel for consistent response format
            return success(body=format_asset_response(enhanced_asset))

        # Case 2: Get assets for a specific database
        elif 'databaseId' in path_parameters:
            logger.info(f"Listing assets for database {path_parameters['databaseId']}")
            
            # Validate parameters
            (valid, message) = validate({
                'databaseId': {
                    'value': path_parameters['databaseId'],
                    'validator': 'ID'
                }
            })
            if not valid:
                logger.error(message)
                return validation_error(body={'message': message}, event=event)
            
            # Parse and validate query parameters using GetAssetsRequestModel
            try:
                # Handle boolean parameter conversion for showArchived
                if 'showArchived' in query_parameters:
                    show_archived_value = query_parameters['showArchived']
                    if isinstance(show_archived_value, str):
                        if show_archived_value.lower() in ['true', '1', 'yes']:
                            query_parameters['showArchived'] = True
                        elif show_archived_value.lower() in ['false', '0', 'no', '']:
                            query_parameters['showArchived'] = False
                        else:
                            logger.error(f"Invalid showArchived parameter: {show_archived_value}")
                            return validation_error(body={'message': "showArchived parameter must be a valid boolean value (true/false)"}, event=event)
                
                request_model = parse(query_parameters, model=GetAssetsRequestModel)
                # Extract validated parameters for the query
                query_params = {
                    'maxItems': request_model.maxItems,
                    'pageSize': request_model.pageSize,
                    'startingToken': request_model.startingToken
                }
                show_archived = request_model.showArchived
            except ValidationError as v:
                logger.exception(f"Validation error in query parameters: {v}")
                return validation_error(body={'message': validation_error_message(v)}, event=event)

            # A listing scoped to one database answers only a caller who may read that database. It is
            # decided on the id alone, before any read, so an unknown id gets the same refusal.
            if len(claims_and_roles["tokens"]) == 0:
                return authorization_error()
            if not CasbinEnforcer(claims_and_roles).enforce(
                    {"object__type": "database", "databaseId": path_parameters['databaseId']}, "GET"):
                return authorization_error()

            # Get the assets
            assets_result = get_assets(path_parameters['databaseId'], query_params, show_archived)
            log_action(event, "assetList", database_id=path_parameters['databaseId'],
                       item_count=len(assets_result.get('Items', [])),
                       request_parameters={**query_params, "showArchived": show_archived})

            # Enhance the page with version information and bucket details (batched reads)
            enhanced_items = enrich_asset_listing_page(assets_result.get('Items', []))
            
            # Convert enhanced items to AssetResponseModel instances
            formatted_items = [format_asset_response(item) for item in enhanced_items]
            
            # Build response with formatted items
            response = {
                "Items": formatted_items
            }
            if 'NextToken' in assets_result:
                response['NextToken'] = assets_result['NextToken']
            if 'truncated' in assets_result:
                response['truncated'] = assets_result['truncated']
                
            return success(body=response)
        
        # Case 3: Get all assets across all databases
        else:
            logger.info("Listing all assets")
            
            # Parse and validate query parameters using GetAssetsRequestModel
            try:
                # Handle boolean parameter conversion for showArchived
                if 'showArchived' in query_parameters:
                    show_archived_value = query_parameters['showArchived']
                    if isinstance(show_archived_value, str):
                        if show_archived_value.lower() in ['true', '1', 'yes']:
                            query_parameters['showArchived'] = True
                        elif show_archived_value.lower() in ['false', '0', 'no', '']:
                            query_parameters['showArchived'] = False
                        else:
                            logger.error(f"Invalid showArchived parameter: {show_archived_value}")
                            return validation_error(body={'message': "showArchived parameter must be a valid boolean value (true/false)"}, event=event)
                
                request_model = parse(query_parameters, model=GetAssetsRequestModel)
                # Extract validated parameters for the query
                query_params = {
                    'maxItems': request_model.maxItems,
                    'pageSize': request_model.pageSize,
                    'startingToken': request_model.startingToken
                }
                show_archived = request_model.showArchived
            except ValidationError as v:
                logger.exception(f"Validation error in query parameters: {v}")
                return validation_error(body={'message': validation_error_message(v)}, event=event)

            # Get all assets
            assets_result = get_all_assets(query_params, show_archived)
            log_action(event, "assetList", item_count=len(assets_result.get('Items', [])),
                       request_parameters={**query_params, "showArchived": show_archived})

            # Enhance the page with version information and bucket details (batched reads)
            enhanced_items = enrich_asset_listing_page(assets_result.get('Items', []))
            
            # Convert enhanced items to AssetResponseModel instances
            formatted_items = [format_asset_response(item) for item in enhanced_items]
            
            # Build response with formatted items
            response = {
                "Items": formatted_items
            }
            if 'NextToken' in assets_result:
                response['NextToken'] = assets_result['NextToken']
            if 'truncated' in assets_result:
                response['truncated'] = assets_result['truncated']
                
            return success(body=response)
            
    except BucketNotConnectedError as e:
            
        return bucket_not_connected_error(e, event)
            
    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": str(e)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)

def handle_put_request(event):
    """Handle PUT requests to update assets
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    path = event['requestContext']['http']['path']
    path_parameters = event.get('pathParameters', {})
    
    # Validate required path parameters
    if 'databaseId' not in path_parameters:
        return validation_error(body={'message': "No database ID in API Call"}, event=event)
    
    if 'assetId' not in path_parameters:
        return validation_error(body={'message': "No asset ID in API Call"}, event=event)
    
    # Normalize databaseId for validation - remove #deleted suffix if present
    normalized_database_id = path_parameters['databaseId'].replace("#deleted", "")
    
    # Validate path parameters
    (valid, message) = validate({
        'databaseId': {
            'value': normalized_database_id,
            'validator': 'ID'
        },
        'assetId': {
            'value': path_parameters['assetId'],
            'validator': 'ASSET_ID'
        },
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)
    
    try:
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
        
        # Check if this is an unarchive request
        if API_UNARCHIVE_ASSET.matches(path):
            request_model = parse(body, model=UnarchiveAssetRequestModel)
            result = unarchive_asset(
                path_parameters['databaseId'],
                path_parameters['assetId'],
                request_model,
                claims_and_roles
            )
            log_action(event, "assetUnarchive", database_id=path_parameters['databaseId'],
                       asset_id=path_parameters['assetId'], changes=request_model.dict(exclude_none=True))
            return success(body=result.dict())
        
        # Otherwise, handle regular update
        update_model = parse(body, model=UpdateAssetRequestModel)
        
        # Update the asset. A field the body omitted or sent as null is left unchanged; false and an
        # empty tag list are values and are applied.
        result = update_asset(
            path_parameters['databaseId'], 
            path_parameters['assetId'], 
            update_model.dict(exclude_unset=True, exclude_none=True),
            claims_and_roles,
            event=event
        )

        # Return success response
        return success(body=result.dict())

    except AuthorizationDenied:
        return authorization_error()
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except ValueError as v:
        logger.exception(f"Value error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling PUT request: {e}")
        return internal_error(event=event)

def handle_delete_request(event):
    """Handle DELETE requests for assets
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    path = event['requestContext']['http']['path']
    path_parameters = event.get('pathParameters', {})
    
    # Validate required path parameters
    if 'databaseId' not in path_parameters:
        return validation_error(body={'message': "No database ID in API Call"}, event=event)
    
    if 'assetId' not in path_parameters:
        return validation_error(body={'message': "No asset ID in API Call"}, event=event)
    
    # Validate path parameters
    (valid, message) = validate({
        'databaseId': {
            'value': path_parameters['databaseId'],
            'validator': 'ID'
        },
        'assetId': {
            'value': path_parameters['assetId'],
            'validator': 'ASSET_ID'
        },
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)
    
    try:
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
        
        # Determine which operation to perform based on the path
        if API_ARCHIVE_ASSET.matches(path):
            # Archive asset operation
            request_model = parse(body, model=ArchiveAssetRequestModel)
            result = archive_asset(
                path_parameters['databaseId'],
                path_parameters['assetId'],
                request_model,
                claims_and_roles
            )
            log_action(event, "assetArchive", database_id=path_parameters['databaseId'],
                       asset_id=path_parameters['assetId'], changes=request_model.dict(exclude_none=True))
            return success(body=result.dict())
            
        elif API_DELETE_ASSET.matches(path):
            # Permanent delete operation
            request_model = parse(body, model=DeleteAssetRequestModel)
            result = delete_asset_permanent(
                path_parameters['databaseId'],
                path_parameters['assetId'],
                request_model,
                claims_and_roles
            )
            log_action(event, "assetDelete", database_id=path_parameters['databaseId'],
                       asset_id=path_parameters['assetId'], changes=request_model.dict(exclude_none=True))
            return success(body=result.dict())
            
        else:
            # Default DELETE behavior - archive asset
            request_model = ArchiveAssetRequestModel(confirmArchive=True)
            result = archive_asset(
                path_parameters['databaseId'],
                path_parameters['assetId'],
                request_model,
                claims_and_roles
            )
            log_action(event, "assetArchive", database_id=path_parameters['databaseId'],
                       asset_id=path_parameters['assetId'], changes=request_model.dict(exclude_none=True))
            return success(body=result.dict())

    except AuthorizationDenied:
        return authorization_error()
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAssetNotFoundResponse:
        return general_error(body={"message": "Asset not found"}, status_code=404, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling DELETE request: {e}")
        return internal_error(event=event)


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for asset service APIs"""
    global claims_and_roles
    record_invocation_context(context)
    claims_and_roles = request_to_claims(event)
    bind_request(event, claims_and_roles)
    
    try:
        # Parse request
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
        
        # Route to appropriate handler
        if method == 'GET':
            return handle_get_request(event)
        elif method == 'PUT':
            return handle_put_request(event)
        elif method == 'DELETE':
            return handle_delete_request(event)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)
            
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
