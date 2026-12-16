# Copyright Amazon.com and its affiliates; all rights reserved.
# SPDX-License-Identifier: LicenseRef-.amazon.com.-AmznSL-1.0
# Licensed under the Amazon Software License  https://aws.amazon.com/asl/

"""Shared authorizer core logic for API Gateway HTTP and REST authorizers.

Provides unified authentication logic for:
- IP range validation (using clientIp module for XFF/CloudFront-aware resolution)
- Ignored path bypass
- API key verification with DynamoDB cache
- Cognito JWT verification
- External IDP JWT verification
"""

import json
import os
import time
import re
import hashlib
import requests
import urllib.request
from collections import OrderedDict
from typing import Dict, Any, Optional, List
import boto3
from boto3.dynamodb.conditions import Key as DDBKey
from botocore.config import Config as BotoConfig

# Import libraries for different JWT verification methods
from joserfc import jwt as joserfc_jwt
from joserfc import jwk as joserfc_jwk
from joserfc import jws as joserfc_jws
import jwt as pyjwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.backends import default_backend
import base64

from common.auth.apiEvent import strip_custom_domain_base_path
from common.auth.clientIp import resolve_client_ip, is_ip_authorized
from common.resourceNames import ResourceKeys, get_table_name
from common.validators import normalize_userid, is_reserved_system_identity
from customLogging.logger import safeLogger

logger = safeLogger()

# Failure kinds an unauthorized authenticate_request result carries in "failure" (issue #1212).
# UNAUTHENTICATED means the credential itself did not authenticate (missing, malformed,
# expired, badly signed, unknown, disabled): signing in again or presenting a new credential
# can fix it, so the REST authorizer answers it with API Gateway's 401. Every other denial is
# FORBIDDEN and stays a 403 Deny: a blocked IP, a credential that authenticated but carries
# no roles, a configuration fault, a key-set outage, an unexpected error. An outage or a
# configuration fault must not tell clients to re-authenticate, and a result without a
# failure kind is read as FORBIDDEN, so the default stays a Deny.
FAILURE_UNAUTHENTICATED = "unauthenticated"
FAILURE_FORBIDDEN = "forbidden"


class TokenVerificationUnavailableError(Exception):
    """The authorizer could not evaluate a token, as opposed to rejecting it.

    Raised by the JWT verifiers when the signing key set cannot be fetched (JWKS or
    discovery failure) or when the verifier is missing its configuration. Neither says
    anything about the caller's token, so authenticate_request maps it to FAILURE_FORBIDDEN
    instead of the 401 a rejected token gets.
    """


class ApiKeyLookupUnavailableError(Exception):
    """The API key table could not be read and no cached record exists for the key.

    Kept distinct from a "not found" result (None) so a DynamoDB outage is answered with a
    403 Deny rather than the 401 an unknown key gets (issue #1212).
    """


def _denied(reason: str, failure: str) -> dict:
    return {"authorized": False, "context": None, "reason": reason, "failure": failure}


# Environment Variables - Retrieved at module load time
AWS_REGION = os.environ.get('AWS_REGION')
AUTH_MODE = os.environ.get('AUTH_MODE', '').lower()

# Fronting configuration
API_FRONTED = os.environ.get("API_FRONTED", "none")  # "cloudfront" | "alb" | "none"

# Cognito Configuration
USER_POOL_ID = os.environ.get('USER_POOL_ID')
APP_CLIENT_ID = os.environ.get('APP_CLIENT_ID')
COGNITO_BASE_URL = os.environ.get('COGNITO_BASE_URL')

# External IDP Configuration
JWT_ISSUER_URL = os.environ.get('JWT_ISSUER_URL')
JWT_AUDIENCE = os.environ.get('JWT_AUDIENCE')

# External IDP claim settings (config: useExternalOAuthIdp.lambdaAuthorizorJWTAudienceClaims and
# .lambdaAuthorizorJWTUserIdClaim). Parsed below, once the logger exists.
JWT_AUDIENCE_CLAIMS_ENV = os.environ.get('JWT_AUDIENCE_CLAIMS')
JWT_USER_ID_CLAIM_ENV = os.environ.get('JWT_USER_ID_CLAIM')

# The claims an external token's audience may be read from, and the default list. An Amazon
# Cognito user pool access token, for one, carries client_id and no aud.
SUPPORTED_JWT_AUDIENCE_CLAIMS = ('aud', 'client_id')
DEFAULT_JWT_AUDIENCE_CLAIMS = ['aud']

# A user id claim name, matching the getConfig() validation in infra/config/config.ts. A name under
# the reserved 'vams:' prefix is refused (any letter case): those claims never reach the context.
JWT_USER_ID_CLAIM_PATTERN = re.compile(r'^(?!vams:)[A-Za-z0-9_:.\-]+$', re.IGNORECASE)

# Additional token audiences. Each is a JSON array of strings, set by CDK only when
# the operator lists extra audiences (app.authProvider.<provider>.additionalTokenAudiences), so an
# unset variable means the primary audience above is the only one accepted.
ADDITIONAL_APP_CLIENT_IDS_ENV = os.environ.get('ADDITIONAL_APP_CLIENT_IDS')
JWT_ADDITIONAL_AUDIENCES_ENV = os.environ.get('JWT_ADDITIONAL_AUDIENCES')

# Authorizer Configuration
ALLOWED_IP_RANGES_ENV = os.environ.get('ALLOWED_IP_RANGES')
IGNORED_PATHS_ENV = os.environ.get('IGNORED_PATHS')


# Parse JSON environment variables
def parse_allowed_ip_ranges(raw: Optional[str]) -> Optional[List]:
    """Parse ALLOWED_IP_RANGES into the list of [min, max] ranges the IP check compares against.

    Unset or empty means no IP restriction ([]). A value that is set but is not a JSON array
    yields None, which the IP check answers by admitting no caller: CDK always writes a JSON
    array, so only a hand-edited function environment reaches this, and it is logged at ERROR
    naming the variable. Entries of a valid array are checked one by one in is_ip_authorized.
    """
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.error("Failed to parse ALLOWED_IP_RANGES environment variable; every request is refused "
                     "until it is a JSON array of [min, max] ranges")
        return None
    if not isinstance(value, list):
        logger.error("ALLOWED_IP_RANGES is not a JSON array; every request is refused until it is a "
                     "JSON array of [min, max] ranges")
        return None
    return value


ALLOWED_IP_RANGES = parse_allowed_ip_ranges(ALLOWED_IP_RANGES_ENV)

try:
    IGNORED_PATHS = json.loads(IGNORED_PATHS_ENV) if IGNORED_PATHS_ENV else []
except json.JSONDecodeError:
    logger.error("Failed to parse IGNORED_PATHS environment variable")
    IGNORED_PATHS = []


def parse_jwt_audience_claims(raw: Optional[str]) -> Optional[List[str]]:
    """The JWT_AUDIENCE_CLAIMS value as a list of claim names, or None when it is malformed.

    Unset or empty is the default ['aud']. Otherwise a JSON array of distinct names from
    SUPPORTED_JWT_AUDIENCE_CLAIMS, at least one. A malformed value is None rather than a
    fallback, so verify_external_jwt refuses every token instead of running a check nobody
    configured.
    """
    if raw is None or raw.strip() == '':
        return list(DEFAULT_JWT_AUDIENCE_CLAIMS)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if (
        not isinstance(value, list)
        or len(value) == 0
        or any(name not in SUPPORTED_JWT_AUDIENCE_CLAIMS for name in value)
        or len(set(value)) != len(value)
    ):
        return None
    return value


def parse_jwt_user_id_claim(raw: Optional[str]) -> Optional[str]:
    """The JWT_USER_ID_CLAIM value: '' when not set, the claim name, or None when it is malformed."""
    if raw is None or raw.strip() == '':
        return ''
    if not JWT_USER_ID_CLAIM_PATTERN.fullmatch(raw):
        return None
    return raw


JWT_AUDIENCE_CLAIMS = parse_jwt_audience_claims(JWT_AUDIENCE_CLAIMS_ENV)
if JWT_AUDIENCE_CLAIMS is None:
    logger.error("Invalid JWT_AUDIENCE_CLAIMS environment variable; external tokens will be refused")

