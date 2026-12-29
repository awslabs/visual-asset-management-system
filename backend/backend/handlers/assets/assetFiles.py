# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from common.timestamps import utc_now
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    VAMS_PRIMARY_TYPE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
    VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY,
    VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY,
    VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY,
    VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY,
    VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY,
    VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY,
    VAMS_CHANGE_SOURCE_FILE_COPY,
    VAMS_CHANGE_SOURCE_FILE_MOVE,
    VAMS_CHANGE_SOURCE_FILE_RENAME,
    VAMS_CHANGE_SOURCE_FILE_ARCHIVE,
    VAMS_CHANGE_SOURCE_FILE_UNARCHIVE,
    VAMS_CHANGE_SOURCE_FILE_REVERT,
    VAMS_CHANGE_SOURCE_RELOCATION_VALUES,
    VAMS_CHANGE_SOURCE_FILE_METADATA_UPDATE,
    VAMS_CHANGE_SOURCE_DIRECT,
    METADATA_REFUSED_MESSAGE,
    change_fields_from_metadata,
    decode_metadata_value,
    folder_marker_metadata,
    is_metadata_refusal,
    normalize_history_file_path,
    replace_metadata_copy_args,
    UserMetadataTooLargeError,
)
from common.s3PathPatterns import (
    PREVIEW_FILE_PATTERN,
    preview_file_has_allowed_extension,
    select_newest_preview_file,
)
from common.assetLocations import (
    NESTED_PATH_REFUSAL, SHARED_LOCATION_WRITE_REFUSAL, SHARED_PATH_REFUSAL, NestedLocations,
    _is_preview_of, aux_owner_filter, aux_scope, contains, derive_location,
    fill_location_attributes, folder_aux_keep, folder_listing_prefix, held_objects, in_folder, is_folder_location,
    layout_fields, names_own_object, normalize_base_prefix, normalize_location, object_key_for_path,
    object_key_for_request, relative_path_in, viewer_data_prefix, viewer_data_scope,
)
from common.assetLocationConversion import (
    MOVE_PENDING_REFUSAL, MovedVersionsDeleteIncomplete, delete_moved_source_versions, is_pending_move,
    moved_file_key,
)
from common.fileAttribution import nested_locations_of_asset
from common.s3 import list_all_object_versions, is_object_version_archived, S3_VERSIONS_PAGE_SIZE, region_routing_s3_client, region_routing_s3_resource, bucket_region_fields
from common.apiRoutes import (
    API_LIST_FILES, API_FILE_INFO, API_MOVE_FILE, API_COPY_FILE,
    API_ARCHIVE_FILE, API_UNARCHIVE_FILE, API_DELETE_FILE,
    API_DELETE_ASSET_PREVIEW, API_DELETE_AUXILIARY_PREVIEW,
    API_REVERT_FILE_VERSION, API_SET_PRIMARY_FILE, API_CREATE_FOLDER,
)
from common.validators import validate, exceeds_s3_object_key_limit, parse_show_archived, SHOW_ARCHIVED_INVALID_MESSAGE
from common.s3 import validateUnallowedFileExtensionAndContentType
from common.dynamodb import validate_pagination_info, query_all_items, get_asset_record, asset_authorization_object
from common.usageMetrics import file_key, is_redirect_row
from common.usageMetricsLifecycle import delete_file_rows, rekey_file_rows, set_archived, sweep_prefix
from models.usageMetrics import FILE_OP_ARCHIVE, FILE_OP_DELETE
from common.usageMetricsRead import batch_get_rows, serialize_entity_metrics
from common.usageMetricsRegistry import ENTITY_FILE
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from common.auth.apiEvent import normalize_event
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.storageAccessDenied import StorageAccessDeniedError, STORAGE_ACCESS_DENIED_MESSAGE, raise_if_storage_access_denied
from common.bucketRegistrations import require_connected
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, validation_error_message
from models.common import VAMSAuthorizationDeniedResponse, VAMSAssetNotFoundResponse
from models.assetsV3 import (
    AssetFileItemModel, ListAssetFilesRequestModel, ListAssetFilesResponseModel,
    FileInfoRequestModel, FileInfoResponseModel, MoveFileRequestModel,
    CopyFileRequestModel, ArchiveFileRequestModel, UnarchiveFileRequestModel, DeleteFileRequestModel,
    FileOperationResponseModel, RevertFileVersionRequestModel, RevertFileVersionResponseModel,
    SetPrimaryFileRequestModel, SetPrimaryFileResponseModel, CreateFolderRequestModel, CreateFolderResponseModel,
    DeleteAssetPreviewResponseModel, DeleteAuxiliaryPreviewAssetFilesRequestModel, DeleteAuxiliaryPreviewAssetFilesResponseModel,
    MAX_DOWNLOAD_RESPONSE_BYTES
)
from handlers.assets.assetVersions import validate_asset_version_exists, get_all_asset_versions
from common.compliance.quarantineGuard import (
    QUARANTINE_COPY_BLOCK_MESSAGE, QuarantineBlockedResponse, check_quarantine_block, quarantine_refusal,
)
from common.constants import SYSTEM_USER_ID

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
s3_resource = region_routing_s3_resource()
dynamodb = boto3.resource('dynamodb', config=retry_config)
lambda_client = boto3.client('lambda', config=retry_config)
logger = safeLogger(service_name="AssetFiles")

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name, get_bucket_name
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_database_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_version_files_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSIONS_STORAGE_TABLE)
    try:
        asset_aux_bucket_name = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)
    except Exception:
        asset_aux_bucket_name = ""
    try:
        asset_file_metadata_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    except Exception:
        asset_file_metadata_table_name = None
    try:
        file_attribute_table_name = get_table_name(ResourceKeys.FILE_ATTRIBUTE_STORAGE_TABLE)
    except Exception:
        file_attribute_table_name = None
    try:
        asset_file_version_history_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE)
    except Exception:
        asset_file_version_history_table_name = None
    send_email_function_name = os.environ.get("SEND_EMAIL_FUNCTION_NAME", "")
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# Initialize DynamoDB tables
buckets_table = dynamodb.Table(s3_asset_buckets_table)
asset_table = dynamodb.Table(asset_database_table_name)
asset_version_files_table = dynamodb.Table(asset_version_files_table_name)
asset_file_metadata_table = dynamodb.Table(asset_file_metadata_table_name) if asset_file_metadata_table_name else None
file_attribute_table = dynamodb.Table(file_attribute_table_name) if file_attribute_table_name else None
asset_file_version_history_table = dynamodb.Table(asset_file_version_history_table_name) if asset_file_version_history_table_name else None

# Per-page S3 list batch size used when paging a version snapshot to exhaustion.
# This is a round-trip batch size, not a result cap — the version listing loops
# over all pages so snapshots larger than one page are returned in full.
VERSION_LISTING_PAGE_SIZE = 1500

# Concurrency cap for parallel per-file S3 calls (head_object enrichment, version
# checks). Bounds Lambda memory/thread usage; not a data cap.
MAX_PARALLEL_S3_WORKERS = 10

# Change-history rows read in one BatchGetItem (the DynamoDB limit), and the reads of a batch's unprocessed
# keys before they are left unread (those versions then show the change source their metadata names).
VERSION_HISTORY_BATCH_GET_SIZE = 100
VERSION_HISTORY_BATCH_GET_ATTEMPTS = 3

# DeleteItem calls in flight at once when a file delete removes its version snapshot rows. Below the
# DynamoDB client's 10 pooled connections, so no call waits for a connection; the table is on-demand.
VERSION_ROWS_DELETE_WORKERS = 8
# A row whose DeleteItem is still throttled after the client's own adaptive retries is retried this
# many more times, waiting VERSION_ROW_THROTTLE_BASE_DELAY_SECONDS, then twice that, and so on.
VERSION_ROW_THROTTLE_RETRIES = 3
VERSION_ROW_THROTTLE_BASE_DELAY_SECONDS = 0.5
DYNAMODB_THROTTLING_ERROR_CODES = frozenset({
    "ProvisionedThroughputExceededException", "ThrottlingException", "RequestLimitExceeded",
})
# No new row delete starts once less than this is left of the invocation's time, so the function
# answers instead of timing out; the rows not reached are logged.
VERSION_ROWS_DELETE_TIME_MARGIN_SECONDS = 60
# Files named in the log line of rows left behind.
VERSION_ROWS_LEFT_LOGGED_FILES = 20

# The Lambda context of the running invocation, recorded by the handler (record_invocation_context).
_invocation_context = None


def record_invocation_context(context) -> None:
    """Record the running invocation's Lambda context, so the version row cleanup stops before its timeout."""
    global _invocation_context
    _invocation_context = context


def _version_rows_delete_deadline() -> Optional[float]:
    """The time.monotonic() value after which no new row delete starts, or None without a Lambda context."""
    try:
        remaining_ms = _invocation_context.get_remaining_time_in_millis()
    except Exception:
        return None
    if isinstance(remaining_ms, bool) or not isinstance(remaining_ms, (int, float)):
        return None
    return time.monotonic() + remaining_ms / 1000.0 - VERSION_ROWS_DELETE_TIME_MARGIN_SECONDS

# Default list_objects_v2 page sizes for the current-file listing path. These are
# per-page batch sizes; the current-file path returns a NextToken for external paging.
DEFAULT_LIST_PAGE_SIZE_BASIC = 1500
DEFAULT_LIST_PAGE_SIZE_FULL = 100

# Default maxItems for the current-file listing path. The main object listing
# returns a single page plus a NextToken (external paging), so this value only
# bounds the supplemental archived delete-marker pagination within one response.
DEFAULT_LIST_MAX_ITEMS = 10000

# Default MaxItems for the supplemental archived delete-marker paginator when a
# caller does not specify maxItems.
DEFAULT_ARCHIVED_MARKERS_MAX_ITEMS = 1000

# Response for a new file version whose user metadata would be over the Amazon S3 2 KB limit.
USER_METADATA_TOO_LARGE_MESSAGE = (
    "The file's Amazon S3 user metadata would exceed the 2 KB limit, so the new version cannot be written."
)

# Change-provenance columns surfaced on file version-history entries. relocatedBy marks a version the v2.6 to v2.7
# upgrade relocated (its value is the relocating change source, fileRelocate); the other columns keep the
# provenance of the version it was copied from.
CHANGE_HISTORY_COLUMNS = (
    "changeSource", "changeUserId", "changeWorkflowId",
    "changeWorkflowExecutionId", "changeAssetIdFrom",
    "changeDatabaseIdFrom", "changeAssetFilePathFrom",
    "changeAssetFileVersionFrom", "relocatedBy",
)

# The current-version provenance fields a file's info returns (FileInfoResponseModel).
CURRENT_CHANGE_COLUMNS = (
    "changeSource", "changeUserId", "changeWorkflowId", "changeWorkflowExecutionId", "relocatedBy",
)

#######################
# Utility Functions
#######################


def query_asset_version_history_map(database_id, asset_id):
    """Fetch all change-history records for an asset, keyed by (filePath, versionId).

    Single bulk read on the DatabaseIdAssetIdIndex GSI so per-version enrichment is
    an in-memory lookup (no N+1). Returns {} if the table is unconfigured or empty, and None when the read
    fails, so no version is given a change source it was not read with (#2151). Best-effort: never raises.
    """
    if not asset_file_version_history_table:
        return {}
    result = {}
    try:
        query_kwargs = {
            "IndexName": "DatabaseIdAssetIdIndex",
            "KeyConditionExpression": Key("databaseId:assetId").eq(f"{database_id}:{asset_id}"),
        }
        while True:
            resp = asset_file_version_history_table.query(**query_kwargs)
            for item in resp.get("Items", []):
                result[(item.get("filePath"), item.get("versionId"))] = item
            if "LastEvaluatedKey" in resp:
                query_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
            else:
                break
    except Exception as e:
        logger.exception(f"Failed querying version history for {database_id}:{asset_id}: {e}")
        return None
    return result


# get_version_history_row's answer when the row could not be read: neither a row nor "no row" (#2151).
HISTORY_ROW_UNREADABLE = object()


def get_version_history_row(database_id, asset_id, history_path, version_id):
    """The change-history record of one (file, version), None when it has none, or HISTORY_ROW_UNREADABLE when the
    read fails. Best-effort: never raises."""
    if not asset_file_version_history_table or not version_id:
        return None
    try:
        return asset_file_version_history_table.get_item(Key={
            "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{history_path}",
            "versionId": version_id,
        }).get("Item")
    except Exception as e:
        logger.exception(f"Failed reading version history for {database_id}:{asset_id}: {e}")
        return HISTORY_ROW_UNREADABLE


def apply_history_to_current_version(metadata, history_item):
    """Take the current version's provenance from its change-history record when it has one, as the version
    list does, so a file's info and its version list agree: a version the upgrade relocated shows the
    provenance of the version it was copied from and its relocatedBy, where the object metadata names only the
    relocation. Without a record the object metadata stays. A record that could not be read
    (HISTORY_ROW_UNREADABLE) leaves the fields unknown (None), never what the metadata or the rule would say."""
    if history_item is HISTORY_ROW_UNREADABLE:
        for col in CURRENT_CHANGE_COLUMNS:
            metadata[col] = None
        return metadata
    if not history_item:
        return metadata
    for col in CURRENT_CHANGE_COLUMNS:
        metadata[col] = history_item.get(col) or None
    return metadata


def apply_change_fields_to_version(version_dict, history_item):
    """Overlay change-provenance columns from a history record onto a version dict.

    Missing history_item leaves the fields as they are (fill_version_change_fields then gives the version
    the change source its own metadata names, or direct).
    """
    if not history_item:
        return version_dict
    for col in CHANGE_HISTORY_COLUMNS:
        if history_item.get(col):
            version_dict[col] = history_item[col]
    return version_dict


def history_key(history_path, version_id):
    """The (filePath, versionId) a version's change-history row is keyed by, as query_asset_version_history_map
    returns it: an object of a bucket without versioning has the version id 'null'."""
    return (history_path, version_id or "null")


def get_version_history_rows(database_id, asset_id, keys):
    """The change-history rows of the given (filePath, versionId) keys of one asset, keyed by them, and the set of
    keys whose row could not be read (a failed batch, or keys still unprocessed after
    VERSION_HISTORY_BATCH_GET_ATTEMPTS): one BatchGetItem per VERSION_HISTORY_BATCH_GET_SIZE keys, never one read
    per version. Best-effort: never raises."""
    rows, unread = {}, set()
    wanted = list(dict.fromkeys(history_key(path, vid) for path, vid in keys if path))
    if not asset_file_version_history_table_name or not wanted:
        return rows, unread
    for start in range(0, len(wanted), VERSION_HISTORY_BATCH_GET_SIZE):
        batch = wanted[start:start + VERSION_HISTORY_BATCH_GET_SIZE]
        request = {asset_file_version_history_table_name: {"Keys": [
            {"databaseId:assetId:filePath": f"{database_id}:{asset_id}:{path}", "versionId": vid}
            for path, vid in batch]}}
        try:
            for _ in range(VERSION_HISTORY_BATCH_GET_ATTEMPTS):
                response = dynamodb.batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(asset_file_version_history_table_name, []):
                    rows[history_key(item.get("filePath"), item.get("versionId"))] = item
                request = response.get("UnprocessedKeys") or {}
                if not request:
                    break
            prefix = f"{database_id}:{asset_id}:"
            for left in (request.get(asset_file_version_history_table_name) or {}).get("Keys", []):
                unread.add(history_key(str(left["databaseId:assetId:filePath"])[len(prefix):], left["versionId"]))
            if request:
                logger.warning(f"Version history rows of {database_id}:{asset_id} left unread after "
                               f"{VERSION_HISTORY_BATCH_GET_ATTEMPTS} attempts")
        except Exception as e:
            unread.update(batch)
            logger.warning(f"Failed reading version history rows of {database_id}:{asset_id}: {e}")
    return rows, unread


def version_metadata_change_fields(bucket, key, version_id):
    """The change fields an object version's own user metadata names (one HeadObject of that version), or None
    when the version cannot be read: its change source is then unknown, never direct (#2151). A version id of
    "null" (the version written before the bucket had versioning) is read by that id, as a later version or a delete
    marker may be current; only an entry without a version id reads the key's current version."""
    head_kwargs = {"Bucket": bucket, "Key": key}
    if version_id:
        head_kwargs["VersionId"] = version_id
    try:
        metadata = s3_client.head_object(**head_kwargs).get("Metadata", {}) or {}
    except Exception as e:
        logger.warning(f"Could not read the metadata of version {version_id} of {key}; its change source is "
                       f"left unknown: {e}")
        return None
    return change_fields_from_metadata(metadata)


class VersionEntry(NamedTuple):
    """One file version or delete marker whose change fields fill_version_change_fields sets."""
    target: Dict
    key: str
    history_path: str
    version_id: Optional[str]
    is_marker: bool
    # The change fields already read from this version's own metadata, so it is not read again
    known_fields: Optional[Dict] = None
    # False for a version no longer in Amazon S3 (a permanently deleted snapshot file): it is not read
    readable: bool = True


def fill_version_change_fields(bucket, entries, rows, unread=frozenset()):
    """Give every file version or delete marker in `entries` its change fields, by one rule (#2151): its change-
    history row when it has one; else, for a version, the change source its own metadata names (one HeadObject of
    that version, MAX_PARALLEL_S3_WORKERS at a time, only for versions without a row and not already read); else
    direct. A delete marker carries no metadata, so one whose row lookup found none is direct.

    A read that fails never becomes direct: an entry whose row could not be read (rows None, or its key in
    `unread`), a version whose HeadObject fails, and a version no longer in Amazon S3 without a row keep their
    change fields None (unknown), and each is logged.

    entries: VersionEntry per version or marker.
    rows: the change-history rows by history_key (query_asset_version_history_map or get_version_history_rows),
        or None when they could not be read.
    unread: the history_key of each entry whose row could not be read.
    """
    needs_metadata = []
    unknown = 0
    for entry in entries:
        target = entry.target
        target.update({col: None for col in CHANGE_HISTORY_COLUMNS})
        key = history_key(entry.history_path, entry.version_id)
        if rows is None or key in unread:
            unknown += 1
            continue
        row = rows.get(key)
        if row and row.get("changeSource"):
            for col in CHANGE_HISTORY_COLUMNS:
                target[col] = row.get(col) or None
        elif entry.is_marker:
            target["changeSource"] = VAMS_CHANGE_SOURCE_DIRECT
        elif entry.known_fields is not None:
            target.update(entry.known_fields)
        elif not entry.readable:
            unknown += 1
        else:
            needs_metadata.append(entry)
    if unknown:
        logger.warning(f"{unknown} file version(s) of {bucket} keep no change source: their history row or object "
                       "could not be read")
    if not needs_metadata:
        return

    def _fill(entry):
        fields = version_metadata_change_fields(bucket, entry.key, entry.version_id)
        if fields is not None:
            entry.target.update(fields)

    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_S3_WORKERS, len(needs_metadata))) as executor:
        list(executor.map(_fill, needs_metadata))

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

        # An empty token list carries no authenticated identity, so authorization
        # cannot be evaluated and the request is denied.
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
            raise VAMSAssetNotFoundResponse("Asset not found in database.")

        return asset
    except Exception as e:
        if isinstance(e, VAMSGeneralErrorResponse):
            raise e
        logger.exception(f"Error getting asset with permissions: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving asset.")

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

def get_asset_s3_location(asset: Dict) -> Tuple[str, str]:
    """Extract bucket from asset + s3 asset table, and key from asset location
    
    Args:
        asset: The asset dictionary
        
    Returns:
        Tuple of (bucket, key)
        
    Raises:
        VAMSGeneralErrorResponse: If asset location is missing
    """
    asset_location = asset.get('assetLocation', {})
    bucket_id = asset.get('bucketId')
    
    bucketDetails = get_default_bucket_details(bucket_id)
    
    if not asset_location:
        raise VAMSGeneralErrorResponse("Asset location not found")
    
    bucket = bucketDetails.get("bucketName")
    key = asset_location.get('Key')
    
    if not key:
        raise VAMSGeneralErrorResponse("Asset key not found in asset location")
    
    return bucket, key

