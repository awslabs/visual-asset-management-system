# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import re
import unicodedata
from customLogging.logger import safeLogger
from common.validators import (
    has_dot_dot_segment,
    bucket_existing_key_pattern,
    filename_pattern,
    id_pattern,
    new_asset_id_regex,
    normalize_userid,
    object_name_pattern,
    relative_file_path_pattern,
    show_archived_model_value,
    trim_name,
    validate,
)
from typing import Dict, List, Optional, Literal, Union, Any
from typing_extensions import Annotated
from pydantic import Json, EmailStr, PositiveInt, Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator, ValidationError
from aws_lambda_powertools.utilities.parser.models import (
    APIGatewayProxyEventV2Model
)
from common.constants import SYSTEM_USER_ID
from common.assetCapabilities import MAX_CAPABILITIES_PER_LIST, validate_capability_id_list

logger = safeLogger()

# Default pagination sizes for the asset listing API. maxItems is the per-response
# ceiling; callers retrieve additional assets by following the response NextToken.
# pageSize is the per-DynamoDB-query batch size.
DEFAULT_ASSET_LIST_MAX_ITEMS = 30000
DEFAULT_ASSET_LIST_PAGE_SIZE = 3000

# Ceilings for the asset-version listing. Both carry the maximum the OpenAPI
# specification publishes for the shared maxItems/pageSize query parameters, so the
# enforced bound and the documented one are the same value and every request the
# endpoint accepts today keeps parsing.
MAX_VERSION_LIST_MAX_ITEMS = 1000
MAX_VERSION_LIST_PAGE_SIZE = 1000

# Ceilings for the asset and asset-file listings. A page must fit the 6 MB Lambda response limit, and
# a real asset holds thousands of files, so these are generous rather than tight; they match the
# shared ceilings in common/dynamodb.py so a request one layer accepts the other accepts too.
MAX_ASSET_LIST_MAX_ITEMS = 30000
MAX_ASSET_LIST_PAGE_SIZE = 10000

# Maximum length of a pagination token. Tokens these endpoints issue are a base64-encoded DynamoDB
# LastEvaluatedKey or an S3 continuation token, well under this bound.
MAX_PAGINATION_TOKEN_LENGTH = 4096

# Upload request limits. S3 caps a multipart upload at 10,000 parts per object.
MAX_PARTS_PER_FILE = 10000
# Maximum number of files accepted in a single upload-initialize request.
MAX_FILES_PER_UPLOAD_REQUEST = 1000
# Most tags one asset write (create, update, ingest) accepts, sized well above real use. Reads and exports
# of an asset that already holds more still work, and an update that leaves `tags` out never checks it.
MAX_TAGS_PER_ASSET_REQUEST = 50
# Most files one asset version request may list (`files`); `useLatestFiles` takes the whole asset.
MAX_FILES_PER_ASSET_VERSION_REQUEST = 10000
# Maximum total parts across all files in a single upload-initialize request.
# This bounds the init Lambda's time/memory AND the presigned-URL response payload,
# which must stay under the AWS Lambda synchronous response limit (6 MB) and the API
# Gateway payload limit: each part contributes one presigned URL to the response.
# The cap alone does not bound the response, because each URL carries the file's S3
# key percent-encoded, so initialize_upload also estimates the response from the
# constants below and refuses a request over MAX_UPLOAD_INITIALIZE_RESPONSE_BYTES.
# With ordinary keys a request at this cap and MAX_FILES_PER_UPLOAD_REQUEST files is
# about 4.5 MB; tests/models/test_assetsV3_upload_response_size.py holds that under
# the budget. Do not raise it without re-checking that math.
MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST = 1500

# Budget for the serialized upload-initialize response (the Lambda proxy envelope with the JSON
# body inside it). It leaves about 1 MB of headroom under the 6 MB Lambda response limit.
MAX_UPLOAD_INITIALIZE_RESPONSE_BYTES = 5 * 1024 * 1024
# Bytes each part adds to the response, besides the S3 key its presigned URL carries: the
# regional path-style host and bucket, the SigV4 query string (credential scope, date, expiry,
# signature, session token, partNumber, uploadId) and the part's JSON wrapping. A
# botocore-signed upload_part URL with a 1,300-character session token, a 63-character bucket,
# a 256-character uploadId and a 7-day expiry measures at most 2,107 bytes this way, signed for
# a Region of each partition (commercial, China, GovCloud, ISO). Rounded up so a longer session
# token or uploadId stays inside it.
UPLOAD_PART_URL_FIXED_OVERHEAD_BYTES = 2560
# Bytes each file adds to the response besides its relativeKey: its JSON wrapping, numParts
# and an uploadIdS3 of up to 256 characters (348 bytes measured), rounded up.
UPLOAD_RESPONSE_FILE_OVERHEAD_BYTES = 512
# Bytes the response carries once: the proxy envelope, its headers, the uploadId and the
# message (351 bytes measured), rounded up.
UPLOAD_RESPONSE_BASE_OVERHEAD_BYTES = 2048

# Maximum file keys accepted in a single bulk download request. Each key
# produces one presigned URL in the response, so this cap keeps the response
# payload under the AWS Lambda synchronous response limit (6 MB) for ordinary
# keys. The cap alone does not bound the response, because each URL carries the
# file's S3 key percent-encoded, so download_asset_files_bulk also measures the
# response it built and refuses one over MAX_DOWNLOAD_RESPONSE_BYTES. Do not
# raise it without re-checking the worst-case response-size math (keys x URL length).
MAX_KEYS_PER_DOWNLOAD_REQUEST = 1500

# Budget for the serialized bulk download response, counted as sent: the JSON body
# escaped once more inside the Lambda proxy envelope. It leaves 64 KiB of headroom
# under the 6 MiB Lambda response limit for the envelope's status code and headers,
# which add a few hundred bytes. How many keys at the 1,024-byte S3 key limit fit
# depends on the rest of each presigned URL (bucket name, Region, credential,
# session token and version id): with the 1,200-character session token the unit
# tests sign with, all 1,500 keys of letters and digits fit; with a 1,700-character
# token, the full 1,500 are refused and about 1,440 fit (1,449 with a 32-character
# version id per key, 1,475 without one). Two deployed tests fitted 1,486 and 1,480
# (#2736): the count moves by a few keys between runs, because a signed URL's
# length varies, so count on about 1,440 rather than an exact figure.
MAX_DOWNLOAD_RESPONSE_BYTES = 6 * 1024 * 1024 - 64 * 1024

# S3 caps an object key at 1024 UTF-8 bytes. An asset-relative path is combined
# with the asset base prefix to build that key, so it is bounded by the same
# limit. Generous on purpose: deeply nested asset trees carry long paths.
MAX_S3_KEY_LENGTH = 1024

# Free-text bound for stored/logged strings that have no stricter shape
# (version alias, upload status, ETag, primary type). Generous on purpose.
MAX_FREE_TEXT_LENGTH = 256

# S3 bucket names are at most 63 characters; multipart upload IDs are opaque
# base64-ish tokens well under 1024.
MAX_S3_BUCKET_NAME_LENGTH = 63
MAX_S3_UPLOAD_ID_LENGTH = 1024


def validate_asset_file_path(field_name: str, value: str, new_object: bool = False,
                             file_only: bool = False) -> str:
    """Validate one caller-supplied asset file path via the shared validate() dispatcher.

    The file-operation APIs accept both the asset-relative form ('/dir/file.txt')
    and the asset-prefixed form ('assetId/dir/file.txt') — both resolve to the
    same S3 key through resolve_asset_file_path — so the leading '/' is not
    required here. What is enforced is that the path cannot escape the asset
    prefix once combined with the asset base key: no '..' traversal segments, no
    backslashes (a Windows-style separator S3 treats as a literal key character),
    no control characters, and a length within the S3 key limit. Spaces and
    unicode are legitimate file-name characters and stay accepted, so the charset
    rule here is narrower than the ASCII set bucketExistingKey allows.

    ``new_object`` is set for a path this request creates (an upload's relativeKey,
    a folder, the destination of a move or copy): its final segment may not end in
    a dot or whitespace, which Windows drops when writing the file to disk, and no
    segment may contain ':', which Windows forbids in a name and reads as the start
    of an NTFS stream name.
    ``file_only`` is set for a path that names a file, never a folder: it may not
    end in '/'. The read paths — download key, file info, archive, the source of a
    move or copy — set neither, so an object already stored under such a key stays
    reachable.
    """
    (valid, message) = validate({
        field_name: {'value': [value], 'validator': 'DOWNLOAD_KEY_ARRAY'}
    })
    if not valid:
        logger.error(message)
        raise ValueError(message)
    if '\\' in value:
        message = f"{field_name} cannot contain backslashes"
        logger.error(message)
        raise ValueError(message)
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        message = f"{field_name} cannot contain control characters"
        logger.error(message)
        raise ValueError(message)
    if file_only and value.endswith('/'):
        message = f"{field_name} cannot end with a slash"
        logger.error(message)
        raise ValueError(message)
    # The final segment ends in a dot or whitespace exactly when the whole value does.
    if new_object and (value.endswith('.') or value[-1:].isspace()):
        message = f"{field_name} cannot end with a dot or whitespace"
        logger.error(message)
        raise ValueError(message)
    if new_object and ':' in value:
        message = f"{field_name} cannot contain a colon"
        logger.error(message)
        raise ValueError(message)
    return value