JWT_USER_ID_CLAIM = parse_jwt_user_id_claim(JWT_USER_ID_CLAIM_ENV)
if JWT_USER_ID_CLAIM is None:
    logger.error("Invalid JWT_USER_ID_CLAIM environment variable; external tokens will be refused")

def parse_additional_audiences(raw: Optional[str], env_name: str) -> List[str]:
    """Parse an additional-audience environment variable into a list of exact audience values.

    Fails closed: a value that is not a JSON array yields an empty list (only the primary
    audience is then accepted), and an entry that is not a non-empty string, or is a wildcard,
    is dropped. config.ts rejects all of these at synth time, so they reach here only through a
    hand-edited function environment. Matching is exact string equality; no pattern is ever
    interpreted.
    """
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.error(f"Failed to parse {env_name} environment variable; no additional audiences accepted")
        return []
    if not isinstance(value, list):
        logger.error(f"{env_name} is not a JSON array; no additional audiences accepted")
        return []
    audiences = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip() or '*' in entry:
            logger.error(f"{env_name} carries an entry that is not an exact audience value; it is ignored")
            continue
        if entry not in audiences:
            audiences.append(entry)
    return audiences


ADDITIONAL_APP_CLIENT_IDS = parse_additional_audiences(ADDITIONAL_APP_CLIENT_IDS_ENV, 'ADDITIONAL_APP_CLIENT_IDS')
JWT_ADDITIONAL_AUDIENCES = parse_additional_audiences(JWT_ADDITIONAL_AUDIENCES_ENV, 'JWT_ADDITIONAL_AUDIENCES')

# API Key Configuration
API_KEY_HASH_INDEX_NAME = 'apiKeyHashIndex'  # pragma: allowlist secret
API_KEY_CACHE_TTL = 15  # seconds before a cached entry expires
# How long past its expiry a cached API key record still answers when the lookup itself fails.
# Past that the key's status is unknown and the lookup is refused (ApiKeyLookupUnavailableError).
API_KEY_STALE_FALLBACK_SECONDS = 2 * API_KEY_CACHE_TTL

# User Roles Configuration
USER_ROLES_CACHE_TTL = 60  # seconds before a cached entry expires
# An empty role list expires sooner than a populated one. The API-key branch DENIES a
# request whose user resolves to no roles, so a full-TTL empty entry keeps denying a machine
# identity for a minute after its role was granted, while a short window still bounds how
# often a roleless identity re-reads the table.
#
# This value is not the grant latency an operator sees. API Gateway caches the policy this
# authorizer returns -- a Deny included -- for authorizerResultTtlInSeconds, which the
# authenticated security scheme sets to 30 seconds keyed on the Authorization header (see
# infra buildOpenApiSpec.ts), and an API key travels in that same header. So the authorizer
# cache is the dominating term: this TTL removes the extra minute the role cache would add,
# leaving a floor of about 30 seconds rather than 5. A value below the authorizer cache
# shortens nothing an operator can observe; a value above it puts the role cache back in
# charge of the window.
#
# A roleless API key is still a Deny (403), so the window above applies to it. A credential
# that does not authenticate at all is not answered with a policy: the REST authorizer
# raises "Unauthorized" (401, issue #1212). Either way the cache key is the Authorization
# header, so a new or refreshed credential is a new key and is never answered from an
# earlier result for a different credential.
USER_ROLES_EMPTY_CACHE_TTL = 5  # seconds before a cached EMPTY role list expires

# Upper bound on entries held in each of the two per-request caches below.
API_KEY_CACHE_MAX_ENTRIES = 1000
USER_ROLES_CACHE_MAX_ENTRIES = 1000

# DynamoDB client for API key lookups (only initialized if table configured)
_dynamodb_resource = None
_api_key_table = None
_user_roles_table = None

# Per-key cache: maps apiKeyHash -> { "record": DynamoDB item or None, "expiry": timestamp }
# - On cache hit (fresh): return cached record immediately (no DynamoDB call)
# - On cache miss (no entry): query GSI once, cache the result (record or None for not-found)
# - On cache miss (expired entry): query GSI once, update cache
# - None record means "we looked and it doesn't exist" — prevents repeated lookups for bad keys
# Bounded and insertion-ordered: the cache key is the hash of a caller-supplied header value,
# so entries are added for keys that can never be hit again (see _cache_store).
_api_key_cache = OrderedDict()

# Per-user cache: maps userId -> { "roles": [roleName, ...], "expiry": timestamp }
# An empty role list is cached too, so a user with no roles does not re-query the table on
# every request, but only for USER_ROLES_EMPTY_CACHE_TTL. Bounded on the same terms as the
# API key cache.
_user_roles_cache = OrderedDict()


def _cache_store(cache: OrderedDict, key: str, value: dict, max_entries: int) -> None:
    """Insert into a size-bounded, insertion-ordered cache.

    The cache key of both caches below derives from a caller-supplied value, so an unbounded
    dict keeps growing for the life of the container with entries that can never be hit
    again. At capacity, entries whose expiry has already passed are dropped first and then
    the oldest insertions, so a stream of distinct keys evicts itself instead of the cache
    growing without limit.

    Expired entries are deliberately kept while the cache is below capacity: both lookups
    fall back to an expired entry when the table read fails, which is what stops a transient
    DynamoDB error from dropping a live identity's roles.
    """
    cache.pop(key, None)
    if len(cache) >= max_entries:
        current_time = time.time()
        for expired_key in [k for k, v in cache.items() if v.get('expiry', 0) <= current_time]:
            cache.pop(expired_key, None)
    while len(cache) >= max_entries:
        cache.popitem(last=False)
    cache[key] = value


def _get_api_key_table():
    global _dynamodb_resource, _api_key_table
    if _api_key_table is None:
        try:
            table_name = get_table_name(ResourceKeys.API_KEY_STORAGE_TABLE)
            _dynamodb_resource = boto3.resource('dynamodb', config=BotoConfig(retries={'max_attempts': 3, 'mode': 'adaptive'}))
            _api_key_table = _dynamodb_resource.Table(table_name)
        except Exception as e:
            logger.error(f"Failed to resolve API_KEY_STORAGE_TABLE name: {e}")
            return None
    return _api_key_table

def _get_user_roles_table():
    global _dynamodb_resource, _user_roles_table
    if _user_roles_table is None:
        try:
            table_name = get_table_name(ResourceKeys.USER_ROLES_STORAGE_TABLE)
            if _dynamodb_resource is None:
                _dynamodb_resource = boto3.resource('dynamodb', config=BotoConfig(retries={'max_attempts': 3, 'mode': 'adaptive'}))
            _user_roles_table = _dynamodb_resource.Table(table_name)
        except Exception as e:
            logger.error(f"Failed to resolve USER_ROLES_STORAGE_TABLE name: {e}")
            return None
    return _user_roles_table

def _lookup_api_key_by_hash(key_hash: str):
    """
    Look up an API key record by hash using a per-key cache.

    Cache behavior:
    - Fresh cache hit: return immediately (no DynamoDB call)
    - Expired or missing: query DynamoDB GSI once, cache result for API_KEY_CACHE_TTL seconds
    - Not-found keys are cached as None to prevent DDOS of DynamoDB with invalid keys
    - Query failure: the cached record answers until API_KEY_STALE_FALLBACK_SECONDS past its
      expiry; otherwise ApiKeyLookupUnavailableError
    """
    current_time = time.time()
    cached = _api_key_cache.get(key_hash)

    if cached and current_time < cached['expiry']:
        # Cache hit — return record (may be None for known-missing keys)
        return cached['record']

    # Cache miss or expired — query DynamoDB GSI
    api_key_table = _get_api_key_table()
    if not api_key_table:
        # Not a "no such key" answer: the lookup could not run, so the caller must not read
        # it as an unknown key (a 401) -- see ApiKeyLookupUnavailableError.
        raise ApiKeyLookupUnavailableError("API key table not available")

    try:
        response = api_key_table.query(
            IndexName=API_KEY_HASH_INDEX_NAME,
            KeyConditionExpression=DDBKey('apiKeyHash').eq(key_hash)
        )
        items = response.get('Items', [])
        record = items[0] if items else None

        # Cache the result (including None for not-found)
        _cache_store(
            _api_key_cache,
            key_hash,
            {'record': record, 'expiry': current_time + API_KEY_CACHE_TTL},
            API_KEY_CACHE_MAX_ENTRIES,
        )
        return record
    except Exception as e:
        logger.error(f"Failed to query API key by hash: {str(e)}")
        # On error, return the cached record if it expired no more than
        # API_KEY_STALE_FALLBACK_SECONDS ago. With nothing cached, or only an older entry, the
        # key's status is unknown, which is not the same as "not found".
        if cached and current_time < cached['expiry'] + API_KEY_STALE_FALLBACK_SECONDS:
            return cached['record']
        raise ApiKeyLookupUnavailableError("API key lookup failed") from e

