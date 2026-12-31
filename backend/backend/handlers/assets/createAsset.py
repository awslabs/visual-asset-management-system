# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
import uuid
from typing import Optional
from common.timestamps import utc_now
from botocore.config import Config
from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Key
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate
from common.assetHistory import (
    CHANGE_SOURCE_CREATE,
    CHANGE_SOURCE_CREATE_DIRECT,
    build_asset_snapshot,
    write_asset_history_record,
)
from handlers.assets.assetCount import update_asset_count
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action
from common.tagScope import GLOBAL_SCOPE
from common.s3 import region_routing_s3_client, bucket_region_fields
from common.s3MetadataKeys import folder_marker_metadata
# normalize_base_prefix: the one normalization of a registration's baseAssetsPrefix ("assets",
# "assets/" and "/assets/" are one prefix) that every prefix comparison here goes through.
from common.assetLocations import (
    LocationTooDeepError,
    derive_location,
    layout_fields,
    find_conflicts,
    index_ready,
    live_co_owners,
    location_attributes,
    locations_share_key,
    names_database,
    normalize_base_prefix,
    normalize_location,
    ARCHIVED_DATABASE_SUFFIX,
)
from common.auxBaseCollisions import (
    AUX_OVERLAP_EXISTING_KEY_MESSAGE, AUX_OVERLAP_MESSAGE, assert_no_cross_bucket_aux_overlap,
)
from common.s3PathPatterns import AUXILIARY_PREPARED_DOWNLOADS_PREFIX, RESERVED_S3_PREFIX_FOLDERS
from common.systemFolders import SYSTEM_OWNED_FOLDERS
from models.common import BucketNotConnectedError, bucket_not_connected_error
from common.bucketRegistrations import (
    REGISTRATION_SOURCE_FIELD, SOURCE_RUNTIME, registration_source, require_connected,
)
from common.runtimeBucketEvents import ENV_RUNTIME_CREATED_QUEUE_URL
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse, VAMSAuthorizationDeniedResponse, validation_error_message, AssetLocationInUseError
from models.assetsV3 import CreateAssetRequestModel, CreateAssetResponseModel, validate_ascii_asset_id
from common.assetCapabilities import (
    CapabilityNotAvailableError,
    capability_error_body,
    denied_governing_route,
    has_location_check,
    location_facts as build_location_facts,
    resolve_create_capabilities,
)
from common.constants import SYSTEM_USER_ID

# Configure AWS clients
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

