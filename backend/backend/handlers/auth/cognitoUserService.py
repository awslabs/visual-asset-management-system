# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cognito User service handler for VAMS API."""

import os
import boto3
import json
import secrets
import string
from common.timestamps import utc_now
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.apiRoutes import API_COGNITO_USER_RESET_PASSWORD
from common.validators import validate, normalize_userid, find_confusable_userid
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import log_action, log_auth_changes, audited_handler
from models.common import (
    validation_error_message,
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse
)
from models.user import (
    ListCognitoUsersRequestModel, CreateCognitoUserRequestModel,
    UpdateCognitoUserRequestModel, ResetPasswordRequestModel,
    CognitoUserResponseModel, CognitoUserOperationResponseModel
)

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

cognito_client = boto3.client('cognito-idp', config=retry_config)
logger = safeLogger(service_name="CognitoUserService")

# Largest page Cognito's ListUsers accepts.
COGNITO_LIST_USERS_PAGE_SIZE = 60

# Random password set during a reset; long enough for any pool minimum and the 256 maximum.
UNUSABLE_PASSWORD_LENGTH = 64
# Symbols from the set Cognito counts as special characters.
UNUSABLE_PASSWORD_SYMBOLS = "^$*.[]{}()?!@#%&/,><:;|_~"  # nosec B105 - character set for random generation, not a password

# Global variables for claims and roles
claims_and_roles = {}

# Load environment variables with error handling
try:
    cognito_enabled = os.environ.get("COGNITO_ENABLED", "false").lower() == "true"
    user_pool_id = os.environ.get("USER_POOL_ID", "")
except Exception as e:
    logger.exception("Failed loading environment variables")
    raise e

#######################
# Helper Functions
#######################

def check_cognito_enabled():
    """Check if Cognito is enabled in the solution
    
    Raises:
        VAMSGeneralErrorResponse: If Cognito is not enabled
    """
    if not cognito_enabled:
        logger.error("Cognito is not enabled in this deployment")
        raise VAMSGeneralErrorResponse("Cognito user management is not available")
    
    if not user_pool_id:
        logger.error("User pool ID not configured")
        raise VAMSGeneralErrorResponse("Cognito configuration error")


def find_confusable_pool_userid(user_id):
    """Return an existing pool username that reads the same as user_id, or None.

    Cognito serves at most 60 usernames per page and offers no comparison the check could push down,
    so the pool is walked to exhaustion. Only user creation runs this, once per created user; a
    failure to enumerate propagates, since an unverified id must not be created.
    """
    params = {
        'UserPoolId': user_pool_id,
        'Limit': COGNITO_LIST_USERS_PAGE_SIZE
    }
    while True:
        response = cognito_client.list_users(**params)
        existing = [user.get('Username', '') for user in response.get('Users', [])]
        collision = find_confusable_userid(user_id, existing)
        if collision is not None:
            return collision
        if 'PaginationToken' not in response:
            return None
        params['PaginationToken'] = response['PaginationToken']


def extract_user_attributes(user):
    """Extract user attributes from Cognito user object
    
    Args:
        user: Cognito user object
        
    Returns:
        Dictionary with extracted attributes
    """
    attributes = {}
    for attr in user.get('Attributes', []):
        attributes[attr['Name']] = attr['Value']
    
    return {
        'userId': user.get('Username', ''),
        'email': attributes.get('email', ''),
        'phone': attributes.get('phone_number'),
        'userStatus': user.get('UserStatus', ''),
        'enabled': user.get('Enabled', True),
        'userCreateDate': user.get('UserCreateDate').isoformat() if user.get('UserCreateDate') else None,
        'userLastModifiedDate': user.get('UserLastModifiedDate').isoformat() if user.get('UserLastModifiedDate') else None,
    }


def get_user_mfa_enabled(username):
    """Whether a Cognito user has an MFA method set up (a non-empty UserMFASettingList).

    ListUsers does not report MFA settings, so each user takes one AdminGetUser call. A user
    that no longer exists has none; any other error propagates.
    """
    try:
        response = cognito_client.admin_get_user(UserPoolId=user_pool_id, Username=username)
    except ClientError as e:
        if e.response['Error']['Code'] == 'UserNotFoundException':
            return False
        raise
    return bool(response.get('UserMFASettingList'))