def _lookup_user_roles(user_id: str) -> List[str]:
    """
    Look up the role names assigned to a user, using a per-user cache.

    Cache behavior mirrors the API key cache:
    - Fresh cache hit: return immediately (no DynamoDB call)
    - Expired or missing: query the user roles table once, cache for USER_ROLES_CACHE_TTL
    - An empty list is cached for the shorter USER_ROLES_EMPTY_CACHE_TTL: it is the result a
      role grant changes, and the API-key branch denies on it, so a machine identity must
      not keep being denied for the full window after its role is assigned. What an
      operator observes is floored by the 30-second API Gateway authorizer result cache,
      which replays the Deny for the same Authorization header without calling this
      function at all

    Returns an empty list when the table is unavailable or the query fails. Roles are
    informational in the authorizer context (Casbin re-reads a user's roles from DynamoDB
    when building policy), so a lookup failure degrades the context rather than denying a
    request that authorization would otherwise allow.

    The user id is normalized before it is used, because a user-role row is written with the
    normalized id and the id reaching here is whatever the IDP issued. Normalizing at this
    one point covers both callers and keys the cache on one spelling per identity.
    """
    if not user_id:
        return []

    user_id = normalize_userid(user_id)
    current_time = time.time()
    cached = _user_roles_cache.get(user_id)

    if cached and current_time < cached['expiry']:
        return cached['roles']

    user_roles_table = _get_user_roles_table()
    if not user_roles_table:
        logger.warning("User roles table not available; authorizer context roles will be empty")
        return cached['roles'] if cached else []

    try:
        # Paged to exhaustion: one query returns at most 1 MB, and a user with more role
        # assignments than that would otherwise have vams:roles silently truncated. Reading
        # the PRESENCE of LastEvaluatedKey is how DynamoDB reports the end of a listing, and
        # it also keeps the loop finite against a stubbed reader whose .get() answers every
        # key with a truthy mock.
        roles = []
        query_kwargs = {'KeyConditionExpression': DDBKey('userId').eq(user_id)}
        while True:
            response = user_roles_table.query(**query_kwargs)
            roles.extend(
                r.get('roleName', '') for r in response.get('Items', []) if r.get('roleName'))
            if 'LastEvaluatedKey' not in response:
                break
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']

        ttl = USER_ROLES_CACHE_TTL if roles else USER_ROLES_EMPTY_CACHE_TTL
        _cache_store(
            _user_roles_cache,
            user_id,
            {'roles': roles, 'expiry': current_time + ttl},
            USER_ROLES_CACHE_MAX_ENTRIES,
        )
        return roles
    except Exception as e:
        logger.error(f"Failed to query roles for user: {str(e)}")
        # On error, fall back to the cached roles if present (even if expired), else empty
        return cached['roles'] if cached else []


# MFA sign-in check hook (customConfigCommon is a customer-customizable module: Cognito
# MFA-preference check by default, external OAuth IDP logic slot for external mode)
try:
    from customConfigCommon.customAuthClaimsCheck import customMFATokenScopeCheckOverride
except Exception:
    customMFATokenScopeCheckOverride = None
    logger.error("customAuthClaimsCheck module not available; MFA check disabled")


def resolve_mfa_enabled(username: str, claims: Dict[str, Any], event: dict) -> bool:
    """
    Resolve whether the user signed in with MFA via the customizable
    customMFATokenScopeCheckOverride hook. Runs at authorization time so the result
    can be passed to handler lambdas through the authorizer context. Returns False
    when the hook is unavailable or raises.
    """
    if not customMFATokenScopeCheckOverride or not username:
        return False
    try:
        return bool(customMFATokenScopeCheckOverride(username, claims, event))
    except Exception as e:
        logger.error(f"MFA check hook failed, defaulting to false: {str(e)}")
        return False


# Cache for public keys to avoid fetching them on every request
# Download them only on cold start as per AWS best practices
# https://aws.amazon.com/blogs/compute/container-reuse-in-lambda/
# Maps cache_key -> {"keys": [...], "expiry": timestamp, "fetched": timestamp}. The expiry is
# held per entry, matching _api_key_cache and jwks_uri_cache: a single module-wide expiry
# scalar is reset by a fetch under any cache_key, which extends the freshness window of every
# other entry and can serve a stale key set past its own TTL.
keys_cache = {}
CACHE_TTL = 60 * 60  # 1 hour in seconds

# Minimum age a cached key set must reach before a `kid` miss may force a refetch. An issuer
# signing-key rotation puts a kid in circulation that a warm container's cached set does not
# contain, and that entry stays fresh for CACHE_TTL, so without a refetch every validly
# signed new-kid token is denied for the rest of that window. The floor bounds the JWKS
# request rate an unknown kid can drive to one per key set per container per interval.
JWKS_MIN_REFETCH_INTERVAL_SECONDS = 60

# Timeout for JWKS and OpenID discovery HTTP fetches. urlopen with no timeout inherits the
# process-wide default socket timeout, which is None, so a black-holed endpoint blocks the
# authorizer until the Lambda timeout instead of failing fast.
JWKS_FETCH_TIMEOUT_SECONDS = 10

# Resolved JWKS URI per external issuer, cached so OpenID Connect discovery is not
# performed on the hot path of every authenticated request. Maps issuer_url ->
# {"jwks_uri": str, "expiry": timestamp}.
jwks_uri_cache = {}


def _cached_jwks_keys(cache_key: str, current_time: float) -> Optional[List[Dict[str, Any]]]:
    """The cached key set for cache_key while its own expiry is still in the future."""
    entry = keys_cache.get(cache_key)
    if entry and current_time < entry['expiry']:
        return entry['keys']
    return None


def _jwks_refetch_is_rate_limited(cache_key: str, current_time: float) -> bool:
    """True when cache_key was fetched too recently to be force-refetched again."""
    entry = keys_cache.get(cache_key)
    if not entry:
        return False
    return (current_time - entry.get('fetched', 0)) < JWKS_MIN_REFETCH_INTERVAL_SECONDS


def _store_jwks_keys(cache_key: str, keys: List[Dict[str, Any]], current_time: float) -> None:
    keys_cache[cache_key] = {
        'keys': keys,
        'expiry': current_time + CACHE_TTL,
        'fetched': current_time,
    }


def _key_for_kid(keys: Optional[List[Dict[str, Any]]], kid: str) -> Optional[Dict[str, Any]]:
    """The JWK carrying this kid, or None when the set does not contain it."""
    for key in keys or []:
        if key.get('kid') == kid:
            return key
    return None

# URL Templates
COGNITO_JWKS_URL_TEMPLATE = "{cognito_base_url}/{user_pool_id}/.well-known/jwks.json"
EXTERNAL_JWKS_URL_TEMPLATE = "{issuer_url}/.well-known/jwks.json"
OPENID_DISCOVERY_TEMPLATE = "{issuer_url}/.well-known/openid-configuration"


def _path_from_method_arn(method_arn: str) -> str:
    """Extract the resource path from a REST authorizer methodArn.

    methodArn form: arn:partition:execute-api:region:acct:apiId/STAGE/VERB/res/path...
    Returns "/res/path" (leading slash), or "" if it cannot be parsed.
    """
    if not method_arn:
        return ""
    _, _, tail = method_arn.partition(":execute-api:")
    parts = tail.split("/") if tail else []
    # parts = [ "region:acct:apiId", STAGE, VERB, <path segments...> ]
    if len(parts) <= 3:
        return ""
    return "/" + "/".join(parts[3:])


