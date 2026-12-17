# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Canonical definitions of the special S3 object user-metadata keys VAMS writes
onto asset files.

VAMS stores a small set of system-owned fields in the user-metadata of every
asset object in S3 (the ``Metadata`` dict on the object). These fields are how
downstream consumers -- the indexers (OpenSearch/Garnet), workflow auto-trigger,
the Physna sync add-on, archive/download gating -- recover the asset/database
context for a raw S3 object and learn VAMS-managed status about it.

Naming conventions in play
---------------------------
Two distinct conventions exist for historical reasons and are preserved here for
backwards compatibility with already-stored objects:

  * **Bare lowercase** (``assetid``, ``databaseid``, ``uploadid``) -- the asset
    context keys written at upload time. S3 lowercases user-metadata keys on
    storage, so these are read back lowercase regardless of how they were sent.
  * **``vams-`` hyphen prefix** (``vams-primarytype``, ``vams-status``) -- the
    VAMS-semantic fields. The :data:`VAMS_METADATA_KEY_PREFIX` is the marker the
    indexers use to recognize VAMS-owned keys.

Note: this is a *separate* namespace from the asset-metadata fields sourced from
DynamoDB (which use the uppercase ``VAMS_`` / ``_`` prefix convention enforced in
``models/indexing.py``) and from the Physna ISV API tracking keys
(``__VAMS__*`` in ``handlers/addon/physna/physnaCommon.py``). Those are not S3
object metadata and are intentionally not defined here.
"""

import base64
import binascii
import re
from typing import FrozenSet

from botocore.exceptions import ClientError, ParamValidationError

# ---------------------------------------------------------------------------
# Values Amazon S3 user metadata cannot carry as they are.
#
# User metadata sent through the REST API must be US-ASCII, and botocore refuses a
# request whose Metadata holds any other character before sending it
# (botocore.handlers.validate_ascii_metadata, in every partition). An asset ID, a user
# ID, a file path or a primary type can hold other characters, so a value that is not
# ASCII is sent as one RFC 2047 encoded word: ``=?UTF-8?B?<base64 of the UTF-8>?=``.
# Amazon S3 decodes it, stores the text, and returns it in its own RFC 2047 form: one
# ``Q`` word for a short value (``=?UTF-8?Q?=E8=B5=84...?=``) and several
# space-separated ``B`` words for a long one, so a reader decodes any run of encoded
# words. An ASCII value is stored as it is, so an object written before this reads back
# unchanged. Encoding a value that is already encoded, in either form, sends its text
# as one ``B`` word, so metadata carried from a source object is sent and measured the
# same way as a value set by the writer. Every writer passes its metadata through
# encode_metadata (replace_metadata_copy_args and folder_marker_metadata do it for
# theirs), and every reader of a value that can be encoded reads it through
# decode_metadata or decode_metadata_value.
# shortcut: an ASCII value written exactly as an encoded word of non-ASCII text (a file
#   path could be; SetPrimaryFileRequestModel refuses a primary type in that form) reads
#   back decoded; escape such a value on write if one appears.
# ---------------------------------------------------------------------------
_ENCODED_WORD = re.compile(r"=\?([A-Za-z0-9_.:-]+)\?(?:([Bb])\?([A-Za-z0-9+/]*={0,2})|([Qq])\?([!->@-~]*))\?=")
_ENCODED_WORDS = re.compile(rf"{_ENCODED_WORD.pattern}(?:[ \t]+{_ENCODED_WORD.pattern})*")
_Q_STRAY_EQUALS = re.compile(r"=(?![0-9A-Fa-f]{2})")


def _encoded_word_bytes(word) -> bytes:
    """The bytes one encoded word carries; raises ValueError (binascii.Error) when they are malformed."""
    if word.group(2):
        return base64.b64decode(word.group(3), validate=True)
    if _Q_STRAY_EQUALS.search(word.group(5)):
        raise ValueError("malformed Q escape")
    return binascii.a2b_qp(word.group(5).encode("ascii"), header=True)


def decode_metadata_value(value):
    """Return the text an S3 user metadata value carries. A value that is one encoded word,
    or several separated by spaces (``B`` or ``Q``, the forms Amazon S3 returns), is decoded
    when every word is well formed, its bytes are valid in their charset and the text is not
    ASCII; any other value is returned as it is. Adjacent words in one charset are joined
    before decoding, so a character split across two words reads back whole."""
    if not isinstance(value, str) or not _ENCODED_WORDS.fullmatch(value):
        return value
    try:
        runs = []
        for word in _ENCODED_WORD.finditer(value):
            charset, data = word.group(1).lower(), _encoded_word_bytes(word)
            if runs and runs[-1][0] == charset:
                runs[-1][1] += data
            else:
                runs.append([charset, data])
        text = "".join(data.decode(charset) for charset, data in runs)
    except (ValueError, UnicodeDecodeError, LookupError):
        return value
    return value if text.isascii() else text


def encode_metadata_value(value):
    """Return ``value`` in the form S3 user metadata can carry: unchanged when it is ASCII
    and not encoded (or not a string), otherwise one RFC 2047 encoded word of its UTF-8
    bytes. A value already encoded is decoded first, so its text is sent the same way."""
    if not isinstance(value, str):
        return value
    text = decode_metadata_value(value)
    if text.isascii():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def encode_metadata(metadata) -> dict:
    """Return a copy of ``metadata`` with every value in the form S3 user metadata can carry."""
    return {key: encode_metadata_value(value) for key, value in (metadata or {}).items()}


def decode_metadata(metadata) -> dict:
    """Return a copy of an object's S3 user metadata with every encoded value decoded."""
    return {key: decode_metadata_value(value) for key, value in (metadata or {}).items()}


