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
    AUXILIARY_PREPARED_DOWNLOADS_PREFIX,
    PIPELINES_PREFIX,
    PREVIEW_FILE_PATTERN,
    PREVIEW_PREFIX,
    TEMPORARY_UPLOAD_PREFIX,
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


# The prefixes VAMS's own writers use at the bucket root (below the bucket's base prefix). A final key that
# would land under one of them is refused: those keys are system data, never asset files.
SYSTEM_ROOT_PREFIXES = (TEMPORARY_UPLOAD_PREFIX, PREVIEW_PREFIX, PIPELINES_PREFIX, AUXILIARY_PREPARED_DOWNLOADS_PREFIX)

# The notice code of a file stored in a folder whose name the indexers, bucket sync and workflow triggers
# skip. The file is accepted; the notice tells the person it will not be indexed or auto-processed.
NOTICE_RESERVED_FOLDER = "reservedFolderNotIndexed"


def reserved_folder_notice(relative_key: str) -> Optional[dict]:
    """The notice of a file whose path below the asset holds a reserved folder name, or None. It names the
    folder (what the user chose to upload), never the key or the file name."""
    segment = reserved_segment((relative_key or "").rsplit("/", 1)[0])
    return {"code": NOTICE_RESERVED_FOLDER, "segment": segment} if segment else None


def lands_in_system_prefix(final_key: str, base_prefix: str = "") -> bool:
    """Whether a final key sits under a system writer's prefix at the bucket root."""
    key = (final_key or "").lstrip("/")
    prefix = (base_prefix or "").strip("/")
    if prefix and key.startswith(prefix + "/"):
        key = key[len(prefix) + 1:]
    return key.startswith(SYSTEM_ROOT_PREFIXES)


def check_file(relative_key: str, content_type: str, database: Optional[dict], asset_base_key: str, nested: Any,
               max_key_bytes: int, log_label: Optional[str] = None,
               base_prefix: str = "") -> Tuple[Optional[str], Optional[str]]:
    """The reason code a file is refused for, or ``(None, final key)``.

    ``nested`` is the asset's nested-location view (``holder`` and ``is_shared_key``). Reason codes:
    blockedFileType, previewExtension, extensionNotAllowed, reservedPath, invalidPath, sharedLocation,
    nestedAssetPath, keyTooLong. ``log_label`` names the file in a refusal log line instead of its key
    (the session callers pass the client file id or a fixed phrase, so no key or file name is logged).

    A reserved folder name (``pipeline``, ``preview``, ``workspace`` ...) below the asset is allowed, as the
    one-shot upload allows it; the caller attaches ``reserved_folder_notice``. ``reservedPath`` now means the
    final key would land under a system writer's prefix at the bucket root (``SYSTEM_ROOT_PREFIXES``).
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
    final_key = object_key_for_request(asset_base_key, key)
    if final_key is None:
        return "invalidPath", None
    if lands_in_system_prefix(final_key, base_prefix):
        return "reservedPath", None
    if nested.holder(final_key) is not None:
        return ("sharedLocation" if nested.is_shared_key(final_key) else "nestedAssetPath"), None
    if exceeds_s3_object_key_limit(final_key, max_key_bytes):
        return "keyTooLong", None
    return None, final_key
