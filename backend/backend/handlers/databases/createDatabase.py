# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import boto3
import json
from common.timestamps import utc_now
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.assetCapabilities import (
    CapabilityNotAvailableError,
    capability_error_body,
    denied_governing_route_for_database,
    resolve_new_database_capabilities,
)
from common.apiRoutes import API_DATABASE
from common.bucketRegistrations import (
    BUCKET_NOT_AVAILABLE_MESSAGE,
    bucket_authorization_object,
    choosable_registration,
)
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, authorization_error, VAMSGeneralErrorResponse, VAMSAuthorizationDeniedResponse, validation_error_message
from models.databases import CreateDatabaseRequestModel, CreateDatabaseResponseModel

# Configure AWS clients
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="CreateDatabase")

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name
    db_database = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

#######################
# Utility Functions
#######################

def create_database(request_model: CreateDatabaseRequestModel, authorize_lists=None):
    """Create a new database entry in DynamoDB

    `authorize_lists(allowed, default)`, when given, runs after the capability lists are validated and
    before anything is written; the API handler uses it for the governing-route probe of a named default
    list. Bucket sync and SYSTEM_USER calls pass none.
    
    This function uses put_item with a conditional expression to ensure
    the database is only created if it doesn't already exist. This prevents
    the POST endpoint from updating existing databases.
    """
    try:
        table = dynamodb.Table(db_database)
        dtNow = utc_now().strftime('%B %d %Y - %H:%M:%S')
        
        # Validate bucket exists in S3_ASSET_BUCKETS_STORAGE_TABLE
        # Using query instead of get_item because the table has a sort key
        buckets_table = dynamodb.Table(s3_asset_buckets_table)
        from boto3.dynamodb.conditions import Key
        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(request_model.defaultBucketId)
        )
        
        # A registration that is not active (retired, or a runtime one that is pending or disabled) is
        # not offered for a new database, so it is refused here as an unknown one.
        registration = choosable_registration(bucket_response.get('Items') or [])
        if registration is None:
            raise VAMSGeneralErrorResponse(BUCKET_NOT_AVAILABLE_MESSAGE)

        # The capability lists the database stores. A list the request names is validated as written; an
        # omitted allowed list is the capabilities that allow themselves on new databases, left out
        # silently where the bucket is not eligible. This runs here, not in the handler, so bucket sync's
        # direct call gets the same lists. It raises CapabilityNotAvailableError before anything is written.
        allowed_capabilities, default_capabilities = resolve_new_database_capabilities(
            request_model.allowedAssetCapabilities, request_model.defaultAssetCapabilities, registration)
        if authorize_lists is not None:
            authorize_lists(allowed_capabilities, default_capabilities)

        # Create database with put_item and conditional expression
        # This will fail atomically if database already exists
        table.put_item(
            Item={
                'databaseId': request_model.databaseId,
                'description': request_model.description,
                'defaultBucketId': request_model.defaultBucketId,
                'restrictMetadataOutsideSchemas': request_model.restrictMetadataOutsideSchemas,
                'restrictFileUploadsToExtensions': request_model.restrictFileUploadsToExtensions,
                'allowedAssetCapabilities': allowed_capabilities,
                'defaultAssetCapabilities': default_capabilities,
                'assetCount': 0,
                'dateCreated': dtNow,
            },
            ConditionExpression='attribute_not_exists(databaseId)'
        )

        # Soft-delete keeps `<databaseId>#deleted`. Recreating the live id must
        # drop that sibling so show-deleted listings no longer report the old record.
        table.delete_item(Key={'databaseId': f"{request_model.databaseId}#deleted"})
        
        return CreateDatabaseResponseModel(
            databaseId=request_model.databaseId,
            message="Database created successfully",
            allowedAssetCapabilities=allowed_capabilities,
            defaultAssetCapabilities=default_capabilities
        )
    except ClientError as e:
        if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
            logger.error(f"Database already exists")
            raise VAMSGeneralErrorResponse("Database already exists")
        logger.exception(f"Error creating database: {e}")
        raise VAMSGeneralErrorResponse("Error creating database")
    except (VAMSGeneralErrorResponse, CapabilityNotAvailableError):
        # Its own refusal (an unknown or unavailable bucket, or a capability list the database cannot hold)
        # keeps its message and code; the catch-all below would replace it with a generic one (#1906)
        raise
    except Exception as e:
        logger.exception(f"Error creating database: {e}")
        raise VAMSGeneralErrorResponse("Error creating database")