def resolve_asset_file_path(asset_base_key: str, file_path: str) -> str:
    """The S3 key a request's file path names in the asset (common.assetLocations.object_key_for_request).

    A path with a leading '/' is the file's path in the asset; a path without one is the file's full key
    when the asset's location holds it, else the path in the asset. A single-file location's paths name
    its object, its previews and its companion folder {key}/.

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

def nested_locations_for(asset: Dict, bucket: str, base_key: str, destructive: bool = False,
                         include_shared: bool = False) -> NestedLocations:
    """The stored locations of other assets nested in this asset's location: the files they hold belong to
    those assets, so this asset's file operations leave them alone (``fileAttribution.nested_locations_of_asset``;
    ``destructive`` for a delete, archive or move, ``include_shared`` for a write, which also names another live
    asset on the same location)."""
    return nested_locations_of_asset(asset_table, buckets_table, asset, bucket, base_key, destructive=destructive,
                                     include_shared=include_shared, asset_table_name=asset_database_table_name)


def refuse_nested_key(nested: Optional[NestedLocations], key: str, message: str,
                      shared_message: str = SHARED_PATH_REFUSAL) -> None:
    """Answer a path that resolves to a nested asset's file as the operation answers a missing file, and an
    operation on a key another live asset's location also holds with `shared_message` (SHARED_PATH_REFUSAL for
    a destructive operation, SHARED_LOCATION_WRITE_REFUSAL for a write)."""
    if nested is None or nested.holder(key) is None:
        return
    if nested.is_shared_key(key):
        raise VAMSGeneralErrorResponse(shared_message)
    raise VAMSGeneralErrorResponse(message)


def refuse_unwritable_key(asset: Dict, bucket: str, base_key: str, key: str, message: str) -> None:
    """Refuse a write of `key` through this asset before anything is written: a nested asset's key with
    `message`, a key of a location another live asset also holds with SHARED_LOCATION_WRITE_REFUSAL (bucket
    sync could not attribute the written file to either asset)."""
    refuse_nested_key(nested_locations_for(asset, bucket, base_key, include_shared=True), key, message,
                      shared_message=SHARED_LOCATION_WRITE_REFUSAL)


def _keep_aux(keep: Optional[Callable[[str], bool]], nested: Optional[NestedLocations],
              database_id: str) -> Optional[Callable[[str], bool]]:
    """An auxiliary-key filter that also leaves out the auxiliary data of a nested asset of the same database."""
    if not nested:
        return keep
    return lambda aux_key: (keep is None or keep(aux_key)) and nested.keep_aux(database_id, aux_key)


def _prefix_holds_folder_entry(bucket: str, prefix: str, location: str, folder: Optional[str],
                               versions: bool = False, nested: Optional[NestedLocations] = None) -> bool:
    """Whether a listing of ``prefix`` returns a key held in ``folder``: a current object, or with ``versions``
    any version or delete marker. Without a single-file folder the first key decides. A single-file folder
    named like the file is listed without its trailing ``/``, where keys that only start with its name
    (``{key}/{name}.bak*``) sort first, so the listing pages until a held key or its end."""
    operation = 'list_object_versions' if versions else 'list_objects_v2'
    if folder is None:
        response = getattr(s3_client, operation)(Bucket=bucket, Prefix=prefix, MaxKeys=1)
        entries = (response.get('Versions', []) + response.get('DeleteMarkers', [])) if versions \
            else response.get('Contents', [])
        if any(_held_in_folder(location, None, entry['Key'], nested) for entry in entries):
            return True
        if not nested or response.get('IsTruncated') is not True:
            return False
    for page in s3_client.get_paginator(operation).paginate(Bucket=bucket, Prefix=prefix):
        entries = (page.get('Versions', []) + page.get('DeleteMarkers', [])) if versions else page.get('Contents', [])
        if any(_held_in_folder(location, folder, entry['Key'], nested) for entry in entries):
            return True
    return False

def _held_in_folder(location: str, folder: Optional[str], key: str,
                    nested: Optional[NestedLocations] = None) -> bool:
    """Whether the location holds a key, under an asset-relative folder path when one is given, and no
    location nested in it does."""
    held = contains(location, key) if folder is None else in_folder(location, folder, key)
    return held and (not nested or nested.keep(key))

def _relative_to_location(base_key: str, key: str) -> str:
    """The asset-relative path ('/...') of an S3 key in an asset's location: the path the file is listed at and
    its records are keyed by (common.assetLocations.relative_path_in, which reads a stored location without its
    leading '/'). In a folder location a key spelled with the stored location's leading '/' keeps the path after
    it."""
    path = relative_path_in(base_key, key)
    if path:
        return path
    if base_key and is_folder_location(base_key) and key.startswith(base_key):
        return '/' + key[len(base_key):]
    return '/' + key

def _is_missing_object_error(e: ClientError) -> bool:
    """Return True when a ClientError reports the S3 object as missing.

    HeadObject reports a missing key as 404 / NotFound while GetObject reports
    NoSuchKey, so callers deciding between "not found" and "archived" accept
    all three spellings.
    """
    return e.response.get('Error', {}).get('Code') in ('NoSuchKey', '404', 'NotFound')

def is_file_archived(bucket: str, key: str, version_id: str = None) -> bool:
    """Determine if file is archived based on S3 delete markers.

    Delegates to the shared head_object-based helper, which is O(1) per check
    regardless of how many versions the key has.
    """
    return is_object_version_archived(bucket, key, version_id, client=s3_client)

def filter_archived_files(file_list: List[Dict], include_archived: bool = False) -> List[Dict]:
    """Filter out archived files unless explicitly requested
    
    Args:
        file_list: List of file dictionaries
        include_archived: Whether to include archived files
        
    Returns:
        Filtered list of files
    """
    if include_archived:
        return file_list
    
    return [f for f in file_list if not f.get('isArchived', False)]

def check_destination_file_exists(bucket: str, key: str, path_display: str) -> bool:
    """Check if a destination file exists in S3, with improved error handling for new folders
    
    Args:
        bucket: The S3 bucket
        key: The S3 object key
        path_display: The path to display in error messages
        
    Returns:
        True if file exists, False if it doesn't exist
        
    Raises:
        VAMSGeneralErrorResponse: For errors other than 'file not found'
    """
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        # A missing object is the answer this check exists to give
        if _is_missing_object_error(e):
            return False
        # For any other error, log details and raise a user-friendly message
        logger.exception(f"Error checking destination file {key} in bucket {bucket}: {e}")
        raise VAMSGeneralErrorResponse(f"Error accessing destination path. Please verify the folder exists.")

def build_change_metadata(change_source, user_id, from_db=None, from_asset=None, from_path=None, from_version=None):
    """Build a full change-provenance metadata dict for a new file version.

    Every provenance key is set explicitly (relevant ones filled, the rest blank)
    so stale values from a prior version never carry forward on a REPLACE copy.

    Args:
        change_source: One of the VAMS change source values.
        user_id: Acting user id; None falls back to "SYSTEM_USER".
        from_db/from_asset/from_path: Source provenance for copy/move/rename.
        from_version: Source S3 version id for copy/move/rename/revert, or the
            version a metadata-only rewrite was copied from.

    Returns:
        Dict of all vams-change* keys.
    """
    # Source path as a leading-slash asset-relative path (blank when not provided).
    normalized_from_path = normalize_history_file_path(from_path) if from_path else ""
    return {
        VAMS_CHANGE_SOURCE_METADATA_KEY: change_source,
        VAMS_CHANGE_USER_ID_METADATA_KEY: user_id or SYSTEM_USER_ID,
        VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY: "",
        VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY: "",
        VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY: from_asset or "",
        VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY: from_db or "",
        VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY: normalized_from_path,
        VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY: from_version or "",
    }


def classify_move_change_source(source_path, dest_path):
    """Return fileRename if the parent directory is unchanged, else fileMove."""
    src_parent = source_path.rsplit("/", 1)[0] if "/" in source_path else ""
    dest_parent = dest_path.rsplit("/", 1)[0] if "/" in dest_path else ""
    return VAMS_CHANGE_SOURCE_FILE_RENAME if src_parent == dest_parent else VAMS_CHANGE_SOURCE_FILE_MOVE

def copy_s3_object(source_bucket: str, source_key: str, dest_bucket: str, dest_key: str, source_asset_id: str = None, source_database_id: str = None, dest_asset_id: str = None, dest_database_id: str = None, change_source: str = None, change_user_id: str = None, source_rel_path: str = None,
                   raise_metadata_refusal: bool = False) -> bool:
    """Copy an S3 object from one location to another, handling large files with multipart copy

    Args:
        source_bucket: Source bucket
        source_key: Source key
        dest_bucket: Destination bucket
        dest_key: Destination key
        source_asset_id: Source asset ID (optional)
        source_database_id: Source database ID (optional)
        dest_asset_id: Destination asset ID (optional)
        dest_database_id: Destination database ID (optional)
        change_source: Change source for provenance tracking (optional)
        change_user_id: User ID for provenance tracking (optional)
        source_rel_path: Source relative path for provenance tracking (optional)
        raise_metadata_refusal: Raise the metadata refusal message instead of returning False when
            Amazon S3 cannot store the destination's user metadata (optional)

    Returns:
        True if successful, False otherwise

    Raises:
        VAMSGeneralErrorResponse: With ``raise_metadata_refusal``, when the user metadata is refused
    """
    try:
        # Check if we need to update metadata (when copying to a different asset or tracking provenance)
        if change_source or \
           (source_asset_id and dest_asset_id and source_asset_id != dest_asset_id) or \
           (source_database_id and dest_database_id and source_database_id != dest_database_id):

            # Get existing metadata from source object
            source_object = s3_client.head_object(Bucket=source_bucket, Key=source_key)
            metadata = source_object.get('Metadata', {}).copy()

            # Update assetid and databaseid fields while preserving other metadata
            if dest_asset_id:
                metadata[ASSET_ID_METADATA_KEY] = dest_asset_id
            if dest_database_id:
                metadata[DATABASE_ID_METADATA_KEY] = dest_database_id

            # Overlay change provenance metadata last (so new values win over stale ones)
            if change_source:
                provenance = build_change_metadata(
                    change_source,
                    change_user_id,
                    from_db=source_database_id,
                    from_asset=source_asset_id,
                    from_path=source_rel_path,
                    from_version=source_object.get('VersionId')
                )
                metadata.update(provenance)

            # Copy with updated metadata - uses managed transfer which handles multipart for large files
            s3_resource.meta.client.copy(
                CopySource={'Bucket': source_bucket, 'Key': source_key},
                Bucket=dest_bucket,
                Key=dest_key,
                ExtraArgs={
                    **replace_metadata_copy_args(source_object, metadata),
                    # Grant the destination bucket owner full control so an object written
                    # into a cross-account asset bucket is owned/readable by that account.
                    'ACL': 'bucket-owner-full-control'
                }
            )
        else:
            # Standard copy with preserved metadata - uses managed transfer which handles multipart for large files
            s3_resource.meta.client.copy(
                CopySource={'Bucket': source_bucket, 'Key': source_key},
                Bucket=dest_bucket,
                Key=dest_key,
                # Grant the destination bucket owner full control so an object written
                # into a cross-account asset bucket is owned/readable by that account.
                ExtraArgs={'ACL': 'bucket-owner-full-control'}
            )
        return True
    except Exception as e:
        if raise_metadata_refusal:
            # A base file's copy; a preview copy that is refused keeps returning False
            raise_if_storage_access_denied(e, "a file copy")
        if raise_metadata_refusal and is_metadata_refusal(e):
            logger.warning(f"Object metadata refused copying S3 object to {dest_key}: {type(e).__name__}")
            raise VAMSGeneralErrorResponse(METADATA_REFUSED_MESSAGE)
        logger.exception(f"Error copying S3 object from {source_key} to {dest_key}: {e}")
        return False

def aux_bucket_asset_file_base(database_id: str, asset_file_key: str) -> str:
    """Auxiliary-bucket base prefix holding the derived data for one asset file.

    Auxiliary objects live under the database-scoped per-file layout
    ``{databaseId}/{assetFileKey}/``; workflow preview/viewer data lands in the
    ``preview`` subfolder of that base (see
    ``common.workflows.executionRecords.aux_preview_file_prefix``, the writer of that
    layout). ``asset_file_key`` is the full asset-bucket key, so a custom asset base
    prefix is preserved; passing a folder key scopes the result to every file beneath it.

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

def _single_file_location_prefixes(location: str) -> List[str]:
    """The S3 prefixes that list what a single-file location holds besides its object: its own previews
    (``{key}.previewFile.``) and its companion folder (``{key}/``)."""
    return [location + PREVIEW_FILE_PATTERN, location + '/']

# The continuation token of a single-file location's first page when the object fills it: the next
# request lists the companion folder {key}/ from its start. It is never passed to Amazon S3, and it names
# no prefix (':' is in no S3 continuation token), so it cannot select keys outside the location.
COMPANION_FOLDER_START_TOKEN = "vams:companion-folder-start"

def _list_single_file_location_page(bucket: str, location: str, list_params: Dict) -> Dict:
    """One listing page of a single-file location, in the shape of a ListObjectsV2 response.

    The first page (no continuation token) holds the object, read with a one-key listing of its own
    key, and its own previews ``{key}.previewFile.{ext}`` (VAMS writes one per preview image format). The file
    list attaches previews to their file rather than listing them, so they take no place on the page;
    reading them with the object keeps the object's preview on the page that lists it. The rest of the
    page lists the companion folder ``{key}/``. When the object fills the page, the page lists no
    companion entry: if the folder holds a key (a one-key probe), the page's token is
    COMPANION_FOLDER_START_TOKEN, which the next request maps to a listing of ``{key}/`` from its start.
    Later pages list ``{key}/`` with Amazon S3's own continuation token. Every listing names a prefix
    derived from the location, never from the token, so no page holds more than ``MaxKeys`` files and no
    token reaches outside the location.
    """
    size = max(1, int(list_params['MaxKeys']))
    token = list_params.get('ContinuationToken')
    folder_prefix = location + '/'
    contents: List[Dict] = []
    if not token:
        head = s3_client.list_objects_v2(Bucket=bucket, Prefix=location, MaxKeys=1)
        contents.extend(obj for obj in head.get('Contents', []) if obj['Key'] == location)
        previews = s3_client.get_paginator('list_objects_v2').paginate(
            Bucket=bucket, Prefix=location + PREVIEW_FILE_PATTERN, Delimiter='/')
        for preview_page in previews:
            contents.extend(preview_page.get('Contents', []))
    room = size - sum(1 for obj in contents if obj['Key'] == location)
    if room <= 0:
        page = {'Contents': contents}
        probe = s3_client.list_objects_v2(Bucket=bucket, Prefix=folder_prefix, MaxKeys=1)
        if probe.get('Contents'):
            page['NextContinuationToken'] = COMPANION_FOLDER_START_TOKEN
        return page
    folder_params = {'Bucket': bucket, 'Prefix': folder_prefix, 'MaxKeys': room}
    if token and token != COMPANION_FOLDER_START_TOKEN:
        folder_params['ContinuationToken'] = token
    folder = s3_client.list_objects_v2(**folder_params)
    contents.extend(folder.get('Contents', []))
    page = {'Contents': contents}
    if 'NextContinuationToken' in folder:
        page['NextContinuationToken'] = folder['NextContinuationToken']
    return page

def _call_with_keep(operation: Callable, *args, keep: Optional[Callable[[str], bool]] = None):
    """Call an auxiliary-data operation, passing ``keep`` only when there is one (folder assets need none)."""
    return operation(*args) if keep is None else operation(*args, keep=keep)