def validate_asset_identifiers(values: dict) -> dict:
    """Validate the standard asset identifier fields present in `values`.

    Routes each field to its correct validator: databaseId-shaped ids use ID,
    asset ids use ASSET_ID (asset ids legitimately carry dots and spaces up to
    256 characters, which ID would reject), and display names use OBJECT_NAME.
    Fields absent or None are skipped so the same helper serves both required
    and optional shapes.
    """
    field_validators = {
        'databaseId': 'ID',
        'destinationDatabaseId': 'ID',
        'assetId': 'ASSET_ID',
        'destinationAssetId': 'ASSET_ID',
        'assetName': 'OBJECT_NAME',
    }
    validation_dict = {
        name: {'value': values.get(name), 'validator': rule}
        for name, rule in field_validators.items()
        if values.get(name) is not None
    }
    if validation_dict:
        (valid, message) = validate(validation_dict)
        if not valid:
            logger.error(message)
            raise ValueError(message)
    return values


NEW_ASSET_ID_CONSECUTIVE_DOTS_MESSAGE = "Asset identifier cannot contain two dots in a row ('..')"


def validate_ascii_asset_id(value: str) -> str:
    """Reject an asset id a caller chose that the new-ID rule refuses: a non-ASCII
    or non-printable character, or a last character the rest of the id does not
    admit.

    Narrower than ASSET_ID on purpose, and applied only where a caller names a
    NEW asset. ASSET_ID itself stays Unicode-tolerant and keeps the broader last
    character, because it is validated on every read path — asset detail, file
    listing, download, workflow execute — so an id an earlier release stored has
    to keep matching it to stay addressable. The value is rejected rather than
    folded to an ASCII spelling: the id is an S3 prefix component, so normalizing
    it would point the asset at a different location than the caller asked for.

    The last-character check is the same rule the rest of the id follows: a new
    id cannot end in '!', '#', '%', ')' or a symbol such as '™', while an id an
    earlier release stored with one of those characters still matches ASSET_ID.

    A new id holds no two dots in a row ('..x', 'a..b'): the id is the asset
    location's folder name, and the file-path validators refuse a key with a
    '..' sequence. An id an earlier release stored that way still matches
    ASSET_ID, and its location is valid to the location models below, which
    refuse only a '..' path segment.

    The printable check is not covered by the ASCII one. The shared
    ``filename_pattern`` admits ``\\s``, so a tab or a newline inside an id
    satisfies both that pattern and ``isascii()`` — ``"asset\\tname"`` is valid
    ASCII. Such an id becomes an S3 prefix component and a DynamoDB key part,
    where a control character is neither visible to whoever has to identify the
    asset later nor safely quotable in a path.
    """
    if not value.isascii():
        message = "Asset identifier must contain only ASCII characters"
        logger.error(message)
        raise ValueError(message)
    if not value.isprintable():
        message = "Asset identifier must contain only printable characters"
        logger.error(message)
        raise ValueError(message)
    if '..' in value:
        message = NEW_ASSET_ID_CONSECUTIVE_DOTS_MESSAGE
        logger.error(message)
        raise ValueError(message)
    if not new_asset_id_regex.fullmatch(value):
        message = ("Asset identifier must end with a letter, digit, underscore, "
                   "comma, apostrophe or hyphen")
        logger.error(message)
        raise ValueError(message)
    return value

########################Common Asset Models##########################


LOCATION_KEY_TRAVERSAL_MESSAGE = "Key cannot contain path traversal sequences"


def validate_stored_location_key(value: str) -> str:
    """Refuse a stored location key that holds a '..' path segment.

    The location models check keys VAMS wrote (an asset's location, its preview
    key), not caller input, so the check is by segment: '..x/' and 'db/..x/' are
    the location of an asset whose id starts with two dots, which an earlier
    release could create, while '../x', 'a/../b', 'a/..' and '..' are refused.
    Request validators keep their own, stricter rules.
    """
    if '..' in value.split('/'):
        raise ValueError(LOCATION_KEY_TRAVERSAL_MESSAGE)
    return value


class AssetLocationModel(BaseModel, extra='ignore'):
    """Model for asset location in S3.

    Key is a stored S3 object key relative to the bucket root (e.g.
    "bucketPrefix/assetId/"), NOT an asset-relative path, so it carries no
    leading '/'. Bounded to the S3 key limit and rejects a '..' path segment.
    """
    Key: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    _validate_key = validator('Key', allow_reuse=True)(validate_stored_location_key)

class AssetPreviewLocationModel(BaseModel, extra='ignore'):
    """Model for asset preview location in S3.

    Key is a stored bucket-root-relative S3 object key, matching
    AssetLocationModel.Key.
    """
    Key: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    _validate_key = validator('Key', allow_reuse=True)(validate_stored_location_key)

class CurrentVersionModel(BaseModel, extra='ignore'):
    """Model for current version information"""
    Version: str
    DateModified: str
    Comment: str = ""
    description: str = ""
    createdBy: str = SYSTEM_USER_ID
    versionAlias: Optional[str] = None

class AssetVersionListItemModel(BaseModel, extra='ignore'):
    """Model for individual version items in version lists"""
    Version: str
    DateModified: str
    Comment: str = ""
    description: str = ""
    createdBy: str = SYSTEM_USER_ID
    isCurrent: bool = False
    fileCount: int = 0  # Number of available files for this version
    versionAlias: Optional[str] = None
    isArchived: bool = False
    assetId: Optional[str] = None
    databaseId: Optional[str] = None

