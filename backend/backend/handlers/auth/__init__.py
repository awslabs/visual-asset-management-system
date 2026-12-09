#  Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0
import json
from customConfigCommon.customAuthClaimsCheck import customAuthClaimsCheckOverride
from common.auth.apiEvent import normalize_event
from common.validators import normalize_userid, normalize_userid_array, is_reserved_system_identity
from customLogging.logger import safeLogger
from common.constants import SYSTEM_USER_ID

logger = safeLogger()

#How a caller authenticated, as resolved by the authorizer. An API key sets vams:authMethod to
#'apiKey'; everything else -- a JWT (Cognito or external IDP), which sets nothing, and a Lambda
#cross-call, which has no authorizer -- reads as 'jwt'.
AUTH_METHOD_JWT = "jwt"
AUTH_METHOD_API_KEY = "apiKey"  # pragma: allowlist secret - constant, an auth method name, not a key

#Set to True on the claims when customAuthClaimsCheckOverride raised. CasbinEnforcer refuses every
#check for claims that carry it (handlers/authz), so the request is denied.
CLAIMS_CHECK_FAILED = "claimsCheckFailed"

def request_to_claims(request):
    normalize_event(request)

    #Lambda cross-calling input short-circuit.
    #mfaEnabled defaults to True (system/admin cross-calls run as MFA-satisfied), but a caller
    #delegating on behalf of an end user (e.g. execution re-run) MUST propagate that user's real
    #MFA state so MFA-gated roles are not silently activated for a non-MFA session. An explicit
    #boolean 'mfaEnabled' in the lambdaCrossCall payload is honored when present.
    if 'lambdaCrossCall' in request:
        cross_call = request["lambdaCrossCall"]
        mfa_value = cross_call.get("mfaEnabled", True)
        return {
            "tokens": [normalize_userid(cross_call.get("userName", SYSTEM_USER_ID))],
            "roles": [],
            "externalAttributes": [],
            "mfaEnabled": bool(mfa_value),
            "authMethod": AUTH_METHOD_JWT,
            "apiKeyId": None
        }
    elif 'requestContext' not in request or 'authorizer' not in request['requestContext']:
        return {
            "tokens": [],
            "roles": [],
            "externalAttributes": [],
            "mfaEnabled": False,
            "authMethod": AUTH_METHOD_JWT,
            "apiKeyId": None
        }

    claims = {}
    tokens = []
    roles = []
    externalAttributes = []
    mfaEnabled = False

    #Handle claims from: HTTP API JWT authorizer, HTTP API lambda authorizer (v2),
    #or REST API REQUEST lambda authorizer (flat string map under 'authorizer').
    authorizer_ctx = request['requestContext']['authorizer']
    if 'jwt' in authorizer_ctx and 'claims' in authorizer_ctx['jwt']:
        claims = authorizer_ctx['jwt']['claims']
    elif 'lambda' in authorizer_ctx:
        claims = authorizer_ctx['lambda']
    elif isinstance(authorizer_ctx, dict):
        # REST REQUEST authorizer: context is a flat map of string values.
        claims = {k: v for k, v in authorizer_ctx.items() if k != 'principalId'}
    else:
        claims = {}


    #For tokens, look at other fields if vams:tokens does not exist in claims
    if 'vams:tokens' in claims:
        tokens = json.loads(claims['vams:tokens'])
    elif 'cognito:username' in claims:
        tokens = [claims['cognito:username']]
    elif 'username' in claims:
        tokens = [claims['username']]
    elif 'sub' in claims:
        tokens = [claims['sub']]
    elif 'upn' in claims:
        tokens = [claims['upn']]
    elif 'email' in claims:
        tokens = [claims['email']]

    if 'vams:roles' in claims:
        roles = json.loads(claims['vams:roles'])
    if 'vams:externalAttributes' in claims:
        externalAttributes = json.loads(claims['vams:externalAttributes'])

    #MFA sign-in status is resolved at authorization time by the API Gateway authorizer
    #(common/auth/authorizerCore.py via the customMFATokenScopeCheckOverride hook) and
    #passed through the authorizer context as vams:mfaEnabled
    if 'vams:mfaEnabled' in claims:
        mfaValue = claims['vams:mfaEnabled']
        mfaEnabled = mfaValue == 'true' if isinstance(mfaValue, str) else bool(mfaValue)

    #Handlers that mint or seed a credential refuse the apiKey method so a key cannot be chained into
    #another key; anything but the authorizer's API-key literal reads as a JWT.
    authMethod = AUTH_METHOD_API_KEY if claims.get('vams:authMethod') == AUTH_METHOD_API_KEY else AUTH_METHOD_JWT

    #The id of the API key an API-key caller authenticated with (the authorizer's vams:apiKeyId), for a
    #handler that decides by the key itself; None for every other caller.
    apiKeyId = claims.get('vams:apiKeyId') or None

    #The token list is the caller's identity: it keys per-user lookups, is written as createdBy /
    #modifiedBy, and is what Casbin compares a constraint's userId against. Normalized here, the one
    #point every handler receives it from, so it carries the same spelling as a stored user id.
    tokens = normalize_userid_array(tokens)

    claims_and_roles = {
            "tokens": tokens,
            "roles": roles,
            "externalAttributes": externalAttributes,
            "mfaEnabled": mfaEnabled,
            "authMethod": authMethod,
            "apiKeyId": apiKeyId
        }

    #Conduct custom claims check. If a customer-supplied hook raises, the request is denied: the
    #claims are marked (CLAIMS_CHECK_FAILED) and roles emptied, and a CasbinEnforcer built from
    #marked claims refuses every Tier 1 and Tier 2 check, so the route answers 403. The caller's
    #tokens are kept so the denial is recorded against them.
    try:
        claims_and_roles = customAuthClaimsCheckOverride(claims_and_roles, request)
    except Exception as e:
        logger.exception(f"customAuthClaimsCheckOverride failed; denying the request: {e}")
        claims_and_roles["roles"] = []
        claims_and_roles[CLAIMS_CHECK_FAILED] = True

    #The reserved system identity is only ever the identity of an internal Lambda cross-call (handled
    #above, which returns before this point). A request that arrives through the API with it, or a
    #spelling that reads as it, is refused here as well as in the authorizer: the claims are marked
    #like a failed claims check, so every authorization check denies and the denial is recorded
    #against the caller's tokens.
    #The final token list is checked, after the customer hook above: a hook may rewrite the tokens.
    if any(is_reserved_system_identity(token) for token in claims_and_roles.get("tokens") or []):
        request_id = (request.get("requestContext") or {}).get("requestId", "unknown")
        logger.warning("Refusing a request that names the reserved system identity outside an internal "
                       f"cross-call (requestId={request_id}, reason=normalized match of a token to the reserved identity)")
        claims_and_roles["roles"] = []
        claims_and_roles[CLAIMS_CHECK_FAILED] = True

    return claims_and_roles