#######################
# Business Logic Functions
#######################

def list_cognito_users(starting_token=None, max_results=60):
    """List all Cognito users in the user pool
    
    Args:
        starting_token: Cognito pagination token for next page (VAMS standard: startingToken)
        max_results: Maximum number of users to return
        
    Returns:
        Dictionary with users list and optional NextToken (VAMS standard)
    """
    try:
        check_cognito_enabled()
        
        logger.info(f"Listing Cognito users from pool {user_pool_id}")
        
        # Build request parameters
        params = {
            'UserPoolId': user_pool_id,
            'Limit': max_results
        }
        
        if starting_token:
            params['PaginationToken'] = starting_token
        
        # List users
        response = cognito_client.list_users(**params)
        
        # Extract user data
        users = []
        for user in response.get('Users', []):
            try:
                user_data = extract_user_attributes(user)
            except Exception as e:
                logger.warning(f"Error extracting user data: {e}")
                continue
            # Outside the per-user guard: a failed lookup fails the request rather than
            # dropping the user or reporting MFA as off
            user_data['mfaEnabled'] = get_user_mfa_enabled(user_data['userId'])
            users.append(user_data)
        
        result = {'users': users}
        
        # Add NextToken if present (VAMS standard)
        if 'PaginationToken' in response:
            result['NextToken'] = response['PaginationToken']
        
        logger.info(f"Retrieved {len(users)} Cognito users")
        return result
        
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(f"Cognito error listing users: {error_code}")
        if error_code == 'ResourceNotFoundException':
            raise VAMSGeneralErrorResponse("User pool not found")
        elif error_code == 'InvalidParameterException':
            raise VAMSGeneralErrorResponse("Invalid request parameters")
        else:
            raise VAMSGeneralErrorResponse("Error listing users")
    except Exception as e:
        logger.exception(f"Error listing Cognito users: {e}")
        raise VAMSGeneralErrorResponse("Error listing users")


def create_cognito_user(user_data, claims_and_roles):
    """Create a new Cognito user
    
    Uses Cognito's admin_create_user which auto-generates a temporary password
    and sends a welcome email to the user. This is more secure as we don't handle passwords.
    
    Args:
        user_data: Dictionary with user creation data
        claims_and_roles: User claims and roles for authorization
        
    Returns:
        CognitoUserOperationResponseModel with operation result
    """
    try:
        check_cognito_enabled()
        
        user_id = normalize_userid(user_data['userId'])
        email = user_data['email']
        # Handle both 'phone' and 'phoneNumber' keys for compatibility
        phone = user_data.get('phone') or user_data.get('phoneNumber')

        logger.info(f"Creating Cognito user {user_id} with email {email} and phone {phone}")

        # Uniqueness of appearance, checked at creation only: an id already in the pool keeps
        # working, and this is the last point where the author can still pick another one. Casbin
        # compares exact strings, so the cost of a lookalike is that an operator reading the
        # user-roles list, the constraint editor or an audit record cannot tell the two apart.
        confusable_user_id = find_confusable_pool_userid(user_id)
        if confusable_user_id is not None:
            logger.error(f"userId {user_id} reads the same as the existing user {confusable_user_id}")
            raise VAMSGeneralErrorResponse(
                "User ID is too similar to an existing user. Choose a different user ID.")

        # Build user attributes
        user_attributes = [
            {'Name': 'email', 'Value': email},
            {'Name': 'email_verified', 'Value': 'true'}
        ]
        
        if phone:
            user_attributes.extend([
                {'Name': 'phone_number', 'Value': phone},
                {'Name': 'phone_number_verified', 'Value': 'true'}
            ])
            logger.info(f"Adding phone number attribute: {phone}")
        
        # Create user - Cognito will auto-generate password and send welcome email
        response = cognito_client.admin_create_user(
            UserPoolId=user_pool_id,
            Username=user_id,
            UserAttributes=user_attributes,
            DesiredDeliveryMediums=['EMAIL']
            # MessageAction not specified - Cognito will send welcome email with temporary password
        )
        
        logger.info(f"Successfully created Cognito user {user_id}")
        
        now = utc_now().isoformat()
        return CognitoUserOperationResponseModel(
            success=True,
            message=f"User {user_id} created successfully. A welcome email with temporary password has been sent to their email.",
            userId=user_id,
            operation="create",
            timestamp=now
        )

    except VAMSGeneralErrorResponse:
        # Re-raise VAMS errors, so the reason creation was refused reaches the caller
        raise
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(f"Cognito error creating user: {error_code}")
        if error_code == 'UsernameExistsException':
            raise VAMSGeneralErrorResponse("User already exists")
        elif error_code == 'InvalidParameterException':
            raise VAMSGeneralErrorResponse("Invalid user parameters")
        else:
            raise VAMSGeneralErrorResponse("Error creating user")
    except Exception as e:
        logger.exception(f"Error creating Cognito user: {e}")
        raise VAMSGeneralErrorResponse("Error creating user")