def delete_assetAuxiliary_files(prefix, keep: Optional[Callable[[str], bool]] = None):
    """Permanently delete the auxiliary files under a prefix, with every version and delete marker

    The auxiliary bucket is versioned, so a delete that names no VersionId would only hide the data.
    Failures are logged, not raised.

    Args:
        prefix: Auxiliary-bucket prefix (see aux_bucket_asset_file_base); a trailing '/' is added
        keep: Optional predicate (see aux_owner_filter); only the keys it accepts are deleted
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

def move_auxiliary_files(source_key: str, dest_key: str, keep: Optional[Callable[[str], bool]] = None) -> None:
    """Move auxiliary files from source prefix to destination prefix.
    Silently logs errors if operations fail.
    
    Args:
        source_key: Source key prefix
        dest_key: Destination key prefix
    """
    try:
        # List all objects with the source prefix in auxiliary bucket
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=asset_aux_bucket_name, Prefix=source_key):
            if 'Contents' not in page:
                # No auxiliary files found, nothing to move
                return
                
            for obj in page.get('Contents', []):
                source_aux_key = obj['Key']
                if keep is not None and not keep(source_aux_key):
                    continue
                
                # Calculate the destination key by replacing the source prefix with destination prefix
                dest_aux_key = source_aux_key.replace(source_key, dest_key, 1)
                
                try:
                    # Copy to new location
                    s3_resource.meta.client.copy(
                        CopySource={'Bucket': asset_aux_bucket_name, 'Key': source_aux_key},
                        Bucket=asset_aux_bucket_name,
                        Key=dest_aux_key
                    )
                    
                    # Delete from old location
                    s3_client.delete_object(
                        Bucket=asset_aux_bucket_name,
                        Key=source_aux_key
                    )
                    
                    logger.info(f"Successfully moved auxiliary file from {source_aux_key} to {dest_aux_key}")
                except Exception as e:
                    # Log error but continue with other files
                    logger.warning(f"Error moving auxiliary file {source_aux_key} to {dest_aux_key}: {e}")
                    
    except Exception as e:
        # Log error but don't raise exception to caller
        logger.warning(f"Error processing auxiliary files for move operation: {e}")

def copy_auxiliary_files(source_key: str, dest_key: str, keep: Optional[Callable[[str], bool]] = None) -> None:
    """Copy auxiliary files from source prefix to destination prefix.
    Silently logs errors if operations fail.
    
    Args:
        source_key: Source key prefix
        dest_key: Destination key prefix
    """
    try:
        # List all objects with the source prefix in auxiliary bucket
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=asset_aux_bucket_name, Prefix=source_key):
            if 'Contents' not in page:
                # No auxiliary files found, nothing to copy
                return
                
            for obj in page.get('Contents', []):
                source_aux_key = obj['Key']
                if keep is not None and not keep(source_aux_key):
                    continue
                
                # Calculate the destination key by replacing the source prefix with destination prefix
                dest_aux_key = source_aux_key.replace(source_key, dest_key, 1)
                
                try:
                    # Copy to new location
                    s3_resource.meta.client.copy(
                        CopySource={'Bucket': asset_aux_bucket_name, 'Key': source_aux_key},
                        Bucket=asset_aux_bucket_name,
                        Key=dest_aux_key
                    )
                    
                    logger.info(f"Successfully copied auxiliary file from {source_aux_key} to {dest_aux_key}")
                except Exception as e:
                    # Log error but continue with other files
                    logger.warning(f"Error copying auxiliary file {source_aux_key} to {dest_aux_key}: {e}")
                    
    except Exception as e:
        # Log error but don't raise exception to caller
        logger.warning(f"Error processing auxiliary files for copy operation: {e}")

def delete_s3_object(bucket: str, key: str) -> bool:
    """Permanently delete an S3 object (current version only)

    Args:
        bucket: The S3 bucket
        key: The S3 object key

    Returns:
        True if successful, False otherwise
    """
    try:
        s3_client.delete_object(
            Bucket=bucket,
            Key=key
        )
        return True
    except Exception as e:
        logger.exception(f"Error deleting S3 object {key}: {e}")
        return False

def archive_s3_object(bucket: str, key: str) -> Optional[str]:
    """Archive an S3 object (soft delete) and return the new delete-marker VersionId.

    On a versioned bucket, deleting the current version creates a delete marker;
    its VersionId is returned so callers (e.g. change-history) can key provenance to
    the exact version that represents the archive. Returns "null" on success when the
    bucket is not versioned (no marker id), or None on failure.

    Args:
        bucket: The S3 bucket
        key: The S3 object key

    Returns:
        The delete-marker VersionId, "null" if versioning is off, or None on failure.
    """
    try:
        response = s3_client.delete_object(
            Bucket=bucket,
            Key=key
        )
        return response.get('VersionId', 'null')
    except Exception as e:
        logger.exception(f"Error archiving S3 object {key}: {e}")
        return None

def delete_s3_object_all_versions(bucket: str, key: str) -> bool:
    """Permanently delete an S3 object and all its versions

    Args:
        bucket: The S3 bucket
        key: The S3 object key

    Returns:
        True if successful, False otherwise
    """
    try:
        paginator = s3_client.get_paginator('list_object_versions')
        for page in paginator.paginate(Bucket=bucket, Prefix=key):
            # Delete all versions
            for version in page.get('Versions', []):
                if version['Key'] == key:
                    s3_client.delete_object(
                        Bucket=bucket,
                        Key=key,
                        VersionId=version['VersionId']
                    )
                    logger.info(f"Deleted version {version['VersionId']} of {key}")

            # Delete all delete markers
            for marker in page.get('DeleteMarkers', []):
                if marker['Key'] == key:
                    s3_client.delete_object(
                        Bucket=bucket,
                        Key=key,
                        VersionId=marker['VersionId']
                    )
                    logger.info(f"Deleted delete marker {marker['VersionId']} of {key}")

        return True
    except Exception as e:
        logger.exception(f"Error deleting all versions of S3 object {key}: {e}")
        return False

def delete_s3_prefix(bucket: str, prefix: str) -> List[str]:
    """Permanently delete all objects under a prefix (current versions only)
    
    Args:
        bucket: The S3 bucket
        prefix: The S3 key prefix
        
    Returns:
        List of deleted file keys
    """
    deleted_files = []
    
    try:
        # List all objects with the prefix
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get('Contents', []):
                key = obj['Key']
                
                # Skip if it's a folder marker (key ends with '/')
                if key.endswith('/'):
                    continue
                
                # Delete the object
                if delete_s3_object(bucket, key):
                    deleted_files.append(key)
    
    except Exception as e:
        logger.exception(f"Error deleting files under prefix {prefix}: {e}")
    
    return deleted_files


# A file record cleanup reads each file's rows up to this many files, and the asset's rows above it
FILE_RECORDS_PER_FILE_QUERY_LIMIT = 100
# Rows read, and deleted, per page when a cleanup reads the asset's rows
FILE_RECORDS_DELETE_PAGE_SIZE = 500

# Answers for a delete Amazon S3 does not complete. Generic: they name no key, bucket or path.
FILE_DELETE_INCOMPLETE_MESSAGE = (
    "Error deleting file: the file could not be fully deleted from the asset's storage. Check that VAMS "
    "can delete objects in the asset's storage bucket (its permissions and any object lock), then try "
    "again. The file and its previews were kept.")
FILE_PREVIEWS_DELETE_INCOMPLETE_MESSAGE = (
    "Error deleting file: the file was deleted, but its previews could not all be deleted from the asset's "
    "storage. Check that VAMS can delete objects in the asset's storage bucket (its permissions and any "
    "object lock), then delete the file again to remove the previews that were kept.")
PREFIX_DELETE_INCOMPLETE_MESSAGE = (
    "Error deleting files: the files under the prefix could not all be deleted from the asset's storage. "
    "Check that VAMS can delete objects in the asset's storage bucket (its permissions and any object "
    "lock), then try again. The remaining files were kept.")


class S3PrefixDeleteIncomplete(Exception):
    """A prefix delete left at least one object version or delete marker in place.

    ``deleted_keys`` lists the keys whose every version and delete marker is gone, ``failed_keys`` the
    keys that still have one. Both are empty when the prefix could not be listed, so nothing was deleted.
    """

    def __init__(self, deleted_keys: List[str], failed_keys: List[str]):
        super().__init__(f"{len(failed_keys)} key(s) not deleted, {len(deleted_keys)} deleted")
        self.deleted_keys = deleted_keys
        self.failed_keys = failed_keys


def delete_s3_prefix_all_versions(bucket: str, prefix: str, location: Optional[str] = None,
                                  folder: Optional[str] = None,
                                  nested: Optional[NestedLocations] = None) -> List[str]:
    """Permanently delete all objects and their versions under a prefix
    
    Args:
        bucket: The S3 bucket
        prefix: The S3 key prefix. When it names the whole ``location`` (no ``folder``), the location's own
            prefixes are listed instead, under the keys the file routes use
        location: The asset location the deleted keys must belong to (``common.assetLocations``)
        folder: An asset-relative folder path of the location the deleted keys must sit under
        nested: The locations of other assets nested in ``location``; their keys are not deleted
        
    Returns:
        List of deleted file keys

    Raises:
        S3PrefixDeleteIncomplete: The prefix is empty or the root, or the prefix could not be listed, or a key keeps a version or delete
            marker. It names the keys that were deleted and the keys that were not. A bucket that does
            not exist is an empty listing, not a failure.
    """
    # An empty or root prefix names the whole bucket, never one asset's files: refuse it before anything is
    # listed, with nothing deleted. The same refusal applies to a root location, which would list from the root.
    if not normalize_location(prefix) or not normalize_location(location if location is not None else prefix):
        logger.error("Refusing to delete all versions under an empty or root prefix")
        raise S3PrefixDeleteIncomplete([], [])

    # Collect unique keys across all pages (versions and delete markers)
    keys_to_delete = []
    processed_keys = set()

    try:
        # Get all object versions under the prefix
        paginator = s3_client.get_paginator('list_object_versions')

        def list_versions(list_prefix, cap=None):
            if cap:
                response = s3_client.list_object_versions(Bucket=bucket, Prefix=list_prefix, MaxKeys=cap)
                return response.get('Versions', []) + response.get('DeleteMarkers', [])
            return (entry for page in paginator.paginate(Bucket=bucket, Prefix=list_prefix)
                    for entry in page.get('Versions', []) + page.get('DeleteMarkers', []))

        # A whole location is read through its own prefixes, which hold the keys the file routes use: a single-file
        # location lists no key that only shares its characters, and a location stored with a leading '/' lists the
        # keys without it. Any other prefix, such as a folder of the location, is listed as given and filtered
        whole_location = location is not None and folder is None and (
            not is_folder_location(location) or normalize_location(prefix) == normalize_location(location))
        if whole_location:
            entries = held_objects(location, list_versions)
        else:
            entries = list_versions(prefix)

        for entry in entries:
            key = entry['Key']
            if location is not None and not _held_in_folder(location, folder, key, nested):
                continue
            if key not in processed_keys:
                processed_keys.add(key)
                keys_to_delete.append(key)
    except ClientError as e:
        # A bucket that no longer exists holds nothing, so there is nothing left to delete
        if e.response.get('Error', {}).get('Code') == 'NoSuchBucket':
            logger.warning(f"Bucket {bucket} does not exist, so nothing is left to delete under prefix {prefix}")
            return []
        logger.exception(f"Error listing object versions under prefix {prefix}: {e}")
        raise S3PrefixDeleteIncomplete([], []) from e
    except Exception as e:
        logger.exception(f"Error listing object versions under prefix {prefix}: {e}")
        raise S3PrefixDeleteIncomplete([], []) from e

    deleted_files = []
    failed_files = []

    # Delete each key's versions in parallel; per-key work is independent
    if keys_to_delete:
        max_workers = min(MAX_PARALLEL_S3_WORKERS, len(keys_to_delete))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            results = list(executor.map(
                lambda key: (key, delete_s3_object_all_versions(bucket, key)),
                keys_to_delete
            ))
        for key, ok in results:
            (deleted_files if ok else failed_files).append(key)

    # Check if the prefix folder itself exists and delete it if it does, unless the listing returned it
    # Ensure the prefix ends with a slash for folder check
    folder_prefix = prefix if prefix.endswith('/') else prefix + '/'
    if folder_prefix not in processed_keys and (location is None
                                                or _held_in_folder(location, folder, folder_prefix, nested)):
        try:
            # Check if the folder marker exists
            s3_client.head_object(Bucket=bucket, Key=folder_prefix)
            # Delete the folder marker if it exists
            if delete_s3_object_all_versions(bucket, folder_prefix):
                deleted_files.append(folder_prefix)
            else:
                failed_files.append(folder_prefix)
        except ClientError as e:
            # If the folder doesn't exist, that's fine
            if e.response['Error']['Code'] != '404' and e.response['Error']['Code'] != 'NoSuchKey':
                logger.warning(f"Error checking folder marker {folder_prefix}: {e}")
        except Exception as e:
            logger.warning(f"Error checking folder marker {folder_prefix}: {e}")

    if failed_files:
        logger.error(f"{len(failed_files)} key(s) under prefix {prefix} kept a version or delete marker, "
                     f"{len(deleted_files)} deleted")
        raise S3PrefixDeleteIncomplete(deleted_files, failed_files)

    return deleted_files

def archive_s3_prefix(bucket: str, prefix: str, databaseId: str, assetId: str,
                      location: Optional[str] = None, folder: Optional[str] = None,
                      nested: Optional[NestedLocations] = None) -> Dict[str, str]:
    """Archive all objects under a prefix

    Args:
        bucket: The S3 bucket
        prefix: The S3 key prefix
        databaseId: The database ID
        assetId: The asset ID
        location: The asset location the archived keys must belong to (``common.assetLocations``)
        folder: An asset-relative folder path of the location the archived keys must sit under
        nested: The locations of other assets nested in ``location``; their keys are not archived

    Returns:
        Dict mapping each archived file key to its new delete-marker VersionId
        ("null" when the bucket is not versioned). Insertion order is preserved.
    """
    archived_files: Dict[str, str] = {}

    try:
        # List all objects with the prefix
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get('Contents', []):
                key = obj['Key']
                if location is not None and not _held_in_folder(location, folder, key, nested):
                    continue

                # Process folder markers separately
                if key.endswith('/'):
                    # Archive the folder marker
                    marker_version_id = archive_s3_object(bucket, key)
                    if marker_version_id is not None:
                        archived_files[key] = marker_version_id
                    continue

                # Archive the object
                marker_version_id = archive_s3_object(bucket, key)
                if marker_version_id is not None:
                    archived_files[key] = marker_version_id

        # Check if the prefix folder itself exists and archive it if it does
        # Ensure the prefix ends with a slash for folder check
        folder_prefix = prefix if prefix.endswith('/') else prefix + '/'
        if location is None or _held_in_folder(location, folder, folder_prefix, nested):
            try:
                # Check if the folder marker exists
                s3_client.head_object(Bucket=bucket, Key=folder_prefix)
                # Archive the folder marker if it exists
                marker_version_id = archive_s3_object(bucket, folder_prefix)
                if marker_version_id is not None:
                    archived_files[folder_prefix] = marker_version_id
            except ClientError as e:
                # If the folder doesn't exist, that's fine
                if e.response['Error']['Code'] != '404' and e.response['Error']['Code'] != 'NoSuchKey':
                    logger.warning(f"Error checking folder marker {folder_prefix}: {e}")

    except Exception as e:
        logger.exception(f"Error archiving files under prefix {prefix}: {e}")

    return archived_files

def validate_cross_asset_permissions(source_asset: Dict, dest_asset: Dict, claims_and_roles: Dict) -> bool:
    """Validate permissions for operations involving multiple assets (same or cross-database)

    Args:
        source_asset: Source asset dictionary
        dest_asset: Destination asset dictionary
        claims_and_roles: The claims and roles from the request

    Returns:
        True if user has permissions on both assets, False otherwise
    """
    # An empty token list carries no authenticated identity, so authorization
    # cannot be evaluated and the request is denied.
    if len(claims_and_roles["tokens"]) == 0:
        return False

    casbin_enforcer = CasbinEnforcer(claims_and_roles)

    # Need GET permission on source and POST permission on destination, checked against annotated
    # copies so neither record gains an object type
    source_allowed = casbin_enforcer.enforce({**source_asset, 'object__type': 'asset'}, "GET")
    dest_allowed = casbin_enforcer.enforce({**dest_asset, 'object__type': 'asset'}, "POST")

    if not source_allowed:
        raise VAMSAuthorizationDeniedResponse("Not authorized to read from source asset")

    if not dest_allowed:
        raise VAMSAuthorizationDeniedResponse("Not authorized to write to destination asset")

    return True

def move_s3_object(source_bucket: str, source_key: str, dest_bucket: str, dest_key: str, change_source: str = None,
                   change_user_id: str = None, from_db: str = None, from_asset: str = None, from_path: str = None,
                   marker_history: Optional[Dict] = None, raise_metadata_refusal: bool = False) -> bool:
    """Move an S3 object from one location to another

    Args:
        source_bucket: Source bucket
        source_key: Source key
        dest_bucket: Destination bucket
        dest_key: Destination key
        change_source: Change source for provenance tracking (optional)
        change_user_id: User ID for provenance tracking (optional)
        from_db/from_asset/from_path: Source provenance for move/rename (optional)
        marker_history: databaseId, assetId, path (the source's listed path), changeSource and userId of the
            delete marker the move leaves at the source, recorded in the file version history (optional)
        raise_metadata_refusal: Raise the metadata refusal message instead of returning False when
            Amazon S3 cannot store the destination's user metadata; the source is left in place (optional)

    Returns:
        True if successful, False otherwise

    Raises:
        VAMSGeneralErrorResponse: With ``raise_metadata_refusal``, when the user metadata is refused
    """
    try:
        # Check if we need to update metadata for provenance tracking
        if change_source:
            # Get existing metadata from source object
            source_object = s3_client.head_object(Bucket=source_bucket, Key=source_key)
            metadata = source_object.get('Metadata', {}).copy()

            # Overlay change provenance metadata last (so new values win over stale ones)
            provenance = build_change_metadata(
                change_source,
                change_user_id,
                from_db=from_db,
                from_asset=from_asset,
                from_path=from_path,
                from_version=source_object.get('VersionId')
            )
            metadata.update(provenance)

            # Copy with updated metadata - uses managed transfer which handles multipart for large files
            s3_resource.meta.client.copy(
                CopySource={'Bucket': source_bucket, 'Key': source_key},
                Bucket=dest_bucket,
                Key=dest_key,
                ExtraArgs={
                    **replace_metadata_copy_args(source_object, metadata),
                    # Grant the destination bucket owner full control so an object written
                    # into a cross-account asset bucket is owned/readable by that account.
                    'ACL': 'bucket-owner-full-control'
                }
            )
        else:
            # Standard copy with preserved metadata - uses managed transfer which handles multipart for large files
            s3_resource.meta.client.copy(
                CopySource={'Bucket': source_bucket, 'Key': source_key},
                Bucket=dest_bucket,
                Key=dest_key,
                # Grant the destination bucket owner full control so an object written
                # into a cross-account asset bucket is owned/readable by that account.
                ExtraArgs={'ACL': 'bucket-owner-full-control'}
            )

        # Delete the original object
        delete_response = s3_client.delete_object(
            Bucket=source_bucket,
            Key=source_key
        )

        # On a versioned bucket the delete leaves a marker at the source, a version of that file: record who
        # made it, so the version list does not read it as a delete made straight in Amazon S3 (#2151)
        if marker_history and (delete_response or {}).get('DeleteMarker'):
            write_marker_history(marker_history['databaseId'], marker_history['assetId'], marker_history['path'],
                                 delete_response.get('VersionId'), marker_history['userId'],
                                 marker_history['changeSource'])

        return True
    except Exception as e:
        if raise_metadata_refusal:
            # A base file's move; a preview move that is refused keeps returning False
            raise_if_storage_access_denied(e, "a file move")
        if raise_metadata_refusal and is_metadata_refusal(e):
            logger.warning(f"Object metadata refused moving S3 object to {dest_key}: {type(e).__name__}")
            raise VAMSGeneralErrorResponse(METADATA_REFUSED_MESSAGE)
        logger.exception(f"Error moving S3 object from {source_key} to {dest_key}: {e}")
        return False

def process_preview_files(
    operation: str,
    bucket: str,
    source_key: str,
    dest_key: str,
    base_key: str,
    source_asset_id: str = None,
    source_database_id: str = None,
    dest_asset_id: str = None,
    dest_database_id: str = None,
    dest_bucket: str = None,
    source_location: str = None,
    marker_change: Optional[Tuple[str, str]] = None
) -> List[str]:
    """Process preview files for move, copy, or rename operations

    Args:
        operation: Operation type ('move', 'copy', or 'rename')
        bucket: The source S3 bucket
        source_key: Source file key
        dest_key: Destination file key
        base_key: Base key for relative path calculation
        source_asset_id: Source asset ID (for copy operations)
        source_database_id: Source database ID (for copy operations)
        dest_asset_id: Destination asset ID (for copy operations)
        dest_database_id: Destination database ID (for copy operations)
        dest_bucket: Destination S3 bucket (defaults to source bucket if not provided)
        source_location: The source asset's location; preview files outside it are left alone
        marker_change: (change source, user id) recorded for the delete marker a move or rename leaves at each
            preview file's source, with source_database_id, source_asset_id and source_location (optional)

    Returns:
        List of affected preview file paths (source and destination for move/rename)
    """
    if not dest_bucket:
        dest_bucket = bucket
    affected_preview_files = []
    
    # Find preview files for the source file
    logger.info(f"Looking for preview files for base file: {source_key}")
    preview_files = [preview_file for preview_file in find_preview_files_for_base(bucket, source_key)
                     if source_location is None or contains(source_location, preview_file)]
    logger.info(f"Found {len(preview_files)} preview files: {preview_files}")
    
    for preview_file in preview_files:
        # The destination key followed by the preview's own suffix ('.previewFile.{ext}'; every key listed
        # above starts with source_key), so the empty segments of '{location}//q.glb' are kept and its preview
        # is not the preview of the other file '/q.glb'
        preview_dest = dest_key + preview_file[len(source_key):]
        
        logger.info(f"{operation.capitalize()}ing preview file from {preview_file} to {preview_dest}")
        
        # Perform the operation based on type
        if operation == 'move' or operation == 'rename':
            # Use move_s3_object for move and rename operations
            marker_history = None
            if marker_change and source_database_id and source_asset_id and source_location:
                marker_history = {'databaseId': source_database_id, 'assetId': source_asset_id,
                                  'path': _relative_to_location(source_location, preview_file),
                                  'changeSource': marker_change[0], 'userId': marker_change[1]}
            operation_success = move_s3_object(bucket, preview_file, bucket, preview_dest,
                                               marker_history=marker_history)
        elif operation == 'copy':
            # Use copy_s3_object for copy operations
            operation_success = copy_s3_object(
                bucket,
                preview_file,
                dest_bucket,
                preview_dest,
                source_asset_id=source_asset_id,
                source_database_id=source_database_id,
                dest_asset_id=dest_asset_id,
                dest_database_id=dest_database_id
            )
        else:
            logger.error(f"Unknown operation type: {operation}")
            continue
        
        if operation_success:
            # Get relative paths for reporting
            rel_preview_source = _relative_to_location(base_key, preview_file)
                
            rel_preview_dest = _relative_to_location(base_key, preview_dest)
            
            # For move/rename, include both source and dest; for copy, only dest
            if operation == 'move' or operation == 'rename':
                affected_preview_files.append(rel_preview_source)
                affected_preview_files.append(rel_preview_dest)
            else:  # copy
                affected_preview_files.append(rel_preview_dest)
                
            logger.info(f"Successfully {operation}d preview file from {rel_preview_source} to {rel_preview_dest}")
        else:
            logger.error(f"Failed to {operation} preview file from {preview_file} to {preview_dest}")
    
    return affected_preview_files

# Function removed as asset versioning is now a standalone capability

def get_s3_object_metadata(bucket: str, key: str, include_versions: bool = False) -> Dict:
    """Get detailed metadata for an S3 object

    Args:
        bucket: The S3 bucket
        key: The S3 object key
        include_versions: Whether to include version history

    Returns:
        Dictionary containing object metadata and versions if requested

    Raises:
        VAMSGeneralErrorResponse: If object not found or error retrieving metadata
    """
    try:
        # Get object metadata
        response = s3_client.head_object(Bucket=bucket, Key=key)

        # Extract basic metadata. currentVersionId is not part of the response model: get_file_info reads
        # the current version's history row by it.
        result = {
            'currentVersionId': response.get('VersionId'),
            'fileName': os.path.basename(key),
            'key': key,
            'relativePath': '/' + key.split('/', 1)[1] if '/' in key else key,
            'isFolder': key.endswith('/'),
            'size': response.get('ContentLength'),
            'contentType': response.get('ContentType'),
            'lastModified': response['LastModified'].isoformat(),
            'etag': response.get('ETag', '').strip('"'),
            'storageClass': response.get('StorageClass', 'STANDARD'),
            'isArchived': is_file_archived(bucket, key)
        }
        
        # Add primaryType and current-version change provenance from S3 metadata
        # (only for non-folder objects). changeSource/changeUserId and the workflow
        # ids come straight from the live object metadata already fetched here — no
        # extra DynamoDB read; get_file_info then takes them from the version's history
        # row when it has one. A version without a vams-changesource was written straight
        # to Amazon S3 or by VAMS before v2.6.0, which stamped none, so its source is
        # direct (#2151). The workflow ids are stamped only by workflow output writes and
        # are blank on every other change source.
        if not result['isFolder']:
            metadata = response.get('Metadata', {})
            primary_type = decode_metadata_value(metadata.get(VAMS_PRIMARY_TYPE_METADATA_KEY, ''))
            result['primaryType'] = primary_type if primary_type else None
            change_fields = change_fields_from_metadata(metadata)
            for col in CURRENT_CHANGE_COLUMNS:
                result[col] = change_fields.get(col)
        else:
            result['primaryType'] = None
            result['changeSource'] = None
            result['changeUserId'] = None
            result['changeWorkflowId'] = None
            result['changeWorkflowExecutionId'] = None
        
        # Include version history if requested
        if include_versions:
            try:
                # Page through the full version history so files with many
                # versions are not silently truncated.
                versions_response = list_all_object_versions(bucket, key, client=s3_client)

                versions = []
                # Content versions
                for version in versions_response.get('Versions', []):
                    if version['Key'] == key:
                        version_info = {
                            'versionId': version['VersionId'],
                            'lastModified': version['LastModified'].isoformat(),
                            'size': version['Size'],
                            'isLatest': version['IsLatest'],
                            'storageClass': version.get('StorageClass', 'STANDARD'),
                            'etag': version.get('ETag', '').strip('"'),
                            'isArchived': False
                        }
                        versions.append(version_info)

                # Delete markers (intermediate archive points). These must be included
                # even for a currently-live file so the full archive/unarchive history
                # is visible, not only when the file is currently archived.
                for marker in versions_response.get('DeleteMarkers', []):
                    if marker['Key'] == key:
                        version_info = {
                            'versionId': marker['VersionId'],
                            'lastModified': marker['LastModified'].isoformat(),
                            'size': 0,
                            'isLatest': marker['IsLatest'],
                            'storageClass': 'STANDARD',
                            'etag': None,
                            'isArchived': True
                        }
                        versions.append(version_info)

                # Sort versions by date (newest first)
                versions.sort(key=lambda x: x['lastModified'], reverse=True)
                result['versions'] = versions
            except Exception as e:
                logger.warning(f"Error retrieving version history for {key}: {e}")
                # Continue without version history
        
        return result
    
    except ClientError as e:
        logger.exception(f"Error getting S3 object metadata: {e}")
        if _is_missing_object_error(e):
            # Check if the file is archived (has delete markers)
            try:
                # Page through the full version history so archive status and
                # version history are accurate for files with many versions.
                versions_response = list_all_object_versions(bucket, key, client=s3_client)

                # Check if the file has any delete markers or versions
                has_delete_markers = any(marker['Key'] == key for marker in versions_response.get('DeleteMarkers', []))
                has_versions = any(version['Key'] == key for version in versions_response.get('Versions', []))
                
                if has_delete_markers or has_versions:
                    # File exists but is archived, construct metadata. Its current version is the delete
                    # marker, whose change source get_file_info takes from the marker's history row; a
                    # marker carries no metadata, so one without a row was made straight in Amazon S3 (#2151)
                    current_marker = next((marker for marker in versions_response.get('DeleteMarkers', [])
                                           if marker['Key'] == key and marker.get('IsLatest')), None)
                    result = {
                        'fileName': os.path.basename(key),
                        'key': key,
                        'relativePath': '/' + key.split('/', 1)[1] if '/' in key else key,
                        'isFolder': key.endswith('/'),
                        'isArchived': True,
                        'storageClass': 'STANDARD'
                    }
                    if current_marker and not result['isFolder']:
                        result['currentVersionId'] = current_marker['VersionId']
                        result['changeSource'] = VAMS_CHANGE_SOURCE_DIRECT
                    
                    # Find the latest version to get additional metadata
                    latest_version = None
                    for version in versions_response.get('Versions', []):
                        if version['Key'] == key:
                            if latest_version is None or version['LastModified'] > latest_version['LastModified']:
                                latest_version = version
                    
                    # Add size and other metadata if available
                    if latest_version:
                        result['size'] = latest_version.get('Size')
                        result['lastModified'] = latest_version['LastModified'].isoformat()
                        result['etag'] = latest_version.get('ETag', '').strip('"')
                    
                    # Include version history if requested
                    if include_versions:
                        versions = []
                        
                        # Add regular versions
                        for version in versions_response.get('Versions', []):
                            if version['Key'] == key:
                                version_info = {
                                    'versionId': version['VersionId'],
                                    'lastModified': version['LastModified'].isoformat(),
                                    'size': version['Size'],
                                    'isLatest': version['IsLatest'],
                                    'storageClass': version.get('StorageClass', 'STANDARD'),
                                    'etag': version.get('ETag', '').strip('"'),
                                    'isArchived': False
                                }
                                versions.append(version_info)
                        
                        # Add delete markers
                        for marker in versions_response.get('DeleteMarkers', []):
                            if marker['Key'] == key:
                                version_info = {
                                    'versionId': marker['VersionId'],
                                    'lastModified': marker['LastModified'].isoformat(),
                                    'isLatest': marker['IsLatest'],
                                    'storageClass': 'STANDARD',
                                    'isArchived': True,
                                    'size': 0  # Add default size for delete markers
                                }
                                versions.append(version_info)
                        
                        # Sort versions by date (newest first)
                        versions.sort(key=lambda x: x['lastModified'], reverse=True)
                        result['versions'] = versions
                    
                    return result
                else:
                    # File truly doesn't exist
                    raise VAMSGeneralErrorResponse(f"File not found.")
            except Exception as inner_e:
                if isinstance(inner_e, VAMSGeneralErrorResponse):
                    raise inner_e
                logger.exception(f"Error checking archive status: {inner_e}")
                raise VAMSGeneralErrorResponse(f"Error retrieving file metadata.")
        raise VAMSGeneralErrorResponse(f"Error retrieving file metadata.")

def listed_relative_path(prefix: str, key: str) -> str:
    """The path a folder listing names a key at: the key after the listing's ``prefix`` with one leading '/'.

    A prefix that ends in '/' (the asset's folder, or a folder filter) always gets exactly one '/' added, so a
    key with an empty segment right after it (``A1//x`` under ``A1/``) is listed at ``//x``, the path that names
    it on the file routes (common.assetLocations.relative_path_in), never at ``/x``, the path of ``A1/x``
    (#1977). A filter prefix that does not end in '/' keeps the listing's earlier form."""
    rest = key[len(prefix):]
    if prefix.endswith('/') or not rest.startswith('/'):
        return '/' + rest
    return rest


def list_s3_objects_with_archive_status(bucket: str, prefix: str, query_params: Dict, include_archived: bool = False,
                                        basic_mode: bool = False, nested: Optional[NestedLocations] = None,
                                        history_owner: Optional[Tuple[str, str]] = None) -> Dict:
    """List S3 objects with pagination and archive status
    
    Args:
        bucket: The S3 bucket
        prefix: The S3 key prefix (the asset's location key)
        query_params: Dictionary containing pagination parameters
        include_archived: Whether to include archived files
        basic_mode: If True, skip expensive head_object calls and return only S3 list data
        nested: The locations of other assets nested in the asset's location; their files are not listed
        history_owner: (databaseId, assetId) whose file version history is read for a current version the
            v2.6 to v2.7 upgrade relocated, so the item shows that version's history row (get_file_info)
        
    Returns:
        Dictionary containing the list of files and pagination token if applicable
    """
    logger.info(f"Listing files from bucket: {bucket}, prefix: {prefix}, basic_mode: {basic_mode}")

    # A single-file location lists the keys it holds: its object, its own previews and its companion
    # folder {key}/. Each is listed by its own prefix, so keys that only share the location's characters
    # ({key}.bak, {key}_tiles/...) are never read and cannot fill a page. The location is listed without a
    # stored leading '/', the keys uploads write and the file routes act on (#2240)
    location = prefix = normalize_location(prefix)
    single_object = not is_folder_location(location)
    # The prefix filter is a path in the asset: exactly one leading '/' is dropped, so '//' is the folder of the
    # keys with an empty segment after the location ('A1//'), not the whole asset (#1977)
    single_object_filter = version_entry_key(query_params.get('prefix') or '')

    def _listed(key):
        if nested and not nested.keep(key):
            return False
        if not single_object:
            return True
        return (contains(location, key)
                and version_entry_key(relative_path_in(location, key)).startswith(single_object_filter))
    
    # If prefix filter is provided, append it to the base prefix
    if query_params.get('prefix') and not single_object:
        if not prefix.endswith('/'):
            prefix = prefix + '/'
        prefix = prefix + version_entry_key(query_params['prefix'])
    
    # List objects with pagination
    result = {
        "items": []
    }
    
    try:
        # Make a single S3 API call with proper pagination
        list_params = {
            'Bucket': bucket,
            'Prefix': prefix,
            'MaxKeys': int(query_params.get('pageSize', DEFAULT_LIST_PAGE_SIZE_BASIC if basic_mode else DEFAULT_LIST_PAGE_SIZE_FULL))
        }
        
        # Add continuation token if provided
        if query_params.get('startingToken'):
            list_params['ContinuationToken'] = query_params['startingToken']
        
        if single_object:
            page = _list_single_file_location_page(bucket, location, list_params)
        elif list_params.get('ContinuationToken') == COMPANION_FOLDER_START_TOKEN:
            # A single-file location's token means nothing for a folder location; it never reaches S3
            raise VAMSGeneralErrorResponse("Invalid pagination token.")
        else:
            # Single S3 list call
            page = s3_client.list_objects_v2(**list_params)
        
        # Items that need head_object enrichment (non-basic mode)
        items_needing_enrichment = []

        # Process objects from this single page
        for obj in page.get('Contents', []):
            if not _listed(obj['Key']):
                continue

            # Extract filename from key
            file_name = os.path.basename(obj['Key'])
            
            # Determine if it's a folder (key ends with '/' or fileName is empty)
            is_folder = obj['Key'].endswith('/') or not file_name
            
            # Get relative path by removing the prefix
            relative_path = obj['Key']
            if single_object:
                relative_path = relative_path_in(location, relative_path)
            elif relative_path.startswith(prefix):
                relative_path = listed_relative_path(prefix, relative_path)
            
            # Create the item with fields available from S3 list operation
            item = {
                'fileName': file_name,
                'key': obj['Key'],
                'relativePath': relative_path,
                'isFolder': is_folder,
                'dateCreatedCurrentVersion': obj['LastModified'].isoformat(),
                'storageClass': obj.get('StorageClass', 'STANDARD')
            }

            # ETag comes straight from the S3 list response, so it is populated in
            # both basic and full modes.
            if not is_folder:
                item['size'] = obj['Size']
                item['etag'] = obj.get('ETag', '').strip('"') or None
            
            if basic_mode:
                # Basic mode: Skip expensive head_object calls
                # Set fields to None/defaults that require head_object
                item['versionId'] = None
                item['isArchived'] = False  # Can't determine without head_object
                item['primaryType'] = None
                result["items"].append(item)
            else:
                # Full mode: collect items for parallel head_object enrichment
                # Objects returned by list_objects_v2 are always live (no delete marker),
                # so isArchived is always False here. Archive detection for delete-marker'd
                # files is handled separately below via list_object_versions.
                item['isArchived'] = False
                items_needing_enrichment.append((item, is_folder))
        
        # Parallel head_object enrichment for non-basic mode
        if items_needing_enrichment:
            def _enrich_item(item_tuple):
                """Enrich a single item with head_object metadata."""
                item, is_folder = item_tuple
                try:
                    version_info = s3_client.head_object(
                        Bucket=bucket,
                        Key=item['key']
                    )
                    item['versionId'] = version_info.get('VersionId', 'null')
                    if not is_folder:
                        metadata = version_info.get('Metadata', {})
                        primary_type = decode_metadata_value(metadata.get(VAMS_PRIMARY_TYPE_METADATA_KEY, ''))
                        item['primaryType'] = primary_type if primary_type else None
                        # Current-version change provenance from live S3 metadata (no DynamoDB read). A
                        # version without a vams-changesource was written straight to Amazon S3 (or by VAMS
                        # before v2.6.0, which stamped none): direct, as bucket sync's row for it says (#2151)
                        change_fields = change_fields_from_metadata(metadata)
                        ct = metadata.get(VAMS_CHANGE_SOURCE_METADATA_KEY)
                        for col in CURRENT_CHANGE_COLUMNS:
                            item[col] = change_fields.get(col)
                        # A relocated version's own history row keeps the provenance of the version it was
                        # copied from and its relocatedBy; any other version's row says what its metadata says
                        # (bucket sync, the upgrade's backfill and the import build it from that metadata)
                        if history_owner and ct in VAMS_CHANGE_SOURCE_RELOCATION_VALUES:
                            history_path = '/' + version_entry_key(relative_path_in(location, item['key']))
                            apply_history_to_current_version(item, get_version_history_row(
                                history_owner[0], history_owner[1], history_path, item['versionId']))
                    else:
                        item['primaryType'] = None
                except Exception as e:
                    logger.warning(f"Error getting version info for {item['key']}: {e}")
                    item['versionId'] = 'null'
                    item['primaryType'] = None
                    # The version could not be read, so its change source stays unknown, never direct (#2151)
                    for col in CURRENT_CHANGE_COLUMNS:
                        item[col] = None
                return item

            max_workers = min(MAX_PARALLEL_S3_WORKERS, len(items_needing_enrichment))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                enriched_items = list(executor.map(_enrich_item, items_needing_enrichment))

            # All items from list_objects_v2 are live (isArchived=False), so always add them
            result["items"].extend(enriched_items)

        # Return the NextContinuationToken directly from S3
        if 'NextContinuationToken' in page:
            result['NextToken'] = page['NextContinuationToken']
        
        # If include_archived is True, also get objects with delete markers. The archived entries
        # are not part of the S3 continuation token, so they are listed once, on the first page.
        if include_archived and not query_params.get('startingToken'):
            logger.info("Including archived files with delete markers")
            archived_items = []
            # Use list_object_versions to get delete markers
            try:
                # Configure pagination for versions
                pagination_config = {
                    'MaxItems': int(query_params.get('maxItems', DEFAULT_ARCHIVED_MARKERS_MAX_ITEMS)),
                    'PageSize': int(query_params.get('pageSize', DEFAULT_LIST_PAGE_SIZE_FULL))
                }
                
                # Create a paginator for versions
                version_paginator = s3_client.get_paginator('list_object_versions')
                
                # Track keys we've already processed to avoid duplicates
                existing_keys = {item['key'] for item in result['items']}
                
                # A single-file location reads its object's newest version alone, then its own prefixes
                version_pages = []
                if single_object:
                    newest = s3_client.list_object_versions(Bucket=bucket, Prefix=location, MaxKeys=1)
                    version_pages.append({'DeleteMarkers': [marker for marker in newest.get('DeleteMarkers', [])
                                                            if marker['Key'] == location]})
                version_pages.extend(page for version_prefix in (
                    _single_file_location_prefixes(location) if single_object else [prefix])
                    for page in version_paginator.paginate(
                        Bucket=bucket,
                        Prefix=version_prefix,
                        PaginationConfig=pagination_config
                    ))
                for page in version_pages:
                    # Process delete markers
                    for marker in page.get('DeleteMarkers', []):
                        key = marker['Key']
                        
                        # Only a delete marker that is the key's current version archives the
                        # file; an older marker belongs to a file that was restored since
                        if not marker.get('IsLatest', False):
                            continue
                        
                        # Skip if we already have this key in our results
                        if key in existing_keys:
                            continue
                        
                        # Skip folders
                        if key.endswith('/'):
                            continue

                        if not _listed(key):
                            continue
                        
                        # Extract filename and relative path
                        file_name = os.path.basename(key)
                        relative_path = key
                        if single_object:
                            relative_path = relative_path_in(location, relative_path)
                        elif relative_path.startswith(prefix):
                            relative_path = listed_relative_path(prefix, relative_path)
                        
                        # Find the latest version before the delete marker
                        latest_version = None
                        for version in page.get('Versions', []):
                            if version['Key'] == key:
                                latest_version = version
                                break
                        
                        # Create item for the archived file
                        item = {
                            'fileName': file_name,
                            'key': key,
                            'relativePath': relative_path,
                            'isFolder': False,
                            'dateCreatedCurrentVersion': marker['LastModified'].isoformat(),
                            'storageClass': 'STANDARD',
                            'versionId': marker['VersionId'],
                            'isArchived': True
                        }
                        
                        # Add size and ETag if we found a version
                        if latest_version:
                            item['size'] = latest_version.get('Size', 0)
                            item['etag'] = latest_version.get('ETag', '').strip('"') or None

                        # Add to results
                        result["items"].append(item)
                        archived_items.append(item)
                        existing_keys.add(key)
                    
                    # We don't update the nextToken here as we're just supplementing the main listing
            
            except Exception as e:
                logger.warning(f"Error listing delete markers: {e}")
                # Continue with what we have, don't fail the whole request

            # An archived file's current version is its delete marker: the marker's history row names its
            # change source (fileArchive, assetArchive, ...), read in batches; a marker without one was made
            # straight in Amazon S3 (#2151)
            if archived_items:
                marker_paths = [('/' + version_entry_key(relative_path_in(location, item['key']) or ''),
                                 item['versionId']) for item in archived_items]
                marker_rows, marker_unread = (
                    get_version_history_rows(history_owner[0], history_owner[1], marker_paths)
                    if history_owner else ({}, set()))
                fill_version_change_fields(bucket, [
                    VersionEntry(item, item['key'], path, version_id, True)
                    for item, (path, version_id) in zip(archived_items, marker_paths)], marker_rows,
                    unread=marker_unread)
    
    except ClientError as e:
        logger.exception(f"Error listing S3 objects: {e}")
        if e.response['Error']['Code'] == 'NoSuchKey':
            # If the prefix doesn't exist, return empty list
            return result
        raise VAMSGeneralErrorResponse(f"Error listing files.")
    
    logger.info(f"Found {len(result['items'])} files in the path")
    return result

def is_preview_file(file_path: str) -> bool:
    """Determine if a file is a preview file based on its path
    
    Args:
        file_path: The file path to check
        
    Returns:
        True if the file is a preview file, False otherwise
    """
    # Check if the file path contains the preview file pattern
    return PREVIEW_FILE_PATTERN in file_path

def refuse_preview_name_destination(base_key: str, dest_key: str) -> None:
    """Refuse a copy or move whose destination key carries the preview-file marker.

    Preview companions are created only by the preview upload and by ``process_preview_files`` with
    their base file. A file renamed or copied onto such a name would be treated as a preview image
    by the routes that serve preview objects without reading the asset's compliance state, so the
    quarantine guard checks destination names (#2352). The marker is looked for in the path inside the
    asset (``relative_path_in``), not the whole key, so an asset whose own location contains the marker
    can still copy and move files."""
    if is_preview_file(relative_path_in(base_key, dest_key)):
        raise VAMSGeneralErrorResponse("The destination file name is reserved for preview files.")

def get_base_file_for_preview(preview_file_path: str) -> str:
    """Get the base file path for a preview file
    
    Args:
        preview_file_path: The preview file path
        
    Returns:
        The base file path
    """
    # Remove the .previewFile.X suffix
    return preview_file_path.split(PREVIEW_FILE_PATTERN)[0]

def is_allowed_preview_extension(file_path: str) -> bool:
    """Check if a preview file has an allowed extension
    
    Args:
        file_path: The file path to check
        
    Returns:
        True if the file has an allowed extension, False otherwise
    """
    
    # The extension after each .previewFile. marker, the last one included
    return preview_file_has_allowed_extension(file_path)

def find_preview_files_for_base(bucket: str, base_key: str) -> List[str]:
    """Find preview files for a base file; a listing error is logged and gives an empty list

    Args:
        bucket: The S3 bucket
        base_key: The base file key

    Returns:
        List of preview file keys
    """
    try:
        return list_preview_files_for_base(bucket, base_key)
    except Exception as e:
        logger.warning(f"Error finding preview files for {base_key}: {e}")
        return []


def _own_preview_files(bucket: str, location: str, object_key: str) -> List[str]:
    """The preview files a location holds for one of its objects; a listing error is raised."""
    return [key for key in list_preview_files_for_base(bucket, object_key) if contains(location, key)]


def list_preview_files_for_base(bucket: str, base_key: str) -> List[str]:
    """Preview files of a base file, sorted; a listing error is raised

    Args:
        bucket: The S3 bucket
        base_key: The base file key

    Returns:
        List of preview file keys
    """
    preview_files = []

    # The prefix is the base file's own key, so a same-named file in a subfolder does not match
    prefix = f"{base_key}{PREVIEW_FILE_PATTERN}"

    logger.info(f"Searching for preview files in bucket {bucket} with prefix {prefix}")

    # List objects in the directory
    paginator = s3_client.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get('Contents', []):
            key = obj['Key']

            # A preview is {base key}.previewFile.{ext}; a longer key that only shares the prefix is not one
            if _is_preview_of(base_key, key):
                preview_files.append(key)

    # Sort the preview files alphabetically
    preview_files.sort()
    return preview_files

def find_preview_files_for_base_including_archived(bucket: str, base_key: str) -> List[Dict]:
    """Find preview files for a base file, including archived ones
    
    Args:
        bucket: The S3 bucket
        base_key: The base file key
        
    Returns:
        List of dictionaries with preview file information including key and archive status
    """
    preview_files = []
    
    try:
        # The prefix is the base file's own key, so a same-named file in a subfolder does not match
        prefix = f"{base_key}{PREVIEW_FILE_PATTERN}"
        
        logger.info(f"Searching for preview files (including archived) in bucket {bucket} with prefix {prefix}")
        
        # Use list_object_versions to find both current and archived files.
        # Page fully so preview files are not missed in directories with many versions.
        versions_response = list_all_object_versions(bucket, prefix, client=s3_client)

        # Track keys we've already processed to avoid duplicates
        processed_keys = set()
        
        # Process all versions to find preview files
        for version in versions_response.get('Versions', []):
            key = version['Key']
            
            # Skip if already processed or not a preview file for our base file
            if key in processed_keys or not _is_preview_of(base_key, key):
                continue
            
            # Add to processed keys to avoid duplicates
            processed_keys.add(key)
            
            # Check if this version is the latest
            is_latest = version.get('IsLatest', False)
            
            # Check if this file is archived
            is_archived = False
            for marker in versions_response.get('DeleteMarkers', []):
                if marker['Key'] == key and marker.get('IsLatest', False):
                    is_archived = True
                    break
            
            # Add to preview files list with metadata
            preview_files.append({
                'key': key,
                'isArchived': is_archived,
                'isLatest': is_latest,
                'versionId': version.get('VersionId')
            })
        
        # Also check delete markers for files that might only have delete markers
        for marker in versions_response.get('DeleteMarkers', []):
            key = marker['Key']
            
            # Skip if already processed or not a preview file for our base file
            if key in processed_keys or not _is_preview_of(base_key, key):
                continue
            
            # Add to processed keys to avoid duplicates
            processed_keys.add(key)
            
            # Add to preview files list with metadata
            preview_files.append({
                'key': key,
                'isArchived': True,
                'isLatest': marker.get('IsLatest', False),
                'versionId': marker.get('VersionId')
            })
        
        # Sort the preview files alphabetically by key
        preview_files.sort(key=lambda x: x['key'])
        
        logger.info(f"Found {len(preview_files)} preview files (including archived) for {base_key}")
        
    except Exception as e:
        logger.warning(f"Error finding preview files (including archived) for {base_key}: {e}")
    
    return preview_files

def find_newest_preview_file_for_base(bucket: str, base_key: str) -> Optional[str]:
    """The key of the newest allowed preview object for ``base_key`` (see select_newest_preview_file).

    Only the file's own previews count (``_is_preview_of``): the listed prefix also matches keys inside a
    folder whose name starts with it, such as ``p/model.glb.previewFile.png/model.glb.previewFile.jpg``.
    The prefix is the base file's own key, so ``A1//x.glb`` lists its own previews and not those of
    ``A1/x.glb`` (#2239)."""
    prefix = f"{base_key}{PREVIEW_FILE_PATTERN}"
    candidates = []
    try:
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get('Contents', []):
                if _is_preview_of(base_key, obj['Key']):
                    candidates.append((obj['Key'], obj.get('LastModified'), False))
    except Exception as e:
        logger.warning(f"Error finding preview files for {base_key}: {e}")
    return select_newest_preview_file(candidates)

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


def get_asset_file_versions(databaseId: str, assetId: str, assetVersionId: str, relativeFileKey: Optional[str]) -> Optional[Dict]:
    """Get file versions for a specific asset version using the databaseIdAssetIdVersionIdIndex GSI

    Args:
        databaseId: The database ID
        assetId: The asset ID
        assetVersionId: The asset version ID
        relativeFileKey: Optional relative file key to filter by

    Returns:
        Dictionary with file versions or None if not found
    """
    try:
        # Create composite key for the table PK query
        # databaseId:assetId:assetVersionId is now the table PK (was previously a GSI)
        version_composite_key = f"{databaseId}:{assetId}:{assetVersionId}"

        # Build query kwargs using the table PK directly (no IndexName needed)
        # fileKey is the table sort key, so we can use it directly in the KeyConditionExpression
        version_key_condition = Key('databaseId:assetId:assetVersionId').eq(version_composite_key)

        # relativeFileKey is the file's key after the asset's location (version_entry_key form). An
        # entry is stored as stored_version_entry_key of it; one a file list stored before #1795 can
        # carry a leading slash ('/x' for 'x'), so a single-file lookup (fileKey is the table sort key)
        # reads the stored form first and that legacy form on a miss.
        if relativeFileKey:
            stored_file_key = '/' + relativeFileKey if relativeFileKey.startswith('/') else relativeFileKey
            candidates = [stored_file_key]
            if not stored_file_key.startswith('/'):
                candidates.append('/' + stored_file_key)
            items = []
            for stored_file_key in candidates:
                # A single-file lookup returns one item and never pages.
                items = query_all_items(
                    asset_version_files_table,
                    KeyConditionExpression=version_key_condition & Key('fileKey').eq(stored_file_key))
                if items:
                    break
        else:
            # Page to exhaustion: a version snapshot can hold more files than fit in one
            # 1 MB query page, and a partial file list would misreport the version.
            items = query_all_items(asset_version_files_table, KeyConditionExpression=version_key_condition)

        # If no items found, return None
        if not items:
            return None

        # Reconstruct the file versions structure. The key is handed out in the form new entries are
        # stored in (stored_version_entry_key) whatever form it is stored in (#1795), once per file.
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
        return {
            'assetId': assetId,
            'assetVersionId': assetVersionId,
            'files': files,
            'createdAt': items[0].get('createdAt') if items else utc_now().isoformat()
        }
        
    except Exception as e:
        logger.exception(f"Error getting asset file versions: {e}")
        return None

#######################
# API Handler Functions
#######################

def _query_file_metadata(databaseId: str, assetId: str, relative_file_path: str) -> Tuple[List[Dict], List[Dict]]:
    """Query all metadata and attributes for a file.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        relative_file_path: The relative file path (with leading slash, e.g. '/folder/file.txt')

    Returns:
        Tuple of (metadata_items, attribute_items)
    """
    # Ensure leading slash — metadata is stored with leading slash in composite key
    if not relative_file_path.startswith('/'):
        relative_file_path = '/' + relative_file_path
    composite_key = f"{databaseId}:{assetId}:{relative_file_path}"
    metadata_items = []
    attribute_items = []

    if asset_file_metadata_table:
        try:
            response = asset_file_metadata_table.query(
                IndexName='DatabaseIdAssetIdFilePathIndex',
                KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
            )
            metadata_items = response.get('Items', [])
        except Exception as e:
            logger.warning(f"Error querying file metadata: {e}")

    if file_attribute_table:
        try:
            response = file_attribute_table.query(
                IndexName='DatabaseIdAssetIdFilePathIndex',
                KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
            )
            attribute_items = response.get('Items', [])
        except Exception as e:
            logger.warning(f"Error querying file attributes: {e}")

    return metadata_items, attribute_items


def _copy_file_metadata_to_destination(
    source_databaseId: str, source_assetId: str, source_relative_path: str,
    dest_databaseId: str, dest_assetId: str, dest_relative_path: str
) -> int:
    """Copy metadata and attributes from one file path to another, merging with
    existing metadata at the destination.  If a metadata/attribute key already
    exists at the destination with a *different* value, the incoming record is
    written under a new key with a ``_copy_<suffix>`` postfix so that no data is
    lost.

    Args:
        source_databaseId: Source database ID
        source_assetId: Source asset ID
        source_relative_path: Source relative file path (e.g. '/folder/file.txt' or 'folder/file.txt')
        dest_databaseId: Destination database ID
        dest_assetId: Destination asset ID
        dest_relative_path: Destination relative file path (e.g. '/folder/file.txt' or 'folder/file.txt')

    Returns:
        Number of metadata/attribute records written to the destination.
    """
    if source_relative_path.endswith('/') or dest_relative_path.endswith('/'):
        return 0

    # Ensure leading slashes — metadata composite keys are stored with leading slash
    if not source_relative_path.startswith('/'):
        source_relative_path = '/' + source_relative_path
    if not dest_relative_path.startswith('/'):
        dest_relative_path = '/' + dest_relative_path

    source_metadata, source_attributes = _query_file_metadata(
        source_databaseId, source_assetId, source_relative_path
    )

    if not source_metadata and not source_attributes:
        return 0

    # Query existing destination metadata/attributes for merge logic
    dest_metadata, dest_attributes = _query_file_metadata(
        dest_databaseId, dest_assetId, dest_relative_path
    )

    # Build lookup of existing destination keys -> values
    dest_meta_lookup = {
        item['metadataKey']: item.get('metadataValue') for item in dest_metadata
    }
    dest_attr_lookup = {
        item['attributeKey']: item.get('attributeValue') for item in dest_attributes
    }

    dest_composite = f"{dest_databaseId}:{dest_assetId}:{dest_relative_path}"
    dest_asset_composite = f"{dest_databaseId}:{dest_assetId}"

    written = 0
    import uuid as _uuid

    # Copy metadata records
    if asset_file_metadata_table and source_metadata:
        try:
            for item in source_metadata:
                key_name = item['metadataKey']
                value = item.get('metadataValue', '')
                value_type = item.get('metadataValueType', 'string')

                # Merge logic: if key exists with same value, skip; different value, rename
                if key_name in dest_meta_lookup:
                    if dest_meta_lookup[key_name] == value:
                        continue  # identical – skip
                    # Different value – create unique key
                    suffix = _uuid.uuid4().hex[:8]
                    key_name = f"{key_name}_copy_{suffix}"

                asset_file_metadata_table.put_item(Item={
                    'metadataKey': key_name,
                    'databaseId:assetId:filePath': dest_composite,
                    'databaseId:assetId': dest_asset_composite,
                    'metadataValue': value,
                    'metadataValueType': value_type,
                })
                written += 1
        except Exception as e:
            logger.warning(f"Error copying file metadata to destination: {e}")

    # Copy attribute records
    if file_attribute_table and source_attributes:
        try:
            for item in source_attributes:
                key_name = item['attributeKey']
                value = item.get('attributeValue', '')
                value_type = item.get('attributeValueType', 'string')

                if key_name in dest_attr_lookup:
                    if dest_attr_lookup[key_name] == value:
                        continue
                    suffix = _uuid.uuid4().hex[:8]
                    key_name = f"{key_name}_copy_{suffix}"

                file_attribute_table.put_item(Item={
                    'attributeKey': key_name,
                    'databaseId:assetId:filePath': dest_composite,
                    'databaseId:assetId': dest_asset_composite,
                    'attributeValue': value,
                    'attributeValueType': value_type,
                })
                written += 1
        except Exception as e:
            logger.warning(f"Error copying file attributes to destination: {e}")

    if written > 0:
        logger.info(f"Copied {written} metadata/attribute records from "
                     f"{source_databaseId}:{source_assetId}:{source_relative_path} to "
                     f"{dest_databaseId}:{dest_assetId}:{dest_relative_path}")

    return written


def delete_file_metadata(databaseId: str, assetId: str, relative_file_path: str) -> bool:
    """Delete metadata and attributes for a file from new metadata tables
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        relative_file_path: The relative file path (without leading slash)
        
    Returns:
        True if successful or no record found, False on error
    """
    try:
        # Skip if this is a folder (ends with /)
        if relative_file_path.endswith('/'):
            logger.info(f"Skipping metadata deletion for folder: {relative_file_path}")
            return True
        
        # Ensure leading slash — metadata is stored with leading slash in composite key
        if not relative_file_path.startswith('/'):
            relative_file_path = '/' + relative_file_path

        # Construct the composite key for new metadata tables
        # Format: {databaseId}:{assetId}:{relative_file_path}
        composite_key = f"{databaseId}:{assetId}:{relative_file_path}"
        
        deleted_count = 0
        
        # Delete from asset_file_metadata_table (file metadata)
        if asset_file_metadata_table:
            try:
                # Query all metadata for this file using GSI
                response = asset_file_metadata_table.query(
                    IndexName='DatabaseIdAssetIdFilePathIndex',
                    KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
                )
                
                # Delete all metadata items
                for item in response.get('Items', []):
                    asset_file_metadata_table.delete_item(
                        Key={
                            'metadataKey': item['metadataKey'],
                            'databaseId:assetId:filePath': composite_key
                        }
                    )
                    deleted_count += 1
                
                if deleted_count > 0:
                    logger.info(f"Deleted {deleted_count} metadata items for file {composite_key}")
                    
            except Exception as e:
                logger.warning(f"Error deleting file metadata: {e}")
        
        # Delete from file_attribute_table (file attributes)
        if file_attribute_table:
            try:
                # Query all attributes for this file using GSI
                response = file_attribute_table.query(
                    IndexName='DatabaseIdAssetIdFilePathIndex',
                    KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
                )
                
                # Delete all attribute items
                attribute_count = 0
                for item in response.get('Items', []):
                    file_attribute_table.delete_item(
                        Key={
                            'attributeKey': item['attributeKey'],
                            'databaseId:assetId:filePath': composite_key
                        }
                    )
                    attribute_count += 1
                
                if attribute_count > 0:
                    logger.info(f"Deleted {attribute_count} attribute items for file {composite_key}")
                    deleted_count += 1
                    
            except Exception as e:
                logger.warning(f"Error deleting file attributes: {e}")
        
        if deleted_count == 0:
            logger.info(f"No metadata or attributes found for file {composite_key}")
        
        return True
            
    except Exception as e:
        logger.exception(f"Error deleting metadata for file: {e}")
        return False

def _delete_version_row(item: dict) -> None:
    """Delete one version snapshot row by the key it is stored under, retrying a throttled call."""
    key = {
        'databaseId:assetId:assetVersionId': item['databaseId:assetId:assetVersionId'],
        'fileKey': item['fileKey']
    }
    for attempt in range(VERSION_ROW_THROTTLE_RETRIES + 1):
        try:
            asset_version_files_table.delete_item(Key=key)
            return
        except ClientError as e:
            throttled = e.response.get('Error', {}).get('Code') in DYNAMODB_THROTTLING_ERROR_CODES
            if not throttled or attempt == VERSION_ROW_THROTTLE_RETRIES:
                raise
            time.sleep(VERSION_ROW_THROTTLE_BASE_DELAY_SECONDS * (2 ** attempt))


def delete_file_version_records(databaseId: str, assetId: str, file_paths: list) -> int:
    """Delete version snapshot records from asset_version_files_table for given file paths.

    When a file is permanently deleted, orphaned version records must be cleaned up
    so that re-uploading the same path doesn't show stale version history.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_paths: The files' paths in the asset (the listed path, or the path without its leading slash).
            Rows are matched by version_entry_key, exactly one leading slash removed: '/x', 'x' and a legacy
            '/x' row are one file, and '//x' (the key with an empty segment after the location) another, so
            deleting one never deletes the other's rows (#1977).

    Returns:
        Number of records deleted. Rows not deleted (a failed delete, or the invocation's time limit
        reached first) stay listed in the asset's versions and are logged as an error.
    """
    if not file_paths:
        return 0

    deleted_count = 0
    db_asset_key = f"{databaseId}:{assetId}"

    # A row's fileKey is the stored form ('x', '//x'); a version built from a file list before #1795 stored
    # the path as the caller wrote it, often with the slash. Paths and rows are compared by
    # version_entry_key, and each row is deleted by the key it is stored under.
    normalized_paths = set()
    for fp in file_paths:
        fp_clean = fp.strip()
        if fp_clean.endswith('/') or names_no_file(fp_clean):
            continue
        normalized_paths.add(version_entry_key(fp_clean))

    if not normalized_paths:
        return 0

    try:
        query_kwargs = {
            'IndexName': 'databaseIdAssetIdIndex',
            'KeyConditionExpression': Key('databaseId:assetId').eq(db_asset_key)
        }

        records_to_delete = []
        while True:
            response = asset_version_files_table.query(**query_kwargs)
            for item in response.get('Items', []):
                if version_entry_key(item.get('fileKey', '')) in normalized_paths:
                    records_to_delete.append(item)

            if 'LastEvaluatedKey' in response:
                query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
            else:
                break

        # One DeleteItem per row (one per asset version that lists the file), at most
        # VERSION_ROWS_DELETE_WORKERS at a time: the role holds DeleteItem on this table and no batch
        # write. The count is the rows deleted. A failed row stops new deletes; so does the time limit.
        deadline = _version_rows_delete_deadline()
        rows = iter(records_to_delete)
        in_flight = {}
        not_deleted = []
        failure = None
        out_of_time = False
        with ThreadPoolExecutor(max_workers=VERSION_ROWS_DELETE_WORKERS) as executor:
            while True:
                while failure is None and not out_of_time and len(in_flight) < VERSION_ROWS_DELETE_WORKERS:
                    if deadline is not None and time.monotonic() >= deadline:
                        out_of_time = True
                        break
                    item = next(rows, None)
                    if item is None:
                        break
                    in_flight[executor.submit(_delete_version_row, item)] = item
                if not in_flight:
                    break
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in done:
                    item = in_flight.pop(future)
                    error = future.exception()
                    if error is None:
                        deleted_count += 1
                    else:
                        not_deleted.append(item)
                        failure = failure or error
        not_deleted.extend(rows)

        if deleted_count > 0:
            logger.info(f"Deleted {deleted_count} version snapshot records for {len(normalized_paths)} file(s) in {db_asset_key}")

        if not_deleted:
            left_files = sorted({item['fileKey'] for item in not_deleted})
            reason = "a row delete failed" if failure is not None else "the invocation's time limit was near"
            logger.error(f"Stopped deleting version snapshot records in {db_asset_key} because {reason}: "
                         f"{deleted_count} deleted, {len(not_deleted)} left listed in its asset versions, of "
                         f"{len(left_files)} file(s) such as {left_files[:VERSION_ROWS_LEFT_LOGGED_FILES]}")
        if failure is not None:
            raise failure

    except Exception as e:
        # The files are already gone from Amazon S3, so the delete stands; rows left here are listed
        # in the asset's versions until they are removed.
        logger.exception(f"Error deleting version snapshot records for {len(normalized_paths)} file(s) in {db_asset_key}: {e}")

    return deleted_count


def delete_files_metadata(databaseId: str, assetId: str, relative_file_paths: List[str]) -> int:
    """Delete the metadata and attributes of several files of one asset.

    Up to ``FILE_RECORDS_PER_FILE_QUERY_LIMIT`` files, each file's rows are read from the
    ``DatabaseIdAssetIdFilePathIndex``, so only the rows of those files are read. Above that, the asset's
    rows are read from the ``DatabaseIdAssetIdIndex`` one page of at most ``FILE_RECORDS_DELETE_PAGE_SIZE``
    rows at a time, and each page's rows of the given files are deleted before the next page is read, so
    memory stays flat however large the asset. A path is the file's listed path: a ``/`` is added when it has
    none, and repeated leading slashes are kept, so ``//x`` (the key with an empty segment after the location)
    is not ``/x`` (#1977). Folder paths and a path made only of ``/`` (the asset's own metadata) are skipped.
    Failures are logged, not raised.

    Args:
        databaseId: The database ID
        assetId: The asset ID
        relative_file_paths: Asset-relative file paths, with or without a leading slash

    Returns:
        Number of rows deleted
    """
    composite_keys = set()
    for path in relative_file_paths or []:
        path = path or ''
        path = path if path.startswith('/') else '/' + path
        if path.strip('/') and not path.endswith('/'):
            composite_keys.add(f"{databaseId}:{assetId}:{path}")
    if not composite_keys:
        return 0

    deleted_count = 0
    for table, row_key in ((asset_file_metadata_table, 'metadataKey'), (file_attribute_table, 'attributeKey')):
        if not table:
            continue
        try:
            with table.batch_writer() as batch:
                for item in _file_record_rows(table, databaseId, assetId, composite_keys):
                    file_key = item.get('databaseId:assetId:filePath')
                    if file_key in composite_keys and row_key in item:
                        batch.delete_item(Key={row_key: item[row_key], 'databaseId:assetId:filePath': file_key})
                        deleted_count += 1
        except Exception as e:
            logger.warning(f"Error deleting file {row_key} rows for {databaseId}:{assetId}: {e}")

    logger.info(f"Deleted {deleted_count} metadata and attribute row(s) for {len(composite_keys)} file(s) "
                f"in {databaseId}:{assetId}")
    return deleted_count


def _file_record_rows(table, databaseId: str, assetId: str, composite_keys: set):
    """The rows of the given files: per-file reads for a small set, the asset's rows page by page above it."""
    if len(composite_keys) <= FILE_RECORDS_PER_FILE_QUERY_LIMIT:
        for composite_key in sorted(composite_keys):
            yield from query_all_items(
                table,
                IndexName='DatabaseIdAssetIdFilePathIndex',
                KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
            )
        return
    query_kwargs = {
        'IndexName': 'DatabaseIdAssetIdIndex',
        'KeyConditionExpression': Key('databaseId:assetId').eq(f"{databaseId}:{assetId}"),
        'Limit': FILE_RECORDS_DELETE_PAGE_SIZE,
    }
    while True:
        response = table.query(**query_kwargs)
        yield from response.get('Items', [])
        if 'LastEvaluatedKey' not in response:
            break
        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def delete_auxiliary_files_of_keys(databaseId: str, keys: List[str]) -> None:
    """Delete the own viewer data of deleted files (``common.assetLocations.viewer_data_scope``).

    Each file's data sits in its own ``preview/`` folder, so the data of the files that remain, including
    a kept file or a nested asset's file in a folder named like a deleted file, stays. The deletes run on
    the S3 worker pool and log their failures.

    Args:
        databaseId: The database ID owning the asset
        keys: Full S3 keys of the files whose every version is gone
    """
    scopes = [viewer_data_scope(databaseId, key) for key in keys or [] if not key.endswith('/')]
    if not scopes:
        return

    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_S3_WORKERS, len(scopes))) as executor:
        list(executor.map(lambda scope: _call_with_keep(delete_assetAuxiliary_files, scope[0], keep=scope[1]),
                          scopes))


def delete_file(databaseId: str, assetId: str, file_path: str, is_prefix: bool, confirm_permanent_delete: bool, claims_and_roles: Dict) -> FileOperationResponseModel:
    """Permanently delete a file or files under a prefix
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The file path or prefix
        is_prefix: Whether to delete all files under the prefix
        confirm_permanent_delete: Safety confirmation for permanent deletion
        claims_and_roles: The claims and roles from the request
        
    Returns:
        FileOperationResponseModel with the result of the operation
    """
    # Require confirmation for permanent deletion
    if not confirm_permanent_delete:
        raise VAMSGeneralErrorResponse("Permanent deletion requires confirmation. Set confirmPermanentDelete to true.")
    
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Check if trying to delete the top-level folder
    if file_path == "/" or file_path == "":
        raise VAMSGeneralErrorResponse("Cannot delete the top-level asset folder")
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # A prefix names a folder, so it ends in '/' and selects no sibling that only starts with its name
    if is_prefix and not file_path.endswith('/'):
        file_path = file_path + '/'

    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)

    # The key listed at '/' is the top-level asset folder, named as a folder or as a single key: a folder
    # location itself, or a single-file location's companion folder {key}/
    if relative_path_in(base_key, full_key) == "/":
        raise VAMSGeneralErrorResponse("Cannot delete the top-level asset folder")

    # In a single-file asset a folder is selected by asset-relative path (a folder named like the
    # file also holds the companion entry listed inside it)
    folder = None
    if is_prefix and not is_folder_location(base_key):
        folder = relative_path_in(base_key, full_key) or file_path
        full_key = folder_listing_prefix(base_key, folder)
    
    # A path a nested asset's location holds is that asset's file, not this asset's; a key another live
    # asset's location also holds is left alone (destructive lookup)
    nested = nested_locations_for(asset, bucket, base_key, destructive=True)
    refuse_nested_key(nested, full_key, "No files found under prefix." if is_prefix else "File not found.")

    # A file a v2.6 to v2.7 move put in the companion folder first loses the old versions the move left at its
    # former key and previews, while its copies still name them (common.assetLocationConversion); a move the
    # upgrade step has not finished keeps the file. Decided after authorization (above) and before the file's
    # existence, which the move's first copy may not have written yet, so the caller gets the refusal that
    # names the way forward rather than "File not found."
    if not is_prefix and is_pending_move(asset) and full_key == moved_file_key(asset):
        raise VAMSGeneralErrorResponse(MOVE_PENDING_REFUSAL)

    # Check if path exists (including archived files)
    try:
        if not is_prefix:
            # For single file, check if it exists using list_object_versions
            # This will find both regular files and archived files (with delete markers)
            versions_response = s3_client.list_object_versions(
                Bucket=bucket,
                Prefix=full_key,
                MaxKeys=100
            )
            
            # Check if the file exists (has any versions or delete markers)
            has_versions = any(version['Key'] == full_key for version in versions_response.get('Versions', []))
            has_delete_markers = any(marker['Key'] == full_key for marker in versions_response.get('DeleteMarkers', []))
            
            # A file whose own delete went through while one of its previews was kept is still
            # found, so the delete can be run again for those previews
            if not (has_versions or has_delete_markers) and \
                    not any(nested.keep(key) for key in _own_preview_files(bucket, base_key, full_key)):
                raise VAMSGeneralErrorResponse(f"File not found.")
        else:
            # For prefix, check if at least one object exists, then for archived objects
            if not _prefix_holds_folder_entry(bucket, full_key, base_key, folder, nested=nested) and \
                    not _prefix_holds_folder_entry(bucket, full_key, base_key, folder, versions=True, nested=nested):
                raise VAMSGeneralErrorResponse(f"No files found under prefix.")
    except ClientError as e:
        logger.exception(f"Error checking file existence: {e}")
        raise VAMSGeneralErrorResponse(f"Error checking file.")
    
    # Delete file(s)
    affected_files = []
    # The deleted files' listed paths, for their metadata and version records
    deleted_paths = []
    incomplete = None
    kept_previews = []
    
    if is_prefix:
        # Delete all files under prefix including all versions; a partial delete still clears the
        # records and auxiliary data of the files it removed, then fails
        try:
            deleted_keys = delete_s3_prefix_all_versions(bucket, full_key, location=base_key, folder=folder,
                                                         nested=nested)
        except S3PrefixDeleteIncomplete as e:
            incomplete = e
            deleted_keys = e.deleted_keys

        # Delete aux files under prefix if they exist; the files that remain, and a nested asset's
        # files, keep theirs
        if incomplete is None:
            folder_aux = aux_bucket_asset_file_base(databaseId, full_key)
            owner_keep = aux_owner_filter(databaseId, base_key, full_key, folder_aux)
            folder_files_keep = folder_aux_keep(databaseId, full_key)
            folder_keep = folder_files_keep if owner_keep is None else (
                lambda k: owner_keep(k) and folder_files_keep(k))
            _call_with_keep(delete_assetAuxiliary_files, folder_aux, keep=_keep_aux(folder_keep, nested, databaseId))
        else:
            delete_auxiliary_files_of_keys(databaseId, [key for key in deleted_keys if contains(base_key, key)])
        
        # Convert full keys to relative paths and delete the metadata of non-folder files, by each file's
        # listed path ('//x' for '{location}/x', #1977)
        for key in deleted_keys:
            if contains(base_key, key):
                deleted_paths.append(_relative_to_location(base_key, key))
                affected_files.append(deleted_paths[-1].lstrip('/'))
        delete_files_metadata(databaseId, assetId, deleted_paths)
    else:
        # Check if this is a preview file - don't allow direct operations on preview files
        if is_preview_file(file_path):
            raise VAMSGeneralErrorResponse(f"Cannot directly delete preview files. Delete the base file instead.")
            
        # List the preview files the asset holds for this file before anything is deleted, so a
        # listing S3 refuses changes nothing
        try:
            preview_files = [preview_file for preview_file in _own_preview_files(bucket, base_key, full_key)
                             if nested.keep(preview_file)]
        except Exception as e:
            logger.exception(f"Error listing the preview files of {full_key}: {e}")
            raise VAMSGeneralErrorResponse(FILE_DELETE_INCOMPLETE_MESSAGE)

        # The moved file loses the old versions the move left outside the location first (a pending move was
        # refused above)
        try:
            delete_moved_source_versions(s3_client, bucket, asset, copy_key=full_key)
        except MovedVersionsDeleteIncomplete:
            raise VAMSGeneralErrorResponse(FILE_DELETE_INCOMPLETE_MESSAGE)

        # Delete the main file including all versions; when S3 keeps a version, its previews and
        # derived data stay with it
        if not delete_s3_object_all_versions(bucket, full_key):
            raise VAMSGeneralErrorResponse(FILE_DELETE_INCOMPLETE_MESSAGE)

        # Then its previews; a preview S3 keeps keeps its records, and the request fails below
        for preview_file in preview_files:
            if delete_s3_object_all_versions(bucket, preview_file):
                # Get relative path for reporting
                rel_preview_path = _relative_to_location(base_key, preview_file)
                
                affected_files.append(rel_preview_path)
                deleted_paths.append(rel_preview_path)
                logger.info(f"Deleted preview file: {rel_preview_path}")
            else:
                kept_previews.append(preview_file)
        
        # Delete the file's own viewer data; another file's in a folder named like this file stays
        aux_prefix, aux_keep = viewer_data_scope(databaseId, full_key)
        delete_assetAuxiliary_files(aux_prefix, keep=aux_keep)
        
        affected_files.append(file_path)
        deleted_paths.append(_relative_to_location(base_key, full_key))
        
        # Delete metadata for the main file (not a folder since we checked earlier), keyed by the
        # file's listed path whichever form the request named it by
        delete_file_metadata(databaseId, assetId, _relative_to_location(base_key, full_key))

    # Clean up version snapshot records in DynamoDB for deleted files, by their listed paths: the request
    # may name a file by its full key, and '//x' is not '/x'
    delete_file_version_records(databaseId, assetId, deleted_paths)
    if is_prefix and incomplete is None:
        sweep_prefix(FILE_OP_DELETE, databaseId, assetId, folder or _relative_to_location(base_key, full_key))
    else:
        delete_file_rows(databaseId, assetId, deleted_paths)

    if incomplete is not None:
        raise VAMSGeneralErrorResponse(PREFIX_DELETE_INCOMPLETE_MESSAGE)
    if kept_previews:
        logger.error(f"{len(kept_previews)} preview file(s) of {full_key} kept a version after the file was deleted")
        raise VAMSGeneralErrorResponse(FILE_PREVIEWS_DELETE_INCOMPLETE_MESSAGE)

    # Send email for asset file change
    send_subscription_email(databaseId, assetId)

    # Return response
    return FileOperationResponseModel(
        success=True,
        message=f"Successfully deleted {len(affected_files)} file(s) and all versions" +
                (f" under prefix {file_path}" if is_prefix else f": {file_path}"),
        affectedFiles=affected_files
    )

def build_archive_history_record(database_id, asset_id, relative_file_path, version_id, user_id,
                                 change_source=VAMS_CHANGE_SOURCE_FILE_ARCHIVE):
    """Build the change-history record of a delete marker VAMS made (fileArchive by default).

    Archive soft-deletes via an S3 delete marker, which carries no metadata, so
    sqsBucketSync cannot derive this provenance. archive_file writes it directly, and a
    move or rename writes the one of the marker it leaves at the source (fileMove,
    fileRename). sqsBucketSync records a marker no row names as direct and never
    replaces this row (#2151). version_id is the delete-marker VersionId when known, else "null".
    """
    relative_file_path = normalize_history_file_path(relative_file_path)
    return {
        "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{relative_file_path}",
        "versionId": version_id or "null",
        "databaseId:assetId": f"{database_id}:{asset_id}",
        "databaseId": database_id,
        "assetId": asset_id,
        "filePath": relative_file_path,
        "changeSource": change_source,
        "changeUserId": user_id or SYSTEM_USER_ID,
        "recordCreated": utc_now().isoformat() + "Z",
        "s3LastModified": "",
    }


def write_marker_history(database_id, asset_id, relative_file_path, version_id, user_id, change_source):
    """Best-effort direct write of the history record of a delete marker VAMS made. It replaces any row
    sqsBucketSync wrote for the marker first (a marker no row names reads as direct)."""
    if not asset_file_version_history_table:
        return
    try:
        asset_file_version_history_table.put_item(
            Item=build_archive_history_record(database_id, asset_id, relative_file_path, version_id, user_id,
                                              change_source=change_source)
        )
    except Exception as e:
        logger.exception(f"Failed writing {change_source} history for {relative_file_path}: {e}")


def write_archive_history(database_id, asset_id, relative_file_path, version_id, user_id):
    """Best-effort direct write of a fileArchive history record."""
    write_marker_history(database_id, asset_id, relative_file_path, version_id, user_id,
                         VAMS_CHANGE_SOURCE_FILE_ARCHIVE)


def archive_file(databaseId: str, assetId: str, file_path: str, is_prefix: bool, claims_and_roles: Dict) -> FileOperationResponseModel:
    """Archive a file or files under a prefix (soft delete)
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The file path or prefix
        is_prefix: Whether to archive all files under the prefix
        claims_and_roles: The claims and roles from the request
        
    Returns:
        FileOperationResponseModel with the result of the operation
    """
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Check if trying to archive the top-level folder
    if file_path == "/" or file_path == "":
        raise VAMSGeneralErrorResponse("Cannot archive the top-level asset folder")
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # A prefix names a folder, so it ends in '/' and selects no sibling that only starts with its name
    if is_prefix and not file_path.endswith('/'):
        file_path = file_path + '/'

    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)

    # The key listed at '/' is the top-level asset folder, named as a folder or as a single key: a folder
    # location itself, or a single-file location's companion folder {key}/
    if relative_path_in(base_key, full_key) == "/":
        raise VAMSGeneralErrorResponse("Cannot archive the top-level asset folder")

    # In a single-file asset a folder is selected by asset-relative path (a folder named like the
    # file also holds the companion entry listed inside it)
    folder = None
    if is_prefix and not is_folder_location(base_key):
        folder = relative_path_in(base_key, full_key) or file_path
        full_key = folder_listing_prefix(base_key, folder)
    
    # A path a nested asset's location holds is that asset's file, not this asset's; a key another live
    # asset's location also holds is left alone (destructive lookup)
    nested = nested_locations_for(asset, bucket, base_key, destructive=True)
    refuse_nested_key(nested, full_key, "No files found under prefix." if is_prefix else "File not found.")

    # Check if path exists and if it's already archived
    try:
        if not is_prefix:
            try:
                # For single file, check if it exists
                s3_client.head_object(Bucket=bucket, Key=full_key)
                
                # If we get here, the file exists and is not archived
            except ClientError as e:
                if _is_missing_object_error(e):
                    # File doesn't exist, check if it's archived
                    if is_file_archived(bucket, full_key):
                        raise VAMSGeneralErrorResponse(f"File is already archived.")
                    else:
                        raise VAMSGeneralErrorResponse(f"File not found.")
                raise e
        else:
            # For prefix, check if at least one object exists
            if not _prefix_holds_folder_entry(bucket, full_key, base_key, folder, nested=nested):
                raise VAMSGeneralErrorResponse(f"No files found under prefix.")
    except ClientError as e:
        if _is_missing_object_error(e):
            raise VAMSGeneralErrorResponse(f"File not found.")
        raise VAMSGeneralErrorResponse(f"Error checking file.")
    
    # Acting user for change-history provenance
    acting_user = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Archive file(s)
    affected_files = []

    if is_prefix:
        # Archive all files under prefix (maps each archived key -> delete-marker VersionId)
        archived_keys = archive_s3_prefix(bucket, full_key, databaseId, assetId, location=base_key, folder=folder,
                                          nested=nested)

        # Convert full keys to relative paths
        for key, marker_version_id in archived_keys.items():
            if contains(base_key, key):
                listed_path = _relative_to_location(base_key, key)
                affected_files.append(listed_path.lstrip('/'))
                # Archive uses a delete marker (no S3 metadata) so sqsBucketSync
                # cannot derive provenance -- write the history record directly,
                # keyed to the new delete-marker VersionId and the file's listed path
                # ('//x' for '{location}/x', #1977). Skip folder markers.
                if not key.endswith('/'):
                    write_archive_history(
                        databaseId, assetId, listed_path, marker_version_id, acting_user
                    )
        sweep_prefix(FILE_OP_ARCHIVE, databaseId, assetId, folder or _relative_to_location(base_key, full_key))
    else:
        # Check if this is a preview file - allow direct archive operations on preview files
        if not is_preview_file(file_path):
            # For base files, also archive any associated preview files the asset holds
            preview_files = [preview_file for preview_file in find_preview_files_for_base(bucket, full_key)
                             if contains(base_key, preview_file) and nested.keep(preview_file)]
            for preview_file in preview_files:
                preview_marker_version_id = archive_s3_object(bucket, preview_file)
                if preview_marker_version_id is not None:
                    # Get relative path for reporting
                    rel_preview_path = _relative_to_location(base_key, preview_file)
                    
                    affected_files.append(rel_preview_path)
                    logger.info(f"Archived preview file: {rel_preview_path}")
                    # The preview file's marker is a version of that file too: record it as this archive (#2151)
                    write_archive_history(
                        databaseId, assetId, rel_preview_path, preview_marker_version_id, acting_user
                    )
        
        # Archive the main file
        delete_marker_version_id = archive_s3_object(bucket, full_key)

        if delete_marker_version_id is None:
            raise VAMSGeneralErrorResponse(f"Failed to archive file.")

        affected_files.append(file_path)

        # Archive uses a delete marker (no S3 metadata) so sqsBucketSync cannot
        # derive provenance -- write the history record directly. Key it to the new
        # delete-marker VersionId so it matches the version shown in file history, and to
        # the file's listed path, the key sqsBucketSync records it under, whichever form
        # the request named it by ('//x' for '{location}/x', #1977)
        write_archive_history(
            databaseId, assetId, _relative_to_location(base_key, full_key), delete_marker_version_id, acting_user
        )
        set_archived(databaseId, assetId, [_relative_to_location(base_key, full_key)], True)

    # Send email for asset file change
    send_subscription_email(databaseId, assetId)
    
    # Return response
    return FileOperationResponseModel(
        success=True,
        message=f"Successfully archived {len(affected_files)} file(s)" + 
                (f" under prefix {file_path}" if is_prefix else f": {file_path}"),
        affectedFiles=affected_files
    )