######################## Create Asset API Models ##########################
class CreateAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a new asset (metadata only)"""
    databaseId: str = Field(min_length=4, max_length=256)
    assetId: Optional[str] = Field(None, min_length=1, max_length=256)
    assetName: str = Field(min_length=1, max_length=256)
    description: str = Field(min_length=4, max_length=256)
    isDistributable: bool
    tags: Optional[list[str]] = Field([], max_items=MAX_TAGS_PER_ASSET_REQUEST)
    # Optional existing folder in the database default S3 bucket. Whether the key names a folder or a file is
    # decided against S3 by createAsset, which refuses a file.
    bucketExistingKey: Optional[str] = Field(None, min_length=1, max_length=1024, regex=bucket_existing_key_pattern)
    # None (omitted or null) and [] both store no capabilities today. The two stay distinct in the model so a
    # later change can give an omitted list a meaning of its own; a list names the capabilities to add.
    assetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)

    _trim_names = validator('databaseId', 'assetId', 'assetName', pre=True, allow_reuse=True)(trim_name)
    # Each id matches the capability id pattern and none repeats. Whether a capability exists, is available
    # and is allowed for the asset is decided by the handler.
    _validate_capabilities = validator('assetCapabilities', allow_reuse=True)(validate_capability_id_list)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        #Validate fields that require more scrutiny past the basic data type (str, bool, etc.) or custom validation logic
        logger.info("Validating custom parameters")

        validate_asset_identifiers(values)

        # Validate assetId doesn't contain forward slashes
        asset_id = values.get('assetId', None)
        if asset_id and '/' in asset_id:
            message = "Asset identifier cannot contain forward slashes"
            logger.error(message)
            raise ValueError(message)

        # Reject path traversal sequences in bucketExistingKey (defense-in-depth)
        bucket_existing_key = values.get('bucketExistingKey', None)
        if bucket_existing_key and has_dot_dot_segment(bucket_existing_key):
            message = "bucketExistingKey cannot contain path traversal sequences"
            logger.error(message)
            raise ValueError(message)

        # Validate tags
        (valid, message) = validate({
            'tags': {
                'value': values.get('tags'), 
                'validator': 'STRING_256_ARRAY',
                'optional': True
            }
        })
        if not valid:
            logger.error(message)
            raise ValueError(message)

        return values

class CreateAssetResponseModel(BaseModel, extra='ignore'):
    """Response model for creating a new asset"""
    assetId: str
    message: str
    assetCapabilities: List[str] = []

######################## Initialize Upload API Models ##########################
class UploadFileModel(BaseModel, extra='ignore'):
    """Model for file to be uploaded"""
    relativeKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    file_size: Optional[int] = Field(None, ge=0)  # Allow zero-byte files, use int instead of PositiveInt

    @validator('relativeKey')
    def validate_relative_key(cls, v):
        # The file key this upload creates.
        return validate_asset_file_path('relativeKey', v, new_object=True, file_only=True)
    num_parts: Optional[int] = Field(None, ge=0, le=MAX_PARTS_PER_FILE)  # Allow 0 parts for zero-byte files; S3 max parts per object
    
    @root_validator(skip_on_failure=True)
    def validate_size_or_parts(cls, values):
        """Ensure either file_size or num_parts is provided and validate part sizes"""
        if values.get('file_size') is None and values.get('num_parts') is None:
            raise ValueError("Either file_size or num_parts must be provided")
        
        # Handle zero-byte files
        file_size = values.get('file_size')
        num_parts = values.get('num_parts')
        
        # If file_size is 0, num_parts must be 0 or None (will be calculated as 0)
        if file_size == 0:
            if num_parts is not None and num_parts != 0:
                raise ValueError("Zero-byte files must have 0 parts")
            return values
        
        # If num_parts is 0, file_size must be 0 or None
        if num_parts == 0:
            if file_size is not None and file_size != 0:
                raise ValueError("Files with 0 parts must have 0 file size")
            return values
        
        # Validate part sizes when both file_size and num_parts are provided (both > 0)
        if file_size and num_parts and file_size > 0 and num_parts > 0:
            min_part_size = file_size / num_parts
            
            # S3 limits: Only enforce maximum part size (5GB), allow small parts for small files
            if min_part_size > 5 * 1024 * 1024 * 1024:  # 5GB
                raise ValueError("Part size too large. Maximum part size is 5GB")
        
        return values

class InitializeUploadRequestModel(BaseModel, extra='ignore'):
    """Request model for initializing a file upload"""
    assetId: str = Field(min_length=1, max_length=256)
    databaseId: str = Field(min_length=4, max_length=256)
    uploadType: Literal["assetFile", "assetPreview"]
    files: List[UploadFileModel] = Field(..., max_items=MAX_FILES_PER_UPLOAD_REQUEST)  # Max files per request

    _trim_ids = validator('assetId', 'databaseId', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)

        # For asset file uploads, ensure we have at least one file
        if values.get('uploadType') == "assetFile" and (not values.get('files') or len(values.get('files')) == 0):
            message = "At least one file must be provided for asset file uploads"
            logger.error(message)
            raise ValueError(message)
            
        # For asset preview uploads, ensure we have exactly one file
        if values.get('uploadType') == "assetPreview" and (not values.get('files') or len(values.get('files')) != 1):
            message = "Exactly one file must be provided for asset preview uploads"
            logger.error(message)
            raise ValueError(message)
            
        # Check for duplicate keys
        keys = [file.relativeKey for file in values.get('files', [])]
        if len(keys) != len(set(keys)):
            message = "Duplicate relative keys are not allowed"
            logger.error(message)
            raise ValueError(message)
            
        # A file must be NAMED, but it does not need an extension.
        #
        # This previously also required a '.' somewhere in relativeKey, which read as "files must have
        # a valid extension" and was not that rule: the dot could come from ANY path component, so
        # `LICENSE` and `Dockerfile` were refused at the asset root while `folder.v2/LICENSE` was
        # accepted. The effective rule was "some component of the path contains a dot", which is not a
        # rule anyone would state and not what the message said.
        #
        # Extension-less files are legitimate asset content (LICENSE, Dockerfile, Makefile, a shader
        # without a suffix), and nothing downstream depends on an extension being present: the
        # extension blocklist in common/constants.py rejects by suffix when there is one, the metadata
        # schema file-type restriction matches on suffix and simply does not apply without one, and
        # bucket-sync ingestion never passed through this model at all — so such files could already
        # enter an asset by that route, making the API the only place that refused them.
        for file in values.get('files', []):
            if not file.relativeKey:
                message = "Each file must have a relative key"
                logger.error(message)
                raise ValueError(message)
        
        # Validate total parts across all files. This cap also bounds the
        # presigned-URL response payload (one URL per part) under the Lambda /
        # API Gateway response-size limits — see MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST.
        total_parts = 0
        for file in values.get('files', []):
            if file.num_parts:
                total_parts += file.num_parts
            elif file.file_size:
                # Calculate using 150MB chunks (same logic as uploadFile.py)
                calculated_parts = -(-file.file_size // (150 * 1024 * 1024))  # Ceiling division
                total_parts += calculated_parts

        if total_parts > MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST:
            message = f"Total parts across all files exceeds maximum allowed ({MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST})"
            logger.error(message)
            raise ValueError(message)
            
        return values

class UploadPartModel(BaseModel, extra='ignore'):
    """Model for a part in a multipart upload"""
    PartNumber: int
    UploadUrl: str

class UploadFileResponseModel(BaseModel, extra='ignore'):
    """Response model for a file in an upload initialization"""
    relativeKey: str
    uploadIdS3: str
    numParts: int
    partUploadUrls: List[UploadPartModel]

class InitializeUploadResponseModel(BaseModel, extra='ignore'):
    """Response model for initializing a file upload"""
    uploadId: str
    files: List[UploadFileResponseModel]
    message: str

######################## Complete Upload API Models ##########################
class UploadPartCompletionModel(BaseModel, extra='ignore'):
    """Model for a completed part in a multipart upload"""
    PartNumber: int = Field(ge=1, le=MAX_PARTS_PER_FILE)
    ETag: str = Field(min_length=1, max_length=MAX_FREE_TEXT_LENGTH)

class UploadFileCompletionModel(BaseModel, extra='ignore'):
    """Model for a completed file in a multipart upload"""
    relativeKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    uploadIdS3: str = Field(min_length=1, max_length=MAX_S3_UPLOAD_ID_LENGTH)
    parts: List[UploadPartCompletionModel] = Field(..., max_items=MAX_PARTS_PER_FILE)

    @validator('relativeKey')
    def validate_relative_key(cls, v):
        # complete_upload derives the final S3 key from this value.
        return validate_asset_file_path('relativeKey', v, new_object=True, file_only=True)

class GetUploadStatusRequestModel(BaseModel, extra='ignore'):
    """Request model for GET /uploads/{uploadId} (path uploadId, query assetId and databaseId)"""
    uploadId: str = Field(min_length=1, max_length=64, regex=r'^[A-Za-z0-9-]+$')
    assetId: str = Field(min_length=1, max_length=256)
    databaseId: str = Field(min_length=4, max_length=256)

    _trim_ids = validator('assetId', 'databaseId', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)
        return values


class UploadAsyncFileStatusModel(BaseModel, extra='ignore'):
    """Outcome of one file of an upload that is ingested asynchronously"""
    relativeKey: str
    status: Literal["PENDING", "SUCCEEDED", "FAILED"]
    error: Optional[str] = ""
    updatedAt: Optional[str] = ""


class UploadStatusResponseModel(BaseModel, extra='ignore'):
    """Response model for GET /uploads/{uploadId}: the upload's status and, while or after files over
    the asynchronous threshold are ingested, each such file's outcome"""
    uploadId: str
    databaseId: str
    assetId: str
    status: str
    asyncFiles: List[UploadAsyncFileStatusModel] = []


class CompleteUploadRequestModel(BaseModel, extra='ignore'):
    """Request model for completing a file upload"""
    assetId: str = Field(min_length=1, max_length=256)
    databaseId: str = Field(min_length=4, max_length=256)
    uploadType: Literal["assetFile", "assetPreview"]
    files: List[UploadFileCompletionModel] = Field(..., max_items=MAX_FILES_PER_UPLOAD_REQUEST)

    _trim_ids = validator('assetId', 'databaseId', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)

        # Ensure we have files to complete
        if not values.get('files') or len(values.get('files')) == 0:
            message = "At least one file must be provided to complete the upload"
            logger.error(message)
            raise ValueError(message)
            
        # For asset preview uploads, ensure we have exactly one file
        if values.get('uploadType') == "assetPreview" and len(values.get('files')) != 1:
            message = "Exactly one file must be provided for asset preview uploads"
            logger.error(message)
            raise ValueError(message)
            
        # Check for duplicate uploadIds, but allow "zero-byte" to be duplicated
        # (multiple zero-byte files all get uploadIdS3="zero-byte" from initialization)
        upload_ids = [file.uploadIdS3 for file in values.get('files', []) if file.uploadIdS3 != "zero-byte"]
        if len(upload_ids) != len(set(upload_ids)):
            message = "Duplicate uploadIdS3 values are not allowed"
            logger.error(message)
            raise ValueError(message)
            
        # Allow zero parts for zero-byte files, but require at least one part for non-zero files
        # Note: Zero-byte files are identified by uploadIdS3 = "zero-byte" (set during initialization)
        for file in values.get('files', []):
            if file.uploadIdS3 == "zero-byte":
                # Zero-byte files should have no parts
                if file.parts and len(file.parts) > 0:
                    message = f"Zero-byte files should not have any parts"
                    logger.error(message)
                    raise ValueError(message)
            else:
                # Regular files can have zero parts (cancelled upload - the multipart upload is
                # aborted and nothing is stored) or normal parts for multipart upload
                pass
                
        return values

class FileCompletionResult(BaseModel, extra='ignore'):
    """Result of a file completion operation"""
    relativeKey: str
    uploadIdS3: str
    success: bool
    error: Optional[str] = None
    largeFileAsynchronousHandling: bool = False
    # Copy job ingesting this file asynchronously (workflow outputs over the async threshold, when the
    # caller named an ingestion batch). Absent for every other file.
    ingestionJobId: Optional[str] = None
    # The S3 VersionId of the object this completion wrote at the file's final key in the asset (#1929).
    # Absent when unknown: an unversioned bucket, a file handed to a copy job (it lands later), or a
    # failed file. Response only; nothing stores it here.
    versionId: Optional[str] = None

class ExternalFileModel(BaseModel, extra='ignore'):
    """Model for an external file in a completion request"""
    relativeKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    tempKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)  # Full temporary key in S3

    @validator('relativeKey')
    def validate_relative_key(cls, v):
        # The final file key this completion creates; tempKey is an object that already exists.
        return validate_asset_file_path('relativeKey', v, new_object=True, file_only=True)

    @validator('tempKey')
    def validate_temp_key(cls, v):
        return validate_asset_file_path('tempKey', v)