# The message a request gets when Amazon S3 cannot store the object metadata it needs.
# It names no value from the request.
METADATA_REFUSED_MESSAGE = ("The file could not be stored: its asset ID, file path or user name is too long "
                            "for the object metadata Amazon S3 allows")


def is_metadata_refusal(error) -> bool:
    """Whether ``error`` is a refusal of an object's user metadata: over the 2 KB limit
    (checked here or by Amazon S3), or a value botocore does not send."""
    if isinstance(error, UserMetadataTooLargeError):
        return True
    if isinstance(error, ParamValidationError):
        return "metadata" in str(error).lower()
    if isinstance(error, ClientError):
        return (error.response or {}).get("Error", {}).get("Code") == "MetadataTooLarge"
    return False

# ---------------------------------------------------------------------------
# Values Amazon S3 user metadata cannot carry as they are.
#
# User metadata sent through the REST API must be US-ASCII, and botocore refuses a
# request whose Metadata holds any other character before sending it
# (botocore.handlers.validate_ascii_metadata, in every partition). An asset ID, a user
# ID, a file path or a primary type can hold other characters, so a value that is not
# ASCII is sent as one RFC 2047 encoded word: ``=?UTF-8?B?<base64 of the UTF-8>?=``.
# Amazon S3 decodes it, stores the text, and returns it in its own RFC 2047 form: one
# ``Q`` word for a short value (``=?UTF-8?Q?=E8=B5=84...?=``) and several
# space-separated ``B`` words for a long one, so a reader decodes any run of encoded
# words. An ASCII value is stored as it is, so an object written before this reads back
# unchanged. Encoding a value that is already encoded, in either form, sends its text
# as one ``B`` word, so metadata carried from a source object is sent and measured the
# same way as a value set by the writer. Every writer passes its metadata through
# encode_metadata (replace_metadata_copy_args and folder_marker_metadata do it for
# theirs), and every reader of a value that can be encoded reads it through
# decode_metadata or decode_metadata_value.
# shortcut: an ASCII value written exactly as an encoded word of non-ASCII text (only
#   a file path could be) reads back decoded; escape such a value on write if one appears.
# ---------------------------------------------------------------------------
_ENCODED_WORD = re.compile(r"=\?([A-Za-z0-9_.:-]+)\?(?:([Bb])\?([A-Za-z0-9+/]*={0,2})|([Qq])\?([!->@-~]*))\?=")
_ENCODED_WORDS = re.compile(rf"{_ENCODED_WORD.pattern}(?:[ \t]+{_ENCODED_WORD.pattern})*")
_Q_STRAY_EQUALS = re.compile(r"=(?![0-9A-Fa-f]{2})")


def _encoded_word_bytes(word) -> bytes:
    """The bytes one encoded word carries; raises ValueError (binascii.Error) when they are malformed."""
    if word.group(2):
        return base64.b64decode(word.group(3), validate=True)
    if _Q_STRAY_EQUALS.search(word.group(5)):
        raise ValueError("malformed Q escape")
    return binascii.a2b_qp(word.group(5).encode("ascii"), header=True)


