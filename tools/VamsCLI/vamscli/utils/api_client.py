"""API client for VamsCLI."""

import json
import threading
import time
import requests
from typing import Dict, Any, List, Optional
from urllib.parse import unquote, urljoin, urlparse

# Single-flight token refresh: concurrent uploads share one APIClient (one requests.Session)
# and run API calls on parallel executor threads. Without serialization, a 403/401 on several
# threads at once triggers a stampede of simultaneous Cognito refresh_token calls, each rotating
# the refresh token and overwriting the saved auth profile — so all but one fail and the whole
# batch cascades to Forbidden. This module-level lock serializes refreshes; a thread that finds
# the access token already changed since its failed request reuses it instead of refreshing again.
_TOKEN_REFRESH_LOCK = threading.Lock()
# Set on a thread while it holds _TOKEN_REFRESH_LOCK. A re-authentication with saved credentials reads
# the login profile and the feature switches while the lock is held; a 401 or 403 on those reads must
# not ask for another refresh, because the lock is not reentrant and the thread would wait on itself.
_REFRESH_IN_PROGRESS = threading.local()

# Keys an error body may carry the server's message under, in preference order. VAMS handlers return
# `message`; Amazon API Gateway's own responses use `Message` — an authorizer deny and an unknown
# route both take that form. Reading only the lowercase spelling discards the more informative of the
# two: an explicit-deny explanation is replaced by the requests library's generic
# "403 Client Error: Forbidden for url: …", which reads as a malformed request rather than a
# permissions problem.
_ERROR_MESSAGE_KEYS = ("message", "Message", "errorMessage", "error")

# Amazon API Gateway answers a request the deployment's AWS WAF web ACL blocked, and a request for a
# path outside any deployed route — most often a base URL whose deployment stage is missing or
# misspelled — with a 403 whose body is exactly this. It is indistinguishable from an authorization
# denial without the hint below.
_GATEWAY_UNKNOWN_ROUTE_MESSAGE = "Forbidden"
_STAGE_HINT = (
    " (a bare \"Forbidden\" from Amazon API Gateway means the deployment's AWS WAF web ACL blocked the "
    "request, or the request reached no deployed route, most often because the configured base URL is "
    "missing the REST API stage path or names the wrong one. Check `vamscli profile info` and re-run "
    "`vamscli setup <base-url>` if the stored API Gateway URL has no stage segment.)"
)

# The party that answered an HTTP 403, as _classify_403 reads it from the response.
FORBIDDEN_WAF = "waf"
FORBIDDEN_WAF_OR_STAGE = "waf_or_stage"
FORBIDDEN_RESOURCE_POLICY = "resource_policy"
FORBIDDEN_AUTHORIZER = "authorizer"
FORBIDDEN_NO_ROUTE = "no_route"
FORBIDDEN_HANDLER = "handler"
FORBIDDEN_UNKNOWN = "unknown"

# The texts of the 403s _make_request attributes. A block's text holds no sign-in or permission wording,
# which a person or a connector would act on; a denial's starts with "Access forbidden.".
_WAF_BLOCKED_MESSAGE = (
    "The deployment's AWS WAF web ACL blocked this request before it reached VAMS (HTTP 403). A managed "
    "rule matched something in the request, most often a value in the request body. Signing in again "
    "does not change the result."
)
_WAF_OR_STAGE_MESSAGE = (
    "Amazon API Gateway refused this request with a bare 403 \"Forbidden\". The deployment's AWS WAF web "
    "ACL answers a blocked request this way, and so does a base URL that names no deployed stage "
    "(see 'vamscli profile info'). Signing in again does not change the result."
)
_RESOURCE_POLICY_MESSAGE = (
    "Access forbidden. The API's resource policy refused the request: a private VAMS API accepts requests "
    "only through the deployment's VPC endpoint. Check the network path, or contact your administrator."
)
_AUTHORIZER_DENIED_MESSAGE = (
    "Access forbidden. The VAMS API authorizer refused the request even with a refreshed token. The "
    "deployment may restrict API access by source IP address, or this credential is not accepted. "
    "Contact your administrator."
)
# The version check carries no token, so an authorizer deny there is not about a credential.
_VERSION_CHECK_DENIED_MESSAGE = (
    "Access forbidden. The VAMS API is reachable, but its authorizer refused the version check (HTTP 403). "
    "That request carries no sign-in, so the deployment most likely restricts API access by source IP "
    "address and this machine's address is not in the allowed ranges. Contact your administrator."
)
# A version check answered with a body that is not a JSON object (an HTML page, an empty body, a list).
_VERSION_CHECK_UNREADABLE_MESSAGE = (
    "VAMS API is not responding correctly: its version check could not be read ({error}). "
    "Check that the stored API Gateway URL points at a VAMS deployment (see 'vamscli profile info')."
)
# A per-call token handed to APIClient(bearer_token=...) is never refreshed, so its
# rejection is reported at once, and in words that do not tell the caller to run a CLI login.
_INJECTED_TOKEN_REJECTED_MESSAGE = (
    "Authentication failed: the VAMS API did not accept the supplied token (HTTP 401). It may be "
    "expired, or issued to a client this deployment does not accept. Sign in again to get a new token."
)
_INJECTED_TOKEN_DENIED_MESSAGE = (
    "Access forbidden. The VAMS API authorizer refused the supplied token. The deployment may restrict "
    "API access by source IP address, or this token is not accepted. Contact your administrator."
)


def _validated_bearer_token(token: Any) -> str:
    """Return a per-call bearer token, refusing one that cannot be sent as a header value as is.

    The value is the raw token (a JWT or a VAMS API key), without a "Bearer " prefix; whitespace or a
    control character anywhere would split or corrupt the Authorization header. The token itself is
    never echoed in the error.
    """
    if not isinstance(token, str) or not token:
        raise ValueError("bearer_token must be a non-empty string")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7f for ch in token):
        raise ValueError(
            "bearer_token must be the raw token without a 'Bearer ' prefix, whitespace or control characters")
    return token


# The prefix of a VAMS API key; the API's authorizer tells an API key from a JWT by it.
_API_KEY_PREFIX = 'vams_'  # pragma: allowlist secret - constant, the API key prefix, not a key


def _login_profile_email(response: Any) -> Optional[str]:
    """The non-blank email of a login profile response, else None."""
    try:
        profile = response.json()
    except Exception:
        return None
    email = profile.get('email') if isinstance(profile, dict) else None
    return email if isinstance(email, str) and email.strip() else None


_REDIRECT_TARGET_REFUSED_MESSAGE = (
    "The request was redirected to {host}, which refused it (HTTP 403). That host is not the VAMS API, so "
    "signing in again does not change the result: a presigned URL may have expired, or the network path "
    "may not reach that host. Retry the command, or contact your administrator."
)

_REDIRECT_TARGET_FAILED_MESSAGE = (
    "The request was redirected to {host}, which answered HTTP {status}. That host is not the VAMS API: "
    "a presigned URL may have expired, or the network path may not reach that host. Retry the command, "
    "or contact your administrator."
)


def _raise_if_redirect_target_unreachable(error, request_url: str) -> None:
    """Raise an APIError naming only the host when a request failed at a host it was redirected to.

    The exception text of a failed send repeats the full URL."""
    failed_url = getattr(getattr(error, 'request', None), 'url', None)
    if not isinstance(failed_url, str):
        return
    host = urlparse(failed_url).netloc
    if host and host != urlparse(request_url).netloc:
        raise APIError(
            f"The request was redirected to {host}, which could not be reached ({type(error).__name__}). "
            "That host is not the VAMS API: the network path may not reach it. Retry the command, or "
            "contact your administrator."
        ) from None


def _is_cognito_unavailable(error_message: str) -> bool:
    """True when a 400 from the Cognito user routes says the feature is off, not that the input is bad.

    The handler refuses every Cognito user-management call with "Cognito user management is not
    available" (Cognito disabled in the deployment) or "Cognito configuration error" (no user pool id),
    both as an ordinary 400 -- the same status a malformed request gets. The two are told apart by the
    message alone.
    """
    text = (error_message or "").lower()
    return "cognito user management is not available" in text or "cognito configuration error" in text


def _api_error_code(response) -> Optional[str]:
    """The machine-readable `code` an HTTP error body carries (a handler-defined string such as
    `SOME_CODE`), or None. Never raises, for the reason `_api_error_message` gives."""
    try:
        data = response.json() if getattr(response, "content", None) else None
    except Exception:
        return None
    code = data.get("code") if isinstance(data, dict) else None
    return code if isinstance(code, str) and code else None


def _with_capability_code(http_error: "requests.exceptions.HTTPError", error: Exception) -> Exception:
    """Keep the `code` of a capability refusal (a 400 body's `code`, one of CAPABILITY_ERROR_CODES) on `error`.

    The code is appended to the message in brackets, so the text output names the reason, and set as
    `json_fields["code"]`, so the --json-output error document and the MCP tools carry it. Any other
    body, or a missing or unknown code, leaves `error` unchanged. Never raises.
    """
    try:
        code = _api_error_code(http_error.response)
        if code in CAPABILITY_ERROR_CODES:
            if f"[{code}]" not in str(error):
                error.args = (f"{error} [{code}]",)
            fields = getattr(error, "json_fields", None)
            error.json_fields = {**(fields if isinstance(fields, dict) else {}), "code": code}
    except Exception:
        pass
    return error


def _api_error_message(response, fallback: str) -> str:
    """The server's error text from an HTTP error response, or `fallback` when it carries none.

    Reads every key an error body is known to use rather than only `message`, and never raises: the
    body of an error response is not guaranteed to be JSON, and this runs inside an exception handler
    where a second exception would mask the first.
    """
    data = None
    parsed_as_json = False
    try:
        if getattr(response, "content", None):
            data = response.json()
            parsed_as_json = True
    except Exception:
        data = None

    if isinstance(data, dict):
        for key in _ERROR_MESSAGE_KEYS:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                message = value.strip()
                if message == _GATEWAY_UNKNOWN_ROUTE_MESSAGE:
                    return message + _STAGE_HINT
                return message

    # A body that PARSED as JSON but carried no message under any known key has nothing to show: its
    # raw text is a serialized object, and rendering `{"message": "   "}` or `["forbidden"]` as the
    # error reads worse than the status line, which at least names the request. Only a body that is
    # not JSON at all can carry the server's own words as plain text.
    if parsed_as_json:
        return fallback

    # An HTML error page is noise rather than a message, and neither is a long body.
    try:
        text = (response.text or "").strip()
    except Exception:
        text = ""
    if text and len(text) <= 200 and not text.startswith("<"):
        return text

    return fallback


def _is_business_refusal_429(response) -> bool:
    """True when a 429 is a handler's business refusal rather than throttling; never raises.

    Matched on the exact message, so a throttling 429 from API Gateway, AWS WAF or another handler
    keeps the backoff."""
    try:
        # A jobs kind's launch refusal carries a machine-readable `code`; throttling from API Gateway
        # or WAF never does, so it keeps the backoff. Re-sending a refused create would only repeat it.
        return (_api_error_message(response, "") in _BUSINESS_REFUSAL_429_MESSAGES
                or (_api_error_code(response) is not None and "/jobs" in str(getattr(response, "url", ""))))
    except Exception:
        return False


def _parse_version(version) -> Optional[list]:
    """A dotted version as a list of ints, or None when it cannot be read (for example "unknown")."""
    try:
        return [int(x) for x in str(version).split('.')]
    except (ValueError, TypeError):
        return None


def api_version_is_too_old(api_version) -> bool:
    """True only when `api_version` is readable and older than MINIMUM_API_VERSION.

    A missing or unreadable version is never "too old": the CLI cannot tell, so it does not block.
    """
    api_parts = _parse_version(api_version)
    min_parts = _parse_version(MINIMUM_API_VERSION)
    if api_parts is None or min_parts is None:
        return False
    max_len = max(len(api_parts), len(min_parts))
    api_parts = api_parts + [0] * (max_len - len(api_parts))
    min_parts = min_parts + [0] * (max_len - len(min_parts))
    return api_parts < min_parts


def api_version_too_old_message(api_version, profile_name) -> str:
    """The refusal shown when the API version stored in `profile_name` is older than this CLI supports."""
    return (
        f"VAMS API version {api_version} detected. VamsCLI {get_version()} requires "
        f"VAMS version {MINIMUM_API_VERSION} or higher. This API is older than the CLI: "
        "routes such as the comment and subscription routes moved in 2.7 and this API does "
        "not serve them. Install the VamsCLI release that matches the deployed VAMS "
        f"version ({api_version}), or update the deployment. If the deployment was updated "
        f"since this profile was set up, run 'vamscli --profile {profile_name} auth login' to refresh "
        "the stored API version."
    )


def _json_as_api_error(http_error: "requests.exceptions.HTTPError", error: Exception) -> Exception:
    """Finish a typed error a method raises for a status code it maps.

    `--json-output` and the MCP tools report its `error_type` as `APIError`, which is what the generic
    error reported before the methods mapped those statuses (`error_type_name`; owner decision 45: only
    the message gets specific). The class stays typed, so commands keep their `except` clauses.

    A 404 also carries the server's own message after the CLI's wording ("Asset 'a' not found in database
    'd': <server message>"), because a 404 can name a missing database or route as well as the asset.
    The wording alone is kept when the body has no message or says the same.
    """
    error.json_error_type = "APIError"
    try:
        if http_error.response is not None and http_error.response.status_code == 404:
            server_message = _api_error_message(http_error.response, "")
            text = str(error)
            if server_message and server_message.lower() not in text.lower():
                error.args = (f"{text}: {server_message}",)
    except Exception:
        pass
    return error


def _generic_api_error(e: "requests.exceptions.HTTPError", prefix: str = "") -> Exception:
    """The error `_make_request` raises for a non-2xx response nothing mapped more specifically.

    A method that passes `raise_http_errors=True` maps the statuses it knows (400, 404, 409) onto its own
    typed errors and ends its handler with ``raise _generic_api_error(e, "...")`` for every
    other status, so a 5xx or an unmapped 4xx reads, and is scrubbed, exactly as it does for a method
    that does not opt in. Using ``str(e)`` instead would put the full request URL in the message.
    """
    status_code = e.response.status_code
    fallback = scrub_text(str(e))
    error_message = _api_error_message(e.response, fallback)
    if status_code == 429:
        # A 429 that is a business refusal (not throttling) reaches here; never wrapped in the prefix.
        return RateLimitExceededError(f"Rate limit exceeded: {fallback}")
    if status_code >= 500:
        text = (f"Server error ({status_code}): {error_message}. "
                "The VAMS API is experiencing issues. Please try again later.")
    elif status_code == 404:
        text = f"Resource not found (404): {error_message}"
    elif status_code == 400:
        text = f"Invalid request (400): {error_message}"
    else:
        text = f"API request failed ({status_code}): {error_message}"
    return APIError(prefix + text)


def _bucket_registration_error(e: "requests.exceptions.HTTPError",
                               bucket_id: Optional[str] = None) -> Optional[Exception]:
    """The typed error of a bucket registration route's 400, 404 or 409, or None for any other status.

    The 400 and 409 messages are the API's fixed reasons ("This bucket and prefix are already
    registered", "Disable the registration before deleting it"), shown as sent. The route answers 404
    `Bucket not found` both for a registration that does not exist and for one the role may not read,
    so the CLI's wording says both; only a route that names a registration maps a 404.
    """
    status_code = e.response.status_code
    message = _api_error_message(e.response, "no reason was given")
    if status_code == 400:
        return _json_as_api_error(e, InvalidBucketRegistrationError(f"Bucket registration refused: {message}"))
    if status_code == 404 and bucket_id is not None:
        return _json_as_api_error(e, BucketRegistrationNotFoundError(
            f"Bucket not found: '{bucket_id}' (no such registration, or your role may not read it)"))
    if status_code == 409:
        return _json_as_api_error(e, BucketRegistrationConflictError(f"Bucket registration conflict: {message}"))
    return None


def _classify_403(response) -> str:
    """Which party answered an HTTP 403, read from the response alone; never raises.

    Only the authorizer's deny can be cured by a fresh token. A web ACL block, a resource-policy deny,
    a request outside every deployed route and a handler's refusal answer the same way however often
    the request is resent.
    """
    try:
        error_type = response.headers.get('x-amzn-ErrorType')
    except Exception:
        error_type = None
    error_type = error_type if isinstance(error_type, str) else ''
    authorizer_type = error_type.startswith('AccessDeniedException')
    no_route_type = error_type.startswith(('MissingAuthenticationTokenException', 'IncompleteSignatureException'))
    data = None
    parsed_as_json = False
    try:
        if getattr(response, 'content', None):
            data = response.json()
            parsed_as_json = True
    except Exception:
        data = None
    if isinstance(data, dict):
        if data.get('blockedBy') == 'waf':
            return FORBIDDEN_WAF
        gateway_message = data.get('Message')
        message = data.get('message')
        # The API's DEFAULT_4XX response template carries API Gateway's own text under "message".
        gateway_text = ' '.join(m.lower() for m in (gateway_message, message) if isinstance(m, str))
        if 'execute-api:invoke' in gateway_text:
            return FORBIDDEN_RESOURCE_POLICY
        if ('explicit deny' in gateway_text or 'not authorized to access this resource' in gateway_text
                or authorizer_type):
            return FORBIDDEN_AUTHORIZER
        if (message == 'Missing Authentication Token' or no_route_type
                or 'authorization header' in str(message or gateway_message or '').lower()):
            return FORBIDDEN_NO_ROUTE
        if data == {'message': _GATEWAY_UNKNOWN_ROUTE_MESSAGE}:
            return FORBIDDEN_WAF_OR_STAGE
        if isinstance(message, str) and message.strip():
            return FORBIDDEN_HANDLER
        return FORBIDDEN_UNKNOWN
    if authorizer_type:
        return FORBIDDEN_AUTHORIZER
    if no_route_type:
        return FORBIDDEN_NO_ROUTE
    # Any other JSON names no party; only a body that is not JSON at all is read as text.
    if parsed_as_json:
        return FORBIDDEN_UNKNOWN
    try:
        text = response.text
    except Exception:
        text = None
    # Amazon CloudFront's error page for a request its web ACL blocked.
    if isinstance(text, str) and 'request blocked' in text.lower():
        return FORBIDDEN_WAF
    return FORBIDDEN_UNKNOWN


def _forbidden_request_id(response) -> Optional[str]:
    """A blocked request's ID: the body's, else its x-amz-apigw-id, x-amz-cf-id or x-amzn-RequestId header."""
    try:
        data = response.json() if getattr(response, 'content', None) else None
    except Exception:
        data = None
    if isinstance(data, dict) and isinstance(data.get('requestId'), str) and data['requestId'].strip():
        return data['requestId'].strip()
    # The IDs the regional web ACL log, the CloudFront web ACL log and the access log record.
    for name in ('x-amz-apigw-id', 'x-amz-cf-id', 'x-amzn-RequestId'):
        try:
            header = response.headers.get(name)
        except Exception:
            header = None
        if isinstance(header, str) and header.strip():
            return header.strip()
    return None


def _redirected_host(response, request_url: str) -> Optional[str]:
    """The host that answered after a followed redirect left the API's host, else None. Never raises."""
    history = getattr(response, 'history', None)
    final_url = getattr(response, 'url', None)
    if not isinstance(history, list) or not history or not isinstance(final_url, str):
        return None
    host = urlparse(final_url).netloc
    return host if host and host != urlparse(request_url).netloc else None


def _redirect_target_response_summary(response) -> str:
    """What the response log records in place of the body of an answer from a host a redirect reached.

    That body is not the VAMS API's: an Amazon S3 error response to a presigned request can repeat the
    request's signed parts. As for a refused download, only the S3 error code of an error answer is
    kept; the status is on the log's own status line."""
    from .upload_manager import _s3_error_field  # upload_manager imports this module
    code = _s3_error_field(response.text, "Code") if response.status_code >= 400 else None
    return "(body not logged: the answer came from the host a redirect reached" + (
        f"; Amazon S3 error code {code})" if code else ")")

from ..constants import (
    ERROR_CODE_EXECUTION_LOCK_CONFLICT, CAPABILITY_ERROR_CODES,
    AUDIT_SEARCH_UNAVAILABLE_MESSAGE, RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE, API_AUDIT_LOG_GROUPS, API_AUDIT_QUERIES, API_AUDIT_QUERY, API_AUDIT_QUERY_EXPORT,
    API_VERSION, API_AMPLIFY_CONFIG, DEFAULT_TIMEOUT, DEFAULT_READ_TIMEOUT, MAX_AUTH_RETRIES,
    MINIMUM_API_VERSION,
    API_LOGIN_PROFILE, API_SECURE_CONFIG, API_ASSETS, API_DATABASE_ASSETS, API_DATABASE_ASSET,
    API_CREATE_FOLDER, API_LIST_FILES, API_FILE_INFO, API_MOVE_FILE, API_COPY_FILE,
    API_ARCHIVE_FILE, API_UNARCHIVE_FILE, API_DELETE_ASSET_PREVIEW, 
    API_DELETE_AUXILIARY_PREVIEW, API_DELETE_FILE, API_REVERT_FILE_VERSION, API_SET_PRIMARY_FILE,
    API_ARCHIVE_ASSET, API_UNARCHIVE_ASSET, API_DELETE_ASSET, API_DOWNLOAD_ASSET, API_ASSET_EXPORT, API_GET_ASSET_HISTORY, API_DATABASE, API_DATABASE_BY_ID, API_BUCKETS,
    API_BUCKETS_REGISTER, API_BUCKET_BY_ID, API_BUCKET_VALIDATE, API_BUCKET_ACCESS_POLICY,
    API_TAGS, API_TAG_DELETE, API_TAG_TYPES, API_TAG_TYPE_DELETE,
    API_CREATE_ASSET_VERSION, API_REVERT_ASSET_VERSION, API_GET_ASSET_VERSIONS, API_GET_ASSET_VERSION,
    API_ASSET_VERSION_BY_ID, API_ASSET_VERSION_ARCHIVE, API_ASSET_VERSION_UNARCHIVE,
    API_ASSET_LINKS, API_ASSET_LINKS_SINGLE, API_ASSET_LINKS_UPDATE, API_ASSET_LINKS_DELETE, API_ASSET_LINKS_FOR_ASSET,
    API_METADATA,
    API_METADATA_SCHEMA_LIST, API_METADATA_SCHEMA_BY_ID,
    API_COMMENTS_ASSET, API_COMMENTS_ASSET_COMMENT,
    API_SUBSCRIPTIONS, API_CHECK_SUBSCRIPTION, API_UNSUBSCRIBE,
    API_SEARCH, API_SEARCH_SIMPLE, API_SEARCH_MAPPING, API_SEARCH_NLP,
    API_PIPELINES, API_DATABASE_PIPELINES, API_DATABASE_PIPELINE,
    API_PIPELINE_TEMPLATES, API_PIPELINE_TEMPLATE, API_PIPELINE_TEMPLATE_TAG_SCHEMA,
    API_WORKFLOWS, API_DATABASE_WORKFLOWS, API_DATABASE_WORKFLOW,
    API_WORKFLOW_TRIGGERS, API_WORKFLOW_TRIGGER,
    API_WORKFLOW_EXECUTIONS, API_EXECUTE_WORKFLOW, API_WORKFLOW_EXECUTIONS_GLOBAL,
    API_WORKFLOW_EXECUTION, API_WORKFLOW_EXECUTION_DETAILS,
    API_WORKFLOW_EXECUTION_DETAILS_METADATA, API_WORKFLOW_EXECUTION_DETAILS_FILES,
    API_WORKFLOW_EXECUTION_DETAILS_RESULTS, API_WORKFLOW_EXECUTION_LOGS,
    API_WORKFLOW_EXECUTION_RERUN, API_WORKFLOW_EXECUTION_PERMANENT,
    API_AUTH_API_KEYS, API_AUTH_API_KEY,
    API_ZIP_DOWNLOADS_ASSET, API_ZIP_DOWNLOADS_ASSET_REQUEST, API_ZIP_DOWNLOADS_ASSET_REQUEST_URL,
    API_ZIP_DOWNLOADS_GLOBAL, API_ZIP_DOWNLOADS_ASSET_ALL_USERS, FEATURE_ZIPDOWNLOADS,
    ZIP_DOWNLOADS_DISABLED_API_MESSAGE,
    ZIP_DOWNLOADS_DISABLED_MESSAGE, ZIP_DOWNLOAD_NOT_FOUND_API_MESSAGE,
    ZIP_DOWNLOAD_CAP_REACHED_API_MESSAGE, ZIP_DOWNLOAD_ACTIVE_STATUSES, ADDON_BUSINESS_REFUSAL_429_MESSAGES,
    ZIP_DOWNLOAD_TERMINAL_STATUSES, ZIP_DOWNLOAD_STREAM_TIMEOUT, ZIP_DOWNLOAD_STREAM_CHUNK_BYTES,
    ZIP_DOWNLOAD_INTENT_PARAM, ZIP_DOWNLOAD_CANCEL_INTENT,
    API_JOBS, API_JOBS_KINDS, API_JOBS_ALL_USERS, API_JOB_BY_ID, API_JOB_CANCEL, API_JOB_OUTPUT_URL,
    JOB_KIND_NOT_FOUND_API_MESSAGE, JOB_LIMIT_API_MESSAGE,
    API_COMPLIANCE_SCHEMAS, API_COMPLIANCE_SCHEMA_BY_NAME,
    API_COMPLIANCE_BIND_DATABASE, API_COMPLIANCE_BIND_ASSET,
    API_COMPLIANCE_EVALUATE_ASSET, API_COMPLIANCE_EVALUATE_DATABASE, API_COMPLIANCE_SWEEP_SCHEMA,
    API_COMPLIANCE_EVALUATIONS_ASSET,
    API_COMPLIANCE_STATE_ASSET, API_COMPLIANCE_STATE_DATABASE,
    API_COMPLIANCE_QUARANTINE, API_COMPLIANCE_QUARANTINE_RELEASE, API_COMPLIANCE_QUARANTINE_EXCEPTION,
    API_COMPLIANCE_CASCADES, API_COMPLIANCE_CASCADE_BY_ID,
    API_COMPLIANCE_CASCADE_APPROVE, API_COMPLIANCE_CASCADE_REJECT,
    API_COMPLIANCE_AUDIT, API_COMPLIANCE_AUDIT_ASSET
)
from ..version import get_version
from .exceptions import (
    APIError, UserRolesListingNotReadyError, ConfigurationError, VersionMismatchError, AuthenticationError, OverrideTokenError,
    TokenExpiredError, PermissionDeniedError, RequestBlockedError,
    APIUnavailableError, AssetNotFoundError, AssetAlreadyExistsError,
    DatabaseNotFoundError, DatabaseAlreadyExistsError, DatabaseDeletionError,
    BucketNotFoundError, InvalidDatabaseDataError, InvalidAssetDataError, FileUploadError,
    BucketRegistrationNotFoundError, InvalidBucketRegistrationError, BucketRegistrationConflictError,
    BucketRegistrationUnavailableError,
    AssetAlreadyArchivedError, AssetNotArchivedError, AssetDeletionError, TagNotFoundError, TagAlreadyExistsError,
    TagTypeNotFoundError, TagTypeAlreadyExistsError, TagTypeInUseError, 
    InvalidTagDataError, InvalidTagTypeDataError, AssetVersionError, AssetVersionNotFoundError,
    AssetVersionOperationError, InvalidAssetVersionDataError, AssetVersionRevertError, AssetVersionArchiveError,
    AssetLinkError, AssetLinkNotFoundError, AssetLinkValidationError, AssetLinkPermissionError,
    CycleDetectionError, AssetLinkAlreadyExistsError, InvalidRelationshipTypeError, AssetLinkOperationError,
    RateLimitExceededError, RetryExhaustedError,
    PipelineNotFoundError, PipelineAlreadyExistsError, InvalidPipelineDataError,
    PipelineTemplateNotFoundError, PipelineTemplateAlreadyExistsError, InvalidPipelineTemplateDataError,
    WorkflowNotFoundError, WorkflowExecutionError, WorkflowAlreadyRunningError,
    InvalidWorkflowDataError,
    WorkflowTriggerNotFoundError, InvalidWorkflowTriggerDataError,
    ExecutionNotFoundError, ExecutionInProgressError, InvalidExecutionDataError,
    SearchUnavailableError,
    ZipDownloadError, ZipDownloadDisabledError, ZipDownloadNotFoundError,
    InvalidZipDownloadRequestError, ZipDownloadLimitError, ZipDownloadNotReadyError,
    ZipDownloadExpiredError, ZipDownloadStateError, ZipDownloadTransferError,
    UploadStatusNotFoundError, RouteNotDeployedError,
    ComplianceSchemaNotFoundError, ComplianceCascadeNotFoundError, InvalidComplianceDataError,
    AuditSearchError, AuditSearchNotSupportedError, InvalidAuditRequestError, AuditQueryNotFoundError,
    JobError, JobNotFoundError, JobKindNotFoundError, InvalidJobRequestError, JobLimitError, JobNotCancellableError
)
from .exceptions import GlobalInfrastructureError, InvalidRequestPathError
from .profile import ProfileManager, read_active_profile_name
from .retry_config import get_retry_config
from .addon_api_client import AddonAPIClientMixin
from .custom_api_client import CustomAPIClientMixin
from .request_paths import _path_segment, route_path  # noqa: F401 - route_path is re-exported
from .logging import scrub_text

# How many times `list_user_roles` asks again on a 503 (the listing is being prepared after an upgrade).
USER_ROLES_UNAVAILABLE_RETRIES = 3

# The exact 429 bodies that are a handler's business refusal rather than throttling
# (_is_business_refusal_429): retrying cannot clear them. The core one is the per-user active zip
# download cap; the add-ons declare theirs in addon_constants.py.
_BUSINESS_REFUSAL_429_MESSAGES = (ZIP_DOWNLOAD_CAP_REACHED_API_MESSAGE, JOB_LIMIT_API_MESSAGE) + tuple(ADDON_BUSINESS_REFUSAL_429_MESSAGES)


def has_control_character(text: str) -> bool:
    """Whether ``text`` holds a C0 control character or DEL, which no request path may carry
    (``_request_path``): a command whose request path names such a value is refused before any request."""
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in text)


def _request_path(endpoint: str) -> str:
    """The endpoint as it is joined onto the base URL, refused before any request when its path has an
    empty, '.' or '..' segment, a control character, '?' or '#', raw or percent-encoded where
    decoding applies: the join drops an empty segment, resolves a dot segment (requests decodes an
    encoded dot first) and changes a path that contains a control character, and a '?' or '#' ends
    the path, so a path value carrying one would address another route. Query parameters go in
    `params`."""
    path = endpoint.lstrip('/')
    if '?' in path or '#' in path:
        raise InvalidRequestPathError(
            "A request path may not contain '?' or '#': it would address another route")
    for segment in path.split('/'):
        decoded = segment
        while unquote(decoded) != decoded:
            decoded = unquote(decoded)
        if has_control_character(segment) or has_control_character(decoded):
            raise InvalidRequestPathError(
                "A request path may not contain a control character: it would address another route")
        # A dot segment behind an encoded slash, or before a ';' parameter, is refused too.
        if not segment or any(part.split(';', 1)[0] in ('.', '..') for part in decoded.split('/')):
            raise InvalidRequestPathError(
                "A request path may not have an empty, '.' or '..' segment: it would address another route")
    return path