def update_cognito_user(user_id, update_data, claims_and_roles):
    """Update an existing Cognito user's email and/or phone
    
    The update is partial: an attribute the request does not mention keeps the value it has.
    Removing the stored phone number therefore takes the explicit clearPhone instruction.
    
    Args:
        user_id: The user ID to update
        update_data: Dictionary with update data (email and/or phone, and clearPhone)
        claims_and_roles: User claims and roles for authorization
    
    Returns:
        CognitoUserOperationResponseModel with operation result
    """
    try:
        check_cognito_enabled()
        
        # Handle both 'phone' and 'phoneNumber' keys for compatibility
        phone = update_data.get('phone') or update_data.get('phoneNumber')
        clear_phone = bool(update_data.get('clearPhone'))
        
        logger.info(f"Updating Cognito user {user_id} with email {update_data.get('email')} and phone {phone}")
        
        # Build user attributes to update
        user_attributes = []
        
        if 'email' in update_data and update_data['email']:
            user_attributes.extend([
                {'Name': 'email', 'Value': update_data['email']},
                {'Name': 'email_verified', 'Value': 'true'}
            ])
        
        # Handle phone number - a value replaces it, clearPhone removes it, and a request
        # carrying neither leaves the stored number alone
        if phone:
            # Phone number provided - update it and mark as verified
            user_attributes.extend([
                {'Name': 'phone_number', 'Value': phone},
                {'Name': 'phone_number_verified', 'Value': 'true'}
            ])
            logger.info(f"Adding phone number attribute: {phone}")
        elif clear_phone:
            # Removal asked for explicitly - set to empty and mark as not verified
            user_attributes.extend([
                {'Name': 'phone_number', 'Value': ''},
                {'Name': 'phone_number_verified', 'Value': 'false'}
            ])
            logger.info("Clearing phone number (setting to empty)")
        
        # Update user attributes
        if user_attributes:
            cognito_client.admin_update_user_attributes(
                UserPoolId=user_pool_id,
                Username=user_id,
                UserAttributes=user_attributes
            )
        
        logger.info(f"Successfully updated Cognito user {user_id}")
        
        now = utc_now().isoformat()
        return CognitoUserOperationResponseModel(
            success=True,
            message=f"User {user_id} updated successfully",
            userId=user_id,
            operation="update",
            timestamp=now
        )
        
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(f"Cognito error updating user: {error_code}")
        if error_code == 'UserNotFoundException':
            raise VAMSGeneralErrorResponse("User not found")
        elif error_code == 'InvalidParameterException':
            raise VAMSGeneralErrorResponse("Invalid update parameters")
        else:
            raise VAMSGeneralErrorResponse("Error updating user")
    except Exception as e:
        logger.exception(f"Error updating Cognito user: {e}")
        raise VAMSGeneralErrorResponse("Error updating user")