# A preview archived by the same file archive has its delete marker made within this many seconds of the file's
# (the archive marks the file, then each preview in turn)
PREVIEW_ARCHIVED_WITH_FILE_SECONDS = 60


def _archived_with_file(file_marker: Dict, preview_marker: Optional[Dict]) -> bool:
    """Whether the preview's current delete marker was made by the same archive as the file's: both exist and
    their times differ by at most PREVIEW_ARCHIVED_WITH_FILE_SECONDS."""
    if not file_marker or not preview_marker:
        return False
    file_time, preview_time = file_marker.get('LastModified'), preview_marker.get('LastModified')
    if not file_time or not preview_time:
        return False
    return abs((preview_time - file_time).total_seconds()) <= PREVIEW_ARCHIVED_WITH_FILE_SECONDS


def unarchive_file(databaseId: str, assetId: str, file_path: str, claims_and_roles: Dict) -> FileOperationResponseModel:
    """Unarchive a file by creating a new version prior to the delete marker
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The file path to unarchive
        claims_and_roles: The claims and roles from the request
        
    Returns:
        FileOperationResponseModel with the result of the operation
    """
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)
    nested = nested_locations_for(asset, bucket, base_key, include_shared=True)
    refuse_nested_key(nested, full_key, "File not found.", shared_message=SHARED_LOCATION_WRITE_REFUSAL)
    
    # Find the delete marker and the most recent content version to restore.
    # S3 returns versions newest-first per key, so the latest delete marker and
    # latest version are at the head of the listing — a single bounded page
    # suffices, avoiding a scan of the entire (potentially huge) version history.
    # This single listing also covers the existence and archived-state checks, so
    # we never list the key's versions more than once.
    try:
        versions_response = list_all_object_versions(
            bucket, full_key, client=s3_client, max_keys=S3_VERSIONS_PAGE_SIZE
        )

        # Filter to entries for exactly this key (Prefix can match sibling keys).
        file_versions = [v for v in versions_response.get('Versions', []) if v['Key'] == full_key]
        file_markers = [m for m in versions_response.get('DeleteMarkers', []) if m['Key'] == full_key]

        # File must exist (has any versions or delete markers)
        if not (file_versions or file_markers):
            raise VAMSGeneralErrorResponse(f"File not found.")

        # Must currently be archived (latest entry is a delete marker)
        delete_marker = next((m for m in file_markers if m.get('IsLatest', False)), None)
        if not delete_marker:
            raise VAMSGeneralErrorResponse(f"File is not archived.")

        # Find the most recent content version before the delete marker
        latest_version = max(file_versions, key=lambda v: v['LastModified'], default=None)
        if not latest_version:
            raise VAMSGeneralErrorResponse(f"Could not find a previous version for file.")

        # Get existing metadata from the latest version and overlay unarchive provenance
        version_head = s3_client.head_object(
            Bucket=bucket,
            Key=full_key,
            VersionId=latest_version['VersionId']
        )
        metadata = version_head.get('Metadata', {}).copy()

        # Extract acting user for provenance tracking
        acting_user = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

        # Overlay unarchive provenance (no from-fields for unarchive)
        provenance = build_change_metadata(
            VAMS_CHANGE_SOURCE_FILE_UNARCHIVE,
            acting_user
        )
        metadata.update(provenance)

        # Copy the latest version to create a new current version (effectively unarchiving)
        # Use copy() which automatically handles multipart for large files
        s3_resource.Object(bucket, full_key).copy(
            CopySource={
                'Bucket': bucket,
                'Key': full_key,
                'VersionId': latest_version['VersionId']
            },
            ExtraArgs={
                **replace_metadata_copy_args(version_head, metadata),
                # Grant the bucket owner full control so a version written into a
                # cross-account asset bucket is owned/readable by that account.
                'ACL': 'bucket-owner-full-control'
            }
        )
        
        # Get the new version ID
        copy_response = s3_client.head_object(Bucket=bucket, Key=full_key)
        
        new_version_id = copy_response.get('VersionId', 'null')
        affected_files = [file_path]

        # The file's usage counters show again, unchanged
        set_archived(databaseId, assetId, [_relative_to_location(base_key, full_key)], False)
        
        # If this is a base file, also unarchive any associated preview files
        if not is_preview_file(file_path):
            # Find preview files for this base file, including archived ones
            logger.info(f"Looking for preview files (including archived) for base file: {full_key}")
            preview_files_info = [info for info in find_preview_files_for_base_including_archived(bucket, full_key)
                                  if contains(base_key, info['key']) and nested.keep(info['key'])]
            
            logger.info(f"Found {len(preview_files_info)} preview files (including archived)")
            
            for preview_file_info in preview_files_info:
                preview_file = preview_file_info['key']
                is_archived = preview_file_info['isArchived']
                
                try:
                    # Skip if the preview file is not archived
                    if not is_archived:
                        logger.info(f"Preview file {preview_file} is not archived - skipping")
                        continue
                    
                    # Get the latest content version to restore. S3 returns versions
                    # newest-first per key, so a single bounded page is sufficient.
                    preview_versions_response = list_all_object_versions(
                        bucket, preview_file, client=s3_client, max_keys=S3_VERSIONS_PAGE_SIZE
                    )

                    # Find all versions for this preview file
                    preview_versions = [
                        v for v in preview_versions_response.get('Versions', [])
                        if v['Key'] == preview_file
                    ]

                    # If no versions, skip this preview file
                    if not preview_versions:
                        logger.info(f"Preview file {preview_file} has no versions - skipping")
                        continue

                    # Only a preview archived with this file comes back (#1774): a preview the file's own
                    # archive archived has its current delete marker made within seconds of the file's. One
                    # that was replaced and archived earlier (or later, by itself) is left archived.
                    preview_marker = next(
                        (m for m in preview_versions_response.get('DeleteMarkers', [])
                         if m['Key'] == preview_file and m.get('IsLatest', False)), None)
                    if not _archived_with_file(delete_marker, preview_marker):
                        logger.info(f"Preview file {preview_file} was not archived with {full_key} - skipping")
                        continue

                    # Find the latest version
                    preview_latest_version = max(preview_versions, key=lambda v: v['LastModified'])

                    if preview_latest_version:
                        # Carry the preview's own metadata forward with unarchive provenance
                        preview_head = s3_client.head_object(
                            Bucket=bucket,
                            Key=preview_file,
                            VersionId=preview_latest_version['VersionId']
                        )
                        preview_metadata = preview_head.get('Metadata', {}).copy()
                        preview_metadata.update(build_change_metadata(
                            VAMS_CHANGE_SOURCE_FILE_UNARCHIVE,
                            acting_user
                        ))

                        # Copy the latest version to create a new current version (effectively unarchiving)
                        # Use copy() which automatically handles multipart for large files
                        s3_resource.Object(bucket, preview_file).copy(
                            CopySource={
                                'Bucket': bucket,
                                'Key': preview_file,
                                'VersionId': preview_latest_version['VersionId']
                            },
                            ExtraArgs={
                                **replace_metadata_copy_args(preview_head, preview_metadata),
                                # Grant the bucket owner full control so a version written into a
                                # cross-account asset bucket is owned/readable by that account.
                                'ACL': 'bucket-owner-full-control'
                            }
                        )
                        logger.info(f"Successfully unarchived preview file {preview_file} from version {preview_latest_version['VersionId']}")
                            
                        # Get relative path for reporting
                        rel_preview_path = _relative_to_location(base_key, preview_file)
                        
                        affected_files.append(rel_preview_path)
                        logger.info(f"Unarchived preview file: {rel_preview_path}")
                except Exception as e:
                    # Log error but continue with other preview files
                    logger.warning(f"Error unarchiving preview file {preview_file}: {e}")

        # Send email for asset file change
        send_subscription_email(databaseId, assetId)
        
        # Return response
        return FileOperationResponseModel(
            success=True,
            message=f"Successfully unarchived file: {file_path}" + 
                    (f" and {len(affected_files) - 1} associated preview files" if len(affected_files) > 1 else ""),
            affectedFiles=affected_files
        )
        
    except UserMetadataTooLargeError as e:
        logger.warning(f"Error unarchiving file: {e}")
        raise VAMSGeneralErrorResponse(USER_METADATA_TOO_LARGE_MESSAGE)
    except ClientError as e:
        logger.exception(f"Error unarchiving file: {e}")
        raise VAMSGeneralErrorResponse(f"Error unarchiving file.")