def bucket_choice_allowed(casbin_enforcer, bucket_id) -> bool:
    """Whether the caller may put a new database on `bucket_id`: the registration exists, is active,
    and the caller may read it (Tier 2 `bucket` GET, which writes the authorization audit record when
    it refuses). Only the API path checks it; bucket sync creates its databases through
    create_database() directly."""
    from boto3.dynamodb.conditions import Key
    response = dynamodb.Table(s3_asset_buckets_table).query(KeyConditionExpression=Key('bucketId').eq(bucket_id))
    registration = choosable_registration(response.get('Items') or [])
    if registration is None:
        return False
    return casbin_enforcer.enforce(bucket_authorization_object(registration), "GET")


#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for database creation API"""
    claims_and_roles = request_to_claims(event)
    
    try:
        # Get HTTP method and path
        http_method = event['requestContext']['http']['method']
        path = event['requestContext']['http']['path']

        # Tier 1: route authorization, before the request body is read.
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True
        if not method_allowed_on_api:
            return authorization_error()
        
        # Check if this is the correct API route for database creation
        if http_method == 'POST' and API_DATABASE.matches(path):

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
                return validation_error(body={'message': "Request body must be a string"}, event=event)
            
            # Validate required fields in the request body
            required_fields = ['databaseId', 'description', 'defaultBucketId']
            for field in required_fields:
                if field not in body:
                    return validation_error(body={'message': f"Missing required field: {field}"}, event=event)
            
            # Parse request model
            request_model = parse(body, model=CreateDatabaseRequestModel)
            
            # Tier 2: object-level authorization on the database being created
            database = {
                "object__type": "database",
                "databaseId": request_model.databaseId
            }
            if not casbin_enforcer.enforce(database, "POST"):
                return authorization_error()

            # Tier 2 on the chosen bucket. An unknown, retired or unreadable bucket id gets one answer,
            # so the answer does not tell them apart.
            if not bucket_choice_allowed(casbin_enforcer, request_model.defaultBucketId):
                return validation_error(body={'message': BUCKET_NOT_AVAILABLE_MESSAGE}, event=event)

            # A capability named in the default list also needs the Tier 1 governing route of its registry
            # entry, judged on the creator's own roles (the check an asset's capability toggle makes). It
            # runs after create_database() has validated the lists (so a caller without the route cannot
            # tell a retired or switched-off id from an unknown one by a 403 versus a 400) and before the
            # write. An omitted default list is `[]`, so nothing is probed for it, and bucket sync and
            # SYSTEM_USER create_database() calls pass no callback. A denial is a plain 403, audited.
            def authorize_lists(allowed_ids, default_ids):
                if default_ids and denied_governing_route_for_database(
                        casbin_enforcer, default_ids, request_model.databaseId, event) is not None:
                    raise VAMSAuthorizationDeniedResponse()

            # Process request
            response = create_database(request_model, authorize_lists)
            # The record carries the lists as stored, including the ones applied when the request named none.
            changes = request_model.dict(exclude_none=True)
            changes['allowedAssetCapabilities'] = response.allowedAssetCapabilities
            changes['defaultAssetCapabilities'] = response.defaultAssetCapabilities
            log_action(event, "databaseCreate", database_id=request_model.databaseId, changes=changes)
            return success(body=response.dict())
        else:
            # Not a route handled by this function
            logger.error(f"Unsupported route: {http_method} {path}")
            return validation_error(status_code=404, body={'message': 'Route not found'}, event=event)
            
    except CapabilityNotAvailableError as e:
        # Before the ValueError branch, which would drop the `code`. The message names a registry id at most.
        return validation_error(body=capability_error_body(e), event=event)
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except ValueError as v:
        logger.exception(f"Value error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except ClientError as e:
        if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
            logger.exception(f"Database already exists: {e}")
            return validation_error(body={'message': "Database already exists."}, event=event)
        logger.exception(f"AWS error: {e}")
        return internal_error(event=event)
    except VAMSAuthorizationDeniedResponse:
        return authorization_error()
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