def decode_metadata_value(value):
    """Return the text an S3 user metadata value carries. A value that is one encoded word,
    or several separated by spaces (``B`` or ``Q``, the forms Amazon S3 returns), is decoded
    when every word is well formed, its bytes are valid in their charset and the text is not
    ASCII; any other value is returned as it is. Adjacent words in one charset are joined
    before decoding, so a character split across two words reads back whole."""
    if not isinstance(value, str) or not _ENCODED_WORDS.fullmatch(value):
        return value
    try:
        runs = []
        for word in _ENCODED_WORD.finditer(value):
            charset, data = word.group(1).lower(), _encoded_word_bytes(word)
            if runs and runs[-1][0] == charset:
                runs[-1][1] += data
            else:
                runs.append([charset, data])
        text = "".join(data.decode(charset) for charset, data in runs)
    except (ValueError, UnicodeDecodeError, LookupError):
        return value
    return value if text.isascii() else text


def encode_metadata_value(value):
    """Return ``value`` in the form S3 user metadata can carry: unchanged when it is ASCII
    and not encoded (or not a string), otherwise one RFC 2047 encoded word of its UTF-8
    bytes. A value already encoded is decoded first, so its text is sent the same way."""
    if not isinstance(value, str):
        return value
    text = decode_metadata_value(value)
    if text.isascii():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def encode_metadata(metadata) -> dict:
    """Return a copy of ``metadata`` with every value in the form S3 user metadata can carry."""
    return {key: encode_metadata_value(value) for key, value in (metadata or {}).items()}


def decode_metadata(metadata) -> dict:
    """Return a copy of an object's S3 user metadata with every encoded value decoded."""
    return {key: decode_metadata_value(value) for key, value in (metadata or {}).items()}

# ---------------------------------------------------------------------------
# Asset-context keys (bare lowercase).
#
# Written onto every uploaded asset object so downstream consumers can recover
# the owning asset/database (and the originating upload) from a raw S3 object.
# ---------------------------------------------------------------------------
ASSET_ID_METADATA_KEY = "assetid"
DATABASE_ID_METADATA_KEY = "databaseid"
UPLOAD_ID_METADATA_KEY = "uploadid"

# ---------------------------------------------------------------------------
# VAMS-semantic keys (``vams-`` hyphen prefix).
#
# VAMS_PRIMARY_TYPE: the user-assigned "primary type" of a file. Unlike the
#   other VAMS keys it IS surfaced to search indexing (see
#   SEARCHABLE_VAMS_METADATA_KEYS below).
# VAMS_STATUS: lifecycle status of the object ("archived" / "deleted"). Read to
#   gate downloads and indexing; the values are defined in VAMS_STATUS_* below.
# ---------------------------------------------------------------------------
VAMS_METADATA_KEY_PREFIX = "vams-"

VAMS_PRIMARY_TYPE_METADATA_KEY = "vams-primarytype"
VAMS_STATUS_METADATA_KEY = "vams-status"

# Recognized values for VAMS_STATUS_METADATA_KEY.
VAMS_STATUS_ARCHIVED = "archived"
VAMS_STATUS_DELETED = "deleted"

# VAMS_COPY_UPLOAD_TOKEN: the per-write token a VAMS writer stamps on the object it creates, so it can
#   tell the object its own write created from any earlier object at the same key
#   (is_own_upload_object below; never presence or size). Three writers use it: the large object copy
#   engine (handlers/assets/largeObjectCopy.py prepare, destUploadToken, on its multipart upload;
#   common/largeObjectCopy.landed_object_version), the zipArchive container of Download as Zip
#   (archiveUploadToken, common/zipDownloads.landed_archive; mirrored in
#   backendPipelines/utility/zipArchive/container/zip_archive_pipeline/runner.py), and the final copy
#   of an upload or workflow output (handlers/assets/uploadFile.copy_s3_object, a fresh token per copy;
#   common/s3.copy_s3_object_repeat_safe looks for it after a failed attempt, so a copy that landed is
#   never written again). Each writer compares only its own value. Other copies of a file can carry
#   an earlier token forward, which never equals a new one. System-owned (``vams-`` prefix): not indexed.
VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY = "vams-copyuploadtoken"


def is_own_upload_object(head, token) -> bool:
    """Whether a HeadObject response describes the object a job's own multipart upload created: the
    object carries the job's upload token under VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY. False for no
    object or no token. Never decided by presence or size: an earlier object of the same size (and
    part count) can sit at the key, for example a re-run of the same output or archive."""
    return (
        bool(head)
        and bool(token)
        and (head.get("Metadata") or {}).get(VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY) == token
    )

