# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import List, Optional, Dict, Any, Literal
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from common.validators import validate, trim_name, id_pattern, object_name_pattern, uuid_pattern
from common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS
from common.assetCapabilities import MAX_CAPABILITIES_PER_LIST, validate_capability_id_list
from customLogging.logger import safeLogger

logger = safeLogger()

# Maximum length of a caller-supplied pagination token. Tokens this service issues
# are a base64-encoded DynamoDB LastEvaluatedKey, well under this bound.
MAX_PAGINATION_TOKEN_LENGTH = 4096
# Pagination ceilings: a page must fit the 6 MB Lambda response limit. The database listing
# arrives with pageSize 10000 when the caller asks for none, because the shared pagination
# helper seeds an absent pageSize from its max-items default, so the page-size ceiling sits
# exactly there rather than above it: a lower one refuses a request that asks for no page size.
MAX_LIST_PAGE_SIZE = 10000
MAX_LIST_MAX_ITEMS = 30000

######################## Create Database API Models ##########################
class CreateDatabaseRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a new database"""
    databaseId: str = Field(min_length=4, max_length=63, regex=id_pattern)
    description: str = Field(min_length=4, max_length=256)
    defaultBucketId: str = Field(regex=uuid_pattern)
    restrictMetadataOutsideSchemas: Optional[bool] = False
    restrictFileUploadsToExtensions: Optional[str] = ""
    # The capabilities the database's assets may carry, and the subset a new asset gets when its create
    # request names none. Omitted allowed list: the capabilities that allow themselves on new databases
    # (when the default bucket is eligible); omitted default list: none.
    allowedAssetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)
    defaultAssetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)

    _trim_ids = validator('databaseId', pre=True, allow_reuse=True)(trim_name)
    _validate_capabilities = validator('allowedAssetCapabilities', 'defaultAssetCapabilities',
                                       allow_reuse=True)(validate_capability_id_list)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        """Validate fields that require more scrutiny"""
        logger.info("Validating custom parameters")
        validation_dict = {
            'databaseId': {
                'value': values.get('databaseId'),
                'validator': 'ID'
            },
            'description': {
                'value': values.get('description'),
                'validator': 'STRING_256'
            },
            'defaultBucketId': {
                'value': values.get('defaultBucketId'),
                'validator': 'UUID'
            }
        }
        
        # Validate restrictFileUploadsToExtensions if provided
        if values.get('restrictFileUploadsToExtensions'):
            validation_dict['restrictFileUploadsToExtensions'] = {
                'value': values.get('restrictFileUploadsToExtensions'),
                'validator': 'STRING_256',
                'optional': True
            }
            
            # Additional validation for extension list format
            extensions_str = values.get('restrictFileUploadsToExtensions').strip()
            if extensions_str:  # Only validate if not empty
                # Split by comma and validate each extension
                extensions = [ext.strip() for ext in extensions_str.split(',')]
                for ext in extensions:
                    if not ext:
                        raise ValueError("Extension list contains empty values")
                    if ext.lower() == ".all":
                        continue  # .all is a special bypass value
                    if not ext.startswith('.'):
                        raise ValueError("Each extension must start with a dot (e.g., '.pdf')")
                    if len(ext) < 2:
                        raise ValueError("Each extension must have at least one character after the dot")
                    # Letters, digits, '_' (.x_t) and '.' (a multi-part extension such as .tar.gz)
                    if not all(c.isalnum() or c in '._' for c in ext):
                        raise ValueError("Extensions may contain only letters, digits, underscores, and dots")
            
        (valid, message) = validate(validation_dict)
        if not valid:
            logger.error(message)
            raise ValueError(message)

        # Reserved S3 keywords cannot be used as a databaseId: the ID becomes a path
        # segment inside asset buckets and would collide with system-reserved folders.
        database_id = values.get('databaseId')
        if isinstance(database_id, str) and database_id.strip().lower() in RESERVED_S3_PREFIX_FOLDERS:
            raise ValueError("databaseId is invalid. It matches a reserved keyword and cannot be used.")

        # "GLOBAL" is the reserved scope sentinel for database-specific tags/tag types
        # (a global tag has databaseId == "GLOBAL"). A database literally named GLOBAL
        # would collide with that sentinel, so it is not allowed as a databaseId.
        if isinstance(database_id, str) and database_id.strip().upper() == "GLOBAL":
            raise ValueError("databaseId is invalid. 'GLOBAL' is a reserved keyword and cannot be used.")

        return values

class CreateDatabaseResponseModel(BaseModel, extra='ignore'):
    """Response model for creating a new database"""
    databaseId: str
    message: str
    # The lists the new database stores (the request's, or the defaults applied when it named none).
    allowedAssetCapabilities: List[str] = []
    defaultAssetCapabilities: List[str] = []

######################## Database Service API Models ##########################
class GetDatabaseResponseModel(BaseModel, extra='ignore'):
    """Response model for getting a single database"""
    databaseId: str
    description: str
    dateCreated: Optional[str] = None
    assetCount: Optional[int] = None
    defaultBucketId: Optional[str] = None
    bucketName: Optional[str] = None  # Bucket name from S3 asset buckets table
    baseAssetsPrefix: Optional[str] = None  # Base prefix from S3 asset buckets table
    # "active", or "disconnected" when the registration of the database's bucket left the configuration.
    # Absent when the database has no bucket or the row could not be read.
    bucketStatus: Optional[str] = None
    # The folder layout of the database's bucket registration (`{assetId}` or `{databaseId}/{assetId}`; a row
    # that stores none reads `{assetId}`), as the bucket listing answers it. Absent (null) when the database has
    # no bucket or the row could not be read.
    bucketLayout: Optional[str] = None
    restrictMetadataOutsideSchemas: Optional[bool] = False
    restrictFileUploadsToExtensions: Optional[str] = ""
    # The database's compliance schema binding (written by the compliance binding service); both
    # are absent on a database with no binding.
    complianceSchemaName: Optional[str] = None
    complianceAutoEval: Optional[bool] = None
    # The capabilities the database's assets may carry and the subset a new asset gets when its create
    # request names none. A record written before the lists existed reads as two empty lists.
    allowedAssetCapabilities: List[str] = []
    defaultAssetCapabilities: List[str] = []

class GetDatabasesRequestModel(BaseModel, extra='ignore'):
    """Request model for listing databases"""
    maxItems: Optional[int] = Field(default=30000, ge=1, le=MAX_LIST_MAX_ITEMS)
    pageSize: Optional[int] = Field(default=3000, ge=1, le=MAX_LIST_PAGE_SIZE)
    startingToken: Optional[str] = Field(default=None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    showDeleted: Optional[bool] = False

class GetDatabasesResponseModel(BaseModel, extra='ignore'):
    """Response model for listing databases"""
    Items: List[GetDatabaseResponseModel]
    NextToken: Optional[str] = None

class UpdateDatabaseRequestModel(BaseModel, extra='ignore'):
    """Request model for updating a database"""
    description: Optional[str] = Field(None, min_length=4, max_length=256)
    defaultBucketId: Optional[str] = Field(None, regex=uuid_pattern)
    restrictMetadataOutsideSchemas: Optional[bool] = None
    restrictFileUploadsToExtensions: Optional[str] = None
    allowedAssetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)
    defaultAssetCapabilities: Optional[List[str]] = Field(None, max_items=MAX_CAPABILITIES_PER_LIST)

    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)
    _validate_capabilities = validator('allowedAssetCapabilities', 'defaultAssetCapabilities',
                                       allow_reuse=True)(validate_capability_id_list)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        """Validate fields that require more scrutiny"""
        logger.info("Validating update parameters")
        
        # Ensure at least one field is provided for update
        if not any(values.get(field) is not None for field in ['description', 'defaultBucketId', 'restrictMetadataOutsideSchemas', 'restrictFileUploadsToExtensions', 'allowedAssetCapabilities', 'defaultAssetCapabilities']):
            raise ValueError("At least one field must be provided for update")
        
        validation_dict = {}
        
        # Validate description if provided
        if values.get('description') is not None:
            validation_dict['description'] = {
                'value': values.get('description'),
                'validator': 'STRING_256',
                'optional': True
            }
        
        # Validate defaultBucketId if provided
        if values.get('defaultBucketId') is not None:
            validation_dict['defaultBucketId'] = {
                'value': values.get('defaultBucketId'),
                'validator': 'UUID',
                'optional': True
            }
        
        # Validate restrictFileUploadsToExtensions if provided
        if values.get('restrictFileUploadsToExtensions') is not None:
            validation_dict['restrictFileUploadsToExtensions'] = {
                'value': values.get('restrictFileUploadsToExtensions'),
                'validator': 'STRING_256',
                'optional': True
            }
            
            # Additional validation for extension list format
            extensions_str = values.get('restrictFileUploadsToExtensions')
            if extensions_str and extensions_str.strip():  # Only validate if not empty
                # Split by comma and validate each extension
                extensions = [ext.strip() for ext in extensions_str.split(',')]
                for ext in extensions:
                    if not ext:
                        raise ValueError("Extension list contains empty values")
                    if ext.lower() == ".all":
                        continue  # .all is a special bypass value
                    if not ext.startswith('.'):
                        raise ValueError("Each extension must start with a dot (e.g., '.pdf')")
                    if len(ext) < 2:
                        raise ValueError("Each extension must have at least one character after the dot")
                    # Letters, digits, '_' (.x_t) and '.' (a multi-part extension such as .tar.gz)
                    if not all(c.isalnum() or c in '._' for c in ext):
                        raise ValueError("Extensions may contain only letters, digits, underscores, and dots")
        
        if validation_dict:
            (valid, message) = validate(validation_dict)
            if not valid:
                logger.error(message)
                raise ValueError(message)
        
        return values

class UpdateDatabaseResponseModel(BaseModel, extra='ignore'):
    """Response model for updating a database"""
    success: bool
    message: str
    databaseId: str
    operation: Literal["update"]
    timestamp: str

class DeleteDatabaseResponseModel(BaseModel, extra='ignore'):
    """Response model for deleting a database"""
    message: str
    statusCode: int

######################## Bucket API Models ##########################
class BucketModel(BaseModel, extra='ignore'):
    """Model for S3 bucket configuration"""
    # 4-63 to match id_pattern's own ceiling of 63. A declared max_length of 256 was
    # unreachable -- the regex rejected anything longer first -- so no single bound could be
    # documented correctly.
    bucketId: str = Field(min_length=4, max_length=63, regex=id_pattern)
    bucketName: str = Field(min_length=1, max_length=256)
    baseAssetsPrefix: str = Field(min_length=0, max_length=256)
    # Marks the single bucket that houses all VAMS-managed pipeline data (template config/webform
    # offload and execution-time run I/O under the `pipelines/` prefix). Exactly one bucket carries
    # true. Defaults to false so a row written before the flag existed reads as non-default rather
    # than absent, which keeps a client's boolean check total.
    isDefault: bool = False
    # The bucket's Region and owning account. Clients sign and route per-bucket requests with
    # the Region; both are absent on a row written before they were recorded, which readers treat
    # as the deployment Region and the deployment account.
    bucketRegion: Optional[str] = None
    bucketAccountId: Optional[str] = None
    # Whether S3 Transfer Acceleration is on for the bucket (#1610), as the row records it. A row
    # without the attribute reads as false, so a client's boolean check stays total.
    isAccelerated: bool = False
    # Where the registration came from: "static" (the deployment's configuration; also a row written
    # before the field existed) or "runtime" (added at run time), and its state
    # (common.bucketRegistrations.registration_state): "active", "disconnected" (stored as `retired`), "pending" or "disabled".
    source: str = "static"
    status: str = "active"
    # Set on a second row of the same bucket and prefix (#1899): the bucketId of the row it duplicates.
    # Both ids are one location; a change through either id applies to every row of the location.
    duplicateOfBucketId: Optional[str] = None
    # The folder layout of the registration's new assets (#1979): "{assetId}" or "{databaseId}/{assetId}"; a row
    # written before the field existed is "{assetId}". And bucket sync's direct-write settings: whether a write
    # into a folder no asset owns creates an asset (missing means true), and whether a write under a folder
    # named after a database that does not exist creates that database (missing means false).
    assetLayout: str = "{assetId}"
    autoCreateAssets: bool = True
    autoCreateDatabases: bool = False
    # Bucket sync's fallback database for a direct write it cannot place, and whether it tags the file
    # versions it syncs (a row without the field tags them).
    defaultSyncDatabaseId: Optional[str] = None
    tagSyncedObjects: bool = True
    # The customer managed key the bucket encrypts with, as the registration records it (a run-time
    # registration validates against it); None for SSE-S3 or a row that does not record one.
    bucketKmsKeyArn: Optional[str] = None
    # A run-time registration's own text, and the history of the registration: when a run-time
    # registration created the row (a revive keeps it; None on a row a deployment created), when it was
    # last registered at run time, first enabled, adopted by the deployment configuration and
    # disconnected, and its changes of kind or state (newest first, at most 10, the changes the history
    # line does not name dropped first: common.bucketRegistrations.trimmed_transitions; `by` is
    # `deployment` or a user id).
    description: Optional[str] = None
    createdAt: Optional[str] = None
    registeredAt: Optional[str] = None
    activatedAt: Optional[str] = None
    adoptedAt: Optional[str] = None
    retiredAt: Optional[str] = None
    transitions: List[Dict[str, Any]] = []
    # What a delete of a run-time registration does: "remove" (never active: its rows go) or "disconnect"
    # (it was active: its rows stay); None for a configuration row or a disconnected one.
    deleteAction: Optional[str] = None
    # The caller's allowed actions on the registration, `update`, `validate`, `accessPolicy` and `delete`
    # (common.bucketRegistrations.bucket_row_permissions), from GET /buckets and the {bucketId} routes; None
    # on other answers. A plain map, as the compliance listings answer theirs (`validate` is a BaseModel
    # attribute, so it cannot be a field name). Advisory: the routes still decide each call.
    permissions: Optional[Dict[str, bool]] = None

class GetBucketsRequestModel(BaseModel, extra='ignore'):
    """Request model for listing buckets"""
    maxItems: Optional[int] = Field(default=30000, ge=1, le=MAX_LIST_MAX_ITEMS)
    pageSize: Optional[int] = Field(default=3000, ge=1, le=MAX_LIST_PAGE_SIZE)
    startingToken: Optional[str] = Field(default=None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    # Also list the registrations that left the configuration, with status "disconnected" (each under the
    # same per-row bucket authorization check). The default listing offers active registrations only.
    showDisconnected: bool = False
    # Also list every registration that is not active: disconnected ones and run-time ones that are
    # pending or disabled (a superset of showDisconnected), each under the same per-row check.
    showInactive: bool = False

class GetBucketsResponseModel(BaseModel, extra='ignore'):
    """Response model for listing buckets"""
    Items: List[BucketModel]
    NextToken: Optional[str] = None