class APIClient(AddonAPIClientMixin, CustomAPIClientMixin):
    """HTTP client for VAMS API Gateway.

    Inherits the methods the optional add-ons add (``addon_api_client.AddonAPIClientMixin``) and
    the methods a fork adds (``custom_api_client.CustomAPIClientMixin``, shipped empty).
    """
    
    def __init__(self, base_url: str, profile_manager: Optional[ProfileManager] = None,
                 bearer_token: Optional[str] = None):
        """Create a client for one VAMS API.

        ``bearer_token`` is for a process that serves several users, such as a remote
        MCP server: it builds one client per request from the caller's own token. The token lives
        on this instance only. It is sent as ``Authorization: Bearer <token>`` on every
        authenticated request, never written to a profile file, never refreshed (the client holds
        no refresh token), and a 401 or authorizer deny is reported at once rather than retried. In
        that mode no profile is read or written: with no ``profile_manager`` given,
        ``self.profile_manager`` is None and nothing reads the active profile. The CLI's own
        commands keep passing a ``profile_manager`` and never set this.
        """
        self.base_url = base_url.rstrip('/')
        self._bearer_token = _validated_bearer_token(bearer_token) if bearer_token is not None else None
        if self._bearer_token is not None:
            self.profile_manager = profile_manager
        else:
            # A bare ProfileManager() targets the DEFAULT profile, not the active one, so a client
            # constructed without one would read another deployment's credentials.
            self.profile_manager = profile_manager or ProfileManager(read_active_profile_name())
        self.session = requests.Session()
        # requests reads a timeout only from the per-request keyword, never from an attribute on the
        # Session, so the pair is applied in _make_request instead.
        self.request_timeout = (DEFAULT_TIMEOUT, DEFAULT_READ_TIMEOUT)

    @property
    def uses_injected_token(self) -> bool:
        """True when this client authenticates with a per-instance ``bearer_token``."""
        return self._bearer_token is not None

    def _get_headers(self, include_auth: bool = True) -> Dict[str, str]:
        """Get request headers."""
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': f'vamscli/{get_version()}'
        }
        
        if include_auth:
            if self._bearer_token is not None:
                headers['Authorization'] = f"Bearer {self._bearer_token}"
                return headers
            auth_profile = self.profile_manager.load_auth_profile()
            if auth_profile and 'access_token' in auth_profile:
                headers['Authorization'] = f"Bearer {auth_profile['access_token']}"
                
        return headers
        
    def _validate_token_before_request(self, include_auth: bool = True):
        """Validate token before making request (pre-flight check for override tokens)."""
        if not include_auth or self._bearer_token is not None:
            # An injected token is checked by the API's authorizer, which answers 401 for an
            # expired one; there is no saved profile to read an expiry from.
            return
            
        # Check if we have an override token and validate it
        if self.profile_manager.is_override_token():
            if self.profile_manager.is_token_expired():
                expiration_info = self.profile_manager.get_token_expiration_info()
                raise OverrideTokenError(
                    "Override token has expired. Please provide a new token with "
                    "'vamscli auth set-override -u <user-id> --token-stdin' or "
                    "'vamscli auth login --user-id <user-id> --token-override-stdin'"
                )
    
    def _make_request(self, method: str, endpoint: str, include_auth: bool = True,
                     retry_count: int = 0, throttle_retry_count: int = 0,
                     raise_http_errors: bool = False, **kwargs) -> requests.Response:
        """Make HTTP request with error handling and retries for both auth and throttling.

        `raise_http_errors` leaves a non-2xx as the original `requests.exceptions.HTTPError` instead
        of converting it to an `APIError` here, for callers that map the status code and the handler's
        response body onto their own domain exception. An endpoint whose path has an empty, '.' or '..'
        segment, a control character, '?' or '#' raises `InvalidRequestPathError` before anything is
        sent (`_request_path`).

        A 403 is read first (`_classify_403`), whatever `raise_http_errors` says. After one send, a web
        ACL block (with auth, a bare "Forbidden" too) raises `RequestBlockedError`, a request outside
        every deployed route an `APIError`, and, with auth, a handler's or the resource policy's refusal
        `PermissionDeniedError`. Only the authorizer's deny, or a 403 of no known shape, is refreshed and
        resent.

        A 401 means the credential did not authenticate (VAMS 2.7.0 and later answer an expired or
        invalid token, and an unknown, disabled or expired API key, with 401; issue #1212). It is
        refreshed and resent up to MAX_AUTH_RETRIES times, and one that persists raises
        `AuthenticationError`. The authorizer-deny refresh above is kept for deployments older than
        2.7.0, which answer the same credentials with a 403.
        """
        # Import logging utilities
        from .logging import log_api_request, log_api_response
        import time
        
        # Pre-flight validation for override tokens
        self._validate_token_before_request(include_auth)
        
        url = urljoin(self.base_url + '/', _request_path(endpoint))
        headers = self._get_headers(include_auth)
        retry_config = get_retry_config()
        # The bearer token this request carries — passed to _try_refresh_token so concurrent 401/403
        # handlers can detect an already-completed refresh (single-flight) instead of stampeding.
        request_token = headers.get('Authorization', '').replace('Bearer ', '') or None
        
        # Log API request (always to file, console if verbose)
        try:
            log_api_request(method, url, headers, kwargs.get('json') or kwargs.get('data'))
        except Exception:
            # Don't fail if logging fails
            pass
        
        # setdefault, so a caller that names its own timeout (the availability probe) keeps it.
        kwargs.setdefault('timeout', self.request_timeout)

        try:
            start_time = time.time()
            response = self.session.request(method, url, headers=headers, **kwargs)
            duration = time.time() - start_time
            
            # Log API response (always to file, console if verbose)
            try:
                response_data = None
                try:
                    if _redirected_host(response, url):
                        response_data = _redirect_target_response_summary(response)
                    elif response.content:
                        # Try to parse as JSON for better formatting
                        try:
                            response_data = response.json()
                        except Exception:
                            # If not JSON, use text
                            response_data = response.text
                except Exception:
                    pass
                log_api_response(response.status_code, response_data, duration)
            except Exception:
                # Don't fail if logging fails
                pass
            
            # Handle 429 rate limiting with exponential backoff. A 429 whose body is a known business
            # refusal (the per-user active zip download cap, an add-on's quota) is not throttling: backing
            # off cannot clear it, so it goes straight to the caller's status mapping.
            if response.status_code == 429 and not _is_business_refusal_429(response):
                if retry_config.should_retry(throttle_retry_count):
                    # Parse Retry-After header if present
                    retry_after = None
                    retry_after_header = response.headers.get('Retry-After')
                    if retry_after_header:
                        try:
                            retry_after = int(retry_after_header)
                        except (ValueError, TypeError):
                            pass
                    
                    # Calculate delay with exponential backoff
                    delay = retry_config.calculate_delay(throttle_retry_count, retry_after)
                    
                    # Show progress and sleep
                    retry_config.sleep_with_progress(
                        delay, 
                        throttle_retry_count + 1, 
                        retry_config.max_retry_attempts + 1,
                        show_progress=True
                    )
                    
                    # Retry the request
                    return self._make_request(
                        method, endpoint, include_auth, retry_count,
                        throttle_retry_count + 1, raise_http_errors, **kwargs
                    )
                else:
                    # All retry attempts exhausted
                    error_msg = (
                        f"Rate limit exceeded. All {retry_config.max_retry_attempts} retry attempts exhausted. "
                        f"The API is currently throttling requests. Please try again later."
                    )
                    raise RetryExhaustedError(error_msg)
            
            # Handle 401 errors with retry logic
            if response.status_code == 401 and include_auth and self._bearer_token is not None:
                # An injected per-call token has no refresh token behind it, so nothing is retried.
                raise AuthenticationError(_INJECTED_TOKEN_REJECTED_MESSAGE)
            if response.status_code == 401 and include_auth and retry_count < MAX_AUTH_RETRIES:
                # For override tokens, don't retry - fail immediately with clear message
                if self.profile_manager.is_override_token():
                    raise OverrideTokenError(
                        "Override token authentication failed. The token may be invalid or expired. "
                        "Please provide a new token with 'vamscli auth set-override -u <user-id> --token-stdin' "
                        "or 'vamscli auth login --user-id <user-id> --token-override-stdin'"
                    )
                
                # Try to refresh token or re-authenticate (for Cognito tokens only)
                if self._try_refresh_token(token_before=request_token):
                    return self._make_request(
                        method, endpoint, include_auth, retry_count + 1,
                        throttle_retry_count, raise_http_errors, **kwargs
                    )
                else:
                    raise AuthenticationError("Authentication failed. Please run 'vamscli auth login' to re-authenticate.")

            # A 401 that persists through every refresh: the API's authorizer answers a credential
            # that does not authenticate (expired, invalid, or an unknown, disabled or expired API
            # key) with 401. Reported as a sign-in problem, whatever raise_http_errors says, instead
            # of falling through to a generic "API request failed (401)" APIError.
            if response.status_code == 401 and include_auth:
                raise AuthenticationError(
                    "Authentication failed: the VAMS API did not accept the credential even after "
                    "refreshing it (HTTP 401). Please run 'vamscli auth login' to re-authenticate."
                )
            
            # A 403 is answered by one of several parties, told apart by the response, or by the host a
            # followed redirect reached. Only the authorizer's deny can be cured by a fresh token, so
            # nothing else is refreshed or resent.
            if response.status_code == 403:
                redirected_host = _redirected_host(response, url)
                if redirected_host:
                    raise APIError(_REDIRECT_TARGET_REFUSED_MESSAGE.format(host=redirected_host))
                forbidden = _classify_403(response)
                if forbidden == FORBIDDEN_WAF or (forbidden == FORBIDDEN_WAF_OR_STAGE and include_auth):
                    raise RequestBlockedError(
                        _WAF_BLOCKED_MESSAGE if forbidden == FORBIDDEN_WAF else _WAF_OR_STAGE_MESSAGE,
                        request_id=_forbidden_request_id(response),
                        confirmed=forbidden == FORBIDDEN_WAF,
                    )
                if forbidden == FORBIDDEN_NO_ROUTE:
                    raise RouteNotDeployedError(
                        f"No deployed API route matches {method.upper()} {urlparse(url).path} (HTTP 403). "
                        "The deployment may be older than this CLI, or the add-on that serves the route "
                        "is not deployed."
                    )
                if include_auth and forbidden == FORBIDDEN_RESOURCE_POLICY:
                    raise PermissionDeniedError(_RESOURCE_POLICY_MESSAGE)
                if include_auth and forbidden == FORBIDDEN_HANDLER:
                    code = _api_error_code(response)
                    raise PermissionDeniedError.for_code(code)(
                        f"Access forbidden. {_api_error_message(response, _GATEWAY_UNKNOWN_ROUTE_MESSAGE)}",
                        code=code)
                if include_auth and self._bearer_token is not None:
                    # The authorizer refused the injected token; there is no refresh to try.
                    raise PermissionDeniedError(_INJECTED_TOKEN_DENIED_MESSAGE)
                if include_auth and retry_count < MAX_AUTH_RETRIES:
                    # For override tokens, check if expired
                    if self.profile_manager.is_override_token():
                        if self.profile_manager.is_token_expired():
                            raise TokenExpiredError(
                                "Override token has expired. Please provide a new token with "
                                "'vamscli auth set-override -u <user-id> --token-stdin' or "
                                "'vamscli auth login --user-id <user-id> --token-override-stdin'"
                            )
                        else:
                            # Token not expired, this is a permission issue
                            raise PermissionDeniedError(
                                "Access forbidden. You do not have permission to perform this action. "
                                "Contact your administrator if you believe this is an error."
                            )

                    # For Cognito tokens, try to refresh and retry
                    if self._try_refresh_token(token_before=request_token):
                        return self._make_request(
                            method, endpoint, include_auth, retry_count + 1,
                            throttle_retry_count, raise_http_errors, **kwargs
                        )
                    else:
                        # Refresh failed - could be expired token or permission issue
                        # Check if token is expired
                        if self.profile_manager.is_token_expired():
                            raise TokenExpiredError(
                                "Authentication token has expired. Please run 'vamscli auth login' to re-authenticate."
                            )
                        else:
                            # Not expired, this is a permission issue
                            raise PermissionDeniedError(
                                "Access forbidden. You do not have permission to perform this action. "
                                "Contact your administrator if you believe this is an error."
                            )
                if include_auth:
                    raise PermissionDeniedError(_AUTHORIZER_DENIED_MESSAGE)
            
            response.raise_for_status()
            return response
            
        except (RateLimitExceededError, RetryExhaustedError, TokenExpiredError, PermissionDeniedError):
            # Re-raise specific errors without wrapping
            raise
        except requests.exceptions.HTTPError as e:
            # A host the request was redirected to (a presigned Amazon S3 URL) is named by its host
            # and status only, as the 403 case above does: the exception text repeats the full URL.
            redirected_host = _redirected_host(e.response, url)
            if redirected_host:
                raise APIError(_REDIRECT_TARGET_FAILED_MESSAGE.format(
                    host=redirected_host, status=e.response.status_code)) from None
            if raise_http_errors:
                # The caller maps the status code and the handler's body itself.
                raise

            raise _generic_api_error(e)
        except requests.exceptions.ConnectionError as e:
            _raise_if_redirect_target_unreachable(e, url)
            raise APIError(
                f"Connection error: Unable to connect to the VAMS API. "
                "Please check your network connection and verify the API Gateway URL is correct. "
                f"Details: {scrub_text(str(e))}"
            )
        except requests.exceptions.Timeout as e:
            _raise_if_redirect_target_unreachable(e, url)
            raise APIError(
                f"Request timeout: The VAMS API did not respond in time. "
                "The service may be experiencing high load. Please try again later. "
                f"Details: {scrub_text(str(e))}"
            )
        except requests.exceptions.RequestException as e:
            _raise_if_redirect_target_unreachable(e, url)
            raise APIError(f"Request failed: {scrub_text(str(e))}")
            
    def _try_refresh_token(self, token_before: Optional[str] = None) -> bool:
        """Try to refresh the authentication token or re-authenticate using saved credentials.

        Serialized across threads via _TOKEN_REFRESH_LOCK (single-flight): when concurrent uploads
        each hit a 403/401, only the first thread through the lock actually refreshes; the others
        see that the saved access token already changed from the one their request used
        (token_before) and reuse it instead of triggering another refresh + token rotation."""
        from .logging import log_auth_diagnostic, log_config_diagnostic

        if self._bearer_token is not None:
            # An injected token is never refreshed or replaced from a profile.
            return False

        if getattr(_REFRESH_IN_PROGRESS, "active", False):
            # A request made by this thread's own refresh: it is answered without a further refresh.
            log_auth_diagnostic(
                auth_type="token_refresh", status="nested_request_not_refreshed",
                details={'profile_name': self.profile_manager.profile_name})
            return False

        with _TOKEN_REFRESH_LOCK:
            _REFRESH_IN_PROGRESS.active = True
            try:
                # Another thread may have already refreshed while we waited for the lock. If the saved
                # access token differs from the one our failed request carried, treat it as refreshed.
                if token_before is not None:
                    current = (self.profile_manager.load_auth_profile() or {}).get('access_token')
                    if current and current != token_before:
                        log_auth_diagnostic(
                            auth_type="token_refresh", status="reused_concurrent_refresh",
                            details={'profile_name': self.profile_manager.profile_name})
                        return True
                return self._do_refresh_token()
            finally:
                _REFRESH_IN_PROGRESS.active = False

    def _do_refresh_token(self) -> bool:
        """Perform the actual token refresh / re-auth. Callers hold _TOKEN_REFRESH_LOCK."""
        from .logging import log_auth_diagnostic, log_config_diagnostic

        try:
            auth_profile = self.profile_manager.load_auth_profile()
            if not auth_profile or 'refresh_token' not in auth_profile:
                log_auth_diagnostic(
                    auth_type="token_refresh",
                    status="no_refresh_token",
                    details={'has_auth_profile': bool(auth_profile)}
                )
                # No refresh token available, try re-authentication with saved credentials
                return self._try_reauth_with_saved_credentials()
            
            # Load configuration to get Cognito settings
            config = self.profile_manager.load_config()
            amplify_config = config.get('amplify_config', {})
            
            # Log configuration diagnostic
            log_config_diagnostic(config, self.profile_manager.profile_name)
            
            region = amplify_config.get('region')
            user_pool_id = amplify_config.get('cognitoUserPoolId')
            client_id = amplify_config.get('cognitoAppClientId')
            
            if not all([region, user_pool_id, client_id]):
                log_auth_diagnostic(
                    auth_type="token_refresh",
                    status="incomplete_config",
                    details={
                        'has_region': bool(region),
                        'has_user_pool_id': bool(user_pool_id),
                        'has_client_id': bool(client_id)
                    }
                )
                return self._try_reauth_with_saved_credentials()
            
            # Import here to avoid circular imports
            from ..auth.cognito import CognitoAuthenticator
            
            authenticator = CognitoAuthenticator(region, user_pool_id, client_id)
            
            # Try to refresh tokens
            new_tokens = authenticator.refresh_token(auth_profile['refresh_token'])
            
            # Update auth profile with new tokens
            auth_profile.update(new_tokens)
            self.profile_manager.save_auth_profile(auth_profile)
            
            log_auth_diagnostic(
                auth_type="token_refresh",
                status="success",
                details={'profile_name': self.profile_manager.profile_name}
            )
            
            return True
            
        except Exception as e:
            log_auth_diagnostic(
                auth_type="token_refresh",
                status="failure",
                details={'profile_name': self.profile_manager.profile_name},
                error=e
            )
            # If refresh fails, try re-authentication with saved credentials
            return self._try_reauth_with_saved_credentials()
    
    def _try_reauth_with_saved_credentials(self) -> bool:
        """Try to re-authenticate using saved credentials."""
        from .logging import log_auth_diagnostic
        
        try:
            # Check if we have saved credentials
            saved_credentials = self.profile_manager.load_credentials()
            if not saved_credentials or 'username' not in saved_credentials or 'password' not in saved_credentials:
                log_auth_diagnostic(
                    auth_type="reauth_saved_creds",
                    status="no_saved_credentials",
                    details={'has_credentials': bool(saved_credentials)}
                )
                return False
            
            log_auth_diagnostic(
                auth_type="reauth_saved_creds",
                status="attempting",
                details={
                    'user_id': saved_credentials['username'],
                    'profile_name': self.profile_manager.profile_name
                }
            )
            
            # Load configuration to get Cognito settings
            config = self.profile_manager.load_config()
            amplify_config = config.get('amplify_config', {})
            
            region = amplify_config.get('region')
            user_pool_id = amplify_config.get('cognitoUserPoolId')
            client_id = amplify_config.get('cognitoAppClientId')
            
            if not all([region, user_pool_id, client_id]):
                log_auth_diagnostic(
                    auth_type="reauth_saved_creds",
                    status="incomplete_config",
                    details={
                        'has_region': bool(region),
                        'has_user_pool_id': bool(user_pool_id),
                        'has_client_id': bool(client_id)
                    }
                )
                return False
            
            # Import here to avoid circular imports
            from ..auth.cognito import CognitoAuthenticator
            
            authenticator = CognitoAuthenticator(region, user_pool_id, client_id)
            
            # Re-authenticate using saved credentials
            auth_result = authenticator.authenticate(
                saved_credentials['username'], 
                saved_credentials['password']
            )
            
            # Add user_id to the auth result
            auth_result['user_id'] = saved_credentials['username']
            
            # Save new authentication profile
            self.profile_manager.save_auth_profile(auth_result)
            
            # Try to call login profile API to validate and refresh user profile.
            # A failure here is non-blocking: we still have valid tokens and must
            # continue on to fetch feature switches below.
            login_profile_error = None
            try:
                login_profile_result = self.call_login_profile(saved_credentials['username'])
            except Exception as lp_error:
                login_profile_error = lp_error

            # Try to fetch feature switches independently of the login-profile result
            secure_config_error = None
            try:
                secure_config_result = self.get_secure_config()
                self.profile_manager.save_feature_switches(secure_config_result)
            except Exception as sc_error:
                # Feature switches fetch failure is non-blocking
                secure_config_error = sc_error

            if login_profile_error is None and secure_config_error is None:
                log_auth_diagnostic(
                    auth_type="reauth_saved_creds",
                    status="success",
                    details={
                        'user_id': saved_credentials['username'],
                        'profile_name': self.profile_manager.profile_name,
                        'secure_config': secure_config_result
                    }
                )
            else:
                log_auth_diagnostic(
                    auth_type="reauth_saved_creds",
                    status="success_partial",
                    details={
                        'user_id': saved_credentials['username'],
                        'profile_name': self.profile_manager.profile_name,
                        'login_profile_error': str(login_profile_error) if login_profile_error else None,
                        'secure_config_error': str(secure_config_error) if secure_config_error else None
                    }
                )

            return True
            
        except Exception as e:
            log_auth_diagnostic(
                auth_type="reauth_saved_creds",
                status="failure",
                details={'profile_name': self.profile_manager.profile_name},
                error=e
            )
            # If re-authentication fails, return False
            return False
        
    def get(self, endpoint: str, include_auth: bool = True, **kwargs) -> requests.Response:
        """Make GET request."""
        return self._make_request('GET', endpoint, include_auth, **kwargs)
        
    def post(self, endpoint: str, data: Optional[Dict[str, Any]] = None,
             include_auth: bool = True, **kwargs) -> requests.Response:
        """Make POST request."""
        if data:
            kwargs['json'] = data
        return self._make_request('POST', endpoint, include_auth, **kwargs)

    def put(self, endpoint: str, data: Optional[Dict[str, Any]] = None,
            include_auth: bool = True, **kwargs) -> requests.Response:
        """Make PUT request."""
        if data:
            kwargs['json'] = data
        return self._make_request('PUT', endpoint, include_auth, **kwargs)
        
    def delete(self, endpoint: str, include_auth: bool = True, **kwargs) -> requests.Response:
        """Make DELETE request."""
        return self._make_request('DELETE', endpoint, include_auth, **kwargs)
        
    def check_version(self) -> Dict[str, str]:
        """Check API version and compare with CLI version."""
        try:
            response = self.get(API_VERSION, include_auth=False)
            api_version_data = response.json()
            
            api_version = api_version_data.get('version', 'unknown')
            cli_version = get_version()
            
            return {
                'api_version': api_version,
                'cli_version': cli_version,
                'match': api_version == cli_version
            }
            
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to check API version: {e}")
            
    def get_amplify_config(self) -> Dict[str, Any]:
        """Get Amplify configuration from API.

        A redirect hop to plain http is refused, unless the base URL is itself http and the hop stays
        on its host: `setup` accepts plain http only for a loopback base URL. Every hop is checked, not
        only the last.
        """
        try:
            response = self.get(API_AMPLIFY_CONFIG, include_auth=False)
            history = getattr(response, 'history', None)
            final_url = getattr(response, 'url', None)
            if isinstance(history, list) and history and isinstance(final_url, str):
                base = urlparse(self.base_url)
                # history[0] is the request the caller made; each later entry and the final response
                # is a hop a redirect chose.
                for hop_url in [getattr(r, 'url', '') for r in history[1:]] + [final_url]:
                    hop = urlparse(hop_url if isinstance(hop_url, str) else '')
                    if hop.scheme == 'http' and (base.scheme != 'http' or hop.hostname != base.hostname):
                        raise ConfigurationError(
                            f"The deployment redirected the configuration read to plain http ({hop.hostname}). "
                            "Run setup with the deployment's https URL.")
            return response.json()
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get Amplify configuration: {e}")
    
    def check_api_availability(self) -> Dict[str, Any]:
        """Check if API is available and compatible."""
        try:
            # Use a shorter timeout for availability check
            response = self.session.get(
                urljoin(self.base_url + '/', API_VERSION.lstrip('/')),
                headers={'User-Agent': f'vamscli/{get_version()}'},
                timeout=10
            )
            
            if response.status_code == 404:
                raise APIUnavailableError(
                    "VAMS API version endpoint not found (HTTP 404). Check that the stored API Gateway "
                    "URL points at a VAMS deployment (see 'vamscli profile info')."
                )
            
            if response.status_code == 403:
                forbidden = _classify_403(response)
                if forbidden == FORBIDDEN_WAF:
                    raise RequestBlockedError(_WAF_BLOCKED_MESSAGE, request_id=_forbidden_request_id(response))
                if forbidden == FORBIDDEN_WAF_OR_STAGE:
                    raise APIUnavailableError(
                        "VAMS API answered the version check with a bare 403 \"Forbidden\": the deployment's "
                        "AWS WAF web ACL blocked the request, or the stored API Gateway URL names no deployed "
                        "stage (see 'vamscli profile info')."
                    )
                if forbidden == FORBIDDEN_AUTHORIZER:
                    # The API answered, so this is a refusal and not an outage.
                    raise PermissionDeniedError(_VERSION_CHECK_DENIED_MESSAGE)

            response.raise_for_status()
            try:
                version_data = response.json()
            except ValueError as e:
                # requests raises its JSONDecodeError, a RequestException too, for a body that is not
                # JSON, so it is caught here rather than by the RequestException handler below.
                raise APIUnavailableError(_VERSION_CHECK_UNREADABLE_MESSAGE.format(error=type(e).__name__))
            api_version = version_data.get('version', 'unknown')
            
            # Availability only. An API older than MINIMUM_API_VERSION is refused for data commands by
            # `requires_setup_and_auth` from the version stored at setup / login, so `auth login` and
            # the other commands that use this check keep working against an older deployment.
            return {
                'available': True,
                'version': api_version,
                'compatible': not api_version_is_too_old(api_version)
            }
            
        except (APIUnavailableError, RequestBlockedError, GlobalInfrastructureError):
            # Re-raise our specific errors
            raise
        except requests.exceptions.ConnectionError:
            raise APIUnavailableError(
                "VAMS API is not currently available. Please check your network connection "
                "and verify the API Gateway URL is correct."
            )
        except requests.exceptions.Timeout:
            raise APIUnavailableError(
                "VAMS API is not responding. The service may be temporarily unavailable."
            )
        except requests.exceptions.RequestException as e:
            raise APIUnavailableError(
                f"VAMS API is not currently available: {e}"
            )
        except Exception as e:
            raise APIUnavailableError(_VERSION_CHECK_UNREADABLE_MESSAGE.format(error=type(e).__name__))
    
    def call_login_profile(self, user_id: str) -> Dict[str, Any]:
        """Validate the sign-in with the login profile API, and record the profile when it has no email.

        The GET validates the credential and returns the stored profile. When that profile has no
        email, the sign-in POST the web application makes follows (``_record_login_profile``).
        ``email_recorded`` is True or False once a response showed the profile, and None when no
        profile was written (an API key) or the write failed, ``profile_record_error`` then saying why.
        """
        try:
            endpoint = f"{API_LOGIN_PROFILE}/{_path_segment(user_id)}"
            response = self.get(endpoint, include_auth=True)
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code in [401, 403]:
                # Authentication failed - clear credentials (an injected token has none saved)
                if self.profile_manager is not None and self._bearer_token is None:
                    self.profile_manager.delete_auth_profile()
                
                if e.response.status_code == 401:
                    raise AuthenticationError(
                        f"Authentication failed: Invalid or expired token for user '{user_id}'. "
                        "Credentials have been cleared. Please re-authenticate."
                    )
                else:  # 403
                    raise AuthenticationError(
                        f"Authentication failed: User '{user_id}' is not authorized. "
                        "Credentials have been cleared. Please contact your administrator."
                    )
            else:
                # Other HTTP errors
                raise APIError(f"Login profile API call failed: {e}")
                
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to call login profile API: {e}")

        # The authentication was successful.
        result = {
            'success': True,
            'user_id': user_id,
            'profile_refreshed': True
        }
        # shortcut: a profile that already has an email is not rewritten, so a changed email reaches it
        # through the web application's sign-in only; rewrite it here too once the CLI can tell that the
        # sign-in token carries an email, so a token without one never blanks a stored address.
        if _login_profile_email(response):
            result['email_recorded'] = True
        else:
            result.update(self._record_login_profile(endpoint))
        return result

    def _record_login_profile(self, endpoint: str) -> Dict[str, Any]:
        """Send the web application's sign-in POST, so the API writes the user's login profile.

        The request has no body: the API takes the email from the verified token's claims, and the CLI
        never supplies one. An Amazon Cognito sign-in sends its ID token, as the web application does;
        it is the Cognito token that carries the email claim in every partition. Any other sign-in
        sends the credential the GET used. A VAMS API key writes nothing. A failure is returned rather
        than raised, since the GET has already validated the sign-in.
        """
        if self._bearer_token is not None:
            credential, id_token = self._bearer_token, None
        else:
            auth_profile = (self.profile_manager.load_auth_profile() if self.profile_manager else None) or {}
            credential, id_token = auth_profile.get('access_token'), auth_profile.get('id_token')
        if not isinstance(credential, str) or credential.startswith(_API_KEY_PREFIX):
            return {'email_recorded': None}

        try:
            writer = self
            if isinstance(id_token, str) and id_token:
                writer = APIClient(self.base_url, self.profile_manager, bearer_token=id_token)
            response = writer.post(endpoint, include_auth=True)
        except Exception as e:
            return {'email_recorded': None, 'profile_record_error': str(e)}
        return {'email_recorded': _login_profile_email(response) is not None}
    
    def get_secure_config(self) -> Dict[str, Any]:
        """
        Fetch fsecure config from secure-config API.
        
        Returns:
            API response data with featuresEnabled string
        
        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        try:
            response = self.get(API_SECURE_CONFIG, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to fetch feature switches: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to fetch feature switches: {e}")
    
    def create_asset(self, asset_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new asset using the /assets POST endpoint.
        
        Args:
            asset_data: Asset creation data matching CreateAssetRequestModel
        
        Returns:
            API response data with assetId and message
        
        Raises:
            AssetAlreadyExistsError: When asset already exists
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetDataError: When asset data is invalid
            APIError: When API call fails
        """
        try:
            response = self.post(API_ASSETS, data=asset_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                # A capability refusal is told apart by its `code`, ahead of any wording match below
                if _api_error_code(e.response) in CAPABILITY_ERROR_CODES:
                    raise _with_capability_code(e, _json_as_api_error(e, InvalidAssetDataError(f"Invalid asset data: {error_message}")))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, AssetAlreadyExistsError(f"Asset already exists: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid asset data: {error_message}"))
                    
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError("Database not found"))
            else:
                raise _generic_api_error(e, "Failed to create asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create asset: {e}")
    
    def update_asset(self, database_id: str, asset_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an existing asset using the /database/{databaseId}/assets/{assetId} PUT endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            update_data: Asset update data matching UpdateAssetRequestModel
        
        Returns:
            API response data with operation result
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetDataError: When update data is invalid
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_DATABASE_ASSET, databaseId=database_id, assetId=asset_id)
            response = self.put(endpoint, data=update_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                # A capability refusal is told apart by its `code`, ahead of any wording match below
                if _api_error_code(e.response) in CAPABILITY_ERROR_CODES:
                    raise _with_capability_code(e, _json_as_api_error(e, InvalidAssetDataError(f"Invalid update data: {error_message}")))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid update data: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to update asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update asset: {e}")
    
    def get_asset(self, database_id: str, asset_id: str, show_archived: bool = False) -> Dict[str, Any]:
        """
        Get an asset using the /database/{databaseId}/assets/{assetId} GET endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            show_archived: Whether to include archived assets
        
        Returns:
            API response data with asset details
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_DATABASE_ASSET, databaseId=database_id, assetId=asset_id)
            params = {}
            if show_archived:
                params['showArchived'] = 'true'
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to get asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset: {e}")

    def initialize_upload(self, database_id: str, asset_id: str, upload_type: str, files: list) -> dict:
        """Initialize a multipart upload for asset files or preview."""
        from ..constants import API_UPLOADS
        
        endpoint = API_UPLOADS
        data = {
            "databaseId": database_id,
            "assetId": asset_id,
            "uploadType": upload_type,
            "files": files
        }
        
        try:
            response = self.post(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid upload data: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to initialize upload: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to initialize upload: {e}")

    def complete_upload(self, upload_id: str, database_id: str, asset_id: str, upload_type: str, files: list) -> dict:
        """Complete a multipart upload.
        
        Note: 503 Service Unavailable responses are treated as successful asynchronous operations.
        The backend will process the upload completion asynchronously when it returns 503.
        """
        from ..constants import API_UPLOADS_COMPLETE
        
        endpoint = route_path(API_UPLOADS_COMPLETE, uploadId=upload_id)
        data = {
            "databaseId": database_id,
            "assetId": asset_id,
            "uploadType": upload_type,
            "files": files
        }
        
        try:
            response = self.post(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 503:
                # 503 Service Unavailable means backend will process asynchronously
                # This is considered a success - return a synthetic success response
                return {
                    "message": "Upload completion accepted for asynchronous processing",
                    "overallSuccess": True,
                    "asynchronousProcessing": True,
                    "uploadId": upload_id,
                    "note": "Processing times are undergoing expected throttling. Your upload will be processed asynchronously."
                }
                
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid completion data: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'upload' in error_message.lower():
                    raise _json_as_api_error(e, FileUploadError(f"Upload '{upload_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            elif e.response.status_code == 409:
                # Some files failed but others may have succeeded
                error_data = e.response.json() if e.response.content else {}
                return error_data  # Return the partial success response
                
            else:
                raise _generic_api_error(e, "Failed to complete upload: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to complete upload: {e}")

    # File Management API Methods

    def create_folder(self, database_id: str, asset_id: str, folder_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a folder in an asset."""
        try:
            endpoint = route_path(API_CREATE_FOLDER, databaseId=database_id, assetId=asset_id)
            response = self.post(endpoint, data=folder_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid folder data: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to create folder: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create folder: {e}")

    def list_asset_files(self, database_id: str, asset_id: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """List files in an asset."""
        try:
            endpoint = route_path(API_LIST_FILES, databaseId=database_id, assetId=asset_id)
            response = self.get(endpoint, include_auth=True, params=params or {}, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to list asset files: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list asset files: {e}")

    def get_upload_status(self, database_id: str, asset_id: str, upload_id: str) -> Dict[str, Any]:
        """Status of an upload and the outcome of each of its files ingested asynchronously
        (files over 1 GiB). A 404 means no such upload is visible to the caller, or its files all
        landed at completion (its record is removed then).

        Final answers (UploadStatusNotFoundError for a 404 or a deployment without the route,
        InvalidAssetDataError for a 400, AuthenticationError for a 401) are told apart from
        transient failures (APIError: a 5xx, a network error), which a caller may poll again."""
        from ..constants import API_UPLOAD_STATUS

        try:
            endpoint = route_path(API_UPLOAD_STATUS, uploadId=upload_id)
            # raise_http_errors: the status code reaches the mapping below instead of becoming a
            # generic APIError in _make_request.
            response = self.get(endpoint, include_auth=True,
                                params={"databaseId": database_id, "assetId": asset_id},
                                raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise UploadStatusNotFoundError(
                    f"Upload '{upload_id}' not found for asset '{asset_id}' in database "
                    f"'{database_id}' (an upload whose files all landed at completion "
                    f"keeps no status)")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidAssetDataError(f"Invalid upload status request: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to get upload status: ")

        except RouteNotDeployedError as e:
            # The deployment has no upload status route (older than this CLI).
            raise UploadStatusNotFoundError(str(e))

        except (GlobalInfrastructureError, APIError):
            raise

        except Exception as e:
            raise APIError(f"Failed to get upload status: {e}")

    def get_file_info(self, database_id: str, asset_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get detailed information about a specific file."""
        try:
            endpoint = route_path(API_FILE_INFO, databaseId=database_id, assetId=asset_id)
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to get file information: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get file information: {e}")

    def move_file(self, database_id: str, asset_id: str, move_data: Dict[str, Any]) -> Dict[str, Any]:
        """Move a file within an asset."""
        try:
            endpoint = route_path(API_MOVE_FILE, databaseId=database_id, assetId=asset_id)
            response = self.post(endpoint, data=move_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid move operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to move file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to move file: {e}")

    def copy_file(self, database_id: str, asset_id: str, copy_data: Dict[str, Any]) -> Dict[str, Any]:
        """Copy a file within an asset or to another asset."""
        try:
            endpoint = route_path(API_COPY_FILE, databaseId=database_id, assetId=asset_id)
            response = self.post(endpoint, data=copy_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid copy operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to copy file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to copy file: {e}")

    def archive_file(self, database_id: str, asset_id: str, archive_data: Dict[str, Any]) -> Dict[str, Any]:
        """Archive a file (soft delete)."""
        try:
            endpoint = route_path(API_ARCHIVE_FILE, databaseId=database_id, assetId=asset_id)
            response = self.delete(endpoint, include_auth=True, json=archive_data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid archive operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to archive file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to archive file: {e}")

    def unarchive_file(self, database_id: str, asset_id: str, unarchive_data: Dict[str, Any]) -> Dict[str, Any]:
        """Unarchive a previously archived file."""
        try:
            endpoint = route_path(API_UNARCHIVE_FILE, databaseId=database_id, assetId=asset_id)
            response = self.post(endpoint, data=unarchive_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid unarchive operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to unarchive file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to unarchive file: {e}")

    def delete_asset_preview(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """Delete the asset preview file."""
        try:
            endpoint = route_path(API_DELETE_ASSET_PREVIEW, databaseId=database_id, assetId=asset_id)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'preview' in error_message.lower():
                    raise APIError(f"Asset preview not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to delete asset preview: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete asset preview: {e}")

    def delete_auxiliary_preview_files(self, database_id: str, asset_id: str, delete_data: Dict[str, Any]) -> Dict[str, Any]:
        """Delete auxiliary preview asset files."""
        try:
            endpoint = route_path(API_DELETE_AUXILIARY_PREVIEW, databaseId=database_id, assetId=asset_id)
            response = self.delete(endpoint, include_auth=True, json=delete_data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid delete operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'auxiliary' in error_message.lower() or 'preview' in error_message.lower():
                    raise APIError(f"Auxiliary files not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to delete auxiliary preview files: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete auxiliary preview files: {e}")

    def delete_file(self, database_id: str, asset_id: str, delete_data: Dict[str, Any]) -> Dict[str, Any]:
        """Permanently delete a file or files under a prefix."""
        try:
            endpoint = route_path(API_DELETE_FILE, databaseId=database_id, assetId=asset_id)
            # raise_http_errors: the status code reaches the mapping below instead of becoming a
            # generic APIError in _make_request.
            response = self.delete(endpoint, include_auth=True, json=delete_data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidAssetDataError(f"Invalid delete operation: {error_message}")
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
                
            else:
                raise _generic_api_error(e, "Failed to delete file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete file: {e}")

    def revert_file_version(self, database_id: str, asset_id: str, version_id: str, revert_data: Dict[str, Any]) -> Dict[str, Any]:
        """Revert a file to a previous version."""
        try:
            endpoint = route_path(
                API_REVERT_FILE_VERSION, databaseId=database_id, assetId=asset_id, versionId=version_id)
            response = self.post(endpoint, data=revert_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid revert operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'version' in error_message.lower() or 'file' in error_message.lower():
                    raise APIError(f"File or version not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to revert file version: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to revert file version: {e}")

    def set_primary_file(self, database_id: str, asset_id: str, primary_data: Dict[str, Any]) -> Dict[str, Any]:
        """Set or remove primary type metadata for a file."""
        try:
            endpoint = route_path(API_SET_PRIMARY_FILE, databaseId=database_id, assetId=asset_id)
            response = self.put(endpoint, data=primary_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid primary file operation: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                
            else:
                raise _generic_api_error(e, "Failed to set primary file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to set primary file: {e}")

    # Asset Management API Methods

    def archive_asset(self, database_id: str, asset_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        """
        Archive an asset (soft delete) using the /database/{databaseId}/assets/{assetId}/archiveAsset DELETE endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            reason: Optional reason for archiving the asset
        
        Returns:
            API response data with operation result
        
        Raises:
            AssetNotFoundError: When asset is not found
            AssetAlreadyArchivedError: When asset is already archived
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_ARCHIVE_ASSET, databaseId=database_id, assetId=asset_id)
            # Always send a body — the archive endpoint requires a non-empty request
            # body. confirmArchive signals intent; reason is optional.
            data = {'confirmArchive': True}
            if reason:
                data['reason'] = reason

            response = self.delete(endpoint, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already archived' in error_message.lower():
                    raise _json_as_api_error(e, AssetAlreadyArchivedError(f"Asset is already archived: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid archive operation: {error_message}"))
                    
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to archive asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to archive asset: {e}")

    def unarchive_asset(self, database_id: str, asset_id: str, reason: Optional[str] = None,
                        unarchive_files: bool = False) -> Dict[str, Any]:
        """
        Unarchive an asset (restore from soft delete) using the
        /database/{databaseId}/assets/{assetId}/unarchiveAsset PUT endpoint.

        Restores the asset record to active state. Files remain archived unless
        unarchive_files is True, which also restores the files archived by the
        asset archive operation (files archived individually beforehand always
        stay archived).

        Args:
            database_id: Database ID (with or without the #deleted suffix)
            asset_id: Asset ID
            reason: Optional reason for unarchiving the asset
            unarchive_files: Also restore files archived by the asset archive

        Returns:
            API response data with operation result

        Raises:
            AssetNotFoundError: When asset is not found
            AssetNotArchivedError: When the asset is not archived
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_UNARCHIVE_ASSET, databaseId=database_id, assetId=asset_id)
            data = {'confirmUnarchive': True}
            if reason:
                data['reason'] = reason
            if unarchive_files:
                data['unarchiveFiles'] = True

            response = self.put(endpoint, data=data, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))

                if 'not archived' in error_message.lower() or 'not in a valid archived state' in error_message.lower():
                    raise _json_as_api_error(e, AssetNotArchivedError(f"Asset is not archived: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid unarchive operation: {error_message}"))

            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))

                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))

            else:
                raise _generic_api_error(e, "Failed to unarchive asset: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to unarchive asset: {e}")

    def delete_asset_permanent(self, database_id: str, asset_id: str, reason: Optional[str] = None, confirm: bool = False) -> Dict[str, Any]:
        """
        Permanently delete an asset using the /database/{databaseId}/assets/{assetId}/deleteAsset DELETE endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            reason: Optional reason for deleting the asset
            confirm: Confirmation flag for permanent deletion
        
        Returns:
            API response data with operation result
        
        Raises:
            AssetNotFoundError: When asset is not found
            AssetDeletionError: When deletion operation fails
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_DELETE_ASSET, databaseId=database_id, assetId=asset_id)
            data = {
                'confirmPermanentDelete': confirm
            }
            if reason:
                data['reason'] = reason

            # raise_http_errors: the status code reaches the mapping below instead of becoming a
            # generic APIError in _make_request.
            response = self.delete(endpoint, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'confirmation' in error_message.lower() or 'confirm' in error_message.lower():
                    raise AssetDeletionError(f"Deletion confirmation required: {error_message}")
                else:
                    raise InvalidAssetDataError(f"Invalid delete operation: {error_message}")
                    
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise DatabaseNotFoundError(f"Database '{database_id}' not found")
                else:
                    raise AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
                    
            else:
                raise _generic_api_error(e, "Failed to delete asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete asset: {e}")

    # Database Management API Methods

    def create_database(self, database_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new database using the /database POST endpoint.
        
        Args:
            database_data: Database creation data with databaseId, description, defaultBucketId
        
        Returns:
            API response data with database creation result
        
        Raises:
            DatabaseAlreadyExistsError: When database already exists
            BucketNotFoundError: When bucket doesn't exist
            InvalidDatabaseDataError: When database data is invalid
            APIError: When API call fails
        """
        try:
            response = self.post(API_DATABASE, data=database_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                # A capability refusal is told apart by its `code`, ahead of any wording match below
                if _api_error_code(e.response) in CAPABILITY_ERROR_CODES:
                    raise _with_capability_code(e, _json_as_api_error(e, InvalidDatabaseDataError(f"Invalid database data: {error_message}")))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseAlreadyExistsError(f"Database already exists: {error_message}"))
                elif 'bucket' in error_message.lower() and 'not found' in error_message.lower():
                    raise _json_as_api_error(e, BucketNotFoundError(f"Bucket not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidDatabaseDataError(f"Invalid database data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create database: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create database: {e}")

    def update_database(self, database_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an existing database using the /database/{databaseId} PUT endpoint.
        
        Args:
            database_data: Database update data with databaseId and optional fields:
                - description: New database description
                - defaultBucketId: New default bucket ID
                - restrictMetadataOutsideSchemas: Enable/disable metadata restriction
                - restrictFileUploadsToExtensions: Set allowed file extensions
        
        Returns:
            API response data with database update result
        
        Raises:
            DatabaseNotFoundError: When database doesn't exist
            BucketNotFoundError: When bucket doesn't exist
            InvalidDatabaseDataError: When database data is invalid
            APIError: When API call fails
        """
        try:
            # Extract database_id and build endpoint
            database_id = database_data.get('databaseId')
            if not database_id:
                raise InvalidDatabaseDataError("databaseId is required for update")
            
            endpoint = route_path(API_DATABASE_BY_ID, databaseId=database_id)
            
            # Remove databaseId from data as it's in the path
            update_data = {k: v for k, v in database_data.items() if k != 'databaseId'}
            
            response = self.put(endpoint, data=update_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                # A capability refusal is told apart by its `code`, ahead of any wording match below
                if _api_error_code(e.response) in CAPABILITY_ERROR_CODES:
                    raise _with_capability_code(e, _json_as_api_error(e, InvalidDatabaseDataError(f"Invalid database data: {error_message}")))
                
                if 'bucket' in error_message.lower() and 'not found' in error_message.lower():
                    raise _json_as_api_error(e, BucketNotFoundError(f"Bucket not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidDatabaseDataError(f"Invalid database data: {error_message}"))
                    
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError("Database not found"))
            else:
                raise _generic_api_error(e, "Failed to update database: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update database: {e}")

    def get_database(self, database_id: str, show_deleted: bool = False) -> Dict[str, Any]:
        """
        Get a database using the /database/{databaseId} GET endpoint.
        
        Args:
            database_id: Database ID
            show_deleted: Whether to include deleted databases
        
        Returns:
            API response data with database details
        
        Raises:
            DatabaseNotFoundError: When database is not found
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_DATABASE_BY_ID, databaseId=database_id)
            params = {}
            if show_deleted:
                params['showDeleted'] = 'true'
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to get database: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get database: {e}")

    def list_databases(self, show_deleted: bool = False, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        List databases using the /database GET endpoint.
        
        Args:
            show_deleted: True lists ONLY the deleted databases (active ones are not listed)
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with databases list
        
        Raises:
            APIError: When API call fails
        """
        try:
            query_params = params or {}
            if show_deleted:
                query_params['showDeleted'] = 'true'
                
            response = self.get(API_DATABASE, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list databases: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list databases: {e}")

    def delete_database(self, database_id: str) -> Dict[str, Any]:
        """
        Delete a database using the /database/{databaseId} DELETE endpoint.
        
        Args:
            database_id: Database ID
        
        Returns:
            API response data with deletion result
        
        Raises:
            DatabaseNotFoundError: When database is not found
            DatabaseDeletionError: When database contains active resources
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_DATABASE_BY_ID, databaseId=database_id)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, DatabaseDeletionError(f"Database deletion failed: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete database: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete database: {e}")

    def list_buckets(self, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        List S3 bucket configurations using the /buckets GET endpoint.
        
        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with buckets list
        
        Raises:
            APIError: When API call fails
        """
        try:
            query_params = params or {}
            response = self.get(API_BUCKETS, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list buckets: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list buckets: {e}")

    # Asset bucket registration API methods (POST /buckets/register, /buckets/{bucketId}, available when
    # app.assetBuckets.runtimeRegistration.enabled is true). A 403 is raised by _make_request before these
    # handlers run (PermissionDeniedError carrying the API's reason).

    def get_bucket(self, bucket_id: str) -> Dict[str, Any]:
        """
        Get one bucket registration with its latest validation run (GET /buckets/{bucketId}).

        Args:
            bucket_id: The registration's bucketId

        Returns:
            The registration: the listing fields plus `validation` (or null)

        Raises:
            BucketRegistrationNotFoundError: No such registration, or the role may not read it (404)
            APIError: When the API call fails
        """
        try:
            endpoint = route_path(API_BUCKET_BY_ID, bucketId=bucket_id)
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            mapped = _bucket_registration_error(e, bucket_id)
            if mapped is not None:
                raise mapped
            raise _generic_api_error(e, "Failed to get bucket registration: ")

        except RouteNotDeployedError:
            raise BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get bucket registration: {e}")

    def register_bucket(self, registration_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Register a bucket and prefix of the deployment account at run time (POST /buckets/register).

        Args:
            registration_data: bucketName, bucketRegion, defaultSyncDatabaseId and the optional fields of
                RegisterBucketRequestModel (baseAssetsPrefix, bucketKmsKeyArn, assetLayout,
                autoCreateAssets, autoCreateDatabases, tagSyncedObjects, description)

        Returns:
            `message`, `revived`, `bucket` (the registration, `pending`) and `nextSteps`

        Raises:
            InvalidBucketRegistrationError: The API refused the request (400)
            BucketRegistrationConflictError: Already registered, or a concurrent change (409)
            APIError: When the API call fails
        """
        try:
            response = self.post(API_BUCKETS_REGISTER, data=registration_data, include_auth=True,
                                 raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            mapped = _bucket_registration_error(e)
            if mapped is not None:
                raise mapped
            raise _generic_api_error(e, "Failed to register bucket: ")

        except RouteNotDeployedError:
            raise BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to register bucket: {e}")

    def update_bucket(self, bucket_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Change, enable or disable a run-time bucket registration (PUT /buckets/{bucketId}).

        Args:
            bucket_id: The registration's bucketId
            update_data: At least one of status (`active`/`disabled`), defaultSyncDatabaseId,
                autoCreateAssets, autoCreateDatabases, tagSyncedObjects, description, bucketKmsKeyArn

        Returns:
            `message` and `bucket` (the registration after the change)

        Raises:
            BucketRegistrationNotFoundError: No such registration, or the role may not read it (404)
            InvalidBucketRegistrationError: The API refused the change (400)
            BucketRegistrationConflictError: Not validated, a transition not allowed, disconnected, or a
                concurrent change (409)
            APIError: When the API call fails
        """
        try:
            endpoint = route_path(API_BUCKET_BY_ID, bucketId=bucket_id)
            response = self.put(endpoint, data=update_data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            mapped = _bucket_registration_error(e, bucket_id)
            if mapped is not None:
                raise mapped
            raise _generic_api_error(e, "Failed to update bucket registration: ")

        except RouteNotDeployedError:
            raise BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update bucket registration: {e}")

    def validate_bucket(self, bucket_id: str) -> Dict[str, Any]:
        """
        Start a validation run of a registration's current settings (POST /buckets/{bucketId}/validate).

        Args:
            bucket_id: The registration's bucketId

        Returns:
            `message`, `bucketId` and `runId` (the API answers 202; the run's result is read with
            get_bucket)

        Raises:
            BucketRegistrationNotFoundError: No such registration, or the role may not read it (404)
            InvalidBucketRegistrationError: A registration of the deployment configuration (400)
            BucketRegistrationConflictError: A run is already running, disconnected, or a concurrent
                change (409)
            APIError: When the API call fails
        """
        try:
            endpoint = route_path(API_BUCKET_VALIDATE, bucketId=bucket_id)
            response = self.post(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            mapped = _bucket_registration_error(e, bucket_id)
            if mapped is not None:
                raise mapped
            raise _generic_api_error(e, "Failed to start bucket validation: ")

        except RouteNotDeployedError:
            raise BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to start bucket validation: {e}")

    def get_bucket_access_policy(self, bucket_id: str) -> Dict[str, Any]:
        """
        Get what a run-time registration's bucket needs so the deployment's roles reach it
        (GET /buckets/{bucketId}/accessPolicy).

        Args:
            bucket_id: The registration's bucketId

        Returns:
            `bucketPolicy` (the generated statements, ids starting with `Vams`), its size and the 20 KB limit,
            `keyPolicyStatements` (for a customer managed key), `eventBridge`, `cors`, the `*Steps` that apply
            them and `notes`

        Raises:
            BucketRegistrationNotFoundError: No such registration, or the role may not read it (404)
            InvalidBucketRegistrationError: A registration of the deployment configuration (400)
            APIError: When the API call fails (a 403 is PermissionDeniedError: the role may not change it)
        """
        try:
            endpoint = route_path(API_BUCKET_ACCESS_POLICY, bucketId=bucket_id)
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            mapped = _bucket_registration_error(e, bucket_id)
            if mapped is not None:
                raise mapped
            raise _generic_api_error(e, "Failed to get the bucket access policy: ")

        except RouteNotDeployedError:
            raise BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get the bucket access policy: {e}")

    def delete_bucket(self, bucket_id: str) -> Dict[str, Any]:
        """
        Delete a pending or disabled run-time registration (DELETE /buckets/{bucketId}).

        Args:
            bucket_id: The registration's bucketId

        Returns:
            `message`, `bucketId` and `action`: `removed` (never active, the row is gone) or
            `disconnected` (was active; kept, so its databases and assets still resolve)

        Raises:
            BucketRegistrationNotFoundError: No such registration, or the role may not read it (404)
            InvalidBucketRegistrationError: A registration of the deployment configuration (400)
            BucketRegistrationConflictError: Still active, already disconnected, or a concurrent change (409)
            APIError: When the API call fails
        """
        try:
            endpoint = route_path(API_BUCKET_BY_ID, bucketId=bucket_id)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            mapped = _bucket_registration_error(e, bucket_id)
            if mapped is not None:
                raise mapped
            raise _generic_api_error(e, "Failed to delete bucket registration: ")

        except RouteNotDeployedError:
            raise BucketRegistrationUnavailableError(RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete bucket registration: {e}")

    # Tag Management API Methods

    def get_tags(self, params: Dict[str, Any] = None, database_id: str = None,
                 scope: str = None) -> Dict[str, Any]:
        """
        List all tags using the /tags GET endpoint.

        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
            database_id: Optional database to scope results to (returns only tags scoped to this database; global tags are not included -- use scope='global'/'all' for those)
            scope: Optional scope filter ('global' = global tags only; 'all' = every tag)

        Returns:
            API response data with tags list

        Raises:
            APIError: When API call fails
        """
        try:
            query_params = dict(params) if params else {}
            if database_id:
                query_params['databaseId'] = database_id
            if scope:
                query_params['scope'] = scope
            response = self.get(API_TAGS, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list tags: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list tags: {e}")

    def create_tags(self, tags_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create new tags using the /tags POST endpoint.
        
        Args:
            tags_data: Tags creation data with tags array
        
        Returns:
            API response data with creation result
        
        Raises:
            TagAlreadyExistsError: When tag already exists
            TagTypeNotFoundError: When tag type doesn't exist
            InvalidTagDataError: When tag data is invalid
            APIError: When API call fails
        """
        try:
            response = self.post(API_TAGS, data=tags_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, TagAlreadyExistsError(f"Tag already exists: {error_message}"))
                elif 'tagtype' in error_message.lower() and "doesn't exist" in error_message.lower():
                    raise _json_as_api_error(e, TagTypeNotFoundError(f"Tag type not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidTagDataError(f"Invalid tag data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create tags: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create tags: {e}")

    def update_tags(self, tags_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update existing tags using the /tags PUT endpoint.
        
        Args:
            tags_data: Tags update data with tags array
        
        Returns:
            API response data with update result
        
        Raises:
            TagNotFoundError: When tag is not found
            TagTypeNotFoundError: When tag type doesn't exist
            InvalidTagDataError: When tag data is invalid
            APIError: When API call fails
        """
        try:
            response = self.put(API_TAGS, data=tags_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'tagname or tagtype' in error_message.lower() and "don't exist" in error_message.lower():
                    if 'tagtype' in error_message.lower():
                        raise _json_as_api_error(e, TagTypeNotFoundError(f"Tag type not found: {error_message}"))
                    else:
                        raise _json_as_api_error(e, TagNotFoundError(f"Tag not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidTagDataError(f"Invalid tag data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to update tags: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update tags: {e}")

    def delete_tag(self, tag_id: str, database_id: str = None) -> Dict[str, Any]:
        """
        Delete a tag using the /tags/{tagId} DELETE endpoint.

        Args:
            tag_id: Tag ID (tag name)
            database_id: Optional database the tag is scoped to (omit for a global tag)

        Returns:
            API response data with deletion result

        Raises:
            TagNotFoundError: When tag is not found
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_TAG_DELETE, tagId=tag_id)
            query_params = {}
            if database_id:
                query_params['databaseId'] = database_id
            response = self.delete(endpoint, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidTagDataError(f"Invalid tag deletion: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, TagNotFoundError(f"Tag '{tag_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete tag: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete tag: {e}")

    def get_tag_types(self, params: Dict[str, Any] = None, database_id: str = None,
                      scope: str = None) -> Dict[str, Any]:
        """
        List all tag types using the /tag-types GET endpoint.

        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
            database_id: Optional database to scope results to (returns only tag types scoped to this database; global tag types are not included -- use scope='global'/'all' for those)
            scope: Optional scope filter ('global' = global tag types only; 'all' = every tag type)

        Returns:
            API response data with tag types list

        Raises:
            APIError: When API call fails
        """
        try:
            query_params = dict(params) if params else {}
            if database_id:
                query_params['databaseId'] = database_id
            if scope:
                query_params['scope'] = scope
            response = self.get(API_TAG_TYPES, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list tag types: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list tag types: {e}")

    def create_tag_types(self, tag_types_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create new tag types using the /tag-types POST endpoint.
        
        Args:
            tag_types_data: Tag types creation data with tagTypes array
        
        Returns:
            API response data with creation result
        
        Raises:
            TagTypeAlreadyExistsError: When tag type already exists
            InvalidTagTypeDataError: When tag type data is invalid
            APIError: When API call fails
        """
        try:
            response = self.post(API_TAG_TYPES, data=tag_types_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, TagTypeAlreadyExistsError(f"Tag type already exists: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidTagTypeDataError(f"Invalid tag type data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create tag types: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create tag types: {e}")

    def update_tag_types(self, tag_types_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update existing tag types using the /tag-types PUT endpoint.
        
        Args:
            tag_types_data: Tag types update data with tagTypes array
        
        Returns:
            API response data with update result
        
        Raises:
            TagTypeNotFoundError: When tag type is not found
            InvalidTagTypeDataError: When tag type data is invalid
            APIError: When API call fails
        """
        try:
            response = self.put(API_TAG_TYPES, data=tag_types_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidTagTypeDataError(f"Invalid tag type data: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, TagTypeNotFoundError("Tag type not found"))
            else:
                raise _generic_api_error(e, "Failed to update tag types: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update tag types: {e}")

    def delete_tag_type(self, tag_type_id: str, database_id: str = None) -> Dict[str, Any]:
        """
        Delete a tag type using the /tag-types/{tagTypeId} DELETE endpoint.

        Args:
            tag_type_id: Tag type ID (tag type name)
            database_id: Optional database the tag type is scoped to (omit for a global tag type)

        Returns:
            API response data with deletion result

        Raises:
            TagTypeNotFoundError: When tag type is not found
            TagTypeInUseError: When tag type is currently in use by tags
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_TAG_TYPE_DELETE, tagTypeId=tag_type_id)
            query_params = {}
            if database_id:
                query_params['databaseId'] = database_id
            response = self.delete(endpoint, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'currently in use' in error_message.lower() or 'cannot delete' in error_message.lower():
                    raise _json_as_api_error(e, TagTypeInUseError(f"Tag type is in use: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidTagTypeDataError(f"Invalid tag type deletion: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, TagTypeNotFoundError(f"Tag type '{tag_type_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete tag type: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete tag type: {e}")

    # Asset Version API Methods

    def create_asset_version(self, database_id: str, asset_id: str, request_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new asset version using the /database/{databaseId}/assets/{assetId}/createVersion POST endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            request_data: Version creation data matching CreateAssetVersionRequestModel
        
        Returns:
            API response data with version creation result
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetVersionDataError: When version data is invalid
            AssetVersionOperationError: When version creation fails
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_CREATE_ASSET_VERSION, databaseId=database_id, assetId=asset_id)
            response = self.post(endpoint, data=request_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetVersionDataError(f"Invalid version data: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to create asset version: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create asset version: {e}")

    def revert_asset_version(self, database_id: str, asset_id: str, asset_version_id: str, request_data: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        Revert to a previous asset version using the /database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId} POST endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            asset_version_id: Asset version ID to revert to
            request_data: Optional revert data with comment
        
        Returns:
            API response data with revert operation result
        
        Raises:
            AssetNotFoundError: When asset is not found
            AssetVersionNotFoundError: When version is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetVersionDataError: When revert data is invalid
            AssetVersionRevertError: When revert operation fails
            APIError: When API call fails
        """
        try:
            endpoint = route_path(
                API_REVERT_ASSET_VERSION,
                databaseId=database_id, 
                assetId=asset_id, 
                assetVersionId=asset_version_id
            )
            response = self.post(endpoint, data=request_data or {}, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetVersionDataError(f"Invalid revert data: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'version' in error_message.lower():
                    raise _json_as_api_error(e, AssetVersionNotFoundError(f"Asset version '{asset_version_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to revert asset version: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to revert asset version: {e}")

    def get_asset_versions(self, database_id: str, asset_id: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        Get all versions for an asset using the /database/{databaseId}/assets/{assetId}/getVersions GET endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with versions list
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_GET_ASSET_VERSIONS, databaseId=database_id, assetId=asset_id)
            query_params = params or {}
            response = self.get(endpoint, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to get asset versions: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset versions: {e}")

    def get_asset_history(self, database_id: str, asset_id: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        Get lifecycle history records for an asset using the /database/{databaseId}/assets/{assetId}/assetHistory GET endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            params: Optional pagination parameters (pageSize, startingToken)

        Returns:
            API response data with history records list

        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            PermissionDeniedError: When the caller may not read the asset (403)
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_GET_ASSET_HISTORY, databaseId=database_id, assetId=asset_id)
            query_params = params or {}
            response = self.get(endpoint, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))

                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))

            else:
                raise _generic_api_error(e, "Failed to get asset history: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset history: {e}")

    def get_asset_version(self, database_id: str, asset_id: str, asset_version_id: str,
                          show_archived: bool = False) -> Dict[str, Any]:
        """
        Get details for a specific asset version using the /database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId} GET endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            asset_version_id: Asset version ID
            show_archived: Also find an archived asset
        
        Returns:
            API response data with version details
        
        Raises:
            AssetNotFoundError: When asset is not found
            AssetVersionNotFoundError: When version is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            endpoint = route_path(
                API_GET_ASSET_VERSION,
                databaseId=database_id, 
                assetId=asset_id, 
                assetVersionId=asset_version_id
            )
            if show_archived:
                response = self.get(endpoint, include_auth=True, params={'showArchived': 'true'}, raise_http_errors=True)
            else:
                response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'version' in error_message.lower():
                    raise _json_as_api_error(e, AssetVersionNotFoundError(f"Asset version '{asset_version_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to get asset version: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset version: {e}")

    def update_asset_version(self, database_id: str, asset_id: str, asset_version_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an asset version using the PUT /database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId} endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            asset_version_id: Asset version ID to update
            data: Update data (comment, versionAlias)

        Returns:
            API response data with update result

        Raises:
            AssetNotFoundError: When asset is not found
            AssetVersionNotFoundError: When version is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetVersionDataError: When update data is invalid
            AssetVersionOperationError: When update operation fails
            APIError: When API call fails
        """
        try:
            endpoint = route_path(
                API_ASSET_VERSION_BY_ID,
                databaseId=database_id,
                assetId=asset_id,
                assetVersionId=asset_version_id
            )
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetVersionDataError(f"Invalid update data: {error_message}"))

            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))

                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'version' in error_message.lower():
                    raise _json_as_api_error(e, AssetVersionNotFoundError(f"Asset version '{asset_version_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))

            else:
                raise _generic_api_error(e, "Failed to update asset version: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update asset version: {e}")

    def archive_asset_version(self, database_id: str, asset_id: str, asset_version_id: str) -> Dict[str, Any]:
        """
        Archive an asset version using the POST /database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            asset_version_id: Asset version ID to archive

        Returns:
            API response data with archive result

        Raises:
            AssetNotFoundError: When asset is not found
            AssetVersionNotFoundError: When version is not found
            DatabaseNotFoundError: When database doesn't exist
            AssetVersionArchiveError: When archive operation fails
            APIError: When API call fails
        """
        try:
            endpoint = route_path(
                API_ASSET_VERSION_ARCHIVE,
                databaseId=database_id,
                assetId=asset_id,
                assetVersionId=asset_version_id
            )
            response = self.post(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, AssetVersionArchiveError(f"Archive failed: {error_message}"))

            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))

                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'version' in error_message.lower():
                    raise _json_as_api_error(e, AssetVersionNotFoundError(f"Asset version '{asset_version_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))

            else:
                raise _generic_api_error(e, "Failed to archive asset version: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to archive asset version: {e}")

    def unarchive_asset_version(self, database_id: str, asset_id: str, asset_version_id: str) -> Dict[str, Any]:
        """
        Unarchive an asset version using the POST /database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            asset_version_id: Asset version ID to unarchive

        Returns:
            API response data with unarchive result

        Raises:
            AssetNotFoundError: When asset is not found
            AssetVersionNotFoundError: When version is not found
            DatabaseNotFoundError: When database doesn't exist
            AssetVersionArchiveError: When unarchive operation fails
            APIError: When API call fails
        """
        try:
            endpoint = route_path(
                API_ASSET_VERSION_UNARCHIVE,
                databaseId=database_id,
                assetId=asset_id,
                assetVersionId=asset_version_id
            )
            response = self.post(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, AssetVersionArchiveError(f"Unarchive failed: {error_message}"))

            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))

                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'version' in error_message.lower():
                    raise _json_as_api_error(e, AssetVersionNotFoundError(f"Asset version '{asset_version_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))

            else:
                raise _generic_api_error(e, "Failed to unarchive asset version: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to unarchive asset version: {e}")

    # Asset Links API Methods

    def create_asset_link(self, link_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new asset link using the /asset-links POST endpoint.
        
        Args:
            link_data: Asset link creation data matching CreateAssetLinkRequestModel
        
        Returns:
            API response data with asset link creation result
        
        Raises:
            AssetLinkValidationError: When link data is invalid
            AssetLinkAlreadyExistsError: When link already exists
            CycleDetectionError: When creating link would create a cycle
            AssetLinkPermissionError: When user lacks permissions
            AssetNotFoundError: When one or both assets don't exist
            APIError: When API call fails
        """
        try:
            response = self.post(API_ASSET_LINKS, data=link_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, AssetLinkAlreadyExistsError(f"Asset link already exists: {error_message}"))
                elif 'cycle' in error_message.lower():
                    raise _json_as_api_error(e, CycleDetectionError(f"Creating link would create cycle: {error_message}"))
                elif 'not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, AssetLinkValidationError(f"Invalid asset link data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create asset link: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create asset link: {e}")

    def get_single_asset_link(self, asset_link_id: str) -> Dict[str, Any]:
        """
        Get a single asset link using the /asset-links/single/{assetLinkId} GET endpoint.
        
        Args:
            asset_link_id: Asset link ID
        
        Returns:
            API response data with asset link details
        
        Raises:
            AssetLinkNotFoundError: When asset link is not found
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_ASSET_LINKS_SINGLE, assetLinkId=asset_link_id)
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, AssetLinkNotFoundError(f"Asset link '{asset_link_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to get asset link: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset link: {e}")

    def update_asset_link(self, asset_link_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an asset link using the /asset-links/{assetLinkId} PUT endpoint.
        
        Args:
            asset_link_id: Asset link ID
            update_data: Asset link update data matching UpdateAssetLinkRequestModel
        
        Returns:
            API response data with update result
        
        Raises:
            AssetLinkNotFoundError: When asset link is not found
            AssetLinkValidationError: When update data is invalid
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_ASSET_LINKS_UPDATE, assetLinkId=asset_link_id)
            response = self.put(endpoint, data=update_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, AssetLinkValidationError(f"Invalid update data: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, AssetLinkNotFoundError(f"Asset link '{asset_link_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to update asset link: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update asset link: {e}")

    def delete_asset_link(self, asset_link_id: str) -> Dict[str, Any]:
        """
        Delete an asset link using the /asset-links/{relationId} DELETE endpoint.
        
        Args:
            asset_link_id: Asset link ID (called relationId in the API for backwards compatibility)
        
        Returns:
            API response data with deletion result
        
        Raises:
            AssetLinkNotFoundError: When asset link is not found
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_ASSET_LINKS_DELETE, assetLinkId=asset_link_id)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, AssetLinkNotFoundError(f"Asset link '{asset_link_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete asset link: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete asset link: {e}")

    def get_asset_links_for_asset(self, database_id: str, asset_id: str, child_tree_view: bool = False,
                                  show_archived: bool = False) -> Dict[str, Any]:
        """
        Get asset links for a specific asset using the /database/{databaseId}/assets/{assetId}/asset-links GET endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            child_tree_view: Whether to return children as a tree structure
            show_archived: Also find an archived asset
        
        Returns:
            API response data with asset links (related, parents, children)
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_ASSET_LINKS_FOR_ASSET, databaseId=database_id, assetId=asset_id)
            params = {}
            if child_tree_view:
                params['childTreeView'] = 'true'
            if show_archived:
                params['showArchived'] = 'true'
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, AssetLinkValidationError(f"Invalid parameters: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to get asset links for asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset links for asset: {e}")

    # Unified Metadata API Methods (v2.2+)

    def get_asset_metadata_v2(self, database_id: str, asset_id: str, page_size: int = 100, starting_token: str = None, asset_version_id: str = None,
                              show_archived: bool = False) -> Dict[str, Any]:
        """
        Get metadata for an asset using the new unified API.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            page_size: Page size for pagination (default: 100, maximum 1000)
            starting_token: Token for pagination
            asset_version_id: Optional asset version ID to retrieve metadata snapshot
            show_archived: Also find an archived asset

        Returns:
            API response with metadata list and optional NextToken

        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            from ..constants import API_ASSET_METADATA
            endpoint = route_path(API_ASSET_METADATA, databaseId=database_id, assetId=asset_id)
            params = {'pageSize': page_size}
            if starting_token:
                params['startingToken'] = starting_token
            if asset_version_id:
                params['assetVersionId'] = asset_version_id
            if show_archived:
                params['showArchived'] = 'true'
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to get asset metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset metadata: {e}")

    def update_asset_metadata_v2(self, database_id: str, asset_id: str, metadata_items: list, update_type: str = 'update') -> Dict[str, Any]:
        """
        Create or update metadata for an asset using the new unified API (bulk operation).
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            metadata_items: List of metadata items [{"metadataKey": "k", "metadataValue": "v", "metadataValueType": "string"}]
            update_type: 'update' (default, upsert) or 'replace_all' (replace all metadata)
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetDataError: When metadata data is invalid
            APIError: When API call fails
        """
        try:
            from ..constants import API_ASSET_METADATA
            endpoint = route_path(API_ASSET_METADATA, databaseId=database_id, assetId=asset_id)
            data = {
                'metadata': metadata_items,
                'updateType': update_type
            }
            
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid metadata data: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to update asset metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update asset metadata: {e}")

    def delete_asset_metadata_v2(self, database_id: str, asset_id: str, metadata_keys: list) -> Dict[str, Any]:
        """
        Delete metadata for an asset using the new unified API (bulk operation).
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            metadata_keys: List of metadata keys to delete
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            from ..constants import API_ASSET_METADATA
            endpoint = route_path(API_ASSET_METADATA, databaseId=database_id, assetId=asset_id)
            data = {'metadataKeys': metadata_keys}
            
            response = self.delete(endpoint, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to delete asset metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete asset metadata: {e}")

    def get_file_metadata_v2(self, database_id: str, asset_id: str, file_path: str, metadata_type: str = 'metadata',
                            page_size: int = 100, starting_token: str = None, asset_version_id: str = None,
                            show_archived: bool = False) -> Dict[str, Any]:
        """
        Get metadata or attributes for a file using the new unified API.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            file_path: Relative file path
            metadata_type: 'metadata' or 'attribute'
            page_size: Page size for pagination (default: 100, maximum 1000)
            starting_token: Token for pagination
            asset_version_id: Optional asset version ID to retrieve metadata snapshot
            show_archived: Also find an archived asset

        Returns:
            API response with metadata list and optional NextToken

        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails or file not found
        """
        try:
            from ..constants import API_FILE_METADATA
            endpoint = route_path(API_FILE_METADATA, databaseId=database_id, assetId=asset_id)
            params = {
                'filePath': file_path,
                'type': metadata_type,
                'pageSize': page_size
            }
            if starting_token:
                params['startingToken'] = starting_token
            if asset_version_id:
                params['assetVersionId'] = asset_version_id
            if show_archived:
                params['showArchived'] = 'true'
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to get file metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get file metadata: {e}")

    def update_file_metadata_v2(self, database_id: str, asset_id: str, file_path: str, metadata_type: str, 
                               metadata_items: list, update_type: str = 'update') -> Dict[str, Any]:
        """
        Create or update metadata/attributes for a file using the new unified API (bulk operation).
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            file_path: Relative file path
            metadata_type: 'metadata' or 'attribute'
            metadata_items: List of metadata items [{"metadataKey": "k", "metadataValue": "v", "metadataValueType": "string"}]
            update_type: 'update' (default, upsert) or 'replace_all' (replace all metadata)
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetDataError: When metadata data is invalid
            APIError: When API call fails or file not found
        """
        try:
            from ..constants import API_FILE_METADATA
            endpoint = route_path(API_FILE_METADATA, databaseId=database_id, assetId=asset_id)
            data = {
                'filePath': file_path,
                'type': metadata_type,
                'metadata': metadata_items,
                'updateType': update_type
            }
            
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid metadata data: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to update file metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update file metadata: {e}")

    def delete_file_metadata_v2(self, database_id: str, asset_id: str, file_path: str, metadata_type: str, metadata_keys: list) -> Dict[str, Any]:
        """
        Delete metadata/attributes for a file using the new unified API (bulk operation).
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
            file_path: Relative file path
            metadata_type: 'metadata' or 'attribute'
            metadata_keys: List of metadata keys to delete
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails or file not found
        """
        try:
            from ..constants import API_FILE_METADATA
            endpoint = route_path(API_FILE_METADATA, databaseId=database_id, assetId=asset_id)
            data = {
                'filePath': file_path,
                'type': metadata_type,
                'metadataKeys': metadata_keys
            }
            
            response = self.delete(endpoint, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to delete file metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete file metadata: {e}")

    def get_asset_link_metadata_v2(self, asset_link_id: str, page_size: int = 100, starting_token: str = None,
                                   show_archived: bool = False) -> Dict[str, Any]:
        """
        Get metadata for an asset link using the new unified API.
        
        Args:
            asset_link_id: Asset link ID
            page_size: Page size for pagination (default: 100, maximum 1000)
            starting_token: Token for pagination
            show_archived: Also find a linked asset that is archived
        
        Returns:
            API response with metadata list and optional NextToken
        
        Raises:
            AssetLinkNotFoundError: When asset link is not found
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            from ..constants import API_ASSET_LINK_METADATA
            endpoint = route_path(API_ASSET_LINK_METADATA, assetLinkId=asset_link_id)
            params = {'pageSize': page_size}
            if starting_token:
                params['startingToken'] = starting_token
            if show_archived:
                params['showArchived'] = 'true'
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, AssetLinkNotFoundError(f"Asset link '{asset_link_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to get asset link metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get asset link metadata: {e}")

    def update_asset_link_metadata_v2(self, asset_link_id: str, metadata_items: list, update_type: str = 'update') -> Dict[str, Any]:
        """
        Create or update metadata for an asset link using the new unified API (bulk operation).
        
        Args:
            asset_link_id: Asset link ID
            metadata_items: List of metadata items [{"metadataKey": "k", "metadataValue": "v", "metadataValueType": "string"}]
            update_type: 'update' (default, upsert) or 'replace_all' (replace all metadata)
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            AssetLinkNotFoundError: When asset link is not found
            AssetLinkValidationError: When metadata data is invalid
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            from ..constants import API_ASSET_LINK_METADATA
            endpoint = route_path(API_ASSET_LINK_METADATA, assetLinkId=asset_link_id)
            data = {
                'metadata': metadata_items,
                'updateType': update_type
            }
            
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, AssetLinkValidationError(f"Invalid metadata data: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, AssetLinkNotFoundError(f"Asset link '{asset_link_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to update asset link metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update asset link metadata: {e}")

    def delete_asset_link_metadata_v2(self, asset_link_id: str, metadata_keys: list) -> Dict[str, Any]:
        """
        Delete metadata for an asset link using the new unified API (bulk operation).
        
        Args:
            asset_link_id: Asset link ID
            metadata_keys: List of metadata keys to delete
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            AssetLinkNotFoundError: When asset link is not found
            AssetLinkPermissionError: When user lacks permissions
            APIError: When API call fails
        """
        try:
            from ..constants import API_ASSET_LINK_METADATA
            endpoint = route_path(API_ASSET_LINK_METADATA, assetLinkId=asset_link_id)
            data = {'metadataKeys': metadata_keys}
            
            response = self.delete(endpoint, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, AssetLinkNotFoundError(f"Asset link '{asset_link_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete asset link metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete asset link metadata: {e}")

    def get_database_metadata_v2(self, database_id: str, page_size: int = 100, starting_token: str = None) -> Dict[str, Any]:
        """
        Get metadata for a database using the new unified API.
        
        Args:
            database_id: Database ID
            page_size: Page size for pagination (default: 100, maximum 1000)
            starting_token: Token for pagination
        
        Returns:
            API response with metadata list and optional NextToken
        
        Raises:
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            from ..constants import API_DATABASE_METADATA
            endpoint = route_path(API_DATABASE_METADATA, databaseId=database_id)
            params = {'pageSize': page_size}
            if starting_token:
                params['startingToken'] = starting_token
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to get database metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get database metadata: {e}")

    def update_database_metadata_v2(self, database_id: str, metadata_items: list, update_type: str = 'update') -> Dict[str, Any]:
        """
        Create or update metadata for a database using the new unified API (bulk operation).
        
        Args:
            database_id: Database ID
            metadata_items: List of metadata items [{"metadataKey": "k", "metadataValue": "v", "metadataValueType": "string"}]
            update_type: 'update' (default, upsert) or 'replace_all' (replace all metadata)
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            DatabaseNotFoundError: When database doesn't exist
            InvalidDatabaseDataError: When metadata data is invalid
            APIError: When API call fails
        """
        try:
            from ..constants import API_DATABASE_METADATA
            endpoint = route_path(API_DATABASE_METADATA, databaseId=database_id)
            data = {
                'metadata': metadata_items,
                'updateType': update_type
            }
            
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidDatabaseDataError(f"Invalid metadata data: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to update database metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update database metadata: {e}")

    def delete_database_metadata_v2(self, database_id: str, metadata_keys: list) -> Dict[str, Any]:
        """
        Delete metadata for a database using the new unified API (bulk operation).
        
        Args:
            database_id: Database ID
            metadata_keys: List of metadata keys to delete
        
        Returns:
            BulkOperationResponseModel with operation results
        
        Raises:
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails
        """
        try:
            from ..constants import API_DATABASE_METADATA
            endpoint = route_path(API_DATABASE_METADATA, databaseId=database_id)
            data = {'metadataKeys': metadata_keys}
            
            response = self.delete(endpoint, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete database metadata: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete database metadata: {e}")

    # Metadata Schema API Methods

    def get_metadata_schema(self, database_id: str, max_items: int = 1000, page_size: int = 100, starting_token: str = None) -> Dict[str, Any]:
        """
        Get the metadata schemas of one database from the /metadataschema GET endpoint.

        DEPRECATED: Use list_metadata_schemas() instead for the new V2 API.
        This method is kept for backward compatibility.

        Args:
            database_id: Database ID
            max_items: Maximum number of items to return (default: 1000)
            page_size: Number of items per page (default: 100)
            starting_token: Token for pagination (optional)

        Returns:
            API response data with metadata schema list

        Raises:
            DatabaseNotFoundError: When database doesn't exist
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        try:
            # The database is a query filter on the collection route, not a path segment: the API
            # serves /metadataschema and /database/{databaseId}/metadataSchema/{metadataSchemaId},
            # so a path-scoped request is rejected by API Gateway before reaching a handler.
            endpoint = API_METADATA_SCHEMA_LIST
            params = {
                'databaseId': database_id,
                'maxItems': max_items,
                'pageSize': page_size
            }
            if starting_token:
                params['startingToken'] = starting_token

            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found: {error_message}"))
                
            else:
                raise _generic_api_error(e, "Failed to get metadata schema: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get metadata schema: {e}")

    def list_metadata_schemas(
        self,
        database_id: Optional[str] = None,
        metadata_entity_type: Optional[str] = None,
        max_items: int = 1000,
        page_size: int = 100,
        starting_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        List metadata schemas with optional filters using the /metadataschema GET endpoint.
        
        Args:
            database_id: Optional database ID to filter schemas
            metadata_entity_type: Optional entity type filter (databaseMetadata, assetMetadata, fileMetadata, fileAttribute, assetLinkMetadata)
            max_items: Maximum number of items to return (default: 1000)
            page_size: Number of items per page (default: 100)
            starting_token: Token for pagination (optional)
        
        Returns:
            API response data with metadata schemas list
        
        Raises:
            DatabaseNotFoundError: When database doesn't exist (if database_id provided)
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        try:
            endpoint = API_METADATA_SCHEMA_LIST
            params = {
                'maxItems': max_items,
                'pageSize': page_size
            }
            
            if database_id:
                params['databaseId'] = database_id
            if metadata_entity_type:
                params['metadataEntityType'] = metadata_entity_type
            if starting_token:
                params['startingToken'] = starting_token
                
            response = self.get(endpoint, include_auth=True, params=params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid parameters: {error_message}")
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if database_id and 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found: {error_message}"))
                else:
                    raise APIError(f"Metadata schemas not found: {error_message}")
                
            else:
                raise _generic_api_error(e, "Failed to list metadata schemas: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list metadata schemas: {e}")

    def get_metadata_schema_by_id(self, database_id: str, metadata_schema_id: str) -> Dict[str, Any]:
        """
        Get a specific metadata schema by ID using the /database/{databaseId}/metadataSchema/{metadataSchemaId} GET endpoint.
        
        Args:
            database_id: Database ID
            metadata_schema_id: Metadata schema ID
        
        Returns:
            API response data with metadata schema details
        
        Raises:
            DatabaseNotFoundError: When database doesn't exist
            APIError: When metadata schema is not found or API call fails
            AuthenticationError: When authentication fails
        """
        try:
            endpoint = route_path(
                API_METADATA_SCHEMA_BY_ID,
                databaseId=database_id,
                metadataSchemaId=metadata_schema_id
            )
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found: {error_message}"))
                else:
                    raise APIError(f"Metadata schema '{metadata_schema_id}' not found: {error_message}")
                
            else:
                raise _generic_api_error(e, "Failed to get metadata schema by ID: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get metadata schema by ID: {e}")

    def create_metadata_schema(self, schema_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a metadata schema using the /metadataschema POST endpoint.

        Args:
            schema_data: Schema definition:
                - databaseId: Database ID, or 'GLOBAL' (required)
                - metadataSchemaEntityType: databaseMetadata | assetMetadata | fileMetadata |
                  fileAttribute | assetLinkMetadata (required)
                - schemaName: Schema name (required)
                - fields: {'fields': [field definitions]} (required)
                - fileKeyTypeRestriction: Comma-delimited extensions (fileMetadata/fileAttribute only)
                - enabled: Whether the schema is enabled (defaults to true server-side)

        Returns:
            API response data with the operation result and the new metadataSchemaId

        Raises:
            DatabaseNotFoundError: When the database does not exist
            InvalidMetadataSchemaDataError: When the schema definition is rejected
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidMetadataSchemaDataError

        try:
            # The collection route carries GET, POST and PUT; the id-scoped route is GET/DELETE only.
            response = self.post(API_METADATA_SCHEMA_LIST, data=schema_data, include_auth=True,
                                 raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'database' in error_message.lower() and 'not exist' in error_message.lower():
                    raise DatabaseNotFoundError(f"Database not found: {error_message}")
                raise InvalidMetadataSchemaDataError(
                    f"Metadata schema creation failed: {error_message}")

            else:
                raise _generic_api_error(e, "Failed to create metadata schema: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create metadata schema: {e}")

    def update_metadata_schema(self, metadata_schema_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update a metadata schema using the /metadataschema PUT endpoint.

        The schema is identified by a metadataSchemaId in the request body, not in the path.

        Args:
            metadata_schema_id: ID of the metadata schema to update
            update_data: Fields to change; at least one of:
                - schemaName
                - fields: {'fields': [field definitions]}
                - fileKeyTypeRestriction
                - enabled

        Returns:
            API response data with the operation result

        Raises:
            MetadataSchemaNotFoundError: When the metadata schema is not found
            InvalidMetadataSchemaDataError: When the update is rejected
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidMetadataSchemaDataError, MetadataSchemaNotFoundError

        body = dict(update_data)
        body['metadataSchemaId'] = metadata_schema_id

        try:
            response = self.put(API_METADATA_SCHEMA_LIST, data=body, include_auth=True,
                                raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise MetadataSchemaNotFoundError(
                    f"Metadata schema '{metadata_schema_id}' not found")

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'not found' in error_message.lower():
                    raise MetadataSchemaNotFoundError(
                        f"Metadata schema '{metadata_schema_id}' not found: {error_message}")
                raise InvalidMetadataSchemaDataError(
                    f"Metadata schema update failed: {error_message}")

            else:
                raise _generic_api_error(e, "Failed to update metadata schema: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update metadata schema: {e}")

    def delete_metadata_schema(self, database_id: str, metadata_schema_id: str) -> Dict[str, Any]:
        """
        Delete a metadata schema using the
        /database/{databaseId}/metadataSchema/{metadataSchemaId} DELETE endpoint.

        Args:
            database_id: Database ID owning the schema (or 'GLOBAL')
            metadata_schema_id: ID of the metadata schema to delete

        Returns:
            API response data with the operation result

        Raises:
            MetadataSchemaNotFoundError: When the metadata schema is not found
            MetadataSchemaDeletionError: When deletion is rejected
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import MetadataSchemaDeletionError, MetadataSchemaNotFoundError

        endpoint = route_path(
            API_METADATA_SCHEMA_BY_ID,
            databaseId=database_id,
            metadataSchemaId=metadata_schema_id
        )
        # The endpoint requires a body carrying the confirmation interlock; it rejects the request
        # when the flag is absent or false.
        body = {'confirmDelete': True}

        try:
            response = self.delete(endpoint, include_auth=True, json=body,
                                   raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise MetadataSchemaNotFoundError(
                    f"Metadata schema '{metadata_schema_id}' not found")

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'not found' in error_message.lower():
                    raise MetadataSchemaNotFoundError(
                        f"Metadata schema '{metadata_schema_id}' not found: {error_message}")
                raise MetadataSchemaDeletionError(
                    f"Metadata schema deletion failed: {error_message}")

            else:
                raise _generic_api_error(e, "Failed to delete metadata schema: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete metadata schema: {e}")

    # Asset Download API Methods

    def download_asset_file(self, database_id: str, asset_id: str, file_key: Optional[str] = None, version_id: Optional[str] = None,
                            asset_version_id: Optional[str] = None, asset_version_alias: Optional[str] = None) -> Dict[str, Any]:
        """
        Generate presigned URL for downloading asset files using the /database/{databaseId}/assets/{assetId}/download POST endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            file_key: Optional specific file key to download
            version_id: Optional version ID for specific version
            asset_version_id: Optional asset version ID to download files from a specific asset version
            asset_version_alias: Optional asset version alias to download files from a specific asset version by alias

        Returns:
            API response data with download URL and metadata

        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails or asset not distributable
        """
        try:
            endpoint = route_path(API_DOWNLOAD_ASSET, databaseId=database_id, assetId=asset_id)
            data = {
                "downloadType": "assetFile"
            }
            if file_key:
                data["key"] = file_key
            if version_id:
                data["versionId"] = version_id
            if asset_version_id:
                data["assetVersionId"] = asset_version_id
            if asset_version_alias:
                data["assetVersionIdAlias"] = asset_version_alias
                
            response = self.post(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid download request: {error_message}")
                
                    
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'file' in error_message.lower():
                    raise APIError(f"File not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            elif e.response.status_code == 410:
                # File version archived/deleted
                raise APIError("File version has been archived and cannot be downloaded")
            else:
                raise _generic_api_error(e, "Failed to download asset file: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to download asset file: {e}")

    def download_asset_files_bulk(self, database_id: str, asset_id: str, file_keys: List[Any],
                                  asset_version_id: Optional[str] = None,
                                  asset_version_alias: Optional[str] = None) -> Dict[str, Any]:
        """
        Generate presigned URLs for multiple asset files in one request using the
        /database/{databaseId}/assets/{assetId}/download POST endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            file_keys: File keys to generate URLs for (max MAX_DOWNLOAD_KEYS_PER_REQUEST).
                Each entry is either a relative-path string (latest version) or a
                {'key': str, 'versionId': str} dict to pin that file to a specific
                S3 version. Per-file versionIds are mutually exclusive with
                asset_version_id/asset_version_alias.
            asset_version_id: Optional asset version ID to pin all files to
            asset_version_alias: Optional asset version alias to pin all files to

        Returns:
            API response data with per-file entries under 'files'
            ({key, downloadUrl, versionId, success, error}).

        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails or asset not distributable
        """
        try:
            endpoint = route_path(API_DOWNLOAD_ASSET, databaseId=database_id, assetId=asset_id)
            data = {
                "downloadType": "assetFile",
                "keys": file_keys
            }
            if asset_version_id:
                data["assetVersionId"] = asset_version_id
            if asset_version_alias:
                data["assetVersionIdAlias"] = asset_version_alias

            response = self.post(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid download request: {error_message}")
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
            else:
                raise _generic_api_error(e, "Failed to generate bulk download URLs: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to generate bulk download URLs: {e}")

    def download_asset_preview(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """
        Generate presigned URL for downloading asset preview using the /database/{databaseId}/assets/{assetId}/download POST endpoint.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID
        
        Returns:
            API response data with download URL and metadata
        
        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            APIError: When API call fails, asset not distributable, or preview not found
        """
        try:
            endpoint = route_path(API_DOWNLOAD_ASSET, databaseId=database_id, assetId=asset_id)
            data = {
                "downloadType": "assetPreview"
            }
                
            response = self.post(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid download request: {error_message}")
                
                    
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                elif 'preview' in error_message.lower():
                    raise APIError(f"Asset preview not found: {error_message}")
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to download asset preview: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to download asset preview: {e}")

    # Asset Export API Methods

    def _resolve_staged_export_payload(self, response: requests.Response) -> Dict[str, Any]:
        """Return the export payload, fetching it from its presigned URL when it was staged.

        An export payload above the backend's inline size limit is not in the response body. The
        backend writes it to the VAMS auxiliary Amazon S3 bucket and answers `303 See Other` with a
        presigned URL in `Location`, plus a JSON envelope carrying the same URL as
        `presignedExportPayloadUrl` for clients that do not follow redirects.

        Two paths therefore arrive here, and both must yield the payload:

        1.  **The redirect was followed** (the default: `requests.Session.request` sets
            `allow_redirects=True`, and `Session.rebuild_auth` drops the `Authorization` header on
            the host change, which Amazon S3 requires since the presigned URL carries its own
            authorization in the query string). `response` is already the staged object and its body
            is the payload — returned unchanged.
        2.  **The redirect was not followed**, so `response` is the envelope. Left unhandled this is
            the damaging case: the envelope parses cleanly as JSON, so the caller receives a dict
            with a 200-shaped success and simply no `assets` key. This method detects the envelope
            and fetches the URL itself.

        Handling case 2 explicitly is what makes the behavior a property of this client rather than
        of a library default it never states.
        """
        payload = response.json()

        # The envelope is identified by its own field, not by status code: by the time a followed
        # redirect returns, the status is 200 and the 303 is only visible in response.history.
        if not isinstance(payload, dict):
            return payload
        staged_url = payload.get('presignedExportPayloadUrl')
        if not staged_url:
            # A 303 whose body was not the expected envelope: fall back to the Location header
            # rather than returning a body that is definitely not the payload.
            if response.status_code == 303:
                staged_url = response.headers.get('Location')
            if not staged_url:
                return payload

        from .logging import get_logger
        logger = get_logger()
        # Never log the URL itself — a presigned URL is a bearer credential in its query string.
        logger.debug("Export payload was staged; retrieving it from its presigned URL")

        try:
            # A separate request with no VAMS auth: the presigned URL authorizes itself, and Amazon
            # S3 rejects a request presenting two authorization mechanisms. `self.session` carries no
            # default Authorization header (headers are built per request in _make_request), so this
            # sends none.
            staged_response = self.session.get(staged_url, timeout=self.request_timeout)
            staged_response.raise_for_status()
            return staged_response.json()
        except requests.exceptions.RequestException as e:
            # Named by status and host only: the exception text repeats the presigned URL.
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            host = urlparse(staged_url).netloc
            detail = f"HTTP {status} from {host}" if status else f"{type(e).__name__} reaching {host}"
            raise APIError(
                "Asset export failed: the export payload was staged for download but could not be "
                f"retrieved from its presigned URL ({detail}). The URL expires after "
                f"{payload.get('presignedExportPayloadExpiresIn', 'the configured')} seconds; retry "
                "the export if it has elapsed."
            ) from None
        except ValueError as e:
            raise APIError(
                "Asset export failed: the staged export payload was retrieved but is not valid "
                f"JSON ({e})."
            )

    def export_asset(self, database_id: str, asset_id: str, export_params: Dict[str, Any]) -> Dict[str, Any]:
        """
        Export comprehensive asset data with filtering options.
        
        Args:
            database_id: Database ID
            asset_id: Asset ID (root asset for tree export)
            export_params: Export parameters matching AssetExportRequestModel:
                - generatePresignedUrls: Generate presigned URLs for files
                - includeFolderFiles: Include folder files
                - includeOnlyPrimaryTypeFiles: Only files with primaryType
                - includeFileMetadata: Include file metadata
                - includeAssetLinkMetadata: Include asset link metadata
                - includeAssetMetadata: Include asset metadata
                - fetchAssetRelationships: Fetch asset relationships
                - fetchEntireChildrenSubtrees: Fetch entire children subtrees
                - includeArchivedFiles: Include archived files
                - fileExtensions: Filter by file extensions
                - maxAssets: Max assets per page (1-1000)
                - maxFiles: Max files per page across the page's assets (1-10000)
                - startingToken: Pagination token

        Returns:
            API response with assets, relationships, and pagination info. An asset holding more
            files than maxFiles is returned over successive pages: its entry reports
            files_truncated and NextToken resumes that asset's remaining files, so a caller
            accumulating pages merges an asset's files rather than appending a second entry.

        Raises:
            AssetNotFoundError: When asset is not found
            DatabaseNotFoundError: When database doesn't exist
            InvalidAssetDataError: When export parameters are invalid
            APIError: When API call fails
        """
        try:
            endpoint = route_path(API_ASSET_EXPORT, databaseId=database_id, assetId=asset_id)
            # Backend expects POST with JSON body.
            response = self.post(endpoint, data=export_params, include_auth=True, raise_http_errors=True)
            return self._resolve_staged_export_payload(response)
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidAssetDataError(f"Invalid export parameters: {error_message}"))
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                
                if 'database' in error_message.lower():
                    raise _json_as_api_error(e, DatabaseNotFoundError(f"Database '{database_id}' not found"))
                else:
                    raise _json_as_api_error(e, AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'"))
                    
            else:
                raise _generic_api_error(e, "Failed to export asset: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to export asset: {e}")

    # ------------------------------------------------------------------
    # Download as Zip (prepared downloads) API Methods
    # ------------------------------------------------------------------
    # A job archives a selection of one asset's files on the server and keeps the archive for 7
    # days. Every job belongs to the user who created it; the API reports a
    # job of another user, or of another asset than the path names, as "Zip download not found".
    # The DELETE route CANCELS a job that is still queued or running and DELETES a finished one, so
    # cancel_zip_download and delete_zip_download read the job first and refuse the wrong state
    # rather than letting one verb perform the other.

    def _zip_downloads_precheck(self) -> None:
        """Refuse before any request when the profile's feature switches say zip downloads are off.

        Only a profile whose switches were actually read decides here: every deployment publishes
        at least its web and auth switches, so an empty or missing record means the switches were
        never read, and the API's 404 body decides instead.
        """
        profile_manager = self.profile_manager
        if profile_manager is None:
            return
        try:
            info = profile_manager.get_feature_switches_info()
        except Exception:
            return
        if not isinstance(info, dict) or not info.get('has_feature_switches'):
            return
        enabled = info.get('enabled')
        if not isinstance(enabled, (list, tuple, set)) or not enabled:
            return
        if FEATURE_ZIPDOWNLOADS not in enabled:
            raise ZipDownloadDisabledError(ZIP_DOWNLOADS_DISABLED_MESSAGE)

    @staticmethod
    def _zip_http_error(e: "requests.exceptions.HTTPError", action: str,
                        database_id: Optional[str] = None, asset_id: Optional[str] = None,
                        url_request: bool = False) -> Exception:
        """Map a zip download route's HTTP error onto the CLI's exception for it."""
        status = e.response.status_code
        message = _api_error_message(e.response, str(e))
        if status == 404:
            if message == ZIP_DOWNLOADS_DISABLED_API_MESSAGE:
                return ZipDownloadDisabledError(ZIP_DOWNLOADS_DISABLED_MESSAGE)
            if message == ZIP_DOWNLOAD_NOT_FOUND_API_MESSAGE:
                return ZipDownloadNotFoundError(message)
            if asset_id and 'asset' in message.lower():
                return AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
            return ZipDownloadNotFoundError(message)
        if status == 429:
            return ZipDownloadLimitError(message)
        if status == 409:
            return ZipDownloadNotReadyError(message)
        if status == 410:
            if url_request:
                return ZipDownloadExpiredError(message)
            return InvalidZipDownloadRequestError(f"Zip download request refused: {message}")
        if status == 400:
            return InvalidZipDownloadRequestError(f"Zip download request refused: {message}")
        return APIError(f"Failed to {action}: {message}")

    def _zip_request(self, method: str, endpoint: str, action: str,
                     database_id: Optional[str] = None, asset_id: Optional[str] = None,
                     url_request: bool = False, **kwargs) -> Dict[str, Any]:
        """Issue one zip download call after the feature precheck and map its errors."""
        self._zip_downloads_precheck()
        try:
            response = self._make_request(method, endpoint, include_auth=True,
                                          raise_http_errors=True, **kwargs)
            return response.json()

        except requests.exceptions.HTTPError as e:
            raise self._zip_http_error(e, action, database_id, asset_id, url_request)

        except GlobalInfrastructureError:
            raise

        except ZipDownloadError:
            raise

        except Exception as e:
            raise APIError(f"Failed to {action}: {e}")

    def create_zip_download(self, database_id: str, asset_id: str,
                            request_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a zip download job using the POST /database/{databaseId}/assets/{assetId}/download/zip
        endpoint.

        Args:
            database_id: Database ID
            asset_id: Asset ID
            request_data: CreateZipDownloadRequestModel body: `selection` (1..1000 entries of
                {type: file|folder|asset, relativePath, versionId?}), optional `assetVersionId` or
                `assetVersionIdAlias` (mutually exclusive with each other and with per-file
                versionIds), `archiveFormat`, `compression`, `archiveFileName`.

        Returns:
            The job item (requestId, status, archiveFileName, progress, ...).

        Raises:
            ZipDownloadDisabledError: When the deployment does not offer zip downloads
            InvalidZipDownloadRequestError: When the selection, pin or limits are refused (the whole
                job is refused when any selected file is archived, deleted, in an archive storage
                tier or of a blocked type)
            ZipDownloadLimitError: When the caller already has the maximum number of active jobs
            AssetNotFoundError: When the asset cannot be resolved
            APIError: When the API call fails, including a launch failure (500) or a transient
                launch condition to try again (503)
        """
        endpoint = route_path(API_ZIP_DOWNLOADS_ASSET, databaseId=database_id, assetId=asset_id)
        return self._zip_request('POST', endpoint, "create the zip download",
                                 database_id, asset_id, json=request_data)

    def list_zip_downloads(self, database_id: Optional[str] = None, asset_id: Optional[str] = None,
                           max_items: Optional[int] = None, page_size: Optional[int] = None,
                           starting_token: Optional[str] = None,
                           all_users: bool = False) -> Dict[str, Any]:
        """
        List zip download jobs, newest first: the caller's for one asset
        (GET /database/{databaseId}/assets/{assetId}/download/zip) when both IDs are given, else
        the caller's across every asset (GET /download/zip). With ``all_users`` (both IDs
        required), every user's jobs for the asset
        (GET /database/{databaseId}/assets/{assetId}/download/zip-all-users), each with
        ``requestedBy`` and ``isOwn``. Every list row carries the API's ``canDownload`` /
        ``canRemove`` decisions for the caller.

        Args:
            database_id: Database ID (together with asset_id, or neither)
            asset_id: Asset ID (together with database_id, or neither)
            max_items: Maximum jobs to return (1-1000, optional)
            page_size: Jobs per page (1-1000, optional)
            starting_token: Pagination token from a previous page's NextToken (optional)
            all_users: List every user's jobs for the asset (needs both IDs)

        Returns:
            {"Items": [job, ...], "NextToken"?: "..."}. Expired jobs, and jobs on assets the caller
            can no longer read, are left out.

        Raises:
            ZipDownloadDisabledError: When the deployment does not offer zip downloads
            InvalidZipDownloadRequestError: When the paging parameters are refused
            AssetNotFoundError: When the asset cannot be resolved (or, for all users, read)
            APIError: When the API call fails
        """
        if bool(database_id) != bool(asset_id):
            raise InvalidZipDownloadRequestError(
                "Give both the database ID and the asset ID to list one asset's zip downloads, "
                "or neither to list them across assets")
        if all_users and not database_id:
            raise InvalidZipDownloadRequestError(
                "Listing every user's zip downloads needs the database ID and the asset ID")
        params: Dict[str, Any] = {}
        if max_items is not None:
            params['maxItems'] = max_items
        if page_size is not None:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token
        if database_id and all_users:
            endpoint = route_path(API_ZIP_DOWNLOADS_ASSET_ALL_USERS,
                                 databaseId=database_id, assetId=asset_id)
        elif database_id:
            endpoint = route_path(API_ZIP_DOWNLOADS_ASSET, databaseId=database_id, assetId=asset_id)
        else:
            endpoint = API_ZIP_DOWNLOADS_GLOBAL
        return self._zip_request('GET', endpoint, "list zip downloads",
                                 database_id, asset_id, params=params)

    def get_zip_download(self, database_id: str, asset_id: str, request_id: str) -> Dict[str, Any]:
        """
        Get one zip download job using the
        GET /database/{databaseId}/assets/{assetId}/download/zip/{requestId} endpoint.

        Returns:
            The job item. Reading a job also finalizes one whose run already ended.

        Raises:
            ZipDownloadDisabledError: When the deployment does not offer zip downloads
            ZipDownloadNotFoundError: When the job does not exist, has expired, or is not the caller's
            APIError: When the API call fails
        """
        endpoint = route_path(
            API_ZIP_DOWNLOADS_ASSET_REQUEST,
            databaseId=database_id, assetId=asset_id, requestId=request_id)
        return self._zip_request('GET', endpoint, "get the zip download", database_id, asset_id)

    def get_zip_download_url(self, database_id: str, asset_id: str,
                             request_id: str) -> Dict[str, Any]:
        """
        Issue a short-lived presigned URL for a finished archive using the
        POST /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url endpoint.

        The URL is a bearer credential: anyone holding it can download the archive until it expires.
        Never print or log it; the CLI streams it to a file instead.

        Returns:
            {"url", "expiresIn", "archiveFileName", "archiveSizeBytes"}

        Raises:
            ZipDownloadDisabledError: When the deployment does not offer zip downloads
            ZipDownloadNotFoundError: When the job does not exist, has expired, or is not the caller's
            ZipDownloadNotReadyError: When the job has not succeeded (409)
            ZipDownloadExpiredError: When the archive is no longer stored (410)
            InvalidZipDownloadRequestError: When the asset is no longer distributable, or a file
                in the archive is no longer downloadable
            APIError: When the API call fails, including a 503 when the archive's files could not
                all be checked in time (the server's message says to try again)
        """
        endpoint = route_path(
            API_ZIP_DOWNLOADS_ASSET_REQUEST_URL,
            databaseId=database_id, assetId=asset_id, requestId=request_id)
        return self._zip_request('POST', endpoint, "issue the zip download URL",
                                 database_id, asset_id, url_request=True, json={})

    def _delete_zip_download_request(self, database_id: str, asset_id: str,
                                     request_id: str, action: str,
                                     cancel_intent: bool = False) -> Dict[str, Any]:
        endpoint = route_path(
            API_ZIP_DOWNLOADS_ASSET_REQUEST,
            databaseId=database_id, assetId=asset_id, requestId=request_id)
        kwargs: Dict[str, Any] = {}
        if cancel_intent:
            kwargs['params'] = {ZIP_DOWNLOAD_INTENT_PARAM: ZIP_DOWNLOAD_CANCEL_INTENT}
        return self._zip_request('DELETE', endpoint, action, database_id, asset_id, **kwargs)

    def cancel_zip_download(self, database_id: str, asset_id: str, request_id: str) -> Dict[str, Any]:
        """
        Cancel a queued or running zip download (DELETE on the request route with
        `intent=cancel`) after checking that it is still active. The run is stopped and its partial
        archive discarded; the job stays listed as CANCELLED until it expires or is deleted. The
        cancel intent means the API never deletes the job, even if it finished after the check.

        Returns:
            {"message": "Zip download cancelled", "action": "cancelled"}. Should the job finish
            between the check and the call, nothing is deleted: `action` says "ended" and
            `status` gives the job's final status (SUCCEEDED or FAILED).

        Raises:
            ZipDownloadStateError: When the job has already finished (use delete_zip_download)
            ZipDownloadNotFoundError / ZipDownloadDisabledError / APIError: as get_zip_download
        """
        job = self.get_zip_download(database_id, asset_id, request_id)
        status = job.get('status') if isinstance(job, dict) else None
        if status not in ZIP_DOWNLOAD_ACTIVE_STATUSES:
            raise ZipDownloadStateError(
                f"Zip download '{request_id}' has already finished ({status}); delete it instead")
        return self._delete_zip_download_request(
            database_id, asset_id, request_id, "cancel the zip download", cancel_intent=True)

    def delete_zip_download(self, database_id: str, asset_id: str, request_id: str) -> Dict[str, Any]:
        """
        Delete a finished zip download (SUCCEEDED, FAILED or CANCELLED) and its stored archive,
        after checking that it has finished. Not reversible.

        Returns:
            {"message": "Zip download deleted", "action": "deleted"}

        Raises:
            ZipDownloadStateError: When the job is still queued or running (cancel it first)
            ZipDownloadNotFoundError / ZipDownloadDisabledError / APIError: as get_zip_download
        """
        job = self.get_zip_download(database_id, asset_id, request_id)
        status = job.get('status') if isinstance(job, dict) else None
        if status not in ZIP_DOWNLOAD_TERMINAL_STATUSES:
            raise ZipDownloadStateError(
                f"Zip download '{request_id}' is still {status or 'active'}; cancel it first")
        return self._delete_zip_download_request(
            database_id, asset_id, request_id, "delete the zip download")

    def download_zip_archive(self, url: str, local_path: str, expected_size: Optional[int] = None,
                             progress_callback=None) -> int:
        """
        Stream a finished archive from its presigned URL to `local_path`, without VAMS auth.

        The bytes go to `<local_path>.vamsdownload` and are moved into place only once complete and,
        when `expected_size` is known, of that size, so a failed transfer never leaves a partial file
        at the final path. No error text carries the URL (a bearer credential in its query string).

        Args:
            url: The presigned URL from get_zip_download_url
            local_path: Destination file path
            expected_size: The archive's size in bytes, when known
            progress_callback: Called as progress_callback(bytes_done, total_or_None) per chunk

        Returns:
            The number of bytes written.

        Raises:
            ZipDownloadTransferError: When the transfer fails or the size does not match
        """
        import os

        temp_path = f"{local_path}.vamsdownload"
        written = 0
        completed = False
        try:
            # A separate request with no VAMS auth: the presigned URL authorizes itself, and Amazon
            # S3 rejects a request presenting two authorization mechanisms. The session carries no
            # default Authorization header (headers are built per request in _make_request).
            with self.session.get(url, stream=True, timeout=ZIP_DOWNLOAD_STREAM_TIMEOUT) as response:
                if response.status_code != 200:
                    hint = (" The download link may have expired; run the download again."
                            if response.status_code == 403 else "")
                    raise ZipDownloadTransferError(
                        f"The archive download was refused (HTTP {response.status_code}).{hint}")
                total = expected_size
                if total is None and response.headers.get('Content-Length'):
                    try:
                        total = int(response.headers['Content-Length'])
                    except (TypeError, ValueError):
                        total = None
                with open(temp_path, 'wb') as handle:
                    for chunk in response.iter_content(chunk_size=ZIP_DOWNLOAD_STREAM_CHUNK_BYTES):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        written += len(chunk)
                        if progress_callback:
                            progress_callback(written, total)
            if expected_size is not None and written != expected_size:
                raise ZipDownloadTransferError(
                    f"The archive download was incomplete: expected {expected_size} bytes, "
                    f"received {written}")
            os.replace(temp_path, local_path)
            completed = True
            return written

        except requests.exceptions.RequestException as e:
            # The exception text of a connection error names the full URL; report its type only.
            raise ZipDownloadTransferError(
                f"The archive download failed ({type(e).__name__}) after {written} bytes")

        except OSError as e:
            raise ZipDownloadTransferError(f"The archive could not be written locally: {e.strerror or e}")

        finally:
            # Any failure or interruption (Ctrl+C included) leaves no partial file behind.
            if not completed:
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Pipeline / Workflow / Execution V2 API Methods
    # ------------------------------------------------------------------
    # Shared helpers keep the per-endpoint methods small: _pwe_request issues the call and
    # returns the body with the {"message": ...} envelope every V2 handler emits left intact,
    # so callers decide whether to unwrap; _pwe_error_message extracts the handler's message
    # for the per-method HTTPError mapping.

    @staticmethod
    def _pwe_body(response: "requests.Response") -> Dict[str, Any]:
        """Return the JSON body of a pipeline/workflow/execution response (raw, envelope intact)."""
        return response.json()

    def _pwe_request(self, method: str, endpoint: str, **kwargs) -> Dict[str, Any]:
        """Call a pipeline/workflow/execution route and return its raw body.

        The non-2xx stays a requests HTTPError so each method can map the status code and the
        handler's own message onto its domain exception.
        """
        verb = {'GET': self.get, 'POST': self.post, 'PUT': self.put, 'DELETE': self.delete}[method]
        response = verb(endpoint, include_auth=True, raise_http_errors=True, **kwargs)
        return self._pwe_body(response)

    @staticmethod
    def _pwe_error_message(e: "requests.exceptions.HTTPError") -> str:
        """Best-effort extraction of the handler's error message string."""
        try:
            data = e.response.json() if e.response is not None and e.response.content else {}
        except ValueError:
            return str(e)
        msg = data.get('message', str(e))
        # Some handlers nest structured errors under message (e.g. triggerTemplateErrors,
        # saveErrors). Flatten string lists into readable lines instead of raw JSON.
        if isinstance(msg, dict):
            lines = []
            for key, val in msg.items():
                if isinstance(val, list):
                    lines.extend(str(item) for item in val)
                else:
                    lines.append(f"{key}: {val}")
            if lines:
                return "\n".join(lines)
            try:
                return json.dumps(msg)
            except (TypeError, ValueError):
                return str(msg)
        if isinstance(msg, list):
            return "\n".join(str(item) for item in msg)
        return msg

    @staticmethod
    def _pwe_handler_message(e: "requests.exceptions.HTTPError") -> Optional[str]:
        """The handler's own `message` string, or None when the response carries no JSON body with
        one. Unlike _pwe_error_message this never substitutes str(e) — the "404 Client Error: Not Found
        for url: ..." text requests composes — so a caller can tell a handler-authored 404 from a
        body-less one (API Gateway, a WAF page) and choose its own wording for the latter."""
        response = e.response
        if response is None or not response.content:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        msg = data.get('message') if isinstance(data, dict) else None
        return msg if isinstance(msg, str) and msg else None

    # ---- Pipeline CRUD ------------------------------------------------

    def list_pipelines(self, database_id: Optional[str] = None, include_archived: bool = False,
                       params: Dict[str, Any] = None) -> Dict[str, Any]:
        """List pipelines. GET /pipelines (all) or GET /database/{databaseId}/pipelines."""
        try:
            endpoint = (route_path(API_DATABASE_PIPELINES, databaseId=database_id)
                        if database_id else API_PIPELINES)
            query_params = dict(params or {})
            if include_archived:
                query_params['includeArchived'] = 'true'
            return self._pwe_request('GET', endpoint, params=query_params)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                if database_id:
                    raise DatabaseNotFoundError(f"Database '{database_id}' not found")
                raise APIError("Failed to list pipelines: the /pipelines route returned 404")
            raise APIError(f"Failed to list pipelines: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to list pipelines: {e}")

    def get_pipeline(self, database_id: str, pipeline_id: str,
                     include_archived: bool = False) -> Dict[str, Any]:
        """Get a pipeline (+ its templates). GET /database/{databaseId}/pipelines/{pipelineId}."""
        try:
            endpoint = route_path(API_DATABASE_PIPELINE, databaseId=database_id, pipelineId=pipeline_id)
            query_params = {'includeArchived': 'true'} if include_archived else {}
            return self._pwe_request('GET', endpoint, params=query_params)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineNotFoundError(f"Pipeline '{pipeline_id}' not found")
            raise APIError(f"Failed to get pipeline: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get pipeline: {e}")

    def create_pipeline(self, database_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Create a pipeline. POST /database/{databaseId}/pipelines."""
        try:
            endpoint = route_path(API_DATABASE_PIPELINES, databaseId=database_id)
            return self._pwe_request('POST', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                msg = self._pwe_error_message(e)
                if 'already exists' in msg.lower():
                    raise PipelineAlreadyExistsError(msg)
                raise InvalidPipelineDataError(msg)
            if e.response.status_code == 404:
                raise DatabaseNotFoundError(f"Database '{database_id}' not found")
            raise APIError(f"Failed to create pipeline: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to create pipeline: {e}")

    def update_pipeline(self, database_id: str, pipeline_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Update a pipeline. PUT /database/{databaseId}/pipelines/{pipelineId}."""
        try:
            endpoint = route_path(API_DATABASE_PIPELINE, databaseId=database_id, pipelineId=pipeline_id)
            return self._pwe_request('PUT', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineNotFoundError(f"Pipeline '{pipeline_id}' not found")
            if e.response.status_code == 400:
                raise InvalidPipelineDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to update pipeline: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to update pipeline: {e}")

    def delete_pipeline(self, database_id: str, pipeline_id: str) -> Dict[str, Any]:
        """Archive (soft-delete) a pipeline. DELETE /database/{databaseId}/pipelines/{pipelineId}."""
        try:
            endpoint = route_path(API_DATABASE_PIPELINE, databaseId=database_id, pipelineId=pipeline_id)
            return self._pwe_request('DELETE', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineNotFoundError(f"Pipeline '{pipeline_id}' not found")
            raise APIError(f"Failed to archive pipeline: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to archive pipeline: {e}")

    # ---- Pipeline templates -------------------------------------------

    def list_pipeline_templates(self, database_id: str, pipeline_id: str) -> Dict[str, Any]:
        """List a pipeline's templates. GET .../pipelines/{pipelineId}/templates.

        The handler returns one page plus a NextToken, so the pages are drained here and returned as
        a single Items list."""
        try:
            endpoint = route_path(API_PIPELINE_TEMPLATES, databaseId=database_id, pipelineId=pipeline_id)
            body = self._pwe_request('GET', endpoint)
            message = body.get('message') if isinstance(body, dict) else None
            if not isinstance(message, dict):
                return body
            items = list(message.get('Items') or [])
            next_token = message.get('NextToken')
            while next_token:
                page = self._pwe_request('GET', endpoint,
                                         params={'startingToken': next_token})
                page_message = page.get('message') if isinstance(page, dict) else None
                if not isinstance(page_message, dict):
                    break
                items.extend(page_message.get('Items') or [])
                next_token = page_message.get('NextToken')
            return {'message': {'Items': items}}
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineNotFoundError(f"Pipeline '{pipeline_id}' not found")
            raise APIError(f"Failed to list templates: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to list templates: {e}")

    def get_pipeline_template(self, database_id: str, pipeline_id: str, template_id: str) -> Dict[str, Any]:
        """Get a template (config body rehydrated). GET .../templates/{templateId}."""
        try:
            endpoint = route_path(
                API_PIPELINE_TEMPLATE,
                databaseId=database_id, pipelineId=pipeline_id, templateId=template_id)
            return self._pwe_request('GET', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineTemplateNotFoundError(f"Template '{template_id}' not found")
            raise APIError(f"Failed to get template: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get template: {e}")

    def create_pipeline_template(self, database_id: str, pipeline_id: str,
                                 body: Dict[str, Any]) -> Dict[str, Any]:
        """Create a template. POST .../pipelines/{pipelineId}/templates."""
        try:
            endpoint = route_path(API_PIPELINE_TEMPLATES, databaseId=database_id, pipelineId=pipeline_id)
            return self._pwe_request('POST', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                msg = self._pwe_error_message(e)
                if 'already exists' in msg.lower():
                    raise PipelineTemplateAlreadyExistsError(msg)
                raise InvalidPipelineTemplateDataError(msg)
            if e.response.status_code == 404:
                raise PipelineNotFoundError(f"Pipeline '{pipeline_id}' not found")
            raise APIError(f"Failed to create template: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to create template: {e}")

    def update_pipeline_template(self, database_id: str, pipeline_id: str, template_id: str,
                                 body: Dict[str, Any]) -> Dict[str, Any]:
        """Update a template. PUT .../templates/{templateId}."""
        try:
            endpoint = route_path(
                API_PIPELINE_TEMPLATE,
                databaseId=database_id, pipelineId=pipeline_id, templateId=template_id)
            return self._pwe_request('PUT', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineTemplateNotFoundError(f"Template '{template_id}' not found")
            if e.response.status_code == 400:
                raise InvalidPipelineTemplateDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to update template: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to update template: {e}")

    def delete_pipeline_template(self, database_id: str, pipeline_id: str, template_id: str) -> Dict[str, Any]:
        """Delete a template. DELETE .../templates/{templateId}."""
        try:
            endpoint = route_path(
                API_PIPELINE_TEMPLATE,
                databaseId=database_id, pipelineId=pipeline_id, templateId=template_id)
            return self._pwe_request('DELETE', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineTemplateNotFoundError(f"Template '{template_id}' not found")
            raise APIError(f"Failed to delete template: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to delete template: {e}")

    # ---- Pipeline template tag schema ---------------------------------

    def get_pipeline_template_tag_schema(self, database_id: str, pipeline_id: str,
                                         template_id: str) -> Dict[str, Any]:
        """Get a template's tag schema. GET .../templates/{templateId}/tagSchema."""
        try:
            endpoint = route_path(
                API_PIPELINE_TEMPLATE_TAG_SCHEMA,
                databaseId=database_id, pipelineId=pipeline_id, templateId=template_id)
            return self._pwe_request('GET', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineTemplateNotFoundError(f"Template '{template_id}' not found")
            raise APIError(f"Failed to get tag schema: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get tag schema: {e}")

    def set_pipeline_template_tag_schema(self, database_id: str, pipeline_id: str, template_id: str,
                                         fields: list) -> Dict[str, Any]:
        """Set (replace) a template's tag schema. PUT .../templates/{templateId}/tagSchema."""
        try:
            endpoint = route_path(
                API_PIPELINE_TEMPLATE_TAG_SCHEMA,
                databaseId=database_id, pipelineId=pipeline_id, templateId=template_id)
            return self._pwe_request('PUT', endpoint, data={'fields': fields})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise PipelineTemplateNotFoundError(f"Template '{template_id}' not found")
            if e.response.status_code == 400:
                raise InvalidPipelineTemplateDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to set tag schema: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to set tag schema: {e}")

    # ---- Workflow CRUD ------------------------------------------------

    def list_workflows(self, database_id: Optional[str] = None, include_archived: bool = False,
                       params: Dict[str, Any] = None) -> Dict[str, Any]:
        """List workflows. GET /workflows (all) or GET /database/{databaseId}/workflows."""
        try:
            endpoint = (route_path(API_DATABASE_WORKFLOWS, databaseId=database_id)
                        if database_id else API_WORKFLOWS)
            query_params = dict(params or {})
            if include_archived:
                query_params['includeArchived'] = 'true'
            return self._pwe_request('GET', endpoint, params=query_params)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise DatabaseNotFoundError(f"Database '{database_id}' not found")
            raise APIError(f"Failed to list workflows: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to list workflows: {e}")

    def get_workflow(self, database_id: str, workflow_id: str,
                     include_archived: bool = False) -> Dict[str, Any]:
        """Get a workflow (+ its triggers). GET /database/{databaseId}/workflows/{workflowId}."""
        try:
            endpoint = route_path(API_DATABASE_WORKFLOW, databaseId=database_id, workflowId=workflow_id)
            query_params = {'includeArchived': 'true'} if include_archived else {}
            return self._pwe_request('GET', endpoint, params=query_params)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowNotFoundError(f"Workflow '{workflow_id}' not found")
            raise APIError(f"Failed to get workflow: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get workflow: {e}")

    def create_workflow(self, database_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Create a workflow. POST /database/{databaseId}/workflows."""
        try:
            endpoint = route_path(API_DATABASE_WORKFLOWS, databaseId=database_id)
            return self._pwe_request('POST', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                raise InvalidWorkflowDataError(self._pwe_error_message(e))
            if e.response.status_code == 404:
                raise DatabaseNotFoundError(f"Database '{database_id}' not found")
            raise APIError(f"Failed to create workflow: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to create workflow: {e}")

    def update_workflow(self, database_id: str, workflow_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Update a workflow. PUT /database/{databaseId}/workflows/{workflowId}."""
        try:
            endpoint = route_path(API_DATABASE_WORKFLOW, databaseId=database_id, workflowId=workflow_id)
            return self._pwe_request('PUT', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowNotFoundError(f"Workflow '{workflow_id}' not found")
            if e.response.status_code == 400:
                raise InvalidWorkflowDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to update workflow: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to update workflow: {e}")

    def delete_workflow(self, database_id: str, workflow_id: str) -> Dict[str, Any]:
        """Archive (soft-delete) a workflow. DELETE /database/{databaseId}/workflows/{workflowId}."""
        try:
            endpoint = route_path(API_DATABASE_WORKFLOW, databaseId=database_id, workflowId=workflow_id)
            return self._pwe_request('DELETE', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowNotFoundError(f"Workflow '{workflow_id}' not found")
            raise APIError(f"Failed to archive workflow: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to archive workflow: {e}")

    # ---- Workflow triggers --------------------------------------------

    def list_workflow_triggers(self, database_id: str, workflow_id: str,
                               params: Dict[str, Any] = None) -> Dict[str, Any]:
        """List a workflow's triggers. GET .../workflows/{workflowId}/triggers.

        The response is one bounded page: `{"message": {"Items": [...], "NextToken": ...}}`, with
        `NextToken` set while more triggers remain. `params` carries maxItems/pageSize/startingToken.
        """
        try:
            endpoint = route_path(API_WORKFLOW_TRIGGERS, databaseId=database_id, workflowId=workflow_id)
            return self._pwe_request('GET', endpoint, params=dict(params or {}))
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowNotFoundError(f"Workflow '{workflow_id}' not found")
            raise APIError(f"Failed to list triggers: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to list triggers: {e}")

    def get_workflow_trigger(self, database_id: str, workflow_id: str, trigger_type: str) -> Dict[str, Any]:
        """Get a workflow trigger. GET .../triggers/{triggerType}.

        `trigger_type` is the trigger's KEY: the bare type for a workflow's first trigger of that type,
        or 'type#triggerId' for an additional one. It is percent-encoded into the path because a raw '#'
        is a URL fragment delimiter — the server would receive only the bare type and act on the wrong
        trigger.
        """
        try:
            endpoint = route_path(
                API_WORKFLOW_TRIGGER,
                databaseId=database_id, workflowId=workflow_id,
                triggerType=trigger_type)
            return self._pwe_request('GET', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowTriggerNotFoundError(f"Trigger '{trigger_type}' not found")
            raise APIError(f"Failed to get trigger: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get trigger: {e}")

    def set_workflow_trigger(self, database_id: str, workflow_id: str, trigger_type: str,
                             body: Dict[str, Any]) -> Dict[str, Any]:
        """Set (create/replace) a workflow trigger. PUT .../triggers/{triggerType}."""
        try:
            endpoint = route_path(
                API_WORKFLOW_TRIGGER,
                databaseId=database_id, workflowId=workflow_id,
                triggerType=trigger_type)
            return self._pwe_request('PUT', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowNotFoundError(f"Workflow '{workflow_id}' not found")
            if e.response.status_code == 400:
                raise InvalidWorkflowTriggerDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to set trigger: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to set trigger: {e}")

    def delete_workflow_trigger(self, database_id: str, workflow_id: str, trigger_type: str) -> Dict[str, Any]:
        """Delete a workflow trigger. DELETE .../triggers/{triggerType}."""
        try:
            endpoint = route_path(
                API_WORKFLOW_TRIGGER,
                databaseId=database_id, workflowId=workflow_id,
                triggerType=trigger_type)
            return self._pwe_request('DELETE', endpoint)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise WorkflowTriggerNotFoundError(f"Trigger '{trigger_type}' not found")
            raise APIError(f"Failed to delete trigger: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to delete trigger: {e}")

    # ---- Execute + execution operations -------------------------------

    def execute_workflow(self, workflow_database_id: str, workflow_id: str,
                         body: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a workflow (asset-less, multi-file). POST /workflows/{workflowDatabaseId}/{workflowId}/execute."""
        try:
            endpoint = route_path(
                API_EXECUTE_WORKFLOW,
                workflowDatabaseId=workflow_database_id, workflowId=workflow_id)
            return self._pwe_request('POST', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                msg = self._pwe_error_message(e)
                if 'input file' in msg.lower():
                    raise WorkflowExecutionError(msg)
                raise WorkflowNotFoundError(f"Workflow '{workflow_id}' not found")
            if e.response.status_code == 400:
                msg = self._pwe_error_message(e)
                # Map by the machine-readable code first; the message substrings stay as the fallback.
                if (_api_error_code(e.response) == ERROR_CODE_EXECUTION_LOCK_CONFLICT
                        or 'already running' in msg.lower() or 'conflicting execution' in msg.lower()):
                    raise WorkflowAlreadyRunningError(msg)
                raise WorkflowExecutionError(msg)
            raise WorkflowExecutionError(f"Workflow execution failed: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to execute workflow: {e}")

    def list_workflow_executions(self, database_id: str, asset_id: str,
                                 workflow_database_id: Optional[str] = None,
                                 workflow_id: Optional[str] = None,
                                 params: Dict[str, Any] = None) -> Dict[str, Any]:
        """List an asset's workflow executions. GET .../assets/{assetId}/workflows/executions.

        The workflow filter is sent as QUERY parameters, which the route matches per field. The
        alternative `.../executions/{workflowId}` path form compares against the joined
        `workflowDatabaseId:workflowId` key and reads its companion database from a GET request body,
        so a caller supplying only a workflow id there filters against ':<workflowId>' and receives an
        empty list — indistinguishable from an asset with no matching history.
        """
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTIONS, databaseId=database_id, assetId=asset_id)
            query_params = dict(params or {})
            if workflow_id:
                query_params['workflowId'] = workflow_id
            if workflow_database_id:
                query_params['workflowDatabaseId'] = workflow_database_id
            return self._pwe_request('GET', endpoint, params=query_params)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                msg = self._pwe_error_message(e)
                if 'asset' in msg.lower():
                    raise AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
                raise DatabaseNotFoundError(f"Database '{database_id}' not found")
            raise APIError(f"Failed to list workflow executions: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to list workflow executions: {e}")

    def list_executions(self, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """List executions globally (permission-filtered). GET /workflows/executions.

        params may include the filter query strings: workflowId, workflowDatabaseId, status,
        triggerType, groupId, triggeredByUserId, includeSystem ('true'/'false'; system workflow runs
        are hidden by default), plus pageSize/startingToken.
        """
        try:
            return self._pwe_request('GET', API_WORKFLOW_EXECUTIONS_GLOBAL, params=params or {})
        except requests.exceptions.HTTPError as e:
            raise APIError(f"Failed to list executions: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to list executions: {e}")

    def get_execution_details(self, execution_id: str,
                              params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Get an execution's full detail/traceability. GET /workflows/executions/{executionId}/details.

        params may include: includeSubExecutions ('true' | 'false'). Every pipeline entry carries
        availableLogs — the step's log sources, each with the logId that get_execution_logs reads one
        source by — and with includeSubExecutions='true' also subExecutions (the registered
        sub-processes with per-stage status derived from the sub-state-machine history),
        subExecutionsTruncated and subExecutionWarnings. All dates are ISO-8601 UTC strings; no ARNs.

        Collections are bounded server-side; truncatedCollections names any that came back partial
        ('pipelines.subExecutions' means every sub-execution kept its summary but lost its stages).
        A pipeline entry carries renderedConfigLocation ({bucket, key}, plus bucketId and relativeKey
        for a run recorded with its run bucket's registration) whenever that object exists
        — not only on truncation — because it is the FULLY substituted body the step ran with,
        while the inline renderedConfig is pre-system-tag. renderedConfigTruncated reports only
        whether the inline copy was shortened."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_DETAILS, executionId=execution_id)
            return self._pwe_request('GET', endpoint, params=params or {})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            raise APIError(f"Failed to get execution details: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get execution details: {e}")

    def get_execution_details_metadata(self, execution_id: str,
                                       params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Get one page of an execution's detail metadata.
        GET /workflows/executions/{executionId}/details/metadata.

        params may include: collection (input | inputDatabase | output), pageSize, startingToken,
        pipelineId. Rows carry the same scrubbed shape the details view returns plus the producing
        pipelineId. NextToken is absent on the last page, so its presence is the only signal that
        more rows exist. A token is only valid alongside the same collection and pipelineId it was
        issued with."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_DETAILS_METADATA, executionId=execution_id)
            return self._pwe_request('GET', endpoint, params=params or {})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            if e.response.status_code == 400:
                raise InvalidExecutionDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to get execution detail metadata: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get execution detail metadata: {e}")

    def get_execution_details_files(self, execution_id: str,
                                    params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Get one page of an execution's detail FILES.
        GET /workflows/executions/{executionId}/details/files.

        params may include: collection (input | output — no inputDatabase), pageSize, startingToken,
        pipelineId. Rows carry the same scrubbed file shape the details view returns; output rows also
        carry the producing pipelineId. NextToken is absent on the last page, so its presence is the
        only signal that more rows exist. A token is only valid alongside the same collection and
        pipelineId it was issued with."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_DETAILS_FILES, executionId=execution_id)
            return self._pwe_request('GET', endpoint, params=params or {})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            if e.response.status_code == 400:
                raise InvalidExecutionDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to get execution detail files: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get execution detail files: {e}")

    def get_execution_results(self, execution_id: str,
                              params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Get one page of an execution's concatenated result text.
        GET /workflows/executions/{executionId}/details/results.

        Output-only; no collection parameter. Returns one page: {resultContent, resultContentTruncated,
        resultRowCount, resultContentBytes} for the rows that fit the service's 5 MiB response budget,
        plus NextToken while more remain (pass it back as params['startingToken']). Concatenating every
        page's resultContent yields the whole result. An empty/legacy run returns the empty shape
        (resultContent '', counts zero, no NextToken), never an error."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_DETAILS_RESULTS, executionId=execution_id)
            return self._pwe_request('GET', endpoint, params=params or {})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            if e.response.status_code == 400:
                raise InvalidExecutionDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to get execution results: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get execution results: {e}")

    def get_execution_logs(self, execution_id: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Get an execution's logs. GET /workflows/executions/{executionId}/logs.

        params may include: mode (truncated|full), pipelineExecutionId, and (full mode)
        filterPattern/limit/startTime/endTime/nextToken, plus — full mode with pipelineExecutionId
        only — logId (read one log source; events and nextToken then describe that source alone,
        and a source that is a registered sub-state-machine's log destination also returns that
        sub-execution's sfnHistoryEvents) and stageName (restrict the sources and the sub-execution
        history to one sub-state-machine stage). A step-scoped full-mode response carries logSources
        (each known source with a read status and eventCount) and every CloudWatch subProcessEvents
        item names its source by logId (a sub-state-machine history line carries the logId of the
        source its state machine logs to, or "" when it has none). An unknown logId is a 404 whose
        message is raised as ExecutionNotFoundError text.
        """
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_LOGS, executionId=execution_id)
            return self._pwe_request('GET', endpoint, params=params or {})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                # Three 404s share this route. A step-scoped one (a logId or pipelineExecutionId the
                # execution does not have) carries a handler message that names the rule and is raised
                # verbatim. A missing execution carries the id-less "Execution not found", and a
                # body-less 404 (API Gateway, a WAF page) carries no handler message at all; both are
                # raised as the id-bearing text the details read uses, never as requests' URL text.
                msg = self._pwe_handler_message(e)
                if msg and msg != "Execution not found":
                    raise ExecutionNotFoundError(msg)
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            if e.response.status_code == 400:
                raise InvalidExecutionDataError(self._pwe_error_message(e))
            raise APIError(f"Failed to get execution logs: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get execution logs: {e}")

    def abort_execution(self, execution_id: str, group_id: Optional[str] = None) -> Dict[str, Any]:
        """Abort a running execution, or (with group_id) abort every active execution in the group.
        DELETE /workflows/executions/{executionId}[?groupId=...]."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION, executionId=execution_id)
            params = {'groupId': group_id} if group_id else {}
            return self._pwe_request('DELETE', endpoint, params=params)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(
                    f"No executions found for group '{group_id}'" if group_id
                    else f"Execution '{execution_id}' not found")
            raise APIError(f"Failed to abort execution: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to abort execution: {e}")

    def rerun_execution(self, execution_id: str, execution_group_id: Optional[str] = None) -> Dict[str, Any]:
        """Re-run an execution (reconstructed from stored records). POST /workflows/executions/{executionId}/rerun."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_RERUN, executionId=execution_id)
            body = {}
            if execution_group_id:
                body['executionGroupId'] = execution_group_id
            return self._pwe_request('POST', endpoint, data=body)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            if e.response.status_code == 400:
                msg = self._pwe_error_message(e)
                # The re-run route answers with the execute handler's body, so a lock refusal carries the code.
                if _api_error_code(e.response) == ERROR_CODE_EXECUTION_LOCK_CONFLICT:
                    raise WorkflowAlreadyRunningError(msg)
                raise InvalidExecutionDataError(msg)
            raise APIError(f"Failed to re-run execution: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to re-run execution: {e}")

    def permanent_delete_execution(self, execution_id: str) -> Dict[str, Any]:
        """Permanently delete an execution's DynamoDB records (admin). DELETE .../{executionId}/permanent."""
        try:
            endpoint = route_path(API_WORKFLOW_EXECUTION_PERMANENT, executionId=execution_id)
            return self._pwe_request('DELETE', endpoint, json={'confirmDelete': True})
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ExecutionNotFoundError(f"Execution '{execution_id}' not found")
            if e.response.status_code == 400:
                msg = self._pwe_error_message(e)
                if 'in progress' in msg.lower():
                    raise ExecutionInProgressError(msg)
                raise InvalidExecutionDataError(msg)
            raise APIError(f"Failed to permanently delete execution: {self._pwe_error_message(e)}")
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to permanently delete execution: {e}")

    # Search API Methods

    def search_query(self, search_params: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute complex search query using the /search POST endpoint.
        
        Args:
            search_params: Search parameters matching SearchRequestModel format:
                - query: General text search
                - entityTypes: List of entity types to search (["asset"], ["file"], or both)
                - metadataQuery: Separate metadata search query
                - metadataSearchMode: "key", "value", or "both"
                - includeMetadataInSearch: Include metadata in general search
                - explainResults: Include match explanations
                - filters: Additional query filters
                - sort: Sort configuration
                - from_: Pagination offset
                - size: Results per page
                - includeArchived: Include archived items
                - aggregations: Include aggregations
        
        Returns:
            API response data with search results
        
        Raises:
            SearchUnavailableError: 503 with the server's message: OpenSearch is enabled but could not
                answer the request now
            AuthenticationError: When authentication fails
            APIError: 400 (invalid parameters), 404 (search disabled or route absent), other failures,
                each with the server's message
        """
        try:
            # raise_http_errors: the status codes and the handler's message are mapped below; without it
            # the request wrapper turns every 4xx/5xx into a generic APIError first.
            response = self.post(API_SEARCH, data=search_params, include_auth=True,
                                 raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid search parameters: {error_message}")
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'not available' in error_message.lower() or 'opensearch' in error_message.lower():
                    raise APIError(f"Search is not available: {error_message}")
                else:
                    raise APIError(f"Search endpoint not found: {error_message}")
                    
            elif e.response.status_code == 503:
                raise SearchUnavailableError(_api_error_message(e.response, str(e)))

            else:
                raise _generic_api_error(e, "Failed to execute search query: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to execute search query: {e}")

    def search_nlp(self, search_params: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute a natural-language (vector) search using the /search/nlp POST endpoint.

        Args:
            search_params: Parameters matching NlpSearchRequestModel:
                - query: natural-language text (1-1000 characters), embedded server-side
                - entityTypes: ["file"] (default) or ["asset"]
                - databaseIds: restrict to these databases (at most 100)
                - includeArchived, includeSegments, fileClasses, fileExtensions, size (1-100)
                - filters, metadataQuery, metadataSearchMode: OpenSearch-only constraints

        Returns:
            The raw response body: an OpenSearch-style envelope whose hits carry `_vector`,
            plus top-level `nlp` and `warnings`

        Raises:
            SearchUnavailableError: 503 with the server's message: the vector index is being built,
                the OpenSearch-only constraints could not be applied, or search is busy
            AuthenticationError: 401/403
            APIError: 400 (invalid parameters), 404 (route absent - feature off), other failures
        """
        try:
            # raise_http_errors: the status codes and the handler's message are mapped below; without it
            # the request wrapper turns every 4xx/5xx into a generic APIError first.
            response = self.post(API_SEARCH_NLP, data=search_params, include_auth=True,
                                 raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid search parameters: {error_message}")

            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Natural-language search endpoint not found "
                               f"(is the VECTORSEARCH feature enabled?): {error_message}")

            elif e.response.status_code == 503:
                raise SearchUnavailableError(_api_error_message(e.response, str(e)))

            else:
                raise _generic_api_error(e, "Failed to execute natural-language search: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to execute natural-language search: {e}")

    def search_simple(self, search_params: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute simple search query using the /search/simple POST endpoint.
        
        Args:
            search_params: Simple search parameters matching SimpleSearchRequestModel format:
                - query: General keyword search
                - assetName: Search by asset name
                - assetId: Search by asset ID
                - assetType: Filter by asset type
                - fileKey: Search by file key
                - fileExtension: Filter by file extension
                - databaseId: Filter by database ID
                - tags: Filter by tags
                - metadataKey: Search metadata field names
                - metadataValue: Search metadata field values
                - entityTypes: Filter by entity type (["asset"], ["file"], or both)
                - includeArchived: Include archived items
                - from_: Pagination offset
                - size: Results per page
        
        Returns:
            API response data with search results
        
        Raises:
            SearchUnavailableError: 503 with the server's message: OpenSearch is enabled but could not
                answer the request now
            AuthenticationError: When authentication fails
            APIError: 400 (invalid parameters), 404 (search disabled or route absent), other failures,
                each with the server's message
        """
        try:
            # raise_http_errors: the status codes and the handler's message are mapped below; without it
            # the request wrapper turns every 4xx/5xx into a generic APIError first.
            response = self.post(API_SEARCH_SIMPLE, data=search_params, include_auth=True,
                                 raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise APIError(f"Invalid search parameters: {error_message}")
                
            elif e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'not available' in error_message.lower() or 'opensearch' in error_message.lower():
                    raise APIError(f"Search is not available: {error_message}")
                else:
                    raise APIError(f"Search endpoint not found: {error_message}")
                    
            elif e.response.status_code == 503:
                raise SearchUnavailableError(_api_error_message(e.response, str(e)))

            else:
                raise _generic_api_error(e, "Failed to execute simple search query: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to execute simple search query: {e}")

    def get_search_mapping(self) -> Dict[str, Any]:
        """
        Get search index mapping using the /search GET endpoint.
        
        Returns:
            API response data with dual-index search field mapping
        
        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails or search is disabled
        """
        try:
            response = self.get(API_SEARCH_MAPPING, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                if 'not available' in error_message.lower() or 'opensearch' in error_message.lower():
                    raise APIError(f"Search is not available: {error_message}")
                else:
                    raise APIError(f"Search mapping endpoint not found: {error_message}")
                    
            else:
                raise _generic_api_error(e, "Failed to get search mapping: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get search mapping: {e}")

    # Role Management API Methods

    def list_roles(self, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        List all roles using the /roles GET endpoint.
        
        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with roles list wrapped in message field
        
        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_ROLES
        from .exceptions import RoleError
        
        try:
            query_params = params or {}
            response = self.get(API_ROLES, include_auth=True, params=query_params, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list roles: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list roles: {e}")

    def create_role(self, role_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new role using the /roles POST endpoint.
        
        Args:
            role_data: Role creation data matching CreateRoleRequestModel:
                - roleName: Role name (required)
                - description: Role description (required)
                - source: Optional source
                - sourceIdentifier: Optional source identifier
                - mfaRequired: Optional MFA requirement (default: false)
        
        Returns:
            API response data with operation result
        
        Raises:
            RoleAlreadyExistsError: When role already exists
            InvalidRoleDataError: When role data is invalid
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_ROLES
        from .exceptions import RoleAlreadyExistsError, InvalidRoleDataError
        
        try:
            response = self.post(API_ROLES, data=role_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, RoleAlreadyExistsError(f"Role already exists: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidRoleDataError(f"Invalid role data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create role: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create role: {e}")

    def update_role(self, role_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an existing role using the /roles PUT endpoint.

        The update is partial -- a field absent from role_data keeps its stored value, so
        clearing one takes sending it explicitly (mfaRequired False, or source None).

        Args:
            role_data: Role update data matching UpdateRoleRequestModel:
                - roleName: Role name (required)
                - description: Role description (required)
                - source: Optional source, None to remove the stored value
                - sourceIdentifier: Optional source identifier, None to remove the stored value
                - mfaRequired: Optional MFA requirement
        
        Returns:
            API response data with operation result
        
        Raises:
            RoleNotFoundError: When role is not found
            InvalidRoleDataError: When role data is invalid
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_ROLES
        from .exceptions import RoleNotFoundError, InvalidRoleDataError
        
        try:
            response = self.put(API_ROLES, data=role_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'does not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise _json_as_api_error(e, RoleNotFoundError(f"Role not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidRoleDataError(f"Invalid role data: {error_message}"))
                    
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, RoleNotFoundError("Role not found"))
            else:
                raise _generic_api_error(e, "Failed to update role: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update role: {e}")

    def delete_role(self, role_name: str) -> Dict[str, Any]:
        """
        Delete a role using the /roles/{roleId} DELETE endpoint.
        
        Args:
            role_name: Role name to delete
        
        Returns:
            API response data with deletion result
        
        Raises:
            RoleNotFoundError: When role is not found
            RoleDeletionError: When role deletion fails due to dependencies
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_ROLE_BY_ID
        from .exceptions import RoleNotFoundError, RoleDeletionError
        
        try:
            endpoint = route_path(API_ROLE_BY_ID, roleId=role_name)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, RoleDeletionError(f"Role deletion failed: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, RoleNotFoundError(f"Role '{role_name}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete role: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete role: {e}")

    # Cognito User Management API Methods

    def list_cognito_users(self, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        List Cognito users using the /user/cognito GET endpoint.
        
        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with users list and NextToken
        
        Raises:
            AuthenticationError: When authentication fails
            CognitoUserOperationError: When the parameters are invalid or Cognito is not enabled
            APIError: When the API call fails
        """
        from ..constants import API_COGNITO_USERS
        from .exceptions import CognitoUserOperationError
        
        try:
            query_params = params or {}
            response = self.get(API_COGNITO_USERS, include_auth=True, params=query_params,
                                raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if _is_cognito_unavailable(error_message):
                    raise CognitoUserOperationError(f"Cognito not enabled: {error_message}")
                raise CognitoUserOperationError(f"Invalid list parameters: {error_message}")
                
            else:
                raise _generic_api_error(e, "Failed to list Cognito users: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list Cognito users: {e}")

    def create_cognito_user(self, user_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new Cognito user using the /user/cognito POST endpoint.
        
        Args:
            user_data: User creation data matching CreateCognitoUserRequestModel:
                - userId: User ID (email format)
                - email: Email address
                - phone: Optional phone number in E.164 format
        
        Returns:
            API response data with operation result and temporary password
        
        Raises:
            CognitoUserAlreadyExistsError: When user already exists
            InvalidCognitoUserDataError: When user data is invalid
            CognitoUserOperationError: When Cognito is not enabled
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_COGNITO_USERS
        from .exceptions import (
            CognitoUserAlreadyExistsError, InvalidCognitoUserDataError, CognitoUserOperationError
        )
        
        try:
            response = self.post(API_COGNITO_USERS, data=user_data, include_auth=True,
                                 raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if _is_cognito_unavailable(error_message):
                    raise CognitoUserOperationError(f"Cognito not enabled: {error_message}")
                
                if 'already exists' in error_message.lower() or 'user exists' in error_message.lower():
                    raise CognitoUserAlreadyExistsError(f"User already exists: {error_message}")
                else:
                    raise InvalidCognitoUserDataError(f"Invalid user data: {error_message}")
                    
            else:
                raise _generic_api_error(e, "Failed to create Cognito user: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create Cognito user: {e}")

    def update_cognito_user(self, user_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update a Cognito user using the /user/cognito/{userId} PUT endpoint.
        
        Args:
            user_id: User ID to update
            update_data: User update data matching UpdateCognitoUserRequestModel:
                - email: Optional new email address
                - phone: Optional new phone number in E.164 format
        
        Returns:
            API response data with operation result
        
        Raises:
            CognitoUserNotFoundError: When user is not found
            InvalidCognitoUserDataError: When update data is invalid
            CognitoUserOperationError: When Cognito is not enabled
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_COGNITO_USER_BY_ID
        from .exceptions import (
            CognitoUserNotFoundError, InvalidCognitoUserDataError, CognitoUserOperationError
        )
        
        try:
            endpoint = route_path(API_COGNITO_USER_BY_ID, userId=user_id)
            response = self.put(endpoint, data=update_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if _is_cognito_unavailable(error_message):
                    raise CognitoUserOperationError(f"Cognito not enabled: {error_message}")
                if 'user not found' in error_message.lower():
                    raise CognitoUserNotFoundError(f"User '{user_id}' not found")
                raise InvalidCognitoUserDataError(f"Invalid update data: {error_message}")
                
            elif e.response.status_code == 404:
                raise CognitoUserNotFoundError(f"User '{user_id}' not found")
                
            else:
                raise _generic_api_error(e, "Failed to update Cognito user: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update Cognito user: {e}")

    def delete_cognito_user(self, user_id: str) -> Dict[str, Any]:
        """
        Delete a Cognito user using the /user/cognito/{userId} DELETE endpoint.
        
        Args:
            user_id: User ID to delete
        
        Returns:
            API response data with operation result
        
        Raises:
            CognitoUserNotFoundError: When user is not found
            CognitoUserOperationError: When Cognito is not enabled
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_COGNITO_USER_BY_ID
        from .exceptions import CognitoUserNotFoundError, CognitoUserOperationError
        
        try:
            endpoint = route_path(API_COGNITO_USER_BY_ID, userId=user_id)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if _is_cognito_unavailable(error_message):
                    raise CognitoUserOperationError(f"Cognito not enabled: {error_message}")
                if 'user not found' in error_message.lower():
                    raise CognitoUserNotFoundError(f"User '{user_id}' not found")
                raise CognitoUserOperationError(f"Invalid delete request: {error_message}")

            elif e.response.status_code == 404:
                raise CognitoUserNotFoundError(f"User '{user_id}' not found")
                
            else:
                raise _generic_api_error(e, "Failed to delete Cognito user: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete Cognito user: {e}")

    def reset_cognito_user_password(self, user_id: str, confirm_reset: bool = False) -> Dict[str, Any]:
        """
        Reset a Cognito user's password using the /user/cognito/{userId}/resetPassword POST endpoint.
        
        Args:
            user_id: User ID to reset password for
            confirm_reset: Confirmation flag for password reset
        
        Returns:
            API response data with the operation result; the temporary password is emailed
            to the user and is not in the response
        
        Raises:
            CognitoUserNotFoundError: When user is not found
            InvalidCognitoUserDataError: When confirmation is not provided
            CognitoUserOperationError: When Cognito is not enabled
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_COGNITO_USER_RESET_PASSWORD
        from .exceptions import (
            CognitoUserNotFoundError, InvalidCognitoUserDataError, CognitoUserOperationError
        )
        
        try:
            endpoint = route_path(API_COGNITO_USER_RESET_PASSWORD, userId=user_id)
            data = {'confirmReset': confirm_reset}
            response = self.post(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if _is_cognito_unavailable(error_message):
                    raise CognitoUserOperationError(f"Cognito not enabled: {error_message}")
                if 'user not found' in error_message.lower():
                    raise CognitoUserNotFoundError(f"User '{user_id}' not found")
                raise InvalidCognitoUserDataError(f"Invalid reset request: {error_message}")
                
            elif e.response.status_code == 404:
                raise CognitoUserNotFoundError(f"User '{user_id}' not found")
                
            else:
                raise _generic_api_error(e, "Failed to reset Cognito user password: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to reset Cognito user password: {e}")

    # Constraint Management API Methods

    def list_constraints(self, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        List all constraints using the /auth/constraints GET endpoint.
        
        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with constraints list wrapped in message field
        
        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_CONSTRAINTS
        
        try:
            query_params = params or {}
            response = self.get(API_CONSTRAINTS, include_auth=True, params=query_params, raise_http_errors=True)
            result = response.json()
            
            # Backend wraps response in "message" field for backward compatibility
            # Unwrap it for consistent API client behavior
            if 'message' in result and isinstance(result['message'], dict):
                return result['message']
            return result
            
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list constraints: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list constraints: {e}")

    def list_api_routes(self) -> Dict[str, Any]:
        """
        List all available VAMS API routes using the /auth/routes/api GET endpoint.

        Returns:
            API response data with the full API route list (routes: [{path, methods, category}])

        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_ROUTES_API

        try:
            response = self.get(API_AUTH_ROUTES_API, include_auth=True, raise_http_errors=True)
            result = response.json()

            # Backend wraps response in "message" field for backward compatibility
            if 'message' in result and isinstance(result['message'], dict):
                return result['message']
            return result

        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list API routes: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list API routes: {e}")

    def list_allowed_api_routes(self, database_id: Optional[str] = None,
                                asset_id: Optional[str] = None) -> Dict[str, Any]:
        """
        List the VAMS API routes and methods the current user is authorized to
        call, using the /auth/routes/api/allowed GET endpoint.

        Args:
            database_id: Optional database the listing is decided for: each route with a
                {databaseId} segment, and POST /assets, is then evaluated for this database.
            asset_id: Optional asset in that database (requires database_id): {assetId}
                segments are then evaluated for this asset.

        Returns:
            API response data with the allowed API routes (routes: [{path, methods, category}], userId)

        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_ROUTES_API_ALLOWED

        try:
            params = {}
            if database_id:
                params['databaseId'] = database_id
                if asset_id:
                    params['assetId'] = asset_id
            response = self.get(API_AUTH_ROUTES_API_ALLOWED, params=params or None, include_auth=True,
                                raise_http_errors=True)
            result = response.json()

            # Backend wraps response in "message" field for backward compatibility
            if 'message' in result and isinstance(result['message'], dict):
                return result['message']
            return result

        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list allowed API routes: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list allowed API routes: {e}")

    def list_constraint_permission_objects(self) -> Dict[str, Any]:
        """
        List the constraint permission objects (object types with their valid
        fields, operators, permissions, and permission types) using the
        /auth/constraints/permissionObjects GET endpoint.

        Returns:
            API response data: {objectTypes: [{label, value, fields: [{label, value}]}],
            operators: [{label, value}], permissions: [{label, value}], permissionTypes: [{label, value}]}

        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_CONSTRAINT_PERMISSION_OBJECTS

        try:
            response = self.get(API_AUTH_CONSTRAINT_PERMISSION_OBJECTS, include_auth=True, raise_http_errors=True)
            result = response.json()

            # Backend wraps response in "message" field for backward compatibility
            if 'message' in result and isinstance(result['message'], dict):
                return result['message']
            return result

        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list constraint permission objects: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list constraint permission objects: {e}")

    def get_constraint(self, constraint_id: str) -> Dict[str, Any]:
        """
        Get a specific constraint using the /auth/constraints/{constraintId} GET endpoint.
        
        Args:
            constraint_id: Constraint ID
        
        Returns:
            API response data with constraint details
        
        Raises:
            ConstraintNotFoundError: When constraint is not found
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_CONSTRAINT_BY_ID
        from .exceptions import ConstraintNotFoundError
        
        try:
            endpoint = route_path(API_CONSTRAINT_BY_ID, constraintId=constraint_id)
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            result = response.json()
            
            # Extract constraint from response
            if 'constraint' in result:
                return result['constraint']
            return result
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, ConstraintNotFoundError(f"Constraint '{constraint_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to get constraint: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get constraint: {e}")

    def create_constraint(self, constraint_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new constraint using the /auth/constraints/{constraintId} POST endpoint.
        
        Args:
            constraint_data: Constraint creation data matching CreateConstraintRequestModel:
                - identifier: Constraint ID (required)
                - name: Constraint name (required)
                - description: Constraint description (required)
                - objectType: Object type (required)
                - criteriaAnd: AND criteria array (optional)
                - criteriaOr: OR criteria array (optional)
                - groupPermissions: Group permissions array (optional)
                - userPermissions: User permissions array (optional)
        
        Returns:
            API response data with operation result
        
        Raises:
            ConstraintAlreadyExistsError: When constraint already exists
            InvalidConstraintDataError: When constraint data is invalid
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_CONSTRAINT_BY_ID
        from .exceptions import ConstraintAlreadyExistsError, InvalidConstraintDataError
        
        try:
            constraint_id = constraint_data.get('identifier')
            if not constraint_id:
                raise InvalidConstraintDataError("Constraint identifier is required")
            
            endpoint = route_path(API_CONSTRAINT_BY_ID, constraintId=constraint_id)
            response = self.post(endpoint, data=constraint_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already exists' in error_message.lower():
                    raise _json_as_api_error(e, ConstraintAlreadyExistsError(f"Constraint already exists: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidConstraintDataError(f"Invalid constraint data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create constraint: ")
                
        except InvalidConstraintDataError:
            raise
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Failed to create constraint: {e}")

    def update_constraint(self, constraint_id: str, constraint_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an existing constraint using the /auth/constraints/{constraintId} POST endpoint.
        
        Args:
            constraint_id: Constraint ID
            constraint_data: Constraint update data matching CreateConstraintRequestModel
        
        Returns:
            API response data with operation result
        
        Raises:
            ConstraintNotFoundError: When constraint is not found
            InvalidConstraintDataError: When constraint data is invalid
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_CONSTRAINT_BY_ID
        from .exceptions import ConstraintNotFoundError, InvalidConstraintDataError
        
        try:
            # Ensure identifier matches the path parameter
            constraint_data['identifier'] = constraint_id
            
            endpoint = route_path(API_CONSTRAINT_BY_ID, constraintId=constraint_id)
            response = self.post(endpoint, data=constraint_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'does not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise _json_as_api_error(e, ConstraintNotFoundError(f"Constraint not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidConstraintDataError(f"Invalid constraint data: {error_message}"))
                    
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, ConstraintNotFoundError(f"Constraint '{constraint_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to update constraint: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update constraint: {e}")

    def delete_constraint(self, constraint_id: str) -> Dict[str, Any]:
        """
        Delete a constraint using the /auth/constraints/{constraintId} DELETE endpoint.
        
        Args:
            constraint_id: Constraint ID to delete
        
        Returns:
            API response data with deletion result
        
        Raises:
            ConstraintNotFoundError: When constraint is not found
            ConstraintDeletionError: When constraint deletion fails due to dependencies
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_CONSTRAINT_BY_ID
        from .exceptions import ConstraintNotFoundError, ConstraintDeletionError
        
        try:
            endpoint = route_path(API_CONSTRAINT_BY_ID, constraintId=constraint_id)
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ConstraintDeletionError(f"Constraint deletion failed: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, ConstraintNotFoundError(f"Constraint '{constraint_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete constraint: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete constraint: {e}")

    def import_constraints_template(self, template_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Import constraints from a permission template using the /auth/constraintsTemplateImport POST endpoint.

        Args:
            template_data: Template import data matching ImportConstraintsTemplateRequestModel:
                - metadata: Optional template header (name, description, version); this is the
                  key the shipped template files use. ``template`` is accepted as an alternative.
                - variables: Optional list of variable definitions
                - variableValues: Dictionary of variable name -> value mappings (ROLE_NAME required)
                - constraints: List of constraint definitions

        Returns:
            API response data: success, message, constraintsCreated, constraintIds, timestamp

        Raises:
            InvalidConstraintDataError: When template data is invalid
            TemplateImportError: When template import fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_CONSTRAINTS_TEMPLATE_IMPORT
        from .exceptions import InvalidConstraintDataError, TemplateImportError

        try:
            response = self.post(API_CONSTRAINTS_TEMPLATE_IMPORT, data=template_data, include_auth=True, raise_http_errors=True)
            result = response.json()

            # Backend wraps response in "message" field for backward compatibility
            if 'message' in result and isinstance(result['message'], dict):
                return result['message']
            return result

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, InvalidConstraintDataError(f"Invalid template data: {error_message}"))
            else:
                raise _generic_api_error(e, "Failed to import constraints template: ")

        except (InvalidConstraintDataError, AuthenticationError, TemplateImportError, GlobalInfrastructureError):
            raise
        except Exception as e:
            raise APIError(f"Failed to import constraints template: {e}")

    # User Role Management API Methods

    def list_user_roles(self, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        List all user roles using the /user-roles GET endpoint.
        
        Args:
            params: Optional pagination parameters (maxItems, pageSize, startingToken)
        
        Returns:
            API response data with user roles list wrapped in message field
        
        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_USER_ROLES
        
        try:
            query_params = params or {}
            retry_config = get_retry_config()
            attempt = 0
            while True:
                try:
                    response = self.get(API_USER_ROLES, include_auth=True, params=query_params,
                                        raise_http_errors=True)
                    break
                except requests.exceptions.HTTPError as e:
                    # 503: the listing is being prepared after an upgrade; each request prepares more of
                    # it. Ask again after the server's Retry-After, a bounded number of times.
                    if e.response.status_code != 503:
                        raise
                    if attempt >= min(USER_ROLES_UNAVAILABLE_RETRIES, retry_config.max_retry_attempts):
                        raise UserRolesListingNotReadyError(
                            "The user role listing is still being prepared after an upgrade "
                            f"({attempt + 1} attempts). Run the command again in a minute.") from None
                    retry_after = None
                    try:
                        retry_after = int(e.response.headers.get('Retry-After'))
                    except (ValueError, TypeError):
                        pass
                    time.sleep(retry_config.calculate_delay(attempt, retry_after))  # nosemgrep: arbitrary-sleep
                    attempt += 1
            result = response.json()
            
            # Backend wraps response in "message" field for backward compatibility
            # Unwrap it for consistent API client behavior
            if 'message' in result and isinstance(result['message'], dict):
                return result['message']
            return result
            
        except UserRolesListingNotReadyError:
            raise
        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list user roles: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list user roles: {e}")

    def create_user_roles(self, user_role_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create new user roles using the /user-roles POST endpoint.
        
        Args:
            user_role_data: User role creation data matching CreateUserRolesRequestModel:
                - userId: User ID (required)
                - roleName: Array of role names (required)
        
        Returns:
            API response data with operation result
        
        Raises:
            UserRoleAlreadyExistsError: When user role already exists
            InvalidUserRoleDataError: When user role data is invalid
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_USER_ROLES
        from .exceptions import UserRoleAlreadyExistsError, InvalidUserRoleDataError
        
        try:
            response = self.post(API_USER_ROLES, data=user_role_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'already exist' in error_message.lower():
                    raise _json_as_api_error(e, UserRoleAlreadyExistsError(f"User role already exists: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidUserRoleDataError(f"Invalid user role data: {error_message}"))
                    
            else:
                raise _generic_api_error(e, "Failed to create user roles: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create user roles: {e}")

    def update_user_roles(self, user_role_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update user roles using the /user-roles PUT endpoint.
        
        Args:
            user_role_data: User role update data matching UpdateUserRolesRequestModel:
                - userId: User ID (required)
                - roleName: Array of role names (required)
        
        Returns:
            API response data with operation result
        
        Raises:
            UserRoleNotFoundError: When user role is not found
            InvalidUserRoleDataError: When user role data is invalid
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_USER_ROLES
        from .exceptions import UserRoleNotFoundError, InvalidUserRoleDataError
        
        try:
            response = self.put(API_USER_ROLES, data=user_role_data, include_auth=True, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                
                if 'does not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise _json_as_api_error(e, UserRoleNotFoundError(f"User role not found: {error_message}"))
                else:
                    raise _json_as_api_error(e, InvalidUserRoleDataError(f"Invalid user role data: {error_message}"))
                    
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, UserRoleNotFoundError("User role not found"))
            else:
                raise _generic_api_error(e, "Failed to update user roles: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update user roles: {e}")

    def delete_user_roles(self, user_id: str) -> Dict[str, Any]:
        """
        Delete all roles for a user using the /user-roles DELETE endpoint.
        
        Args:
            user_id: User ID whose roles should be deleted
        
        Returns:
            API response data with deletion result
        
        Raises:
            UserRoleNotFoundError: When user role is not found
            UserRoleDeletionError: When user role deletion fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_USER_ROLES
        from .exceptions import UserRoleNotFoundError, UserRoleDeletionError
        
        try:
            data = {'userId': user_id}
            response = self.delete(API_USER_ROLES, include_auth=True, json=data, raise_http_errors=True)
            return response.json()
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, UserRoleDeletionError(f"User role deletion failed: {error_message}"))
                
            elif e.response.status_code == 404:
                raise _json_as_api_error(e, UserRoleNotFoundError(f"User roles for '{user_id}' not found"))
            else:
                raise _generic_api_error(e, "Failed to delete user roles: ")
                
        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete user roles: {e}")

    # API Key Management API Methods

    @staticmethod
    def _api_key_pagination_params(max_items: Optional[int] = None,
                                   page_size: Optional[int] = None,
                                   starting_token: Optional[str] = None) -> Dict[str, Any]:
        """Pagination query parameters for an API key listing, omitting the ones not asked for.

        All three are optional on the wire — the handler fills its own defaults (maxItems 3000,
        pageSize 1000) — so an omitted option leaves the deployment's default in force rather
        than pinning a CLI-side one.
        """
        params: Dict[str, Any] = {}
        if max_items is not None:
            params['maxItems'] = max_items
        if page_size is not None:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token
        return params

    def list_api_keys(self, max_items: Optional[int] = None, page_size: Optional[int] = None,
                      starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        List all API keys using the /auth/api-keys GET endpoint.

        Args:
            max_items: Maximum number of API keys in this response (optional)
            page_size: API keys read per DynamoDB page (optional)
            starting_token: Pagination token from a prior response's NextToken (optional)

        Returns:
            API response data with API keys list: {"Items": [...], "NextToken": "...",
            "truncated": true}. NextToken and truncated appear only when keys remain.

        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        params = self._api_key_pagination_params(max_items, page_size, starting_token)

        try:
            response = self.get(API_AUTH_API_KEYS, include_auth=True, params=params, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list API keys: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list API keys: {e}")

    def get_api_key(self, api_key_id: str) -> Dict[str, Any]:
        """
        Get a single API key using the /auth/api-keys/{apiKeyId} GET endpoint.

        Args:
            api_key_id: ID of the API key (a UUID)

        Returns:
            API response data with the API key record. The stored hash is never returned, and
            neither is the key value — that is shown only once, at creation.

        Raises:
            ApiKeyNotFoundError: When the API key is not found
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import ApiKeyNotFoundError

        endpoint = route_path(API_AUTH_API_KEY, apiKeyId=api_key_id)

        try:
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ApiKeyNotFoundError(f"API key '{api_key_id}' not found")

            elif e.response.status_code == 400:
                # A missing key is answered with 400, not 404: the handler reports it through
                # general_error so it cannot be told apart from a rejected apiKeyId by status alone.
                error_message = _api_error_message(e.response, str(e))
                if 'not found' in error_message.lower():
                    raise ApiKeyNotFoundError(f"API key '{api_key_id}' not found")
                raise APIError(f"Invalid request (400): {error_message}")

            else:
                raise _generic_api_error(e, "Failed to get API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get API key: {e}")

    def create_api_key(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new API key using the /auth/api-keys POST endpoint.

        Args:
            data: API key creation data:
                - apiKeyName: Name for the key (required)
                - userId: VAMS user ID this key acts as (required)
                - description: Optional description
                - expiresAt: Optional expiration date in ISO 8601 format

        Returns:
            API response data including the generated API key (shown only once)

        Raises:
            ApiKeyCreationError: When API key creation fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import ApiKeyCreationError

        try:
            response = self.post(API_AUTH_API_KEYS, data=data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ApiKeyCreationError(f"API key creation failed: {error_message}"))

            else:
                raise _generic_api_error(e, "Failed to create API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create API key: {e}")

    def update_api_key(self, api_key_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an API key using the /auth/api-keys/{apiKeyId} PUT endpoint.

        Args:
            api_key_id: ID of the API key to update
            data: Update data:
                - description: Optional new description
                - expiresAt: Optional new expiration date

        Returns:
            API response data with updated API key details

        Raises:
            ApiKeyNotFoundError: When API key is not found
            ApiKeyUpdateError: When API key update fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import ApiKeyNotFoundError, ApiKeyUpdateError

        endpoint = route_path(API_AUTH_API_KEY, apiKeyId=api_key_id)

        try:
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, ApiKeyNotFoundError(f"API key '{api_key_id}' not found"))

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ApiKeyUpdateError(f"API key update failed: {error_message}"))

            else:
                raise _generic_api_error(e, "Failed to update API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update API key: {e}")

    def delete_api_key(self, api_key_id: str) -> Dict[str, Any]:
        """
        Delete an API key using the /auth/api-keys/{apiKeyId} DELETE endpoint.

        Args:
            api_key_id: ID of the API key to delete

        Returns:
            API response data with deletion result

        Raises:
            ApiKeyNotFoundError: When API key is not found
            ApiKeyDeletionError: When API key deletion fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import ApiKeyNotFoundError, ApiKeyDeletionError

        endpoint = route_path(API_AUTH_API_KEY, apiKeyId=api_key_id)

        try:
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, ApiKeyNotFoundError(f"API key '{api_key_id}' not found"))

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ApiKeyDeletionError(f"API key deletion failed: {error_message}"))

            else:
                raise _generic_api_error(e, "Failed to delete API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete API key: {e}")

    def list_user_api_keys(self, max_items: Optional[int] = None,
                           page_size: Optional[int] = None,
                           starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        List the current user's own API keys using the /auth/user/api-keys GET endpoint.

        Args:
            max_items: Maximum number of API keys in this response (optional)
            page_size: API keys read per DynamoDB page (optional)
            starting_token: Pagination token from a prior response's NextToken (optional)

        Returns:
            API response data with the user's API keys list: {"Items": [...],
            "NextToken": "...", "truncated": true}. NextToken and truncated appear only when
            keys remain.

        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_USER_API_KEYS

        params = self._api_key_pagination_params(max_items, page_size, starting_token)

        try:
            response = self.get(API_AUTH_USER_API_KEYS, include_auth=True, params=params, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list user API keys: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list user API keys: {e}")

    def get_user_api_key(self, api_key_id: str) -> Dict[str, Any]:
        """
        Get one of the current user's own API keys using the
        /auth/user/api-keys/{apiKeyId} GET endpoint.

        A key owned by another user is reported as not found, so the user scope never reveals
        that it exists.

        Args:
            api_key_id: ID of the API key (a UUID, owned by the current user)

        Returns:
            API response data with the API key record

        Raises:
            ApiKeyNotFoundError: When the API key is not found or not owned by the user
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_USER_API_KEY
        from .exceptions import ApiKeyNotFoundError

        endpoint = route_path(API_AUTH_USER_API_KEY, apiKeyId=api_key_id)

        try:
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise ApiKeyNotFoundError(f"API key '{api_key_id}' not found")

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'not found' in error_message.lower():
                    raise ApiKeyNotFoundError(f"API key '{api_key_id}' not found")
                raise APIError(f"Invalid request (400): {error_message}")

            else:
                raise _generic_api_error(e, "Failed to get user API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get user API key: {e}")

    def create_user_api_key(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a self-service API key for the current user using the
        /auth/user/api-keys POST endpoint. The key is always tied to the
        authenticated user and requires an expiration date no more than 365
        days from creation.

        Args:
            data: API key creation data:
                - apiKeyName: Name for the key (required)
                - description: Description (required)
                - expiresAt: Expiration date in ISO 8601 format (required, max 365 days out)

        Returns:
            API response data including the generated API key (shown only once)

        Raises:
            ApiKeyCreationError: When API key creation fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_USER_API_KEYS
        from .exceptions import ApiKeyCreationError

        try:
            response = self.post(API_AUTH_USER_API_KEYS, data=data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ApiKeyCreationError(f"API key creation failed: {error_message}"))

            else:
                raise _generic_api_error(e, "Failed to create user API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create user API key: {e}")

    def update_user_api_key(self, api_key_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update one of the current user's own API keys using the
        /auth/user/api-keys/{apiKeyId} PUT endpoint. The expiration cannot be
        cleared and cannot exceed 365 days from the key's original creation.

        Args:
            api_key_id: ID of the API key to update (must be owned by the current user)
            data: Update data:
                - description: Optional new description
                - expiresAt: Optional new expiration date (within the 365-day window)
                - isActive: Optional 'true'/'false'

        Returns:
            API response data with updated API key details

        Raises:
            ApiKeyNotFoundError: When the API key is not found or not owned by the user
            ApiKeyUpdateError: When API key update fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_USER_API_KEY
        from .exceptions import ApiKeyNotFoundError, ApiKeyUpdateError

        endpoint = route_path(API_AUTH_USER_API_KEY, apiKeyId=api_key_id)

        try:
            response = self.put(endpoint, data=data, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, ApiKeyNotFoundError(f"API key '{api_key_id}' not found"))

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ApiKeyUpdateError(f"API key update failed: {error_message}"))

            else:
                raise _generic_api_error(e, "Failed to update user API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update user API key: {e}")

    def delete_user_api_key(self, api_key_id: str) -> Dict[str, Any]:
        """
        Delete one of the current user's own API keys using the
        /auth/user/api-keys/{apiKeyId} DELETE endpoint.

        Args:
            api_key_id: ID of the API key to delete (must be owned by the current user)

        Returns:
            API response data with deletion result

        Raises:
            ApiKeyNotFoundError: When the API key is not found or not owned by the user
            ApiKeyDeletionError: When API key deletion fails
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from ..constants import API_AUTH_USER_API_KEY
        from .exceptions import ApiKeyNotFoundError, ApiKeyDeletionError

        endpoint = route_path(API_AUTH_USER_API_KEY, apiKeyId=api_key_id)

        try:
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise _json_as_api_error(e, ApiKeyNotFoundError(f"API key '{api_key_id}' not found"))

            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise _json_as_api_error(e, ApiKeyDeletionError(f"API key deletion failed: {error_message}"))

            else:
                raise _generic_api_error(e, "Failed to delete user API key: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete user API key: {e}")

    # ------------------------------------------------------------------
    # Comments API Methods
    # ------------------------------------------------------------------
    # Every comment route answers with the legacy {"message": ...} envelope, and what sits under
    # it differs by verb: a LIST of comments for the two listing routes, a single comment object
    # (or {} when there is none) for the single-comment GET, and a status string for POST, PUT and
    # DELETE. These methods return the body with the envelope intact so a caller can tell those
    # apart; get_comment is the one exception, because an absent comment is otherwise a 200.

    @staticmethod
    def _comment_pagination_params(max_items: Optional[int] = None, page_size: Optional[int] = None,
                                   starting_token: Optional[str] = None) -> Dict[str, Any]:
        """Pagination query parameters for a comment listing, omitting the ones not asked for.

        All three are optional on the wire — the handler fills its own defaults — so an omitted
        option leaves the deployment's default in force rather than pinning a CLI-side one.
        """
        params: Dict[str, Any] = {}
        if max_items is not None:
            params['maxItems'] = max_items
        if page_size is not None:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token
        return params

    def list_asset_comments(self, database_id: str, asset_id: str, max_items: Optional[int] = None,
                            page_size: Optional[int] = None,
                            starting_token: Optional[str] = None,
                            show_archived: bool = False,
                            asset_version_id: Optional[str] = None) -> Dict[str, Any]:
        """
        List the comments on an asset using the /comments/database/{databaseId}/assets/{assetId}
        GET endpoint, optionally only those on one asset version.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID
            max_items: Maximum number of comments to return (optional)
            page_size: Comments per page (optional)
            starting_token: Pagination token (optional)
            show_archived: Also find an archived asset
            asset_version_id: Only the comments on this asset version (optional query filter)

        Returns:
            API response data: {"message": [comments]}. The route bounds the read with the
            pagination parameters but returns no NextToken, so the token cannot be followed.

        Raises:
            AssetNotFoundError: When the database holds no such asset
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        endpoint = route_path(API_COMMENTS_ASSET, databaseId=database_id, assetId=asset_id)
        params = self._comment_pagination_params(max_items, page_size, starting_token)
        if show_archived:
            # Also find an archived asset
            params['showArchived'] = 'true'
        if asset_version_id:
            params['assetVersionId'] = asset_version_id

        try:
            response = self.get(
                endpoint, include_auth=True, raise_http_errors=True, params=params)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
            else:
                raise _generic_api_error(e, "Failed to list comments: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list comments: {e}")

    def list_asset_version_comments(self, database_id: str, asset_id: str, asset_version_id: str,
                                    max_items: Optional[int] = None,
                                    page_size: Optional[int] = None,
                                    starting_token: Optional[str] = None,
                                    show_archived: bool = False) -> Dict[str, Any]:
        """
        List the comments on one version of an asset: the asset's comment listing filtered by
        the assetVersionId query parameter.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID
            asset_version_id: Asset version ID
            max_items: Maximum number of comments to return (optional)
            page_size: Comments per page (optional)
            starting_token: Pagination token (optional)
            show_archived: Also find an archived asset

        Returns:
            API response data: {"message": [comments]}

        Raises:
            AssetNotFoundError: When the database holds no such asset
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        return self.list_asset_comments(
            database_id, asset_id, max_items=max_items, page_size=page_size,
            starting_token=starting_token, show_archived=show_archived,
            asset_version_id=asset_version_id)

    def get_comment(self, database_id: str, asset_id: str, comment_id: str) -> Dict[str, Any]:
        """
        Get a single comment using the
        /comments/database/{databaseId}/assets/{assetId}/{commentId} GET endpoint.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID
            comment_id: Comment ID

        Returns:
            API response data: {"message": {comment}}

        Raises:
            CommentNotFoundError: When no such comment exists. The endpoint answers 200 with an
                empty object rather than a 404, so the emptiness is what identifies it.
            InvalidCommentDataError: When the request is rejected
            AssetNotFoundError: When the database holds no such asset
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import CommentNotFoundError, InvalidCommentDataError

        endpoint = route_path(API_COMMENTS_ASSET_COMMENT, databaseId=database_id, assetId=asset_id,
                              commentId=comment_id)

        try:
            response = self.get(endpoint, include_auth=True, raise_http_errors=True)
            body = response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidCommentDataError(f"Comment could not be read: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to get comment: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to get comment: {e}")

        if isinstance(body, dict) and not body.get('message'):
            raise CommentNotFoundError(f"Comment '{comment_id}' not found")
        return body

    def add_comment(self, database_id: str, asset_id: str, asset_version_id: str,
                    comment_body: str) -> Dict[str, Any]:
        """
        Add a comment using the /comments/database/{databaseId}/assets/{assetId} POST endpoint.

        The endpoint generates the comment's ID and returns it.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID
            asset_version_id: Asset version ID the comment is about
            comment_body: Comment text

        Returns:
            API response data: {"message": "Succeeded", "commentId": "<generated id>"}

        Raises:
            InvalidCommentDataError: When the request is rejected, including a comment body over
                the endpoint's length limit
            AssetNotFoundError: When the database holds no such asset
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidCommentDataError

        endpoint = route_path(API_COMMENTS_ASSET, databaseId=database_id, assetId=asset_id)

        try:
            response = self.post(
                endpoint, data={'commentBody': comment_body, 'assetVersionId': asset_version_id},
                include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{asset_id}' not found in database '{database_id}'")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidCommentDataError(f"Comment could not be added: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to add comment: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to add comment: {e}")

    def update_comment(self, database_id: str, asset_id: str, comment_id: str,
                       comment_body: str) -> Dict[str, Any]:
        """
        Replace a comment's text using the
        /comments/database/{databaseId}/assets/{assetId}/{commentId} PUT endpoint.

        Only the comment's creator may edit it; the endpoint answers 403 otherwise.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID
            comment_id: Comment ID
            comment_body: New comment text

        Returns:
            API response data: {"message": "Succeeded"}

        Raises:
            CommentNotFoundError: When no such comment exists
            InvalidCommentDataError: When the request is rejected
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import CommentNotFoundError, InvalidCommentDataError

        endpoint = route_path(API_COMMENTS_ASSET_COMMENT, databaseId=database_id, assetId=asset_id,
                              commentId=comment_id)

        try:
            response = self.put(endpoint, data={'commentBody': comment_body},
                                include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                # The endpoint reports both a missing comment ("Record not found") and a missing
                # asset ("Asset not found") as 404, so its message is carried through.
                error_message = _api_error_message(e.response, str(e))
                raise CommentNotFoundError(f"Comment could not be updated: {error_message}")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidCommentDataError(f"Comment could not be updated: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to update comment: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update comment: {e}")

    def delete_comment(self, database_id: str, asset_id: str, comment_id: str) -> Dict[str, Any]:
        """
        Delete a comment using the
        /comments/database/{databaseId}/assets/{assetId}/{commentId} DELETE endpoint.

        The comment is soft-deleted: the record moves to a '#deleted' partition rather than being
        removed. Only the comment's creator may delete it; the endpoint answers 403 otherwise.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID
            comment_id: Comment ID

        Returns:
            API response data: {"message": "Comment deleted"}

        Raises:
            CommentNotFoundError: When no such comment exists
            InvalidCommentDataError: When the request is rejected
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import CommentNotFoundError, InvalidCommentDataError

        endpoint = route_path(API_COMMENTS_ASSET_COMMENT, databaseId=database_id, assetId=asset_id,
                              commentId=comment_id)

        try:
            response = self.delete(endpoint, include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                error_message = _api_error_message(e.response, str(e))
                raise CommentNotFoundError(f"Comment could not be deleted: {error_message}")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidCommentDataError(f"Comment could not be deleted: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to delete comment: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete comment: {e}")

    # ------------------------------------------------------------------
    # Subscription API Methods
    # ------------------------------------------------------------------
    # A subscription is keyed on (eventName, entityName, databaseId, entityId) and carries a
    # subscribers list. Every route acts only for the signed-in user: GET /subscriptions lists the
    # caller's own entries, POST /subscriptions adds the caller and /unsubscribe removes the caller
    # (each takes exactly one subscriber, the caller's own user ID), and PUT and DELETE
    # /subscriptions answer 403 for every caller. All answer with the {"message": ...} envelope.

    def list_subscriptions(self, max_items: Optional[int] = None, page_size: Optional[int] = None,
                           starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        List subscriptions using the /subscriptions GET endpoint.

        Args:
            max_items: Maximum number of subscriptions to return (optional)
            page_size: Subscriptions per page (optional)
            starting_token: Pagination token (optional)

        Returns:
            API response data: {"message": {"Items": [...], "NextToken": "..."}}. Each item is one
            of the caller's own entries and carries eventName, entityName, entityId, subscribers
            (the caller's user ID alone), entityValue and databaseId.

        Raises:
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        params: Dict[str, Any] = {}
        if max_items is not None:
            params['maxItems'] = max_items
        if page_size is not None:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token

        try:
            response = self.get(API_SUBSCRIPTIONS, include_auth=True, params=params,
                                raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            raise _generic_api_error(e, "Failed to list subscriptions: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to list subscriptions: {e}")

    @staticmethod
    def _subscription_body(event_name: str, entity_name: str, database_id: str, entity_id: str,
                           subscribers: List[str]) -> Dict[str, Any]:
        """The request body every /subscriptions and /unsubscribe write takes.

        All five keys are required on the writes the API accepts (POST /subscriptions and DELETE
        /unsubscribe); the endpoint rejects a body missing any one. An asset is identified by its
        database and asset id, so databaseId names the entity's database.
        """
        return {
            'eventName': event_name,
            'entityName': entity_name,
            'databaseId': database_id,
            'entityId': entity_id,
            'subscribers': list(subscribers),
        }

    def create_subscription(self, event_name: str, entity_name: str, database_id: str, entity_id: str,
                            subscribers: List[str]) -> Dict[str, Any]:
        """
        Subscribe the signed-in user to an entity's events using the /subscriptions POST endpoint.

        Args:
            event_name: Event to subscribe to (the API accepts 'Asset Version Change')
            entity_name: Entity type (the API accepts 'Asset')
            database_id: Database ID of the entity's asset
            entity_id: ID of the entity — the assetId for an Asset subscription
            subscribers: Exactly one value, the caller's own user ID (the API answers 400 for more
                than one and 403 for anyone else). It is resolved to the e-mail on the user's
                profile, falling back to the user ID when it is itself an e-mail address.

        Returns:
            API response data: {"message": "success"}

        Raises:
            SubscriptionAlreadyExistsError: When a listed subscriber is already subscribed
            InvalidSubscriptionDataError: When the request is rejected
            AssetNotFoundError: When the entity's asset cannot be resolved
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidSubscriptionDataError, SubscriptionAlreadyExistsError

        try:
            response = self.post(
                API_SUBSCRIPTIONS,
                data=self._subscription_body(event_name, entity_name, database_id, entity_id, subscribers),
                include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{entity_id}' not found")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'already exists' in error_message.lower():
                    raise SubscriptionAlreadyExistsError(error_message)
                raise InvalidSubscriptionDataError(
                    f"Subscription could not be created: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to create subscription: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to create subscription: {e}")

    def update_subscription(self, event_name: str, entity_name: str, database_id: str, entity_id: str,
                            subscribers: List[str]) -> Dict[str, Any]:
        """
        Call the /subscriptions PUT endpoint, which answers 403 for every caller: a subscriber list
        is never replaced. Each user subscribes (create_subscription) and unsubscribes
        (unsubscribe) only themselves.

        Args:
            event_name: Event the subscription is for
            entity_name: Entity type
            database_id: Database ID of the entity's asset
            entity_id: ID of the entity
            subscribers: The complete new list of VAMS user IDs

        Returns:
            API response data: {"message": "success"}

        Raises:
            SubscriptionNotFoundError: When no subscription exists for the event and entity
            InvalidSubscriptionDataError: When the request is rejected
            AssetNotFoundError: When the entity's asset cannot be resolved
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidSubscriptionDataError, SubscriptionNotFoundError

        try:
            response = self.put(
                API_SUBSCRIPTIONS,
                data=self._subscription_body(event_name, entity_name, database_id, entity_id, subscribers),
                include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{entity_id}' not found")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise SubscriptionNotFoundError(error_message)
                raise InvalidSubscriptionDataError(
                    f"Subscription could not be updated: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to update subscription: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to update subscription: {e}")

    def delete_subscription(self, event_name: str, entity_name: str, database_id: str, entity_id: str,
                            subscribers: List[str]) -> Dict[str, Any]:
        """
        Call the /subscriptions DELETE endpoint, which answers 403 for every caller: a
        subscription is never deleted as a whole. Use unsubscribe to remove your own entry.

        Args:
            event_name: Event the subscription is for
            entity_name: Entity type
            database_id: Database ID of the entity's asset
            entity_id: ID of the entity
            subscribers: Sent in the body as the endpoint's request shape defines it

        Returns:
            API response data: {"message": "success"}

        Raises:
            SubscriptionNotFoundError: When no subscription exists for the event and entity
            InvalidSubscriptionDataError: When the request is rejected
            AssetNotFoundError: When the entity's asset cannot be resolved
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidSubscriptionDataError, SubscriptionNotFoundError

        try:
            response = self.delete(
                API_SUBSCRIPTIONS,
                include_auth=True, raise_http_errors=True,
                json=self._subscription_body(event_name, entity_name, database_id, entity_id, subscribers))
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{entity_id}' not found")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise SubscriptionNotFoundError(error_message)
                raise InvalidSubscriptionDataError(
                    f"Subscription could not be deleted: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to delete subscription: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to delete subscription: {e}")

    def unsubscribe(self, event_name: str, entity_name: str, database_id: str, entity_id: str,
                    subscriber: str) -> Dict[str, Any]:
        """
        Remove the signed-in user's own entry from a subscription using the /unsubscribe DELETE
        endpoint. The subscription itself stays, with the remaining subscribers.

        Args:
            event_name: Event the subscription is for
            entity_name: Entity type
            database_id: Database ID of the entity's asset
            entity_id: ID of the entity
            subscriber: The caller's own user ID; the API answers 403 for anyone else. The
                endpoint takes exactly one subscriber, so this is a single value rather than a list.

        Returns:
            API response data: {"message": "success"}

        Raises:
            SubscriptionNotFoundError: When no subscription record exists for the event and entity
            InvalidSubscriptionDataError: When the request is rejected
            AssetNotFoundError: When the entity's asset cannot be resolved
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidSubscriptionDataError, SubscriptionNotFoundError

        try:
            response = self.delete(
                API_UNSUBSCRIBE,
                include_auth=True, raise_http_errors=True,
                json=self._subscription_body(event_name, entity_name, database_id, entity_id, [subscriber]))
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{entity_id}' not found")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                if 'not exist' in error_message.lower() or 'not found' in error_message.lower():
                    raise SubscriptionNotFoundError(error_message)
                raise InvalidSubscriptionDataError(f"Unsubscribe failed: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to unsubscribe: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to unsubscribe: {e}")

    def check_subscription(self, database_id: str, asset_id: str, user_id: str) -> Dict[str, Any]:
        """
        Check whether a user is subscribed to an asset's version changes using the
        /check-subscription POST endpoint.

        The endpoint fixes the event and entity itself ('Asset Version Change' on 'Asset'), so
        neither is a parameter here.

        Args:
            database_id: Database ID of the asset
            asset_id: Asset ID to check
            user_id: VAMS user ID to look for among the subscribers

        Returns:
            API response data: {"message": "success"} when subscribed, or
            {"message": "Subscription doesn't exists."} when not. Both are 200 responses, so the
            answer is the message rather than the status.

        Raises:
            InvalidSubscriptionDataError: When the request is rejected
            AssetNotFoundError: When the asset cannot be resolved
            AuthenticationError: When authentication fails
            APIError: When API call fails
        """
        from .exceptions import InvalidSubscriptionDataError

        try:
            response = self.post(
                API_CHECK_SUBSCRIPTION,
                data={'databaseId': database_id, 'assetId': asset_id, 'userId': user_id},
                include_auth=True, raise_http_errors=True)
            return response.json()

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                raise AssetNotFoundError(f"Asset '{asset_id}' not found")
            elif e.response.status_code == 400:
                error_message = _api_error_message(e.response, str(e))
                raise InvalidSubscriptionDataError(
                    f"Subscription check failed: {error_message}")
            else:
                raise _generic_api_error(e, "Failed to check subscription: ")

        except GlobalInfrastructureError:
            raise

        except Exception as e:
            raise APIError(f"Failed to check subscription: {e}")

    # Compliance API Methods

    # Every compliance handler answers a rejected request with a 400 whose `message` names the cause,
    # and reserves 404 for a schema or cascade that does not exist. One mapper classifies the message
    # so each method stays a single call; `action` is the verb phrase the surfaced error begins with.

    @staticmethod
    def _compliance_not_found_error(message: str):
        """The domain exception for a "not found" message, chosen by the entity it names.

        Every handler message leads with the entity word ("Schema 'x' not found", "Asset db:a not
        found", "Database 'x' not found", "Cascade not found or not in pending_approval state"), so
        the leading word is tried first; the contains pass is the fallback for any other wording.
        Asset is tried before database in that pass because an asset message quotes
        `databaseId:assetId`.
        """
        lowered = message.lower()
        by_entity = (
            ('schema', ComplianceSchemaNotFoundError),
            ('cascade', ComplianceCascadeNotFoundError),
            ('asset', AssetNotFoundError),
            ('database', DatabaseNotFoundError),
        )
        for entity, exception_class in by_entity:
            if lowered.startswith(entity):
                return exception_class(message)
        for entity, exception_class in by_entity:
            if entity in lowered:
                return exception_class(message)
        return InvalidComplianceDataError(message)

    def _compliance_request(self, method: str, endpoint: str, action: str,
                            body: Optional[Dict[str, Any]] = None,
                            params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Call a compliance route and map its errors onto the compliance exception family.

        A POST or PUT always carries a JSON body, an empty object when the route takes no fields:
        the handlers parse `event["body"]` unconditionally, so a request without one fails inside
        the handler rather than being rejected with a message.

        Raises:
            ComplianceSchemaNotFoundError / ComplianceCascadeNotFoundError / AssetNotFoundError /
                DatabaseNotFoundError: When the handler reports the named entity as not found
            InvalidComplianceDataError: When the handler rejects the request (400)
            AuthenticationError: When authentication fails
            APIError: When the API call fails for any other reason
        """
        verb = {'GET': self.get, 'POST': self.post, 'PUT': self.put, 'DELETE': self.delete}[method]
        kwargs: Dict[str, Any] = {}
        if method in ('POST', 'PUT'):
            kwargs['json'] = body if body is not None else {}
        if params:
            kwargs['params'] = params
        # The endpoint arrives built with route_path, so each id is one path segment and reaches the
        # API as typed (a deleted database's `<id>#deleted` included).

        try:
            response = verb(endpoint, include_auth=True, raise_http_errors=True, **kwargs)
            return response.json()

        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            error_message = _api_error_message(e.response, str(e))
            if status == 404 or (status == 400 and 'not found' in error_message.lower()):
                raise self._compliance_not_found_error(error_message)
            if status == 400:
                raise InvalidComplianceDataError(f"{action} failed: {error_message}")
            raise APIError(f"{action} failed: {error_message}")

        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"{action} failed: {e}")

    # ---- Schemas ------------------------------------------------------

    def list_compliance_schemas(self, database_id: Optional[str] = None,
                                max_items: Optional[int] = None,
                                starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        List one page of compliance schemas using the /compliance/schemas GET endpoint.

        Args:
            database_id: When given, only schemas scoped to this database plus GLOBAL schemas are
                returned; otherwise every schema the caller may read.
            max_items: Schemas per page (1-200; the handler applies 100 when omitted)
            starting_token: The NextToken of a previous page

        Returns:
            API response data: {"schemas": [...], "NextToken"?: str, "createScopes"?: [...]} — the
            latest version of each schema, in schemaName order. `NextToken` is present while more
            schemas remain; a page can be short, or empty, while it is (rows the caller may not
            read are left out). `createScopes` is on every page of a listing without database_id.

        Raises:
            InvalidComplianceDataError: When max_items or the pagination token is rejected
        """
        params = dict(self._compliance_page_params(max_items, starting_token) or {})
        if database_id:
            params['databaseId'] = database_id
        return self._compliance_request(
            'GET', API_COMPLIANCE_SCHEMAS, "Listing compliance schemas", params=params or None)

    def get_compliance_schema(self, schema_name: str) -> Dict[str, Any]:
        """
        Get the latest version of a compliance schema using the
        /compliance/schemas/{schemaName} GET endpoint.

        Returns:
            API response data: {schemaName, databaseId, description, schemaBody, version, createdAt}

        Raises:
            ComplianceSchemaNotFoundError: When the schema does not exist
        """
        endpoint = route_path(API_COMPLIANCE_SCHEMA_BY_NAME, schemaName=schema_name)
        return self._compliance_request(
            'GET', endpoint, f"Getting compliance schema '{schema_name}'")

    def create_compliance_schema(self, schema_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Register a compliance schema using the /compliance/schemas POST endpoint.

        Args:
            schema_data: Schema definition:
                - schemaName: Schema name (required; ID-pattern, 3-63 characters)
                - schemaBody: The schema document (required) — a vams-rules-v1 document
                  ({"schemaFormat": "vams-rules-v1", "rules": {...}}); any other body is
                  rejected. A pipeline rule's `inputFiles` selects which of the asset's files the
                  workflow receives (mode matching, wholeAsset or explicit)
                - databaseId: Database the schema is scoped to, or 'GLOBAL' (defaults to GLOBAL)
                - description: Free text

        Returns:
            API response data: {message, schemaName, databaseId, internalVersion, warnings}.
            `warnings` (a list, empty when nothing applies) names pipeline rules of the body that
            share a workflow: they run one after another on an asset when the workflow restricts
            concurrency. The save succeeded whatever it holds.

        Raises:
            DatabaseNotFoundError: When the scoping database does not exist
            InvalidComplianceDataError: When the schema body or fields are rejected, or databaseId
                names a database while an existing schema of that name is bound (database binding
                or asset override) in another database; GLOBAL is not refused for that reason
        """
        return self._compliance_request(
            'POST', API_COMPLIANCE_SCHEMAS, "Compliance schema registration", body=schema_data)

    def update_compliance_schema(self, schema_name: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Write a new version of a compliance schema using the /compliance/schemas/{schemaName}
        PUT endpoint.

        Args:
            schema_name: Schema to update
            update_data: Fields to change; any of schemaBody, description, databaseId. An omitted
                databaseId keeps the schema's current scope.

        Returns:
            API response data: {message, schemaName, databaseId, internalVersion, warnings}
            (`warnings` as for create_compliance_schema)

        Raises:
            ComplianceSchemaNotFoundError: When the schema does not exist
            InvalidComplianceDataError: When the new body is rejected, the schema is a system
                schema that cannot be modified, or databaseId names a database while the schema is
                bound (database binding or asset override) in another database; moving it to
                GLOBAL is not refused for that reason
        """
        endpoint = route_path(API_COMPLIANCE_SCHEMA_BY_NAME, schemaName=schema_name)
        return self._compliance_request(
            'PUT', endpoint, f"Compliance schema '{schema_name}' update", body=dict(update_data))

    def delete_compliance_schema(self, schema_name: str) -> Dict[str, Any]:
        """
        Remove an unbound compliance schema using the /compliance/schemas/{schemaName} DELETE
        endpoint. Every version of the schema is removed.

        Returns:
            API response data: the standard success envelope

        Raises:
            ComplianceSchemaNotFoundError: When the schema does not exist
            InvalidComplianceDataError: When the schema is still bound to a database or an asset
        """
        endpoint = route_path(API_COMPLIANCE_SCHEMA_BY_NAME, schemaName=schema_name)
        return self._compliance_request(
            'DELETE', endpoint, f"Compliance schema '{schema_name}' deletion")

    @staticmethod
    def _compliance_page_params(max_items: Optional[int],
                                starting_token: Optional[str]) -> Optional[Dict[str, Any]]:
        """`maxItems` / `startingToken` query parameters, or None when neither is set."""
        params: Dict[str, Any] = {}
        if max_items is not None:
            params['maxItems'] = max_items
        if starting_token:
            params['startingToken'] = starting_token
        return params or None

    # ---- Bindings -----------------------------------------------------

    def get_compliance_bindings(self, database_id: str, max_items: Optional[int] = None,
                                starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Read a database's compliance schema binding and one page of its asset-level overrides
        using the /compliance/bind/{databaseId} GET endpoint.

        Args:
            max_items: Overrides per page; the handler applies DEFAULT_COMPLIANCE_LIST_PAGE_SIZE
                when omitted and clamps larger values to MAX_COMPLIANCE_LIST_PAGE_SIZE
            starting_token: The NextToken of a previous page

        Returns:
            API response data: {databaseId, databaseSchema, complianceAutoEval,
            assetOverrides: [{assetId, schemaName, complianceState}] (one page),
            assetOverrideCount (the total across every page), "NextToken"?: str,
            applyStatus, apply: the last binding change applied in the background (status,
            operation, counts, startedAt, lastProgressAt, finishedAt) or None}

        Raises:
            DatabaseNotFoundError: When the database does not exist
            InvalidComplianceDataError: When the pagination token is malformed
        """
        endpoint = route_path(API_COMPLIANCE_BIND_DATABASE, databaseId=database_id)
        return self._compliance_request(
            'GET', endpoint, f"Getting compliance bindings for '{database_id}'",
            params=self._compliance_page_params(max_items, starting_token))

    def bind_compliance_schema(self, database_id: str, schema_name: str,
                               asset_id: Optional[str] = None,
                               auto_eval: Optional[bool] = None) -> Dict[str, Any]:
        """
        Bind a compliance schema to a database (PUT /compliance/bind/{databaseId}) or, when
        `asset_id` is given, to one asset as an override of the database binding
        (PUT /compliance/bind/{databaseId}/{assetId}).

        Args:
            database_id: Database to bind, or the asset's database
            schema_name: A GLOBAL schema or one scoped to this database
            asset_id: Bind this asset instead of the database
            auto_eval: Whether assets in the database are re-evaluated automatically
                (database binding only; the asset route does not read it)

        Returns:
            API response data — database (HTTP 202, applied in the background): {message,
            schemaName, databaseId, complianceAutoEval, changed, applyStatus, applyId, assetCount,
            apply}; the schema already bound: {message, changed: False, ...counts 0}; asset:
            {message, databaseId, assetId, schemaName, schemaSource}

        Raises:
            ComplianceSchemaNotFoundError: When the schema does not exist
            DatabaseNotFoundError: When the database does not exist
            InvalidComplianceDataError: When the schema is not visible to the database
        """
        body: Dict[str, Any] = {'schemaName': schema_name}
        if asset_id:
            endpoint = route_path(API_COMPLIANCE_BIND_ASSET, databaseId=database_id, assetId=asset_id)
            action = f"Binding schema '{schema_name}' to asset '{asset_id}'"
        else:
            endpoint = route_path(API_COMPLIANCE_BIND_DATABASE, databaseId=database_id)
            action = f"Binding schema '{schema_name}' to database '{database_id}'"
            if auto_eval is not None:
                body['complianceAutoEval'] = auto_eval
        return self._compliance_request('PUT', endpoint, action, body=body)

    def unbind_compliance_schema(self, database_id: str,
                                 asset_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Remove a database's compliance schema binding (DELETE /compliance/bind/{databaseId}) or,
        when `asset_id` is given, an asset's override so it falls back to the database binding
        (DELETE /compliance/bind/{databaseId}/{assetId}).

        Returns:
            API response data — database (HTTP 202, applied in the background): {message,
            databaseId, previousSchema, changed, applyStatus, applyId, assetCount, apply}; asset:
            {message, databaseId, assetId, fallbackSchema, schemaSource}. Both routes answer 200
            when there was nothing to remove.

        Raises:
            DatabaseNotFoundError: When the database does not exist
        """
        if asset_id:
            endpoint = route_path(API_COMPLIANCE_BIND_ASSET, databaseId=database_id, assetId=asset_id)
            action = f"Removing the schema override from asset '{asset_id}'"
        else:
            endpoint = route_path(API_COMPLIANCE_BIND_DATABASE, databaseId=database_id)
            action = f"Removing the schema binding from database '{database_id}'"
        return self._compliance_request('DELETE', endpoint, action)

    # ---- Evaluation and state -----------------------------------------

    def evaluate_asset_compliance(self, database_id: str, asset_id: str,
                                  schema_name: Optional[str] = None) -> Dict[str, Any]:
        """
        Evaluate an asset using the /compliance/evaluate/{databaseId}/{assetId} POST endpoint.

        Args:
            schema_name: Schema to evaluate against; defaults to the asset's bound schema. The
                caller needs read access to it, and it must be GLOBAL or available to the asset's
                database.

        Returns:
            API response data: {message, evaluationId, schemaName, verdict, complianceState,
            ruleResults, pipelineRulesPending, pipelineRulesWaiting, dryRun: False}. The metadata
            and relationship rules run synchronously; each pipeline rule launches a workflow
            execution and is counted in pipelineRulesPending. A pipeline rule whose workflow's
            concurrency lock another execution holds waits for it to end and then launches; it is
            counted in pipelineRulesWaiting as well. While the asset holds an active exception
            against the schema evaluated, a failing verdict leaves complianceState `exception`
            rather than quarantining the asset.

            Naming a schema other than the asset's bound one is a dry run: {message, dryRun: True,
            schemaName, schemaVersion, verdict, complianceState (the asset's current state,
            unchanged), ruleResults, hasRuleErrors, errorRules, pipelineRulesNotRun} and no
            evaluationId. Nothing is recorded: no evaluation record, no state change, no audit
            entry, no workflow launch, no cascade. Pipeline rules do not run in a dry run; each is
            a rule result with status `error`, counted in pipelineRulesNotRun.

        Raises:
            AssetNotFoundError: When the asset does not exist
            ComplianceSchemaNotFoundError: When the named schema does not exist
            InvalidComplianceDataError: When no schema is given and the asset has none bound, or
                the named schema is not available to the asset's database
            PermissionDeniedError: When the caller may not read the named schema (403)
        """
        endpoint = route_path(API_COMPLIANCE_EVALUATE_ASSET, databaseId=database_id, assetId=asset_id)
        body = {'schemaName': schema_name} if schema_name else {}
        return self._compliance_request(
            'POST', endpoint, f"Evaluating asset '{asset_id}'", body=body)

    def sweep_compliance_schema(self, schema_name: str,
                                starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Re-evaluate every asset bound to a schema using the /compliance/sweep/{schemaName} POST
        endpoint (one call of the sweep).

        Args:
            starting_token: The previous call's NextToken, to continue that sweep; omit to start one.

        Returns:
            API response data: {message, schemaName, assetsTriggered: [{databaseId, assetId, ...}],
            skipped, skippedNotAuthorized, skippedArchived, superseded, assetsRemaining,
            NextToken?}. `skipped` counts the bound assets not evaluated: `skippedNotAuthorized`
            those the caller is not authorized to evaluate or may not read (never listed) and
            `skippedArchived` the archived ones the caller may see (their records are left as they
            are; an archived asset the caller may not see is counted nowhere). A call reads the
            bound assets a page at a time under a time budget and may end before it has read them
            all: `NextToken` is present while any asset remains (read or not), and the next call
            passes it back to continue. `assetsRemaining` counts only the assets this call read
            and did not reach; it can be 0 while `NextToken` is present.
        """
        endpoint = route_path(API_COMPLIANCE_SWEEP_SCHEMA, schemaName=schema_name)
        body = {'startingToken': starting_token} if starting_token else {}
        return self._compliance_request('POST', endpoint, f"Sweeping schema '{schema_name}'",
                                        body=body)

    def evaluate_database_compliance(self, database_id: str,
                                     starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Evaluate every tracked asset of one database, each against its own bound schema (the
        database binding or the asset's override), using the /compliance/evaluate/{databaseId}
        POST endpoint (one call of the evaluation). No other database is evaluated.

        Args:
            starting_token: The previous call's NextToken, to continue that evaluation; omit to
                start one.

        Returns:
            API response data: {message, databaseId, assetsTriggered: [{databaseId, assetId,
            schemaName, evaluationId, verdict, superseded?}], assetsRemaining, superseded,
            registered, withoutSchema, skipped, skippedNotAuthorized, skippedArchived,
            NextToken?}. `skippedArchived` counts the archived assets the caller may see, which
            are not evaluated (their records are left as they are; 0 for a caller who may not see
            the database's archive), `skippedNotAuthorized` the assets the caller may not read
            (not evaluated, never listed), and `skipped` the two. `NextToken` is present while any
            tracked asset remains (read or not): pass it back to continue. `assetsRemaining` counts
            only the assets this call read and did not reach; it can be 0 while `NextToken` is
            present. `registered` counts assets of a bound
            database registered under the binding by this call; `withoutSchema` counts tracked
            assets whose record names no schema (not evaluated).
        """
        endpoint = route_path(API_COMPLIANCE_EVALUATE_DATABASE, databaseId=database_id)
        body = {'startingToken': starting_token} if starting_token else {}
        return self._compliance_request(
            'POST', endpoint, f"Evaluating the assets of database '{database_id}'", body=body)

    def list_compliance_evaluations(self, database_id: str, asset_id: str,
                                    max_items: Optional[int] = None,
                                    starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Read an asset's evaluation history using the /compliance/evaluations/{databaseId}/{assetId}
        GET endpoint.

        Args:
            max_items: Page size; the handler applies DEFAULT_COMPLIANCE_EVALUATIONS_PAGE_SIZE when
                omitted and clamps larger values to MAX_COMPLIANCE_EVALUATIONS_PAGE_SIZE
            starting_token: The NextToken of a previous page

        Returns:
            API response data: {"evaluations": [...], "NextToken"?: str}, most recent first.
        """
        endpoint = route_path(API_COMPLIANCE_EVALUATIONS_ASSET, databaseId=database_id, assetId=asset_id)
        return self._compliance_request(
            'GET', endpoint, f"Listing evaluations for asset '{asset_id}'",
            params=self._compliance_page_params(max_items, starting_token))

    def get_compliance_state(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """
        Read one asset's compliance record using the /compliance/state/{databaseId}/{assetId} GET
        endpoint.

        Returns:
            API response data: the compliance record (databaseId, assetId, complianceState,
            schemaName, schemaSource, lastEvaluationId, ...). complianceState is one of compliant,
            non_compliant, quarantined, exception, pending_evaluation or unknown; an asset in the
            `exception` state carries the exception fields (exceptionGranted, exceptionReason,
            exceptionGrantedBy, exceptionGrantedAt, exceptionSchemaName, exceptionSchemaVersion).
            An asset that is not tracked answers complianceState "unknown" with a null schemaName
            rather than a 404.
        """
        endpoint = route_path(API_COMPLIANCE_STATE_ASSET, databaseId=database_id, assetId=asset_id)
        return self._compliance_request(
            'GET', endpoint, f"Getting compliance state for asset '{asset_id}'")

    def get_database_compliance_state(self, database_id: str, max_items: Optional[int] = None,
                                      starting_token: Optional[str] = None,
                                      filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Read a database's compliance overview using the /compliance/state/{databaseId} GET
        endpoint.

        Args:
            max_items: Asset records per page; the handler applies DEFAULT_COMPLIANCE_LIST_PAGE_SIZE
                when omitted and clamps larger values to MAX_COMPLIANCE_LIST_PAGE_SIZE
            starting_token: The NextToken of a previous page
            filters: Server-side filters, sent as query parameters: `state`, `schemaName`,
                `schemaSource` (database | asset), `evaluationError` ("true" | "false"), `text`
                (case-insensitive contains on the asset name or id) and `sort` (assetId | name)

        Returns:
            API response data: {databaseId, totalAssets, summary: {compliant, non_compliant,
            pending_evaluation, quarantined, exception, unknown, error}, assets: [records with
            assetName], "NextToken"?: str}. `totalAssets` and `summary` cover every tracked asset,
            whatever the filters; `assets` is one page of the filtered rows.

        Raises:
            DatabaseNotFoundError: When the database id names no database (the route answers 400
                "Database not found" rather than an empty overview)
            InvalidComplianceDataError: When the pagination token is malformed
        """
        endpoint = route_path(API_COMPLIANCE_STATE_DATABASE, databaseId=database_id)
        params = dict(self._compliance_page_params(max_items, starting_token) or {})
        params.update({key: value for key, value in (filters or {}).items() if value})
        return self._compliance_request(
            'GET', endpoint, f"Getting compliance state for database '{database_id}'",
            params=params or None)

    # ---- Quarantine ---------------------------------------------------

    def list_quarantined_assets(self, max_items: Optional[int] = None,
                                starting_token: Optional[str] = None,
                                database_id: Optional[str] = None,
                                text: Optional[str] = None) -> Dict[str, Any]:
        """
        List quarantined assets using the /compliance/quarantine GET endpoint.

        Args:
            max_items: Records per page; the handler applies DEFAULT_COMPLIANCE_LIST_PAGE_SIZE when
                omitted and clamps larger values to MAX_COMPLIANCE_LIST_PAGE_SIZE
            starting_token: The NextToken of a previous page

        Returns:
            API response data: {"quarantinedAssets": [compliance records with assetName],
            "NextToken"?: str}. The page is filtered to the databases the caller may read after it
            is fetched, so a page can be empty while a NextToken is present.

        Raises:
            InvalidComplianceDataError: When the pagination token is malformed
        """
        params = dict(self._compliance_page_params(max_items, starting_token) or {})
        if database_id:
            params['databaseId'] = database_id
        if text:
            params['text'] = text
        return self._compliance_request(
            'GET', API_COMPLIANCE_QUARANTINE, "Listing quarantined assets",
            params=params or None)

    def release_quarantine(self, database_id: str, asset_id: str,
                           reason: Optional[str] = None) -> Dict[str, Any]:
        """
        Release an asset from quarantine using the
        /compliance/quarantine/{databaseId}/{assetId}/release POST endpoint.

        Args:
            reason: Recorded in the audit trail; the handler supplies a default when omitted

        Returns:
            API response data: {message}

        Raises:
            AssetNotFoundError: When the asset is not tracked for compliance
            InvalidComplianceDataError: When the asset is not quarantined
        """
        endpoint = route_path(API_COMPLIANCE_QUARANTINE_RELEASE, databaseId=database_id, assetId=asset_id)
        body = {'reason': reason} if reason else {}
        return self._compliance_request(
            'POST', endpoint, f"Releasing asset '{asset_id}' from quarantine", body=body)

    def grant_quarantine_exception(self, database_id: str, asset_id: str,
                                   reason: str) -> Dict[str, Any]:
        """
        Grant a quarantined asset an exception using the
        /compliance/quarantine/{databaseId}/{assetId}/exception POST endpoint.

        The asset moves to the `exception` state. The exception is scoped to the asset's bound
        schema at its current version and holds until it is revoked or an evaluation against a
        different schema or a newer version supersedes it.

        Args:
            reason: Required justification, recorded on the asset and in the audit trail

        Returns:
            API response data: {message, reason, grantedBy, complianceState}

        Raises:
            AssetNotFoundError: When the asset is not tracked for compliance
            InvalidComplianceDataError: When the asset is not quarantined or the reason is missing
        """
        endpoint = route_path(API_COMPLIANCE_QUARANTINE_EXCEPTION,
            databaseId=database_id, assetId=asset_id)
        return self._compliance_request(
            'POST', endpoint, f"Granting an exception for asset '{asset_id}'",
            body={'reason': reason})

    def revoke_quarantine_exception(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """
        Revoke an asset's active exception using the
        /compliance/quarantine/{databaseId}/{assetId}/exception DELETE endpoint.

        The exception fields are cleared and the asset returns to the state its last evaluation's
        verdict maps to — quarantined again when that verdict was quarantined — or to
        `pending_evaluation` when it has no recorded evaluation.

        Returns:
            API response data: {message, databaseId, assetId, complianceState}

        Raises:
            AssetNotFoundError: When the asset is not tracked for compliance
            InvalidComplianceDataError: When the asset has no active exception
        """
        endpoint = route_path(API_COMPLIANCE_QUARANTINE_EXCEPTION,
            databaseId=database_id, assetId=asset_id)
        return self._compliance_request(
            'DELETE', endpoint, f"Revoking the exception of asset '{asset_id}'")

    # ---- Cascades -----------------------------------------------------

    def list_compliance_cascades(self, state: Optional[str] = None,
                                 database_id: Optional[str] = None, text: Optional[str] = None,
                                 max_items: Optional[int] = None,
                                 starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        List cascades using the /compliance/cascades GET endpoint.

        Args:
            state: pending_approval (the default), executing, completed or aborted
            database_id: Only cascades whose trigger asset is in this database
            text: Case-insensitive contains on the trigger asset's name or id
            max_items / starting_token: Paging (at most 200 per page; the previous NextToken)

        Returns:
            API response data: {"cascades": [...], "NextToken"?: str}, newest first, each row
            carrying `databaseId` / `assetId` / `assetName` (the trigger asset) beside
            `triggeredByDatabaseId` / `triggeredByAssetId`; a row is listed only when the caller
            may read the trigger asset's database.
        """
        params = dict(self._compliance_page_params(max_items, starting_token) or {})
        for key, value in (('state', state), ('databaseId', database_id), ('text', text)):
            if value:
                params[key] = value
        return self._compliance_request(
            'GET', API_COMPLIANCE_CASCADES, "Listing compliance cascades", params=params or None)

    def get_compliance_cascade(self, cascade_id: str) -> Dict[str, Any]:
        """
        Read a cascade using the /compliance/cascades/{cascadeId} GET endpoint.

        Returns:
            API response data: the cascade record (cascadeId, state, triggeredByDatabaseId,
            triggeredByAssetId, triggerReason, createdAt, approvalTimeoutAt, ...)

        Raises:
            ComplianceCascadeNotFoundError: When the cascade does not exist
        """
        endpoint = route_path(API_COMPLIANCE_CASCADE_BY_ID, cascadeId=cascade_id)
        return self._compliance_request(
            'GET', endpoint, f"Getting compliance cascade '{cascade_id}'")

    def create_compliance_cascade(self, database_id: str, asset_id: str,
                                  reason: Optional[str] = None,
                                  require_approval: bool = True) -> Dict[str, Any]:
        """
        Create a cascade for an asset's dependents using the /compliance/cascades POST endpoint.

        Args:
            database_id: Database of the asset whose change triggers the cascade
            asset_id: The triggering asset
            reason: Recorded as the trigger reason; the handler supplies a default when omitted
            require_approval: When true the cascade waits in pending_approval for approve/reject;
                when false it starts executing at once

        Returns:
            API response data: {message, cascadeId, state}. With `require_approval` the handler
            answers 200 and `state` is pending_approval. Without it the handler writes the cascade
            in state executing, starts the executor asynchronously and answers 202; the request
            does not wait for the evaluations. Poll `get_compliance_cascade` until `state` is
            completed or aborted (a rejected cascade carries `rejectionReason`, any other aborted
            cascade `abortReason`).

        Raises:
            InvalidComplianceDataError: When the request is rejected, or the executor could not be
                started (the cascade is then recorded as aborted)
        """
        body: Dict[str, Any] = {
            'databaseId': database_id,
            'assetId': asset_id,
            'requireApproval': require_approval,
        }
        if reason:
            body['reason'] = reason
        return self._compliance_request(
            'POST', API_COMPLIANCE_CASCADES, "Compliance cascade creation", body=body)

    def approve_compliance_cascade(self, cascade_id: str,
                                   reason: Optional[str] = None) -> Dict[str, Any]:
        """
        Approve a pending cascade using the /compliance/cascades/{cascadeId}/approve POST
        endpoint. The handler moves the cascade to executing, starts the executor asynchronously
        and answers 202; the request does not wait for the evaluations.

        Returns:
            API response data: {message, cascadeId, state} with `state` executing. Poll
            `get_compliance_cascade` until `state` is completed or aborted.

        Raises:
            ComplianceCascadeNotFoundError: When the cascade does not exist or is not pending
            InvalidComplianceDataError: When the executor could not be started (the cascade is then
                recorded as aborted)
        """
        endpoint = route_path(API_COMPLIANCE_CASCADE_APPROVE, cascadeId=cascade_id)
        body = {'reason': reason} if reason else {}
        return self._compliance_request(
            'POST', endpoint, f"Approving cascade '{cascade_id}'", body=body)

    def reject_compliance_cascade(self, cascade_id: str,
                                  reason: Optional[str] = None) -> Dict[str, Any]:
        """
        Reject a pending cascade using the /compliance/cascades/{cascadeId}/reject POST endpoint.

        Returns:
            API response data: {message, cascadeId}

        Raises:
            ComplianceCascadeNotFoundError: When the cascade does not exist or is not pending
        """
        endpoint = route_path(API_COMPLIANCE_CASCADE_REJECT, cascadeId=cascade_id)
        body = {'reason': reason} if reason else {}
        return self._compliance_request(
            'POST', endpoint, f"Rejecting cascade '{cascade_id}'", body=body)

    # ---- Audit --------------------------------------------------------

    def _compliance_audit_params(self, start_date: Optional[str], end_date: Optional[str],
                                 max_items: Optional[int],
                                 starting_token: Optional[str]) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if start_date:
            params['startDate'] = start_date
        if end_date:
            params['endDate'] = end_date
        params.update(self._compliance_page_params(max_items, starting_token) or {})
        return params

    def query_compliance_audit(self, event_type: Optional[str] = None,
                               start_date: Optional[str] = None, end_date: Optional[str] = None,
                               max_items: Optional[int] = None,
                               starting_token: Optional[str] = None,
                               database_id: Optional[str] = None, asset_id: Optional[str] = None,
                               text: Optional[str] = None) -> Dict[str, Any]:
        """
        Query the compliance audit trail using the /compliance/audit GET endpoint.

        Args:
            event_type: Only entries of this type (schema_bound_to_database, compliance_check,
                quarantine_released, exception_granted, exception_revoked, exception_superseded,
                cascade_triggered, ...). Without it the handler reads the whole trail in
                timestamp order. Entries are filtered to the databases the caller may read.
            start_date / end_date: ISO 8601 bounds on the entry timestamp
            max_items: Entries per page; the handler applies COMPLIANCE_AUDIT_DEFAULT_LIMIT when
                omitted and clamps larger values to MAX_COMPLIANCE_AUDIT_PAGE_SIZE. Sent as
                `maxItems`, which the route reads ahead of its `limit` alias.
            starting_token: The NextToken of a previous page

        Returns:
            API response data: {"entries": [...], "NextToken"?: str}, most recent first.

        Raises:
            InvalidComplianceDataError: When the pagination token is malformed
        """
        params = self._compliance_audit_params(start_date, end_date, max_items, starting_token)
        # databaseId narrows the trail to one database (with assetId, to one asset); text is a
        # case-insensitive contains on the asset name at the time, the asset id or the actor.
        for key, value in (('eventType', event_type), ('databaseId', database_id),
                           ('assetId', asset_id), ('text', text)):
            if value:
                params[key] = value
        return self._compliance_request(
            'GET', API_COMPLIANCE_AUDIT, "Querying the compliance audit trail",
            params=params or None)

    def get_asset_compliance_audit(self, database_id: str, asset_id: str,
                                   start_date: Optional[str] = None,
                                   end_date: Optional[str] = None,
                                   max_items: Optional[int] = None,
                                   starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Read one asset's compliance audit history using the
        /compliance/audit/{databaseId}/{assetId} GET endpoint.

        Args:
            start_date / end_date: ISO 8601 bounds on the entry timestamp
            max_items: Entries per page; the handler applies COMPLIANCE_AUDIT_DEFAULT_LIMIT when
                omitted and clamps larger values to MAX_COMPLIANCE_AUDIT_PAGE_SIZE. This route has
                no eventType filter.
            starting_token: The NextToken of a previous page

        Returns:
            API response data: {"entries": [...], "NextToken"?: str}, most recent first.

        Raises:
            InvalidComplianceDataError: When the pagination token is malformed
        """
        endpoint = route_path(API_COMPLIANCE_AUDIT_ASSET, databaseId=database_id, assetId=asset_id)
        params = self._compliance_audit_params(start_date, end_date, max_items, starting_token)
        return self._compliance_request(
            'GET', endpoint, f"Reading the audit history for asset '{asset_id}'",
            params=params or None)

    # ------------------------------------------------------------------
    # Jobs (core): kinds, list, get, create, cancel
    # ------------------------------------------------------------------

    @staticmethod
    def _job_http_error(e: "requests.exceptions.HTTPError", action: str, route: str = "") -> Exception:
        """Map a jobs route's HTTP error onto the CLI's exception for it.

        ``route`` is ``create``, ``cancel`` or another jobs route: the same status means different
        things on each (a 409 on create is a kind's refusal, on cancel the job's state). The API's
        texts are shown as sent. A body ``code`` and ``retryAfterSeconds`` (or a Retry-After header)
        are carried in the message and in the JSON error as ``code`` and ``retryAfterSeconds``.
        """
        status = e.response.status_code
        message = _api_error_message(e.response, "no reason was given")
        code = _api_error_code(e.response)
        retry_after = None
        try:
            body = e.response.json() if getattr(e.response, "content", None) else None
            value = body.get("retryAfterSeconds") if isinstance(body, dict) else None
            if value is None:
                value = e.response.headers.get("Retry-After")
            retry_after = int(value) if value is not None else None
        except Exception:
            retry_after = None

        def finish(error: Exception) -> Exception:
            fields = {}
            if code:
                fields["code"] = code
            if retry_after is not None:
                fields["retryAfterSeconds"] = retry_after
            if fields:
                error.json_fields = fields
            return _json_as_api_error(e, error)

        def with_hints(text: str) -> str:
            if code:
                text += f" (code: {code})"
            if retry_after is not None:
                text += f" Try again in about {retry_after} seconds."
            return text

        if status == 400:
            return finish(InvalidJobRequestError(with_hints(f"Job request refused: {message}")))
        if status == 404:
            if message == JOB_KIND_NOT_FOUND_API_MESSAGE:
                return finish(JobKindNotFoundError(
                    "Job kind not found (it is unknown, its add-on is off, or it is not offered to your "
                    "role). Use 'vamscli job kinds' to list the kinds you may use"))
            if route == "create":
                # A kind's own refusal of the request, not a missing job.
                return finish(InvalidJobRequestError(with_hints(f"Job request refused: {message}")))
            return finish(JobNotFoundError(
                "Job not found (no such job, or it is not yours, or it has expired)"))
        if status == 409:
            if route == "create":
                return finish(InvalidJobRequestError(with_hints(f"Job request refused: {message}")))
            if route == "cancel":
                return finish(JobNotCancellableError(f"Job cannot be cancelled: {message}"))
            return finish(JobError(with_hints(f"The request conflicts with the job's state: {message}")))
        if status in (429, 503):
            return finish(JobLimitError(with_hints(message)))
        return _generic_api_error(e, f"Failed to {action}: ")

    def _job_request(self, method: str, endpoint: str, action: str, route: str = "", **kwargs) -> Dict[str, Any]:
        """Issue one jobs call and map its errors."""
        try:
            response = self._make_request(method, endpoint, include_auth=True,
                                          raise_http_errors=True, **kwargs)
            return response.json()

        except requests.exceptions.HTTPError as e:
            raise self._job_http_error(e, action, route)

        except GlobalInfrastructureError:
            raise

        except JobError:
            raise

        except Exception as e:
            raise APIError(f"Failed to {action}: {e}")

    def list_job_kinds(self) -> Dict[str, Any]:
        """
        List the job kinds the caller may use with GET /jobs/kinds.

        Returns:
            {"Items": [{"kind", "version", "displayNameKey", "cancellable", "maxOpenPerUser",
            "retentionDays", "paramsSchema"}, ...]}, sorted by kind. Empty until a kind registers.

        Raises:
            APIError: When the API call fails
        """
        return self._job_request('GET', API_JOBS_KINDS, "list job kinds")

    def list_jobs(self, kind: Optional[str] = None, state: Optional[str] = None,
                  database_id: Optional[str] = None, asset_id: Optional[str] = None,
                  page_size: Optional[int] = None, starting_token: Optional[str] = None,
                  all_users: bool = False) -> Dict[str, Any]:
        """
        List jobs, newest first: the caller's own (GET /jobs), optionally those of one asset, or with
        ``all_users`` one asset's jobs of every user (GET /jobs/all-users), each with ``ownerUserId``.
        The API leaves out a job the caller may not read.

        Args:
            kind: Only jobs of this kind
            state: Only jobs in this state (QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED, EXPIRED)
            database_id: Database ID (alone: the database's jobs; required with all_users)
            asset_id: Asset ID (needs database_id: one asset's jobs)
            page_size: Jobs per page (1-100, optional)
            starting_token: NextToken of a previous page (optional); sealed to the caller, the route
                and the filters, and valid for 24 hours

        Returns:
            {"Items": [job, ...], "NextToken"?: "..."}. A page can hold fewer than page_size jobs and
            still carry a NextToken.

        Raises:
            InvalidJobRequestError: When an asset ID comes without its database ID, or the API refuses a
                filter or token
            APIError: When the API call fails (a role the API does not allow gets PermissionDeniedError)
        """
        if asset_id and not database_id:
            raise InvalidJobRequestError("An asset ID needs the database ID it belongs to")
        if all_users and not database_id:
            raise InvalidJobRequestError(
                "Listing every user's jobs needs at least the database ID (with the asset ID for one asset)")
        params: Dict[str, Any] = {}
        if kind:
            params['kind'] = kind
        if state:
            params['state'] = state
        if database_id:
            params['databaseId'] = database_id
        if asset_id:
            params['assetId'] = asset_id
        if page_size is not None:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token
        endpoint = API_JOBS_ALL_USERS if all_users else API_JOBS
        return self._job_request('GET', endpoint, "list jobs", params=params)

    def get_job(self, job_id: str) -> Dict[str, Any]:
        """
        Get one of the caller's own jobs with GET /jobs/{jobId}. The API reconciles an open job that
        was not touched for 30 seconds with its backend on read.

        Raises:
            JobNotFoundError: Unknown or malformed id, another user's job, or a hidden kind
            APIError: When the API call fails
        """
        return self._job_request('GET', route_path(API_JOB_BY_ID, jobId=job_id), "get the job")

    def create_job(self, kind: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Create a job of a registered kind with POST /jobs. The owner is the authenticated user.

        Args:
            kind: Kind ID, for example "core.Example" (see list_job_kinds)
            params: The kind's params object (validated by the kind's model; the API names the kind's size limit)

        Returns:
            The job (HTTP 202), usually QUEUED or RUNNING.

        Raises:
            InvalidJobRequestError: When the params are refused (the message lists up to five
                `field: reason` pairs)
            JobKindNotFoundError: When the kind is unknown, hidden or not offered to the caller
            JobLimitError: When the caller holds the most open jobs of the kind, or the backend
                refused the launch; no job was created
            PermissionDeniedError: When the kind's own checks deny the call
            APIError: When the API call fails
        """
        body = {"kind": kind, "params": params if params is not None else {}}
        return self._job_request('POST', API_JOBS, "create the job", route="create", json=body)

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        """
        Stop one of the caller's own jobs with POST /jobs/{jobId}/cancel.

        Returns:
            The job. A kind that cancels at once ends CANCELLED; for the others the job stays open
            with cancelRequestedAt set until the backend confirms the end.

        Raises:
            JobNotFoundError: Unknown id, or not the caller's job
            JobNotCancellableError: When the job already ended, or its kind cannot be cancelled
            APIError: When the API call fails
        """
        return self._job_request('POST', route_path(API_JOB_CANCEL, jobId=job_id),
                                 "cancel the job", route="cancel", json={})

    def get_job_output_url(self, job_id: str, output_id: str) -> Dict[str, Any]:
        """
        Get a short-lived link to one output of a job with POST /jobs/{jobId}/outputs/{outputId}/url.

        The API decides who may ask (the owner, or a reader with the shared view) and the job's kind
        re-checks the output itself. The link is a bearer credential: anyone holding it can fetch the
        output until it expires.

        Returns:
            {"jobId", "outputId", "url", "expiresInSeconds"}

        Raises:
            JobNotFoundError: Unknown or unreadable job, a kind without outputs, or an unknown output
                (one answer for all of them)
            InvalidJobRequestError: When the kind refuses the request (400)
            APIError: A state the output cannot be linked in (409), a kind's own refusal, or any other
                failure (a role the API does not allow gets PermissionDeniedError)
        """
        endpoint = route_path(API_JOB_OUTPUT_URL, jobId=job_id, outputId=output_id)
        try:
            response = self._make_request('POST', endpoint, include_auth=True,
                                          raise_http_errors=True, json={})
            return response.json()
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code
            message = _api_error_message(e.response, "no reason was given")
            if status == 400:
                raise _json_as_api_error(e, InvalidJobRequestError(f"Job request refused: {message}"))
            if status == 404:
                raise _json_as_api_error(e, JobNotFoundError(
                    "Job output not found (no such job or output, or it is not available to you)"))
            if status == 409:
                raise APIError(f"The output link is not available: {message}")
            raise _generic_api_error(e, "Failed to get the output link: ")
        except GlobalInfrastructureError:
            raise
        except JobError:
            raise
        except Exception as e:
            raise APIError(f"Failed to get the output link: {e}")

    # ------------------------------------------------------------------
    # Audit log search (core feature): groups, start, read, stop, export
    # ------------------------------------------------------------------

    @staticmethod
    def _audit_http_error(e: "requests.exceptions.HTTPError", action: str) -> Exception:
        """Map an audit route's HTTP error onto the CLI's exception for it.

        The API answers with generic messages that never name a group or a handle, and so does the
        CLI: a 404 is one error whether the handle is unknown, expired, someone else's or no longer
        allowed. A 403 never reaches here (`_make_request` raises it as a permission denial)."""
        status = e.response.status_code
        message = _api_error_message(e.response, str(e))
        if status == 404:
            return AuditQueryNotFoundError(
                "Search not found. The handle is unknown, has expired or is not yours.")
        if status == 400:
            return InvalidAuditRequestError(f"Audit request refused: {message}")
        if status == 429:
            return AuditSearchError(
                "The audit search was throttled. Wait a moment and try again.")
        return APIError(f"Failed to {action}: {message}")

    def _audit_request(self, method: str, endpoint: str, action: str, **kwargs) -> Dict[str, Any]:
        """Issue one audit call and map its errors. A deployment without the routes (the gateway
        answers a path it does not have with a 'Missing Authentication Token' 403)
        raises AuditSearchNotSupportedError."""
        try:
            response = self._make_request(method, endpoint, include_auth=True,
                                          raise_http_errors=True, **kwargs)
            return response.json()

        except requests.exceptions.HTTPError as e:
            raise self._audit_http_error(e, action)

        except RouteNotDeployedError:
            raise AuditSearchNotSupportedError(
                AUDIT_SEARCH_UNAVAILABLE_MESSAGE)

        except GlobalInfrastructureError:
            raise

        except AuditSearchError:
            raise

        except Exception as e:
            raise APIError(f"Failed to {action}: {e}")

    def list_audit_log_groups(self) -> Dict[str, Any]:
        """
        List the audit log groups the caller may search, the actions and entity types written to
        them, and the deployment's search limits, using GET /audit/log-groups.

        Returns:
            {"logGroups": [...], "actions": [...], "entityTypes": [...], "outcomes": [...],
            "limits": {...}}. An empty `logGroups` is a normal answer for a caller who may search none.

        Raises:
            AuditSearchNotSupportedError: When the deployment has no audit search routes
            PermissionDeniedError: When the caller may not use audit search
            APIError: When the API call fails
        """
        return self._audit_request('GET', API_AUDIT_LOG_GROUPS, "list the audit log groups")

    def start_audit_query(self, filters: Dict[str, Any]) -> Dict[str, Any]:
        """
        Start an audit search using POST /audit/queries. The body is the filter object (see
        `vamscli.utils.audit_search.build_filters`); the API accepts no query text.

        Returns:
            {"queryId": str, "status": "Running", "warnings": [...]}

        Raises:
            InvalidAuditRequestError: When a filter, the window or a cap is refused (400)
            PermissionDeniedError: When the route or any named log group is not allowed (one generic 403)
            AuditSearchNotSupportedError / APIError: as list_audit_log_groups
        """
        return self._audit_request('POST', API_AUDIT_QUERIES, "start the audit search", json=filters)

    def get_audit_query(self, query_id: str, wait: Optional[int] = None,
                        page_size: Optional[int] = None, starting_token: Optional[str] = None,
                        sort: Optional[str] = None) -> Dict[str, Any]:
        """
        Read a search with GET /audit/queries/{queryId}: its status and statistics, and, once it is
        Complete, one page of rows (`Items`, with `NextToken` when more follow).

        Args:
            query_id: The handle `start_audit_query` returned
            wait: Seconds the server may hold the request until the search ends (long poll)
            page_size: Rows per page (1-500)
            starting_token: The NextToken of the previous page
            sort: asc or desc

        Raises:
            AuditQueryNotFoundError: Unknown, expired, not the caller's or no longer allowed (one 404)
            InvalidAuditRequestError: When a parameter is refused (400)
            AuditSearchNotSupportedError / APIError: as list_audit_log_groups
        """
        params: Dict[str, Any] = {}
        if wait is not None:
            params['wait'] = wait
        if page_size is not None:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token
        if sort:
            params['sort'] = sort
        endpoint = route_path(API_AUDIT_QUERY, queryId=query_id)
        return self._audit_request('GET', endpoint, "read the audit search", params=params or None)

    def stop_audit_query(self, query_id: str) -> Dict[str, Any]:
        """
        Stop a search and free its concurrency slot using DELETE /audit/queries/{queryId}.

        Returns:
            {"queryId": str, "status": str}. A search that already ended keeps its status.

        Raises:
            AuditQueryNotFoundError / AuditSearchNotSupportedError / APIError: as get_audit_query
        """
        endpoint = route_path(API_AUDIT_QUERY, queryId=query_id)
        return self._audit_request('DELETE', endpoint, "stop the audit search")

    def export_audit_query(self, query_id: str, export_format: str = 'csv',
                           starting_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Read one export chunk of a Complete search using GET /audit/queries/{queryId}/export.

        Returns:
            {"queryId", "format", "content": str, "rowCount", "warnings", "NextToken"?}. Join the
            `content` of the chunks in order; follow `NextToken` until it is absent.

        Raises:
            InvalidAuditRequestError: When the format is refused or the search has not finished
            AuditQueryNotFoundError / AuditSearchNotSupportedError / APIError: as get_audit_query
        """
        params: Dict[str, Any] = {'format': export_format}
        if starting_token:
            params['startingToken'] = starting_token
        endpoint = route_path(API_AUDIT_QUERY_EXPORT, queryId=query_id)
        return self._audit_request('GET', endpoint, "export the audit search", params=params)