# ---------------------------------------------------------------------------
# Change-provenance keys (``vams-`` hyphen prefix).
#
# Stamped onto each new S3 object version by the creating action (upload, workflow,
# copy, move, rename, unarchive, file revert, primary type change).
# sqsBucketSync reads them back and writes a single change-history record. Naming:
# ``vams-changesource`` / ``vams-changeuserid`` / etc.
# ---------------------------------------------------------------------------
VAMS_CHANGE_SOURCE_METADATA_KEY = "vams-changesource"
VAMS_CHANGE_USER_ID_METADATA_KEY = "vams-changeuserid"
VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY = "vams-changeworkflowexecutionid"
VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY = "vams-changeworkflowid"
VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY = "vams-changeassetidfrom"
VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY = "vams-changedatabaseidfrom"
VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY = "vams-changeassetfilepathfrom"
VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY = "vams-changeassetfileversionfrom"

# Recognized values for VAMS_CHANGE_SOURCE_METADATA_KEY.
VAMS_CHANGE_SOURCE_DIRECT = "direct"
VAMS_CHANGE_SOURCE_UPLOAD = "upload"
VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION = "workflowExecution"
VAMS_CHANGE_SOURCE_FILE_COPY = "fileCopy"
VAMS_CHANGE_SOURCE_FILE_MOVE = "fileMove"
VAMS_CHANGE_SOURCE_FILE_RENAME = "fileRename"
VAMS_CHANGE_SOURCE_FILE_ARCHIVE = "fileArchive"
VAMS_CHANGE_SOURCE_FILE_UNARCHIVE = "fileUnarchive"
VAMS_CHANGE_SOURCE_ASSET_ARCHIVE = "assetArchive"
VAMS_CHANGE_SOURCE_ASSET_UNARCHIVE = "assetUnarchive"
VAMS_CHANGE_SOURCE_FILE_REVERT = "fileRevert"
VAMS_CHANGE_SOURCE_FILE_METADATA_UPDATE = "fileMetadataUpdate"
# Written only by the v2.6 to v2.7 upgrade step assetLocationFileToFolder (its `move`): see
# VAMS_CHANGE_SOURCE_RELOCATION_VALUES.
VAMS_CHANGE_SOURCE_FILE_RELOCATE = "fileRelocate"

VAMS_CHANGE_SOURCE_VALUES: FrozenSet[str] = frozenset(
    {
        VAMS_CHANGE_SOURCE_DIRECT,
        VAMS_CHANGE_SOURCE_UPLOAD,
        VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
        VAMS_CHANGE_SOURCE_FILE_COPY,
        VAMS_CHANGE_SOURCE_FILE_MOVE,
        VAMS_CHANGE_SOURCE_FILE_RENAME,
        VAMS_CHANGE_SOURCE_FILE_ARCHIVE,
        VAMS_CHANGE_SOURCE_FILE_UNARCHIVE,
        VAMS_CHANGE_SOURCE_ASSET_ARCHIVE,
        VAMS_CHANGE_SOURCE_ASSET_UNARCHIVE,
        VAMS_CHANGE_SOURCE_FILE_REVERT,
        VAMS_CHANGE_SOURCE_FILE_METADATA_UPDATE,
        VAMS_CHANGE_SOURCE_FILE_RELOCATE,
    }
)

# Change sources whose new S3 version RESTORES content the file already held: an unarchive copies the
# newest content version forward under a new version id, so the bytes, the metadata and every vector
# item derived from them already exist. Consumers that react to a new version (workflow triggers, the
# vector indexer's latest-version rule) treat such a version as the same content, not as a new one.
# ``fileRevert`` is deliberately absent: the version it copies forward may predate the triggers or a
# run of it may have failed, so a revert stays an ordinary new version.
VAMS_CHANGE_SOURCE_RESTORE_VALUES: FrozenSet[str] = frozenset(
    {
        VAMS_CHANGE_SOURCE_FILE_UNARCHIVE,
        VAMS_CHANGE_SOURCE_ASSET_UNARCHIVE,
    }
)

