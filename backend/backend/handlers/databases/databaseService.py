# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeDeserializer
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.apiRoutes import API_DATABASE, API_DATABASE_BY_ID, API_BUCKETS
from common.validators import validate
from common.dynamodb import validate_pagination_info, to_update_expr, database_authorization_object
from common.bucketRegistrations import (
    BUCKET_NOT_AVAILABLE_MESSAGE,
    PROBE_ENDPOINT_BUCKETS,
    RESERVED_DATABASE_ID_MESSAGE,
    advisory_permission_batch,
    bucket_authorization_object,
    bucket_listing_fields,
    bucket_row_permissions,
    choosable_registration,
    database_reader,
    database_id_reserved_on,
    layout_of,
    names_database,
    STATE_ACTIVE,
    STATE_DISCONNECTED,
    bucket_status,
    registration_source,
    registration_state,
    require_connected,
)
from common.assetCapabilities import (
    CapabilityNotAvailableError,
    capability_error_body,
    denied_governing_route_for_database,
    validate_database_capabilities,
)
from common.runtimeBucketEvents import runtime_registration_enabled
from handlers.auth import request_to_claims
from common.auth.apiEvent import normalize_event
from handlers.authz import CasbinEnforcer
from customLogging.logger import safeLogger
from common.pagingToken import bind_request, issue_token, read_token, InvalidPagingTokenError, PagingTokenUnavailableError
from common.eventLogSummary import event_log_summary
from customLogging.auditLogging import audited_handler, deferred_authorization_audit, log_action
from models.common import APIGatewayProxyResponseV2, commonHeaders, internal_error, success, validation_error, authorization_error, general_error, VAMSGeneralErrorResponse, BucketNotConnectedError, bucket_not_connected_error, validation_error_message
from models.databases import GetDatabaseResponseModel, GetDatabasesRequestModel, GetDatabasesResponseModel, DeleteDatabaseResponseModel, UpdateDatabaseRequestModel, UpdateDatabaseResponseModel, BucketModel, GetBucketsRequestModel, GetBucketsResponseModel

# Configure AWS clients
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
dbClient = boto3.client('dynamodb', config=retry_config)
deserializer = TypeDeserializer()
logger = safeLogger(service_name="DatabaseService")

# Load environment variables
try:
    from common.resourceNames import ResourceKeys, get_table_name
    db_database = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    workflow_database = get_table_name(ResourceKeys.WORKFLOW_STORAGE_TABLE_V2)
    pipeline_database = get_table_name(ResourceKeys.PIPELINE_STORAGE_TABLE_V2)
    asset_database = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# The database attributes the update API writes. A field is written only when the request supplies a
# non-None value for it.
UPDATABLE_DATABASE_FIELDS = (
    'description',
    'defaultBucketId',
    'restrictMetadataOutsideSchemas',
    'restrictFileUploadsToExtensions',
    'allowedAssetCapabilities',
    'defaultAssetCapabilities',
)

# The DynamoDB page size the listing scans with when the caller asks for none. validate_pagination_info
# seeds an absent pageSize from its max-items default, so the listing's own page size is supplied to it.
BUCKETS_DEFAULT_PAGE_SIZE = 3000
# When the caller's Tier 2 filter (and the state filter) leaves a page short, the listing scans on within the
# same request. Each scan reads max(pageSize, BUCKETS_FILL_SCAN_ROWS) rows (DynamoDB's `Limit` counts the rows
# read before the filter, so a small page size alone would read too few rows to find a selective role's rows).
# A page holds at most its size: it stops at the row that fills it, and NextToken is that row's table key, so
# the next page starts right after it. A page that does not fill stops at the end of the table, after
# BUCKETS_FILL_MAX_SCANS scans, or when less than BUCKETS_FILL_MIN_REMAINING_MS of the function's time is left,
# and its NextToken is the last scanned key.
BUCKETS_FILL_MAX_SCANS = 10
BUCKETS_FILL_SCAN_ROWS = 100
BUCKETS_FILL_MIN_REMAINING_MS = 10000
# The S3AssetBucketsStorageTable key schema (partition and sort key, storageBuilder-nestedStack.ts): a NextToken
# issued from a listed row carries these attributes alone, the shape DynamoDB accepts as ExclusiveStartKey.
BUCKETS_TABLE_KEY_ATTRIBUTES = ('bucketId', 'bucketName:baseAssetsPrefix')

# The compliance tables a database delete moves rows of (`common.compliance.databaseRetirement`),
# resolved on first use.
_compliance_tables = None


def compliance_tables():
    global _compliance_tables
    if _compliance_tables is None:
        from common.compliance.databaseRetirement import Tables
        _compliance_tables = Tables(dynamodb=dynamodb)
    return _compliance_tables