def copy_file(databaseId: str, assetId: str, source_path: str, dest_path: str, dest_asset_id: Optional[str], dest_database_id: Optional[str] = None, claims_and_roles: Dict = {}) -> FileOperationResponseModel:
    """Copy a file within an asset or between assets (same or cross-database)

    Args:
        databaseId: The database ID
        assetId: The source asset ID
        source_path: The source file path
        dest_path: The destination file path
        dest_asset_id: Optional destination asset ID (if different from source)
        dest_database_id: Optional destination database ID (if different from source)
        claims_and_roles: The claims and roles from the request

    Returns:
        FileOperationResponseModel with the result of the operation
    """
    # Determine effective destination database
    effective_dest_db = dest_database_id if (dest_database_id and dest_database_id != databaseId) else databaseId

    # Validate that source and destination paths are different
    if source_path == dest_path and (dest_asset_id is None or dest_asset_id == assetId) and effective_dest_db == databaseId:
        raise VAMSGeneralErrorResponse("Source and destination paths must be different for copy operation")

    # Get source asset and verify permissions
    source_asset = get_asset_with_permissions(databaseId, assetId, "GET", claims_and_roles)

    # Check if this is a preview file - don't allow direct operations on preview files
    if is_preview_file(source_path):
        raise VAMSGeneralErrorResponse(f"Cannot directly copy preview files. Copy the base file instead.")

    # Determine if this is a cross-asset or cross-database operation
    is_cross_asset = (dest_asset_id is not None and dest_asset_id != assetId) or (dest_database_id is not None and dest_database_id != databaseId)

    # Get destination asset if cross-asset operation
    if is_cross_asset:
        dest_asset = get_asset_with_permissions(effective_dest_db, dest_asset_id or assetId, "POST", claims_and_roles)

        # Validate cross-asset permissions
        if not validate_cross_asset_permissions(source_asset, dest_asset, claims_and_roles):
            raise VAMSAuthorizationDeniedResponse()

        # A copy to another asset takes the file's bytes out of the source asset, so the quarantine
        # block applies to it as to a download (a no-op unless COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD
        # is on). Checked after both assets are authorized, so a refused caller never learns the
        # source's state. A copy within the asset keeps the bytes where the block still applies.
        check_quarantine_block(databaseId, assetId, message=QUARANTINE_COPY_BLOCK_MESSAGE)
    else:
        # Same asset, need POST permission
        dest_asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Get asset locations
    source_bucket, source_base_key = get_asset_s3_location(source_asset)
    dest_bucket, dest_base_key = get_asset_s3_location(dest_asset)
    
    # Use smart path resolution to avoid duplication for both source and destination
    source_key = resolve_asset_file_path(source_base_key, source_path)
    dest_key = resolve_asset_file_path(dest_base_key, dest_path)

    # The key listed at '/' is the destination asset's top-level folder (see delete_file): no file is copied
    # onto it
    if relative_path_in(dest_base_key, dest_key) == "/":
        raise VAMSGeneralErrorResponse("Cannot copy a file onto the top-level asset folder")
    # A key ending in '/' is a folder entry: a file copied there would become one, and its viewer data would land
    # in another file's viewer-data folder (viewer_data_prefix drops the slashes)
    if dest_key.endswith('/') and not source_key.endswith('/'):
        raise VAMSGeneralErrorResponse("Cannot copy a file onto a folder")

    refuse_nested_key(nested_locations_for(source_asset, source_bucket, source_base_key), source_key,
                      "Source file not found.")
    refuse_preview_name_destination(dest_base_key, dest_key)
    refuse_unwritable_key(dest_asset, dest_bucket, dest_base_key, dest_key, NESTED_PATH_REFUSAL)

    # The request model bounded destinationPath; the resolved key carries the destination asset's prefix
    # as well and is what S3 measures. Refuse it here, before the source is even looked up, so an
    # over-long destination is a plain 400 rather than a misleading "Error accessing destination path".
    if exceeds_s3_object_key_limit(dest_key):
        raise VAMSGeneralErrorResponse("File key exceeds the maximum S3 object key length")

    # The destination name gets the same blocked-extension check as an uploaded file name.
    if not validateUnallowedFileExtensionAndContentType(dest_key, ""):
        raise VAMSGeneralErrorResponse("File type not allowed for the destination file name.")
    
    # Check if source exists
    try:
        s3_client.head_object(Bucket=source_bucket, Key=source_key)
    except ClientError as e:
        if _is_missing_object_error(e):
            raise VAMSGeneralErrorResponse(f"Source file not found.")
        raise_if_storage_access_denied(e, "a file copy source check")
        raise VAMSGeneralErrorResponse(f"Error checking source file.")
    
    # Check if destination already exists using the helper function
    if check_destination_file_exists(dest_bucket, dest_key, dest_path):
        raise VAMSGeneralErrorResponse(f"Destination file already exists.")

    # Extract acting user for provenance tracking
    acting_user = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Copy the file with change provenance
    success = copy_s3_object(
        source_bucket,
        source_key,
        dest_bucket,
        dest_key,
        source_asset_id=assetId,
        source_database_id=databaseId,
        dest_asset_id=dest_asset_id if is_cross_asset else assetId,
        dest_database_id=effective_dest_db,
        change_source=VAMS_CHANGE_SOURCE_FILE_COPY,
        change_user_id=acting_user,
        source_rel_path=source_path,
        # A copy whose metadata is over the Amazon S3 limit answers the message that names it
        raise_metadata_refusal=True
    )

    if not success:
        raise VAMSGeneralErrorResponse(f"Failed to copy file.")

    # Process preview files using centralized helper
    copied_preview_files = process_preview_files(
        operation='copy',
        bucket=source_bucket,
        source_key=source_key,
        dest_key=dest_key,
        base_key=dest_base_key,
        source_asset_id=assetId,
        source_database_id=databaseId,
        dest_asset_id=dest_asset_id if is_cross_asset else assetId,
        dest_database_id=effective_dest_db,
        dest_bucket=dest_bucket,
        source_location=source_base_key
    )

    # Copy the file's own viewer data, not another file's in a folder named like it
    source_aux, source_keep = viewer_data_scope(databaseId, source_key)
    copy_auxiliary_files(source_aux, viewer_data_prefix(effective_dest_db, dest_key), keep=source_keep)

    # Copy metadata and attributes to the destination (merge with existing), keyed by the files'
    # listed paths whichever form the request named them by
    source_rel = _relative_to_location(source_base_key, source_key)
    dest_rel = _relative_to_location(dest_base_key, dest_key)
    actual_dest_asset = dest_asset_id if is_cross_asset else assetId
    metadata_copied = _copy_file_metadata_to_destination(
        databaseId, assetId, source_rel,
        effective_dest_db, actual_dest_asset, dest_rel
    )

    # Send email for asset file change
    send_subscription_email(effective_dest_db, actual_dest_asset)

    # Return response
    affected_files = [dest_path] + copied_preview_files
    return FileOperationResponseModel(
        success=True,
        message=f"Successfully copied file from {source_path} to {dest_path}" +
                (f" in asset {dest_asset_id}" if is_cross_asset else "") +
                (f" and {len(copied_preview_files)} associated preview files" if copied_preview_files else "") +
                (f" and {metadata_copied} metadata/attribute records" if metadata_copied else ""),
        affectedFiles=affected_files
    )

