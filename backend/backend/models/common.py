# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
from decimal import Decimal
from typing import Any, Dict, TypedDict, Optional
from customLogging.logger import safeLogger
from customLogging.auditLogging import log_errors

logger = safeLogger()


def _json_default(obj: Any):
    """json.dumps `default` hook for response bodies. DynamoDB numbers deserialize as Decimal, which
    the stdlib JSON encoder cannot serialize; convert to int when integral, else float. Applied to
    every API response body so any handler returning DynamoDB-sourced records is Decimal-safe."""
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")


# Fallback when a ValidationError yields nothing reportable.
_GENERIC_VALIDATION_MESSAGE = "Invalid request."

# pydantic renders __root__ for a model-level (root_validator) error. It is an internal token, so it
# never reaches a caller — the accompanying message is emitted on its own instead.
_PYDANTIC_ROOT_LOC = "__root__"


def validation_error_message(exc: Any) -> str:
    """A caller-safe message for a pydantic ValidationError (backend Rule 11).

    `str(ValidationError)` must never be returned to a client: pydantic's own formatting wraps the
    errors in a header naming the MODEL CLASS and appends its error taxonomy plus internal constraint
    values — "1 validation error for CreatePipelineRequestModel / pipelineName / ensure this value has
    at most 256 characters (type=value_error.any_str.max_length; limit_value=256)". The model class
    names appear in no published documentation, and the taxonomy and limits describe the
    implementation rather than the contract.

    `.errors()` carries the same information in separate fields (loc / msg / type) with NO model name
    and NO taxonomy inside `msg`, so a safe message is assembled from it:

      - a FIELD error reports "field: msg". Field names are already published in the OpenAPI
        specification, so naming them discloses nothing and is what makes the error actionable.
      - a MODEL-level error (loc `__root__`) reports its `msg` alone. Those come from this codebase's
        own validators, which name their subject already ("id is invalid. Must follow the regexp ...");
        the `__root__` token itself is internal and is dropped.

    What has been VERIFIED about `msg`, stated precisely because the gap matters:
      - pydantic's OWN wordings describe the constraint that failed and never echo the submitted
        value ("ensure this value has at most 256 characters", "field required").
      - this codebase's hand-written validator messages carry no model class name and no taxonomy
        token.
    Those two facts do NOT add up to "every msg is safe". Some hand-written validators interpolate a
    CALLER-SUPPLIED VALUE into their message — "Extension '{ext}' must start with a dot" in
    models/databases.py surfaces the submitted extension verbatim. This function cannot detect that:
    an echoed value is indistinguishable from authored prose once it is inside `msg`. Echoes are
    therefore fixed AT THE VALIDATOR, by not interpolating the value in the first place (Rule 11).

    So when adding or editing a validator message, do not interpolate a caller-supplied value —
    describe the rule instead ("Extension must start with a dot (e.g., '.pdf')"). Interpolating one of
    this module's own labels or an allowed-values vocabulary is fine; both are ours, not the caller's.

    The full `str(exc)` still belongs in the log — pass it to `logger.exception` at the call site so
    the specifics stay debuggable. Returns a generic message when the exception exposes no usable
    errors, so a caller always receives something rather than an empty body."""
    try:
        errors = exc.errors()
    except Exception:  # nosec B110 - not a pydantic ValidationError; fall back to the generic message
        return _GENERIC_VALIDATION_MESSAGE

    parts = []
    for error in errors or []:
        message = (error.get("msg") or "").strip()
        if not message:
            continue
        location = [str(part) for part in (error.get("loc") or ())
                    if str(part) != _PYDANTIC_ROOT_LOC]
        # Nested locations join with '.' ("filters.0.query_string") so the caller can find the field
        # inside a request body; an index stays in place because it identifies which element failed.
        field = ".".join(location)
        parts.append(f"{field}: {message}" if field else message)

    return "; ".join(parts) if parts else _GENERIC_VALIDATION_MESSAGE


class APIGatewayProxyResponseV2(TypedDict):
    isBase64Encoded: bool
    statusCode: int
    headers: Dict[str, str]
    body: str


def commonHeaders() -> Dict[str, str]:
    return {
        'Content-Type': 'application/json',
        'Cache-Control': 'no-cache, no-store',
        # The REST API integration returns Lambda responses verbatim, so the CORS
        # origin header must be set on the response itself (the OPTIONS preflight is
        # handled separately by the API's MOCK method). Mirrors the preflight's
        # allow-origin so cross-origin browser callers can read the response.
        'Access-Control-Allow-Origin': '*',
        # Lets a cross-origin browser caller read the Retry-After of a 429, the
        # Location of a redirect (e.g. the asset export's 303), and the ETag.
        'Access-Control-Expose-Headers': 'Retry-After, Location, ETag',
    }


