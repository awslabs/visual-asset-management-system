# Backend Development

This guide covers development patterns for the VAMS Python Lambda backend, including handler structure, Pydantic model definitions, two-tier authorization, Amazon DynamoDB access patterns, and error handling.

## Technology Stack

| Component     | Details                                              |
| ------------- | ---------------------------------------------------- |
| Runtime       | Python 3.12 (AWS Lambda)                             |
| Validation    | Pydantic v1 only, via `aws-lambda-powertools`        |
| Authorization | Casbin ABAC/RBAC with Amazon DynamoDB policy storage |
| AWS SDK       | boto3                                                |
| Search        | OpenSearch (`opensearch-py`)                         |
| Logging       | AWS Lambda Powertools Logger with custom redaction   |
| Testing       | pytest, moto                                         |

Exact versions are pinned in `backend/requirements.txt` and `backend/requirements-dev.txt`, which are exported from `backend/uv.lock`. Install with `pip install -r requirements.txt` rather than pinning packages by hand.

### Python Library Requirements

Backend library requirements follow the uv rules in [Managing Python Dependencies](setup.md#managing-python-dependencies):

-   Declare a library in the `pyproject.toml` of the project that ships it: `backend/lambdaLayers/base/` for packages every handler imports, the authorizer layer for the authorizer, or a pipeline's own layer or container. A handler never installs a package of its own.
-   Pin direct dependencies exactly where the Lambda runtime must not move (the AWS SDK, Pydantic v1, Casbin, Powertools), and keep `requires-python` at the runtime's Python (3.12 for layers; the backend test project uses 3.13).
-   After any change run `uv lock` and the export command in the requirements file's header, and commit `pyproject.toml`, `uv.lock` and the export together. A package shared by `backend/` and the base layer moves in both in the same change.
-   Prefer a release that is at least seven days old (`exclude-newer`), and list every version change in the pull request.
-   The `python-dependency-audit` CI job must pass: fix an advisory by moving the package, and allowlist it only with a reason and a review date.

:::warning[Pydantic v1 Only]
VAMS uses Pydantic **v1** (1.10.x). Never use Pydantic v2 syntax (`model_validator`, `model_dump`, `ConfigDict`). Import `BaseModel` from `aws_lambda_powertools.utilities.parser`, not from `pydantic` directly. Violations cause import failures in Lambda.
:::

## Project Structure

```
backend/
  backend/
    common/                          # Shared utilities
      constants.py                   # ABAC policy, allowed values, file blocklists (core + add-on + custom)
      addonConstants.py              # Add-on object types, constraint fields and blocklist entries
      addonApiRoutes.py              # Add-on API routes
      addonResourceNames.py          # Add-on SSM resource-name keys (AddonResourceKeys)
      downloadEligibility.py         # Checks a file passes before its content is handed out (asset, key, version pin, blocklist)
      dynamodb.py                    # DynamoDB helpers (to_update_expr, get_asset_object_from_id)
      validators.py                  # Input validation regex patterns and validate() dispatcher
      s3.py                          # S3 file validation (extension + MIME type checks)
      s3MetadataKeys.py              # Canonical S3 object user-metadata keys (assetid, vams-*)
      s3PathPatterns.py              # Reserved S3 prefixes, preview file pattern, preview extensions
      dynamoDbMetadataKeys.py        # Special DynamoDB metadata keys and internal field prefixes
    customLogging/
      auditLogging.py                # CloudWatch audit logging (9 event types)
      logger.py                      # safeLogger wrapper with sensitive data redaction
    custom/                          # FORK EXTENSION POINT: routes, resource names, constants (shipped empty)
    handlers/                        # Lambda handlers (one folder per domain)
      addon/                         # Add-on handlers (Physna, Garnet, Miris)
      assets/assetService.py         # Gold standard handler
      auth/                          # Auth handlers (authorizer, constraints, cognito)
      authz/__init__.py              # Casbin ABAC/RBAC enforcer (CasbinEnforcer)
      custom/                        # FORK EXTENSION POINT: a fork's handlers
      databases/                     # Database CRUD
      metadata/                      # Metadata CRUD
      pipelines/                     # Pipeline management
      workflows/                     # Step Functions workflow management
      ...                            # Additional handler domains
    models/                          # Pydantic v1 models
      addon/                         # Add-on models (physnaViewer.py, miris.py)
      assetsV3.py                    # Gold standard model file
      common.py                      # Response helpers, error functions
      custom/                        # FORK EXTENSION POINT: a fork's models
      pipelines.py                   # Pipeline models
      workflows.py                   # Workflow models
      ...                            # Domain-specific models
  tests/                             # Test suite
    mocks/                           # Mock modules replacing real imports
```

## Gold Standard Handler Pattern

Every new Lambda handler must follow the structure demonstrated in `backend/backend/handlers/assets/assetService.py`. The pattern consists of five layers.

### 1. Module-Level Setup

Set up imports, AWS clients, logger, and environment variables at the module level. This code executes once during Lambda cold start.

```python
import os
import boto3
import json
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from models.common import (
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse
)
from models.yourDomain import YourRequestModel
from common.resourceNames import ResourceKeys, get_table_name

# Configure AWS clients with retry configuration
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
dynamodb_client = boto3.client('dynamodb', config=retry_config)
logger = safeLogger(service_name="YourServiceName")

claims_and_roles = {}

try:
    your_table_name = get_table_name(ResourceKeys.YOUR_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading environment variables")
    raise e

your_table = dynamodb.Table(your_table_name)
```

:::note[Resource Name Resolution]
DynamoDB table, S3 bucket, and audit log group names are resolved at module level inside a `try/except` block through `common.resourceNames` (`get_table_name`, `get_bucket_name`, `get_log_group_name` with a `ResourceKeys` constant). The resolver checks a legacy environment-variable override first, then a cached batched AWS Systems Manager Parameter Store lookup under the deployment's `VAMS_RESOURCE_PARAM_PREFIX`. Non-resource configuration (function names, queue URLs, feature flags) still comes from `os.environ` at module level. Never resolve names inside handler functions.
:::

### 2. Lambda Handler Entry Point

The entry point extracts claims, performs API-level authorization, and routes to method handlers.

```python
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles
    claims_and_roles = request_to_claims(event)

    try:
        method = event['requestContext']['http']['method']

        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        if method == 'GET':
            return handle_get(event)
        elif method == 'PUT':
            return handle_put(event)
        elif method == 'DELETE':
            return handle_delete(event)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
```

### 3. Method Handlers

Route HTTP methods to specific business logic functions based on the request path.

```python
def handle_get(event):
    path = event['requestContext']['http']['path']
    query_params = event.get('queryStringParameters', {}) or {}

    if '/items/' in path:
        item_id = path.split('/items/')[-1]
        return get_single_item(event, item_id)
    else:
        return get_all_items(event, query_params)
```

### 4. Business Logic Functions

Each business logic function follows a four-step pattern: validate, query, authorize, respond.

```python
def get_single_item(event, item_id):
    # Step 1: Validate input parameters
    (valid, message) = validate({
        'itemId': {'value': item_id, 'validator': 'ID'}
    })
    if not valid:
        return validation_error(body={'message': message}, event=event)

    # Step 2: Query DynamoDB
    response = your_table.get_item(Key={'itemId': item_id})
    item = response.get('Item')
    if not item:
        return general_error(body={'message': 'Item not found'}, event=event)

    # Step 3: Object-level authorization
    item['object__type'] = 'yourObjectType'
    casbin_enforcer = CasbinEnforcer(claims_and_roles)
    if not casbin_enforcer.enforce(item, "GET"):
        return authorization_error()

    # Step 4: Return response
    return success(body=item)
```

### 5. Error Handling Hierarchy

| Exception                                                        | Response Function                                                                             | HTTP Status        |
| ---------------------------------------------------------------- | --------------------------------------------------------------------------------------------- | ------------------ |
| `ValidationError` (Pydantic)                                     | `validation_error()`                                                                          | 400                |
| `VAMSGeneralErrorResponse`                                       | `general_error()`                                                                             | 400                |
| `VAMSAuthorizationDeniedResponse` (object-level refusal)         | `authorization_error()` on a route that catches it before `VAMSGeneralErrorResponse`          | 403; 400 elsewhere |
| `VAMSAssetNotFoundResponse` (missing asset, after authorization) | `general_error(status_code=404)` on a route that catches it before `VAMSGeneralErrorResponse` | 404; 400 elsewhere |
| Authorization failure                                            | `authorization_error()`                                                                       | 403                |
| `Exception` (catch-all)                                          | `internal_error()`                                                                            | 500                |

All response functions accept an optional `event=` parameter for audit logging. Always pass the event when available.

## Two-Tier Authorization

VAMS enforces authorization at two levels. Both levels must allow access for a request to succeed.

### Tier 1: API-Level Authorization

Controls which API routes a role can access. Performed in the `lambda_handler` using `enforceAPI()`.

```python
casbin_enforcer = CasbinEnforcer(claims_and_roles)
if not casbin_enforcer.enforceAPI(event):
    return authorization_error()
```

### Tier 2: Object-Level Authorization

Controls which specific data entities a role can access. Performed in business logic functions using `enforce(obj, act)`, where `obj` is the entity dictionary and `act` is the HTTP method the caller must be allowed to perform on it (`GET`, `POST`, `PUT`, `DELETE`).

```python
# MUST annotate the object type before calling enforce()
item['object__type'] = 'asset'
casbin_enforcer = CasbinEnforcer(claims_and_roles)
if not casbin_enforcer.enforce(item, "GET"):
    return authorization_error()
```

Only `enforceAPI()` takes the Lambda event; `enforce()` never does. Passing the event as the first argument evaluates an object with no constraint fields and denies every request.

:::warning[Object Type Annotation]
You must add `object__type` to the item dictionary before calling `enforce()`. Valid object types are the `ALLOWED_CONSTRAINT_OBJECT_TYPES` in `common/constants.py`: the core types `database`, `asset`, `api`, `web`, `tag`, `tagType`, `role`, `userRole`, `pipeline`, `workflow`, `metadataSchema`, `complianceSchema`, `complianceEvaluation`, `complianceCascade`, `complianceBinding`, `auditLog` and `bucket`, plus any type a deployment registers as an extension object type in `common/addonConstants.py` or `custom/customConstants.py` (see [Permission object types](customizing-vams.md#permission-object-types)). There is no `apiKey` object type; API-key access is governed by the API-tier route constraints.
:::

### Key Authorization Concepts

-   **CasbinEnforcer** uses a 60-second policy cache TTL per user
-   Each `enforce()` evaluates only the policy lines for the object's `object__type`; lines for other object types cannot match it and are not evaluated
-   Policy is stored in Amazon DynamoDB (`ConstraintsStorageTable`)
-   Claims are extracted via `request_to_claims(event)` which returns user tokens, roles, MFA status, and how the caller authenticated: `authMethod` (`AUTH_METHOD_API_KEY`, `"apiKey"`, for an API key, otherwise `AUTH_METHOD_JWT`, `"jwt"`) and `apiKeyId` (the key's ID for an API-key caller, otherwise `None`). A handler that issues a credential compares `authMethod` with `AUTH_METHOD_API_KEY` from `handlers.auth`, never a bare string, to refuse a caller that authenticated with an API key
-   Roles with `mfaRequired=True` are only active when `mfaEnabled=True` in claims

## Pydantic v1 Model Patterns

Reference file: `backend/backend/models/assetsV3.py`

### Correct Model Definition

```python
from typing import Dict, List, Optional
from pydantic import Field
from aws_lambda_powertools.utilities.parser import (
    BaseModel, root_validator, validator, ValidationError
)
from common.validators import validate, trim_name, id_pattern, object_name_pattern

class CreateItemRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a new item"""
    databaseId: str = Field(
        min_length=4, max_length=63,
        regex=id_pattern
    )
    itemName: str = Field(
        min_length=1, max_length=256,
        regex=object_name_pattern
    )
    description: str = Field(min_length=4, max_length=256)
    tags: Optional[list[str]] = []

    _trim_names = validator('databaseId', 'itemName', pre=True, allow_reuse=True)(trim_name)
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        (valid, message) = validate({
            'tags': {
                'value': values.get('tags'),
                'validator': 'STRING_256_ARRAY',
                'optional': True
            }
        })
        if not valid:
            raise ValueError(message)
        return values
```

### Common Mistakes to Avoid

```python
# WRONG: Importing from pydantic directly
from pydantic import BaseModel

# WRONG: Using Pydantic v2 syntax
class MyModel(BaseModel):
    model_config = ConfigDict(extra='ignore')    # v2 syntax

# WRONG: Missing extra='ignore'
class MyModel(BaseModel):
    pass

# WRONG: Using model_validate or model_dump (v2)
item = MyModel.model_validate(data)
data = item.model_dump()

# CORRECT alternatives:
from aws_lambda_powertools.utilities.parser import parse
item = parse(body, model=MyModel)
data = item.dict()
```

### Parsing Request Bodies

```python
from aws_lambda_powertools.utilities.parser import parse

body = json.loads(event.get('body', '{}'))
request = parse(body, model=CreateItemRequestModel)
```

## Amazon DynamoDB Patterns

### Table Initialization

```python
# Module-level: resource API for high-level operations
from common.resourceNames import ResourceKeys, get_table_name

dynamodb = boto3.resource('dynamodb', config=retry_config)
your_table = dynamodb.Table(get_table_name(ResourceKeys.YOUR_STORAGE_TABLE))

# Module-level: client API for low-level operations
dynamodb_client = boto3.client('dynamodb', config=retry_config)
```

### Common Operations

```python
# Query with key condition
from boto3.dynamodb.conditions import Key

response = your_table.query(
    KeyConditionExpression=(
        Key('databaseId').eq(database_id) & Key('assetId').eq(asset_id)
    ),
    ScanIndexForward=False
)

# Get single item
response = your_table.get_item(Key={'itemId': item_id})
item = response.get('Item')

# Put item with condition
your_table.put_item(
    Item=item_dict,
    ConditionExpression='attribute_not_exists(databaseId) and attribute_not_exists(itemId)'
)

# Update item using the to_update_expr helper
from common.dynamodb import to_update_expr

keys_map, values_map, expr = to_update_expr(update_dict)
your_table.update_item(
    Key={'itemId': item_id},
    UpdateExpression=expr,
    ExpressionAttributeNames=keys_map,
    ExpressionAttributeValues=values_map
)
```

### Pagination Pattern

VAMS listings return an opaque `NextToken` built by `common.pagingToken`, which the asset, database, bucket, metadata schema, pipeline, workflow, workflow trigger, workflow execution, role, user role, subscription, tag, tag type and compliance listings, the compliance sweep and Evaluate All, and the asset export use; the asset comment listing returns no `NextToken` and reads `startingToken` through the same helper, so it refuses any token; other listings, for example asset files, asset versions, asset history, pipeline templates, execution details, Download as Zip jobs, API keys, constraints, metadata, compliance schema bindings, audit log search and Cognito users, keep their own token formats. A new listing uses `common.pagingToken`. The token is sealed (AES-256-GCM, per-deployment key), tied to the caller and the request, and expires after 24 hours:

```python
from common.pagingToken import bind_request, issue_token, read_token

# In lambda_handler, right after request_to_claims:
#     bind_request(event, claims_and_roles)

def get_paginated_items(query_params):
    max_items = int(query_params.get('maxItems', '100'))
    starting_token = query_params.get('startingToken')

    scan_kwargs = {'Limit': max_items}

    if starting_token:
        # Any token this deployment did not issue for this caller and request is a 400
        scan_kwargs['ExclusiveStartKey'] = read_token(starting_token)

    response = your_table.scan(**scan_kwargs)
    items = response.get('Items', [])

    result = {'Items': items}
    if 'LastEvaluatedKey' in response:
        result['NextToken'] = issue_token(response['LastEvaluatedKey'])

    return success(body=result)
```

The Lambda that serves the listing also needs `grantPagingTokenSecretRead(fun, storageResources)` in its CDK builder, which gives it `PAGING_TOKEN_SECRET_ARN` and read access to that one secret.

## Input Validation

Use the `validate()` dispatcher from `common.validators` for all input validation, both in `@root_validator` methods and in handler code.

```python
from common.validators import validate

(valid, message) = validate({
    'databaseId': {'value': database_id, 'validator': 'ID'},
    'assetId': {'value': asset_id, 'validator': 'ASSET_ID'},
    'tags': {
        'value': tag_list,
        'validator': 'STRING_256_ARRAY',
        'optional': True
    }
})
if not valid:
    return validation_error(body={'message': message}, event=event)
```

### Available Validators

| Validator                   | Pattern                       | Use For                                                                                       |
| --------------------------- | ----------------------------- | --------------------------------------------------------------------------------------------- |
| `ID`                        | `^[-_a-zA-Z0-9]{3,63}$`       | databaseId, pipelineId                                                                        |
| `ASSET_ID`                  | filename pattern, max 256     | assetId                                                                                       |
| `UUID`                      | Standard UUID format          | Unique identifiers                                                                            |
| `OBJECT_NAME`               | `^[a-zA-Z0-9\-._\s]{1,256}$`  | assetName, dbName                                                                             |
| `EMAIL`                     | Email regex                   | Email addresses                                                                               |
| `USERID`                    | `^[\w\-\.\+\@]{3,256}$`       | User identifiers                                                                              |
| `FILE_NAME`                 | No special characters         | File names                                                                                    |
| `STRING_256`                | Max 256 chars                 | Medium strings                                                                                |
| `STRING_16384`              | Max 16384 chars               | Free-form caller text (comment bodies)                                                        |
| `ID_ARRAY`                  | Array of IDs                  | Multiple IDs                                                                                  |
| `STRING_256_ARRAY`          | Array of max-256 strings      | Tags, lists                                                                                   |
| `ARN`                       | Partition-aware AWS ARN       | Any AWS resource ARN (sub-process registration)                                               |
| `CLOUDWATCH_LOG_GROUP_ARN`  | Partition-aware log-group ARN | Registered CloudWatch log-group locations                                                     |
| `CLOUDWATCH_LOG_GROUP_NAME` | 1-512 chars (`-_./#` + alnum) | Registered CloudWatch log-group names                                                         |
| `LOG_STREAM_NAME`           | 1-512 chars, no `:` or `*`    | Registered log-stream names / prefixes                                                        |
| `SFN_STATE_NAME`            | 1-80 chars, no control chars  | Registered sub-state-machine stage names                                                      |
| `DISPLAY_LABEL`             | 1-128 chars, no control chars | Registered sub-process / log display labels                                                   |
| `LOG_SOURCE_TYPE`           | Closed enum                   | Registered log `sourceType` (`stateMachine`, `lambda`, `batch`, `ecs`, `container`, `custom`) |

All AWS-resource validators are partition-aware (commercial, GovCloud, China, ISO).

The dispatcher recognizes only the names it implements, and the `_VALIDATOR_DISPATCH` mapping in `common/validators.py` is that list — a new validation type is one entry in it, with no second list to update. A name with no entry has no rule to apply, so it is rejected rather than reported valid unchecked. The name is resolved after the empty/optional short-circuits, so an optional field left empty is skipped before its validator is consulted.

### Regex Patterns for Pydantic Fields

```python
from common.validators import (
    id_pattern,                  # r'^[-_a-zA-Z0-9]{3,63}$'
    filename_pattern,            # For asset IDs and file names
    object_name_pattern,         # r'^[a-zA-Z0-9\-._\s]{1,256}$'
    relative_file_path_pattern,  # r'^\/.*$'
)
```

## Shared Constants

System-owned key names, path prefixes, and file-name patterns are defined once in dedicated modules under `backend/backend/common/`. Always import these constants instead of redefining the literal values at call sites, so all usages can be found and changed in one place.

| Module                    | Defines                                                                                                                                                                             |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `s3MetadataKeys.py`       | S3 object user-metadata keys (`assetid`, `databaseid`, `vams-*` status and change-provenance keys); stores a non-ASCII value as an RFC 2047 encoded word and decodes it on read     |
| `s3PathPatterns.py`       | Reserved S3 prefix folders, the `.previewFile.` marker, allowed preview extensions, write prefixes, and `select_newest_preview_file` (the preview attached when a file has several) |
| `dynamoDbMetadataKeys.py` | Special DynamoDB metadata keys (`REINDEX_METADATA_RECORD`) and internal field prefixes (`VAMS_`, `_`)                                                                               |

The permission object types, their constraint fields and the upload blocklists in `constants.py` are each built at import as core + add-on (`common/addonConstants.py`) + custom (`custom/customConstants.py`). Import the merged names (`ALLOWED_CONSTRAINT_OBJECT_TYPES`, `CONSTRAINT_OBJECT_TYPE_FIELDS`, `PERMISSION_CONSTRAINT_FIELDS`, `UNALLOWED_FILE_EXTENSION_LIST`, `UNALLOWED_MIME_LIST`), never the `CORE_*` lists they start from. An add-on or fork entry that breaks a rule raises at import; the rules are in [Extending VAMS in a Fork](customizing-vams.md#permission-object-types).

### S3 Path Patterns

`common/s3PathPatterns.py` is the single source of truth for the reserved S3 folder names and the file-level preview file pattern. The indexers, bucket sync, workflow auto-trigger, and add-on syncs (Garnet, Physna) all consume these values when deciding which S3 keys to skip. A reserved name is system data only as the first path segment below the bucket's `baseAssetsPrefix`; `is_system_key(key, base_prefix)` is the one test, and `is_system_key_in_bucket` and `fileAttribution.is_system_object` serve consumers that do not carry the prefix. The same name deeper in an asset's folders is asset data.

```python
from common.s3PathPatterns import (
    RESERVED_S3_PREFIX_FOLDERS,       # frozenset: pipeline(s), preview(s), temp-upload(s), workspace(s)
    is_system_key,                    # True when the first segment below the base prefix is one of them
    EXCLUDED_FILE_PATH_PATTERNS,      # patterns excluded from generic file processing
    PREVIEW_FILE_PATTERN,             # '.previewFile.' marker substring
    ALLOWED_PREVIEW_FILE_EXTENSIONS,  # ('.png', '.jpg', '.jpeg', '.svg', '.gif', '.webp', '.bmp')
    TEMPORARY_UPLOAD_PREFIX,          # 'temp-uploads/'
    staged_upload_key,                # an upload's staging key: '{base}temp-uploads/{upload tag}/{final key}'
    max_uploaded_file_key_bytes,      # longest uploaded final key for a baseAssetsPrefix (998 at a root)
    PREVIEW_PREFIX,                   # 'previews/' (asset bucket)
    PIPELINES_PREFIX,                 # 'pipelines/' (workflow run I/O in the default bucket)
    AUXILIARY_PREVIEW_PREFIX,         # 'preview/' (auxiliary bucket, singular)
)
```

Pipeline staging paths follow the structure `pipelines/{pipelineName}/{jobName}/output/{executionId}/{outputType}/`, relative to the area VAMS owns in the default asset bucket. `executionRecords.run_bucket_key()` joins that bucket's `baseAssetsPrefix` onto a relative key to produce the key an Amazon S3 call uses, and returns the key unchanged for a bucket registered at the root. The workflow state machine carries the relative form and the bucket's prefix as separate values, so a definition never embeds the prefix. The path segments within this structure are also defined as constants:

```python
from common.s3PathPatterns import (
    PIPELINE_OUTPUT_PREFIX,           # '/output/' (required by the ASSET_PATH_PIPELINE validator)
    PIPELINE_INPUT_PREFIX,            # '/input/' (reserved for a future feature)
    PIPELINE_OUTPUT_FILES_PREFIX,     # '/files/' (file-level outputs, outputS3AssetFilesPath)
    PIPELINE_OUTPUT_PREVIEWS_PREFIX,  # '/previews/' (asset-level previews, outputS3AssetPreviewPath)
    PIPELINE_OUTPUT_METADATA_PREFIX,  # '/metadata/' (metadata files, outputS3AssetMetadataPath)
    PIPELINE_OUTPUT_RESULTS_PREFIX,   # '/results/' (structured pipeline result files, recorded by the end-state lambda)
)
```

:::note[Frontend Mirror]
The preview file pattern and allowed preview extensions are mirrored in the frontend at `web/src/common/constants/fileFormats.ts` (`PREVIEW_FILE_PATTERN`, `previewFileFormats`). Keep the two in sync when changing them.
:::

### DynamoDB Metadata Keys

`common/dynamoDbMetadataKeys.py` defines the special key names VAMS reserves inside its metadata storage tables. The reindexer writes a `REINDEX_METADATA_RECORD` marker item to trigger stream processing, and every consumer that reads metadata items must skip the system record keys.

```python
from common.dynamoDbMetadataKeys import (
    REINDEX_METADATA_RECORD_KEY,    # reindexer touch marker (writer side)
    EXCLUDED_METADATA_RECORD_KEYS,  # frozenset of all system record keys to skip
    VAMS_INTERNAL_FIELD_PREFIX,     # 'VAMS_' prefix on internal asset-metadata fields
    HIDDEN_FIELD_PREFIX,            # '_' prefix; excluded from search and export output
    is_excluded_metadata_record,    # helper: is this key a system record to skip?
    is_internal_metadata_field,     # helper: is this field VAMS-internal?
)
```

When reading metadata items, check `is_excluded_metadata_record(key)` rather than comparing against individual key constants. Future system keys added to `EXCLUDED_METADATA_RECORD_KEYS` are then picked up by every call site automatically. Writers of a specific marker record (such as the reindexer) still reference the individual key constant.

## Logging

### safeLogger

Use `safeLogger` from `customLogging.logger` for all logging. Never use `print()` or `logging.getLogger()`.

```python
from customLogging.logger import safeLogger

logger = safeLogger(service_name="YourServiceName")

logger.info("Processing request")
logger.error(f"Failed to process: {error_message}")
logger.exception(f"Unexpected error: {e}")   # Includes stack trace
logger.warning(f"Potential issue: {details}")
```

The logger automatically redacts sensitive fields at all nesting levels, in both objects and arrays:

-   `authorization`
-   `idJwtToken`
-   `Credentials`, `AccessKeyId`, `SecretAccessKey`, `SessionToken`
-   `apiKey`, `apiKeySecret`, `rawKey`
-   the `Cookie`, `Set-Cookie`, `X-Api-Key`, `Proxy-Authorization`, `X-Amz-Security-Token` and `x-vams-origin-verify` headers, in any letter case
-   `vams:originVerifyDigest`, the authorizer context key that carries the digest of the accepted origin verification value
-   `configBody`, `templateTags`, `tagValues` -- caller-authored template content, also filtered inside a JSON-string request `body`

Redaction is driven by the field name, so a message that interpolates a payload value into a formatted string is written as-is. Log identifiers, counts, and flags rather than rendered bodies or tag values.

### Audit Logging

Nine dedicated Amazon CloudWatch log groups capture security-sensitive operations. See the [Audit Logging](audit-logging.md) guide for details.

## Response Functions

All handlers must use the standardized response functions from `models/common.py`:

```python
from models.common import (
    success,              # 200
    validation_error,     # 400 -- validation failures
    general_error,        # 400 -- business logic errors
    authorization_error,  # 403 -- access denied
    internal_error,       # 500 -- unexpected errors
    VAMSGeneralErrorResponse  # Exception class for business logic
)

# Raise in business logic:
raise VAMSGeneralErrorResponse("Error getting bucket details.")

# Return from handlers:
return success(body={'items': items})
return validation_error(body={'message': 'Invalid ID format'}, event=event)
```

## Adding a New API Endpoint

Adding a new endpoint requires coordinated changes across multiple files.

### Checklist

| Step | File                                                         | Action                                     |
| ---- | ------------------------------------------------------------ | ------------------------------------------ |
| 1    | `backend/backend/handlers/{domain}/{handler}.py`             | Implement Lambda handler                   |
| 2    | `backend/backend/models/{domain}.py`                         | Define Pydantic v1 models                  |
| 3    | `infra/lib/lambdaBuilder/{domain}Functions.ts`               | Build Lambda with env vars and permissions |
| 4    | `infra/lib/nestedStacks/apiLambda/apiBuilder-nestedStack.ts` | Attach Lambda to API Gateway route         |
| 5    | `web/src/services/APIService.ts`                             | Add API call function                      |

:::warning[All Steps Required]
A handler without an API Gateway route is dead code. A route without a handler returns HTTP 500. Always complete all steps when adding a new endpoint.
:::

### Handler Template

```python
import os
import boto3
import json
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from models.common import (
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse
)
from common.resourceNames import ResourceKeys, get_table_name

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="CHANGE_ME")

claims_and_roles = {}

try:
    table_name = get_table_name(ResourceKeys.CHANGE_ME_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading environment variables")
    raise e

table = dynamodb.Table(table_name)


def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles
    claims_and_roles = request_to_claims(event)

    try:
        method = event['requestContext']['http']['method']

        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        if method == 'GET':
            return handle_get(event)
        elif method == 'PUT':
            return handle_put(event)
        elif method == 'DELETE':
            return handle_delete(event)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
```

## Custom Authentication Hooks

VAMS provides two customization points for organizations to extend authentication behavior without modifying core code. Both files are located in `backend/backend/customConfigCommon/`. They override **existing** behavior; net-new endpoints and handlers in a fork go in the fork extension points described in [Extending VAMS in a Fork](customizing-vams.md).

### Login Profile Customization

The file `customAuthLoginProfile.py` controls how user profile information is updated when a user authenticates. Override the `customAuthProfileLoginWriteOverride()` function to customize profile data.

**Default behavior:** Extracts the `email` claim from the JWT token and writes it to the user's VAMS profile. The login profile is updated via an authenticated POST call to `/api/auth/loginProfile/{userId}` from the web UI on each login, and from `vamscli auth login` and `vamscli auth set-override` when the stored profile has no email (not for a VAMS API key).

**Common customizations:**

-   Fetching additional user attributes from an external identity provider API
-   Populating the `name` field from directory services
-   Enriching the profile with organizational metadata

```python
# backend/backend/customConfigCommon/customAuthLoginProfile.py
def customAuthProfileLoginWriteOverride(userProfile, lambdaRequestEvent):
    # Default: override email from JWT claims
    claims = ...  # extracted from request context
    if 'email' in claims:
        userProfile["email"] = claims['email']

    # Add custom logic here (e.g., fetch from external IDP userinfo endpoint)
    return userProfile
```

:::note[Email Fallback]
The email field is used by systems that send notifications to the user. If the email is blank or not in a valid email format, VAMS falls back to using the `userId` as the notification address.
:::

### MFA and Claims Check Customization

The file `customAuthClaimsCheck.py` controls how authentication claims are verified, including Multi-Factor Authentication (MFA) status.

The MFA check runs **once at authorization time**: the API Gateway custom authorizer calls `customMFATokenScopeCheckOverride` after verifying the caller's JWT and passes the result to handler Lambda functions as the `vams:mfaEnabled` authorizer context value. Handler Lambda functions read that context value in `request_to_claims` — they make no identity provider calls of their own.

**Default behavior for Amazon Cognito:** Resolves the user's MFA preference with the Cognito `AdminGetUser` API, cached per user per sign-in session (`auth_time`).

**Default behavior for external OAuth IDP:** Sets `mfaEnabled` to `false`. Organizations implement their own MFA verification logic (for example, a call to the IDP userinfo endpoint using the bearer token from the authorizer event headers) in the marked section of the hook.

```python
# backend/backend/customConfigCommon/customAuthClaimsCheck.py
def customMFATokenScopeCheckOverride(user, authorizerJwtClaims, lambdaRequest):
    # Called by the API Gateway authorizer after JWT verification
    # For Cognito: checks UserMFASettingList via the AdminGetUser API
    # For external IDP: returns False by default
    # Override with your organization's MFA verification logic
    return mfaLoginEnabled

def customAuthClaimsCheckOverride(claims_and_roles, lambdaRequest):
    # Called by handler lambdas; mfaEnabled is already resolved from the
    # vams:mfaEnabled authorizer context value before this hook runs
    # Add additional handler-time claims validation logic here
    return claims_and_roles
```

:::warning[Performance Consideration]
`customMFATokenScopeCheckOverride` runs inside the API Gateway authorizer on every non-cached authorization. Cache external lookups (the default implementation caches by `auth_time`) and minimize external API calls to avoid adding latency to every request.
:::

## Notification Subscriptions

`handlers/subscription/subscriptionService.py` records who is notified when an asset changes. Each entry of `SubscriptionsStorageTableV2` is keyed on the event name and the entity `Asset:<databaseId>:<assetId>` (two databases may hold assets with the same asset ID) and holds a `subscribers` list; the handler resolves each subscriber to an email address and creates an Amazon SNS `email` subscription on the asset's own topic. `common/snsTopicNames.py` names that topic `AssetTopic{databaseId}-{assetId}-{digest}`: characters SNS does not allow become `-`, `{digest}` is the first 20 hex characters of the SHA-256 of the deployment marker (the `VAMS_RESOURCE_PARAM_PREFIX` value), the database ID and the asset ID, each written as its length in bytes, a colon and the value, and the readable part is shortened before the digest to stay within the 256-character SNS limit. A missing marker raises an error instead of producing a name. An asset change notification carries the asset name and its current version identifier, sent by `handlers/sendEmail/sendEmail.py`; compliance notifications are published to the same topic by `handlers/compliance/complianceNotifications.py`. [What a notification carries](../concepts/subscriptions.md#what-a-notification-carries) lists the fields of each.

Every subscription route acts only for the caller, administrators included. `common/subscriptionCaller.py` holds the rule the handlers share: the caller is the user ID of the request's token, and a submitted user ID is compared to it after `normalize_userid()`. `POST /subscriptions` and `DELETE /unsubscribe` accept exactly one subscriber, the caller; more than one returns `400` (`Exactly one subscriber is accepted: your own user ID.`), and one that is not the caller returns `403` (`You can only subscribe or unsubscribe your own user ID.`). `POST /check-subscription` returns `403` (`You can only check your own subscription.`) when `userId` is not the caller. `GET /subscriptions` returns only the rows that list the caller, with `subscribers` reduced to the caller's own ID. `PUT /subscriptions` and `DELETE /subscriptions` return `403` (`Subscriber lists cannot be edited or deleted. Each user subscribes and unsubscribes themselves.`) for every caller, in a check that follows route authorization and comes before the request body is read.

How the subscriber value becomes an email address:

1. `subscribers` is validated with the `USERID_ARRAY` validator, so each entry matches `^[\w\-\.\+\@]{3,256}$`, and it must then hold exactly one entry, the caller's own user ID.
2. `get_userProfile_Email()` reads the entry as a `userId` in the user table. When a record exists with a non-empty `email`, that address is used.
3. When no record exists, or the record's email is blank, and the deployment uses Amazon Cognito with the function outside the VPC (the environment variable `USER_POOL_ID` is set), `get_cognito_email()` reads the `email` attribute of the Cognito user of that name (`cognito-idp:AdminGetUser` on the pool; a missing user or a failed read gives no address). The function in the VPC gets neither the variable nor the grant.
4. When there is still no address, the submitted value itself is checked with the `EMAIL` validator and used verbatim when it is email-shaped. A value that is neither a user with an email nor email-shaped is rejected with `400`.

An asset's Amazon SNS topic is created by `create_sns_subscriptions()` on the asset's first subscription and nowhere else (`snsTopic` is absent on a new asset row), after which the topic ARN is recorded on the asset with a write conditional on the asset still existing; when it is gone the new topic is deleted and the request fails. The subscription row is written after the email subscriptions, so a failed subscribe leaves no row.

:::warning[Each subscription route acts only for the caller]
Authorization covers the route and the **asset**: the caller must pass the API-route tier for the route and the object tier for a `GET` on the target asset, and the subscriber rule above decides whose entry is written or removed. No role or constraint lets a caller name or remove another user. The `database-user` template grants `POST /subscriptions` and `DELETE /unsubscribe`, so its users subscribe and unsubscribe themselves; the read-only templates and the seeded `basicReadOnly` role grant `DELETE /unsubscribe` only, so their users unsubscribe themselves but cannot subscribe.

Three properties follow, and all are worth knowing before extending these handlers:

-   The address subscribed is whatever the caller's profile holds. The login profile takes it from the token's `email` claim at sign-in; a caller whose token carries no email claim, such as an API key, sets it through `POST /auth/loginProfile/{userId}`. Amazon SNS sends a confirmation request to each new address and delivers nothing until it is confirmed. That email carries the topic ARN, whose topic name carries the database ID and the asset ID (see [What a notification carries](../concepts/subscriptions.md#what-a-notification-carries)).
-   Subscriber values are stored as submitted (user identifiers), while the topic holds the resolved addresses. `DELETE /unsubscribe` therefore resolves the submitted value through `get_userProfile_Email()`, releases the topic endpoints that match the submitted value or its resolved address, ignoring case, and removes only that entry from the row. It keeps every address another entry on the row still resolves to: each other entry's own value, and the profile email of each other entry that is a user with one (read from the user table with one `BatchGetItem` per 100 IDs, and each key the batch read leaves unprocessed read again with `GetItem`). Two entries that share an address therefore keep it on the topic until the last of them unsubscribes.
-   A row can list entries other than the caller's: other users' IDs, and addresses that are no user's ID, such as a resource account's address. `GET /subscriptions` does not return them and `DELETE /unsubscribe` cannot remove them, since it removes only the caller's own ID. A confirmed address on such an entry keeps receiving notifications until its owner uses the unsubscribe link in a notification email, which releases the topic endpoint and leaves the entry in the row.

:::

Before every publish to an asset's topic, the publisher checks the recipients with `clear_recipients()` in `common/notificationRecipients.py`. Two publishers call it: `handlers/sendEmail/sendEmail.py` (asset change) and `_publish()` in `handlers/compliance/complianceNotifications.py` (quarantine, cascade pending, cascade completed). It reads the asset's subscription row and, as each subscriber who has a user record or a role assignment, decides both tiers of the asset `GET` on one enforcer: the API route `GET /database/{databaseId}/assets/{assetId}` (Tier 1) and the asset object on its stored record (Tier 2), with all of the subscriber's assigned roles (roles that require MFA included, since an email reaches no session). For a subscriber either check refuses, it removes the topic subscriptions whose endpoint is the stored value or the profile email, ignoring case, across every page of `ListSubscriptionsByTopic`; a subscription still pending confirmation is left, as it receives nothing and has no ARN to remove, an `Unsubscribe` answered `NotFound` (another send removed it first) counts as removed, and an endpoint subscribed under an earlier profile email is removed by the sweep below. Only subscriptions of the `email` protocol (the one the subscribe path creates) are removed for a denied subscriber, and the sweep covers the `email` and `email-json` protocols only, so an SQS, Lambda, HTTPS or application subscription on the topic is never touched. The same listing also removes every confirmed email endpoint that no listed subscriber resolves to (the stored value or the profile email; one confirmed after its subscriber unsubscribed, or left from before a profile email change), unless a listed subscriber has no profile email and is not email-only, because `get_userProfile_Email` may have subscribed that subscriber under the email of their Amazon Cognito user, which the function does not read; the sweep is then skipped. At most `MAX_TOPIC_PAGES` pages are read: past the cap the send is refused when a subscriber was denied and goes on otherwise. A listing that fails or is throttled (after the client's adaptive retries) refuses the send, so `sendEmail` answers 500 and a compliance notice is logged and not sent. The subscription row is not changed, so the subscriber is added back to the topic only by unsubscribing and subscribing again. An email-shaped value with neither a user record nor a role assignment is an address-only recipient and is not checked, while a value that is not email-shaped is always checked; the user record is written by the web interface's sign-in (`POST /auth/loginProfile`), so an API-only user whose roles are all removed falls in this case. Any error in the check, including a policy that could not be read or built (`CasbinEnforcer.policy_unavailable()`), means no notification is sent for that event (it is not retried), and nothing is published when no subscriber remains or the asset has no subscription row. A refusal writes one authorization audit record for the subscriber, marked `"recipientCheck": "assetNotification"` (see [Audit logging](./audit-logging.md#notification-recipient-records)).

Both publishers build their Amazon SNS `Subject` with `common/snsSubject.py`: `clean_subject_text()` makes each run of whitespace, line break, control and format characters one ASCII space and keeps every other character, and `cut_subject()` cuts to `SNS_SUBJECT_MAX_LENGTH` (99), counted in UTF-16 code units by `subject_length()`, only between whole characters. A new publisher uses the same helpers rather than its own folding or slicing.

## Anti-Patterns

Avoid these common mistakes in backend development.

| Anti-Pattern                                   | Correct Approach                                               |
| ---------------------------------------------- | -------------------------------------------------------------- |
| `from pydantic import BaseModel`               | `from aws_lambda_powertools.utilities.parser import BaseModel` |
| Raw dict responses `{'statusCode': 200, ...}`  | Use `success()`, `validation_error()`, etc.                    |
| `print()` for logging                          | Use `logger.info()`, `logger.error()`                          |
| Creating boto3 clients inside functions        | Create at module level with `retry_config`                     |
| Skipping `enforceAPI()` in handler             | Always check both auth tiers                                   |
| Missing `object__type` before `enforce()`      | Annotate item before object-level auth                         |
| Inline regex validation                        | Use `validate()` dispatcher                                    |
| Swallowing exceptions with bare `except: pass` | Log errors and raise `VAMSGeneralErrorResponse`                |

## Next Steps

-   [CDK Infrastructure](cdk.md) -- Lambda builder patterns and API route wiring
-   [Frontend Development](frontend.md) -- Consuming backend APIs from the React frontend
-   [Audit Logging](audit-logging.md) -- Understanding the audit trail system
-   [Extending VAMS in a Fork](customizing-vams.md) -- Adding endpoints and handlers in fork-owned files that upstream does not edit