class CompleteExternalUploadRequestModel(BaseModel, extra='ignore'):
    """Request model for completing an external file upload"""
    assetId: str = Field(min_length=1, max_length=256)
    databaseId: str = Field(min_length=4, max_length=256)
    uploadType: Literal["assetFile", "assetPreview"]
    files: List[ExternalFileModel] = Field(..., max_items=MAX_FILES_PER_UPLOAD_REQUEST)
    workflowId: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)
    workflowExecutionId: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)
    changeUserId: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)
    # Accepted and not used to choose a bucket: the handler resolves the bucket the tempKey files are
    # read from itself (the VAMS default asset bucket for a workflow execution's write-back, else the
    # asset's own bucket) and logs a value that differs. Still validated, since it is logged.
    sourceBucket: Optional[str] = Field(None, max_length=MAX_S3_BUCKET_NAME_LENGTH)
    # Workflow output ingestion batch the caller waits on. When set, each file over the async
    # threshold is ingested by a large object copy job in this batch (no queue, no synchronous
    # fallback). Omitted: the large-file queue path as before.
    ingestionBatchId: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)
    workflowDatabaseId: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)

    _trim_ids = validator('assetId', 'databaseId', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)

        # Ensure we have files to complete
        if not values.get('files') or len(values.get('files')) == 0:
            message = "At least one file must be provided to complete the upload"
            logger.error(message)
            raise ValueError(message)

        # For asset preview uploads, ensure we have exactly one file
        if values.get('uploadType') == "assetPreview" and len(values.get('files')) != 1:
            message = "Exactly one file must be provided for asset preview uploads"
            logger.error(message)
            raise ValueError(message)

        # Check for duplicate keys
        keys = [file.relativeKey for file in values.get('files', [])]
        if len(keys) != len(set(keys)):
            message = "Duplicate relative keys are not allowed"
            logger.error(message)
            raise ValueError(message)

        # Validate optional workflow provenance fields (validate each separately since validate() returns early on None+optional)
        if values.get('workflowId') is not None:
            (valid, message) = validate({'workflowId': {'value': values.get('workflowId'), 'validator': 'ID'}})
            if not valid:
                logger.error(message)
                raise ValueError(message)
        if values.get('workflowExecutionId') is not None:
            # GUID, not STRING_256: this records the execution that produced the file, and every
            # writer supplies an id from executionRecords.new_guid() (32 hex) or the dashed uuid Step
            # Functions assigns. The same validator the execution routes use keeps the provenance
            # field from accepting arbitrary text.
            (valid, message) = validate({'workflowExecutionId': {'value': values.get('workflowExecutionId'), 'validator': 'GUID'}})
            if not valid:
                logger.error(message)
                raise ValueError(message)
        if values.get('ingestionBatchId') is not None:
            # A workflow output's ingestion batch is its execution: one batch per run, so a caller
            # cannot place copy jobs in another execution's batch.
            if values.get('ingestionBatchId') != values.get('workflowExecutionId'):
                message = "ingestionBatchId must be the workflowExecutionId of the run"
                logger.error(message)
                raise ValueError(message)
        if values.get('workflowDatabaseId') is not None:
            # The database the running workflow is registered in. Every shipped pipeline registers
            # a GLOBAL workflow, so the keyword is a valid value here, as it is on the execute
            # route's workflowDatabaseId path parameter (executeWorkflow.py) and the execution
            # models' databaseId fields (models/executions.py, allow_global=True).
            (valid, message) = validate({'workflowDatabaseId': {'value': values.get('workflowDatabaseId'), 'validator': 'ID',
                                                                'allowGlobalKeyword': True}})
            if not valid:
                logger.error(message)
                raise ValueError(message)
        if values.get('changeUserId') is not None:
            # Attribution for the change, carried alongside ids taken from the caller's identity,
            # so it is normalized to the same spelling before it is validated and stored.
            values['changeUserId'] = normalize_userid(values.get('changeUserId'))
            (valid, message) = validate({'changeUserId': {'value': values.get('changeUserId'), 'validator': 'USERID'}})
            if not valid:
                logger.error(message)
                raise ValueError(message)
        # sourceBucket names the S3 bucket the tempKey files are copied FROM, so a
        # malformed value reaches the copy call as a bucket name.
        if values.get('sourceBucket') is not None:
            (valid, message) = validate({'sourceBucket': {'value': values.get('sourceBucket'), 'validator': 'S3_BUCKET_NAME'}})
            if not valid:
                logger.error(message)
                raise ValueError(message)

        return values

class CompleteUploadResponseModel(BaseModel, extra='ignore'):
    """Response model for completing a file upload"""
    message: str
    uploadId: str
    assetId: str
    assetType: Optional[str] = None
    fileResults: List[FileCompletionResult] = []
    overallSuccess: bool = True
    largeFileAsynchronousHandling: bool = False

######################## Create Folder API Models ##########################
class CreateFolderRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a folder in S3 for an asset"""
    relativeKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    @validator('relativeKey')
    def validate_relative_key(cls, v):
        """Ensure the relative key ends with a slash (folder prefix)"""
        if not v.endswith('/'):
            raise ValueError("Relative key must end with a slash to represent a folder")
        # The prefix this request creates. The trailing-dot/whitespace rule looks at the final
        # segment, which the slash above leaves empty, so a folder named 'dir.' is not refused.
        return validate_asset_file_path('relativeKey', v, new_object=True)

class CreateFolderResponseModel(BaseModel, extra='ignore'):
    """Response model for creating a folder in S3"""
    message: str
    relativeKey: str

######################## Asset Files API Models ##########################

class AssetFileItemModel(BaseModel, extra='ignore'):
    """Base model for file/folder items"""
    fileName: str
    key: str
    relativePath: str
    isFolder: bool
    size: Optional[int] = None
    dateCreatedCurrentVersion: str
    versionId: Optional[str] = None  # S3 version ID (None in basic mode)
    etag: Optional[str] = None  # S3 ETag of the current version
    storageClass: Optional[str] = None  # To identify archived files
    isArchived: bool = False  # Computed field based on metadata
    currentAssetVersionFileVersionMismatch: Optional[bool] = False  # Indicates if file version doesn't match asset version
    isPermanentlyDeleted: Optional[bool] = False  # True when file no longer exists in S3 (all versions removed)
    primaryType: Optional[str] = None  # Primary type metadata from S3
    previewFile: Optional[str] = ""  # Path to preview file for this file
    changeSource: Optional[str] = None  # How the current version was created
    changeUserId: Optional[str] = None  # Who created the current version
    changeWorkflowId: Optional[str] = None  # Source workflow id of the current version (workflowExecution only)
    changeWorkflowExecutionId: Optional[str] = None  # Source execution id of the current version (workflowExecution only)
    relocatedBy: Optional[str] = None  # The current version's relocatedBy (FileVersionModel)

class ListAssetFilesRequestModel(BaseModel, extra='ignore'):
    """Query parameters for listing asset files"""
    maxItems: Optional[int] = Field(default=None, ge=1, le=MAX_ASSET_LIST_MAX_ITEMS)
    pageSize: Optional[int] = Field(default=None, ge=1, le=MAX_ASSET_LIST_PAGE_SIZE)
    startingToken: Optional[str] = Field(default=None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    prefix: Optional[str] = None
    includeArchived: Optional[bool] = Field(default=False)  # Show archived files
    basic: Optional[bool] = Field(default=False)  # Skip expensive lookups (head_object, preview files, version checks)
    assetVersionId: Optional[str] = None  # Filter files by specific asset version

class ListAssetFilesResponseModel(BaseModel, extra='ignore'):
    """Response model for listing asset files"""
    items: List[AssetFileItemModel]
    NextToken: Optional[str] = None

class FileInfoRequestModel(BaseModel, extra='ignore'):
    """Request model for getting detailed file information"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    includeVersions: Optional[bool] = Field(default=False)

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)

class FileVersionModel(BaseModel, extra='ignore'):
    """Model for individual file version information"""
    versionId: str
    lastModified: str
    size: int
    isLatest: bool
    storageClass: str = 'STANDARD'
    etag: Optional[str] = None
    isArchived: bool = False
    currentAssetVersionFileVersionMismatch: Optional[bool] = None  # Indicates if file version doesn't match asset version
    assetVersionIds: Optional[List[Dict]] = None  # Asset versions containing this file version, each with 'id' and 'label'
    changeSource: Optional[str] = None  # How this version was created
    changeUserId: Optional[str] = None  # Acting user / SYSTEM
    changeWorkflowId: Optional[str] = None  # Source workflow id (workflowExecution only)
    changeWorkflowExecutionId: Optional[str] = None  # Source execution id (workflowExecution only)
    changeAssetIdFrom: Optional[str] = None  # Source asset id (copy/move/rename)
    changeDatabaseIdFrom: Optional[str] = None  # Source database id (copy/move/rename)
    changeAssetFilePathFrom: Optional[str] = None  # Source file path (copy/move/rename)
    changeAssetFileVersionFrom: Optional[str] = None  # Source S3 version id (copy/move/rename/revert)
    # The change source that relocated this version (fileRelocate: the v2.6 to v2.7 upgrade moved the file into
    # its folder); the change fields above keep the provenance of the version it was copied from
    relocatedBy: Optional[str] = None

class FileInfoResponseModel(BaseModel, extra='ignore'):
    """Response model for detailed file information"""
    fileName: str
    key: str
    relativePath: str
    isFolder: bool
    size: Optional[int] = None
    contentType: Optional[str] = None
    lastModified: str
    etag: Optional[str] = None
    storageClass: Optional[str] = None
    isArchived: bool = False
    primaryType: Optional[str] = None  # Primary type metadata from S3
    previewFile: Optional[str] = ""  # Path to preview file for this file
    changeSource: Optional[str] = None  # How the current version was created
    changeUserId: Optional[str] = None  # Who created the current version
    changeWorkflowId: Optional[str] = None  # Source workflow id of the current version (workflowExecution only)
    changeWorkflowExecutionId: Optional[str] = None  # Source execution id of the current version (workflowExecution only)
    relocatedBy: Optional[str] = None  # The current version's relocatedBy (FileVersionModel)
    versions: Optional[List[FileVersionModel]] = None