def delete_cognito_user(user_id, claims_and_roles):
    """Delete a Cognito user
    
    Args:
        user_id: The user ID to delete
        claims_and_roles: User claims and roles for authorization
        
    Returns:
        CognitoUserOperationResponseModel with operation result
    """
    try:
        check_cognito_enabled()
        
        logger.info(f"Deleting Cognito user {user_id}")
        
        # Delete user
        cognito_client.admin_delete_user(
            UserPoolId=user_pool_id,
            Username=user_id
        )
        
        logger.info(f"Successfully deleted Cognito user {user_id}")
        
        now = utc_now().isoformat()
        return CognitoUserOperationResponseModel(
            success=True,
            message=f"User {user_id} deleted successfully",
            userId=user_id,
            operation="delete",
            timestamp=now
        )
        
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(f"Cognito error deleting user: {error_code}")
        if error_code == 'UserNotFoundException':
            raise VAMSGeneralErrorResponse("User not found")
        else:
            raise VAMSGeneralErrorResponse("Error deleting user")
    except Exception as e:
        logger.exception(f"Error deleting Cognito user: {e}")
        raise VAMSGeneralErrorResponse("Error deleting user")


def generate_unusable_password():
    """Return a random password that satisfies the user pool password policy.

    It is set on the account only so that the account moves to FORCE_CHANGE_PASSWORD; it is
    never returned, logged or sent, and the invitation resend replaces it with the temporary
    password Cognito generates.
    """
    required = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice(UNUSABLE_PASSWORD_SYMBOLS),
    ]
    alphabet = string.ascii_letters + string.digits + UNUSABLE_PASSWORD_SYMBOLS
    rest = [secrets.choice(alphabet) for _ in range(UNUSABLE_PASSWORD_LENGTH - len(required))]
    characters = required + rest
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def reset_user_password(user_id, claims_and_roles):
    """Reset a Cognito user's password

    Replaces the user's password with a new temporary password and emails it with the user
    pool's invitation message. admin_set_user_password with Permanent=False puts the account
    into FORCE_CHANGE_PASSWORD with a random password nobody holds, and admin_create_user with
    MessageAction RESEND then has Cognito generate a temporary password and email it. The user
    must set a new password at their next sign-in. The account itself is left in place, along
    with its sub, email, phone and other attributes.

    Args:
        user_id: The user ID to reset password for
        claims_and_roles: User claims and roles for authorization

    Returns:
        CognitoUserOperationResponseModel with operation result
    """
    try:
        check_cognito_enabled()

        logger.info(f"Resetting password for Cognito user {user_id}")

        cognito_client.admin_set_user_password(
            UserPoolId=user_pool_id,
            Username=user_id,
            Password=generate_unusable_password(),
            Permanent=False
        )
        logger.info(f"Replaced the password of user {user_id}; the account requires a password change")

        try:
            cognito_client.admin_create_user(
                UserPoolId=user_pool_id,
                Username=user_id,
                MessageAction='RESEND',
                DesiredDeliveryMediums=['EMAIL']
            )
        except ClientError as e:
            logger.exception(f"Cognito error sending the temporary password: {e.response['Error']['Code']}")
            raise VAMSGeneralErrorResponse(
                "The password was reset but the temporary password email could not be sent. "
                "Reset the password again to resend it."
            )
        logger.info(f"Sent a temporary password to user {user_id}")

        now = utc_now().isoformat()
        return CognitoUserOperationResponseModel(
            success=True,
            message=f"Password reset successfully for user {user_id}. A new temporary password has been sent to their email.",
            userId=user_id,
            operation="resetPassword",
            timestamp=now
        )

    except VAMSGeneralErrorResponse:
        # Re-raise VAMS errors
        raise
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(f"Cognito error resetting password: {error_code}")
        if error_code == 'UserNotFoundException':
            raise VAMSGeneralErrorResponse("User not found")
        elif error_code == 'InvalidParameterException':
            raise VAMSGeneralErrorResponse("Invalid reset parameters")
        else:
            raise VAMSGeneralErrorResponse("Error resetting password")
    except Exception as e:
        logger.exception(f"Error resetting user password: {e}")
        raise VAMSGeneralErrorResponse("Error resetting password")


#######################
# Request Handlers
#######################

