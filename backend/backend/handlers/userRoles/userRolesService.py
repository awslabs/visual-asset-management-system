# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import boto3
import json
import time
from concurrent.futures import ThreadPoolExecutor
from common.timestamps import utc_now
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config
from botocore.exceptions import ClientError
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.resourceNames import get_table_name, ResourceKeys
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from common.userRoleListing import (
    USER_ROLE_LIST_INDEX_NAME,
    USER_ROLE_LIST_KEY_ATTRIBUTE,
    USER_ROLE_LIST_PARTITION,
    USER_ROLE_LIST_PARTITION_ATTRIBUTE,
    USER_ROLE_LIST_PRIVATE_ATTRIBUTES,
    SEED_USER_LIST_KEY_TIME,
    key_for_user_rows,
    split_user_list_key,
    user_list_key,
    with_list_attributes,
)
from customLogging.auditLogging import log_action, log_auth_changes, audited_handler
from common.pagingToken import (
    bind_request, issue_token, read_optional_token, InvalidPagingTokenError,
    PagingTokenUnavailableError,
)
from models.common import (
    validation_error_message,
    APIGatewayProxyResponseV2,
    internal_error,
    success,
    validation_error,
    general_error,
    authorization_error,
    service_unavailable,
    VAMSGeneralErrorResponse
)
from models.roleConstraints import (
    GetUserRolesRequestModel,
    CreateUserRolesRequestModel,
    UpdateUserRolesRequestModel,
    DeleteUserRolesRequestModel,
    UserRoleResponseModel,
    GetUserRolesResponseModel,
    UserRoleOperationResponseModel
)

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
dynamodb_client = boto3.client('dynamodb', config=retry_config)
logger = safeLogger(service="UserRolesService")

# Global variables for claims and roles
claims_and_roles = {}