def hand_off_compliance_move(database_id):
    """Queue the move of the deleted database's compliance data on the compliance job queue
    (`databaseRetirement.move_message`), where the compliance job Lambda runs it. The delete still
    succeeds when the send fails: the database row has moved, and the record stays `moving`, so the
    live id shows none of the deleted database's data until the move runs. The message then goes
    to the job queue's dead-letter queue instead, where a move that keeps failing also ends, so
    redriving it to the job queue starts it (a message sent to the dead-letter queue directly has
    no source queue to redrive to); when that send fails too, an error naming the database is
    logged."""
    import os
    from common.compliance import databaseRetirement
    queue_url = os.environ.get('COMPLIANCE_JOB_QUEUE_URL', '')
    dlq_url = os.environ.get('COMPLIANCE_JOB_DLQ_URL', '')
    body = json.dumps(databaseRetirement.move_message(database_id))
    sqs = boto3.client('sqs', config=retry_config)
    try:
        sqs.send_message(QueueUrl=queue_url, MessageBody=body)
        return True
    except Exception as e:
        logger.exception(f"Could not queue the compliance move of deleted database {database_id}: {e}")
    try:
        if not dlq_url:
            raise ValueError("no compliance job dead-letter queue is configured")
        sqs.send_message(QueueUrl=dlq_url, MessageBody=body)
        logger.error(f"The compliance move of deleted database {database_id} is in the compliance "
                     "job dead-letter queue; redrive it to the compliance job queue to run it")
    except Exception as e:
        logger.error(f"The compliance move of deleted database {database_id} was not queued and "
                     f"could not be put in the compliance job dead-letter queue: {e}")
    return False

#######################
# Utility Functions
#######################

def has_active_entity(table_name, database_id):
    """Whether a database owns at least one non-archived row in a pipeline/workflow table. Archived
    rows stay in the database's partition (soft delete sets archived=true), so they are filtered out
    server-side; the query pages to exhaustion because DynamoDB applies a Limit before the filter."""
    table = dynamodb.Table(table_name)
    query_params = {
        'KeyConditionExpression': Key('databaseId').eq(database_id),
        'FilterExpression': Attr('archived').not_exists() | Attr('archived').eq(False),
    }
    while True:
        db_response = table.query(**query_params)
        if db_response.get('Count', 0) > 0:
            return True
        if 'LastEvaluatedKey' not in db_response:
            return False
        query_params['ExclusiveStartKey'] = db_response['LastEvaluatedKey']

def check_workflows(database_id):
    """Check if database has active workflows"""
    return has_active_entity(workflow_database, database_id)

def check_pipelines(database_id):
    """Check if database has active pipelines"""
    return has_active_entity(pipeline_database, database_id)

def check_assets(database_id):
    """Check if database has active assets"""
    table = dynamodb.Table(asset_database)
    db_response = table.query(
        KeyConditionExpression=Key('databaseId').eq(database_id),
        ScanIndexForward=False,
        Limit=1
    )
    return db_response['Count'] > 0

def get_database(database_id, show_deleted=False, claims_and_roles=None):
    """Get a single database by ID"""
    try:
        table = dynamodb.Table(db_database)
        if show_deleted:
            database_id = database_id + "#deleted"

        db_response = table.get_item(
            Key={
                'databaseId': database_id
            }
        )

        database = db_response.get("Item", {})
        allowed = False

        if database:
            # Add Casbin Enforcer to check if the current user has permissions to GET the database
            database.update({
                "object__type": "database"
            })
            if claims_and_roles and len(claims_and_roles["tokens"]) > 0:
                casbin_enforcer = CasbinEnforcer(claims_and_roles)
                if casbin_enforcer.enforce(database, "GET"):
                    allowed = True

            if allowed:
                # Get bucket information if defaultBucketId exists
                bucket_name = None
                base_assets_prefix = None
                bucket_state = None
                bucket_layout = None
                if database.get('defaultBucketId'):
                    buckets_table = dynamodb.Table(s3_asset_buckets_table)
                    bucket_response = buckets_table.query(
                        KeyConditionExpression=Key('bucketId').eq(database.get('defaultBucketId')),
                        Limit=1
                    )
                    # Use the first item from the query results
                    bucket = bucket_response.get("Items", [{}])[0] if bucket_response.get("Items") else {}
                    bucket_name = bucket.get('bucketName')
                    base_assets_prefix = bucket.get('baseAssetsPrefix')
                    bucket_state = bucket_status(bucket) if bucket else None
                    bucket_layout = layout_of(bucket) if bucket else None
                
                # Convert to model with bucket information and new config fields
                return GetDatabaseResponseModel(
                    databaseId=database.get('databaseId'),
                    description=database.get('description', ''),
                    dateCreated=database.get('dateCreated'),
                    assetCount=int(database.get('assetCount', 0)) if database.get('assetCount') else 0,
                    defaultBucketId=database.get('defaultBucketId'),
                    bucketName=bucket_name,
                    baseAssetsPrefix=base_assets_prefix,
                    bucketStatus=bucket_state,
                    bucketLayout=bucket_layout,
                    restrictMetadataOutsideSchemas=database.get('restrictMetadataOutsideSchemas', False),
                    restrictFileUploadsToExtensions=database.get('restrictFileUploadsToExtensions', ''),
                    complianceSchemaName=database.get('complianceSchemaName'),
                    complianceAutoEval=database.get('complianceAutoEval'),
                    allowedAssetCapabilities=database.get('allowedAssetCapabilities') or [],
                    defaultAssetCapabilities=database.get('defaultAssetCapabilities') or [],
                )
            
        return None
    except Exception as e:
        logger.exception(f"Error getting database: {e}")
        raise VAMSGeneralErrorResponse(f"Error getting database.")

