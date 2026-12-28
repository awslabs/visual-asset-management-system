# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request and response models of the asset bucket registration routes (handlers/buckets/bucketService.py).

The routes exist only when ``app.assetBuckets.runtimeRegistration.enabled`` is true. Every value a caller
sends is checked here against an allowlist before it reaches DynamoDB, an S3 call or, later, a bucket
policy or an event rule pattern: a bucket name S3 accepts and VAMS can address virtual-hosted over TLS,
a prefix of S3's safe characters with no wildcard, a Region name, a KMS key ARN and a database id.
"""

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from common.validators import id_pattern, trim_name
from common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS
from models.databases import BucketModel

# A bucket name VAMS registers at run time: 3-63 lower-case letters, digits and hyphens, starting and
# ending with a letter or digit. No dots, so a virtual-hosted presigned URL stays on the wildcard TLS
# certificate. Names S3 reserves for access points and directory buckets are refused by suffix below.
BUCKET_NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$"
_RESERVED_BUCKET_NAME_PREFIXES = ("xn--", "sthree-", "amzn-s3-demo-")
_RESERVED_BUCKET_NAME_SUFFIXES = ("-s3alias", "--ol-s3", "--x-s3", "--table-s3")

# An AWS Region name (the same shape config.ts AWS_REGION_NAME_PATTERN accepts).
REGION_PATTERN = r"^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$"

# A prefix of S3's safe characters, without '*' (a prefix becomes part of a policy resource and an
# s3:prefix condition, where '*' and '?' are wildcards and '$' starts a policy variable).
_PREFIX_CHARACTERS = re.compile(r"^[A-Za-z0-9!_.'()/-]*$")
MAX_PREFIX_LENGTH = 256

# A KMS key ARN. The handler also requires the deployment partition, the bucket's Region and the
# deployment account.
KMS_KEY_ARN_PATTERN = (r"^arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:key/"
                       r"(mrk-[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")

# A registration id: a uuid (the populator and this service both mint uuid4 ids).
BUCKET_ID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

ASSET_LAYOUT_VALUES = ("{assetId}", "{databaseId}/{assetId}")

MAX_DESCRIPTION_LENGTH = 256


# A description holds no C0 or C1 control character (nor DEL), so no terminal escape reaches a CLI that prints
# it; one fixed refusal for every such character.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MSG_DESCRIPTION_CONTROL_CHARACTERS = "description cannot contain control characters"


def description_without_control_characters(value: Optional[str]) -> Optional[str]:
    """The description as it is, or a refusal when it holds a control character."""
    if isinstance(value, str) and _CONTROL_CHARACTERS.search(value):
        raise ValueError(MSG_DESCRIPTION_CONTROL_CHARACTERS)
    return value


def bucket_name_refusal(name: str) -> Optional[str]:
    """The fixed reason a bucket name cannot be registered, or None."""
    if not re.match(BUCKET_NAME_PATTERN, name or ""):
        return ("bucketName must be 3-63 lower-case letters, digits and hyphens, starting and ending with a "
                "letter or digit (no dots)")
    if name.startswith(_RESERVED_BUCKET_NAME_PREFIXES) or name.endswith(_RESERVED_BUCKET_NAME_SUFFIXES):
        return "bucketName uses a prefix or suffix S3 reserves"
    return None


def prefix_refusal(prefix: str) -> Optional[str]:
    """The fixed reason a registration prefix cannot be registered, or None. '/' (or empty) is the
    bucket root."""
    value = prefix or ""
    if len(value) > MAX_PREFIX_LENGTH:
        return f"baseAssetsPrefix must be at most {MAX_PREFIX_LENGTH} characters"
    if not _PREFIX_CHARACTERS.match(value):
        return ("baseAssetsPrefix may contain only letters, digits, '/', '!', '-', '_', '.', \"'\", '(' and ')'")
    segments = [segment for segment in value.strip("/").split("/")] if value.strip("/") else []
    if any(segment == "" for segment in segments):
        return "baseAssetsPrefix cannot contain an empty folder ('//')"
    if any(segment in (".", "..") for segment in segments):
        return "baseAssetsPrefix cannot contain '.' or '..' folders"
    if segments and segments[0].lower() in RESERVED_S3_PREFIX_FOLDERS:
        return "baseAssetsPrefix cannot start with a folder name VAMS reserves"
    return None


class BucketValidationCheckModel(BaseModel, extra='ignore'):
    check: str
    result: str
    reason: Optional[str] = None


class BucketValidationModel(BaseModel, extra='ignore'):
    """The latest validation of a registration. `current` is false when the registration's settings
    changed after the run, so the run no longer enables it."""
    runId: str
    state: str
    startedAt: Optional[str] = None
    finishedAt: Optional[str] = None
    current: bool = False
    checks: List[BucketValidationCheckModel] = []


class BucketDetailModel(BucketModel, extra='ignore'):
    """One registration (`GET /buckets/{bucketId}` and the write routes' answers): the listing fields
    and the latest validation."""
    validation: Optional[BucketValidationModel] = None


class RegisterBucketRequestModel(BaseModel, extra='ignore'):
    """POST /buckets/register: a bucket and prefix of this account to register at run time."""
    bucketName: str = Field(min_length=3, max_length=63)
    # '/' (the default) registers the bucket root.
    baseAssetsPrefix: str = Field(default="/", max_length=MAX_PREFIX_LENGTH)
    bucketRegion: str = Field(min_length=1, max_length=32, regex=REGION_PATTERN)
    # Bucket sync's fallback database for a direct write it cannot place (required for a run-time bucket).
    defaultSyncDatabaseId: str = Field(min_length=3, max_length=63, regex=id_pattern)
    bucketKmsKeyArn: Optional[str] = Field(default=None, max_length=2048, regex=KMS_KEY_ARN_PATTERN)
    # Unset takes the default for a new registration ({databaseId}/{assetId}); a revived registration keeps
    # its stored layout.
    assetLayout: Optional[Literal["{assetId}", "{databaseId}/{assetId}"]] = None
    autoCreateAssets: bool = True
    autoCreateDatabases: bool = False
    tagSyncedObjects: bool = True
    description: Optional[str] = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)

    _trim_ids = validator('bucketName', 'defaultSyncDatabaseId', 'bucketRegion', pre=True,
                          allow_reuse=True)(trim_name)
    # Free-form caller text trims its surrounding whitespace before the length check.
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)
    _plain_text = validator('description', allow_reuse=True)(description_without_control_characters)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        refusal = bucket_name_refusal(values.get("bucketName"))
        if refusal:
            raise ValueError(refusal)
        refusal = prefix_refusal(values.get("baseAssetsPrefix") or "/")
        if refusal:
            raise ValueError(refusal)
        if values.get("defaultSyncDatabaseId", "").lower() in RESERVED_S3_PREFIX_FOLDERS:
            raise ValueError("defaultSyncDatabaseId cannot be a folder name VAMS reserves")
        return values


class UpdateBucketRequestModel(BaseModel, extra='ignore'):
    """PUT /buckets/{bucketId}: enable, disable or change a run-time registration. The bucket name, prefix,
    Region and layout never change; sending a different value for one is refused."""
    status: Optional[Literal["active", "disabled"]] = None
    defaultSyncDatabaseId: Optional[str] = Field(default=None, min_length=3, max_length=63, regex=id_pattern)
    autoCreateAssets: Optional[bool] = None
    autoCreateDatabases: Optional[bool] = None
    tagSyncedObjects: Optional[bool] = None
    description: Optional[str] = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    # A changed key sets the registration back to pending; an empty string removes the key.
    bucketKmsKeyArn: Optional[str] = Field(default=None, max_length=2048)
    bucketName: Optional[str] = None
    baseAssetsPrefix: Optional[str] = None
    bucketRegion: Optional[str] = None
    assetLayout: Optional[str] = None

    _trim_ids = validator('defaultSyncDatabaseId', 'bucketName', 'bucketRegion', pre=True,
                          allow_reuse=True)(trim_name)
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)
    _plain_text = validator('description', allow_reuse=True)(description_without_control_characters)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        kms_key = values.get("bucketKmsKeyArn")
        if kms_key not in (None, "") and not re.match(KMS_KEY_ARN_PATTERN, kms_key):
            raise ValueError("bucketKmsKeyArn must be a KMS key ARN")
        changeable = ("status", "defaultSyncDatabaseId", "autoCreateAssets", "autoCreateDatabases",
                      "tagSyncedObjects", "description", "bucketKmsKeyArn")
        if all(values.get(name) is None for name in changeable):
            raise ValueError("Nothing to change")
        database_id = values.get("defaultSyncDatabaseId")
        if database_id is not None and database_id.lower() in RESERVED_S3_PREFIX_FOLDERS:
            raise ValueError("defaultSyncDatabaseId cannot be a folder name VAMS reserves")
        return values


class BucketEventBridgeStepModel(BaseModel, extra='ignore'):
    # The entry to add to the bucket's notification configuration: {"EventBridgeConfiguration": {}}.
    notificationConfigurationEntry: Dict[str, Any]
    steps: List[str] = []


class BucketCorsStepModel(BaseModel, extra='ignore'):
    # The rule to add to the bucket's CORS rules; None when the deployment has no web app.
    corsRule: Optional[Dict[str, Any]] = None
    steps: List[str] = []


class BucketAccessPolicyModel(BaseModel, extra='ignore'):
    """`GET /buckets/{bucketId}/accessPolicy` (and `accessPolicy` of the register answer): what the bucket's
    administrator applies so this deployment's roles reach the registration (common/bucketAccessPolicy.py)."""
    bucketId: str
    bucketName: str
    baseAssetsPrefix: str
    bucketRegion: str
    # Every generated statement id starts with this, so the statements can be merged and found again.
    statementIdPrefix: str
    bucketPolicy: Dict[str, Any]
    bucketPolicyStatementIds: List[str] = []
    # The compact size of the generated policy, the S3 limit, and whether it fits on its own.
    bucketPolicySizeBytes: int
    bucketPolicySizeLimitBytes: int
    bucketPolicyFits: bool
    bucketPolicySteps: List[str] = []
    # For a registration with bucketKmsKeyArn; [] without one.
    keyPolicyStatements: List[Dict[str, Any]] = []
    keyPolicySteps: List[str] = []
    eventBridge: BucketEventBridgeStepModel
    cors: BucketCorsStepModel
    notes: List[str] = []


class RegisterBucketResponseModel(BaseModel, extra='ignore'):
    message: str
    # True when the request brought back a removed or deleted registration of the same location, with
    # its bucketId, layout, databases and assets.
    revived: bool = False
    bucket: BucketDetailModel
    nextSteps: List[str] = []
    # The bucket policy, key-policy statements, EventBridge step and CORS rule for the registration (also
    # GET /buckets/{bucketId}/accessPolicy); None when they cannot be generated, and nextSteps names the route.
    accessPolicy: Optional[BucketAccessPolicyModel] = None


class UpdateBucketResponseModel(BaseModel, extra='ignore'):
    message: str
    bucket: BucketDetailModel


class DeleteBucketResponseModel(BaseModel, extra='ignore'):
    message: str
    bucketId: str
    # `removed`: a registration that was never active is gone. `disconnected`: one that was active is kept
    # as disconnected, so its databases and assets still resolve.
    action: Literal["removed", "disconnected"]


class ValidateBucketResponseModel(BaseModel, extra='ignore'):
    message: str
    bucketId: str
    runId: str