def _resolve_request_path(event: dict) -> str:
    """The stage-relative request path the ignored-path check compares.

    A REST REQUEST-authorizer event carries ``methodArn``
    (".../{apiId}/{stage}/{verb}/{resource path}"), which API Gateway generates from the
    routed request. It names the stage and never a custom domain's base path, so it is
    stage-relative on every host: execute-api, CloudFront and the REST API custom domain,
    where the event's ``path`` instead keeps the base path ("/api/api/version" for the
    "/api/version" route). It is also the ARN the returned policy is evaluated against, so
    the bypass decision and the REST authorizer's scoped ignored-path Allow are computed from
    the same value. It is therefore read first.

    Without a methodArn (a proxy-shaped event), ``requestContext.http.path`` is used as
    given, since normalize_event already made it stage-relative, and a raw top-level
    ``path`` goes through strip_custom_domain_base_path, which removes the base path only
    for an event API Gateway routed through the configured custom domain.
    """
    method_arn_path = _path_from_method_arn(event.get("methodArn", ""))
    if method_arn_path:
        return method_arn_path
    request_context = event.get("requestContext") or {}
    http_path = (request_context.get("http") or {}).get("path")
    if http_path:
        return http_path
    return strip_custom_domain_base_path(event, event.get("path") or "") or ""


def is_path_ignored(path: str) -> bool:
    """
    Check if the request path should bypass authentication (the IP check still applies).

    Matches an ignored path exactly. The path is the stage-relative one
    _resolve_request_path returns ("/api/version", not "/api/api/version", on every host),
    so it is directly comparable to a configured entry. The comparison stays an equality
    test: a prefix or suffix test would let a greedy "{proxy+}" route whose tail spells an
    ignored path (e.g. ".../download/stream/api/version") bypass authentication.
    """
    if not path:
        return False
    for ignored in IGNORED_PATHS:
        if not ignored:
            continue
        # Compare against a single-leading-slash form of the configured entry so an entry
        # written without one still matches the resolved path.
        if path == "/" + ignored.lstrip("/"):
            return True
    return False


def extract_token_from_header(event: Dict[str, Any]) -> Optional[str]:
    """
    Extract JWT token from Authorization header
    """
    headers = event.get('headers', {})
    authorization_header = headers.get('Authorization') or headers.get('authorization')

    if not authorization_header:
        return None

    # Check if the header follows the "Bearer <token>" format
    match = re.match(r'^Bearer\s+(.*)$', authorization_header, re.IGNORECASE)
    if not match:
        return None

    return match.group(1)


def _api_key_expiry_denial(expires_at: str, api_key_id: str) -> Optional[str]:
    """
    Evaluate a stored API key expiresAt value, returning a denial reason or None.

    Accepts both formats the API key models accept — an ISO 8601 datetime
    ("2026-12-31T23:59:59Z") and a date-only value ("2026-12-31") — and reads a value
    carrying no UTC offset as UTC, so a date-only expiry compares instead of raising.
    A value that cannot be evaluated denies: expiry is the only lifetime bound on an
    API key (isActive is a separate manual flag), so an unreadable value must not read
    as "no expiry" and extend the credential indefinitely. The raw value is not logged.
    """
    from datetime import datetime, timezone
    try:
        try:
            expiry = datetime.fromisoformat(expires_at.replace('Z', '+00:00'))
        except (ValueError, TypeError):
            expiry = datetime.strptime(expires_at, '%Y-%m-%d')
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, AttributeError) as e:
        logger.warning(f"API key expiresAt could not be evaluated, denying key {api_key_id}: {e}")
        return 'API key expiry could not be evaluated'

    if datetime.now(timezone.utc) > expiry:
        logger.info(f"API key has expired: {api_key_id}")
        return 'API key has expired'
    return None


def verify_api_key(raw_key: str) -> Optional[Dict[str, Any]]:
    """
    Verify an API key by hashing it and looking up the hash via per-key cache.
    Each key is cached individually for API_KEY_CACHE_TTL seconds after first lookup.
    Invalid keys are cached as None to prevent DynamoDB DDOS.
    Returns a synthetic claims dict if valid, a denial dict ({'denied': True, 'reason',
    'failure'}) if the key matched but may not be used or could not be checked, and None
    when no key matches (the caller then falls through to the JWT path, which rejects it).

    Failure kinds (issue #1212): a disabled key, an expired key, an unreadable expiry and a
    key with no userId are FAILURE_UNAUTHENTICATED, the same 401 an unknown key gets, so the
    status code does not reveal which keys exist. A key that authenticates but whose user
    has no roles, and every case where the lookup itself could not run, are
    FAILURE_FORBIDDEN.
    """
    try:
        user_roles_table = _get_user_roles_table()
        if not user_roles_table:
            logger.warning("API key user roles table not available, denying API key auth")
            return {'denied': True, 'reason': 'API key verification unavailable',
                    'failure': FAILURE_FORBIDDEN}

        # Hash the incoming key
        key_hash = hashlib.sha256(raw_key.encode('utf-8')).hexdigest()

        # Look up from cache (cache misses do NOT trigger refresh)
        try:
            api_key_record = _lookup_api_key_by_hash(key_hash)
        except ApiKeyLookupUnavailableError as e:
            logger.error(f"API key lookup unavailable: {str(e)}")
            return {'denied': True, 'reason': 'API key verification unavailable',
                    'failure': FAILURE_FORBIDDEN}
        if not api_key_record:
            return None  # No match — fall through to JWT

        # Check isActive
        if api_key_record.get('isActive') != 'true':
            logger.info(f"API key is disabled: {api_key_record.get('apiKeyId')}")
            return {'denied': True, 'reason': 'API key is disabled',
                    'failure': FAILURE_UNAUTHENTICATED}

        # Check expiration
        expires_at = api_key_record.get('expiresAt', '')
        if expires_at:
            expiry_denial = _api_key_expiry_denial(expires_at, api_key_record.get('apiKeyId'))
            if expiry_denial:
                return {'denied': True, 'reason': expiry_denial,
                        'failure': FAILURE_UNAUTHENTICATED}

        # Look up userId roles
        user_id = api_key_record.get('userId', '')
        if not user_id:
            logger.error(f"API key has no userId: {api_key_record.get('apiKeyId')}")
            return {'denied': True, 'reason': 'API key has no userId configured',
                    'failure': FAILURE_UNAUTHENTICATED}

        # A key tied to the reserved system identity is refused like a key with no user.
        if is_reserved_system_identity(user_id):
            logger.warning(f"API key names the reserved system identity: {api_key_record.get('apiKeyId')}")
            return {'denied': True, 'reason': 'API key has no userId configured',
                    'failure': FAILURE_UNAUTHENTICATED}

        # Roles come from the same per-user helper the JWT path uses, so the two cannot
        # drift. It pages the query to exhaustion -- one query returns at most 1 MB, and a
        # machine identity holding more role assignments than that would otherwise carry a
        # silently short vams:roles -- and caches the result per user.
        role_names = _lookup_user_roles(user_id)
        if not role_names:
            logger.info(f"No roles found for API key userId: {user_id}")
            return {'denied': True, 'reason': f'No roles for API key user {user_id}',
                    'failure': FAILURE_FORBIDDEN}

        # Build synthetic claims context
        claims = {
            'sub': user_id,
            'cognito:username': user_id,
            'vams:tokens': json.dumps([user_id]),
            'vams:roles': json.dumps(role_names),
            'vams:apiKeyId': api_key_record.get('apiKeyId', ''),
            'vams:authMethod': 'apiKey',
        }
        logger.info(f"API key authenticated successfully for user: {user_id}")
        return claims

    except Exception as e:
        logger.error(f"API key verification error: {str(e)}")
        # An unexpected error says nothing about the key, so it denies as FORBIDDEN rather
        # than falling through to the JWT path, where a vams_ value is always rejected and
        # would read as an unauthenticated (401) credential.
        return {'denied': True, 'reason': 'API key verification error',
                'failure': FAILURE_FORBIDDEN}


