# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import boto3
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from customConfigCommon.customAuthLoginProfile import customAuthProfileLoginWriteOverride
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from common.resourceNames import get_table_name, ResourceKeys
from common.validators import validate, normalize_userid
from customLogging.logger import safeLogger
from customLogging.auditLogging import log_auth_other, audited_handler
from models.common import (
    validation_error_message,
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse
)
from models.authLoginProfile import UpdateLoginProfileRequestModel

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="AuthLoginProfile")

claims_and_roles = {}

try:
    user_table_name = get_table_name(ResourceKeys.USER_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving user table name")
    user_table_name = None

user_table = dynamodb.Table(user_table_name) if user_table_name else None


def create_update_user(userId, email, lambdaRequestEvent):
    """Create or update the user's stored profile, applying any organization override."""
    userProfile = {
        'userId': userId,
        'email': email,
    }

    # Override with any custom organization profile information
    userProfileO = customAuthProfileLoginWriteOverride(userProfile, lambdaRequestEvent)

    # Sanity check the override result
    if userProfileO is None or not isinstance(userProfileO, dict):
        userProfileO = userProfile

    # Ensure userId was not altered by the override
    userProfileO['userId'] = userId

    user_table.put_item(Item=userProfileO)
    return userProfileO


def get_user(userId):
    """Return the stored profile for userId, or an identity-only profile when none exists."""
    response = user_table.get_item(Key={'userId': userId})
    # A profile row that has not been written yet (a first sign-in reaches the GET before
    # the POST) has no item; return the identity so the caller still receives its userId.
    return response.get("Item") or {'userId': userId}


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles

    try:
        claims_and_roles = request_to_claims(event)
        authorizerUserId = None
        if len(claims_and_roles["tokens"]) > 0:
            authorizerUserId = claims_and_roles["tokens"][0]

        pathParameters = event.get('pathParameters') or {}
        # Normalized before it is compared against the caller's identity, written as the profile
        # row's key, or used to read that row back — all three must agree on one spelling.
        pathUserId = normalize_userid(pathParameters.get('userId', ""))

        method = event['requestContext']['http']['method']

        # Tier 1 (API-level) authorization. An empty token list carries no authenticated
        # identity, so the flag stays False and the request is denied.
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            if CasbinEnforcer(claims_and_roles).enforceAPI(event):
                method_allowed_on_api = True
        if not method_allowed_on_api:
            return authorization_error()

        # Validate the path userId
        (valid, message) = validate({
            'userId': {
                'value': pathUserId,
                'validator': 'USERID'
            }
        })
        if not valid:
            return validation_error(body={'message': message}, event=event)

        # SELF-USER ROUTE: the path userId must equal the caller's own identity. No
        # object-level (Tier 2) constraint applies -- a profile is only ever read or
        # written for the authenticated caller.
        if pathUserId and method in ("POST", "GET") and authorizerUserId == pathUserId:
            if method == "POST":
                email = None
                body = event.get('body')
                if body:
                    if isinstance(body, str):
                        body = json.loads(body)
                    request = parse(body, model=UpdateLoginProfileRequestModel)
                    email = request.email
                if email is None:
                    # No email in the request (the web sign-in sends no body): start from the
                    # stored email, so a sign-in whose token has no email claim does not clear
                    # an email the user recorded earlier. A token email still replaces it in
                    # the override below.
                    email = get_user(pathUserId).get('email') or ""
                profile = create_update_user(pathUserId, email, event)

                # AUDIT LOG: User profile created/updated
                log_auth_other(event, "userProfileUpdate", {
                    "userId": pathUserId,
                    "operation": "create_update",
                    "selfAccess": True
                }, entity_id=pathUserId, ids={"targetUserId": pathUserId}, changes={"email": email})
                return success(body=profile)

            # GET
            profile = get_user(pathUserId)

            # AUDIT LOG: User profile retrieved
            log_auth_other(event, "userProfileGet", {
                "userId": pathUserId,
                "operation": "get",
                "selfAccess": True
            }, entity_id=pathUserId, ids={"targetUserId": pathUserId})
            return success(body=profile)

        # ADMINISTRATION ROUTE (viewing another user) is not implemented yet.
        return authorization_error()

    except json.JSONDecodeError as e:
        logger.exception(f"Invalid JSON in request body: {e}")
        return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