def move_file(databaseId: str, assetId: str, source_path: str, dest_path: str, claims_and_roles: Dict) -> FileOperationResponseModel:
    """Move or rename a file within an asset
    
    This function handles both moving files to different paths and renaming files in place.
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        source_path: The source file path
        dest_path: The destination file path
        claims_and_roles: The claims and roles from the request
        
    Returns:
        FileOperationResponseModel with the result of the operation
    """
    # Validate that source and destination paths are different
    if source_path == dest_path:
        raise VAMSGeneralErrorResponse("Source and destination paths must be different")
    
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Check if this is a preview file - don't allow direct operations on preview files
    if is_preview_file(source_path):
        raise VAMSGeneralErrorResponse("Cannot directly move or rename preview files. Move or rename the base file instead.")
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # Use smart path resolution to avoid duplication
    source_key = resolve_asset_file_path(base_key, source_path)
    dest_key = resolve_asset_file_path(base_key, dest_path)

    # The key listed at '/' is the top-level asset folder (see delete_file): it is not moved, and no file is
    # moved onto it
    if relative_path_in(base_key, source_key) == "/":
        raise VAMSGeneralErrorResponse("Cannot move or rename the top-level asset folder")
    if relative_path_in(base_key, dest_key) == "/":
        raise VAMSGeneralErrorResponse("Cannot move or rename a file onto the top-level asset folder")
    # A key ending in '/' is a folder entry (see copy_file)
    if dest_key.endswith('/') and not source_key.endswith('/'):
        raise VAMSGeneralErrorResponse("Cannot move or rename a file onto a folder")

    # Moving deletes the source, so a source key another live asset also holds is left alone
    nested = nested_locations_for(asset, bucket, base_key, destructive=True)
    refuse_nested_key(nested, source_key, "Source file not found.")
    refuse_nested_key(nested, dest_key, NESTED_PATH_REFUSAL)
    refuse_preview_name_destination(base_key, dest_key)

    # A single-file asset's own object stays at the key its location names
    if names_own_object(base_key, source_path):
        raise VAMSGeneralErrorResponse("The file of a single-file asset cannot be moved or renamed.")

    # The request model bounded destinationPath; the resolved key carries the asset prefix as well and
    # is what S3 measures. Refuse it here, before the source is even looked up, so an over-long
    # destination is a plain 400 rather than a misleading "Error checking destination file".
    if exceeds_s3_object_key_limit(dest_key):
        raise VAMSGeneralErrorResponse("File key exceeds the maximum S3 object key length")

    # The destination name gets the same blocked-extension check as an uploaded file name.
    if not validateUnallowedFileExtensionAndContentType(dest_key, ""):
        raise VAMSGeneralErrorResponse("File type not allowed for the destination file name.")
    
    # Check if source exists and is not archived
    try:
        source_object = s3_client.head_object(Bucket=bucket, Key=source_key)
    except ClientError as e:
        if _is_missing_object_error(e):
            # Check if file is archived
            if is_file_archived(bucket, source_key):
                raise VAMSGeneralErrorResponse("Cannot move or rename archived file. Unarchive it first.")
            else:
                raise VAMSGeneralErrorResponse("Source file not found.")
        raise_if_storage_access_denied(e, "a file move source check")
        raise VAMSGeneralErrorResponse("Error checking source file.")
    
    # Check if file is archived (even if it exists)
    if is_file_archived(bucket, source_key):
        raise VAMSGeneralErrorResponse("Cannot move or rename archived file. Unarchive it first.")
    
    # Check if destination already exists (including archived versions)
    try:
        # Check current version
        try:
            s3_client.head_object(Bucket=bucket, Key=dest_key)
            raise VAMSGeneralErrorResponse("Destination file already exists.")
        except ClientError as e:
            if e.response['Error']['Code'] != 'NoSuchKey' and e.response['Error']['Code'] != '404':
                # Only raise for errors other than "file not found"
                logger.exception(f"Error checking destination file: {e}")
                raise VAMSGeneralErrorResponse("Error checking destination file.")
            # If NoSuchKey or 404, file doesn't exist - this is what we want, continue
        
        # Check for archived versions
        versions_response = s3_client.list_object_versions(
            Bucket=bucket,
            Prefix=dest_key,
            MaxKeys=10
        )
        
        # Check if any versions or delete markers exist for this exact key
        has_versions = any(version['Key'] == dest_key for version in versions_response.get('Versions', []))
        has_delete_markers = any(marker['Key'] == dest_key for marker in versions_response.get('DeleteMarkers', []))
        
        if has_versions or has_delete_markers:
            raise VAMSGeneralErrorResponse("Destination file already exists (including archived versions).")
            
    except VAMSGeneralErrorResponse:
        raise
    except ClientError as e:
        # Handle any ClientError from list_object_versions
        logger.exception(f"Error checking destination file versions: {e}")
        raise VAMSGeneralErrorResponse("Error checking destination file.")
    except Exception as e:
        logger.exception(f"Unexpected error checking destination file: {e}")
        raise VAMSGeneralErrorResponse("Error checking destination file.")

    # Extract acting user for provenance tracking
    acting_user = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # Classify the change source (move vs rename)
    change_source = classify_move_change_source(source_path, dest_path)

    # Move the file with change provenance
    success = move_s3_object(
        bucket,
        source_key,
        bucket,
        dest_key,
        change_source=change_source,
        change_user_id=acting_user,
        from_db=databaseId,
        from_asset=assetId,
        from_path=source_path,
        marker_history={'databaseId': databaseId, 'assetId': assetId,
                        'path': _relative_to_location(base_key, source_key),
                        'changeSource': change_source, 'userId': acting_user},
        # A move or rename whose metadata is over the Amazon S3 limit answers the message that names it
        raise_metadata_refusal=True,
    )

    if not success:
        raise VAMSGeneralErrorResponse("Failed to move file.")
    
    # Process preview files using centralized helper
    moved_preview_files = process_preview_files(
        operation='move',
        bucket=bucket,
        source_key=source_key,
        dest_key=dest_key,
        base_key=base_key,
        source_asset_id=assetId,
        source_database_id=databaseId,
        source_location=base_key,
        marker_change=(change_source, acting_user),
    )
    
    # Move the file's own viewer data, not another file's in a folder named like it
    source_aux, source_keep = viewer_data_scope(databaseId, source_key)
    move_auxiliary_files(source_aux, viewer_data_prefix(databaseId, dest_key), keep=source_keep)

    # Move metadata and attributes: copy to new path (merge), then delete from old path, keyed by the
    # files' listed paths whichever form the request named them by
    source_rel = _relative_to_location(base_key, source_key)
    dest_rel = _relative_to_location(base_key, dest_key)
    metadata_moved = _copy_file_metadata_to_destination(
        databaseId, assetId, source_rel,
        databaseId, assetId, dest_rel
    )
    if metadata_moved > 0:
        delete_file_metadata(databaseId, assetId, source_rel)

    # The file's usage counters follow it to the new path
    rekey_file_rows(databaseId, assetId, [(source_rel, dest_rel)])

    # Send email for asset file change
    send_subscription_email(databaseId, assetId)

    # Return response
    affected_files = [source_path, dest_path] + moved_preview_files
    return FileOperationResponseModel(
        success=True,
        message=f"Successfully moved file from {source_path} to {dest_path}" +
                (f" and {len(moved_preview_files) // 2} associated preview files" if moved_preview_files else "") +
                (f" and {metadata_moved} metadata/attribute records" if metadata_moved else ""),
        affectedFiles=affected_files
    )

def revert_file_version(databaseId: str, assetId: str, file_path: str, version_id: str, claims_and_roles: Dict) -> RevertFileVersionResponseModel:
    """Revert a file to a previous version by copying it as the new current version
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The file path to revert
        version_id: The version ID to revert to
        claims_and_roles: The claims and roles from the request
        
    Returns:
        RevertFileVersionResponseModel with the result of the operation
    """
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)

    # The key listed at '/' is the top-level asset folder (see delete_file)
    if relative_path_in(base_key, full_key) == "/":
        raise VAMSGeneralErrorResponse("Cannot revert the top-level asset folder")

    refuse_unwritable_key(asset, bucket, base_key, full_key, "File not found.")
    
    # Check if file exists
    try:
        # Get object metadata with version history
        metadata = get_s3_object_metadata(bucket, full_key, include_versions=True)
        
        # Check if the specified version exists
        if not metadata.get('versions'):
            raise VAMSGeneralErrorResponse(f"No version history found for file.")
        
        version_found = False
        for version in metadata.get('versions', []):
            if version['versionId'] == version_id:
                version_found = True
                # Check if version is already the latest
                if version['isLatest']:
                    raise VAMSGeneralErrorResponse(f"Version is already the current version")
                # Check if version is archived
                if version['isArchived']:
                    raise VAMSGeneralErrorResponse(f"Cannot revert to archived version.")
                break
        
        if not version_found:
            raise VAMSGeneralErrorResponse("Version not found for file")
        
    except ClientError as e:
        if _is_missing_object_error(e):
            raise VAMSGeneralErrorResponse(f"File not found.")
        raise VAMSGeneralErrorResponse(f"Error checking file.")
    
    # Get the current version ID for reference
    current_version_id = next((v['versionId'] for v in metadata.get('versions', []) if v['isLatest']), None)

    # Copy the specified version to create a new current version
    try:
        # Start from the reverted-to version's metadata, then overlay fileRevert
        # provenance so the new current version reflects the revert action.
        source_head = s3_client.head_object(Bucket=bucket, Key=full_key, VersionId=version_id)
        new_metadata = source_head.get('Metadata', {}).copy()
        acting_user = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]
        new_metadata.update(build_change_metadata(VAMS_CHANGE_SOURCE_FILE_REVERT, acting_user, from_version=version_id))

        # Use copy() which automatically handles multipart for large files
        s3_resource.Object(bucket, full_key).copy(
            CopySource={
                'Bucket': bucket,
                'Key': full_key,
                'VersionId': version_id
            },
            ExtraArgs={
                **replace_metadata_copy_args(source_head, new_metadata),
                # Grant the bucket owner full control so a version written into a
                # cross-account asset bucket is owned/readable by that account.
                'ACL': 'bucket-owner-full-control'
            }
        )

        # Get the new version ID
        copy_response = s3_client.head_object(Bucket=bucket, Key=full_key)
        new_version_id = copy_response.get('VersionId', 'null')

    except UserMetadataTooLargeError as e:
        logger.warning(f"Error reverting file version: {e}")
        raise VAMSGeneralErrorResponse(USER_METADATA_TOO_LARGE_MESSAGE)
    except Exception as e:
        logger.exception(f"Error reverting file version: {e}")
        raise VAMSGeneralErrorResponse(f"Failed to revert file version.")

    # Delete the file's own viewer data, which no longer matches the reverted version
    aux_prefix, aux_keep = viewer_data_scope(databaseId, full_key)
    delete_assetAuxiliary_files(aux_prefix, keep=aux_keep)

    #send email for asset file change
    send_subscription_email(databaseId, assetId)
    
    # Return response
    affected_files = [file_path]
    return RevertFileVersionResponseModel(
        success=True,
        message=f"Successfully reverted file {file_path} to version {version_id}",
        filePath=file_path,
        revertedFromVersionId=version_id,
        newVersionId=new_version_id
    )