region = os.environ['AWS_REGION']
dynamodb = boto3.resource('dynamodb', config=retry_config)
sqs_client = boto3.client('sqs', config=retry_config)
s3_client = region_routing_s3_client()
logger = safeLogger(service_name="CreateAsset")

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    db_database = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    tag_type_table_name = get_table_name(ResourceKeys.TAG_TYPE_STORAGE_TABLE)
    tag_table_name = get_table_name(ResourceKeys.TAG_STORAGE_TABLE)
    asset_versions_table_name = get_table_name(ResourceKeys.ASSET_VERSIONS_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# Initialize DynamoDB tables
asset_table = dynamodb.Table(asset_storage_table_name)
database_table = dynamodb.Table(db_database)
buckets_table = dynamodb.Table(s3_asset_buckets_table)
tag_table = dynamodb.Table(tag_table_name)
tag_type_table = dynamodb.Table(tag_type_table_name)

# Archiving rewrites an asset record under a "{databaseId}#deleted" partition key.
ARCHIVED_DATABASE_SUFFIX = '#deleted'

#######################
# Utility Functions
#######################

def normalize_s3_path(asset_base_key, file_path):
    """
    Intelligently resolve the full S3 key, avoiding duplication if file_path already contains the asset base key.
    
    Args:
        asset_base_key: The base key from assetLocation (e.g., "assetId/" or "custom/path/")
        file_path: The file path from the request (may or may not include the base key)
        
    Returns:
        The properly resolved S3 key without duplication
    """
    # Normalize the asset base key to ensure it ends with '/'
    if asset_base_key and not asset_base_key.endswith('/'):
        asset_base_key = asset_base_key + '/'
    
    # Remove leading slash from file path if present
    if file_path.startswith('/'):
        file_path = file_path[1:]
    
    # Check if file_path already starts with the asset_base_key
    if file_path.startswith(asset_base_key):
        # File path already contains the base key, use as-is
        logger.info(f"File path '{file_path}' already contains base key '{asset_base_key}', using as-is")
        return file_path
    else:
        # File path doesn't contain base key, combine them
        resolved_path = asset_base_key + file_path
        logger.info(f"Combined base key '{asset_base_key}' with file path '{file_path}' to get '{resolved_path}'")
        return resolved_path

def sync_created_queue_url(bucket):
    """The created-events queue of the bucket sync that serves a registration (a row, or the details
    get_default_bucket_details built from it): the queue the deploy wrote on a configuration row (absent on
    rows from earlier releases), or for a registration added at run time the one run-time queue every such
    registration shares, from the RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL environment variable (no parameter is
    published for it). A run-time row stores no queue of its own, so a queue the deployment replaces is never
    left stale on rows. None when the variable is not set.

    Called only when an import is requested (request_existing_files_import). The CDK sets the run-time queue on
    the createAsset API function alone, the one caller that requests an import; bucket sync, which imports
    create_asset for its own creates, never requests one, so it never looks the queue up."""
    if registration_source(bucket) != SOURCE_RUNTIME:
        return bucket.get('syncCreatedQueueUrl')
    queue_url = os.environ.get(ENV_RUNTIME_CREATED_QUEUE_URL) or None
    if queue_url is None:
        logger.warning("The run-time bucket sync queue is not set on this function; no import is requested")
    return queue_url


def get_default_bucket_details(databaseId):
    """Get default S3 bucket details from database default bucket DynamoDB"""
    try:
        db_response = database_table.get_item(
            Key={
                'databaseId': databaseId
            }
        )
        database = db_response.get("Item", {})

        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(database.get('defaultBucketId')),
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

        source = registration_source(bucket)
        return {
            'bucketId': bucket_id,
            'bucketName': bucket_name,
            'baseAssetsPrefix': base_assets_prefix,
            # Whether the bucket's S3 versioning is enabled; a row without the attribute reads as not
            # versioned (fail closed), as bucket sync reads it. A capability may require it.
            'isVersioningEnabled': bucket.get('isVersioningEnabled') is True,
            # Where the import of an existing key goes (sync_created_queue_url, resolved only on that import): a
            # configuration row's own created-events queue; a run-time row stores none.
            REGISTRATION_SOURCE_FIELD: source,
            'syncCreatedQueueUrl': None if source == SOURCE_RUNTIME else bucket.get('syncCreatedQueueUrl'),
            **layout_fields(bucket),
            **bucket_region_fields(bucket)
        }
    except BucketNotConnectedError:
        raise
    except Exception as e:
        logger.exception(f"Error getting database default bucket details: {e}")
        raise VAMSGeneralErrorResponse(f"Error getting database default bucket details.")
    

# The answer of save_asset_details when the (databaseId, assetId) record already exists; create_asset reads it to
# tell a lost race from another failure when it cleans up
ASSET_ALREADY_EXISTS_ERROR = "VAMS General Error: Asset with specified ID already exists"


def _new_asset_record(request_model, database_id, asset_id, initial_version_id, s3_bucket_id, s3_bucket, s3_key,
                      capabilities=None):
    """The row of a newly created asset (no files yet). `assetCapabilities` is always present, `[]` for none."""
    return {
        'databaseId': database_id,
        'assetId': asset_id,
        'assetName': request_model.assetName,
        'description': request_model.description,
        'isDistributable': request_model.isDistributable,
        'tags': request_model.tags if request_model.tags else [],
        'assetCapabilities': list(capabilities or []),
        'assetType': 'none',  # No files yet
        'currentVersionId': initial_version_id,
        'bucketId': s3_bucket_id,
        'assetLocation': {
            'Key': s3_key,
        },
        **location_attributes(s3_bucket, s3_key),
    }


def _undo_failed_create(bucket, key, marker_version, database_id, asset_id, version_id, lost_to_existing_asset):
    """Remove the folder marker and the initial version record a failed asset create left behind (#1385).

    Best effort, logged, never raises (the original error goes on). The marker goes by its VersionId, so no
    delete marker is left and a marker another create wrote to the same key is not touched; on an unversioned
    bucket (marker_version is '') a plain delete. When the create lost a race to an asset that now owns the ID
    (`lost_to_existing_asset`), the version record is that asset's and an unversioned marker is its marker, so
    neither is removed."""
    try:
        if marker_version:
            s3_client.delete_object(Bucket=bucket, Key=key, VersionId=marker_version)
        elif marker_version == '' and not lost_to_existing_asset:
            s3_client.delete_object(Bucket=bucket, Key=key)
        else:
            logger.warning(f"The folder marker {key} of a failed create was left in place")
    except Exception as e:
        logger.exception(f"Could not remove the folder marker {key} after a failed asset create: {e}")
    if version_id is not None and not lost_to_existing_asset:
        try:
            dynamodb.Table(asset_versions_table_name).delete_item(
                Key={'databaseId:assetId': f"{database_id}:{asset_id}", 'assetVersionId': f"{version_id}"})
        except Exception as e:
            logger.exception(f"Could not remove the initial version record of {database_id}/{asset_id}: {e}")


def save_asset_details(asset_data):
    """Save a NEW asset record to DynamoDB.

    Conditional on the (databaseId, assetId) not already existing so a concurrent
    or duplicate create (e.g. a redelivered bucket-sync event) cannot silently
    overwrite an existing asset. Callers treat the conditional failure as
    "asset already exists".
    """
    try:
        asset_table.put_item(
            Item=asset_data,
            ConditionExpression='attribute_not_exists(databaseId) AND attribute_not_exists(assetId)'
        )
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            logger.info(f"Asset already exists on conditional create: {asset_data.get('assetId')}")
            raise VAMSGeneralErrorResponse("Asset with specified ID already exists")
        logger.exception(f"Error saving asset details: {e}")
        raise VAMSGeneralErrorResponse("Error saving asset.")
    except Exception as e:
        logger.exception(f"Error saving asset details: {e}")
        raise VAMSGeneralErrorResponse("Error saving asset.")

def _scopes_for_database(database_id):
    """Return the tag/tag-type resolution scopes for an asset's database.

    An asset's tags resolve within its own database partition plus the shared
    GLOBAL partition; another database's partition is never in scope.
    """
    scopes = [GLOBAL_SCOPE]
    if database_id and database_id != GLOBAL_SCOPE:
        scopes.append(database_id)
    return scopes

def _query_scoped_items(table, database_id):
    """Collect all items from the GLOBAL and database_id partitions of a composite table."""
    items = []
    for scope in _scopes_for_database(database_id):
        query_kwargs = {'KeyConditionExpression': Key('databaseId').eq(scope)}
        while True:
            response = table.query(**query_kwargs)
            items.extend(response.get('Items', []))
            if 'LastEvaluatedKey' in response:
                query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
            else:
                break
    return items

def get_set_tag_types(tags, database_id):
    """Get unique tag types for a list of tags within the asset's DB + GLOBAL scope"""
    uniqueSetTagTypes = []

    # If no tags provided, return no tag types
    if tags is None or len(tags) == 0:
        return uniqueSetTagTypes

    # Loop through every in-scope tag (asset's database partition + GLOBAL)
    for tag in _query_scoped_items(tag_table, database_id):
        # If the tags provided matches the tag looked up, add to uniqueSetTagTypes if it's not already part of the array
        if tag["tagName"] in tags:
            if tag["tagTypeName"] not in uniqueSetTagTypes:
                uniqueSetTagTypes.append(tag["tagTypeName"])

    return uniqueSetTagTypes

def get_required_tag_types(database_id):
    """Get tag types that are required for assets within the asset's DB + GLOBAL scope"""
    # In-scope tag types (asset's database partition + GLOBAL)
    rawTagTypeItems = _query_scoped_items(tag_type_table, database_id)

    # Get tags associated and then exclude tag types from required if no tags associated
    tags = _query_scoped_items(tag_table, database_id)

    formatted_tag_results = {}
    for tagResult in tags:
        tagName = tagResult["tagName"]
        tagTypeName = tagResult["tagTypeName"]

        if tagTypeName not in formatted_tag_results:
            formatted_tag_results[tagTypeName] = [tagName]
        else:
            formatted_tag_results[tagTypeName].append(tagName)

    # Final tag required loops
    tagTypesRequired = []
    for tagType in rawTagTypeItems:
        # if tagtype has "required" set to true and there are tags in formatted_tag_results for the type, add to list
        if tagType.get("required", "False") == "True":
            if tagType["tagTypeName"] in formatted_tag_results:
                tagTypesRequired.append(tagType["tagTypeName"])

    return tagTypesRequired

def verify_all_required_tags_satisfied(assetTags, database_id):
    """Verify that all required tag types are satisfied by the asset tags"""
    assetTagTypes = get_set_tag_types(assetTags, database_id)
    requiredTagTypes = get_required_tag_types(database_id)
    missingTagTypesForError = []

    if requiredTagTypes is None or len(requiredTagTypes) == 0:
        return True
    else:
        for requiredTagType in requiredTagTypes:
            if requiredTagType not in assetTagTypes:
                missingTagTypesForError.append(requiredTagType)

    if len(missingTagTypesForError) == 0:
        return True

    # Raise error with list of required tag types missing from assets
    if len(missingTagTypesForError) > 0:
        raise ValueError(f"Asset Details are missing tags of required tag types: {missingTagTypesForError}")

def check_s3_prefix_exists(bucket_name, prefix):
    """
    Check whether an S3 prefix (folder) is occupied, archived data included.

    Read through list_object_versions rather than list_objects_v2, because the two
    disagree on precisely the state this check exists to detect. Archiving an asset
    issues delete_object with no VersionId over every object under its prefix, so
    the objects are retained as non-current versions behind delete markers.
    list_objects_v2 returns only current objects and reports such a prefix as
    empty; list_object_versions returns the retained versions and the delete
    markers, so an archived asset's prefix still reads as occupied.

    Occupancy is a property of the prefix itself, so this holds whatever assetId
    or bucket record the occupying asset belongs to — including an asset whose key
    was supplied through bucketExistingKey and shares no segment with its assetId.

    The probe drops the trailing slash and re-filters, because a key equal to the
    prefix without it is a conflict that the slash-bearing prefix does not match.
    bucketExistingKey accepts `legacy`, which normalize_s3_path resolves to
    `<base>legacy` with no trailing slash, and `<base>legacy` sorts immediately
    outside `<base>legacy/` — so probing only the slash-bearing form reports the
    location free while resolve_asset_file_path (handlers/assets/assetFiles.py)
    appends the slash and reads the very same objects. Widening the probe alone
    would match a sibling such as `<base>legacy-other/`, so each returned key is
    accepted only when it equals the bare form or sits under the slash-bearing
    one. This asks whether objects occupy one location in S3; whether two asset
    locations overlap is a different question, which keys_conflict() answers with
    common.assetLocations.locations_share_key.

    Args:
        bucket_name: S3 bucket name
        prefix: S3 prefix to check (should end with '/')

    Returns:
        bool: True if any object version or delete marker occupies the prefix
    """
    bare = prefix.rstrip('/')
    folder = bare + '/'
    try:
        response = s3_client.list_object_versions(
            Bucket=bucket_name,
            Prefix=bare,
            MaxKeys=100  # Enough to see past sibling keys sharing the bare prefix
        )
        for entry in (response.get('Versions') or []) + (response.get('DeleteMarkers') or []):
            key = entry.get('Key', '')
            if key == bare or key.startswith(folder):
                return True
        # A truncated page whose entries were all siblings leaves the question open, so
        # treat it as occupied rather than free: this check is the only occupancy guard on
        # the derived branch, and reading it as free is the failure that admits a takeover.
        return bool(response.get('IsTruncated'))
    except Exception as e:
        logger.exception(f"Error checking S3 prefix existence: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")

def check_s3_key_exists(bucket_name, key):
    """
    Check if a specific S3 key exists
    
    Args:
        bucket_name: S3 bucket name
        key: S3 key to check
        
    Returns:
        bool: True if key exists, False otherwise
    """
    try:
        s3_client.head_object(Bucket=bucket_name, Key=key)
        return True
    except s3_client.exceptions.ClientError as e:
        if e.response['Error']['Code'] == '404':
            return False
        else:
            logger.exception(f"Error checking S3 key existence: {e}")
            raise VAMSGeneralErrorResponse("Error validating S3 location")
    except Exception as e:
        logger.exception(f"Error checking S3 key existence: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")

def check_s3_folder_has_objects(bucket_name, folder_key):
    """Whether any current object is stored under ``folder_key`` (which ends in ``/``).

    One ``list_objects_v2`` with ``MaxKeys=1``: S3 applies ``Prefix`` before ``MaxKeys``, so a
    single entry answers the existence question, and every key it can return lies under the
    folder because the prefix ends in ``/``.
    """
    try:
        response = s3_client.list_objects_v2(Bucket=bucket_name, Prefix=folder_key, MaxKeys=1)
        return bool(response.get('Contents'))
    except Exception as e:
        logger.exception(f"Error checking S3 folder contents: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")


def normalize_location_key(key):
    """Normalize an S3 location key for comparison (strip leading slash).

    Values resolved by normalize_s3_path() have their leading slash stripped, so we
    normalize stored assetLocation.Key values the same way before comparing.
    """
    if not key:
        return ''
    return key.lstrip('/')


# Folder names a bucketExistingKey may not pass through: the reserved VAMS system folders bucket sync
# skips (pipeline run I/O, previews, temporary uploads, workspaces) and the prepared-downloads folder.
RESERVED_EXISTING_KEY_FOLDERS = (RESERVED_S3_PREFIX_FOLDERS | SYSTEM_OWNED_FOLDERS
                                 | {AUXILIARY_PREPARED_DOWNLOADS_PREFIX.strip('/')})
RESERVED_EXISTING_KEY_MESSAGE = ("The specified bucketExistingKey is inside a folder VAMS reserves for system "
                                 "use. Choose another location.")
FILE_EXISTING_KEY_MESSAGE = ("The specified bucketExistingKey names a file. It must name a folder (a key ending "
                             "in /) that holds the asset's files.")
RESERVED_ASSET_ID_MESSAGE = ("The specified assetId is the name of a folder VAMS reserves for system use. "
                             "Choose another asset ID.")
DATABASE_FOLDER_EXISTING_KEY_MESSAGE = ("The specified bucketExistingKey must name a folder inside this database's "
                                        "own folder (the folder named after the database ID) in the database "
                                        "default S3 bucket location.")


def existing_key_in_database_folder(s3_key, base_prefix, database_id):
    """Whether a resolved bucketExistingKey names a folder strictly inside `{base prefix}{databaseId}/`, the folder a
    `{databaseId}/{assetId}` registration keeps the database's assets in (#1979).

    The key is read as the folder it names: its leading slashes are dropped, as normalize_location_key drops them,
    and a trailing `/` is added. The comparison is exact, as S3 keys are. The database folder itself, a folder of
    only empty segments directly in it, and every key outside it are not inside."""
    folder = normalize_location_key(s3_key)
    if not folder.endswith('/'):
        folder += '/'
    database_folder = f"{normalize_base_prefix(base_prefix)}{database_id}/"
    return folder.startswith(database_folder) and folder[len(database_folder):].strip('/') != ''


def is_reserved_asset_id(asset_id):
    """Whether an assetId names a reserved VAMS system folder. A location derived from it,
    ``{base prefix}{assetId}/``, would be that folder."""
    return bool(asset_id) and asset_id in RESERVED_EXISTING_KEY_FOLDERS


def is_reserved_existing_key(s3_key, base_prefix):
    """Whether a resolved bucketExistingKey has a reserved VAMS system folder as a path segment of the part
    under the bucket's base prefix. The base prefix itself is the registration's choice and is not checked,
    so a prefix such as ``exports/workspace/`` does not refuse every key under it."""
    key = (s3_key or "").lstrip("/")
    base = (base_prefix or "").strip("/")
    if base and key.startswith(base + "/"):
        key = key[len(base) + 1:]
    return any(part in RESERVED_EXISTING_KEY_FOLDERS for part in key.split("/"))


def keys_conflict(existing_key, target_key):
    """Whether two stored S3 asset locations hold a key in common.

    Decided by `common.assetLocations.locations_share_key` over the keys each
    location holds (a folder: every key under it; a single file: its object, its
    companion folder `{key}/` and its own previews `{key}.previewFile.{ext}`). That
    covers an exact match and one location holding the other's key, and also two
    locations that share a key neither of them names: `a/x` and `a/x.previewFile`
    both hold `a/x.previewFile.previewFile.z`. An empty location conflicts with nothing.
    """
    return locations_share_key(normalize_location_key(existing_key), normalize_location_key(target_key))


def prefix_roots_overlap(prefix_a, prefix_b):
    """Whether two bucket records' base prefixes cover overlapping S3 keys.

    Equal prefixes overlap, and so does a nested pair: records at 'assets/' and
    'assets/team1/' on one bucket both cover every key under 'assets/team1/', so
    an asset registered under either can occupy a key the other's assets reach.
    An empty prefix is the bucket root, which contains every prefix in it.
    """
    prefix_a = normalize_base_prefix(prefix_a)
    prefix_b = normalize_base_prefix(prefix_b)
    return (prefix_a == prefix_b
            or prefix_a.startswith(prefix_b)
            or prefix_b.startswith(prefix_a))


def resolve_colocated_bucket_ids(bucket_id, bucket_name, base_assets_prefix):
    """Return every registered bucketId whose prefix root overlaps this location.

    Ownership records are indexed by bucketId, but several bucket records can point
    into the same physical region of one bucket — either at the same
    baseAssetsPrefix, or at prefixes that nest one inside the other — in which case
    assets held under different bucketIds share S3 keys. Keying an ownership check
    on a single bucketId would let a record under a sibling bucketId slip past it,
    so the check runs against every overlapping bucketId.

    Overlap is deliberately wider than equality: a record included here only
    widens the set of asset records the ownership checks read, and the conflict
    verdict itself still rests on keys_conflict() comparing full keys, so an
    unrelated asset under an overlapping record cannot cause a false rejection.

    Read through the bucketNameGSI, which is partitioned on bucketName, so this
    is a keyed query over one physical bucket's records rather than a table scan.
    The asset's own bucketId is always included, so the caller still gets the
    primary check when no sibling record exists.

    Args:
        bucket_id: The bucketId the new asset will use
        bucket_name: The physical S3 bucket name that bucketId resolves to
        base_assets_prefix: The normalized base prefix that bucketId resolves to

    Returns:
        list: bucketIds whose prefix root overlaps this one, own bucketId first
    """
    bucket_ids = [bucket_id]
    if not bucket_name:
        return bucket_ids

    try:
        query_kwargs = {
            'IndexName': 'bucketNameGSI',
            'KeyConditionExpression': Key('bucketName').eq(bucket_name),
        }
        while True:
            response = buckets_table.query(**query_kwargs)
            for item in response.get('Items', []):
                candidate_id = item.get('bucketId')
                if not candidate_id or candidate_id in bucket_ids:
                    continue
                if prefix_roots_overlap(item.get('baseAssetsPrefix'), base_assets_prefix):
                    bucket_ids.append(candidate_id)

            if 'LastEvaluatedKey' in response:
                query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
            else:
                break
    except Exception as e:
        logger.exception(f"Error resolving colocated bucket records: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")

    return bucket_ids


def log_unusable_location_record(item, context):
    """Log an asset record the key comparison cannot evaluate.

    A record whose assetLocation.Key is absent or empty compares as "no conflict"
    against every target, so it is skipped rather than protected. No reachable
    create path produces one, which is why this logs instead of rejecting — a
    rejection would turn one malformed row into a create-path outage for the whole
    bucket — but the row is recorded so a fail-open skip is visible.

    A record with no bucketId is not on BucketIdGSI at all and so cannot be
    logged here; on the derived-key branch such a record's data is still caught
    by the S3 prefix check, which reads the bucket rather than the index.
    """
    logger.warning(
        f"Skipping asset record with no usable assetLocation.Key during {context}: "
        f"{item.get('databaseId')}:{item.get('assetId')}"
    )


def assert_location_not_owned_by_index(bucket_name, resolved_s3_key):
    """Refuse a location that shares a key with an asset in the location index.

    The index covers every asset row of the bucket, live and archived, across every registration
    of that bucket, so this replaces the BucketIdGSI walk once the backfill marker exists: the
    ancestor lookups and one descendant query cost O(depth) instead of O(assets in the bucket).

    Returns:
        True when the index answered; False when it cannot answer for this location (more
        candidate locations than it checks, or a lookup that does not finish within its page
        limit), and the caller checks the location with the BucketIdGSI walk instead.

    Raises:
        VAMSGeneralErrorResponse: with the same refusal as the walk when an asset owns a key the
            location covers, and the generic validation error when the index cannot be read.
    """
    try:
        conflicts = find_conflicts(asset_table, bucket_name, resolved_s3_key)
    except (LocationTooDeepError, RuntimeError) as e:
        logger.warning(f"Location {resolved_s3_key} cannot be checked against the location index ({e}); "
                       "checking the asset records instead")
        return False
    except Exception as e:
        logger.exception(f"Error validating location ownership against the location index: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")
    if conflicts:
        owner = conflicts[0]
        holder = f"{owner.database_id}:{owner.asset_id} at {owner.location}"
        logger.warning(f"Location {resolved_s3_key} conflicts with existing asset {holder}")
        raise AssetLocationInUseError(
            "The specified bucketExistingKey is already in use by another asset", owner=holder)
    return True


def assert_existing_key_not_owned(bucket_ids, resolved_s3_key, bucket_name=None):
    """Ensure no existing asset already points at the resolved S3 key.

    Once the location index is ready for this deployment (``index_ready``) and the bucket name is
    known, the check reads the index (``assert_location_not_owned_by_index``). Until then, and for a
    location the index cannot answer for, it walks the colocated BucketIdGSI partitions as described
    below, because an index without the backfill would miss the assets created before it.

    Because multiple databases can share one bucket and prefix root, an asset's
    S3 location is only unambiguously owned when a single asset record maps to it.
    We query all assets in the colocated buckets (via the BucketIdGSI) and reject
    if any existing asset's location holds a key that the resolved location also
    holds (keys_conflict(), through common.assetLocations.locations_share_key), so
    a new asset cannot be bound onto a location another asset owns. That is more
    than one location equal to, inside or around the other: a single file
    `p/model.glb` and `p/model.glb.previewFile` share preview keys that neither
    location key names, and are refused too.

    A caller-supplied bucketExistingKey is an arbitrary key, so every record in
    the partition has to be compared: this walks the full BucketIdGSI partition.
    Use assert_derived_asset_key_not_owned for a key derived from the assetId.

    This is the only ownership authority on the bucketExistingKey branch. That
    branch requires the key to already exist in S3, so an S3 occupancy test
    cannot distinguish the caller's legitimate onboarding target from another
    asset's data, and the asset records are what separate them.

    Args:
        bucket_ids: The bucketIds mapping to the new asset's physical location
        resolved_s3_key: The full S3 key resolved from bucketExistingKey

    Raises:
        VAMSGeneralErrorResponse: if an existing asset already occupies the key
    """
    target = normalize_location_key(resolved_s3_key)
    if not target:
        return

    if bucket_name and index_ready(asset_storage_table_name):
        if assert_location_not_owned_by_index(bucket_name, target):
            return

    try:
        for bucket_id in bucket_ids:
            query_kwargs = {
                'IndexName': 'BucketIdGSI',
                'KeyConditionExpression': Key('bucketId').eq(bucket_id),
            }
            while True:
                response = asset_table.query(**query_kwargs)
                for item in response.get('Items', []):
                    existing_key = normalize_location_key(
                        item.get('assetLocation', {}).get('Key', '')
                    )
                    if not existing_key:
                        log_unusable_location_record(item, "bucketExistingKey ownership check")
                        continue
                    if not keys_conflict(existing_key, target):
                        continue
                    holder = f"{item.get('databaseId')}:{item.get('assetId')} at {existing_key}"
                    logger.warning(f"Location {resolved_s3_key} conflicts with existing asset {holder}")
                    raise AssetLocationInUseError(
                        "The specified bucketExistingKey is already in use by another asset", owner=holder)

                if 'LastEvaluatedKey' in response:
                    query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
                else:
                    break
    except VAMSGeneralErrorResponse:
        raise
    except Exception as e:
        logger.exception(f"Error validating bucketExistingKey ownership: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")


def assert_location_unique_in_database(database_id, bucket_name, resolved_s3_key, message=None):
    """Refuse a location whose auxiliary base overlaps that of an asset of the SAME database in ANOTHER bucket
    (`common.auxBaseCollisions`). Runs on both branches of the create: a `bucketExistingKey` (the in-bucket
    ownership refusal's text, extended) and the location the registration derives."""
    assert_no_cross_bucket_aux_overlap(
        asset_table, buckets_table, asset_storage_table_name, database_id, bucket_name, resolved_s3_key,
        message=message or AUX_OVERLAP_MESSAGE)


def assert_derived_asset_key_not_owned(bucket_ids, asset_id, resolved_s3_key, database_id=None):
    """Ensure no asset RECORD already owns the location derived from an assetId.

    This is the record-side half of the derived branch's two-layer check, and it
    covers exactly one thing the S3 side cannot: an asset record that still owns
    the key while its S3 data has been permanently expunged — every version hard
    deleted, or a lifecycle rule that removed the non-current versions and the
    delete markers — leaving an occupied record over an empty prefix. The S3
    check covers the converse, an occupied prefix whose owner is unreachable
    through this lookup (a key that does not derive from its asset's assetId, or
    an asset under a bucket record that is not colocated). Both are needed;
    neither subsumes the other.

    The record survives archiving unchanged apart from its databaseId (which gains
    a "#deleted" suffix), so it is found here whatever partition it now sits in.

    BucketIdGSI is partitioned on bucketId with assetId as its sort key, and the
    key on this path is derived from the assetId, so a full key-condition on both
    is an exact lookup rather than a walk of the bucket's partition. That
    narrowness is what limits this layer to same-assetId collisions.

    Args:
        bucket_ids: The bucketIds mapping to the new asset's physical location
        asset_id: The assetId the derived S3 key was built from
        resolved_s3_key: The derived S3 key (baseAssetsPrefix + assetId + '/')
        database_id: The requesting database, used only to decide how specific the
            rejection message may be

    Raises:
        VAMSGeneralErrorResponse: if an existing asset already occupies the key
    """
    target = normalize_location_key(resolved_s3_key)
    if not target or not asset_id:
        return

    try:
        for bucket_id in bucket_ids:
            response = asset_table.query(
                IndexName='BucketIdGSI',
                KeyConditionExpression=Key('bucketId').eq(bucket_id) & Key('assetId').eq(asset_id),
            )
            for item in response.get('Items', []):
                existing_key = normalize_location_key(
                    item.get('assetLocation', {}).get('Key', '')
                )
                if not existing_key:
                    log_unusable_location_record(item, "derived asset key ownership check")
                    continue
                if not keys_conflict(existing_key, target):
                    continue
                holder = f"{item.get('databaseId')}:{item.get('assetId')} at {existing_key}"
                logger.warning(f"Derived asset key {resolved_s3_key} conflicts with existing asset {holder}")
                raise AssetLocationInUseError(
                    derived_key_conflict_message(item.get('databaseId', ''), database_id), owner=holder)
    except VAMSGeneralErrorResponse:
        raise
    except Exception as e:
        logger.exception(f"Error validating asset identifier ownership: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")


def derived_key_conflict_message(owner_database_id, requesting_database_id):
    """The rejection text for a derived-key conflict, scaled to what the caller may see.

    When the conflicting record belongs to the caller's OWN database the caller can
    already list it (listAssets with includeArchived), so naming the situation and
    its remedy discloses nothing and turns an opaque refusal into an actionable one.
    When it belongs to another database the message stays generic and identical to
    the ordinary live-collision refusal, so it confirms nothing about another
    database's contents.
    """
    generic = "Asset identifier is not unique for the given S3 bucket location"
    if not requesting_database_id or not owner_database_id:
        return generic
    if owner_database_id.replace(ARCHIVED_DATABASE_SUFFIX, '') != requesting_database_id:
        return generic
    if owner_database_id.endswith(ARCHIVED_DATABASE_SUFFIX):
        return ("An archived asset in this database already occupies this asset identifier's "
                "S3 location. Unarchive that asset to restore it, or permanently delete it, "
                "before reusing the identifier.")
    return "An asset in this database already occupies this asset identifier's S3 location"


def create_prefix_folder(bucket, prefix, database_id, asset_id):
    """Create a prefix folder in S3 bucket.

    Raises rather than reporting failure through a return value: the folder
    marker is the only live object under a new asset's prefix, so an asset
    persisted without it holds a prefix that lists as empty.

    The marker carries the asset metadata the bucket-sync handler checks, so
    the handler does not stamp it by copying it onto itself.
    """
    try:
        # Create an empty object with the prefix to simulate a folder
        put_response = s3_client.put_object(
            Bucket=bucket,
            Key=prefix,
            Body='',
            # Grant the bucket owner full control so a folder marker written into a
            # cross-account asset bucket is owned/readable by that account.
            ACL='bucket-owner-full-control',
            Metadata=folder_marker_metadata(database_id, asset_id),
        )
        logger.info(f"Created prefix folder {prefix} in bucket {bucket}")
        # The marker's VersionId ('' on an unversioned bucket), so a failed create can remove exactly this marker
        return put_response.get('VersionId') or ''
    except Exception as e:
        logger.exception(f"Error creating prefix folder: {e}")
        raise VAMSGeneralErrorResponse("Error creating the asset S3 location")

def create_initial_version_record(database_id, asset_id, version_id, description, created_by=SYSTEM_USER_ID):
    """Create initial version record in the asset versions table

    Args:
        database_id: The database ID (needed for the V2 composite PK)
        asset_id: The asset ID
        version_id: The version ID
        description: Version description
        created_by: Username of the creator
    """
    try:
        versions_table = dynamodb.Table(asset_versions_table_name)
        version_id = f"{version_id}"
        now = utc_now().isoformat()

        version_record = {
            'databaseId:assetId': f"{database_id}:{asset_id}",
            'assetVersionId': version_id,
            'databaseId': database_id,
            'assetId': asset_id,
            'dateCreated': now,
            'comment': f'Initial asset creation - Version {version_id} (No Files, No Metadata)',
            'description': description,
            'createdBy': created_by,
            'isCurrentVersion': True
        }

        versions_table.put_item(Item=version_record)
        logger.info(f"Created initial version record {version_id} for asset {asset_id}")
        return version_id

    except Exception as e:
        logger.exception(f"Error creating initial version record: {e}")
        raise VAMSGeneralErrorResponse(f"Error creating initial version record.")

#######################
# API Implementation
#######################

def validate_tags_exist(tags, database_id):
    """Validate that all provided tags exist within the asset's DB + GLOBAL scope.

    Tag names are resolved from only the GLOBAL partition and the asset's own
    database partition, so an asset cannot reference another database's tags.
    """
    if not tags:
        return True

    # Gather valid tag names from the GLOBAL and asset-database partitions only
    existing_tags = set()
    for tag in _query_scoped_items(tag_table, database_id):
        existing_tags.add(tag["tagName"])

    # Check for invalid tags (present in neither GLOBAL nor the asset's database)
    invalid_tags = [tag for tag in tags if tag not in existing_tags]
    if invalid_tags:
        logger.error(f"Asset tags not found in database {database_id} or GLOBAL scope")
        raise ValueError("Invalid tags provided. Tags must exist in the system.")

    return True

def request_existing_files_import(bucket_details, bucket_name, location, database_id, asset_id, bucket_id):
    """Ask bucket sync to import the files already at a `bucketExistingKey` location: one message on
    the created-events queue of the asset's own registration, which bucket sync validates against the
    asset row before it lists anything (sqsBucketSync.continue_import). Best-effort: the asset exists
    either way, and a reindex reaches files an import missed."""
    queue_url = sync_created_queue_url(bucket_details or {})
    if not queue_url:
        logger.warning(f"Bucket registration {bucket_id} names no bucket-sync queue; the files already at "
                       f"{location} are not imported until a reindex")
        return False
    request = {"vamsImportRequest": {
        "bucket": bucket_name, "location": location, "start": True,
        "owner": {"databaseId": database_id, "assetId": asset_id, "bucketId": bucket_id}}}
    try:
        sqs_client.send_message(QueueUrl=queue_url, MessageBody=json.dumps(request))
        return True
    except Exception as e:
        logger.error(f"The import of the files already at {location} could not be requested: "
                     f"{type(e).__name__}; a reindex reaches them")
        return False


def _validated_capabilities(request_model, database_item, bucket_details, database_id, asset_id):
    """The sorted capability ids the new asset carries, after the checks of common.assetCapabilities.

    Tri-state: an omitted or null list takes the database's `defaultAssetCapabilities` that are still
    available, allowed and eligible for this asset (a default that fails a check is left off, never
    rejected, and no governing route is probed for it); `[]` is none; a named list is validated as if every
    id were added: each id must be available system-wide, allowed by the asset's database (`database_item`,
    the record already read; a record without the attribute allows none) and eligible for this asset's
    bucket and location. Raises CapabilityNotAvailableError; nothing has been written when it does."""
    requested = request_model.assetCapabilities
    if requested is not None and not requested:
        return []
    candidates = requested if requested is not None else (database_item or {}).get('defaultAssetCapabilities') or []
    if not candidates:
        return []
    expected_root = derive_location(bucket_details, database_id, asset_id)
    if request_model.bucketExistingKey:
        prospective_key = normalize_location_key(
            normalize_s3_path(normalize_base_prefix(bucket_details['baseAssetsPrefix']),
                              request_model.bucketExistingKey))
        if not prospective_key.endswith('/'):
            prospective_key += '/'
    else:
        prospective_key = expected_root
    # Both sides are folders in their stored form: no leading slash, one trailing slash.
    asset_root_is_derived = normalize_location(prospective_key) == normalize_location(expected_root)
    facts = None
    if has_location_check(candidates):
        index_is_ready = index_ready(asset_storage_table_name)
        location = normalize_location(prospective_key)
        co_owners = []
        if index_is_ready and location:
            co_owners = [entry.asset_id for entry in live_co_owners(
                asset_table, bucket_details['bucketName'], location, (database_id, asset_id))]
        facts = build_location_facts(
            location=location, is_stored=True, is_derived=asset_root_is_derived,
            index_ready=index_is_ready, co_owners=co_owners, has_location_attributes=True,
            pending_move=False)
    return resolve_create_capabilities(
        requested, database_item, bucket_details, asset_root_is_derived,
        expected_root=expected_root, location_facts=facts)


def create_asset(request_model: CreateAssetRequestModel, claims_and_roles, s3ExternalGenerated = False, *,
                 asset_id: Optional[str] = None, authorize_capabilities=None):
    """Create a new asset (metadata only). `asset_id` is the id the handler already chose for a request
    that names no `assetId` (the governing-route probe and the create use the same id); it is used instead
    of a generated id. `authorize_capabilities(ids)`, when given, runs once the capability list has been
    validated and before anything is written to S3 or DynamoDB; the API handler uses it for the Tier 1
    probe of each capability's governing route. Internal callers pass none."""
    # An asset id the caller chose is ASCII-only. An id derived from an existing
    # S3 prefix (s3ExternalGenerated) is whatever S3 already holds, so it keeps
    # the shared rule.
    if request_model.assetId and not s3ExternalGenerated:
        validate_ascii_asset_id(request_model.assetId)

    # A chosen asset id that names a reserved VAMS system folder would derive that folder as its location.
    # Refused before any read, so the answer does not depend on what the tables hold.
    if is_reserved_asset_id(request_model.assetId):
        logger.error(f"assetId {request_model.assetId} names a reserved VAMS system folder")
        raise VAMSGeneralErrorResponse(RESERVED_ASSET_ID_MESSAGE)

    # Generate asset ID if not provided
    assetId = request_model.assetId or asset_id or f"x{str(uuid.uuid4())}"
    databaseId = request_model.databaseId
    
    # Check if asset already exists (if assetId was provided). An archived asset of the same database
    # still holds its id: its comments, subscription, versions and metadata stay keyed by
    # (databaseId, assetId), so a new asset with that id would inherit them.
    if request_model.assetId:
        for partition_database_id in (databaseId, f"{databaseId}{ARCHIVED_DATABASE_SUFFIX}"):
            existing_asset = asset_table.get_item(
                Key={
                    'databaseId': partition_database_id,
                    'assetId': assetId
                }
            ).get('Item')

            if existing_asset:
                raise VAMSGeneralErrorResponse("Asset with specified ID already exists")
    
    # Verify database exists
    db_response = database_table.get_item(
        Key={
            'databaseId': databaseId
        }
    )
    if 'Item' not in db_response:
        raise VAMSGeneralErrorResponse("Database does not exist")
    
    # Validate tags exist in the system (only if we aren't generating from S3 external where we don't know tags)
    if not s3ExternalGenerated:
        validate_tags_exist(request_model.tags, databaseId)
        verify_all_required_tags_satisfied(request_model.tags, databaseId)
    
    # Create asset record
    now = utc_now().strftime('%B %d %Y - %H:%M:%S')

    #Get bucket and prefix details
    bucketDetails = get_default_bucket_details(databaseId)

    # Capabilities are validated before anything is written to S3: the folder marker below and the version
    # record are not undone by a refusal here, so a refused request leaves nothing behind.
    capabilities = _validated_capabilities(request_model, db_response['Item'], bucketDetails, databaseId, assetId)
    # The governing-route probe answers after the validation above, so a caller without the route gets the
    # same 400 for an unknown, retired, unavailable, not-allowed or ineligible id and a 403 only for an id
    # that would otherwise be accepted. Still before any write.
    if authorize_capabilities is not None and capabilities:
        authorize_capabilities(capabilities)
    
    # Determine S3 bucket and key
    s3_bucket_id = bucketDetails['bucketId']
    s3_bucket = bucketDetails['bucketName']
    s3_bucket_prefix = bucketDetails['baseAssetsPrefix']

    # Ownership checks run against every bucket record whose prefix root overlaps
    # this physical location, not just the database's own bucketId.
    colocated_bucket_ids = resolve_colocated_bucket_ids(s3_bucket_id, s3_bucket, s3_bucket_prefix)

    # The location checks below are a read followed by a write, so two concurrent
    # creates in different databases can both pass and both persist onto one
    # prefix. save_asset_details' ConditionExpression guards only the caller's own
    # (databaseId, assetId) and cannot see the other database's record. Closing
    # this needs a per-location claim record written with a conditional put, which
    # is a data-model change and is tracked separately.

    # Set only when this call writes the folder marker of a new asset (see the failure cleanup below)
    marker_written = False
    marker_version = None

    if request_model.bucketExistingKey:
        # Use the provided existing key (must still be at the base path for the database id -> bucket id provided)
        s3_key = normalize_s3_path(s3_bucket_prefix, request_model.bucketExistingKey)
        logger.info(f"Validating existing S3 key: {s3_key} in bucket: {s3_bucket}")

        # Ensure the resolved key actually falls under THIS database's base prefix.
        # normalize_s3_path returns the file path as-is when it already starts with the
        # base key; guard against a supplied key that resolves outside the base prefix.
        normalized_base_prefix = normalize_location_key(s3_bucket_prefix)
        if not normalize_location_key(s3_key).startswith(normalized_base_prefix):
            error_msg = "The specified bucketExistingKey is not within the asset's database default S3 bucket location"
            logger.error(f"{error_msg}: resolved {s3_key} not under base prefix {normalized_base_prefix}")
            raise VAMSGeneralErrorResponse(error_msg)

        # An asset may occupy a location UNDER the bucket record's prefix root, never the root itself.
        #
        # A root-owning asset becomes a silent ancestor of every asset later derived from an assetId,
        # and neither ownership layer below sees that relationship: the record layer compares assetIds,
        # which differ, and the S3 layer lists under the DERIVED child prefix, where the ancestor's own
        # objects do not appear. The ancestor's owner then reads the newer asset's files through its own
        # listFiles. The check above admits this case because `startswith` is satisfied by equality.
        #
        # Rejecting it here removes the only route that creates such an asset, since a key derived from
        # an assetId always adds a segment and can never BE the root.
        resolved_as_prefix = normalize_location_key(s3_key)
        if resolved_as_prefix and not resolved_as_prefix.endswith('/'):
            resolved_as_prefix += '/'
        if resolved_as_prefix == normalize_base_prefix(s3_bucket_prefix):
            error_msg = ("The specified bucketExistingKey is the S3 bucket location root for this "
                         "database. An asset must be located in a folder beneath it.")
            logger.error(
                f"{error_msg}: resolved {s3_key} equals base prefix root "
                f"{normalize_base_prefix(s3_bucket_prefix)!r}")
            raise VAMSGeneralErrorResponse(error_msg)

        # On a `{databaseId}/{assetId}` registration the key names a folder inside the caller's database folder,
        # `{prefix}{databaseId}/`, never that folder itself, as the registration root is refused above (#1979).
        # Checked here, before the S3 reads and the ownership checks below, with one message. Bucket sync's own
        # create (s3ExternalGenerated) places an asset of the fallback database at a folder that names a database
        # that does not exist, and is not checked here.
        if (names_database(bucketDetails) and not s3ExternalGenerated
                and not existing_key_in_database_folder(s3_key, s3_bucket_prefix, databaseId)):
            logger.error(f"bucketExistingKey {s3_key} is not inside the folder of database {databaseId}")
            raise VAMSGeneralErrorResponse(DATABASE_FOLDER_EXISTING_KEY_MESSAGE)

        # A key inside a VAMS system folder holds system data, never an asset's files. Refused before any
        # S3 read, with a message that names no other record.
        if is_reserved_existing_key(s3_key, s3_bucket_prefix):
            logger.error(f"bucketExistingKey {s3_key} is inside a reserved VAMS system folder")
            raise VAMSGeneralErrorResponse(RESERVED_EXISTING_KEY_MESSAGE)

        # An asset is created on a folder. A key without a trailing `/` that names an object is a
        # file and is refused, even when objects also sit under `{key}/`. A folder written by
        # `aws s3 sync` or another tool has no folder-marker object, so a missed HeadObject falls
        # back to whether anything is stored under `{key}/`; then the location is that folder.
        key_names_object = check_s3_key_exists(s3_bucket, s3_key)
        if key_names_object and not normalize_location_key(s3_key).endswith('/'):
            logger.warning(f"bucketExistingKey {s3_key} names an object, not a folder")
            raise VAMSGeneralErrorResponse(FILE_EXISTING_KEY_MESSAGE)
        if not key_names_object:
            folder_key = normalize_location_key(s3_key).rstrip('/') + '/'
            if not check_s3_folder_has_objects(s3_bucket, folder_key):
                error_msg = "The specified bucketExistingKey does not exist in the asset's database default S3 bucket"
                logger.error(error_msg)
                raise VAMSGeneralErrorResponse(error_msg)
            logger.info(f"bucketExistingKey {s3_key} names a folder without a marker object; using {folder_key}")
            s3_key = folder_key

        # Reject if another asset (in any database sharing this bucket) already owns
        # this S3 location, so an asset cannot be bound onto another asset's data.
        assert_existing_key_not_owned(colocated_bucket_ids, s3_key, s3_bucket)
        assert_location_unique_in_database(databaseId, s3_bucket, s3_key, AUX_OVERLAP_EXISTING_KEY_MESSAGE)

        logger.info(f"Using existing S3 key: {s3_key} in bucket: {s3_bucket}")
    else:
        # Create a new prefix folder
        s3_key = derive_location(bucketDetails, databaseId, assetId)
        logger.info(f"Validating new prefix uniqueness: {s3_key} in bucket: {s3_bucket}")

        # Two layers guard this location, each covering the other's blind spot. The
        # get_item existence check above sees neither, being scoped to the caller's
        # own live database partition.
        #
        # Layer 1, the asset records: catches a record that owns the key while its
        # S3 data has been permanently expunged, so nothing remains under the
        # prefix to find. Limited to this assetId, being an exact index lookup.
        assert_derived_asset_key_not_owned(colocated_bucket_ids, assetId, s3_key, databaseId)
        # Layer 3, the database's other buckets: the derived folder must not overlap the auxiliary base of an
        # asset of this database in another bucket (a database moved to another registration).
        assert_location_unique_in_database(databaseId, s3_bucket, s3_key)

        # Layer 2, S3 itself: catches occupancy of the prefix whoever owns it —
        # including an asset whose key does not derive from its assetId (a
        # bucketExistingKey onboarding) and an asset under a bucket record this
        # deployment's registry does not colocate. Version-aware, so an archived
        # asset's retained versions and delete markers still register.
        if check_s3_prefix_exists(s3_bucket, s3_key):
            # For S3-external generation (bucket sync ingestion), the prefix
            # existing is the trigger for creation: files were placed directly
            # in S3 and the asset record is being bound onto them. Only reject
            # if another asset record already owns the location.
            if not s3ExternalGenerated:
                error_msg = "Asset identifier is not unique for the given S3 bucket location"
                logger.error(error_msg)
                raise VAMSGeneralErrorResponse(error_msg)
            assert_existing_key_not_owned(colocated_bucket_ids, s3_key, s3_bucket)
            logger.info(f"Binding S3-external asset to existing prefix: {s3_key} in bucket: {s3_bucket}")
        else:
            logger.info(f"Creating new prefix folder: {s3_key} in bucket: {s3_bucket}")
            marker_version = create_prefix_folder(s3_bucket, s3_key, databaseId, assetId)
            marker_written = True
    
    # Get username for version creation
    username = claims_and_roles.get("tokens", [SYSTEM_USER_ID])[0]

    # From here to the save, a failure leaves the folder marker written above (and the version record) behind,
    # and the version-aware occupancy check then refuses the same asset ID for good (#1385). The marker and the
    # version record this call made are removed again (best effort) before the error goes on.
    initial_version_id = None
    try:
        # Create initial version record in versions table
        initial_version_id = create_initial_version_record(
            databaseId,
            assetId,
            '0',
            request_model.description,
            username
        )
        asset = _new_asset_record(request_model, databaseId, assetId, initial_version_id, s3_bucket_id,
                                  s3_bucket, s3_key, capabilities)
        # Save asset to DynamoDB
        save_asset_details(asset)
    except Exception as create_error:
        if marker_written:
            _undo_failed_create(s3_bucket, s3_key, marker_version, databaseId, assetId, initial_version_id,
                                lost_to_existing_asset=(str(create_error) == ASSET_ALREADY_EXISTS_ERROR))
        raise

    # The files already at an existing key raise no S3 event: bucket sync imports them (and sets the
    # asset type from them) on request.
    if request_model.bucketExistingKey and not s3ExternalGenerated:
        request_existing_files_import(bucketDetails, s3_bucket, s3_key, databaseId, assetId, s3_bucket_id)

    # Update asset count (best-effort: the asset record has already been saved)
    try:
        update_asset_count(db_database, asset_storage_table_name, {}, databaseId)
    except Exception as e:
        logger.warning(f"Asset count update failed after creating {assetId}: {e}")

    # Record creation in asset history (best-effort)
    write_asset_history_record(
        databaseId,
        assetId,
        CHANGE_SOURCE_CREATE_DIRECT if s3ExternalGenerated else CHANGE_SOURCE_CREATE,
        username,
        build_asset_snapshot(asset)
    )

    # Return response
    return CreateAssetResponseModel(
        assetId=assetId,
        message="Asset created successfully",
        assetCapabilities=capabilities
    )

#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for asset creation API"""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    
    try:
        # Tier 1: route authorization, before the request body is read.
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True
        if not method_allowed_on_api:
            return authorization_error()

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
        
        # Validate required fields in the request body
        required_fields = ['databaseId', 'assetName', 'description', 'isDistributable']
        for field in required_fields:
            if field not in body:
                return validation_error(body={'message': f"Missing required field: {field}"}, event=event)
        
        # Parse request model
        request_model = parse(body, model=CreateAssetRequestModel)
        
        # Tier 2: object-level authorization on the asset being created
        asset = {
            "object__type": "asset",
            "databaseId": request_model.databaseId,
            "assetName": request_model.assetName,
            "tags": request_model.tags
        }
        if not casbin_enforcer.enforce(asset, "PUT"):
            return authorization_error()

        # Tier 1 probe of each named capability's governing route, so adding one needs the route it names as
        # well as asset create. The asset id is fixed first so the probe and the create use the same one. An
        # ingest forwards the end user's authorizer (no lambdaCrossCall), so the user's own roles are probed.
        # The probe runs inside create_asset after the capability validation (400s first, then a 403 for an
        # id that would otherwise be accepted) and before any write.
        chosen_asset_id = None
        authorize_capabilities = None
        if request_model.assetCapabilities:
            chosen_asset_id = request_model.assetId or f"x{str(uuid.uuid4())}"

            def authorize_capabilities(capability_ids):
                if denied_governing_route(casbin_enforcer, capability_ids, request_model.databaseId,
                                          chosen_asset_id, event) is not None:
                    raise VAMSAuthorizationDeniedResponse()

        # Process request
        response = create_asset(request_model, claims_and_roles, asset_id=chosen_asset_id,
                                authorize_capabilities=authorize_capabilities)
        changes = request_model.dict(exclude_none=True)
        changes['assetCapabilities'] = response.assetCapabilities
        log_action(event, "assetCreate", database_id=request_model.databaseId, asset_id=response.assetId,
                   changes=changes)
        return success(body=response.dict())
            
    except VAMSAuthorizationDeniedResponse:
        return authorization_error()
    except CapabilityNotAvailableError as e:
        # Before the ValueError branch, which would drop the `code`. The message names a registry id at most.
        return validation_error(body=capability_error_body(e), event=event)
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
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