def _non_blank(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ''


# Authorizer context keys with this prefix are set only by the authorizer itself (identity,
# roles, MFA state, credential type); a verified token's claims never supply them.
RESERVED_CONTEXT_KEY_PREFIX = 'vams:'


def _is_reserved_context_key(key: Any) -> bool:
    return str(key).lower().startswith(RESERVED_CONTEXT_KEY_PREFIX)


# Claims an OAuth access token names its client with. A token whose user identity equals one of
# them was issued to the client itself (a client_credentials grant), not to a user.
_CLIENT_IDENTIFIER_CLAIMS = ('client_id', 'azp', 'cid')

# Claim values by which common IdPs mark a token issued to an application rather than a user:
# Auth0 client credentials grant ('gty'), Microsoft Entra ID app-only token ('idtyp').
_MACHINE_TOKEN_CLAIM_MARKERS = (
    ('gty', 'client-credentials'),
    ('idtyp', 'app'),
)
# Keycloak names a client's service account user 'service-account-<client id>'.
_MACHINE_TOKEN_USERNAME_PREFIXES = (
    ('preferred_username', 'service-account-'),
)


def _is_machine_token(claims: Dict[str, Any]) -> bool:
    """Whether claims carry a known app-only (machine-to-machine) token marker."""
    for claim, value in _MACHINE_TOKEN_CLAIM_MARKERS:
        if claims.get(claim) == value:
            return True
    for claim, prefix in _MACHINE_TOKEN_USERNAME_PREFIXES:
        claim_value = claims.get(claim)
        if isinstance(claim_value, str) and claim_value.startswith(prefix):
            return True
    return False


def _external_token_names_a_user(claims: Dict[str, Any]) -> bool:
    """Whether an external IdP token accepted through an additional audience identifies a user.

    A token that names JWT_AUDIENCE (read through lambdaAuthorizorJWTAudienceClaims, 'aud' or
    'client_id') is not checked here: that is the web app's own audience. A token accepted only
    through JWT_ADDITIONAL_AUDIENCES must carry the identity claim the authorizer resolves the
    user from (resolve_user_id: the configured user id claim, else cognito:username, then
    username, then sub), that identity must not be the token's own client identifier, and the
    token must carry no known machine-token marker (_is_machine_token). The markers cover common
    IdPs only, so the configuration still has to list audiences of user sign-in clients.
    """
    if JWT_AUDIENCE and matched_external_audience(claims) == JWT_AUDIENCE:
        return True
    identity = resolve_user_id(claims)
    if not _non_blank(identity) or _is_machine_token(claims):
        return False
    client_ids = {claims.get(c) for c in _CLIENT_IDENTIFIER_CLAIMS if _non_blank(claims.get(c))}
    return identity not in client_ids


def accepted_cognito_client_ids() -> List[str]:
    """The Cognito app client ids whose tokens the API accepts: the web client first, then the
    configured additional clients. Read at call time so it follows the module
    configuration."""
    accepted = [APP_CLIENT_ID] if APP_CLIENT_ID else []
    for client_id in ADDITIONAL_APP_CLIENT_IDS:
        if client_id not in accepted:
            accepted.append(client_id)
    return accepted


def accepted_external_audiences() -> List[str]:
    """The external IdP audiences the API accepts: the configured JWT_AUDIENCE first, then the
    configured additional audiences."""
    accepted = [JWT_AUDIENCE] if JWT_AUDIENCE else []
    for audience in JWT_ADDITIONAL_AUDIENCES:
        if audience not in accepted:
            accepted.append(audience)
    return accepted


def token_audience_for_audit(claims: Dict[str, Any]) -> Optional[str]:
    """The accepted audience a verified token was issued to, for the authorization audit record.

    Cognito: the app client id ('aud' of an ID token, 'client_id' of an access token). External
    IdP: the accepted audience the token names through the configured audience claims (a token
    may carry several in 'aud').
    Never any other token content. None when the claims carry no accepted audience (API keys).
    """
    if not claims:
        return None
    if AUTH_MODE == 'cognito':
        value = claims.get('aud') or claims.get('client_id')
        return value if isinstance(value, str) and value in accepted_cognito_client_ids() else None
    if AUTH_MODE == 'external':
        return matched_external_audience(claims)
    return None


def verify_cognito_jwt(token: str) -> Optional[Dict[str, Any]]:
    """
    Verify Cognito JWT token using joserfc library

    Returns the claims of a token that verifies and None for a token that is rejected
    (malformed, unknown kid after a refetch, bad signature, expired, wrong aud, iss or
    token_use). Raises TokenVerificationUnavailableError when the token could not be
    evaluated at all: missing Cognito configuration or a JWKS fetch failure (issue #1212).
    """
    if not USER_POOL_ID or not APP_CLIENT_ID or not COGNITO_BASE_URL:
        logger.error("Missing Cognito configuration")
        raise TokenVerificationUnavailableError("Missing Cognito configuration")

    try:
        # Get the kid from the headers prior to verification
        token_obj = joserfc_jws.extract_compact(token.encode())
        headers = token_obj.protected
        kid = headers.get('kid')

        if not kid:
            logger.error("Token header missing 'kid' field")
            return None

        # Get the public keys
        keys = _fetch_key_set(get_cognito_keys, AWS_REGION, USER_POOL_ID)

        # Search for the kid in the downloaded public keys. A kid the cached set does not
        # contain is what an issuer signing-key rotation looks like, so refetch once
        # (rate-limited) before denying rather than waiting out the entry's own TTL.
        key_record = _key_for_kid(keys, kid)
        if key_record is None:
            logger.info(f"Public key for kid {kid} not in the cached key set; refetching JWKS")
            keys = _fetch_key_set(get_cognito_keys, AWS_REGION, USER_POOL_ID, force_refresh=True)
            key_record = _key_for_kid(keys, kid)

        if key_record is None:
            logger.error(f"Public key not found in jwks.json for kid: {kid}")
            return None

        # Import the public key using joserfc
        public_key = joserfc_jwk.import_key(key_record)

        # Decode and verify the token using joserfc, pinning the accepted algorithm to
        # RS256 (Cognito's issuance algorithm). An explicit allow-list prevents algorithm
        # confusion / alg=none from ever being accepted, matching verify_external_jwt.
        token_result = joserfc_jwt.decode(token, public_key, algorithms=['RS256'])

        logger.info('JWT signature successfully verified')

        # Extract claims from the verified token
        claims = token_result.claims

        # Verify the token expiration
        current_time = time.time()
        if current_time > claims.get('exp', 0):
            logger.error('Token is expired')
            return None

        # Verify the Audience: an ID token names its app client in 'aud', an access token in
        # 'client_id'. The token must have been issued to the web app client or to one of the
        # additional app clients the operator configured; the comparison is
        # exact. Issuer, signature, expiry and token_use checks are the same for every client.
        token_audience = claims.get('aud') or claims.get('client_id')
        accepted_client_ids = accepted_cognito_client_ids()
        if not isinstance(token_audience, str) or token_audience not in accepted_client_ids:
            logger.error(f'Token was not issued for an accepted app client. Got: {token_audience}')
            return None

        # Additional validations
        # Verify issuer using the configurable base URL (presence checked on entry)
        expected_issuer = f"{COGNITO_BASE_URL}/{USER_POOL_ID}"
        if claims.get('iss') != expected_issuer:
            logger.error(f'Invalid token issuer. Expected: {expected_issuer}, Got: {claims.get("iss")}')
            return None

        # Verify token use (should be 'id' for ID tokens)
        token_use = claims.get('token_use')
        if token_use not in ['id', 'access']:
            logger.error(f'Invalid token_use: {token_use}')
            return None

        # An access token must name the user it was issued for. A Cognito client_credentials
        # (machine-to-machine) access token carries no 'username' and its 'sub' is the app
        # client id, so it identifies no VAMS user and is rejected like any other bad token.
        if token_use == 'access' and not _non_blank(claims.get('username')):
            logger.error('Access token carries no username claim; a machine-to-machine token is not accepted')
            return None

        logger.info(f'Cognito token successfully verified for user: {claims.get("sub", "unknown")}')
        return claims

    except TokenVerificationUnavailableError:
        raise
    except Exception as e:
        logger.error(f"Cognito JWT verification error: {str(e)}")
        return None


def _audience_claim_values(claim_name: str, value: Any) -> List[str]:
    """The audience strings one audience claim carries; empty when the value is malformed.

    'aud' may be a string or a list of strings (RFC 7519 4.1.3; the same rule PyJWT applies, and
    a list holding a non-string is malformed); 'client_id' must be a string.
    """
    if claim_name == 'aud' and isinstance(value, list):
        return list(value) if all(isinstance(item, str) for item in value) else []
    return [value] if isinstance(value, str) else []


def matched_external_audience(claims: Dict[str, Any]) -> Optional[str]:
    """The accepted audience an external token names, or None when it names none.

    Accepted audiences are JWT_AUDIENCE and then the additional audiences (see
    accepted_external_audiences), so the primary one is preferred when a token names both. The
    claims are read through JWT_AUDIENCE_CLAIMS, in order, for the primary and the additional
    audiences alike: the first claim of the list present in the token decides, it must name an
    accepted audience, and a later claim cannot rescue a mismatch. A token carrying none of them
    names none. The default ['aud'] is the same comparison as PyJWT's own audience verification
    given the accepted list, and the comparison is always exact string equality.
    """
    for claim_name in JWT_AUDIENCE_CLAIMS or []:
        if claim_name in claims:
            values = _audience_claim_values(claim_name, claims[claim_name])
            for audience in accepted_external_audiences():
                if audience in values:
                    return audience
            return None
    return None


def verify_external_audience(claims: Dict[str, Any]) -> bool:
    """Whether the token's audience, read through the configured claims, is an accepted one.

    See matched_external_audience for the rule. Only claim names are logged, never values.
    """
    if matched_external_audience(claims) is not None:
        return True
    present = [name for name in (JWT_AUDIENCE_CLAIMS or []) if name in claims]
    if present:
        logger.error(f"Token audience validation failed on claim '{present[0]}'")
    else:
        logger.error(f"Token audience validation failed: no {' or '.join(JWT_AUDIENCE_CLAIMS or [])} claim")
    return False


def _external_user_id_claim_value(claims: Dict[str, Any]) -> Optional[str]:
    """The configured JWT_USER_ID_CLAIM's value when it is a non-blank string, else None."""
    value = claims.get(JWT_USER_ID_CLAIM)
    return value if _non_blank(value) else None


def resolve_user_id(claims: Dict[str, Any]) -> Optional[str]:
    """The VAMS user id for verified claims: roles, the authorizer context, audit and the MFA hook.

    External mode with JWT_USER_ID_CLAIM set uses that claim only. Otherwise (Cognito mode, or the
    setting not provided) the first of cognito:username, username, sub that is a non-empty string;
    a claim of any other type is skipped. A whitespace-only string is taken, and the callers' blank
    check refuses it.

    Keep this in step with resolveExternalUserId in web/src/utils/authTokenUtils.ts, which applies
    the same rule to the access token in the browser: the web application's user id must be the one
    this function returns, or its login profile request is refused.
    """
    if AUTH_MODE == 'external' and JWT_USER_ID_CLAIM:
        return _external_user_id_claim_value(claims)
    for claim in ('cognito:username', 'username', 'sub'):
        value = claims.get(claim)
        if isinstance(value, str) and value != '':
            return value
    return None

def external_user_id_claim_configured() -> bool:
    """Whether lambdaAuthorizorJWTUserIdClaim is in force: external mode with the claim set."""
    return AUTH_MODE == 'external' and bool(JWT_USER_ID_CLAIM)


def _fetch_key_set(fetch, *args, **kwargs) -> List[Dict[str, Any]]:
    """Call a key-set fetcher, turning any failure into TokenVerificationUnavailableError.

    A JWKS or discovery failure is an outage, not a verdict on the caller's token, so it
    must not reach the verifiers' catch-all and be reported as a rejected token. The fetcher
    is passed in (rather than called by name here) so it is resolved from the module at call
    time.
    """
    try:
        return fetch(*args, **kwargs)
    except Exception as e:
        raise TokenVerificationUnavailableError(f"Signing key set unavailable: {str(e)}") from e


def verify_external_jwt(token: str) -> Optional[Dict[str, Any]]:
    """
    Verify External IDP JWT token using PyJWT library

    Same contract as verify_cognito_jwt: claims for a verified token, None for a rejected
    one, TokenVerificationUnavailableError when the token could not be evaluated (missing or
    malformed configuration, or a discovery/JWKS failure).

    PyJWT verifies the signature (RS256 only), expiry and issuer, and requires the exp and iss
    claims. The audience is compared by verify_external_audience, against the primary audience
    and the additional audiences, through the claims lambdaAuthorizorJWTAudienceClaims names.
    A token accepted through an additional audience must also name a user
    (_external_token_names_a_user). When lambdaAuthorizorJWTUserIdClaim is set, a token without
    that claim is refused here.
    """
    if not JWT_ISSUER_URL or not JWT_AUDIENCE:
        logger.error("Missing External IDP configuration")
        raise TokenVerificationUnavailableError("Missing External IDP configuration")

    if JWT_AUDIENCE_CLAIMS is None or JWT_USER_ID_CLAIM is None:
        logger.error("Invalid External IDP claim configuration (JWT_AUDIENCE_CLAIMS or JWT_USER_ID_CLAIM)")
        raise TokenVerificationUnavailableError("Invalid External IDP claim configuration")

    try:
        # Get the signing key for token verification
        signing_key = get_signing_key_for_external_token(token, JWT_ISSUER_URL)
        if not signing_key:
            return None

        # Verify and decode the token. The audience is not handed to PyJWT: it reads only 'aud',
        # and the claim(s) to read are configurable (verify_external_audience below, which
        # compares against the configured JWT_AUDIENCE plus the configured additional
        # audiences).
        claims = pyjwt.decode(
            token,
            signing_key,
            algorithms=['RS256'],
            issuer=JWT_ISSUER_URL,
            options={
                'verify_signature': True,
                'verify_exp': True,
                'verify_aud': False,
                'verify_iss': True,
                'require': ['exp', 'iss'],
            }
        )

        if not verify_external_audience(claims):
            return None

        if JWT_USER_ID_CLAIM and _external_user_id_claim_value(claims) is None:
            logger.error(f"Token is missing the configured user id claim '{JWT_USER_ID_CLAIM}'")
            return None

        if not _external_token_names_a_user(claims):
            logger.error('Token accepted through an additional audience names no user; it is not accepted')
            return None

        logger.info(f'External IDP token successfully verified for user: {resolve_user_id(claims) or "unknown"}')
        return claims

    except pyjwt.ExpiredSignatureError:
        logger.error("Token has expired")
        return None
    except pyjwt.InvalidAudienceError:
        logger.error("Token audience validation failed")
        return None
    except pyjwt.InvalidIssuerError:
        logger.error("Token issuer validation failed")
        return None
    except pyjwt.InvalidSignatureError:
        logger.error("Token signature validation failed")
        return None
    except pyjwt.InvalidTokenError as e:
        logger.error(f"Invalid token: {str(e)}")
        return None
    except TokenVerificationUnavailableError:
        raise
    except Exception as e:
        logger.error(f"External JWT verification error: {str(e)}")
        return None


def get_cognito_keys(region: str, user_pool_id: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Download and cache Cognito public keys from JWKS endpoint

    force_refresh bypasses a still-fresh cache entry, which is how a kid the cached set does
    not contain (an issuer key rotation) is picked up before that entry's TTL lapses. The
    refetch is skipped, and the cached set returned unchanged, while the entry is younger
    than JWKS_MIN_REFETCH_INTERVAL_SECONDS.
    """
    global keys_cache

    current_time = time.time()
    cache_key = f"cognito:{region}:{user_pool_id}"

    if force_refresh:
        if _jwks_refetch_is_rate_limited(cache_key, current_time):
            logger.info("Cognito public keys were fetched recently; serving the cached set")
            return keys_cache[cache_key]['keys']
    else:
        # Check if we have valid cached keys
        cached_keys = _cached_jwks_keys(cache_key, current_time)
        if cached_keys is not None:
            logger.info("Using cached Cognito public keys")
            return cached_keys

    # Download fresh keys using configurable base URL
    if not COGNITO_BASE_URL:
        logger.error("Missing COGNITO_BASE_URL environment variable")
        raise Exception("COGNITO_BASE_URL environment variable is required")

    keys_url = COGNITO_JWKS_URL_TEMPLATE.format(cognito_base_url=COGNITO_BASE_URL, user_pool_id=user_pool_id)
    logger.info(f"Downloading Cognito public keys from: {keys_url}")

    try:
        # keys_url is built only from the COGNITO_BASE_URL and USER_POOL_ID deployment environment
        # variables (callers pass the module constant, never a token claim), so scheme and host are
        # operator-controlled: no file:// or SSRF surface. The nosemgrep and nosec B310 rest on this.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(keys_url, timeout=JWKS_FETCH_TIMEOUT_SECONDS) as response:  # nosec B310
            if response.getcode() != 200:
                raise Exception(f"Failed to fetch JWKS. Status code: {response.getcode()}")

            jwks_data = json.loads(response.read().decode('utf-8'))
            keys = jwks_data['keys']

            # Cache the keys
            _store_jwks_keys(cache_key, keys, current_time)

            logger.info(f"Successfully downloaded and cached {len(keys)} public keys")
            return keys

    except Exception as e:
        logger.error(f"Error downloading Cognito public keys: {str(e)}")
        raise


def get_signing_key_for_external_token(token: str, jwt_issuer_url: str) -> Optional[str]:
    """
    Get the signing key for External IDP JWT token verification
    """
    try:
        # Get the kid from the token header
        unverified_header = pyjwt.get_unverified_header(token)
        kid = unverified_header.get('kid')

        if not kid:
            logger.error("Token header missing 'kid' field")
            return None

        # Get the public keys. A fetch failure raises TokenVerificationUnavailableError,
        # which passes through to the caller: it is an outage, not a rejected token.
        keys = _fetch_key_set(get_external_keys, jwt_issuer_url)

        # Find the key with matching kid, refetching once (rate-limited) when the cached set
        # does not carry it — the shape an issuer signing-key rotation takes.
        key = _key_for_kid(keys, kid)
        if key is None:
            logger.info(f"Public key for kid {kid} not in the cached key set; refetching JWKS")
            keys = _fetch_key_set(get_external_keys, jwt_issuer_url, force_refresh=True)
            key = _key_for_kid(keys, kid)

        if key is None:
            logger.error(f"Public key not found for kid: {kid}")
            return None

        return construct_public_key_from_jwk(key)

    except TokenVerificationUnavailableError:
        raise
    except Exception as e:
        logger.error(f"Error getting signing key: {str(e)}")
        return None


def construct_public_key_from_jwk(jwk_key: Dict[str, Any]) -> Optional[str]:
    """
    Construct a public key from JWK format for PyJWT
    """
    try:
        # Extract the modulus and exponent from the JWK
        n = jwk_key.get('n')
        e = jwk_key.get('e')

        if not n or not e:
            logger.error("JWK missing required 'n' or 'e' parameters")
            return None

        # Decode base64url encoded values
        def base64url_decode(data):
            # Add padding if needed
            missing_padding = len(data) % 4
            if missing_padding:
                data += '=' * (4 - missing_padding)
            return base64.urlsafe_b64decode(data)

        n_bytes = base64url_decode(n)
        e_bytes = base64url_decode(e)

        # Convert to integers
        n_int = int.from_bytes(n_bytes, byteorder='big')
        e_int = int.from_bytes(e_bytes, byteorder='big')

        # Create RSA public key
        public_numbers = rsa.RSAPublicNumbers(e_int, n_int)
        public_key = public_numbers.public_key(backend=default_backend())

        # Convert to PEM format for PyJWT
        pem = public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo
        )

        return pem.decode('utf-8')

    except Exception as e:
        logger.error(f"Error constructing public key from JWK: {str(e)}")
        return None


def discover_jwks_uri(issuer_url: str) -> Optional[str]:
    """
    Discover JWKS URI using OpenID Connect Discovery

    Args:
        issuer_url: The issuer URL for the external IDP

    Returns:
        The jwks_uri from .well-known/openid-configuration or None if discovery fails
    """
    discovery_url = OPENID_DISCOVERY_TEMPLATE.format(issuer_url=issuer_url)
    logger.info(f"Attempting OpenID Connect discovery at: {discovery_url}")

    try:
        response = requests.get(discovery_url, timeout=JWKS_FETCH_TIMEOUT_SECONDS)
        response.raise_for_status()

        discovery_data = response.json()
        jwks_uri = discovery_data.get('jwks_uri')

        if jwks_uri:
            logger.info(f"OpenID Connect discovery successful. JWKS URI: {jwks_uri}")
            return jwks_uri
        else:
            logger.warning("OpenID Connect discovery response missing 'jwks_uri' field")
            return None

    except requests.exceptions.RequestException as e:
        logger.warning(f"OpenID Connect discovery failed with request error: {str(e)}")
        return None
    except json.JSONDecodeError as e:
        logger.warning(f"OpenID Connect discovery failed with JSON decode error: {str(e)}")
        return None
    except Exception as e:
        logger.warning(f"OpenID Connect discovery failed with unexpected error: {str(e)}")
        return None


def get_jwks_uri_for_external_idp(issuer_url: str) -> str:
    """
    Get JWKS URI for external IDP with discovery fallback.

    The resolved URI is cached per issuer for CACHE_TTL so OpenID Connect discovery
    is not performed on the hot path of every authenticated request. The fallback used
    when discovery fails is cached only for JWKS_MIN_REFETCH_INTERVAL_SECONDS, so a
    transient discovery failure does not pin the fallback for the hour.

    Args:
        issuer_url: The issuer URL for the external IDP

    Returns:
        The JWKS URI to use for fetching keys
    """
    global jwks_uri_cache

    current_time = time.time()
    cached = jwks_uri_cache.get(issuer_url)
    if cached and current_time < cached["expiry"]:
        return cached["jwks_uri"]

    # First try OpenID Connect discovery
    discovered_uri = discover_jwks_uri(issuer_url)
    if discovered_uri:
        logger.info(f"Using discovered JWKS URI: {discovered_uri}")
        jwks_uri_cache[issuer_url] = {
            "jwks_uri": discovered_uri,
            "expiry": current_time + CACHE_TTL,
        }
        return discovered_uri

    # Fall back to standard .well-known/jwks.json. A failed discovery may be transient, and an IdP
    # that publishes its keys elsewhere fails every key fetch through the fallback, so the fallback
    # is kept only for the refetch floor before discovery runs again.
    fallback_uri = EXTERNAL_JWKS_URL_TEMPLATE.format(issuer_url=issuer_url)
    logger.info(f"OpenID Connect discovery failed, falling back to: {fallback_uri}")
    jwks_uri_cache[issuer_url] = {
        "jwks_uri": fallback_uri,
        "expiry": current_time + JWKS_MIN_REFETCH_INTERVAL_SECONDS,
    }
    return fallback_uri


def get_external_keys(jwt_issuer_url: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Download and cache External IDP public keys from JWKS endpoint
    Uses OpenID Connect discovery with fallback to standard JWKS endpoint

    force_refresh behaves as it does in get_cognito_keys: it bypasses a still-fresh entry so
    a rotated signing key is picked up on a kid miss, subject to the same minimum interval.
    """
    global keys_cache

    current_time = time.time()

    # Get the JWKS URI (with discovery and fallback)
    jwks_uri = get_jwks_uri_for_external_idp(jwt_issuer_url)

    # Use the actual JWKS URI in the cache key to ensure proper cache isolation
    cache_key = f"external_jwks:{jwks_uri}"

    if force_refresh:
        if _jwks_refetch_is_rate_limited(cache_key, current_time):
            logger.info(f"External IDP public keys for {jwks_uri} were fetched recently; serving the cached set")
            return keys_cache[cache_key]['keys']
    else:
        # Check if we have valid cached keys for this specific JWKS URI
        cached_keys = _cached_jwks_keys(cache_key, current_time)
        if cached_keys is not None:
            logger.info(f"Using cached External IDP public keys for: {jwks_uri}")
            return cached_keys

    # Download fresh keys from the determined JWKS URI
    logger.info(f"Downloading External IDP public keys from: {jwks_uri}")

    try:
        response = requests.get(jwks_uri, timeout=JWKS_FETCH_TIMEOUT_SECONDS)
        response.raise_for_status()

        jwks_data = response.json()
        keys = jwks_data['keys']

        # Cache the keys with the specific JWKS URI
        _store_jwks_keys(cache_key, keys, current_time)

        logger.info(f"Successfully downloaded and cached {len(keys)} public keys from: {jwks_uri}")
        return keys

    except Exception as e:
        logger.error(f"Error downloading External IDP public keys from {jwks_uri}: {str(e)}")
        raise


def authenticate_request(event: dict, *, fronted: str = None) -> dict:
    """
    Authenticate API Gateway request using IP validation, ignored paths, API key, or JWT.

    Returns a provider-neutral result dict:
        {"authorized": bool, "context": dict|None, "reason": str|None}

    An unauthorized result also carries "failure": FAILURE_UNAUTHENTICATED when the
    credential did not authenticate (missing or malformed header, rejected JWT, a verified
    JWT with no username claim, an unknown, disabled or expired API key), or
    FAILURE_FORBIDDEN for every other denial (IP not allowed, an API key whose user has no
    roles, a misconfigured AUTH_MODE, a key-set or lookup outage). A caller must treat a
    missing failure kind as FAILURE_FORBIDDEN. The "reason" is internal (audit and logs
    only) and is never sent to the client.

    On an authorized JWT result every context key under RESERVED_CONTEXT_KEY_PREFIX
    ("vams:") is set by this function, never copied from the token: vams:tokens names the
    same username vams:roles and vams:mfaEnabled were resolved for.

    An ignored-path bypass additionally carries "ignoredPath": True. It is the one
    authorized result that establishes no identity, so a caller building an IAM policy
    can scope it to the ignored paths rather than to the whole API.

    The IP check uses the clientIp module's resolve_client_ip to handle XFF/CloudFront-aware
    resolution based on the fronted parameter.
    """
    fronted = fronted if fronted is not None else API_FRONTED

    # Step 1: IP validation (using shared clientIp module)
    client_ip = resolve_client_ip(event, fronted=fronted)
    if ALLOWED_IP_RANGES is None or not is_ip_authorized(client_ip, ALLOWED_IP_RANGES):
        logger.info(f"IP {client_ip} not in allowed ranges")
        return _denied("IP address not authorized", FAILURE_FORBIDDEN)

    # Step 2: Check for ignored paths, on the stage-relative path (_resolve_request_path:
    # methodArn first, then requestContext.http.path, then the top-level "path").
    request_path = _resolve_request_path(event)
    if is_path_ignored(request_path):
        logger.info(f"Path {request_path} is in ignored paths, allowing access")
        return {"authorized": True, "context": None, "reason": None, "ignoredPath": True}

    # Step 3: Extract authorization header
    headers = event.get("headers", {}) or {}
    authorization_header = headers.get("Authorization") or headers.get("authorization")

    if not authorization_header:
        logger.info("Authorization header not found")
        return _denied("Token missing or invalid format", FAILURE_UNAUTHENTICATED)

    # Step 4: API key path
    api_key_value = None
    if authorization_header.startswith('vams_'):
        api_key_value = authorization_header
    elif re.match(r'^Bearer\s+vams_', authorization_header, re.IGNORECASE):
        api_key_value = re.sub(r'^Bearer\s+', '', authorization_header, flags=re.IGNORECASE)

    if api_key_value:
        api_key_result = verify_api_key(api_key_value)
        if api_key_result is not None:
            if api_key_result.get('denied'):
                logger.info(f"API key denied: {api_key_result.get('reason')}")
                return _denied(api_key_result.get('reason', 'API key denied'),
                               api_key_result.get('failure') or FAILURE_FORBIDDEN)
            # Valid API key — build context
            context = {}
            for key, value in api_key_result.items():
                if value is not None:
                    context[key] = str(value)
            logger.info("API key authorization successful")
            return {"authorized": True, "context": context, "reason": None}
        # api_key_result is None means no match found — fall through to JWT

    # Step 5: JWT path
    token = extract_token_from_header(event)
    if not token:
        logger.info("Token not found in Authorization header")
        return _denied("Token missing or invalid format", FAILURE_UNAUTHENTICATED)

    try:
        if AUTH_MODE == 'cognito':
            claims = verify_cognito_jwt(token)
        elif AUTH_MODE == 'external':
            claims = verify_external_jwt(token)
        else:
            logger.error(f"Invalid AUTH_MODE: {AUTH_MODE}")
            return _denied("Invalid authorizer configuration", FAILURE_FORBIDDEN)
    except TokenVerificationUnavailableError as e:
        # The token was not evaluated, so this is not a verdict on it: deny as FORBIDDEN so
        # an outage or a configuration fault does not tell clients to sign in again.
        logger.error(f"Token verification unavailable: {str(e)}")
        return _denied("Token verification unavailable", FAILURE_FORBIDDEN)

    if not claims:
        logger.error("Token verification failed")
        return _denied("Token verification failed", FAILURE_UNAUTHENTICATED)

    # Build context with string coercion. Keys under the reserved "vams:" prefix are this
    # authorizer's own output and are set below, so a claim of that prefix in the token is
    # not copied (the prefix match ignores case).
    context = {}
    for key, value in claims.items():
        if value is not None and not _is_reserved_context_key(key):
            context[key] = str(value)

    # The user id is resolved here, once, by resolve_user_id: the username chain (cognito:username,
    # username, sub), or in external mode with lambdaAuthorizorJWTUserIdClaim set that claim and no
    # other. The same id feeds the log line, vams:tokens, the role lookup, the MFA hook, the
    # authorization audit record and the handlers' verified context (which read vams:tokens).
    # verify_external_jwt has already refused a token that lacks the configured claim; this check
    # covers a token that reaches this point any other way, so nobody is authorized as no one.
    if AUTH_MODE == 'external' and JWT_USER_ID_CLAIM is None:
        # A malformed setting must not fall back to the username chain: another claim would
        # name the user. verify_external_jwt refuses first; this covers any other route here.
        logger.error("Invalid External IDP claim configuration (JWT_USER_ID_CLAIM)")
        return _denied("Token verification unavailable", FAILURE_FORBIDDEN)

    username = resolve_user_id(claims)
    if not _non_blank(username):
        logger.info("Verified token carries no username claim")
        return _denied("Token names no user", FAILURE_UNAUTHENTICATED)

    # The reserved system identity belongs to internal cross-calls only. A token that names it,
    # or a spelling that reads as it, is refused the way a token with no username is, so the
    # answer reveals nothing about which identities exist.
    if is_reserved_system_identity(username):
        logger.warning("Verified token names the reserved system identity; refusing")
        return _denied("Token names no user", FAILURE_UNAUTHENTICATED)

    logger.info(f"Token verified successfully for user: {username}")

    # The caller's identity for every handler and for Casbin is the username the roles and the
    # MFA state below are resolved for. For an Amazon Cognito token this is the value the
    # pre-token-generation trigger writes (the user name, which Cognito also issues as
    # cognito:username in an ID token and as username in an access token). For an external IdP
    # token it is the configured user id claim when set, else the same chain.
    context['vams:tokens'] = json.dumps([username])
    # Reserved for external system attributes; empty, as the Cognito trigger issues it.
    context['vams:externalAttributes'] = json.dumps([])

    # Role resolution: read the user's roles from the user roles table at authorization time
    # so every JWT auth mode carries them, and assign unconditionally so the freshly-read
    # value replaces any vams:roles claim copied out of the token above. Resolving here
    # rather than at token issuance means a role assignment or revocation takes effect
    # within USER_ROLES_CACHE_TTL instead of lasting for the lifetime of an issued token.
    context['vams:roles'] = json.dumps(_lookup_user_roles(username))

    # MFA sign-in check: resolved once at authorization time via the customizable hook
    # (Cognito MFA preference by default; external IDP logic slot for external mode) and
    # passed to handlers through the authorizer context, so handler Lambdas make no IDP
    # calls of their own.
    mfa_enabled = resolve_mfa_enabled(username, claims, event)
    context['vams:mfaEnabled'] = 'true' if mfa_enabled else 'false'

    # The app client / audience the token was issued to, for the authorization audit record, so
    # calls made through an additional client (for example a remote MCP server) are
    # distinguishable from web app calls. Not added to the context: the token's own
    # aud / client_id claim is already there.
    return {"authorized": True, "context": context, "reason": None,
            "tokenAudience": token_audience_for_audit(claims)}