try:
    roles_table_name = get_table_name(ResourceKeys.ROLES_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving roles table name")
    roles_table_name = None

try:
    user_roles_table_name = get_table_name(ResourceKeys.USER_ROLES_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving user roles table name")
    user_roles_table_name = None

roles_table = dynamodb.Table(roles_table_name) if roles_table_name else None
user_roles_table = dynamodb.Table(user_roles_table_name) if user_roles_table_name else None


#: Message a differential update returns when the user already holds exactly the named roles.
#: The request handler compares against it so the audit record can record a no-op instead of a
#: role change that did not happen.
USER_ROLE_UPDATE_NO_CHANGES_MESSAGE = "No user role changes were required"

#: Message a delete-all returns when the user holds no role assignments. Same purpose as the
#: update message above: the operation is authorized, nothing is written, and neither the
#: response nor the audit record claims a deletion that did not happen.
USER_ROLE_DELETE_NO_CHANGES_MESSAGE = "No user role assignments to delete"

#: Message returned when a request names a role that does not exist. Rule 11: the name the
#: caller submitted stays in the log, and the response says only that a named role is unknown.
ROLE_DOES_NOT_EXIST_MESSAGE = "One or more of the named roles does not exist in the system"


class AuthorizationDenied(Exception):
    """Object-level authorization refused the caller.

    Raised rather than returned so a business-logic function has one return type -- its
    response model -- and a denial cannot be mistaken for data by its caller. Translated to
    authorization_error() by the request handler.
    """


#######################
# Utility Functions
#######################

def get_all_roles_for_user(user_id, consistent=False):
    """Get all roles for a specific user
    
    Args:
        user_id: The user ID
        consistent: read with strong consistency (sees every write acknowledged before the read)
        
    Returns:
        List of role items from DynamoDB
    """
    try:
        resp = dynamodb_client.query(
            TableName=user_roles_table_name,
            KeyConditionExpression='userId = :id',
            ExpressionAttributeValues={':id': {'S': user_id}},
            **({'ConsistentRead': True} if consistent else {})
        )
        return resp.get('Items', [])
    except Exception as e:
        logger.exception(f"Error getting roles for user {user_id}: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving user roles.")


def _plain_rows(items):
    """DynamoDB-typed user-role rows as plain dicts."""
    deserializer = TypeDeserializer()
    return [{k: deserializer.deserialize(v) for k, v in item.items()} for item in items]


def _in_list_index(row):
    """Whether a plain row carries both listing index attributes, so the index holds it."""
    return (row.get(USER_ROLE_LIST_PARTITION_ATTRIBUTE) == USER_ROLE_LIST_PARTITION
            and bool(row.get(USER_ROLE_LIST_KEY_ATTRIBUTE)))


def _converge_list_key(user_id):
    """Give every row of `user_id` the user's one listing key (the smallest its rows carry).

    Two requests that create the first rows of the same user at the same moment each derive a key
    from their own clock, and the deploy-time seed writes its row with its own key whatever key the
    user's other rows carry. Each writer runs this after its write, and the listing runs it for the
    seeded users, with a strongly consistent read, so the read that comes last sees every row and moves
    each one to the same key; the others agree on the same smallest key. A row without a key, or without
    the index partition value, gets both too. Failure is logged, not raised: the roles are written.

    Returns (key, rows): the key the user's rows now carry and the rows as read (with that key), or
    (None, None) when the user could not be read or converged.
    """
    try:
        rows = _plain_rows(get_all_roles_for_user(user_id, consistent=True))
        target = key_for_user_rows(rows, user_id, "")
        kept = []
        for row in rows:
            if _in_list_index(row) and row[USER_ROLE_LIST_KEY_ATTRIBUTE] == target:
                kept.append(row)
                continue
            try:
                dynamodb_client.update_item(
                    TableName=user_roles_table_name,
                    Key={"userId": {"S": row["userId"]}, "roleName": {"S": row["roleName"]}},
                    UpdateExpression="SET #p = :p, #k = :k",
                    ConditionExpression="attribute_exists(userId)",
                    ExpressionAttributeNames={"#p": USER_ROLE_LIST_PARTITION_ATTRIBUTE,
                                              "#k": USER_ROLE_LIST_KEY_ATTRIBUTE},
                    ExpressionAttributeValues={":p": {"S": USER_ROLE_LIST_PARTITION},
                                               ":k": {"S": target}},
                )
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
                continue    # deleted since it was read
            row[USER_ROLE_LIST_PARTITION_ATTRIBUTE] = USER_ROLE_LIST_PARTITION
            row[USER_ROLE_LIST_KEY_ATTRIBUTE] = target
            kept.append(row)
        return target, kept
    except Exception as e:
        logger.warning(f"Could not converge the listing key of a user ({type(e).__name__})")
        return None, None


def get_role(role_name):
    """Get a specific role by name
    
    Args:
        role_name: The role name
        
    Returns:
        List of role items from DynamoDB
    """
    try:
        resp = dynamodb_client.query(
            TableName=roles_table_name,
            KeyConditionExpression='roleName = :roleName',
            ExpressionAttributeValues={':roleName': {'S': role_name}}
        )
        return resp.get('Items', [])
    except Exception as e:
        logger.exception(f"Error getting role {role_name}: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving role.")


def validate_roles_exist_strict(role_names):
    """Strictly validate that all role names exist
    
    Args:
        role_names: List of role names to validate
        
    Returns:
        True if all roles exist
        
    Raises:
        ValueError: If any role does not exist
    """
    for role_name in role_names:
        role_items = get_role(role_name)
        if not role_items or len(role_items) == 0:
            logger.warning(f"Rejected user role request naming an unknown role: {role_name}")
            raise ValueError(ROLE_DOES_NOT_EXIST_MESSAGE)
    return True


def is_any_user_role_already_existing(items, user_id, role_names):
    """Check if any user role combination already exists
    
    Args:
        items: Existing user role items
        user_id: The user ID
        role_names: List of role names to check
        
    Returns:
        True if any combination already exists, False otherwise
    """
    existing_roles = [f"{item['userId']['S']}---{item['roleName']['S']}" for item in items]
    new_roles = [f"{user_id}---{role}" for role in role_names]
    
    logger.info(f"Existing roles: {existing_roles}")
    logger.info(f"New roles: {new_roles}")
    
    for role in new_roles:
        if role in existing_roles:
            return True

    return False


def enforce_user_role(authorization_object, action, claims_and_roles):
    """Evaluate one userRole object for `action`, raising AuthorizationDenied on a refusal.

    Args:
        authorization_object: The userRole fields to evaluate (userId, and roleName for a
            single assignment). Annotated with its object type here so no call site can omit it
        action: The Casbin action for the operation (POST / PUT / DELETE)
        claims_and_roles: User claims and roles for authorization

    Raises:
        AuthorizationDenied: If the caller is not authorized for this object and action
    """
    check_object = dict(authorization_object, object__type="userRole")
    if not CasbinEnforcer(claims_and_roles).enforce(check_object, action):
        raise AuthorizationDenied()


def require_authenticated_identity(claims_and_roles):
    """Fail closed when the request carries no authenticated identity.

    An empty token list means no identity is available, so authorization cannot be evaluated
    and must deny. Called by every entry point below before its first enforce(), including the
    ones whose only object-level checks sit inside a loop.

    Raises:
        AuthorizationDenied: If the request carries no tokens
    """
    if len(claims_and_roles["tokens"]) == 0:
        raise AuthorizationDenied()


def authorize_user_role_set_operation(user_id, action, claims_and_roles):
    """Authorize an operation on one user's role set AS A WHOLE, before any of it is read.

    Used by the two operations that can change rows the request does not name: PUT replaces the
    whole set, so it deletes every assignment absent from the body, and DELETE removes all of
    them. For those the subject of the decision is the user's role set rather than an individual
    assignment, and the verdict must not depend on what the target currently holds -- the
    delete-all body carries no role names at all, so a target holding nothing has no row to
    evaluate and per-row authorization alone would answer 200 to a caller authorized for no
    userRole row, a membership oracle in the status code.

    The object evaluated therefore carries only the userId the request names. It comes from the
    request body, so the verdict is a function of the request alone.

    A constraint scoped to specific role names does not match this object (`roleName` is absent,
    so the enforcer supplies its empty placeholder). That is the intended reach: such a caller
    governs the individual assignments they are scoped to -- which POST grants them -- not a
    user's role set as a whole. The seeded administrator constraint is `roleName contains '.*'`,
    which does match an empty role name -- see
    tests/handlers/userRoles/test_userRolesService_operation_authz.py.

    POST deliberately does NOT use this check. Its body must name at least one role
    (`CreateUserRolesRequestModel.roleName` carries `min_items=1`), so its per-named-row loop
    always evaluates at least one object regardless of the target's membership, and POST can
    only create the rows it names. A set-level check there would close no oracle the loop has
    not already closed, while denying a roleName-scoped constraint the very assignments it is
    scoped to -- see tests/handlers/userRoles/test_userRolesService_post_scoped_grant.py.

    Args:
        user_id: The target user ID from the request
        action: The Casbin action for the operation (PUT / DELETE)
        claims_and_roles: User claims and roles for authorization

    Raises:
        AuthorizationDenied: If the caller is not authorized for the operation
    """
    require_authenticated_identity(claims_and_roles)

    enforce_user_role({'userId': user_id}, action, claims_and_roles)


#######################
# Business Logic Functions
#######################

def create_user_roles(request_model: CreateUserRolesRequestModel, claims_and_roles):
    """Create new user roles

    Authorization precedes every answer that depends on state the caller cannot see.
    `is_any_user_role_already_existing` rejects an assignment the user already holds, so
    deciding it before the verdicts would let a caller authorized for no userRole row read exact
    membership off the status code -- 400 for a role the user holds, 403 for one they do not.
    Role existence is the same kind of answer for a role the caller cannot manage. Both are
    therefore decided only after every named row is authorized, and none of those verdicts
    depends on what the target user currently holds.

    POST can only create the rows it names, and the body must name at least one, so the loop
    below is the whole authorization: it always evaluates at least one object regardless of the
    target's membership. That is why there is no set-level check on top -- adding one would deny
    a roleName-scoped constraint the assignments it is scoped to (see
    authorize_user_role_set_operation).

    Args:
        request_model: Validated CreateUserRolesRequestModel
        claims_and_roles: User claims and roles for authorization

    Returns:
        UserRoleOperationResponseModel with operation result

    Raises:
        AuthorizationDenied: If the request carries no identity or the caller is not authorized
            for one of the assignments
    """
    user_id = request_model.userId
    # De-duplicated, request-ordered so the rows evaluated and written are deterministic.
    role_names = list(dict.fromkeys(request_model.roleName))

    # Authorize every assignment the request names, before anything about the target is read
    require_authenticated_identity(claims_and_roles)

    for role in role_names:
        enforce_user_role({'userId': user_id, 'roleName': role}, "POST", claims_and_roles)

    # Validate that all roles exist before proceeding
    try:
        validate_roles_exist_strict(role_names)
    except ValueError as e:
        raise VAMSGeneralErrorResponse(str(e))

    # Check for existing user roles
    existing_items = get_all_roles_for_user(user_id)
    if is_any_user_role_already_existing(existing_items, user_id, role_names):
        raise VAMSGeneralErrorResponse("One or more roles already exist for this user")

    created_on = utc_now().isoformat()
    list_key = key_for_user_rows(_plain_rows(existing_items), user_id, created_on)
    items_to_insert = [
        with_list_attributes({
            'userId': user_id,
            'roleName': role,
            'createdOn': created_on
        }, list_key)
        for role in role_names
    ]

    # Insert all user roles
    try:
        with user_roles_table.batch_writer() as batch:
            for item in items_to_insert:
                batch.put_item(Item=item)
        _converge_list_key(user_id)
        
        timestamp = utc_now().isoformat()
        return UserRoleOperationResponseModel(
            success=True,
            message="User roles created successfully",
            userId=user_id,
            operation="create",
            timestamp=timestamp
        )
    except Exception as e:
        logger.exception(f"Error creating user roles: {e}")
        raise VAMSGeneralErrorResponse(f"Error creating user roles.")


def update_user_roles(request_model: UpdateUserRolesRequestModel, claims_and_roles):
    """Update user roles (differential update - add new, remove old)

    Authorization covers the operation and every userRole row the request NAMES, not only the
    rows the differential changes. Authorizing the change set alone makes the set of evaluated
    objects depend on the target user's current membership: a request whose computed change set
    is empty evaluates nothing, so a caller authorized for no userRole row at all is answered
    200 when the named roles are exactly the roles the user already holds and 403 for any other
    guess -- a membership oracle. The operation is therefore authorized first, from the userId
    alone. Naming a role is then a request to grant it (the same body grants it when the user
    does not already hold it), so each named row is evaluated for POST regardless of whether it
    happens to exist, and each row the request drops is evaluated for DELETE.

    ROLE EXISTENCE. Only the roles this request would ADD have to exist:

        a named role must resolve in the roles table unless the target already holds it.

    A role row can be deleted while user assignments still reference it (roleService's delete
    cascade is single-page and swallows its own failures), so orphaned assignments exist on any
    upgraded deployment. This endpoint is a whole-set replace and the Edit form pre-populates
    from the user's current roles, so requiring every NAMED role to exist would 400 every edit
    of such a user -- including the edit that removes the orphan -- leaving the assignment
    unremovable. A role the target already holds is therefore accepted whether the request
    retains it (it stays, unvalidated) or drops it (it is deleted, which is the repair).

    The existence check is reached only after the set-level verdict and every per-named-row
    verdict, neither of which depends on the target's membership, so a caller those checks
    refuse never sees the 400 and cannot read membership off it. (The per-DROPPED-row DELETE
    verdicts do depend on membership -- a caller not authorized to remove a row the request
    drops is refused -- but that refusal is the correct answer to what they asked for, and it
    sits before the existence check rather than being reachable around it.)

    Args:
        request_model: Validated UpdateUserRolesRequestModel
        claims_and_roles: User claims and roles for authorization

    Returns:
        UserRoleOperationResponseModel with operation result

    Raises:
        AuthorizationDenied: If the caller is not authorized for the operation or one of the
            named rows
    """
    user_id = request_model.userId
    # De-duplicated, request-ordered so the roles evaluated and written are deterministic.
    named_role_names = list(dict.fromkeys(request_model.roleName))

    # Authorize the operation before the target's membership is read at all
    authorize_user_role_set_operation(user_id, "PUT", claims_and_roles)

    # Get existing roles
    items = get_all_roles_for_user(user_id)
    existing_roles = list(dict.fromkeys(item["roleName"]['S'] for item in items))

    # Calculate differential
    named_role_set = set(named_role_names)
    existing_role_set = set(existing_roles)
    roles_to_delete = [role for role in existing_roles if role not in named_role_set]
    roles_to_create = [role for role in named_role_names if role not in existing_role_set]

    # Authorize every named row, collecting the ones that do not yet exist for the write
    roles_to_create_set = set(roles_to_create)
    user_roles_to_create = []
    now_iso = utc_now().isoformat()
    list_key = key_for_user_rows(_plain_rows(items), user_id, now_iso)
    for role in named_role_names:
        named_user_role = {
            'userId': user_id,
            'roleName': role
        }

        # Check if the current user has permissions to POST the User Role
        enforce_user_role(named_user_role, "POST", claims_and_roles)

        if role in roles_to_create_set:
            user_roles_to_create.append(with_list_attributes(
                dict(named_user_role, createdOn=now_iso), list_key))

    # Prepare roles to delete with authorization checks
    user_roles_to_delete = []
    for role in roles_to_delete:
        delete_user_role = {
            'userId': user_id,
            'roleName': role
        }

        # Check if the current user has permissions to DELETE the User Role
        enforce_user_role(delete_user_role, "DELETE", claims_and_roles)

        user_roles_to_delete.append(delete_user_role)

    # Only the roles this request would ADD have to exist. A named role the target already
    # holds is left alone whether it still resolves or not, so an orphaned assignment -- one
    # whose roles-table row was deleted -- can be retained by a full-list edit and removed by
    # dropping it from the list. Reached only after every authorization verdict above.
    try:
        validate_roles_exist_strict(roles_to_create)
    except ValueError as e:
        raise VAMSGeneralErrorResponse(str(e))

    # Nothing to write: the user already holds exactly the named roles. Reported as a no-op so
    # neither the response nor the audit record claims a role change that did not happen.
    if not user_roles_to_create and not user_roles_to_delete:
        logger.info(f"No user role changes required for user {user_id}")
        return UserRoleOperationResponseModel(
            success=True,
            message=USER_ROLE_UPDATE_NO_CHANGES_MESSAGE,
            userId=user_id,
            operation="update",
            timestamp=utc_now().isoformat()
        )

    # Perform batch operations
    try:
        with user_roles_table.batch_writer() as batch:
            for item in user_roles_to_create:
                batch.put_item(Item=item)
            for keys in user_roles_to_delete:
                batch.delete_item(Key=keys)
        _converge_list_key(user_id)

        timestamp = utc_now().isoformat()
        return UserRoleOperationResponseModel(
            success=True,
            message="User roles updated successfully",
            userId=user_id,
            operation="update",
            timestamp=timestamp
        )
    except Exception as e:
        logger.exception(f"Error updating user roles: {e}")
        raise VAMSGeneralErrorResponse(f"Error updating user roles.")


def delete_user_roles(request_model: DeleteUserRolesRequestModel, claims_and_roles):
    """Delete all roles for a user

    The request body carries no role names, so the loop below iterates the assignments that
    EXIST -- zero times for a target holding none. Per-row authorization alone therefore
    evaluates nothing for such a target, which would answer a caller authorized for no userRole
    row and tell them the user holds no roles. The operation is authorized first, from the
    userId alone, so the verdict does not depend on what the target holds; and a request that
    removes nothing reports a no-op rather than a deletion, in the response and in the audit
    record alike.

    Args:
        request_model: Validated DeleteUserRolesRequestModel
        claims_and_roles: User claims and roles for authorization

    Returns:
        UserRoleOperationResponseModel with operation result

    Raises:
        AuthorizationDenied: If the caller is not authorized for the operation or one of the
            assignments
    """
    user_id = request_model.userId

    # Authorize the delete-all before the target's assignments are read at all
    authorize_user_role_set_operation(user_id, "DELETE", claims_and_roles)

    # Get all roles for the user
    items = get_all_roles_for_user(user_id)

    items_to_delete = []
    for role in items:
        user_role = {
            'userId': user_id,
            'roleName': role['roleName']['S']
        }

        # Check if the current user has permissions to DELETE the User Role
        enforce_user_role(user_role, "DELETE", claims_and_roles)

        items_to_delete.append(user_role)

    # Nothing to remove: the user holds no assignments. Reported as a no-op so neither the
    # response nor the audit record claims a deletion that did not happen.
    if not items_to_delete:
        logger.info(f"No user role assignments to delete for user {user_id}")
        return UserRoleOperationResponseModel(
            success=True,
            message=USER_ROLE_DELETE_NO_CHANGES_MESSAGE,
            userId=user_id,
            operation="delete",
            timestamp=utc_now().isoformat()
        )

    # Delete all user roles
    try:
        with user_roles_table.batch_writer() as batch:
            for keys in items_to_delete:
                batch.delete_item(Key=keys)
        
        timestamp = utc_now().isoformat()
        return UserRoleOperationResponseModel(
            success=True,
            message="User roles deleted successfully",
            userId=user_id,
            operation="delete",
            timestamp=timestamp
        )
    except Exception as e:
        logger.exception(f"Error deleting user roles: {e}")
        raise VAMSGeneralErrorResponse(f"Error deleting user roles.")


def _read_user_roles_cursor(starting_token):
    """The (createdOn, userId) of the last user a previous page returned, or None for page one.

    The startingToken is a sealed token (common.pagingToken) this listing issued to this caller;
    anything else, or a sealed cursor of another shape, raises InvalidPagingTokenError (400).
    """
    cursor = read_optional_token(starting_token)
    if cursor is None:
        return None
    if not (isinstance(cursor, list) and len(cursor) == 2 and all(isinstance(part, str) for part in cursor)):
        logger.warning("Refused a pagination token: not a user-role cursor")
        raise InvalidPagingTokenError()
    return tuple(cursor)


#: Rows one listing request reads from the index before it returns what it has with a NextToken.
#: Rows the caller may not read still cost a decision each, so the bound is on rows, not users.
USER_LIST_MAX_ROWS_PER_REQUEST = 5000
#: Rows one index Query asks for.
USER_LIST_QUERY_PAGE_ROWS = 1000
#: How long a container trusts a completed check that every row carries the index attributes.
USER_LIST_VERIFY_TTL_SECONDS = 3600
#: Rows one table Scan of that check evaluates; the time one request may spend on the check; the
#: users healed together, and the threads that heal them.
USER_LIST_VERIFY_PAGE_ROWS = 10000
USER_LIST_VERIFY_BUDGET_SECONDS = 10
USER_LIST_HEAL_BATCH = 64
#: Below the 10 connections the module's DynamoDB client pools (botocore's default).
USER_LIST_HEAL_THREADS = 8
#: The largest table listed by scan while rows without the index attributes may remain. A larger
#: table is not listed until the check has verified the index (the request answers 503 and heals), as
#: a scan of it can outlast the API timeout and the index would leave users out.
USER_LIST_HEALED_SCAN_MAX_ROWS = 10000

#: What the check of the listing index reports.
INDEX_COMPLETE = "complete"    # every row is known to be in the index
INDEX_HEALED = "healed"        # this request healed a small table; the index may not show the rows yet
INDEX_PARTIAL = "partial"      # rows without attributes remain; the check resumes on the next request

# Per-container progress of the check that every row is in the listing index (_check_index_coverage).
_index_check = {"verified_at": None, "scan_position": None}


class ListIndexUnavailable(Exception):
    """The listing index cannot answer this request; the caller lists by scanning the table."""


LISTING_NOT_READY_RETRY_AFTER_SECONDS = 10


class ListingNotReady(Exception):
    """Rows of a large table still lack the index attributes; the request healed some and answers 503."""


def _query_list_index(**kwargs):
    """One Query of the listing index. A missing or not yet active index raises ListIndexUnavailable."""
    try:
        return dynamodb_client.query(TableName=user_roles_table_name,
                                     IndexName=USER_ROLE_LIST_INDEX_NAME, **kwargs)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code in ("ValidationException", "ResourceNotFoundException"):
            logger.warning(f"User role listing index cannot be queried ({code}); listing by scan")
            raise ListIndexUnavailable()
        raise


def _heal_user(user_id):
    """Give every row of `user_id` that lacks the index attributes the user's key.

    The write is conditional on the row still existing without the attribute, so a row deleted since
    it was read is not recreated and a row written meanwhile is not overwritten. A user whose rows carry
    more than one key, or a key without the index partition value, is instead moved onto one key
    (`_converge_list_key`). Returns whether it changed a row.
    """
    rows = get_all_roles_for_user(user_id)
    plain = _plain_rows(rows)
    list_key = key_for_user_rows(plain, user_id, "")
    keys = {row[USER_ROLE_LIST_KEY_ATTRIBUTE] for row in plain if row.get(USER_ROLE_LIST_KEY_ATTRIBUTE)}
    keyed_out_of_index = any(row.get(USER_ROLE_LIST_KEY_ATTRIBUTE) and not _in_list_index(row) for row in plain)
    if len(keys) > 1 or keyed_out_of_index:
        if _converge_list_key(user_id)[0] is None:
            raise VAMSGeneralErrorResponse("Error preparing the user role listing.")
        return True
    changed = False
    for row in rows:
        if USER_ROLE_LIST_KEY_ATTRIBUTE in row:
            continue
        try:
            dynamodb_client.update_item(
                TableName=user_roles_table_name,
                Key={"userId": row["userId"], "roleName": row["roleName"]},
                UpdateExpression="SET #p = :p, #k = :k",
                ConditionExpression="attribute_exists(userId) AND attribute_not_exists(#k)",
                ExpressionAttributeNames={"#p": USER_ROLE_LIST_PARTITION_ATTRIBUTE,
                                          "#k": USER_ROLE_LIST_KEY_ATTRIBUTE},
                ExpressionAttributeValues={":p": {"S": USER_ROLE_LIST_PARTITION},
                                           ":k": {"S": list_key}},
            )
            changed = True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
    return changed


def _check_index_coverage():
    """Whether the listing index is known to hold every user-role row; rows it lacks are healed.

    Rows written before the index existed, or by an older release while it was being deployed,
    carry no index attributes and so are not in the index; rows written outside VAMS can also leave a
    user's rows on two keys. This check scans the table for both and gives each such user's rows the
    user's one key, in batches on several threads, until the scan ends or
    USER_LIST_VERIFY_BUDGET_SECONDS has passed. A container that has found none from the start to the
    end of one scan trusts that for USER_LIST_VERIFY_TTL_SECONDS (every writer sets the attributes and
    converges the user's key).

    Returns INDEX_COMPLETE; INDEX_HEALED when this request gave rows their attributes and scanned the
    whole table, of at most USER_LIST_HEALED_SCAN_MAX_ROWS rows (the index takes a moment to show the
    healed rows, so the request lists by scan); or INDEX_PARTIAL otherwise. The scan resumes where it
    stopped on the container's next request.

    The index is listed from only on INDEX_COMPLETE, so a listing never leaves a user out. While the
    answer is INDEX_PARTIAL the caller answers 503 (try again): each such request heals more rows, so
    a table of 65,000 users takes a handful of retries once after the upgrade.
    """
    now = time.monotonic()
    verified_at = _index_check["verified_at"]
    if verified_at is not None and now - verified_at < USER_LIST_VERIFY_TTL_SECONDS:
        return INDEX_COMPLETE

    deadline = now + USER_LIST_VERIFY_BUDGET_SECONDS
    healed_any = False
    whole_table = _index_check["scan_position"] is None
    rows_scanned = 0
    with ThreadPoolExecutor(max_workers=USER_LIST_HEAL_THREADS) as pool:
        while True:
            scan_kwargs = {
                "TableName": user_roles_table_name,
                "ExpressionAttributeNames": {"#k": USER_ROLE_LIST_KEY_ATTRIBUTE,
                                             "#p": USER_ROLE_LIST_PARTITION_ATTRIBUTE},
                "ProjectionExpression": "userId, #k, #p",
                "Limit": USER_LIST_VERIFY_PAGE_ROWS,
            }
            resumed = bool(_index_check["scan_position"])
            if resumed:
                scan_kwargs["ExclusiveStartKey"] = _index_check["scan_position"]
            response = dynamodb_client.scan(**scan_kwargs)
            rows_scanned += response.get("ScannedCount", 0)
            keys_by_user = {}
            for item in response.get("Items", []):
                in_index = (item.get(USER_ROLE_LIST_PARTITION_ATTRIBUTE, {}).get("S") == USER_ROLE_LIST_PARTITION
                            and item.get(USER_ROLE_LIST_KEY_ATTRIBUTE, {}).get("S"))
                keys_by_user.setdefault(item["userId"]["S"], set()).add(
                    item[USER_ROLE_LIST_KEY_ATTRIBUTE]["S"] if in_index else None)
            # A user with a row the index does not hold, or with rows on two keys; and the users at the
            # page's edges, whose other rows may sit on the next or the previous page (the heal reads them all).
            to_heal = [user for user, keys in keys_by_user.items() if None in keys or len(keys) > 1]
            edges = list(keys_by_user)
            if edges and resumed:
                to_heal.append(edges[0])
            if edges and "LastEvaluatedKey" in response:
                to_heal.append(edges[-1])
            to_heal = list(dict.fromkeys(to_heal))
            for start in range(0, len(to_heal), USER_LIST_HEAL_BATCH):
                if healed_any and time.monotonic() >= deadline:
                    # This page is looked at again: users already healed no longer match.
                    return INDEX_PARTIAL
                if any(list(pool.map(_heal_user, to_heal[start:start + USER_LIST_HEAL_BATCH]))):
                    healed_any = True
            if "LastEvaluatedKey" not in response:
                _index_check["scan_position"] = None
                if healed_any:
                    small = whole_table and rows_scanned <= USER_LIST_HEALED_SCAN_MAX_ROWS
                    return INDEX_HEALED if small else INDEX_PARTIAL
                _index_check["verified_at"] = time.monotonic()
                return INDEX_COMPLETE
            _index_check["scan_position"] = response["LastEvaluatedKey"]
            if time.monotonic() >= deadline:
                return INDEX_PARTIAL


def _seeded_users():
    """{userId: (key, rows)} of every user with a row under the deploy-time seed's listing key.

    The seed writes the `admin` role of SYSTEM_USER and `app.adminUserId` without reading the user's other
    rows (`SEED_USER_LIST_KEY_TIME`), so such a user's rows can carry two keys: after `app.adminUserId` is
    moved to a user who already holds roles, or after the seeded role was removed and the seed ran again,
    or when a row was written outside VAMS. Each listing request finds these few users in the index,
    moves their rows onto one key and lists them from the rows it read here, so neither a split nor the
    index's short delay in showing the moved rows can list such a user twice or with roles missing.
    """
    kwargs = {
        "KeyConditionExpression": "#p = :p AND begins_with(#k, :s)",
        "ExpressionAttributeNames": {"#p": USER_ROLE_LIST_PARTITION_ATTRIBUTE,
                                     "#k": USER_ROLE_LIST_KEY_ATTRIBUTE},
        "ExpressionAttributeValues": {":p": {"S": USER_ROLE_LIST_PARTITION},
                                      ":s": {"S": f"{SEED_USER_LIST_KEY_TIME}#"}},
        "ProjectionExpression": "userId",
    }
    user_ids = []
    while True:
        response = _query_list_index(**kwargs)
        user_ids.extend(item["userId"]["S"] for item in response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    seeded = {}
    for user_id in dict.fromkeys(user_ids):
        key, rows = _converge_list_key(user_id)
        if key is not None:
            seeded[user_id] = (key, rows)
    return seeded


def _row_authorization_object(row):
    """The userRole object a row is evaluated as: its stored fields without the index attributes."""
    document = {k: v for k, v in row.items() if k not in USER_ROLE_LIST_PRIVATE_ATTRIBUTES}
    document["object__type"] = "userRole"
    return document


def _list_users_from_index(cursor, max_items, casbin_enforcer):
    """One page of users read from the listing index, in (createdOn, userId) order.

    The index holds one entry per row, and the entries of a user are adjacent (they share the sort
    value), so a user is complete when the next entry has another value. Every row is still decided
    by Casbin, only for the rows the page reads; a user with no readable row is not listed and does
    not count toward `max_items`. The page stops after `max_items` users plus one more readable user
    (which makes the NextToken exact), or after USER_LIST_MAX_ROWS_PER_REQUEST rows with the cursor at
    the last complete user.

    The seeded users (`_seeded_users`) are listed at their one key from the rows read for them, and their
    index entries under any other key are skipped. A user's `createdOn` in the answer is that of the first
    role the answer lists for it; the order and the NextToken follow the stored key.
    """
    deserializer = TypeDeserializer()
    seeded = _seeded_users()
    names = {"#p": USER_ROLE_LIST_PARTITION_ATTRIBUTE}
    values = {":p": {"S": USER_ROLE_LIST_PARTITION}}
    condition = "#p = :p"
    if cursor is not None:
        # DynamoDB refuses a name or value the expression does not use, so these go in only here.
        condition += " AND #k > :c"
        names["#k"] = USER_ROLE_LIST_KEY_ATTRIBUTE
        values[":c"] = {"S": user_list_key(cursor[0], cursor[1])}
    query_kwargs = {
        "KeyConditionExpression": condition,
        "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": values,
        "Limit": USER_LIST_QUERY_PAGE_ROWS,
    }

    users = []              # ({"userId", "roleName", "createdOn"}, (createdOn, userId) of its key)
    group = None            # the user whose rows are being read: {"key", "userId", "rows"}
    last_complete = None    # (createdOn, userId) of the last user fully read, readable or not
    rows_read = 0
    truncated = False

    def close_group():
        nonlocal group, last_complete
        position = split_user_list_key(group["key"], group["userId"])
        last_complete = position
        if group["userId"] in seeded:
            readable = [row for row in seeded[group["userId"]][1]
                        if casbin_enforcer.enforce(_row_authorization_object(row), "GET")]
        else:
            readable = group["rows"]
        if readable:
            # The index returns a user's rows in no set order (they share the sort value); the
            # table, and so the scan listing, returns them by role name.
            users.append((_listed_user(group["userId"], readable), position))
        group = None

    while True:
        response = _query_list_index(**query_kwargs)
        for raw in response.get("Items", []):
            row = {k: deserializer.deserialize(v) for k, v in raw.items()}
            key = row.get(USER_ROLE_LIST_KEY_ATTRIBUTE)
            if key is None:
                continue
            if row["userId"] in seeded and key != seeded[row["userId"]][0]:
                # A seeded user's row on a key it has been moved off.
                # shortcut: a seeded user moved onto a key behind the cursor of a walk already in
                # progress (a seed run between two pages) is missing from the rest of that walk, and the
                # next walk lists it; a cursor that named the users already returned would close that.
                continue
            if group is not None and group["key"] != key:
                close_group()
                if len(users) > max_items or rows_read >= USER_LIST_MAX_ROWS_PER_REQUEST:
                    truncated = True
                    break
            rows_read += 1
            if group is None:
                group = {"key": key, "userId": row["userId"], "rows": []}
            if row["userId"] not in seeded and casbin_enforcer.enforce(_row_authorization_object(row), "GET"):
                group["rows"].append(row)
        if truncated:
            break
        if "LastEvaluatedKey" not in response:
            if group is not None:
                close_group()
            break
        query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    result = {"Items": [user for user, _ in users[:max_items]]}
    if len(users) > max_items:
        result["NextToken"] = issue_token(list(users[max_items - 1][1]))
    elif truncated and last_complete is not None:
        result["NextToken"] = issue_token(list(last_complete))
    return result


def _listed_user(user_id, readable_rows):
    """The answer's entry for `user_id` from the rows of it the caller may read.

    Its `createdOn` is that of the first role it lists (by role name), `""` when that row has none.
    """
    readable_rows = sorted(readable_rows, key=lambda row: row["roleName"])
    return {"userId": user_id,
            "roleName": [row["roleName"] for row in readable_rows],
            "createdOn": readable_rows[0].get("createdOn") or ""}


def _list_users_by_scan(cursor, max_items, casbin_enforcer):
    """One page of users built from a scan of the whole table (the listing without the index)."""
    deserializer = TypeDeserializer()
    paginator = dynamodb_client.get_paginator('scan')

    raw_user_roles = []
    page_iterator = paginator.paginate(
        TableName=user_roles_table_name,
        PaginationConfig={
            'MaxItems': 1000,
            'PageSize': 1000,
        }
    ).build_full_result()

    if len(page_iterator["Items"]) > 0:
        raw_user_roles.extend(page_iterator["Items"])
        while "NextToken" in page_iterator:
            page_iterator = paginator.paginate(
                TableName=user_roles_table_name,
                PaginationConfig={
                    'MaxItems': 1000,
                    'PageSize': 1000,
                    'StartingToken': page_iterator["NextToken"]
                }
            ).build_full_result()
            if len(page_iterator["Items"]) > 0:
                raw_user_roles.extend(page_iterator["Items"])

    # Group every row first: a user's createdOn is the one its listing key carries, whichever rows
    # the caller may read, which is what the index orders by (key_for_user_rows).
    rows_by_user = {}
    for user_role in raw_user_roles if casbin_enforcer is not None else []:
        deserialized_document = {k: deserializer.deserialize(v) for k, v in user_role.items()}
        rows_by_user.setdefault(deserialized_document["userId"], []).append(deserialized_document)

    users = []
    for user_id, user_rows in rows_by_user.items():
        # The position is the user's key, whichever rows the caller may read. A user whose rows hold
        # no createdOn (pre-V2 or hand-inserted) sorts first, under "".
        position = split_user_list_key(key_for_user_rows(user_rows, user_id, ""), user_id)
        # Check that the current user has permissions to GET the User Roles
        readable = [row for row in sorted(user_rows, key=lambda row: row["roleName"])
                    if casbin_enforcer.enforce(_row_authorization_object(row), "GET")]
        if readable:
            users.append((_listed_user(user_id, readable), position))

    # The position is not unique in its createdOn part, so userId breaks the tie and makes the order
    # total, which is what keeps the page boundaries identical between requests.
    users.sort(key=lambda entry: entry[1])

    # Resume strictly after the last user the previous page returned. That user need not
    # still exist: the walk continues with the users that follow it in the order.
    if cursor is not None:
        users = [entry for entry in users if entry[1] > cursor]

    result = {"Items": [user for user, _ in users[:max_items]]}
    if len(users) > max_items:
        result["NextToken"] = issue_token(list(users[max_items - 1][1]))
    return result


def get_user_roles(query_params):
    """Get all user roles with pagination

    Users the caller may read, each with the roles the caller may read, ordered by (createdOn,
    userId). A page is the next `maxItems` users after the cursor; `pageSize` does not apply. The
    NextToken seals the (createdOn, userId) of the page's last user, and the next page starts strictly
    after it, so users that share a createdOn are each returned once.

    The page is read from the listing index (UserRolesByCreatedOnGSI), so its cost follows the page
    and not the table. While rows without the index attributes may exist (a table from before the
    index), or when the index cannot be queried, the listing is built by scanning the whole table
    instead, with the same order, the same tokens and the same authorization.

    Args:
        query_params: Query parameters for pagination
        
    Returns:
        Dictionary with Items and optional NextToken
    """
    # Read the token before any table read: a refused token answers 400 Invalid pagination token.
    cursor = _read_user_roles_cursor(query_params.get("startingToken"))
    max_items = int(query_params["maxItems"])

    try:
        # One enforcer decides every row of the request.
        casbin_enforcer = CasbinEnforcer(claims_and_roles) if len(claims_and_roles["tokens"]) > 0 else None
        if casbin_enforcer is None:
            return {"Items": []}

        try:
            coverage = _check_index_coverage()
        except Exception as e:
            logger.warning(f"User role listing index check failed ({type(e).__name__}); listing by scan")
            coverage = INDEX_HEALED
        if coverage == INDEX_PARTIAL:
            # Some users may still lack the index attributes, and the table is too large to list by
            # scan inside the API timeout: no answer is better than one that leaves users out.
            raise ListingNotReady()
        if coverage == INDEX_COMPLETE:
            try:
                return _list_users_from_index(cursor, max_items, casbin_enforcer)
            except ListIndexUnavailable:
                pass
        return _list_users_by_scan(cursor, max_items, casbin_enforcer)

    except (InvalidPagingTokenError, PagingTokenUnavailableError, ListingNotReady):
        # A token that cannot be issued is a server error; the catch-all below would turn it
        # into a 400.
        raise
    except Exception as e:
        logger.exception(f"Error getting user roles: {e}")
        raise VAMSGeneralErrorResponse(f"Error retrieving user roles.")


#######################
# Request Handlers
#######################

def handle_get_request(event):
    """Handle GET requests for user roles
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    query_parameters = event.get('queryStringParameters', {}) or {}
    
    try:
        # Parse and validate query parameters
        request_model = parse(query_parameters, model=GetUserRolesRequestModel)
        
        # Extract validated parameters for the query
        query_params = {
            'maxItems': request_model.maxItems,
            'pageSize': request_model.pageSize,
            'startingToken': request_model.startingToken
        }
        
        # Get user roles
        user_roles_result = get_user_roles(query_params)
        log_action(event, "userRoleList", item_count=len(user_roles_result.get("Items", [])),
                   request_parameters=query_params)
        
        # Return success response
        return success(body={"message": user_roles_result})
        
    except ValidationError as v:
        logger.exception(f"Validation error in query parameters: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except ListingNotReady:
        return service_unavailable(
            body={"message": "The user role listing is being prepared after an upgrade. "
                             f"Try again in {LISTING_NOT_READY_RETRY_AFTER_SECONDS} seconds; each attempt prepares more of it."},
            event=event,
            retry_after_seconds=LISTING_NOT_READY_RETRY_AFTER_SECONDS)
    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": str(e)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)


def handle_post_request(event):
    """Handle POST requests to create user roles
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    try:
        # Parse request body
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
        
        # Parse and validate the request model
        request_model = parse(body, model=CreateUserRolesRequestModel)
        
        # Create user roles
        result = create_user_roles(request_model, claims_and_roles)
        
        # AUDIT LOG: User roles created
        log_auth_changes(event, "userRoleCreate", {
            "userId": result.userId,
            "operation": "create",
            "roleNames": request_model.roleName
        }, entity_id=result.userId, ids={"targetUserId": result.userId},
            changes={"roleNames": request_model.roleName})
        
        # Return success response
        return success(body=result.dict())

    except AuthorizationDenied:
        return authorization_error()
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling POST request: {e}")
        return internal_error(event=event)


def handle_put_request(event):
    """Handle PUT requests to update user roles
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    try:
        # Parse request body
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
        
        # Parse and validate the request model
        request_model = parse(body, model=UpdateUserRolesRequestModel)
        
        # Update user roles
        result = update_user_roles(request_model, claims_and_roles)
        
        # AUDIT LOG: User roles updated. A request that resolved to no changes is still
        # recorded, with changed=False. The trail's subject is the authorized attempt -- who
        # asked to rewrite whose role set, and when -- which is what a reviewer needs in order
        # to see repeated probing of a user's membership; `changed` is the honest signal for
        # whether anything was written, so the record cannot be read as a role change that never
        # happened. handle_delete_request records the same way, deliberately: an operation that
        # writes nothing must not be invisible on one endpoint and visible on the other.
        log_auth_changes(event, "userRoleUpdate", {
            "userId": result.userId,
            "operation": "update",
            "roleNames": request_model.roleName,
            "changed": result.message != USER_ROLE_UPDATE_NO_CHANGES_MESSAGE
        }, entity_id=result.userId, ids={"targetUserId": result.userId},
            changes={"roleNames": request_model.roleName})
        
        # Return success response
        return success(body=result.dict())

    except AuthorizationDenied:
        return authorization_error()
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling PUT request: {e}")
        return internal_error(event=event)


def handle_delete_request(event):
    """Handle DELETE requests for user roles
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    try:
        # Parse request body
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
        
        # Parse and validate the request model
        request_model = parse(body, model=DeleteUserRolesRequestModel)
        
        # Delete user roles
        result = delete_user_roles(request_model, claims_and_roles)
        
        # AUDIT LOG: User roles deleted. A delete-all against a user holding no assignments is
        # recorded with changed=False, matching handle_put_request: the record is of the
        # authorized attempt, and `changed` says whether anything was removed. Suppressing the
        # record instead would make a delete-all against an empty role set the one user-role
        # write that leaves no trail -- and it is exactly the probe worth seeing.
        log_auth_changes(event, "userRoleDelete", {
            "userId": result.userId,
            "operation": "delete",
            "changed": result.message != USER_ROLE_DELETE_NO_CHANGES_MESSAGE
        }, entity_id=result.userId, ids={"targetUserId": result.userId})
        
        # Return success response
        return success(body=result.dict())

    except AuthorizationDenied:
        return authorization_error()
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling DELETE request: {e}")
        return internal_error(event=event)


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for user roles service APIs"""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    bind_request(event, claims_and_roles)
    
    try:
        # Parse request
        method = event['requestContext']['http']['method']
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True
        
        if not method_allowed_on_api:
            return authorization_error()
        
        # Route to appropriate handler
        if method == 'GET':
            return handle_get_request(event)
        elif method == 'POST':
            return handle_post_request(event)
        elif method == 'PUT':
            return handle_put_request(event)
        elif method == 'DELETE':
            return handle_delete_request(event)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)
            
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)