def get_databases(query_params, show_deleted=False, claims_and_roles=None):
    """Get all databases with pagination"""
    try:
        # Parse query parameters
        request_model = GetDatabasesRequestModel(
            maxItems=int(query_params.get('maxItems', 10000)),
            pageSize=int(query_params.get('pageSize', 3000)),
            startingToken=query_params.get('startingToken'),
            showDeleted=show_deleted
        )
        
        # Build scan parameters
        operator = "NOT_CONTAINS"
        if show_deleted:
            operator = "CONTAINS"
            
        db_filter = {
            "databaseId": {
                "AttributeValueList": [{"S": "#deleted"}],
                "ComparisonOperator": f"{operator}"
            }
        }
        
        scan_params = {
            'TableName': db_database,
            'ScanFilter': db_filter,
            'Limit': request_model.pageSize
        }
        
        # Add ExclusiveStartKey if startingToken provided
        if request_model.startingToken:
            scan_params['ExclusiveStartKey'] = read_token(request_model.startingToken)
        
        # Single scan call with pagination
        response = dbClient.scan(**scan_params)

        items = []
        for item in response.get('Items', []):
            deserialized_document = {k: deserializer.deserialize(v) for k, v in item.items()}

            # Add Casbin Enforcer to check if the current user has permissions to GET the database
            deserialized_document.update({
                "object__type": "database"
            })
            
            if claims_and_roles and len(claims_and_roles["tokens"]) > 0:
                casbin_enforcer = CasbinEnforcer(claims_and_roles)
                if casbin_enforcer.enforce(deserialized_document, "GET"):
                    # Get bucket information if defaultBucketId exists
                    bucket_name = None
                    base_assets_prefix = None
                    bucket_state = None
                    bucket_layout = None
                    if deserialized_document.get('defaultBucketId'):
                        buckets_table = dynamodb.Table(s3_asset_buckets_table)
                        bucket_response = buckets_table.query(
                            KeyConditionExpression=Key('bucketId').eq(deserialized_document.get('defaultBucketId')),
                            Limit=1
                        )
                        # Use the first item from the query results
                        bucket = bucket_response.get("Items", [{}])[0] if bucket_response.get("Items") else {}
                        bucket_name = bucket.get('bucketName')
                        base_assets_prefix = bucket.get('baseAssetsPrefix')
                        bucket_state = bucket_status(bucket) if bucket else None
                        bucket_layout = layout_of(bucket) if bucket else None
                    
                    # Convert to model with bucket information and new config fields
                    database_model = GetDatabaseResponseModel(
                        databaseId=deserialized_document.get('databaseId'),
                        description=deserialized_document.get('description', ''),
                        dateCreated=deserialized_document.get('dateCreated'),
                        assetCount=int(deserialized_document.get('assetCount', 0)) if deserialized_document.get('assetCount') else 0,
                        defaultBucketId=deserialized_document.get('defaultBucketId'),
                        bucketName=bucket_name,
                        baseAssetsPrefix=base_assets_prefix,
                        bucketStatus=bucket_state,
                        bucketLayout=bucket_layout,
                        restrictMetadataOutsideSchemas=deserialized_document.get('restrictMetadataOutsideSchemas', False),
                        restrictFileUploadsToExtensions=deserialized_document.get('restrictFileUploadsToExtensions', ''),
                        complianceSchemaName=deserialized_document.get('complianceSchemaName'),
                        complianceAutoEval=deserialized_document.get('complianceAutoEval'),
                        allowedAssetCapabilities=deserialized_document.get('allowedAssetCapabilities') or [],
                        defaultAssetCapabilities=deserialized_document.get('defaultAssetCapabilities') or [],
                    )
                    items.append(database_model)

        # Build response with nextToken
        result = GetDatabasesResponseModel(Items=items)
        
        # Return LastEvaluatedKey as nextToken if present (common.pagingToken)
        if 'LastEvaluatedKey' in response:
            result.NextToken = issue_token(response['LastEvaluatedKey'])
        
        return result
    except (InvalidPagingTokenError, PagingTokenUnavailableError):
        raise
    except Exception as e:
        logger.exception(f"Error getting databases: {e}")
        raise VAMSGeneralErrorResponse(f"Error getting databases.")

class DatabaseAccessDeniedError(VAMSGeneralErrorResponse):
    """An object-level authorization denial on a database, answered with 403 rather than 400."""


class BucketNotAvailableError(VAMSGeneralErrorResponse):
    """The bucket an update moves the database to is unknown, not active or not readable to the caller.
    Answered as database create answers it: 400 {"message": BUCKET_NOT_AVAILABLE_MESSAGE}."""