class MoveFileRequestModel(BaseModel, extra='ignore'):
    """Request model for moving/renaming files"""
    sourcePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    destinationPath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    @validator('sourcePath', 'destinationPath')
    def validate_paths(cls, v, field):
        # destinationPath is the key this move creates; sourcePath is an object that already exists.
        return validate_asset_file_path(field.name, v, new_object=(field.name == 'destinationPath'))

class CopyFileRequestModel(BaseModel, extra='ignore'):
    """Request model for copying files within or across databases"""
    sourcePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    destinationPath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    destinationAssetId: Optional[str] = Field(None, min_length=1, max_length=256)
    destinationDatabaseId: Optional[str] = Field(None, min_length=4, max_length=256)

    _trim_ids = validator('destinationAssetId', 'destinationDatabaseId', pre=True, allow_reuse=True)(trim_name)

    @validator('sourcePath', 'destinationPath')
    def validate_paths(cls, v, field):
        # destinationPath is the key this copy creates; sourcePath is an object that already exists.
        return validate_asset_file_path(field.name, v, new_object=(field.name == 'destinationPath'))

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        logger.info("Validating CopyFileRequestModel parameters")
        validate_asset_identifiers(values)
        return values

class ArchiveFileRequestModel(BaseModel, extra='ignore'):
    """Request model for archiving files (soft delete)"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    isPrefix: Optional[bool] = Field(default=False)  # Archive all files under prefix

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)

class UnarchiveFileRequestModel(BaseModel, extra='ignore'):
    """Request model for unarchiving files (restore from soft delete)"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)

class DeleteFileRequestModel(BaseModel, extra='ignore'):
    """Request model for permanently deleting files"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    isPrefix: Optional[bool] = Field(default=False)  # Delete all files under prefix
    confirmPermanentDelete: bool = Field(default=False)  # Safety confirmation

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)

class FileOperationResponseModel(BaseModel, extra='ignore'):
    """Generic response model for file operations"""
    success: bool
    message: str
    affectedFiles: List[str] = []

class RevertFileVersionRequestModel(BaseModel, extra='ignore'):
    """Request model for reverting a file to a previous version"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)

class RevertFileVersionResponseModel(BaseModel, extra='ignore'):
    """Response model for reverting a file version"""
    success: bool
    message: str
    filePath: str
    revertedFromVersionId: str
    newVersionId: str

# Amazon S3 decodes an RFC 2047 encoded word in a user-metadata value on write, so a primary type typed in that
# form is not stored as typed and can carry control characters once decoded.
_ENCODED_WORD_FORM = re.compile(r"=\?.*\?=", re.DOTALL)


def _has_control_character(value: str) -> bool:
    return any(unicodedata.category(ch) == 'Cc' for ch in value)


class SetPrimaryFileRequestModel(BaseModel, extra='ignore'):
    """Request model for setting a file's primary type metadata"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    primaryType: str = Field(max_length=MAX_FREE_TEXT_LENGTH)  # Empty string or one of the allowed values
    primaryTypeOther: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)  # Required when primaryType is 'other'

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)
    
    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # Convert primaryType to lowercase
        primary_type = values.get('primaryType', '').lower()
        values['primaryType'] = primary_type
        
        # Convert primaryTypeOther to lowercase if provided
        if values.get('primaryTypeOther'):
            values['primaryTypeOther'] = values['primaryTypeOther'].lower()
        
        # Validate primaryType value
        allowed_values = ['', 'primary', 'lod1', 'lod2', 'lod3', 'lod4', 'lod5', 'other']
        if primary_type not in allowed_values:
            raise ValueError(f"primaryType must be one of: {', '.join(allowed_values)}")
        
        # Validate primaryTypeOther is provided when primaryType is 'other'
        if primary_type == 'other' and not values.get('primaryTypeOther'):
            raise ValueError("primaryTypeOther is required when primaryType is 'other'")
        
        # Validate primaryTypeOther is not provided when primaryType is not 'other'
        if primary_type != 'other' and values.get('primaryTypeOther'):
            raise ValueError("primaryTypeOther should only be provided when primaryType is 'other'")
        
        # Refuse a value S3 would not store as typed, without echoing it
        primary_type_other = values.get('primaryTypeOther')
        if primary_type_other:
            if _has_control_character(primary_type_other):
                raise ValueError("primaryTypeOther must not contain control characters")
            if _ENCODED_WORD_FORM.search(primary_type_other):
                raise ValueError("primaryTypeOther must not contain '=?' followed by '?=' "
                                 "(the RFC 2047 encoded-word form)")

        # Validate primaryTypeOther length
        if values.get('primaryTypeOther'):
            (valid, message) = validate({
                'primaryTypeOther': {
                    'value': values.get('primaryTypeOther'),
                    'validator': 'STRING_30'
                }
            })
            if not valid:
                raise ValueError(message)
        
        return values

class SetPrimaryFileResponseModel(BaseModel, extra='ignore'):
    """Response model for setting a file's primary type metadata"""
    success: bool
    message: str
    filePath: str
    primaryType: Optional[str] = None  # The primary type that was set

class DeleteAssetPreviewResponseModel(BaseModel, extra='ignore'):
    """Response model for deleting an asset preview"""
    success: bool
    message: str
    assetId: str

class DeleteAuxiliaryPreviewAssetFilesRequestModel(BaseModel, extra='ignore'):
    """Request model for deleting auxiliary preview asset files"""
    filePath: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)

    @validator('filePath')
    def validate_file_path(cls, v):
        return validate_asset_file_path('filePath', v)

class DeleteAuxiliaryPreviewAssetFilesResponseModel(BaseModel, extra='ignore'):
    """Response model for deleting auxiliary preview asset files"""
    success: bool
    message: str
    filePath: str
    deletedCount: int  # Number of auxiliary files deleted

######################## Ingest Asset API Models ##########################
class IngestAssetInitializeRequestModel(BaseModel, extra='ignore'):
    """Request model for initializing an asset ingest operation"""
    databaseId: str = Field(min_length=4, max_length=256)
    assetId: str = Field(min_length=1, max_length=256)
    assetName: str = Field(min_length=1, max_length=256)
    description: str = Field(min_length=4, max_length=256)
    isDistributable: bool = True
    tags: Optional[list[str]] = Field([], max_items=MAX_TAGS_PER_ASSET_REQUEST)
    assetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)
    files: List[UploadFileModel]

    _trim_names = validator('databaseId', 'assetId', 'assetName', pre=True, allow_reuse=True)(trim_name)
    # Each id matches the capability id pattern and none repeats. Whether a capability exists, is available
    # and is allowed for the asset is decided by the handler.
    _validate_capabilities = validator('assetCapabilities', allow_reuse=True)(validate_capability_id_list)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)

        # Validate tags
        logger.info("Validating custom parameters")
        (valid, message) = validate({
            'tags': {
                'value': values.get('tags'), 
                'validator': 'STRING_256_ARRAY',
                'optional': True
            }
        })
        if not valid:
            logger.error(message)
            raise ValueError(message)
            
        # Ensure we have at least one file
        if not values.get('files') or len(values.get('files')) == 0:
            message = "At least one file must be provided for asset ingest"
            logger.error(message)
            raise ValueError(message)
            
        # Check for duplicate keys
        keys = [file.relativeKey for file in values.get('files', [])]
        if len(keys) != len(set(keys)):
            message = "Duplicate relative keys are not allowed"
            logger.error(message)
            raise ValueError(message)
            
        # Validate file keys start with assetId
        assetId = values.get('assetId')
        for file in values.get('files', []):
            if not file.relativeKey.startswith(f"{assetId}/"):
                message = f"File relative keys must start with assetId"
                logger.error(message)
                raise ValueError(message)
            
        return values

class IngestAssetInitializeResponseModel(BaseModel, extra='ignore'):
    """Response model for initializing an asset ingest operation"""
    message: str
    uploadId: str
    files: List[UploadFileResponseModel]

class IngestAssetCompleteRequestModel(BaseModel, extra='ignore'):
    """Request model for completing an asset ingest operation"""
    databaseId: str = Field(min_length=4, max_length=256)
    assetId: str = Field(min_length=1, max_length=256)
    assetName: str = Field(min_length=1, max_length=256)
    description: str = Field(min_length=4, max_length=256)
    isDistributable: bool = True
    tags: Optional[list[str]] = Field([], max_items=MAX_TAGS_PER_ASSET_REQUEST)
    assetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)
    uploadId: str
    files: List[UploadFileCompletionModel]

    _trim_names = validator('databaseId', 'assetId', 'assetName', pre=True, allow_reuse=True)(trim_name)
    # Each id matches the capability id pattern and none repeats. Whether a capability exists, is available
    # and is allowed for the asset is decided by the handler.
    _validate_capabilities = validator('assetCapabilities', allow_reuse=True)(validate_capability_id_list)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)

        # Validate tags
        logger.info("Validating custom parameters")
        (valid, message) = validate({
            'tags': {
                'value': values.get('tags'), 
                'validator': 'STRING_256_ARRAY',
                'optional': True
            }
        })
        if not valid:
            logger.error(message)
            raise ValueError(message)
            
        # Ensure we have files to complete
        if not values.get('files') or len(values.get('files')) == 0:
            message = "At least one file must be provided to complete the ingest"
            logger.error(message)
            raise ValueError(message)
            
        # Check for duplicate uploadIds
        upload_ids = [file.uploadIdS3 for file in values.get('files', [])]
        if len(upload_ids) != len(set(upload_ids)):
            message = "Duplicate uploadIdS3 values are not allowed"
            logger.error(message)
            raise ValueError(message)
            
        # Ensure each file has at least one part
        for file in values.get('files', []):
            if not file.parts or len(file.parts) == 0:
                message = f"Files must have at least one part"
                logger.error(message)
                raise ValueError(message)
                
        return values