# Machine-readable codes a client branches on, carried as `code` beside the human-readable message.
ERROR_CODE_EXECUTION_LOCK_CONFLICT = "EXECUTION_LOCK_CONFLICT"
# Asset capabilities (common/assetCapabilities.py): the id is unknown, retired or not available in this
# deployment; the asset's database does not allow it; or this asset fails the capability's eligibility.
ERROR_CODE_CAPABILITY_NOT_AVAILABLE = "CAPABILITY_NOT_AVAILABLE"
ERROR_CODE_CAPABILITY_NOT_ALLOWED_IN_DATABASE = "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
ERROR_CODE_CAPABILITY_NOT_AVAILABLE_FOR_ASSET = "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
# A database's allowed and default capability lists: an id added to the allowed list fails a bucket-level
# rule for the database's default bucket, or a default is not also allowed.
ERROR_CODE_CAPABILITY_NOT_AVAILABLE_FOR_DATABASE = "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
ERROR_CODE_CAPABILITY_DEFAULT_NOT_ALLOWED = "CAPABILITY_DEFAULT_NOT_ALLOWED"


def success(status_code: int = 200, body: Any = {'message': 'Success'}) -> APIGatewayProxyResponseV2:
    # The response body carries caller data - the plaintext API key returned once on creation,
    # presigned URLs, asset records - and safeLogger redaction is key-driven, so a body rendered into
    # the log message cannot be masked. Masking a walked body would not close it either: a presigned
    # URL and an asset name sit under keys no key list enumerates. What is logged is the status code
    # and the serialized size, the signal for a response approaching the 6 MB Lambda limit.
    serialized_body = json.dumps(body, default=_json_default)
    logger.info("Success response",
                extra={'statusCode': status_code, 'bodyBytes': len(serialized_body)})
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=status_code,
        headers=commonHeaders(),
        body=serialized_body
    )


def validation_error(status_code: int = 400, body: dict = {'message': 'Validation Error'}, event: Optional[Dict[str, Any]] = None) -> APIGatewayProxyResponseV2:
    # An error body is the returned message rather than a payload, so it stays in the log - passed as
    # structured data, not interpolated, so safeLogger's key-driven redaction still walks it.
    # A rejected request is a client outcome, so a 4xx logs at WARNING and ERROR stays reserved for
    # 5xx, as in general_error().
    log_validation_error = logger.error if status_code >= 500 else logger.warning
    log_validation_error("Validation error", extra={'statusCode': status_code, 'errorBody': body})
    
    # AUDIT LOG: Log validation error if event provided
    if event:
        try:
            log_errors(event, "validation", {
                "statusCode": status_code,
                "errorMessage": body.get('message', 'Validation Error')
            })
        except Exception as audit_error:
            logger.exception(f"Failed to log validation error audit: {audit_error}")
    
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=status_code,
        headers=commonHeaders(),
        body=json.dumps(body, default=_json_default)
    )

def too_many_requests(body: dict, retry_after_seconds: int) -> APIGatewayProxyResponseV2:
    """429 with a Retry-After header. Takes no event and writes no audit record: the 4xx outcome is
    recorded by @audited_handler on the handler that returns it. A dependency that cannot answer is
    service_unavailable (503), not this."""
    logger.warning("Too many requests", extra={'statusCode': 429, 'retryAfterSeconds': retry_after_seconds})
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=429,
        headers={**commonHeaders(), 'Retry-After': str(retry_after_seconds)},
        body=json.dumps(body, default=_json_default)
    )


def general_error(status_code: int = 400, body: dict = {'message': 'VAMS General Error'}, event: Optional[Dict[str, Any]] = None) -> APIGatewayProxyResponseV2:
    # A 4xx is an expected client outcome (not found, conflict, invalid state), so it logs at WARNING
    # and ERROR stays reserved for 5xx; metric filters and alarms that count ERROR lines then track
    # real failures only.
    log_general_error = logger.error if status_code >= 500 else logger.warning
    log_general_error("General error", extra={'statusCode': status_code, 'errorBody': body})
    
    # AUDIT LOG: Log general error if event provided
    if event:
        try:
            log_errors(event, "general", {
                "statusCode": status_code,
                "errorMessage": body.get('message', 'VAMS General Error')
            })
        except Exception as audit_error:
            logger.exception(f"Failed to log general error audit: {audit_error}")
    
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=status_code,
        headers=commonHeaders(),
        body=json.dumps(body, default=_json_default)
    )


def authorization_error(status_code: int = 403, body: dict = {'message': 'Not Authorized'}, event: Optional[Dict[str, Any]] = None) -> APIGatewayProxyResponseV2:
    # A refusal is an expected client outcome, so a 4xx logs at WARNING and ERROR stays reserved for
    # 5xx, as in general_error() and validation_error(). The denial itself is audited by the
    # Casbin enforcer.
    log_authorization_error = logger.error if status_code >= 500 else logger.warning
    log_authorization_error("Not Authorized Error", extra={'statusCode': status_code, 'errorBody': body})
    
    #Logged as part of Casbin auth checks
    # # AUDIT LOG: Log authorization error if event provided
    # # Note: This logs the error response, not the authorization check itself
    # # Authorization checks are logged by the Casbin enforcer
    # if event:
    #     try:
    #         log_errors(event, "authorization", {
    #             "statusCode": status_code,
    #             "errorMessage": body.get('message', 'Not Authorized')
    #         })
    #     except Exception as audit_error:
    #         logger.exception(f"Failed to log authorization error audit: {audit_error}")
    
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=status_code,
        headers=commonHeaders(),
        body=json.dumps(body, default=_json_default)
    )