def handle_get_request(event):
    """Handle GET requests to list Cognito users
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    query_parameters = event.get('queryStringParameters', {}) or {}
    
    try:
        # Parse and validate query parameters
        try:
            request_model = parse(query_parameters, model=ListCognitoUsersRequestModel)
            query_params = {
                'starting_token': request_model.startingToken,
                'max_results': request_model.pageSize or request_model.maxItems
            }
        except ValidationError as v:
            logger.exception(f"Validation error in query parameters: {v}")
            query_params = {
                'starting_token': query_parameters.get('startingToken'),
                'max_results': int(query_parameters.get('pageSize', 60))
            }
        
        # List users
        result = list_cognito_users(
            starting_token=query_params.get('starting_token'),
            max_results=query_params.get('max_results', 60)
        )
        
        # Convert to response models
        formatted_users = []
        for user in result.get('users', []):
            try:
                user_model = CognitoUserResponseModel(**user)
                formatted_users.append(user_model.dict())
            except ValidationError:
                # Fall back to raw user data if conversion fails
                formatted_users.append(user)
        
        log_action(event, "cognitoUserList", item_count=len(formatted_users), request_parameters={
            "startingToken": query_params.get('starting_token'),
            "pageSize": query_params.get('max_results'),
        })

        response = {'users': formatted_users}
        if 'NextToken' in result:
            response['NextToken'] = result['NextToken']
        
        return success(body=response)
        
    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": str(e)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)


def handle_post_request(event):
    """Handle POST requests to create user or reset password
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    path_parameters = event.get('pathParameters', {})
    path = event['requestContext']['http']['path']
    
    try:
        # Check if this is a password reset request
        if API_COGNITO_USER_RESET_PASSWORD.matches(path):
            # Password reset request
            user_id = path_parameters.get('userId')
            if not user_id:
                return validation_error(body={'message': "userId is required"}, event=event)

            # The stored id is the normalized one, so the lookup normalizes too
            user_id = normalize_userid(user_id)

            # Validate userId
            (valid, message) = validate({
                'userId': {
                    'value': user_id,
                    'validator': 'IDENTITY_USERID'
                }
            })
            if not valid:
                logger.error(message)
                return validation_error(body={'message': message}, event=event)
            
            # Parse request body for confirmation
            body = event.get('body')
            if isinstance(body, str):
                try:
                    body = json.loads(body) if body.strip() else {}
                except json.JSONDecodeError as e:
                    logger.exception(f"Invalid JSON in request body: {e}")
                    return validation_error(body={'message': "Invalid JSON in request body"}, event=event)

            # An absent, null or empty body carries no confirmation
            if body is None:
                body = {}

            if not isinstance(body, dict):
                logger.error("Request body is not a string or dict")
                return validation_error(body={'message': "Request body cannot be parsed"}, event=event)

            # Parse and validate reset request
            try:
                request_model = parse(body, model=ResetPasswordRequestModel)
            except ValidationError as v:
                logger.exception(f"Validation error: {v}")
                return validation_error(body={'message': validation_error_message(v)}, event=event)

            # The model default is not confirmation - the reset only runs when confirmReset is sent as true
            if not request_model.confirmReset:
                logger.error(f"Password reset for user {user_id} requested without confirmation")
                return validation_error(body={'message': "confirmReset must be true to reset password"}, event=event)

            # Reset password
            result = reset_user_password(user_id, claims_and_roles)
            
            # AUDIT LOG: Password reset
            # The temporary password is never recorded.
            log_auth_changes(event, "cognitoUserPasswordReset", {
                "userId": result.userId,
                "operation": "resetPassword"
            }, entity_id=result.userId, ids={"targetUserId": result.userId})
            
            return success(body=result.dict())
        
        else:
            # Create user request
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
                logger.error("Request body is not a string or dict")
                return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
            
            # Parse and validate the request model
            request_model = parse(body, model=CreateCognitoUserRequestModel)
            
            # Create the user
            result = create_cognito_user(
                request_model.dict(exclude_unset=True),
                claims_and_roles
            )
            
            # AUDIT LOG: User created
            log_auth_changes(event, "cognitoUserCreate", {
                "userId": result.userId,
                "operation": "create",
                "email": request_model.email,
                "phone": request_model.phone
            }, entity_id=result.userId, ids={"targetUserId": result.userId}, changes={
                "userId": result.userId,
                "email": request_model.email,
                "phone": request_model.phone,
            })
            
            return success(body=result.dict())
    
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
    """Handle PUT requests to update user
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    path_parameters = event.get('pathParameters', {})
    
    try:
        # Extract userId from path
        user_id = path_parameters.get('userId')
        if not user_id:
            return validation_error(body={'message': "userId is required"}, event=event)
        
        # The stored id is the normalized one, so the lookup normalizes too
        user_id = normalize_userid(user_id)
        
        # Validate userId
        (valid, message) = validate({
            'userId': {
                'value': user_id,
                'validator': 'IDENTITY_USERID'
            }
        })
        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)
        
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
        elif isinstance(body, dict):
            body = body
        else:
            logger.error("Request body is not a string or dict")
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
        
        # clearPhone is the explicit instruction to remove the stored number - the update model
        # carries email and phone only, so the instruction is read from the body and checked here
        clear_phone = False
        if isinstance(body, dict) and 'clearPhone' in body:
            # The dispatcher takes string values, so the JSON boolean is rendered before it is
            # checked - passed raw it is refused as the wrong type rather than read as a boolean
            instruction = str(body['clearPhone'])
            (valid, message) = validate({
                'clearPhone': {
                    'value': instruction,
                    'validator': 'BOOL'
                }
            })
            if not valid:
                logger.error(message)
                return validation_error(body={'message': message}, event=event)
            clear_phone = instruction.strip().lower() == 'true'

        if clear_phone and body.get('phone'):
            logger.error(f"Update for user {user_id} carries both a phone number and clearPhone")
            return validation_error(
                body={'message': "phone and clearPhone cannot both be sent"}, event=event)

        if clear_phone and 'email' not in body:
            # A request whose only instruction is the removal carries neither of the fields the
            # update model accepts. An email the request does carry is parsed and validated,
            # so an unusable one is reported rather than dropped
            update_data = {'clearPhone': True}
            audit_email = None
            audit_phone = None
        else:
            # Parse and validate the request model
            request_model = parse(body, model=UpdateCognitoUserRequestModel)
            update_data = request_model.dict(exclude_unset=True)
            if clear_phone:
                update_data['clearPhone'] = True
            audit_email = request_model.email
            audit_phone = request_model.phone
        
        # Update the user
        result = update_cognito_user(
            user_id,
            update_data,
            claims_and_roles
        )
        
        # AUDIT LOG: User updated
        log_auth_changes(event, "cognitoUserUpdate", {
            "userId": result.userId,
            "operation": "update",
            "email": audit_email,
            "phone": audit_phone,
            "clearPhone": clear_phone
        }, entity_id=result.userId, ids={"targetUserId": result.userId}, changes={
            "email": audit_email,
            "phone": "" if clear_phone else audit_phone,
        })
        
        return success(body=result.dict())
    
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
    """Handle DELETE requests to delete user
    
    Args:
        event: API Gateway event
        
    Returns:
        APIGatewayProxyResponseV2 response
    """
    path_parameters = event.get('pathParameters', {})
    
    try:
        # Extract userId from path
        user_id = path_parameters.get('userId')
        if not user_id:
            return validation_error(body={'message': "userId is required"}, event=event)

        # The stored id is the normalized one, so the lookup normalizes too
        user_id = normalize_userid(user_id)

        # Validate userId
        (valid, message) = validate({
            'userId': {
                'value': user_id,
                'validator': 'IDENTITY_USERID'
            }
        })
        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)
        
        # Delete the user
        result = delete_cognito_user(user_id, claims_and_roles)
        
        # AUDIT LOG: User deleted
        log_auth_changes(event, "cognitoUserDelete", {
            "userId": result.userId,
            "operation": "delete"
        }, entity_id=result.userId, ids={"targetUserId": result.userId})
        
        return success(body=result.dict())
    
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling DELETE request: {e}")
        return internal_error(event=event)


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for Cognito user service APIs"""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    
    try:
        # Check Cognito is enabled first
        check_cognito_enabled()
        
        # Parse request
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']
        
        logger.info(f"Processing {method} request for path: {path}")
        
        # Check API authorization (API-level only, no data-level checks)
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