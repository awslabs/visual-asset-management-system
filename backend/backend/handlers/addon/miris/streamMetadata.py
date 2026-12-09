# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Loads the asset and reads the Miris stream recorded on one of its files, shared by the Miris
API handlers.

The stream is described by the `miris_*` keys in the asset file metadata table, keyed by exactly
one databaseId, assetId and asset-relative filePath. A request never supplies the Miris asset UUID
itself, so a caller can only reach a stream that the file references.
"""
from typing import Optional, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common.assetLocations import object_key_for_request
from common.bucketRegistrations import require_connected
from common.downloadEligibility import is_file_archived
from common.dynamodb import asset_authorization_object
from common.validators import exceeds_s3_object_key_limit, validate
from models.common import authorization_error, general_error
from models.addon.miris import (
    MIRIS_ASSET_UUID_KEY,
    MIRIS_STREAM_METADATA_KEYS,
    STATE_INVALID_UUID,
    STATE_NOT_STREAMED,
    asset_relative_file_path,
)


def load_readable_asset(asset_table, casbin_enforcer, database_id: str, asset_id: str,
                        event) -> Tuple[Optional[dict], Optional[dict]]:
    """Tier 2: load the asset and check that the caller may read it (GET).

    Access is decided before existence is answered, as the core download and stream routes decide
    it (`asset_authorization_object`): the request's ids stand in for a missing record, so a caller
    who may not read gets the same 403 whether or not the asset exists.

    Returns `(asset, None)` when the read is allowed, or `(None, response)` with a 403 for a denied
    read, or a 400 for an asset that does not exist when the caller may read it.
    """
    asset = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id}).get("Item")
    if not casbin_enforcer.enforce(asset_authorization_object(asset, database_id, asset_id), "GET"):
        return None, authorization_error()
    if not asset:
        return None, general_error(body={"message": "Asset not found"}, event=event)
    return asset, None


def file_path_for_asset(asset: dict, asset_id: str, request_file_path: str) -> str:
    """Normalize a validated `filePath` against the loaded asset's own root key."""
    asset_location = asset.get("assetLocation")
    asset_root_key = asset_location.get("Key") if isinstance(asset_location, dict) else None
    return asset_relative_file_path(request_file_path, asset_id, asset_root_key)


def read_stream_metadata(metadata_table, database_id: str, asset_id: str, file_path: str) -> dict:
    """Read the Miris stream keys stored on one file, as {metadataKey: string value}.

    Each key is a single-item read on (metadataKey, databaseId:assetId:filePath), so only
    rows belonging to this exact file can be returned. Absent keys are omitted.
    """
    sort_key = f"{database_id}:{asset_id}:{file_path}"
    values = {}
    for metadata_key in MIRIS_STREAM_METADATA_KEYS:
        item = metadata_table.get_item(
            Key={"metadataKey": metadata_key, "databaseId:assetId:filePath": sort_key}
        ).get("Item")
        if not item or item.get("metadataValue") is None:
            continue
        value = item["metadataValue"]
        values[metadata_key] = value if isinstance(value, str) else str(value)
    return values


def asset_bucket_name(buckets_table, asset: dict) -> Optional[str]:
    """The name of the asset's bucket from the buckets table, or None when the asset records no
    bucket or the bucket is not registered. Every row of one bucket id names the same bucket, so the
    first row answers. A registration that is not connected raises `BucketNotConnectedError` (409),
    as the core stream route answers it (`require_connected`). Call it after authorization."""
    bucket_id = asset.get("bucketId")
    if not bucket_id:
        return None
    response = buckets_table.query(KeyConditionExpression=Key("bucketId").eq(bucket_id), Limit=1)
    items = response.get("Items") or []
    row = require_connected(items[0] if items else None)
    return (row.get("bucketName") if row else None) or None


def current_live_file(s3_client, bucket_name: str, asset: dict, file_path: str) -> Optional[Tuple[str, dict]]:
    """(S3 key, HeadObject response) of the file's current object when it exists and is not
    archived, else None: the core stream route's latest-version existence check, one HeadObject of the
    latest version of the file's key. The key and the head are returned so a caller can apply the core
    stream route's blocklist to the same object without another S3 call. The core route's nested-asset
    holder check is not repeated: the binding tags and the per-asset metadata key already keep a
    nested asset's file from minting a key.

    None when the path names no key of the asset, the key is over the S3 key limit, the current
    version is a delete marker or absent (404), or the object is archived (`vams-status` archived or
    deleted, or a GLACIER / DEEP_ARCHIVE storage class). Any other S3 error raises, so a failed check
    is never read as a live file.
    """
    location = asset.get("assetLocation")
    location_key = location.get("Key") if isinstance(location, dict) else None
    key = object_key_for_request(location_key, file_path)
    if not key or key.endswith("/") or exceeds_s3_object_key_limit(key):
        return None
    try:
        head = s3_client.head_object(Bucket=bucket_name, Key=key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return None
        raise
    if head.get("DeleteMarker", False) or is_file_archived(head):
        return None
    return key, head


# A version that does not exist (404, NoSuchKey, NoSuchVersion) or is a delete marker (405).
_ABSENT_VERSION_CODES = ("404", "NoSuchKey", "NoSuchVersion", "NotFound", "405", "MethodNotAllowed")


def file_version_head(s3_client, bucket_name: str, key: str, version_id: str) -> Optional[dict]:
    """The HeadObject response of one version of the file's key, or None when that version does not
    exist or is a delete marker (404 / 405). `null` names the version a bucket keeps for an object
    written while it was unversioned. Any other S3 error raises, so a failed check is never read as
    a version that passes."""
    try:
        return s3_client.head_object(Bucket=bucket_name, Key=key, VersionId=version_id)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in _ABSENT_VERSION_CODES:
            return None
        raise


def stream_uuid(stream_metadata: dict) -> str:
    """The stored `miris_asset_uuid`, trimmed, or "" when it is absent."""
    return (stream_metadata.get(MIRIS_ASSET_UUID_KEY) or "").strip()


def unusable_uuid_state(miris_asset_uuid: str) -> Optional[str]:
    """`notStreamed` for an empty UUID, `invalidUuid` for a value that is not a UUID, else None."""
    if not miris_asset_uuid:
        return STATE_NOT_STREAMED
    (valid, _message) = validate(
        {"mirisAssetUuid": {"value": miris_asset_uuid, "validator": "UUID"}}
    )
    return None if valid else STATE_INVALID_UUID