class IngestAssetCompleteResponseModel(BaseModel, extra='ignore'):
    """Response model for completing an asset ingest operation"""
    message: str
    uploadId: str
    assetId: str
    fileResults: List[FileCompletionResult] = []
    overallSuccess: bool = True
    largeFileAsynchronousHandling: bool = False

######################## Asset Service API Models ##########################
class GetAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for getting a single asset"""
    showArchived: Optional[bool] = False

class GetAssetsRequestModel(BaseModel, extra='ignore'):
    """Request model for listing assets"""
    maxItems: Optional[int] = Field(default=DEFAULT_ASSET_LIST_MAX_ITEMS, ge=1, le=MAX_ASSET_LIST_MAX_ITEMS)
    pageSize: Optional[int] = Field(default=DEFAULT_ASSET_LIST_PAGE_SIZE, ge=1, le=MAX_ASSET_LIST_PAGE_SIZE)
    startingToken: Optional[str] = Field(default=None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    showArchived: Optional[bool] = False

class UpdateAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for updating an asset"""
    assetName: Optional[str] = Field(None, min_length=1, max_length=256)
    description: Optional[str] = Field(None, min_length=4, max_length=256)
    isDistributable: Optional[bool] = None
    tags: Optional[List[str]] = Field(None, max_items=MAX_TAGS_PER_ASSET_REQUEST)
    # Omitted or null leaves the stored list; [] clears it; a list replaces it.
    assetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)

    # Each id matches the capability id pattern and none repeats. Whether a capability exists, is available
    # and is allowed for the asset is decided by the handler.
    _validate_capabilities = validator('assetCapabilities', allow_reuse=True)(validate_capability_id_list)

    # assetName trims on the same terms as the create and ingest models. Without it an asset created
    # as `Landing Gear` could be RENAMED to `  Landing Gear  ` and stored padded — a near-duplicate
    # that reads identically in the UI, and `assetName` is an ABAC constraint field, so a padded value
    # also stops matching a constraint written against the unpadded one.
    _trim_names = validator('assetName', pre=True, allow_reuse=True)(trim_name)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)
    
    # skip_on_failure: a field that already failed (an over-limit `tags` list, say) is missing from `values`,
    # and the check below would add a second, wrong clause ("At least one field must be provided").
    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        validate_asset_identifiers(values)

        # Validate tags if provided
        if values.get('tags') is not None:
            logger.info("Validating tags")
            (valid, message) = validate({
                'tags': {
                    'value': values.get('tags'), 
                    'validator': 'STRING_256_ARRAY',
                    'optional': True
                }
            })
            if not valid:
                logger.error(message)
                raise ValueError(message)
        
        # Ensure at least one field is provided for update
        if not any(values.get(field) is not None for field in ['assetName', 'description', 'isDistributable', 'tags', 'assetCapabilities']):
            raise ValueError("At least one field must be provided for update")
            
        return values

class ArchiveAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for archiving an asset (soft delete)"""
    # Optional intent signal, not an interlock: archiving is reversible and the operation is
    # gated by authorization alone, so the field carries no validator (see api/assets.md).
    confirmArchive: bool = Field(default=False)
    reason: Optional[str] = Field(None, max_length=256)  # Optional reason for archiving

class UnarchiveAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for unarchiving an asset (restore from soft delete).

    By default only the asset record is restored; files remain archived. Set
    unarchiveFiles=true to also restore the files the asset archive operation
    archived (assetArchive provenance); files archived individually beforehand
    always stay archived.
    """
    confirmUnarchive: bool = Field(default=False)
    reason: Optional[str] = Field(None, max_length=256)  # Optional reason for unarchiving
    unarchiveFiles: bool = Field(default=False)

    # always=True so the guard fires even when confirmUnarchive is omitted (a plain @validator
    # only runs on supplied values, which would let an omitted field bypass the confirmation).
    @validator('confirmUnarchive', always=True)
    def validate_confirmation(cls, v):
        """Ensure confirmation is provided for unarchiving"""
        if not v:
            raise ValueError("confirmUnarchive must be true for unarchiving")
        return v

class DeleteAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for permanently deleting an asset"""
    confirmPermanentDelete: bool = Field(default=False)  # Stronger confirmation required
    reason: Optional[str] = Field(None, max_length=256)  # Optional reason for deletion
    
    # always=True so the guard fires even when confirmPermanentDelete is omitted (a plain
    # @validator only runs on supplied values, which would let an omitted field bypass the
    # confirmation and leave the handler check as the only interlock).
    @validator('confirmPermanentDelete', always=True)
    def validate_confirmation(cls, v):
        """Ensure confirmation is provided for permanent deletion"""
        if not v:
            raise ValueError("confirmPermanentDelete must be true for permanent deletion")
        return v

class AssetResponseModel(BaseModel, extra='ignore'):
    """Response model for asset data"""
    databaseId: str
    assetId: str
    assetName: str
    description: str
    isDistributable: bool
    tags: Optional[List[str]] = []
    # Sorted ids; absent on an older row, which reads as []. An id the registry no longer offers is kept.
    assetCapabilities: List[str] = []
    assetType: Optional[str] = None
    status: Optional[str] = "active" #Used for determining archived vs non-archived (active)
    bucketId: str = None
    bucketName: str = None
    # "active", or "disconnected" when the registration of the asset's bucket left the configuration (its
    # file and workflow actions answer 409). Absent when the bucket row could not be read.
    bucketStatus: Optional[str] = None
    currentVersion: Optional[CurrentVersionModel] = None
    assetLocation: Optional[AssetLocationModel] = None
    previewLocation: Optional[AssetPreviewLocationModel] = None
    archivedAt: Optional[str] = None
    archivedBy: Optional[str] = None
    archivedReason: Optional[str] = None

class AssetOperationResponseModel(BaseModel, extra='ignore'):
    """Response model for asset operations (update, archive, unarchive, delete)"""
    success: bool
    message: str
    assetId: str
    operation: Literal["archive", "unarchive", "delete", "update"]
    timestamp: str

######################## Asset Versions API Models ##########################
class AssetFileVersionItemModel(BaseModel, extra='ignore'):
    """Model for a file in an asset version"""
    relativeKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    versionId: str = Field(min_length=1, max_length=MAX_FREE_TEXT_LENGTH)  # S3 version ID
    isArchived: bool = False

    @validator('relativeKey')
    def validate_relative_key(cls, v):
        v = validate_asset_file_path('relativeKey', v)
        # The version stores the path without its leading slash (#1795), so a path made only of
        # slashes names no file it could store.
        if not v.lstrip('/'):
            message = "relativeKey must name a file"
            logger.error(message)
            raise ValueError(message)
        # Exactly one leading slash marks a path, so '//x' names the key with an empty segment after
        # the asset's location ('{location}/x'), which the version handler resolves by the same rule
        # (common.assetLocations.object_key_for_path) and stores as '//x' (#1977).
        return v

class CreateAssetVersionRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a new asset version"""
    useLatestFiles: bool = False  # If true, use latest files in S3 bucket
    files: Optional[List[AssetFileVersionItemModel]] = Field(
        None, max_items=MAX_FILES_PER_ASSET_VERSION_REQUEST)  # List of files and their S3 versions
    comment: str = Field(min_length=1, max_length=256)  # Required comment for the version
    versionAlias: Optional[str] = Field(None, max_length=64)  # Optional alias for the version

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('comment', pre=True, allow_reuse=True)(trim_name)
    
    # Skipped when a field failed: the field's message is then the one answer, so a refused entry in
    # `files` is not also reported as a missing file list.
    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # If not using latest files, ensure file list is provided
        if not values.get('useLatestFiles') and (not values.get('files') or len(values.get('files')) == 0):
            message = "Either useLatestFiles must be true or a list of files must be provided"
            logger.error(message)
            raise ValueError(message)
            
        # If using latest files, file list should be empty
        if values.get('useLatestFiles') and values.get('files') and len(values.get('files')) > 0:
            message = "When useLatestFiles is true, files list should not be provided"
            logger.error(message)
            raise ValueError(message)
            
        # Check for duplicate keys if files provided. '/a.txt' and 'a.txt' name one file, which the
        # version stores once (#1795); exactly one leading '/' marks a path, so '//a.txt' names another.
        if values.get('files'):
            keys = [file.relativeKey[1:] if file.relativeKey.startswith('/') else file.relativeKey
                    for file in values.get('files')]
            if len(keys) != len(set(keys)):
                message = "Duplicate relative keys are not allowed"
                logger.error(message)
                raise ValueError(message)
                
        return values

class RevertAssetVersionRequestModel(BaseModel, extra='ignore'):
    """Request model for reverting to a previous asset version"""
    assetVersionId: str = Field(min_length=1)  # The version ID to revert to
    comment: str = Field(min_length=1, max_length=256)  # comment for the new version
    revertMetadata: Optional[bool] = Field(default=False)  # Whether to revert metadata/attributes as well

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('comment', pre=True, allow_reuse=True)(trim_name)

