# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The checks a file of a resumable upload session passes (#1528).

One function holds them, so the registration of a file (``uploadSessionService``) and its move into the
asset (``uploadSessionFinaliser``) cannot drift apart: a file can sit staged for days in hold mode, and
the move repeats every check against the asset and database as they are then. Nothing here reads a
table or S3; the caller passes what it already loaded.
"""

from typing import Any, Optional, Tuple

from common.assetLocations import object_key_for_request
from common.assetUploads import validate_file_extension_against_database
from common.s3 import validateUnallowedFileExtensionAndContentType
from common.s3PathPatterns import (
    PREVIEW_FILE_PATTERN,
    RESERVED_S3_PREFIX_FOLDERS,
    preview_file_has_allowed_extension,
)
from common.validators import exceeds_s3_object_key_limit


def reserved_segment(relative_key: str) -> Optional[str]:
    """The first path segment of a file path that names a reserved system-data folder, or None. A folder name
    is part of what the user chose to upload, so a refusal may name it; the key and the file name stay out."""
    for segment in (relative_key or "").split("/"):
        if segment in RESERVED_S3_PREFIX_FOLDERS:
            return segment
    return None


def check_file(relative_key: str, content_type: str, database: Optional[dict], asset_base_key: str, nested: Any,
               max_key_bytes: int, log_label: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """The reason code a file is refused for, or ``(None, final key)``.

    ``nested`` is the asset's nested-location view (``holder`` and ``is_shared_key``). Reason codes:
    blockedFileType, previewExtension, extensionNotAllowed, reservedPath, invalidPath, sharedLocation,
    nestedAssetPath, keyTooLong. ``log_label`` names the file in a refusal log line instead of its key
    (the session callers pass the client file id or a fixed phrase, so no key or file name is logged).
    """
    key = relative_key
    label = log_label or "an upload session file"
    if not validateUnallowedFileExtensionAndContentType(key, content_type or "", label):
        return "blockedFileType", None
    is_preview = PREVIEW_FILE_PATTERN in key
    if is_preview and not preview_file_has_allowed_extension(key):
        return "previewExtension", None
    allowed = (database or {}).get("restrictFileUploadsToExtensions", "")
    if allowed and allowed.strip() and not is_preview:
        valid, _message = validate_file_extension_against_database(key, allowed)
        if not valid:
            return "extensionNotAllowed", None
    if any(segment in RESERVED_S3_PREFIX_FOLDERS for segment in key.split("/")):
        return "reservedPath", None
    final_key = object_key_for_request(asset_base_key, key)
    if final_key is None:
        return "invalidPath", None
    if any(segment in RESERVED_S3_PREFIX_FOLDERS for segment in final_key[len(asset_base_key or ""):].split("/")):
        return "reservedPath", None
    if nested.holder(final_key) is not None:
        return ("sharedLocation" if nested.is_shared_key(final_key) else "nestedAssetPath"), None
    if exceeds_s3_object_key_limit(final_key, max_key_bytes):
        return "keyTooLong", None
    return None, final_key