class ReservedDatabaseIdError(VAMSGeneralErrorResponse):
    """The database id is a reserved folder name and the bucket it moves to stores assets under
    {databaseId}/{assetId}. Answered 400 {"message": RESERVED_DATABASE_ID_MESSAGE}, as database create does."""


def validate_capability_update(database, update_data, *, moving, registration,
                               sent_bucket_items):
    """Validate the capability lists of a database update and put the normalized lists into `update_data`
    for the fields the request sent. Runs when either list is sent (not None) or the bucket moves.

    A bucket row is read only when the bucket moves or the request adds an allowed id: the move's
    `registration`, the row already read when the request sent the current `defaultBucketId`, or one read of
    the database's stored bucket. The row must be an active registration (`require_connected`, 409), so a
    capability is never allowed on a bucket that is disconnected. Raises CapabilityNotAvailableError or
    BucketNotConnectedError; nothing has been written."""
    sent_allowed = update_data.get('allowedAssetCapabilities')
    sent_default = update_data.get('defaultAssetCapabilities')
    if sent_allowed is None and sent_default is None and not moving:
        return
    stored_allowed = database.get('allowedAssetCapabilities') or []
    stored_default = database.get('defaultAssetCapabilities') or []
    adds_allowed = sent_allowed is not None and bool(set(sent_allowed) - set(stored_allowed))
    row = None
    if moving:
        row = registration
    elif adds_allowed:
        if sent_bucket_items:
            row = sent_bucket_items[0]
        else:
            stored_bucket_id = database.get('defaultBucketId')
            found = dynamodb.Table(s3_asset_buckets_table).query(
                KeyConditionExpression=Key('bucketId').eq(stored_bucket_id)).get('Items') if stored_bucket_id else None
            row = found[0] if found else None
        if not row:
            raise BucketNotAvailableError(BUCKET_NOT_AVAILABLE_MESSAGE)
        require_connected(row)
    allowed, default = validate_database_capabilities(
        sent_allowed, sent_default, stored_allowed, stored_default, row, bucket_changed=moving)
    if sent_allowed is not None:
        update_data['allowedAssetCapabilities'] = allowed
    if sent_default is not None:
        update_data['defaultAssetCapabilities'] = default


def update_database(database_id, update_data, claims_and_roles=None, event=None):
    """Update an existing database with new data
    
    Args:
        database_id: The database ID
        update_data: Dictionary with fields to update
        claims_and_roles: User claims and roles for authorization
        
    Returns:
        UpdateDatabaseResponseModel with operation result
    """
    try:
        # Get the existing database
        table = dynamodb.Table(db_database)
        db_response = table.get_item(Key={'databaseId': database_id})
        database = db_response.get("Item", {})
        
        # Check authorization before the database's existence is reported, on the record or, when
        # there is none, the requested id, so a refused caller gets the same 403 either way. The
        # empty-token and absent-claims cases deny explicitly rather than skipping the check: without
        # an authenticated identity there is nothing to evaluate, and falling through would reach the
        # update_item below unauthorized (backend/CLAUDE.md Rule 4).
        if not claims_and_roles or len(claims_and_roles["tokens"]) == 0:
            raise DatabaseAccessDeniedError("Access denied")
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if not casbin_enforcer.enforce(database_authorization_object(database, database_id), "PUT"):
            raise DatabaseAccessDeniedError("Access denied")

        if not database:
            raise VAMSGeneralErrorResponse("Database not found")

        # The caller's dict is left as it came: the capability step below writes the normalized lists
        # into a copy.
        update_data = dict(update_data)
        moving = False
        sent_bucket_items = None
        registration = None

        # If defaultBucketId is being updated, verify it exists. Moving a database onto a bucket also
        # needs it to be active (a retired registration left the configuration) and the caller to be
        # allowed to read it (Tier 2 `bucket` GET); the three refusals give one answer, as create's do,
        # so the answer does not tell them apart. A database already on its bucket keeps it: the edit
        # form sends the current id with every update, and refusing it would block editing the other
        # fields.
        if 'defaultBucketId' in update_data and update_data['defaultBucketId'] is not None:
            buckets_table = dynamodb.Table(s3_asset_buckets_table)
            bucket_response = buckets_table.query(
                KeyConditionExpression=Key('bucketId').eq(update_data['defaultBucketId'])
            )
            items = bucket_response.get('Items') or []
            sent_bucket_items = items
            moving = update_data['defaultBucketId'] != database.get('defaultBucketId')
            if not items:
                raise BucketNotAvailableError(BUCKET_NOT_AVAILABLE_MESSAGE)
            if moving:
                registration = choosable_registration(items)
                if registration is None or not casbin_enforcer.enforce(
                        bucket_authorization_object(registration), "GET"):
                    raise BucketNotAvailableError(BUCKET_NOT_AVAILABLE_MESSAGE)
                # A reserved folder name cannot be a database's folder on a {databaseId}/{assetId}
                # registration, so such a database cannot move onto one.
                if database_id_reserved_on(registration, database_id):
                    raise ReservedDatabaseIdError(RESERVED_DATABASE_ID_MESSAGE)

        # The allowed and default capability lists, after the Tier 2 check and the bucket's own checks, so
        # an unknown, retired or unreadable bucket answers first whatever capability the body names.
        validate_capability_update(database, update_data, moving=moving,
                                   registration=registration, sent_bucket_items=sent_bucket_items)

        # A capability added to the default list also needs the Tier 1 governing route of its registry entry
        # (the check an asset's own capability toggle makes), judged on the editor's own roles. It runs after
        # the availability, bucket and subset checks above, so a caller without the route cannot tell a
        # retired or switched-off id from an unknown one by a 403 versus a 400. Allowing a capability without
        # defaulting it, a removal, an unchanged list and a bucket move are not probed. A denial is the same
        # 403 as any refused update, is audited with the route, and writes nothing (the write is below).
        added_defaults = set(update_data.get('defaultAssetCapabilities') or []) - set(
            database.get('defaultAssetCapabilities') or [])
        if added_defaults and denied_governing_route_for_database(
                casbin_enforcer, added_defaults, database_id, event) is not None:
            raise DatabaseAccessDeniedError("Access denied")

        updates = {
            field: update_data[field]
            for field in UPDATABLE_DATABASE_FIELDS
            if update_data.get(field) is not None
        }
        if not updates:
            raise VAMSGeneralErrorResponse("At least one field must be provided for update")

        # Write only the supplied fields, so a concurrent writer's attributes (the recount's assetCount)
        # are not reverted. The condition keeps a database deleted mid-edit from being recreated.
        logger.info(f"Updating database {database_id}")
        keys_map, values_map, expr = to_update_expr(updates)
        try:
            table.update_item(
                Key={'databaseId': database_id},
                UpdateExpression=expr,
                ExpressionAttributeNames=keys_map,
                ExpressionAttributeValues=values_map,
                ConditionExpression='attribute_exists(databaseId)'
            )
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                logger.warning(f"Database {database_id} no longer exists, database record not updated")
                raise VAMSGeneralErrorResponse("Database not found")
            raise

        if event is not None:
            log_action(event, "databaseUpdate", database_id=database_id, changes=updates,
                       previous={field: database.get(field) for field in updates})

        # Create response
        from common.timestamps import utc_now
        timestamp = utc_now().isoformat()
        
        return UpdateDatabaseResponseModel(
            success=True,
            message=f"Database {database_id} updated successfully",
            databaseId=database_id,
            operation="update",
            timestamp=timestamp
        )
    except (VAMSGeneralErrorResponse, CapabilityNotAvailableError, BucketNotConnectedError) as e:
        raise e
    except Exception as e:
        logger.exception(f"Error updating database: {e}")
        raise VAMSGeneralErrorResponse("Error updating database")

