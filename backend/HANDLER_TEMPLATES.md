# Backend Copy-Paste Templates

Skeletons for a new Lambda handler, its Pydantic model file, and its unit-test file. Follow the rules in `backend/CLAUDE.md` when filling these in; the gold-standard reference is `backend/handlers/assets/assetService.py`.

Replace `CHANGE_ME` and TODOs with domain-specific values.

---

## New Handler Template

```python
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import boto3
import json
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from backend.common.resourceNames import get_table_name, ResourceKeys
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from models.common import (
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse
)

# Configure AWS clients with retry configuration
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="CHANGE_ME")

claims_and_roles = {}

try:
    table_name = get_table_name(ResourceKeys.CHANGE_ME_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading resource names")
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


def handle_get(event):
    query_params = event.get('queryStringParameters', {}) or {}
    item_id = query_params.get('itemId')

    (valid, message) = validate({'itemId': {'value': item_id, 'validator': 'ID'}})
    if not valid:
        return validation_error(body={'message': message}, event=event)

    item = table.get_item(Key={'itemId': item_id}).get('Item')
    if not item:
        return general_error(body={'message': 'Item not found'}, event=event)

    # Tier-2 authorization. The empty-token guard is its own statement BEFORE enforce().
    # Wrapping the enforce() in `if len(tokens) > 0:` instead would skip authorization
    # entirely on an empty token list and fall through to the success below.
    item['object__type'] = 'CHANGE_ME_objectType'
    if len(claims_and_roles["tokens"]) == 0:
        return authorization_error()
    if not CasbinEnforcer(claims_and_roles).enforce(event, item):
        return authorization_error()

    return success(body=item)


def handle_list(event):
    """External paging: one page plus an opaque NextToken (see backend/CLAUDE.md Rule 15).

    The token comes from common.pagingToken: a string the request model can accept back,
    opaque, tied to the caller and the request, and short-lived. Returning the raw
    LastEvaluatedKey dict here caps the listing at page one with no error anywhere. The
    handler calls bind_request(event, claims_and_roles) right after request_to_claims.
    """
    query_params = event.get('queryStringParameters', {}) or {}
    max_items = int(query_params.get('maxItems', str(DEFAULT_PAGE_SIZE)))
    starting_token = query_params.get('startingToken')

    query_kwargs = {
        'KeyConditionExpression': Key('databaseId').eq(query_params['databaseId']),
        'Limit': max_items,
    }
    if starting_token:
        query_kwargs['ExclusiveStartKey'] = read_token(starting_token)

    response = table.query(**query_kwargs)

    allowed = []
    for item in response.get('Items', []):
        # List filtering is the one Tier-2 shape that may test tokens as a condition:
        # it appends on success, so empty tokens produce an empty list, not an unfiltered one.
        item['object__type'] = 'CHANGE_ME_objectType'
        if len(claims_and_roles["tokens"]) > 0 and CasbinEnforcer(claims_and_roles).enforce(event, item):
            allowed.append(item)

    result = {'Items': allowed}
    if 'LastEvaluatedKey' in response:
        result['NextToken'] = issue_token(response['LastEvaluatedKey'])
    return success(body=result)


def _all_rows_for_database(database_id):
    """Read to exhaustion: for when THIS HANDLER needs every row (cascade delete, cycle
    check, existence test) rather than the caller.

    A single query returns at most 1 MB, and a FilterExpression is applied only to what
    that call already read — so one un-looped call is neither a complete listing nor a
    valid existence check (backend/CLAUDE.md Rule 14). Terminate on key PRESENCE: against
    a MagicMock, `response.get('LastEvaluatedKey')` is truthy forever and the loop never
    ends, while `in` resolves False and exits.
    """
    rows = []
    query_kwargs = {'KeyConditionExpression': Key('databaseId').eq(database_id)}
    while True:
        response = table.query(**query_kwargs)
        rows.extend(response.get('Items', []))
        if 'LastEvaluatedKey' not in response:
            break
        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    return rows


def handle_put(event):
    # TODO: Implement — same Tier-2 shape as handle_get before any write
    pass


def handle_delete(event):
    # TODO: Implement — same Tier-2 shape as handle_get before any write
    pass
```

The `handle_list` and `_all_rows_for_database` helpers above need these imports added to the
header block: `import json`, `from boto3.dynamodb.conditions import Key`,
`from common.pagingToken import bind_request, issue_token, read_token`, and a
`DEFAULT_PAGE_SIZE` module constant.

---

## New Pydantic Model Template

```python
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Dict, List, Optional
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator, ValidationError
from customLogging.logger import safeLogger
from common.validators import validate, trim_name, id_pattern, object_name_pattern

logger = safeLogger()  # shared module: logs under the calling handler's service name


class CreateItemRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a new item"""
    # `regex=` is the Pydantic v1 spelling. `pattern=` is v2 and is SILENTLY SWALLOWED into
    # FieldInfo.extra — the model imports cleanly, every test passes, and the field is
    # unconstrained. Same for `strip_whitespace=` on Field(). Names, ids and request free text
    # trim through the `trim_name` validators below; a `class Config` with `anystr_strip_whitespace`
    # strips every string on the model, including S3 keys and paths.
    databaseId: str = Field(min_length=4, max_length=63, regex=id_pattern)
    itemName: str = Field(min_length=1, max_length=256, regex=object_name_pattern)
    description: str = Field(min_length=4, max_length=256)

    _trim_names = validator('databaseId', 'itemName', pre=True, allow_reuse=True)(trim_name)
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        logger.info("Validating custom parameters")
        # Add custom validation here
        return values


class ItemResponseModel(BaseModel, extra='ignore'):
    """Response model for item data"""
    itemId: str
    itemName: str
    description: str = ""


class UpdateItemRequestModel(BaseModel, extra='ignore'):
    """Request model for updating an item"""
    itemName: Optional[str] = Field(None, min_length=1, max_length=256, regex=object_name_pattern)
    description: Optional[str] = Field(None, min_length=4, max_length=256)

    _trim_names = validator('itemName', pre=True, allow_reuse=True)(trim_name)
    _trim_text = validator('description', pre=True, allow_reuse=True)(trim_name)
```

`tests/models/test_no_dead_field_kwargs.py` fails on any swallowed `pattern=` or `strip_whitespace=`,
so scaffolding either breaks the suite rather than shipping an unconstrained field.

---

## New Test Template

```python
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import pytest
import json
from unittest.mock import MagicMock, patch


@pytest.mark.unit
class TestYourHandler:
    """Unit tests for your handler"""

    def _make_event(self, method='GET', path='/your-path', body=None, query_params=None):
        """Helper to build API Gateway REST API event"""
        event = {
            'requestContext': {
                'http': {
                    'method': method,
                    'path': path
                }
            },
            'queryStringParameters': query_params or {},
            'headers': {
                'authorization': 'Bearer test-token'
            }
        }
        if body:
            event['body'] = json.dumps(body)
        return event

    def test_placeholder(self):
        """Replace with real tests"""
        assert True
```