def get_file_info(databaseId: str, assetId: str, file_path: str, include_versions: bool, claims_and_roles: Dict,
                  show_archived: bool = False) -> FileInfoResponseModel:
    """Get detailed information about a specific file
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The relative file path
        include_versions: Whether to include version history
        claims_and_roles: The claims and roles from the request
        show_archived: Also resolve an archived asset
        
    Returns:
        FileInfoResponseModel with detailed file information
    """
    # Get asset and verify permissions
    asset = get_asset_with_permissions(databaseId, assetId, "GET", claims_and_roles,
                                       include_archived=show_archived)
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)
    nested = nested_locations_for(asset, bucket, base_key)
    refuse_nested_key(nested, full_key, "File not found.")

    # The key version records are compared by (version_entry_key): the file's path in the asset with
    # exactly one leading '/' dropped, 'x' for '{location}x' and '/x' for '{location}/x' (#1977).
    listed_path = relative_path_in(base_key, full_key) if base_key else None
    relative_path_for_lookup = version_entry_key(listed_path if listed_path is not None else full_key)
    
    # Get object metadata
    metadata = get_s3_object_metadata(bucket, full_key, include_versions)
    current_s3_version_id = metadata.pop('currentVersionId', None)
    # The history ledger keys a file by its listed path ('//x' for '{location}/x'); filled below when the
    # versions are enriched, so the current version's row is then read from it
    history_map = None
    
    # Check for Asset Version Mismatch
    # Get current asset version ID if available and versions are requested and not a folder
    if include_versions and 'versions' in metadata and not metadata.get("isFolder", False) and asset.get('currentVersionId'):
        current_version_id = asset.get('currentVersionId', '0')
        
        if current_version_id:
            # Get file version for the current asset version
            asset_file_versions = get_asset_file_versions(databaseId, assetId, current_version_id, relative_path_for_lookup)
            
            # Find the matching version record
            matching_version = None
            if asset_file_versions and asset_file_versions.get('files'):
                # Should only be one record since we filtered by relativeFileKey
                if len(asset_file_versions.get('files')) > 0:
                    matching_version = asset_file_versions.get('files')[0]
            
            # Check each version and set mismatch flag for the current version
            for version in metadata['versions']:
                if version['isLatest']:
                    # If file is archived, it's automatically a mismatch
                    if version['isArchived']:
                        version['currentAssetVersionFileVersionMismatch'] = True
                    # Otherwise check if it matches the version in asset file versions
                    elif matching_version and matching_version.get('versionId') == version['versionId']:
                        version['currentAssetVersionFileVersionMismatch'] = False
                    else:
                        version['currentAssetVersionFileVersionMismatch'] = True

    # The history ledger keys a file by its listed path ('//x' for '{location}/x')
    history_path_key = '/' + relative_path_for_lookup

    # Enrich versions with assetVersionIds — which asset versions reference each file version
    if include_versions and 'versions' in metadata and not metadata.get("isFolder", False):
        # Change-history records for this asset, keyed by (filePath, versionId),
        # for in-memory per-version lookup. filePath uses a leading slash.
        history_map = query_asset_version_history_map(databaseId, assetId)
        try:
            # Build composite key for the databaseIdAssetIdIndex GSI
            db_asset_composite_key = f"{databaseId}:{assetId}"

            # Query the GSI to get all version file records for this database+asset
            all_version_file_records = []
            query_kwargs = {
                'IndexName': 'databaseIdAssetIdIndex',
                'KeyConditionExpression': Key('databaseId:assetId').eq(db_asset_composite_key)
            }

            while True:
                response = asset_version_files_table.query(**query_kwargs)
                all_version_file_records.extend(response.get('Items', []))

                # Check for pagination
                if 'LastEvaluatedKey' in response:
                    query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
                else:
                    break

            # Get asset version metadata for archive filtering and alias labels
            archived_version_ids = set()
            version_alias_map = {}  # assetVersionId -> versionAlias
            try:
                all_asset_versions = get_all_asset_versions(databaseId, assetId)
                for v in all_asset_versions:
                    vid = v.get('assetVersionId', '')
                    if v.get('isArchived', False):
                        archived_version_ids.add(vid)
                    alias = v.get('versionAlias', '')
                    if alias:
                        version_alias_map[vid] = alias
            except Exception as e:
                logger.warning(f"Could not fetch asset version metadata: {e}")

            # Build a lookup map: S3 versionId -> list of assetVersionIds
            # Only include records where fileKey matches our file's relative path
            # Exclude archived asset versions
            version_id_to_asset_versions = {}
            pk_prefix = f"{databaseId}:{assetId}:"

            # One record per asset version: a version created before #1795 can hold this file both
            # with and without the leading slash (D1), and the row without it wins, as in the
            # current-version check above.
            record_by_asset_version = {}
            for record in all_version_file_records:
                # Compared by version_entry_key: a legacy '/x' is this file's, '//x' another file's
                stored_file_key = str(record.get('fileKey') or '')
                record_file_key = version_entry_key(stored_file_key)

                # Only include records that match this file's relative path
                if record_file_key != relative_path_for_lookup:
                    continue

                # Extract assetVersionId from the PK field: "databaseId:assetId:assetVersionId"
                pk_value = record.get('databaseId:assetId:assetVersionId', '')
                if pk_value.startswith(pk_prefix):
                    asset_version_id = pk_value[len(pk_prefix):]
                else:
                    continue

                # Skip archived asset versions
                if asset_version_id in archived_version_ids:
                    continue

                if (asset_version_id not in record_by_asset_version
                        or stored_file_key == stored_version_entry_key(stored_file_key)):
                    record_by_asset_version[asset_version_id] = record

            for asset_version_id, record in record_by_asset_version.items():
                s3_version_id = record.get('versionId')
                if not s3_version_id:
                    continue

                if s3_version_id not in version_id_to_asset_versions:
                    version_id_to_asset_versions[s3_version_id] = []
                version_id_to_asset_versions[s3_version_id].append(asset_version_id)

            # Build display objects with id and label (e.g., {"id": "3", "label": "v3 (RC1)"})
            def build_version_entries(version_ids):
                # Sort numerically when possible
                try:
                    sorted_ids = sorted(version_ids, key=lambda x: int(x))
                except (ValueError, TypeError):
                    sorted_ids = sorted(version_ids)

                entries = []
                for vid in sorted_ids:
                    alias = version_alias_map.get(vid, '')
                    label = f"v{vid} ({alias})" if alias else f"v{vid}"
                    entries.append({'id': vid, 'label': label})
                return entries

            # Populate assetVersionIds on each version entry
            for version in metadata['versions']:
                s3_vid = version.get('versionId')
                if s3_vid and s3_vid in version_id_to_asset_versions:
                    version['assetVersionIds'] = build_version_entries(version_id_to_asset_versions[s3_vid])
                else:
                    version['assetVersionIds'] = []

        except Exception as e:
            logger.warning(f"Failed to enrich file versions with assetVersionIds: {e}")
            # Non-fatal: continue without assetVersionIds enrichment

        # Every version and delete marker gets a change source: its history row, else the version's own
        # metadata, else direct; none when its row or object could not be read (#2151)
        fill_version_change_fields(bucket, [
            VersionEntry(version, full_key, history_path_key, version.get('versionId'),
                         bool(version.get('isArchived')))
            for version in metadata['versions']], history_map)

    # Add preview file information if this is not a preview file itself
    if not is_preview_file(file_path) and not metadata.get('isFolder', False):
        # The newest preview file with an allowed extension, when the asset holds it
        top_preview_file = find_newest_preview_file_for_base(bucket, full_key)
        if top_preview_file and not (contains(base_key, top_preview_file) and nested.keep(top_preview_file)):
            top_preview_file = None
        
        if top_preview_file:
            # Add relative path to the preview file
            relative_preview_path = _relative_to_location(base_key, top_preview_file)
            
            metadata['previewFile'] = relative_preview_path
        else:
            metadata['previewFile'] = ""
    else:
        # For preview files or folders, set empty preview file
        metadata['previewFile'] = ""
    
    # The path relative to the asset's base key, whatever that base key is
    # The file's path in the asset (relative_path_in), which names this key again: a key with an empty
    # segment right after the location ('{location}/x') is '//x', never the '/x' of another file (#1943)
    metadata['relativePath'] = relative_path_in(base_key, full_key) or '/' + relative_path_for_lookup

    # The current version's provenance as its version-list entry shows it: its history row when it has one,
    # else what get_s3_object_metadata read from its metadata (direct when it has none, #2151). A row that could
    # not be read leaves it unknown.
    current_unknown = False
    if not metadata.get('isFolder', False) and current_s3_version_id:
        current_row = (history_map.get(history_key(history_path_key, current_s3_version_id))
                       if history_map is not None
                       else get_version_history_row(databaseId, assetId, history_path_key, current_s3_version_id))
        apply_history_to_current_version(metadata, current_row)
        current_unknown = current_row is HISTORY_ROW_UNREADABLE
    if not metadata.get('isFolder', False) and not metadata.get('changeSource') and not current_unknown:
        metadata['changeSource'] = VAMS_CHANGE_SOURCE_DIRECT
    
    # Return response model
    return FileInfoResponseModel(**metadata)

def create_folder(databaseId: str, assetId: str, request_model: CreateFolderRequestModel, claims_and_roles):
    """Create a folder in S3 for the specified asset"""
    # Verify asset exists
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Get bucket details from asset's bucketId
    bucketDetails = get_default_bucket_details(asset['bucketId'])
    asset_bucket = bucketDetails['bucketName']
    baseAssetsPrefix = bucketDetails['baseAssetsPrefix']
    
    # Get the asset's base location
    asset_base_key = asset.get('assetLocation', {}).get('Key', derive_location(bucketDetails, databaseId, assetId))

    # Normalize the path by combining asset base key with the relative folder path
    normalized_key_path = resolve_asset_file_path(asset_base_key, request_model.relativeKey)
    refuse_unwritable_key(asset, asset_bucket, asset_base_key, normalized_key_path, NESTED_PATH_REFUSAL)

    # The request model bounded relativeKey; the resolved key carries the asset prefix as well and is
    # what S3 measures. Refuse it here, before put_object, so an over-long folder key is a plain 400
    # rather than S3's KeyTooLongError reported as "Error creating folder".
    if exceeds_s3_object_key_limit(normalized_key_path):
        raise VAMSGeneralErrorResponse("File key exceeds the maximum S3 object key length")
    
    # Create the folder in S3 (in S3, folders are represented by zero-byte objects with a trailing slash)
    try:
        s3_client.put_object(
            Bucket=asset_bucket,
            Key=normalized_key_path,
            Body='',
            # Grant the bucket owner full control so a folder marker written into a
            # cross-account asset bucket is owned/readable by that account.
            ACL='bucket-owner-full-control',
            # The asset metadata the bucket-sync handler checks, so it does not stamp the
            # marker by copying it onto itself.
            Metadata=folder_marker_metadata(databaseId, assetId),
        )

        logger.info(f"Created folder {normalized_key_path} in bucket {asset_bucket}")
        
        return CreateFolderResponseModel(
            message=f"Folder created successfully",
            relativeKey=request_model.relativeKey
        )
    except Exception as e:
        logger.exception(f"Error creating folder: {e}")
        raise VAMSGeneralErrorResponse(f"Error creating folder.")

def set_primary_file(databaseId: str, assetId: str, file_path: str, primary_type: str, primary_type_other: Optional[str], claims_and_roles: Dict) -> SetPrimaryFileResponseModel:
    """Set or remove primary type metadata for a file in S3
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The file path to set primary type for
        primary_type: The primary type value (empty string to remove, or one of the allowed values)
        primary_type_other: The custom primary type when primary_type is 'other'
        claims_and_roles: The claims and roles from the request
        
    Returns:
        SetPrimaryFileResponseModel with the result of the operation
    """
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Validate that filePath doesn't end with '/' (folders not allowed)
    if file_path.endswith('/'):
        raise VAMSGeneralErrorResponse("Cannot set primary type on folders. File path must not end with '/'")
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)
    refuse_unwritable_key(asset, bucket, base_key, full_key, "File not found")
    
    # Check if file exists and is not archived
    try:
        current_object = s3_client.head_object(Bucket=bucket, Key=full_key)
    except ClientError as e:
        if _is_missing_object_error(e):
            # Check if file is archived
            if is_file_archived(bucket, full_key):
                raise VAMSGeneralErrorResponse(f"Cannot set primary type on archived file")
            else:
                raise VAMSGeneralErrorResponse(f"File not found")
        raise VAMSGeneralErrorResponse(f"Error checking file")
    
    # Check if file is archived
    if is_file_archived(bucket, full_key):
        raise VAMSGeneralErrorResponse(f"Cannot set primary type on archived file.")
    
    try:
        # Get current metadata
        current_metadata = current_object.get('Metadata', {})
        
        # Determine the metadata value to set
        if primary_type == '':
            # Remove the metadata attribute by excluding it from the new metadata
            new_metadata = {k: v for k, v in current_metadata.items() if k != VAMS_PRIMARY_TYPE_METADATA_KEY}
            operation_message = f"Removed primary type metadata from file: {file_path}"
            final_primary_type = None
        else:
            # Set or update the metadata attribute
            new_metadata = current_metadata.copy()
            if primary_type == 'other':
                new_metadata[VAMS_PRIMARY_TYPE_METADATA_KEY] = primary_type_other
                final_primary_type = primary_type_other
            else:
                new_metadata[VAMS_PRIMARY_TYPE_METADATA_KEY] = primary_type
                final_primary_type = primary_type
            operation_message = f"Set primary type '{final_primary_type}' for file: {file_path}"
        
        # Record the new version as a metadata-only change by the acting user, copied from the
        # current version whose content it keeps
        acting_user = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]
        new_metadata.update(build_change_metadata(
            VAMS_CHANGE_SOURCE_FILE_METADATA_UPDATE,
            acting_user,
            from_version=current_object.get('VersionId')
        ))

        # Copy the object with updated metadata (this creates a new version with the updated metadata)
        # Use s3_resource.meta.client.copy() which supports multi-part uploads for files >5GB
        s3_resource.meta.client.copy(
            CopySource={'Bucket': bucket, 'Key': full_key},
            Bucket=bucket,
            Key=full_key,
            ExtraArgs={
                **replace_metadata_copy_args(current_object, new_metadata),
                # Grant the bucket owner full control so a version written into a
                # cross-account asset bucket is owned/readable by that account.
                'ACL': 'bucket-owner-full-control'
            }
        )
        
        # Send email notification for asset file change
        send_subscription_email(databaseId, assetId)
        
        # Return response
        return SetPrimaryFileResponseModel(
            success=True,
            message=operation_message,
            filePath=file_path,
            primaryType=final_primary_type
        )
        
    except UserMetadataTooLargeError as e:
        logger.warning(f"Error setting primary type metadata: {e}")
        raise VAMSGeneralErrorResponse(USER_METADATA_TOO_LARGE_MESSAGE)
    except Exception as e:
        logger.exception(f"Error setting primary type metadata: {e}")
        raise VAMSGeneralErrorResponse(f"Failed to set primary type metadata.")

def list_asset_files(databaseId: str, assetId: str, query_params: Dict, claims_and_roles: Dict,
                     show_archived: bool = False) -> ListAssetFilesResponseModel:
    """List files for an asset, optionally filtered by asset version.

    With show_archived an archived asset is listed too. Archiving puts a delete marker on every
    file, so an archived asset's listing always includes archived files; a live asset's listing is
    unchanged by the flag.
    """
    # Get asset and verify permissions
    asset = get_asset_with_permissions(databaseId, assetId, "GET", claims_and_roles,
                                       include_archived=show_archived)
    asset_is_archived = asset.get('status') == 'archived'

    # Get asset location
    bucket, key = get_asset_s3_location(asset)

    # Parse basic flag first to determine defaults
    basic_mode = query_params.get('basic', 'false').lower() == 'true'
    asset_version_id = query_params.get('assetVersionId')

    # Parse query parameters
    max_items = query_params.get('maxItems')
    page_size = query_params.get('pageSize')

    request_model = ListAssetFilesRequestModel(
        maxItems=max_items,
        pageSize=page_size,
        startingToken=query_params.get('startingToken'),
        prefix=query_params.get('prefix'),
        includeArchived=asset_is_archived or query_params.get('includeArchived', 'false').lower() == 'true',
        basic=basic_mode,
        assetVersionId=asset_version_id
    )

    # Branch: version listing vs current listing
    if request_model.assetVersionId:
        return list_asset_files_from_version(
            databaseId, assetId, asset, bucket, key, request_model
        )
    else:
        return list_asset_files_current(
            databaseId, assetId, asset, bucket, key, request_model
        )

def list_asset_files_current(databaseId: str, assetId: str, asset: Dict,
                             bucket: str, key: str,
                             request_model: ListAssetFilesRequestModel) -> ListAssetFilesResponseModel:
    """List current files for an asset (existing S3-based logic)"""
    # Create resolved query params for S3 listing
    resolved_query_params = {
        'maxItems': request_model.maxItems,
        'pageSize': request_model.pageSize,
        'startingToken': request_model.startingToken,
        'prefix': request_model.prefix
    }

    # List files with archive status, passing basic_mode flag. The files of an asset nested in this
    # asset's location are that asset's and are not listed.
    result = list_s3_objects_with_archive_status(
        bucket,
        key,
        resolved_query_params,
        request_model.includeArchived,
        basic_mode=request_model.basic,
        nested=nested_locations_for(asset, bucket, key),
        history_owner=(databaseId, assetId)
    )

    # Convert to response model
    file_items = []

    if request_model.basic:
        # Basic mode: Skip preview file processing and version checks
        # Just convert items directly to response models
        for item in result.get('items', []):
            # Skip preview files in basic mode
            if not is_preview_file(item['key']):
                # Set previewFile to empty string for basic mode
                item['previewFile'] = ""
                file_items.append(AssetFileItemModel(**item))
    else:
        # Full mode: Process preview files and version checks
        preview_files = []
        base_files = {}

        # First pass: separate preview files and base files
        for item in result.get('items', []):
            if is_preview_file(item['key']):
                # This is a preview file
                preview_files.append(item)
            else:
                # This is a base file
                file_items.append(AssetFileItemModel(**item))
                # Store in lookup dictionary for preview file matching
                base_files[item['key']] = len(file_items) - 1

        # The page's first and last keys from the S3 listing (archived entries are not part of it)
        listed_keys = [item['key'] for item in result.get('items', []) if not item.get('isArchived')]
        first_listed_key = min(listed_keys) if listed_keys else None
        last_listed_key = max(listed_keys) if listed_keys else None

        # Process preview files: collect each base file's candidates, then attach the newest
        orphaned_preview_files = []
        preview_candidates = {}  # base file index -> [(key, lastModified, isArchived)]

        for preview_item in preview_files:
            # Get the base file key for this preview file
            base_key = get_base_file_for_preview(preview_item['key'])

            # Check if the base file exists
            if base_key in base_files:
                preview_candidates.setdefault(base_files[base_key], []).append((
                    preview_item['key'],
                    preview_item.get('dateCreatedCurrentVersion'),
                    bool(preview_item.get('isArchived')),
                ))
            elif request_model.startingToken and first_listed_key is not None and base_key < first_listed_key:
                # The base file sorts before this page, so it was listed on an earlier page
                continue
            else:
                # Base file doesn't exist, this is an orphaned preview file
                orphaned_preview_files.append(preview_item['key'])

        def _relative_preview_path(preview_key):
            return _relative_to_location(key, preview_key)

        for base_file_index, candidates in preview_candidates.items():
            newest_preview = select_newest_preview_file(candidates)
            if newest_preview:
                # Add relative path to the preview file
                file_items[base_file_index].previewFile = _relative_preview_path(newest_preview)

        # '<file>.previewFile.<ext>' sorts after '<file>', so a file near the end of a page that is
        # followed by another page can have its previews on that next page. Each such file still
        # without a preview is looked up by its own preview prefix.
        if result.get('NextToken') and last_listed_key is not None:
            for base_file_key, base_file_index in base_files.items():
                base_item = file_items[base_file_index]
                if base_file_index in preview_candidates or base_item.isFolder or base_item.isArchived:
                    continue
                if base_file_key + PREVIEW_FILE_PATTERN <= last_listed_key:
                    continue
                newest_preview = find_newest_preview_file_for_base(bucket, base_file_key)
                if newest_preview:
                    base_item.previewFile = _relative_preview_path(newest_preview)

        # Log orphaned preview files
        if orphaned_preview_files:
            logger.warning(f"Found {len(orphaned_preview_files)} orphaned preview files: {orphaned_preview_files}")

        # Initialize previewFile field for files that don't have one
        for file_item in file_items:
            if not hasattr(file_item, 'previewFile'):
                file_item.previewFile = ""

        # Check for Asset Version Mismatch
        # Get current asset version ID if available
        current_version_id = None
        if asset.get('currentVersionId'):
            current_version_id = asset.get('currentVersionId', '0')

        # If we have a current version, check file versions against asset version files
        if current_version_id:
            # Get all file versions for the current asset version
            asset_file_versions = get_asset_file_versions(databaseId, assetId, current_version_id, None)

            # Create a lookup dictionary for faster matching
            file_version_lookup = {}
            if asset_file_versions and asset_file_versions.get('files'):
                for file_version in asset_file_versions.get('files'):
                    relative_key = file_version.get('relativeKey')
                    if relative_key:
                        file_version_lookup[relative_key] = file_version

            # Check each file against the asset version files
            for file_item in file_items:
                # Separate Folder assets are not included ever in asset versions
                if file_item.isFolder:
                    continue

                # If file is archived, it's automatically a mismatch
                if file_item.isArchived:
                    file_item.currentAssetVersionFileVersionMismatch = True
                    continue

                # The entry's stored form of the listed path ('x' for '/x', '//x' for '//x')
                relative_path = stored_version_entry_key(file_item.relativePath)

                # Find matching record in asset file versions
                matching_version = file_version_lookup.get(relative_path)

                # Set mismatch flag
                if matching_version and matching_version.get('versionId') == file_item.versionId:
                    file_item.currentAssetVersionFileVersionMismatch = False
                else:
                    file_item.currentAssetVersionFileVersionMismatch = True

    return ListAssetFilesResponseModel(
        items=file_items,
        NextToken=result.get('NextToken')
    )