def delete_database(database_id, claims_and_roles=None):
    """Delete a database by ID"""
    try:
        if "#deleted" in database_id:
            return DeleteDatabaseResponseModel(
                message="Record not found",
                statusCode=404
            )

        table = dynamodb.Table(db_database)

        db_response = table.get_item(
            Key={
                'databaseId': database_id
            }
        )
        database = db_response.get("Item", {})

        # Authorize before the database's existence is reported and before the content checks, on
        # the record or, when there is none, the requested id, so a caller denied on the database
        # gets the same 403 whether or not it exists and learns nothing about what it contains
        allowed = False
        if claims_and_roles and len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforce(database_authorization_object(database, database_id), "DELETE"):
                allowed = True

        if not allowed:
            return DeleteDatabaseResponseModel(
                message="Action not allowed",
                statusCode=403
            )

        if not database:
            return DeleteDatabaseResponseModel(
                message="Record not found",
                statusCode=404
            )

        # Check for active workflows, pipelines, and assets
        if check_workflows(database_id):
            return DeleteDatabaseResponseModel(
                message="Database contains active workflows",
                statusCode=400
            )
            
        if check_pipelines(database_id):
            return DeleteDatabaseResponseModel(
                message="Database contains active pipelines",
                statusCode=400
            )
            
        if check_assets(database_id):
            return DeleteDatabaseResponseModel(
                message="Database contains active assets",
                statusCode=400
            )

        logger.info(f"Deleting database: {database_id}")
        # The compliance data moves under `<databaseId>#deleted` with the row. The move starts
        # before the row moves (its record keeps a re-created database from showing or changing
        # the deleted one's data until it is done); a failure here fails the delete, and a failure
        # moving the row undoes the record (`databaseRetirement.cancel`).
        from common.compliance import databaseRetirement
        tables = compliance_tables()
        previous_record = databaseRetirement.get_record(tables.evaluation, database_id)
        try:
            databaseRetirement.begin(tables, database_id, claims_and_roles["tokens"][0])
        except databaseRetirement.WaitIndexNotReady:
            # Right after an update that adds the compliance wait index: nothing was changed, and
            # the delete works once the index is active.
            logger.warning(f"Delete of database {database_id} refused: the compliance wait index "
                           "is still being built")
            return DeleteDatabaseResponseModel(
                message=databaseRetirement.WAIT_INDEX_NOT_READY_MESSAGE,
                statusCode=databaseRetirement.WAIT_INDEX_NOT_READY_STATUS
            )
        database['databaseId'] = database_id + "#deleted"
        try:
            table.put_item(Item=database)
            table.delete_item(Key={'databaseId': database_id})
        except Exception:
            # The database stays live, so its retirement record must not hide its compliance data.
            logger.exception(f"Delete of database {database_id} failed moving its row; its "
                             "compliance retirement record is restored")
            databaseRetirement.cancel(tables, database_id, previous_record)
            raise
        hand_off_compliance_move(database_id)
        
        return DeleteDatabaseResponseModel(
            message="Database deleted",
            statusCode=200
        )
    except Exception as e:
        logger.exception(f"Error deleting database: {e}")
        raise VAMSGeneralErrorResponse(f"Error deleting database.")