class UpdateAssetVersionRequestModel(BaseModel, extra='ignore'):
    """Request model for updating an asset version (comment and/or alias).

    - comment: If provided, must be a non-empty string (1-1024 chars).
    - versionAlias: If provided, can be empty string (to clear alias) or up to 64 chars.
    - At least one of comment or versionAlias must be present in the request.
    """
    comment: Optional[str] = Field(None, min_length=1, max_length=1024)
    versionAlias: Optional[str] = Field(None, max_length=64)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('comment', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        comment = values.get('comment')
        version_alias = values.get('versionAlias')

        # Ensure at least one field is provided for update
        if comment is None and version_alias is None:
            raise ValueError("At least one of 'comment' or 'versionAlias' must be provided")

        # Strip whitespace from versionAlias if provided (allow empty string to clear)
        if version_alias is not None:
            values['versionAlias'] = version_alias.strip()

        return values

class GetAssetVersionRequestModel(BaseModel, extra='ignore'):
    """Request model for getting a specific asset version"""
    assetVersionId: str = Field(min_length=1)  # The version ID to get
    showArchived: Optional[bool] = Field(default=False)  # Also resolve an archived asset

class GetAssetVersionsRequestModel(BaseModel, extra='ignore'):
    """Request model for listing asset versions"""
    maxItems: Optional[int] = Field(default=1000, ge=1, le=MAX_VERSION_LIST_MAX_ITEMS)
    pageSize: Optional[int] = Field(default=1000, ge=1, le=MAX_VERSION_LIST_PAGE_SIZE)
    startingToken: Optional[str] = Field(default=None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    showArchived: Optional[bool] = Field(default=False)

    _parse_show_archived = validator('showArchived', pre=True, allow_reuse=True)(show_archived_model_value)

class AssetVersionFileModel(BaseModel, extra='ignore'):
    """Model for a file in an asset version response"""
    relativeKey: str
    versionId: str
    isPermanentlyDeleted: bool = False  # Whether the file version was permanently deleted
    isLatestVersionArchived: bool = False  # Whether the latest version of this file is archived
    size: Optional[int] = None
    lastModified: Optional[str] = None
    etag: Optional[str] = None

class AssetVersionMetadataItemModel(BaseModel, extra='ignore'):
    """Model for metadata/attribute item in a version"""
    type: Literal["metadata", "attribute"]
    filePath: str  # "/" for asset, "/path/to/file" for files
    metadataKey: str
    metadataValue: str
    metadataValueType: str

class AssetVersionResponseModel(BaseModel, extra='ignore'):
    """Response model for a specific asset version"""
    assetId: str
    assetVersionId: str
    databaseId: Optional[str] = None
    dateCreated: str
    comment: Optional[str] = None
    files: List[AssetVersionFileModel] = []
    createdBy: Optional[str] = None
    versionedMetadata: List[AssetVersionMetadataItemModel] = []

class AssetVersionsListResponseModel(BaseModel, extra='ignore'):
    """Response model for listing asset versions"""
    versions: List[AssetVersionListItemModel] = []  # List of properly typed version items
    NextToken: Optional[str] = None

class AssetVersionOperationResponseModel(BaseModel, extra='ignore'):
    """Response model for asset version operations (create, revert, update, archive, unarchive)"""
    success: bool
    message: str
    assetId: str
    assetVersionId: str
    operation: Literal["create", "revert", "update", "archive", "unarchive"]
    timestamp: str
    skippedFiles: Optional[List[str]] = None  # Files that couldn't be processed

######################## Download Asset API Models ##########################
class DownloadAssetRequestModel(BaseModel, extra='ignore'):
    """Request model for downloading asset files or previews.

    Accepts a single file via `key` or multiple files of the same asset via
    `keys` (bulk presigned URL generation). The two fields are mutually
    exclusive; omitting both downloads the asset's base location.

    Version resolution, per file:
      - `assetVersionId`/`assetVersionIdAlias` (request-level) pins ALL files
        to that asset version snapshot.
      - Otherwise each bulk key may carry its own S3 `versionId` (object form
        `{"key": "/x", "versionId": "abc"}`), independent of other keys.
      - A key with no version (plain string, or object without versionId, or a
        single `key` with no `versionId`) resolves to the latest file version.
    An asset-version pin and per-file versionIds are mutually exclusive.

    An `assetPreview` download serves the preview the asset record stores, so a
    `key` sent with it names nothing: it is dropped unread, and an older client
    that still sends the stored preview key is answered as one that does not.
    """
    downloadType: Literal["assetFile", "assetPreview"]
    key: Optional[str] = Field(None, min_length=1, max_length=MAX_S3_KEY_LENGTH)
    # Bulk: each entry is a relative-path string (latest) or {key, versionId?}.
    # Normalized in the validator to a list of {key, versionId} dicts.
    keys: Optional[List[Any]] = None
    versionId: Optional[str] = None  # For assetFile only, get specific S3 version
    assetVersionId: Optional[str] = None  # Resolve S3 versionId from asset version snapshot
    assetVersionIdAlias: Optional[str] = None  # Resolve via version alias

    @validator('key', pre=True)
    def drop_key_for_asset_preview(cls, v, values):
        # Runs before the field's own checks, so the dropped key is neither parsed nor validated
        if values.get('downloadType') == "assetPreview":
            return None
        return v

    @validator('key')
    def validate_key(cls, v):
        # An absent or null key downloads the asset's base location, so only a
        # supplied path is checked — against the same rules the bulk keys use.
        if v is None:
            return v
        return validate_asset_file_path('key', v)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        download_type = values.get('downloadType')
        version_id = values.get('versionId')
        asset_version_id = values.get('assetVersionId')
        asset_version_id_alias = values.get('assetVersionIdAlias')
        keys = values.get('keys')

        # Count how many version params are set
        version_params = [p for p in [version_id, asset_version_id, asset_version_id_alias] if p]
        if len(version_params) > 1:
            raise ValueError("Only one of versionId, assetVersionId, or assetVersionIdAlias can be specified")

        # Version parameters not allowed for assetPreview downloads
        if download_type == "assetPreview" and version_params:
            raise ValueError("Version parameters are not allowed for assetPreview downloads")

        if keys is not None:
            if download_type == "assetPreview":
                raise ValueError("keys is not allowed for assetPreview downloads")
            if values.get('key'):
                raise ValueError("Only one of key or keys can be specified")
            if version_id:
                raise ValueError("versionId cannot be combined with keys; put the version on "
                                 "each key ({key, versionId}) or use assetVersionId")
            if len(keys) == 0:
                raise ValueError("keys cannot be empty")
            if len(keys) > MAX_KEYS_PER_DOWNLOAD_REQUEST:
                raise ValueError(f"keys cannot contain more than {MAX_KEYS_PER_DOWNLOAD_REQUEST} entries")

            # Normalize entries to {key, versionId} dicts (accept plain strings)
            normalized = []
            key_paths = []
            has_per_file_version = False
            for entry in keys:
                if isinstance(entry, str):
                    normalized.append({'key': entry, 'versionId': None})
                    key_paths.append(entry)
                elif isinstance(entry, dict):
                    entry_key = entry.get('key')
                    entry_version = entry.get('versionId')
                    if not entry_key or not isinstance(entry_key, str):
                        raise ValueError("each keys entry must include a 'key' string")
                    if entry_version is not None and not isinstance(entry_version, str):
                        raise ValueError("versionId in a keys entry must be a string")
                    normalized.append({'key': entry_key, 'versionId': entry_version})
                    key_paths.append(entry_key)
                    if entry_version:
                        has_per_file_version = True
                else:
                    raise ValueError("keys entries must be strings or {key, versionId} objects")

            # Per-file versionIds cannot combine with a whole-set asset version pin
            if has_per_file_version and (asset_version_id or asset_version_id_alias):
                raise ValueError("Per-file versionId in keys cannot be combined with "
                                 "assetVersionId or assetVersionIdAlias")

            (valid, message) = validate({
                'keys': {
                    'value': key_paths,
                    'validator': 'DOWNLOAD_KEY_ARRAY'
                }
            })
            if not valid:
                raise ValueError(message)

            values['keys'] = normalized

        return values

class DownloadAssetFileUrlModel(BaseModel, extra='ignore'):
    """A single file entry in a bulk download response"""
    key: str
    downloadUrl: Optional[str] = None
    versionId: Optional[str] = None
    success: bool = True
    error: Optional[str] = None  # Per-file failure reason (file missing, archived, etc.)

class DownloadAssetResponseModel(BaseModel, extra='ignore'):
    """Response model for asset download.

    Single-file requests populate the top-level downloadUrl/versionId fields.
    Bulk requests (keys) additionally populate `files` with one entry per
    requested key; the top-level downloadUrl carries the first successful URL
    for compatibility with single-URL consumers.
    """
    downloadUrl: str
    expiresIn: int = 86400  # URL expiration in seconds (24 hours)
    downloadType: Literal["assetFile", "assetPreview"]
    versionId: Optional[str] = None
    files: Optional[List[DownloadAssetFileUrlModel]] = None
    message: str = "Download URL generated successfully"

######################## DynamoDB Table Models ##########################
class AssetUploadTableModel(BaseModel, extra='ignore'):
    """Model for the asset upload tracking table"""
    uploadId: str
    assetId: str
    databaseId: str
    uploadType: Literal["assetFile", "assetPreview"]
    createdAt: str  # ISO format timestamp
    expiresAt: int  # TTL for DynamoDB record
    totalFiles: int  # Total number of files in the upload
    totalParts: int  # Total number of parts across all files
    status: str = "initialized"  # Upload status (initialized, completed, failed)
    isExternalUpload: bool = False  # Flag for external uploads
    temporaryPrefix: Optional[str] = None  # Base temporary prefix for external uploads
    UserId: Optional[str] = None  # User ID for rate limiting (matches DynamoDB GSI field name)
    # relativeKeys the upload was initialized with. Completion accepts only these; a record
    # without the attribute predates the binding and is completed without the membership check.
    files: Optional[List[str]] = None
    # "perUpload" (UPLOAD_STAGING_LAYOUT_PER_UPLOAD) when the files stage per upload; a record without
    # it was initialized before per-upload staging, and only such an upload uses the legacy staging key.
    stagingLayout: Optional[str] = None
    
    def to_dict(self):
        """Convert model to dictionary for DynamoDB storage"""
        result = {
            "uploadId": self.uploadId,
            "assetId": self.assetId,
            "databaseId": self.databaseId,
            "uploadType": self.uploadType,
            "createdAt": self.createdAt,
            "expiresAt": self.expiresAt,
            "totalFiles": self.totalFiles,
            "totalParts": self.totalParts,
            "status": self.status,
            "isExternalUpload": self.isExternalUpload
        }
        
        # Add optional fields only if they exist
        if self.temporaryPrefix:
            result["temporaryPrefix"] = self.temporaryPrefix
        if self.UserId:
            result["UserId"] = self.UserId
        if self.files is not None:
            result["files"] = self.files
        if self.stagingLayout:
            result["stagingLayout"] = self.stagingLayout
            
        return result


######################## Download as Zip API Models ##########################
# Request and response models of Download as Zip (handlers/assets/zipDownloadService.py). Error
# text never echoes a caller-supplied value (#1134): a refusal names the field and the rule, not the
# value.

ZIP_MAX_SELECTION_ENTRIES = 1000
ZIP_MAX_RELATIVE_PATH_CHARS = 1024

# An S3 VersionId is URL-safe ([A-Za-z0-9._-], plus the literal "null" on an unversioned object);
# the same charset as models.executions.ExecuteInputFileModel.versionId.
ZIP_VERSION_ID_PATTERN = r"^[A-Za-z0-9._\-]+$"
ZIP_ASSET_VERSION_ID_PATTERN = r"^[A-Za-z0-9._\-]+$"


def _zip_has_control_characters(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


class ZipSelectionEntryModel(BaseModel, extra='ignore'):
    """One requested entry: a file, a folder (path ends with '/'), or the whole asset ('/')."""
    type: Literal["file", "folder", "asset"]
    relativePath: str = Field(..., min_length=1, max_length=ZIP_MAX_RELATIVE_PATH_CHARS)
    versionId: Optional[str] = Field(None, min_length=1, max_length=256, regex=ZIP_VERSION_ID_PATTERN)

    @root_validator(skip_on_failure=True)
    def validate_entry(cls, values):
        path = values.get("relativePath") or ""
        entry_type = values.get("type")
        if not path.startswith("/"):
            raise ValueError("relativePath must be asset-relative and begin with '/'")
        if "\\" in path:
            raise ValueError("relativePath must not contain backslashes")
        if _zip_has_control_characters(path):
            raise ValueError("relativePath must not contain control characters")
        if any(segment in ("..", ".") for segment in path.split("/")):
            raise ValueError("relativePath must not contain '.' or '..' segments")
        if "//" in path:
            raise ValueError("relativePath must not contain empty segments")
        if entry_type == "asset" and path != "/":
            raise ValueError("an asset entry must have relativePath '/'")
        if entry_type == "folder" and (path == "/" or not path.endswith("/")):
            raise ValueError("a folder entry must end with '/' and must not be the asset root")
        if entry_type == "file" and path.endswith("/"):
            raise ValueError("a file entry must not end with '/'")
        if values.get("versionId") and entry_type != "file":
            raise ValueError("versionId is only allowed on file entries")
        return values


class CreateZipDownloadRequestModel(BaseModel, extra='ignore'):
    """POST /database/{databaseId}/assets/{assetId}/download/zip.

    Version pinning: either per-file ``versionId`` on file entries, or ONE asset-version pin
    (``assetVersionId`` or ``assetVersionIdAlias``) that resolves every selected file, folder or the
    whole asset to the file versions recorded in that asset version. The forms are mutually
    exclusive."""
    selection: List[ZipSelectionEntryModel] = Field(..., min_items=1, max_items=ZIP_MAX_SELECTION_ENTRIES)
    assetVersionId: Optional[str] = Field(None, min_length=1, max_length=256,
                                          regex=ZIP_ASSET_VERSION_ID_PATTERN)
    assetVersionIdAlias: Optional[str] = Field(None, min_length=1, max_length=256)
    archiveFormat: Literal["zip", "tar", "tar.gz"] = "zip"
    compression: Literal["store", "deflate"] = "store"
    archiveFileName: Optional[str] = Field(None, min_length=1, max_length=255)

    # The archive name trims its surrounding whitespace before the length check (the sanitizer
    # strips again when it builds the stored name).
    _trim_names = validator("archiveFileName", pre=True, allow_reuse=True)(trim_name)

    @validator("assetVersionIdAlias")
    def validate_alias(cls, v):
        if v is not None and _zip_has_control_characters(v):
            raise ValueError("assetVersionIdAlias must not contain control characters")
        return v

    @validator("archiveFileName")
    def validate_archive_file_name(cls, v):
        if v is not None and _zip_has_control_characters(v):
            raise ValueError("archiveFileName must not contain control characters")
        return v

    @root_validator(skip_on_failure=True)
    def validate_request(cls, values):
        selection = values.get("selection") or []
        if any(e.type == "asset" for e in selection) and len(selection) > 1:
            raise ValueError("a whole-asset selection must be the only entry")
        if values.get("assetVersionId") and values.get("assetVersionIdAlias"):
            raise ValueError("assetVersionId and assetVersionIdAlias are mutually exclusive")
        pinned = bool(values.get("assetVersionId") or values.get("assetVersionIdAlias"))
        if pinned and any(e.versionId for e in selection):
            raise ValueError("per-file versionId cannot be combined with an asset version pin")
        if values.get("compression") == "deflate" and values.get("archiveFormat") != "zip":
            raise ValueError("compression 'deflate' applies to the zip format only")
        # Collapse exact duplicates, keeping the first occurrence.
        seen, unique = set(), []
        for entry in selection:
            marker = (entry.type, entry.relativePath, entry.versionId or "")
            if marker not in seen:
                seen.add(marker)
                unique.append(entry)
        values["selection"] = unique
        return values


class ListZipDownloadsQueryModel(BaseModel, extra='ignore'):
    """Paging of the list routes (VAMS pagination pattern)."""
    maxItems: int = Field(100, ge=1, le=1000)
    pageSize: int = Field(100, ge=1, le=1000)
    startingToken: Optional[str] = Field(None, min_length=1, max_length=4096)


class DeleteZipDownloadQueryModel(BaseModel, extra='ignore'):
    """Query of the DELETE request route. ``intent=cancel`` says the caller means a cancel: a job that
    has already finished is then kept and answered ``ended`` instead of deleted (#1125 D23). Without
    it the route keeps its behaviour (cancel an active job, delete a finished one)."""
    intent: Optional[Literal["cancel"]] = None


class ZipSelectionSummaryModel(BaseModel, extra='ignore'):
    files: int = 0
    folders: int = 0
    wholeAsset: bool = False


class ZipProgressModel(BaseModel, extra='ignore'):
    filesDone: int = 0
    filesTotal: int = 0
    bytesDone: int = 0
    bytesTotal: int = 0


class ZipSelectionPreviewEntryModel(BaseModel, extra='ignore'):
    type: str
    relativePath: str
    versionId: Optional[str] = None


class ZipDownloadJobModel(BaseModel, extra='ignore'):
    """One job as the API returns it (common.zipDownloads.to_job_item)."""
    requestId: str
    databaseId: str
    assetId: str
    assetName: str = ""
    status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
    archiveFormat: str
    compression: str
    archiveFileName: str
    archiveSizeBytes: Optional[int] = None
    selectionSummary: ZipSelectionSummaryModel
    selectionPreview: List[ZipSelectionPreviewEntryModel] = []
    assetVersionId: Optional[str] = None
    progress: ZipProgressModel
    errorMessage: Optional[str] = None
    cancelledBy: Optional[str] = None
    createdAt: str
    startedAt: Optional[str] = None
    completedAt: Optional[str] = None
    expiresAt: str = ""


class ZipDownloadListResponseModel(BaseModel, extra='ignore'):
    Items: List[ZipDownloadJobModel] = []
    NextToken: Optional[str] = None


class ZipDownloadUrlResponseModel(BaseModel, extra='ignore'):
    url: str
    expiresIn: int
    archiveFileName: str
    archiveSizeBytes: Optional[int] = None


class ZipDownloadDeleteResponseModel(BaseModel, extra='ignore'):
    message: str
    # "ended": a cancel of a job that ended before the cancel was recorded (#1125 D22), or a DELETE
    # with intent=cancel of a job that had already finished (#1125 D23). The job is kept with its
    # outcome and nothing is deleted. ``status`` is set only with "ended": the job's final status
    # (SUCCEEDED or FAILED), or "" when the job was removed meanwhile. A cancel of a job that is
    # already CANCELLED answers "cancelled" (a repeated cancel).
    action: Literal["cancelled", "deleted", "ended"]
    status: Optional[str] = None