def list_asset_files_from_version(databaseId: str, assetId: str, asset: Dict,
                                  bucket: str, key: str,
                                  request_model: ListAssetFilesRequestModel) -> ListAssetFilesResponseModel:
    """List files for a specific asset version

    For basic mode: constructs file list directly from DynamoDB version snapshot (no S3 calls).
    For detailed mode: lists S3 objects, filters to versioned files, overlays saved versionId.
    """
    asset_version_id = request_model.assetVersionId
    logger.info(f"Listing files from asset version {asset_version_id} (basic_mode={request_model.basic})")

    # Validate version exists
    validate_asset_version_exists(databaseId, assetId, asset_version_id)

    # Get versioned file list from DynamoDB
    asset_file_versions = get_asset_file_versions(databaseId, assetId, asset_version_id, None)

    if not asset_file_versions or not asset_file_versions.get('files'):
        logger.info(f"No files found in version {asset_version_id}")
        return ListAssetFilesResponseModel(items=[], NextToken=None)

    # A snapshot taken before nested assets were left out can name a nested asset's files; they are not listed
    nested = nested_locations_for(asset, bucket, key)
    versioned_files = [file_info for file_info in asset_file_versions.get('files', [])
                       if not nested or nested.keep(object_key_for_path(key, file_info.get('relativeKey', '')) or '')]
    logger.info(f"Found {len(versioned_files)} files in version snapshot")

    if request_model.basic:
        # BASIC MODE: Construct file list directly from DynamoDB snapshot - NO S3 calls
        # First pass: separate base files from preview files
        base_file_items = []
        preview_candidates = {}  # base_relative_key -> [(preview relative key, lastModified, False)]

        for file_info in versioned_files:
            relative_key = file_info.get('relativeKey', '')
            full_file_key = object_key_for_path(key, relative_key)

            # Skip preview files — group them under their base file. Paths and entries are keyed by
            # version_entry_key, so '//x' and '/x' keep their own files and previews
            if is_preview_file(full_file_key):
                base_file_key = get_base_file_for_preview(full_file_key)
                base_relative = version_entry_key(_relative_to_location(key, base_file_key))
                preview_candidates.setdefault(base_relative, []).append(
                    (version_entry_key(relative_key), file_info.get('lastModified'), False))
                continue

            file_name = relative_key.rsplit('/', 1)[-1] if '/' in relative_key else relative_key
            relative_path = '/' + version_entry_key(relative_key)

            item = {
                'fileName': file_name,
                'key': full_file_key,
                'relativePath': relative_path,
                'isFolder': False,
                'size': file_info.get('size', 0),
                'dateCreatedCurrentVersion': file_info.get('lastModified', ''),
                'storageClass': 'STANDARD',
                'versionId': file_info.get('versionId'),
                'etag': (file_info.get('etag') or '').strip('"') or None,
                'isArchived': False,
                'primaryType': None,
                'previewFile': "",
                'currentAssetVersionFileVersionMismatch': None
            }
            base_file_items.append(AssetFileItemModel(**item))

        # Second pass: attach each base file's newest preview file
        for file_item in base_file_items:
            item_relative_key = version_entry_key(_relative_to_location(key, file_item.key))
            newest_preview = select_newest_preview_file(preview_candidates.get(item_relative_key, []))
            if newest_preview:
                file_item.previewFile = '/' + newest_preview

        return ListAssetFilesResponseModel(items=base_file_items, NextToken=None)

    else:
        # DETAILED MODE: List S3, filter to versioned files, overlay saved versionId

        # Build lookup of versioned files by the entry's stored form (stored_version_entry_key)
        versioned_file_lookup = {}
        for file_info in versioned_files:
            relative_key = file_info.get('relativeKey', '')
            versioned_file_lookup[relative_key] = file_info

        # List all S3 objects including archived (delete-marker'd) files.
        # include_archived=True ensures soft-deleted files appear in the listing,
        # reducing the number of per-file list_object_versions checks needed.
        # Page internally to exhaustion (following NextToken) so version snapshots
        # with more than one page of files are returned in full.
        all_s3_items = []
        starting_token = None
        while True:
            resolved_query_params = {
                'maxItems': VERSION_LISTING_PAGE_SIZE,
                'pageSize': VERSION_LISTING_PAGE_SIZE,
                'startingToken': starting_token,
                'prefix': None
            }

            s3_result = list_s3_objects_with_archive_status(
                bucket, key, resolved_query_params,
                include_archived=True,
                basic_mode=False,
                nested=nested
            )

            all_s3_items.extend(s3_result.get('items', []))

            starting_token = s3_result.get('NextToken')
            if not starting_token:
                break

        # Filter and process — only include files from the version snapshot
        # Preview files from S3 are ignored; preview grouping is derived from the snapshot itself
        file_items = []
        base_files = {}
        found_relative_keys = set()
        listed_change_fields = {}  # file_items index -> the current version's change fields the listing read

        for s3_item in all_s3_items:
            # The S3 key's entry in its stored form, the form the snapshot lookup is keyed by ('x' for
            # '{location}x', '//x' for '{location}/x')
            relative_key = stored_version_entry_key(_relative_to_location(key, s3_item['key']))

            # Skip all preview files — they'll be grouped from the version snapshot below
            if is_preview_file(s3_item['key']):
                continue

            # Check if this file is in the version snapshot
            if relative_key in versioned_file_lookup:
                # Skip if already emitted. With include_archived=True a key that
                # was archived-then-unarchived can appear twice in the listing
                # (once live, once as a delete-marker entry); the snapshot pins a
                # single version, so only the first occurrence is emitted.
                if relative_key in found_relative_keys:
                    continue

                version_info = versioned_file_lookup[relative_key]
                # The change fields the listing already read for the current version, reused when the snapshot
                # holds that version, so it is not read again (#2151)
                listed_version_id = s3_item.get('versionId')
                listed_fields = ({col: s3_item.get(col) for col in CURRENT_CHANGE_COLUMNS}
                                 if s3_item.get('changeSource') and not s3_item.get('isArchived') else None)
                # Overlay saved versionId and ETag from the version snapshot so they
                # reflect the requested version rather than the current S3 object.
                s3_item['versionId'] = version_info.get('versionId')
                s3_item['etag'] = (version_info.get('etag') or '').strip('"') or None
                s3_item['currentAssetVersionFileVersionMismatch'] = None
                # The snapshot represents a point-in-time live capture, so the file
                # is presented as not-archived regardless of its current S3 state.
                s3_item['isArchived'] = False
                file_items.append(AssetFileItemModel(**s3_item))
                base_files[s3_item['key']] = len(file_items) - 1
                found_relative_keys.add(relative_key)
                if listed_fields and listed_version_id and listed_version_id == version_info.get('versionId'):
                    listed_change_fields[len(file_items) - 1] = listed_fields

        # Check for permanently deleted files: versioned files not found in S3.
        # Since we used include_archived=True above, only truly missing files
        # (permanently deleted from S3) remain in this set.
        missing_relative_keys = set(versioned_file_lookup.keys()) - found_relative_keys
        if missing_relative_keys:
            logger.info(f"Checking {len(missing_relative_keys)} version snapshot files not found in S3 listing")

            def _check_permanently_deleted(relative_key_to_check: str) -> Tuple[str, bool]:
                """Check if a single file has been permanently deleted from S3."""
                full_key = object_key_for_path(key, relative_key_to_check)
                try:
                    versions_response = s3_client.list_object_versions(
                        Bucket=bucket,
                        Prefix=full_key,
                        MaxKeys=1
                    )
                    has_versions = any(
                        v['Key'] == full_key for v in versions_response.get('Versions', [])
                    )
                    has_delete_markers = any(
                        m['Key'] == full_key for m in versions_response.get('DeleteMarkers', [])
                    )
                    return relative_key_to_check, not has_versions and not has_delete_markers
                except Exception as e:
                    logger.warning(f"Error checking S3 versions for {full_key}: {e}")
                    return relative_key_to_check, True

            # Parallelize S3 version checks for better performance with many missing files
            max_workers = min(MAX_PARALLEL_S3_WORKERS, len(missing_relative_keys))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(_check_permanently_deleted, rk): rk
                    for rk in missing_relative_keys
                }
                for future in as_completed(futures):
                    relative_key, is_permanently_deleted = future.result()
                    if is_permanently_deleted:
                        version_info = versioned_file_lookup[relative_key]
                        file_name = relative_key.rsplit('/', 1)[-1] if '/' in relative_key else relative_key
                        relative_path = '/' + version_entry_key(relative_key)
                        full_s3_key = object_key_for_path(key, relative_key)

                        item = {
                            'fileName': file_name,
                            'key': full_s3_key,
                            'relativePath': relative_path,
                            'isFolder': False,
                            'size': version_info.get('size', 0),
                            'dateCreatedCurrentVersion': version_info.get('lastModified', ''),
                            'storageClass': 'STANDARD',
                            'versionId': version_info.get('versionId'),
                            'etag': (version_info.get('etag') or '').strip('"') or None,
                            'isArchived': False,
                            'isPermanentlyDeleted': True,
                            'primaryType': None,
                            'previewFile': "",
                            'currentAssetVersionFileVersionMismatch': None
                        }
                        file_items.append(AssetFileItemModel(**item))
                        logger.info(f"File permanently deleted from S3: {relative_key}")

        # Group preview files from the version snapshot under their base files and attach the newest
        # Only preview files that are part of this version snapshot are considered
        version_preview_candidates = {}  # base file index -> [(preview relative key, lastModified, False)]
        for relative_key, version_info in versioned_file_lookup.items():
            full_file_key = object_key_for_path(key, relative_key)
            if is_preview_file(full_file_key):
                base_key_for_preview = get_base_file_for_preview(full_file_key)
                if base_key_for_preview in base_files:
                    version_preview_candidates.setdefault(base_files[base_key_for_preview], []).append(
                        (version_entry_key(relative_key), version_info.get('lastModified'), False))
        for base_file_index, candidates in version_preview_candidates.items():
            newest_preview = select_newest_preview_file(candidates)
            if newest_preview:
                file_items[base_file_index].previewFile = '/' + newest_preview

        # Initialize previewFile field for files that don't have one
        for file_item in file_items:
            if not hasattr(file_item, 'previewFile'):
                file_item.previewFile = ""

        # Each file shows the change fields of the version the snapshot holds, not of its current version: that
        # version's history row, else its own metadata (already read when it is the current version; not read for a
        # permanently deleted file), else direct; none when it could not be read (#2151)
        snapshot_fields = [{} for _ in file_items]
        snapshot_paths = [('/' + version_entry_key(relative_path_in(key, file_item.key) or ''),
                           file_item.versionId or 'null') for file_item in file_items]
        snapshot_rows, snapshot_unread = get_version_history_rows(databaseId, assetId, snapshot_paths)
        fill_version_change_fields(bucket, [
            VersionEntry(fields, file_item.key, path, file_item.versionId, False,
                         known_fields=listed_change_fields.get(index),
                         readable=not file_item.isPermanentlyDeleted)
            for index, (fields, file_item, (path, _version_id))
            in enumerate(zip(snapshot_fields, file_items, snapshot_paths))],
            snapshot_rows, unread=snapshot_unread)
        for fields, file_item in zip(snapshot_fields, file_items):
            for col in CURRENT_CHANGE_COLUMNS:
                setattr(file_item, col, fields.get(col))

        logger.info(f"Returning {len(file_items)} files in detailed mode from version {asset_version_id}")
        return ListAssetFilesResponseModel(items=file_items, NextToken=None)


def _log_per_file(event, action, path_params, response, requested_path, **kwargs):
    """One record per file the operation acted on (a folder operation lists each), all in the request's
    flush; the requested path when the response names none."""
    for file_path in (getattr(response, "affectedFiles", None) or [requested_path]):
        log_action(event, action, database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=file_path, **kwargs)


def handle_delete_file(event, context) -> APIGatewayProxyResponseV2:
    """Handle DELETE /deleteFile requests
    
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
        request_model = parse(body, model=DeleteFileRequestModel)
        
        # Process request
        response = delete_file(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            request_model.isPrefix,
            request_model.confirmPermanentDelete,
            claims_and_roles
        )
        
        _log_per_file(event, "fileDelete", path_params, response, request_model.filePath,
                      changes={"isPrefix": request_model.isPrefix,
                               "confirmPermanentDelete": request_model.confirmPermanentDelete})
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

def handle_unarchive_file(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /unarchiveFile requests
    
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
        request_model = parse(body, model=UnarchiveFileRequestModel)
        
        # Process request
        response = unarchive_file(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            claims_and_roles
        )
        
        _log_per_file(event, "fileUnarchive", path_params, response, request_model.filePath)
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

def handle_archive_file(event, context) -> APIGatewayProxyResponseV2:
    """Handle DELETE /archiveFile requests
    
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
        request_model = parse(body, model=ArchiveFileRequestModel)
        
        # Process request
        response = archive_file(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            request_model.isPrefix,
            claims_and_roles
        )
        
        _log_per_file(event, "fileArchive", path_params, response, request_model.filePath,
                      changes={"isPrefix": request_model.isPrefix})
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

def handle_copy_file(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /copyFile requests
    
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
        
        # Parse request model (validates destinationAssetId and destinationDatabaseId via @root_validator)
        request_model = parse(body, model=CopyFileRequestModel)

        # Process request
        response = copy_file(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.sourcePath,
            request_model.destinationPath,
            request_model.destinationAssetId,
            request_model.destinationDatabaseId,
            claims_and_roles
        )
        
        log_action(event, "fileCopy", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=request_model.sourcePath,
                   targetFilePath=request_model.destinationPath,
                   targetAssetId=request_model.destinationAssetId or path_params['assetId'],
                   targetDatabaseId=request_model.destinationDatabaseId or path_params['databaseId'],
                   file_count=len(getattr(response, "affectedFiles", None) or []) or None)
        return success(body=response.dict())
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except QuarantineBlockedResponse as refusal:
        return quarantine_refusal(refusal, event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except StorageAccessDeniedError:
        return general_error(status_code=403, body={'message': STORAGE_ACCESS_DENIED_MESSAGE}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)

def handle_move_file(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /moveFile requests
    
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
        request_model = parse(body, model=MoveFileRequestModel)
        
        # Process request
        response = move_file(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.sourcePath,
            request_model.destinationPath,
            claims_and_roles
        )
        
        log_action(event, "fileMove", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=request_model.sourcePath,
                   targetFilePath=request_model.destinationPath,
                   file_count=len(getattr(response, "affectedFiles", None) or []) or None)
        return success(body=response.dict())
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error(event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except StorageAccessDeniedError:
        return general_error(status_code=403, body={'message': STORAGE_ACCESS_DENIED_MESSAGE}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)

def handle_file_info(event, context) -> APIGatewayProxyResponseV2:
    """Handle GET /fileInfo requests
    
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
        
        # Parse request body if present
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
                
            # Parse request model
            request_model = parse(body, model=FileInfoRequestModel)
        else:
            # If no body, require filePath in query parameters
            if 'filePath' not in query_params:
                return validation_error(body={'message': "filePath is required in query parameters or request body"}, event=event)
            
            # Create request model from query parameters
            request_model = FileInfoRequestModel(
                filePath=query_params['filePath'],
                includeVersions=query_params.get('includeVersions', 'false').lower() == 'true'
            )

        show_archived = parse_show_archived(query_params)
        if show_archived is None:
            return validation_error(body={'message': SHOW_ARCHIVED_INVALID_MESSAGE}, event=event)
        
        # Process request
        response = get_file_info(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            request_model.includeVersions,
            claims_and_roles,
            show_archived=show_archived
        )
        
        # The record names the path the file is listed at (the response's relativePath), whichever form
        # the request used, as the file metadata routes do
        log_action(event, "fileInfoGet", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=response.relativePath,
                   request_parameters={"includeVersions": request_model.includeVersions, "showArchived": show_archived})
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

def handle_revert_file_version(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /revertVersion requests
    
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
        
        if 'versionId' not in path_params:
            return validation_error(body={'message': "No version ID in API Call"}, event=event)
        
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
            'versionId': {
                'value': path_params['versionId'],
                'validator': 'STRING_256'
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
        request_model = parse(body, model=RevertFileVersionRequestModel)
        
        # Process request
        response = revert_file_version(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            path_params['versionId'],
            claims_and_roles
        )
        
        log_action(event, "fileVersionRevert", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=request_model.filePath,
                   versionId=path_params['versionId'],
                   changes={"versionId": response.newVersionId},
                   previous={"versionId": response.revertedFromVersionId})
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

def handle_create_folder(event, context) -> APIGatewayProxyResponseV2:
    """Handle POST /createFolder requests
    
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
        request_model = parse(body, model=CreateFolderRequestModel)
        
        # Process request
        response = create_folder(
            path_params['databaseId'],
            path_params['assetId'],
            request_model,
            claims_and_roles
        )
        
        log_action(event, "folderCreate", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=request_model.relativeKey)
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

def delete_auxiliary_preview_asset_files(databaseId: str, assetId: str, file_path: str, claims_and_roles: Dict) -> DeleteAuxiliaryPreviewAssetFilesResponseModel:
    """Delete auxiliary preview asset files for a specific file path
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        file_path: The file path to delete auxiliary files for (treated as a prefix)
        claims_and_roles: The claims and roles from the request
        
    Returns:
        DeleteAuxiliaryPreviewAssetFilesResponseModel with the result of the operation
    """
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Get asset location
    bucket, base_key = get_asset_s3_location(asset)
    
    # Use smart path resolution to avoid duplication
    full_key = resolve_asset_file_path(base_key, file_path)
    nested = nested_locations_for(asset, bucket, base_key)
    refuse_nested_key(nested, full_key, "File not found.")
    if full_key.endswith('/'):
        # A folder: the data of every file in it, except a nested asset's and the file named like the folder's
        aux_prefix, owner_keep = aux_scope(databaseId, base_key, full_key)
        folder_files_keep = folder_aux_keep(databaseId, full_key)
        aux_keep = folder_files_keep if owner_keep is None else (lambda k: owner_keep(k) and folder_files_keep(k))
        aux_keep = _keep_aux(aux_keep, nested, databaseId)
    else:
        # A file: its own viewer data, not another file's in a folder named like it
        aux_prefix, aux_keep = viewer_data_scope(databaseId, full_key)

    # Check if auxiliary files exist under the prefix
    file_count = 0
    deleted_files = []

    try:
        # List objects in the auxiliary bucket with the prefix
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=asset_aux_bucket_name, Prefix=aux_prefix):
            if 'Contents' in page:
                for item in page['Contents']:
                    if aux_keep is None or aux_keep(item['Key']):
                        file_count += 1
                        deleted_files.append(item['Key'])

        if file_count == 0:
            raise VAMSGeneralErrorResponse(f"No auxiliary files found under prefix")

        # Delete the auxiliary files
        _call_with_keep(delete_assetAuxiliary_files, aux_prefix, keep=aux_keep)
        
        # Send email notification for asset change
        send_subscription_email(databaseId, assetId)
        
        return DeleteAuxiliaryPreviewAssetFilesResponseModel(
            success=True,
            message=f"Successfully deleted {file_count} auxiliary preview files under prefix",
            filePath=file_path,
            deletedCount=file_count
        )
    except Exception as e:
        if isinstance(e, VAMSGeneralErrorResponse):
            raise e
        logger.exception(f"Error deleting auxiliary preview files: {e}")
        raise VAMSGeneralErrorResponse(f"Failed to delete auxiliary preview files.")

def delete_asset_preview(databaseId: str, assetId: str, claims_and_roles: Dict) -> DeleteAssetPreviewResponseModel:
    """Delete an asset preview file and clear the previewLocation from the asset record
    
    Args:
        databaseId: The database ID
        assetId: The asset ID
        claims_and_roles: The claims and roles from the request
        
    Returns:
        DeleteAssetPreviewResponseModel with the result of the operation
    """
    # Get asset and verify permissions (need POST permission to modify)
    asset = get_asset_with_permissions(databaseId, assetId, "POST", claims_and_roles)
    
    # Check if asset has a preview
    preview_location = asset.get('previewLocation')
    if not preview_location or not preview_location.get('Key'):
        raise VAMSGeneralErrorResponse(f"Asset {assetId} does not have a preview file")
    
    # Get bucket details
    bucketDetails = get_default_bucket_details(asset.get('bucketId'))
    bucket = bucketDetails['bucketName']
    preview_key = preview_location.get('Key')
    
    # Delete the preview file from S3
    try:
        # Delete all versions of the preview file
        delete_s3_object_all_versions(bucket, preview_key)
        
        # Clear the previewLocation from the asset record
        asset.pop('previewLocation', None)
        
        # Update the asset record in DynamoDB (the whole row: it keeps or gains the location index attributes)
        asset_table.put_item(Item=fill_location_attributes(asset, bucket))
        
        # Send email notification for asset change
        send_subscription_email(databaseId, assetId)
        
        return DeleteAssetPreviewResponseModel(
            success=True,
            message=f"Successfully deleted preview file for asset {assetId}",
            assetId=assetId
        )
    except Exception as e:
        logger.exception(f"Error deleting asset preview: {e}")
        raise VAMSGeneralErrorResponse(f"Failed to delete asset preview.")

def handle_delete_asset_preview(event, context) -> APIGatewayProxyResponseV2:
    """Handle DELETE /deleteAssetPreview requests
    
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
        
        # Process request
        response = delete_asset_preview(
            path_params['databaseId'],
            path_params['assetId'],
            claims_and_roles
        )
        
        log_action(event, "assetPreviewDelete", database_id=path_params['databaseId'], asset_id=path_params['assetId'])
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

def handle_delete_auxiliary_preview_asset_files(event, context) -> APIGatewayProxyResponseV2:
    """Handle DELETE /deleteAuxiliaryPreviewAssetFiles requests
    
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
        request_model = parse(body, model=DeleteAuxiliaryPreviewAssetFilesRequestModel)
        
        # Process request
        response = delete_auxiliary_preview_asset_files(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            claims_and_roles
        )
        
        log_action(event, "auxiliaryPreviewDelete", database_id=path_params['databaseId'],
                   asset_id=path_params['assetId'], file_path=request_model.filePath)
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

def handle_set_primary_file(event, context) -> APIGatewayProxyResponseV2:
    """Handle PUT /setPrimaryFile requests
    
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
        request_model = parse(body, model=SetPrimaryFileRequestModel)
        
        # Process request
        response = set_primary_file(
            path_params['databaseId'],
            path_params['assetId'],
            request_model.filePath,
            request_model.primaryType,
            request_model.primaryTypeOther,
            claims_and_roles
        )
        
        log_action(event, "filePrimarySet", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   file_path=request_model.filePath,
                   changes={"primaryType": request_model.primaryType,
                            "primaryTypeOther": request_model.primaryTypeOther})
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

LIST_FILES_TOO_LARGE_MESSAGE = "File list too large; request a smaller pageSize"


def attach_file_metrics(response, database_id, asset_id, claims_and_roles, show_archived=False):
    """Set `metrics` (the download counters) on each file of a listing page. Missing rows read zero.
    The last actor is included only for a caller who may also edit the asset (PUT), decided here.
    Best effort: a failed read leaves the files without metrics and never fails the listing."""
    try:
        files = [item for item in response.items if not item.isFolder]
        if not files:
            return
        asset = get_asset_record(asset_table, database_id, asset_id, include_archived=show_archived)
        actors = bool(CasbinEnforcer(claims_and_roles).enforce(
            asset_authorization_object(asset, database_id, asset_id), "PUT"))
        keys = {item.relativePath: file_key(database_id, asset_id, item.relativePath) for item in files}
        rows = batch_get_rows(keys.values())
        for item in files:
            row = rows.get(keys[item.relativePath])
            # A redirect marker (a file moved away from this path) is not this file's row: reads zero.
            item.metrics = serialize_entity_metrics(None if is_redirect_row(row) else row, ENTITY_FILE,
                                                    include_actors=actors)
    except Exception as error:
        logger.warning(f"Usage metrics not attached to the file list ({type(error).__name__})")


def list_files_response_bytes(response) -> int:
    """The size of a file list response as the Lambda proxy sends it: the JSON body, escaped once more
    inside the proxy envelope (non-ASCII characters of a key cost six bytes each as \\uXXXX escapes)."""
    return len(json.dumps(json.dumps(response.dict(), default=str)))


def handle_list_files(event, context) -> APIGatewayProxyResponseV2:
    """Handle GET /listFiles requests
    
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

        show_archived = parse_show_archived(query_params)
        if show_archived is None:
            return validation_error(body={'message': SHOW_ARCHIVED_INVALID_MESSAGE}, event=event)

        # Parse basic flag first to determine defaults
        basic_mode = query_params.get('basic', 'false').lower() == 'true'

        # Parse query parameters with conditional defaults based on basic mode.
        # The current-file listing returns a NextToken for external paging, so
        # maxItems only bounds the supplemental archived-marker pagination.
        max_items = query_params.get('maxItems')
        page_size = query_params.get('pageSize')
        if max_items is not None:
            query_params['maxItems'] = int(max_items)
        else:
            query_params['maxItems'] = DEFAULT_LIST_MAX_ITEMS  # Same for both modes
        
        if page_size is not None:
            query_params['pageSize'] = int(page_size)
        else:
            query_params['pageSize'] = DEFAULT_LIST_PAGE_SIZE_BASIC if basic_mode else DEFAULT_LIST_PAGE_SIZE_FULL

        
        # Process request
        response = list_asset_files(
            path_params['databaseId'],
            path_params['assetId'],
            query_params,
            claims_and_roles,
            show_archived=show_archived
        )
        
        # Usage metrics (includeMetrics=true): one batched read of the page's file rows, only when asked.
        if str(query_params.get('includeMetrics', 'false')).lower() == 'true':
            attach_file_metrics(response, path_params['databaseId'], path_params['assetId'],
                                claims_and_roles, show_archived)

        # Long non-ASCII keys can push a full page over the Lambda response limit, which API Gateway
        # reports as an opaque 502. Refuse with a 400 the caller can act on, as bulk download does.
        if list_files_response_bytes(response) > MAX_DOWNLOAD_RESPONSE_BYTES:
            logger.warning("File list response over the response budget; request refused",
                           extra={'itemCount': len(response.items)})
            return validation_error(body={'message': LIST_FILES_TOO_LARGE_MESSAGE}, event=event)

        log_action(event, "fileList", database_id=path_params['databaseId'], asset_id=path_params['assetId'],
                   item_count=len(response.items),
                   request_parameters={**query_params, "showArchived": show_archived})
        if str(query_params.get('includeMetrics', 'false')).lower() == 'true':
            return success(body=response.dict())
        # No `metrics` key on file items unless the listing asked for them (null means unreadable).
        return success(body=response.dict(exclude={'items': {'__all__': {'metrics'}}}))
    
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

#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for asset file operations

    Args:
        event: The API Gateway event
        context: The Lambda context

    Returns:
        APIGatewayProxyResponseV2 with the response
    """
    record_invocation_context(context)
    normalize_event(event)
    try:
        # Get API path and method
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']

        # Route to appropriate handler based on the master API route definitions
        if method == 'GET' and API_LIST_FILES.matches(path):
            return handle_list_files(event, context)
        elif method == 'GET' and API_FILE_INFO.matches(path):
            return handle_file_info(event, context)
        elif method == 'POST' and API_MOVE_FILE.matches(path):
            return handle_move_file(event, context)
        elif method == 'POST' and API_COPY_FILE.matches(path):
            return handle_copy_file(event, context)
        elif method == 'POST' and API_UNARCHIVE_FILE.matches(path):
            return handle_unarchive_file(event, context)
        elif method == 'POST' and API_CREATE_FOLDER.matches(path):
            return handle_create_folder(event, context)
        elif method == 'DELETE' and API_ARCHIVE_FILE.matches(path):
            return handle_archive_file(event, context)
        elif method == 'DELETE' and API_DELETE_FILE.matches(path):
            return handle_delete_file(event, context)
        elif method == 'DELETE' and API_DELETE_ASSET_PREVIEW.matches(path):
            return handle_delete_asset_preview(event, context)
        elif method == 'DELETE' and API_DELETE_AUXILIARY_PREVIEW.matches(path):
            return handle_delete_auxiliary_preview_asset_files(event, context)
        elif method == 'POST' and API_REVERT_FILE_VERSION.matches(path):
            return handle_revert_file_version(event, context)
        elif method == 'PUT' and API_SET_PRIMARY_FILE.matches(path):
            return handle_set_primary_file(event, context)
        else:
            return validation_error(body={'message': "Invalid API path or method"}, event=event)
    
    except Exception as e:
        if is_metadata_refusal(e):
            logger.exception(f"Object metadata refused: {type(e).__name__}")
            return validation_error(body={'message': METADATA_REFUSED_MESSAGE}, event=event)
        logger.exception(f"Unhandled error in lambda_handler: {e}")
        return internal_error(event=event)