# Change sources whose new S3 version RELOCATES a version the file already held: the same bytes, metadata
# and tags under a new key, at the same asset path. The upgrade step assetLocationFileToFolder writes them
# when it moves a single-file asset's file into its own folder (`K` to `K/{name}`, every version, oldest
# first, each copy naming its source in VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY), and it moves the
# file's version records, its file version history rows and its vector items to the copies itself, and
# re-indexes the path for search. Consumers derive nothing new from such a version: no workflow trigger
# fires (workflows already ran on that content), the vector indexer leaves the file's items as the writer
# left them and queues no embedding, bucket sync writes no change-history row (the writer moved the row of
# the source version, with its provenance and a `relocatedBy` mark, to the copy, or wrote one naming the
# relocation when the source had none), compliance does not re-evaluate, the Physna add-on
# keeps its copy, and the Garnet Framework add-on sends no entity for it (both are keyed by the asset path,
# which does not change; the writer's search re-index of the path sends Garnet the entity once).
VAMS_CHANGE_SOURCE_RELOCATION_VALUES: FrozenSet[str] = frozenset(
    {
        VAMS_CHANGE_SOURCE_FILE_RELOCATE,
    }
)

# All change-provenance keys. Used to exclude from search and reset on new versions.
CHANGE_PROVENANCE_METADATA_KEYS: FrozenSet[str] = frozenset(
    {
        VAMS_CHANGE_SOURCE_METADATA_KEY,
        VAMS_CHANGE_USER_ID_METADATA_KEY,
        VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY,
        VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY,
        VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY,
        VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY,
        VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY,
        VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY,
    }
)


# The change-history column each provenance key fills, beside `changeSource` (the column of
# VAMS_CHANGE_SOURCE_METADATA_KEY).
CHANGE_PROVENANCE_COLUMNS = (
    (VAMS_CHANGE_USER_ID_METADATA_KEY, "changeUserId"),
    (VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY, "changeWorkflowId"),
    (VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY, "changeWorkflowExecutionId"),
    (VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY, "changeAssetIdFrom"),
    (VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY, "changeDatabaseIdFrom"),
    (VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY, "changeAssetFilePathFrom"),
    (VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY, "changeAssetFileVersionFrom"),
)


def change_fields_from_metadata(metadata) -> dict:
    """The change fields one object version's own user metadata names: ``changeSource`` and the
    provenance columns it carries (blank values left out). A version without a ``vams-changesource``
    was written outside VAMS (straight to Amazon S3) or by VAMS before v2.6.0, which stamped no change
    source; its data does not say which, so its source is ``direct`` and it has no provenance. A
    relocated version (VAMS_CHANGE_SOURCE_RELOCATION_VALUES) also gets ``relocatedBy``, its change
    source, as the row assetLocationFileToFolder and fileVersionHistoryBackfill write for it. Bucket
    sync builds a version's change-history row from this, and the file routes use it for a version
    that has no row (#2151). Encoded values (a non-ASCII user ID, asset ID or file path) are decoded."""
    metadata = decode_metadata(metadata)
    change_source = metadata.get(VAMS_CHANGE_SOURCE_METADATA_KEY) or VAMS_CHANGE_SOURCE_DIRECT
    fields = {"changeSource": change_source}
    if change_source != VAMS_CHANGE_SOURCE_DIRECT:
        for meta_key, column in CHANGE_PROVENANCE_COLUMNS:
            value = metadata.get(meta_key)
            if value:
                fields[column] = value
    if change_source in VAMS_CHANGE_SOURCE_RELOCATION_VALUES:
        fields["relocatedBy"] = change_source
    return fields


def folder_marker_metadata(database_id: str, asset_id: str) -> dict:
    """Return the user metadata for a folder marker that VAMS writes under an asset's prefix.

    These are the three keys the bucket-sync handler checks before it stamps an object. A folder
    marker written without them is stamped by copying it onto itself, and that copy is one more
    ObjectCreated event through the bucket-sync queue. ``direct`` is the change source the stamp has
    always given a folder marker, so the stored metadata is the same as before; no version-history
    row is written for a folder marker, so the value is never shown. The values are encoded
    for storage (encode_metadata), so a non-ASCII asset ID is stored encoded.
    """
    return encode_metadata({
        DATABASE_ID_METADATA_KEY: database_id,
        ASSET_ID_METADATA_KEY: asset_id,
        VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_DIRECT,
    })


def normalize_history_file_path(file_path: str) -> str:
    """Return the asset-relative file path with a leading slash, adding one only when it has none.

    One leading ``/`` marks a path in the asset, so ``//x`` is the listed path of the key with an empty segment
    after the asset's location (``A1//x``), another file than ``/x``; its history rows are keyed apart (#1977).
    Rows written before 2.7.0 for such a key are under ``/x`` and stay there."""
    file_path = file_path or ""
    return file_path if file_path.startswith("/") else "/" + file_path