#######################
# API Handlers
#######################

def get_database_handler(event, path_parameters, query_parameters, claims_and_roles):
    """Handler for GET /databases/{databaseId}"""
    try:
        # Validate database ID
        database_id = path_parameters.get('databaseId')
        (valid, message) = validate({
            'databaseId': {
                'value': database_id,
                'validator': 'ID'
            },
        })

        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

        # Get show_deleted parameter
        show_deleted = query_parameters.get('showDeleted', 'false').lower() == 'true'
        
        # Get database
        database = get_database(database_id, show_deleted, claims_and_roles)
        if database:
            log_action(event, "databaseGet", database_id=database_id,
                       request_parameters={"showDeleted": show_deleted})
            return success(body=database.dict())
        else:
            return validation_error(status_code=404, body={'message': 'Database not found'}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error in get_database_handler: {e}")
        return internal_error(event=event)

def get_databases_handler(event, query_parameters, claims_and_roles):
    """Handler for GET /databases"""
    try:
        # Validate pagination parameters
        validate_pagination_info(query_parameters)
        
        # Get show_deleted parameter
        show_deleted = query_parameters.get('showDeleted', 'false').lower() == 'true'
        
        # Get databases
        databases = get_databases(query_parameters, show_deleted, claims_and_roles)
        log_action(event, "databaseList", item_count=len(databases.Items),
                   request_parameters={**query_parameters, "showDeleted": show_deleted})
        return success(body=databases.dict())
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error in get_databases_handler: {e}")
        return internal_error(event=event)

def update_database_handler(event, path_parameters, body, claims_and_roles):
    """Handler for PUT /databases/{databaseId}"""
    try:
        # Validate database ID
        database_id = path_parameters.get('databaseId')
        if not database_id:
            return validation_error(body={'message': 'No database ID in API Call'}, event=event)
            
        (valid, message) = validate({
            'databaseId': {
                'value': database_id,
                'validator': 'ID'
            },
        })

        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

        # Parse and validate request body
        try:
            request_model = parse(body, model=UpdateDatabaseRequestModel)
        except ValidationError as v:
            logger.exception(f"Validation error: {v}")
            return validation_error(body={'message': validation_error_message(v)}, event=event)
        
        # Update database
        result = update_database(database_id, request_model.dict(exclude_unset=True), claims_and_roles,
                                 event=event)
        return success(body=result.dict())

    except DatabaseAccessDeniedError:
        return authorization_error(event=event)
    except BucketNotAvailableError:
        return validation_error(body={'message': BUCKET_NOT_AVAILABLE_MESSAGE}, event=event)
    except ReservedDatabaseIdError:
        return validation_error(body={'message': RESERVED_DATABASE_ID_MESSAGE}, event=event)
    except CapabilityNotAvailableError as e:
        return validation_error(body=capability_error_body(e), event=event)
    except BucketNotConnectedError as v:
        return bucket_not_connected_error(v, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error in update_database_handler: {e}")
        return internal_error(event=event)

def delete_database_handler(event, path_parameters, claims_and_roles):
    """Handler for DELETE /databases/{databaseId}"""
    try:
        # Validate database ID
        database_id = path_parameters.get('databaseId')
        if not database_id:
            return validation_error(body={'message': 'No database ID in API Call'}, event=event)
            
        (valid, message) = validate({
            'databaseId': {
                'value': database_id,
                'validator': 'ID'
            },
        })

        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

        # Delete database
        result = delete_database(database_id, claims_and_roles)
        if result.statusCode == 200:
            log_action(event, "databaseDelete", database_id=database_id)
        return APIGatewayProxyResponseV2(
            isBase64Encoded=False,
            statusCode=result.statusCode,
            headers=commonHeaders(),
            body=json.dumps({'message': result.message})
        )
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error in delete_database_handler: {e}")
        return internal_error(event=event)


def _fill_time_left(time_left) -> bool:
    """Whether the listing may scan once more for a short page: without a clock (a direct call) yes; with the
    function's clock only while it reports at least BUCKETS_FILL_MIN_REMAINING_MS (a clock that answers no
    number allows no further scan)."""
    if time_left is None:
        return True
    try:
        remaining = time_left()
    except Exception:
        return False
    return isinstance(remaining, (int, float)) and not isinstance(remaining, bool) \
        and remaining >= BUCKETS_FILL_MIN_REMAINING_MS


def get_buckets(query_params, claims_and_roles=None, deployment_account_id="", time_left=None):
    """Get the S3 bucket registrations the caller may read, with pagination.

    Both tiers apply: the route (Tier 1, in lambda_handler) and, per row, a `bucket` GET check on the
    registration (Tier 2). A row is returned only when the caller may read it, so a role without a
    `bucket` constraint gets an empty list. The filter applies to each scanned row, so a scan can yield
    fewer rows than the page size; the listing then scans on within the request (BUCKETS_FILL_*), each
    scan reading max(pageSize, BUCKETS_FILL_SCAN_ROWS) rows. A page holds at most `pageSize` rows: it
    stops at the row that fills it and NextToken is that row's table key, so the next page starts right
    after it; a page that does not fill gives the last scanned key. `time_left` is the function's
    remaining-time clock (milliseconds). Each refused row writes the authorization audit record.
    """
    try:
        casbin_enforcer = None
        if claims_and_roles and len(claims_and_roles.get("tokens") or []) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)

        # Parse query parameters
        request_model = GetBucketsRequestModel(
            maxItems=int(query_params.get('maxItems', 10000)),
            pageSize=int(query_params.get('pageSize', BUCKETS_DEFAULT_PAGE_SIZE)),
            startingToken=query_params.get('startingToken'),
            showDisconnected=str(query_params.get('showDisconnected', 'false')).strip().lower() == 'true',
            showInactive=str(query_params.get('showInactive', 'false')).strip().lower() == 'true'
        )
        
        # Build scan parameters. Each scan reads at least BUCKETS_FILL_SCAN_ROWS rows, whatever the page size:
        # `Limit` counts the rows read before the Tier 2 filter.
        scan_params = {
            'TableName': s3_asset_buckets_table,
            'Limit': max(request_model.pageSize, BUCKETS_FILL_SCAN_ROWS)
        }
        
        # Add ExclusiveStartKey if startingToken provided
        if request_model.startingToken:
            scan_params['ExclusiveStartKey'] = read_token(request_model.startingToken)

        items = []
        response = {}
        # The table key the next page starts after: the row that filled the page when it filled before the
        # end of the table, else (below) the last scanned key.
        filled_after = None
        page_filled = False
        # The page decides each row (Tier 2 GET) and, for a run-time row, the advisory PUT and DELETE of
        # its `permissions` (each only when Tier 1 allows the route; one probe per page). The row reads'
        # refusals are written as one batched authorization audit when the page is built. The advisory
        # refusals were not attempted by the caller, so they are one probe-marked summary record of
        # GET /buckets per page, never ordinary ones (backend/CLAUDE.md "Authorization Decisions and
        # Permission-Check Endpoints").
        advisory = (advisory_permission_batch(claims_and_roles, casbin_enforcer, PROBE_ENDPOINT_BUCKETS)
                    if casbin_enforcer is not None else None)
        # A row's fallback database id is answered only when the caller may read that database: one advisory
        # decision per distinct id of the page, its refusals in the same summary record.
        may_read_database = database_reader(advisory)
        try:
            with deferred_authorization_audit():
                for scan_index in range(BUCKETS_FILL_MAX_SCANS):
                    if scan_index > 0:
                        # A short page scans on while the table, the scan count and the function's time
                        # last.
                        if 'LastEvaluatedKey' not in response or not _fill_time_left(time_left):
                            break
                        scan_params['ExclusiveStartKey'] = response['LastEvaluatedKey']
                    response = dbClient.scan(**scan_params)
                    scanned = response.get('Items', [])
                    for position, item in enumerate(scanned):
                        bucket_model = _listed_row(item, request_model, casbin_enforcer, claims_and_roles,
                                                   advisory, may_read_database, deployment_account_id)
                        if bucket_model is None:
                            continue
                        items.append(bucket_model)
                        if len(items) >= request_model.pageSize:
                            # The page is full at this row: the rows after it are left for the next page,
                            # which starts right after this row's key (none when it was the table's last).
                            page_filled = True
                            if position < len(scanned) - 1 or 'LastEvaluatedKey' in response:
                                filled_after = _table_key(item)
                            break
                    if page_filled:
                        break
        finally:
            if advisory is not None:
                advisory.flush()

        # Build response with nextToken
        result = GetBucketsResponseModel(Items=items)

        # NextToken (common.pagingToken): after the row that filled the page, or the last scanned key when the
        # page did not fill before the scan stopped short of the end of the table.
        if filled_after is not None:
            result.NextToken = issue_token(filled_after)
        elif not page_filled and 'LastEvaluatedKey' in response:
            result.NextToken = issue_token(response['LastEvaluatedKey'])

        return result
    except (VAMSGeneralErrorResponse, PagingTokenUnavailableError):
        # A refused pagination token carries its own caller-facing message, and a token that cannot
        # be issued is a server error; the catch-all below would replace either with a generic one.
        raise
    except Exception as e:
        logger.exception(f"Error getting buckets: {e}")
        raise VAMSGeneralErrorResponse(f"Error getting buckets.")


def _table_key(item):
    """A scanned row's table key (its BUCKETS_TABLE_KEY_ATTRIBUTES, in the scan's attribute-value form), the
    ExclusiveStartKey that resumes the scan right after the row."""
    return {name: item[name] for name in BUCKETS_TABLE_KEY_ATTRIBUTES}


def _listed_row(item, request_model, casbin_enforcer, claims_and_roles, advisory, may_read_database,
                deployment_account_id):
    """The listing's answer for one scanned row, or None when the row is not listed."""
    deserialized_document = {k: deserializer.deserialize(v) for k, v in item.items()}
    # Only an active registration is offered for a database. A retired one left the
    # configuration (no bucket sync and no grants serve it; its row stays for the assets that
    # name its bucketId), and a runtime one that is pending or disabled is not connected. A scan page
    # can therefore yield fewer rows than its size; the listing scans on, and NextToken continues the scan.
    # With showDisconnected the registrations that left the configuration are listed too, and with
    # showInactive every registration that is not active (disconnected, pending, disabled).
    state = registration_state(deserialized_document)
    if (state != STATE_ACTIVE and not request_model.showInactive
            and not (request_model.showDisconnected and state == STATE_DISCONNECTED)):
        return None

    # Tier 2: the row is listed only when the caller may read the registration.
    if not (casbin_enforcer is not None and len(claims_and_roles["tokens"]) > 0
            and casbin_enforcer.enforce(bucket_authorization_object(deserialized_document), "GET")):
        return None

    # The caller's allowed actions on the row, computed server-side by the run-time routes' own
    # Tier 2 decisions (deny by default; advisory, each route still decides its call).
    return BucketModel(
        **bucket_listing_fields(deserialized_document, may_read_database, deployment_account_id),
        permissions=bucket_row_permissions(advisory, deserialized_document, runtime_registration_enabled()))

def _account_of_function(context) -> str:
    """The deployment account, from this function's own ARN (`arn:<partition>:lambda:<region>:<account>:...`);
    empty when the context carries none (a local call)."""
    arn = getattr(context, "invoked_function_arn", None)
    parts = arn.split(":") if isinstance(arn, str) else []
    return parts[4] if len(parts) > 4 and parts[4].isdigit() and len(parts[4]) == 12 else ""


def get_buckets_handler(event, query_parameters, claims_and_roles, deployment_account_id="", time_left=None):
    """Handler for GET /buckets"""
    try:
        # Validate pagination parameters
        query_parameters = query_parameters if query_parameters is not None else {}
        query_parameters.setdefault('pageSize', BUCKETS_DEFAULT_PAGE_SIZE)
        validate_pagination_info(query_parameters)

        # Get buckets
        buckets = get_buckets(query_parameters, claims_and_roles, deployment_account_id, time_left)
        return success(body=buckets.dict())
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error in get_buckets_handler: {e}")
        return internal_error(event=event)

#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for database service API"""
    normalize_event(event)
    logger.info(f"Event: {event_log_summary(event)}")

    try:
        # Get path and query parameters
        path_parameters = event.get('pathParameters', {}) or {}
        query_parameters = event.get('queryStringParameters', {}) or {}

        # Get HTTP method and path
        http_method = event['requestContext']['http']['method']
        path = event['requestContext']['http']['path']

        # Get claims and roles
        claims_and_roles = request_to_claims(event)
        bind_request(event, claims_and_roles)
        
        # Check if method is allowed on API
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True
        
        if not method_allowed_on_api:
            return authorization_error()
        
        # Route request to appropriate handler based on the master API route definitions
        if API_DATABASE.matches(path):
            # Route: /database
            if http_method == 'GET':
                return get_databases_handler(event, query_parameters, claims_and_roles)
            else:
                return authorization_error(body={'message': 'Method not allowed for this route'})
        elif API_DATABASE_BY_ID.matches(path) and path_parameters.get('databaseId'):
            # Route: /database/{databaseId}
            if http_method == 'GET':
                return get_database_handler(event, path_parameters, query_parameters, claims_and_roles)
            elif http_method == 'PUT':
                # Parse request body for PUT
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
                    return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
                
                return update_database_handler(event, path_parameters, body, claims_and_roles)
            elif http_method == 'DELETE':
                return delete_database_handler(event, path_parameters, claims_and_roles)
            else:
                return authorization_error(body={'message': 'Method not allowed for this route'})
        elif API_BUCKETS.matches(path):
            # Route: /buckets
            if http_method == 'GET':
                return get_buckets_handler(event, query_parameters, claims_and_roles, _account_of_function(context),
                                           getattr(context, "get_remaining_time_in_millis", None))
            else:
                return authorization_error(body={'message': 'Method not allowed for this route'})
        else:
            # Not a route handled by this function
            logger.error(f"Unsupported route: {http_method} {path}")
            return validation_error(status_code=404, body={'message': 'Route not found'}, event=event)
            
    except Exception as e:
        logger.exception(f"Unhandled error in lambda_handler: {e}")
        return internal_error(event=event)