def internal_error(status_code: int = 500, body: Any = {'message': 'Internal Server Error'}, event: Optional[Dict[str, Any]] = None) -> APIGatewayProxyResponseV2:
    logger.error("Internal Server Error", extra={'statusCode': status_code, 'errorBody': body})
    
    # AUDIT LOG: Log internal error if event provided
    if event:
        try:
            log_errors(event, "internal", {
                "statusCode": status_code,
                "errorMessage": body.get('message', 'Internal Server Error') if isinstance(body, dict) else str(body)
            })
        except Exception as audit_error:
            logger.exception(f"Failed to log internal error audit: {audit_error}")
    
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=status_code,
        headers=commonHeaders(),
        body=json.dumps(body, default=_json_default)
    )


def service_unavailable(body: dict = {'message': 'Service Unavailable'}, event: Optional[Dict[str, Any]] = None,
                        retry_after_seconds: Optional[int] = None) -> APIGatewayProxyResponseV2:
    """503: the request was valid but a dependency could not answer it now (an index still being built,
    throttling, a search backend that cannot be reached). The message tells the caller to try again and
    carries no internal detail; the cause goes to the service log. `retry_after_seconds` adds a
    `Retry-After` header (exposed to cross-origin callers by commonHeaders) for a wait the caller can name."""
    logger.warning("Service unavailable", extra={'statusCode': 503, 'errorBody': body})

    # AUDIT LOG: Log the unavailable answer if event provided
    if event:
        try:
            log_errors(event, "unavailable", {
                "statusCode": 503,
                "errorMessage": body.get('message', 'Service Unavailable') if isinstance(body, dict) else str(body)
            })
        except Exception as audit_error:
            logger.exception(f"Failed to log service unavailable audit: {audit_error}")

    headers = commonHeaders()
    if retry_after_seconds:
        headers['Retry-After'] = str(int(retry_after_seconds))
    return APIGatewayProxyResponseV2(
        isBase64Encoded=False,
        statusCode=503,
        headers=headers,
        body=json.dumps(body, default=_json_default)
    )


#Define VAMS Custom Exceptions

class VAMSGeneralError(Exception):
    pass

class VAMSGeneralErrorResponse(VAMSGeneralError):
    def __init__(self, message, status_code=400):
        super().__init__(f"VAMS General Error: {message}")
        self.status_code = status_code
        # The message as raised, without the "VAMS General Error: " prefix str() carries; a handler
        # that answers its refusals in the words its documentation quotes uses this (#1638).
        self.user_message = message


class AssetLocationInUseError(VAMSGeneralErrorResponse):
    """An asset create refused because another asset's stored location shares a key with the new
    asset's location. `owner` names the asset that holds it (`databaseId:assetId at location`), for
    logs only; the message the caller sees is unchanged."""

    def __init__(self, message, owner="", reason="locationInUse"):
        super().__init__(message)
        self.owner = owner
        # The bucket-sync AutoCreateRefused metric's Reason for this refusal
        self.reason = reason


class UnsupportedFileExtensionError(VAMSGeneralErrorResponse):
    """An upload refused because some of its files carry an extension VAMS does not accept. The
    message names only the matched blocklist entries and how many files were refused (Critical Rule
    11); `refused_file_indexes` are those files' positions in the request's `files` list, which the
    upload route returns as `refusedFileIndexes` beside the message so a client can name its own
    files."""

    def __init__(self, message, refused_file_indexes):
        super().__init__(message)
        self.refused_file_indexes = list(refused_file_indexes)


class BucketNotConnectedError(VAMSGeneralErrorResponse):
    """The storage bucket registration of an asset or database is not connected to this deployment
    (`common.bucketRegistrations.require_connected`). Raised after Tier 1 and Tier 2 authorization, never
    before, and answered as one 409 so the caller learns nothing beyond the state of its own asset."""

    def __init__(self, message):
        super().__init__(message, status_code=409)


def bucket_not_connected_error(error, event=None):
    """The one 409 answer for a BucketNotConnectedError (message only, nothing about other records)."""
    return general_error(status_code=409, body={'message': error.user_message}, event=event)


class VAMSAuthorizationDeniedResponse(VAMSGeneralErrorResponse):
    """An object-level (Tier 2) authorization refusal.

    A route that answers refusals with 403 catches this ahead of VAMSGeneralErrorResponse; a route
    that does not still answers 400 with the same message.
    """
    def __init__(self, message="Not authorized to perform this operation on the asset"):
        super().__init__(message, status_code=403)

class VAMSAssetNotFoundResponse(VAMSGeneralErrorResponse):
    """The requested asset does not exist, raised only after the caller was authorized for it.

    A route that answers a missing asset with 404 catches this ahead of VAMSGeneralErrorResponse;
    a route that does not still answers 400 with the same message.
    """
    def __init__(self, message="Asset not found"):
        super().__init__(message, status_code=404)