# ---------------------------------------------------------------------------
# Copies that replace user metadata.
#
# A MetadataDirective=REPLACE copy resets the system-defined headers the request
# does not restate. COPY_PRESERVED_HEADER_FIELDS are the headers s3transfer
# carries from the source on a multipart copy made without REPLACE.
# ---------------------------------------------------------------------------
COPY_PRESERVED_HEADER_FIELDS = (
    "CacheControl",
    "ContentDisposition",
    "ContentEncoding",
    "ContentLanguage",
    "ContentType",
    "Expires",
)

# Amazon S3 limits user-defined metadata to 2 KB: the sum of the UTF-8 bytes of every key and value.
S3_USER_METADATA_LIMIT_BYTES = 2048


class UserMetadataTooLargeError(ValueError):
    """The replacement user metadata of a copy is over the Amazon S3 user-metadata limit."""


def user_metadata_size(metadata: dict) -> int:
    """Return the size Amazon S3 counts against its user-metadata limit, in bytes, for
    ``metadata`` as it is sent: each value in its encoded form (an encoded word is longer
    than the text it carries)."""
    return sum(len(str(key).encode("utf-8")) + len(str(encode_metadata_value(str(value))).encode("utf-8"))
               for key, value in (metadata or {}).items())


def replace_metadata_copy_args(source_head: dict, metadata: dict) -> dict:
    """Return managed-copy ExtraArgs that replace the user metadata with ``metadata``.

    The source object's system-defined headers are restated from its ``head_object``
    response, so the new version keeps them. Change-provenance entries with a blank
    value are left out: a REPLACE copy carries nothing over from the source, and readers
    treat a missing provenance key as blank. The metadata is encoded for storage
    (encode_metadata), and its size is measured as encoded.

    Raises:
        UserMetadataTooLargeError: The remaining user metadata is over the Amazon S3
            2 KB limit, so Amazon S3 would refuse the copy.
    """
    metadata = encode_metadata({key: value for key, value in (metadata or {}).items()
                               if not (key in CHANGE_PROVENANCE_METADATA_KEYS and value in ("", None))})
    if user_metadata_size(metadata) > S3_USER_METADATA_LIMIT_BYTES:
        raise UserMetadataTooLargeError(
            f"User metadata is {user_metadata_size(metadata)} bytes, over the "
            f"{S3_USER_METADATA_LIMIT_BYTES}-byte Amazon S3 limit")
    extra_args = {"Metadata": metadata, "MetadataDirective": "REPLACE"}
    for field in COPY_PRESERVED_HEADER_FIELDS:
        value = (source_head or {}).get(field)
        if value:
            extra_args[field] = value
    return extra_args


# ---------------------------------------------------------------------------
# Indexing classification sets.
#
# ASSET_CONTEXT_METADATA_KEYS are the bare lowercase context keys. Together with
# the VAMS_METADATA_KEY_PREFIX they identify the system-owned metadata that the
# file indexers exclude from generic search field extraction.
#
# SEARCHABLE_VAMS_METADATA_KEYS are the VAMS-prefixed keys that, despite the
# prefix, should still be surfaced to search.
# ---------------------------------------------------------------------------
ASSET_CONTEXT_METADATA_KEYS: FrozenSet[str] = frozenset(
    {
        ASSET_ID_METADATA_KEY,
        DATABASE_ID_METADATA_KEY,
        UPLOAD_ID_METADATA_KEY,
    }
)

SEARCHABLE_VAMS_METADATA_KEYS: FrozenSet[str] = frozenset(
    {
        VAMS_PRIMARY_TYPE_METADATA_KEY,
    }
)


def is_system_metadata_key(key: str) -> bool:
    """Return True if ``key`` is a VAMS system-owned S3 metadata key.

    A key is system-owned if it is one of the asset-context keys
    (:data:`ASSET_CONTEXT_METADATA_KEYS`) or carries the VAMS metadata prefix
    (:data:`VAMS_METADATA_KEY_PREFIX`). Use this to exclude system metadata from
    generic field extraction (e.g. search indexing) instead of duplicating the
    literal key list at each call site.
    """
    return key in ASSET_CONTEXT_METADATA_KEYS or key.startswith(VAMS_METADATA_KEY_PREFIX)
