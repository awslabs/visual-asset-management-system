# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Continuation tokens for API listings: opaque, tied to the caller and the request, short-lived.

Every API listing that returns ``NextToken``, and the compliance sweep and Evaluate All, build it
with ``issue_token`` and read the ``startingToken`` they are given with ``read_token``. The
cursor inside (a DynamoDB key, a boto3 paginator token, a compliance listing position, an export batch) is whatever the listing resumes
from, unchanged, so pages and their order are the same as with a plain cursor.

Format (version 1)::

    "v1." + base64url( nonce(12) || AES-256-GCM(key, nonce, plaintext, aad) )
    plaintext = JSON {"c": cursor, "p": spaces, "x": expiry (unix seconds)}, padded with "p" to a
                multiple of _PAD_BYTES, so the token length shows only the band of the cursor length
    aad       = label || JSON {"u": user, "m": method, "p": path, "q": query, "k": purpose}

The client cannot read the cursor. The binding (aad) is not carried in the token: the server
recomputes it from the request that presents the token, so a token presented by another user, on
another route or path, with other query parameters (the paging controls ``startingToken``,
``pageSize`` and ``maxItems`` aside) or for another purpose fails authentication. A token expires
``TOKEN_TTL_SECONDS`` after it was issued.

``bind_request`` records the binding once per invocation, at the top of the listing Lambda's
handler, before handler code rewrites query parameters. Issuing or reading a token with no binding
fails, so a listing never returns a cursor in the clear.

The AES key is derived (HKDF-SHA256) from a per-deployment AWS Secrets Manager secret
(``PAGING_TOKEN_SECRET_ARN``), read on first use and cached for the life of the process. A new
secret value takes effect as Lambda instances start; tokens issued under the old value are then
refused and the client restarts the listing.

Any token that is not one this deployment issued for this request raises
``InvalidPagingTokenError`` (HTTP 400 "Invalid pagination token"); nothing about the reason
reaches the caller. A key that cannot be read raises ``PagingTokenUnavailableError`` (HTTP 500).
"""
import base64
import binascii
import json
import os
import re
import time
from typing import Any, Dict, Optional

from common.boundedCall import call_with_deadline
from customLogging.logger import safeLogger
from models.common import VAMSGeneralErrorResponse

logger = safeLogger()

TOKEN_VERSION_PREFIX = "v1."
TOKEN_TTL_SECONDS = 24 * 60 * 60
# The request parameters that move through a listing rather than choose it; they may differ
# between the pages of one listing. "NextToken" is the global execution listing's alias of
# startingToken, "nextToken" the upload session listings' name for it, and "limit" the compliance
# audit listing's alias of maxItems.
PAGING_CONTROL_PARAMETERS = frozenset({"startingToken", "NextToken", "nextToken", "pageSize", "maxItems", "limit"})
# pragma: allowlist nextline secret
SECRET_ARN_ENV = "PAGING_TOKEN_SECRET_ARN"  # nosec B105 - environment variable name, not a secret
INVALID_TOKEN_MESSAGE = "Invalid pagination token"

_AAD_LABEL = b"vams-paging-token/v1\x00"
_HKDF_INFO = b"vams-paging-token/v1"
_NONCE_BYTES = 12
_TAG_BYTES = 16
# Tokens larger than any a listing issues are refused before any work is done. The largest is the
# asset export's, which carries the export's asset tree; its request model caps it at 400,000
# characters (models/assetExport.py MAX_EXPORT_TOKEN_LENGTH), and sealing adds about 70, padding
# up to 85 more.
_MAX_TOKEN_CHARS = 512 * 1024
# The plaintext is padded to a multiple of this many bytes (_padded_plaintext).
_PAD_BYTES = 64

# Per-process state. "key" is the derived AES key and "aead" the AESGCM built from it, both made
# once on the first token issued or read in the process; "client" is the Secrets Manager client.
# A failed read caches no key. "failure" holds the failed read's error message and the monotonic time
# it failed, so reads in the next KEY_FAILURE_RETRY_SECONDS fail at once instead of each waiting out
# the connect timeouts again; after that window the next request reads again.
_state: Dict[str, Any] = {"binding": None, "key": None, "aead": None, "aead_key": None, "client": None,
                          "failure": None}
KEY_FAILURE_RETRY_SECONDS = 5.0
# Total wall-clock budget for one key read across every resolved address and retry. botocore applies
# its connect timeout and attempt count per address, so this outer deadline is what bounds the read.
KEY_READ_DEADLINE_SECONDS = 5.0


class InvalidPagingTokenError(VAMSGeneralErrorResponse):
    """A startingToken this deployment did not issue for this request, or one that has expired."""

    def __init__(self):
        super().__init__(INVALID_TOKEN_MESSAGE, status_code=400)


class PagingTokenUnavailableError(Exception):
    """No token can be issued or read: the request is not bound or the key cannot be read."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _query_scope(event: Dict[str, Any]) -> Dict[str, str]:
    params = event.get("queryStringParameters") if isinstance(event, dict) else None
    if not isinstance(params, dict):
        return {}
    return {
        str(name): "" if value is None else str(value)
        for name, value in params.items()
        if name not in PAGING_CONTROL_PARAMETERS
    }


def bind_request(event: Dict[str, Any], claims_and_roles: Dict[str, Any]) -> None:
    """Record who is listing what for this invocation. Call it before handler code edits the event."""
    tokens = claims_and_roles.get("tokens") if isinstance(claims_and_roles, dict) else None
    user = tokens[0] if isinstance(tokens, list) and tokens and isinstance(tokens[0], str) else None
    if user is None:
        _state["binding"] = None
        return
    request_context = event.get("requestContext") if isinstance(event, dict) else None
    http = request_context.get("http") if isinstance(request_context, dict) else None
    http = http if isinstance(http, dict) else {}
    _state["binding"] = {
        "u": user,
        "m": http.get("method") or "",
        "p": http.get("path") or "",
        "q": _query_scope(event),
    }


def clear_binding() -> None:
    _state["binding"] = None


def _aad(purpose: str) -> bytes:
    binding = _state.get("binding")
    if not binding:
        raise PagingTokenUnavailableError("the request is not bound for paging tokens")
    return _AAD_LABEL + _canonical({**binding, "k": purpose})


def _secrets_client():
    client = _state.get("client")
    if client is None:
        import boto3
        from botocore.config import Config as BotoConfig

        # botocore's standard retry mode (2 attempts with backoff). Short connect and read timeouts
        # bound each attempt; KEY_READ_DEADLINE_SECONDS bounds the whole read, because the timeouts
        # apply per resolved address.
        client = boto3.client(
            "secretsmanager",
            config=BotoConfig(connect_timeout=2, read_timeout=5, retries={"mode": "standard", "max_attempts": 2}),
        )
        _state["client"] = client
    return client


_ERROR_CODE_PATTERN = re.compile(r"[A-Za-z0-9._]{1,64}")


def _failure_label(error: BaseException) -> str:
    """The class name of a failed read, plus the AWS error code for a botocore ClientError
    (for example ``ClientError (AccessDeniedException)``). The code is checked against a
    conservative pattern and is ``Unknown`` otherwise; no ARN, service message or request id."""
    label = type(error).__name__
    try:
        from botocore.exceptions import ClientError
    except ImportError:  # pragma: no cover - botocore ships with boto3
        return label
    if isinstance(error, ClientError):
        response = error.response if isinstance(error.response, dict) else {}
        details = response.get("Error")
        code = details.get("Code") if isinstance(details, dict) else None
        if not (isinstance(code, str) and _ERROR_CODE_PATTERN.fullmatch(code)):
            code = "Unknown"
        label = f"{label} ({code})"
    return label


def _read_secret() -> str:
    secret_arn = os.environ.get(SECRET_ARN_ENV, "")
    if not secret_arn:
        raise PagingTokenUnavailableError(f"{SECRET_ARN_ENV} is not set")
    try:
        client = _secrets_client()
        response = call_with_deadline(client.get_secret_value, KEY_READ_DEADLINE_SECONDS, SecretId=secret_arn)
        value = response.get("SecretString") or ""
    except Exception as e:
        # The error class and AWS error code only: no secret ARN, service error text or request id
        # reaches a log or a caller. The handler's catch-all logs this message once at ERROR.
        raise PagingTokenUnavailableError(f"could not read the paging token key: {_failure_label(e)}") from None
    if not value:
        raise PagingTokenUnavailableError("the paging token key is empty")
    return value


def _derive_key(secret: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_INFO).derive(secret.encode("utf-8"))


def _key() -> bytes:
    key = _state.get("key")
    if key is None:
        failure = _state.get("failure")
        if failure and time.monotonic() - failure[0] < KEY_FAILURE_RETRY_SECONDS:
            raise PagingTokenUnavailableError(failure[1])
        try:
            key = _derive_key(_read_secret())
        except PagingTokenUnavailableError as e:
            _state["failure"] = (time.monotonic(), str(e))
            raise
        _state["failure"] = None
        _state["key"] = key
    return key


def _aesgcm():
    """The process's AESGCM, built once from the derived key (rebuilt only if the key changes)."""
    key = _key()
    aead = _state.get("aead")
    if aead is None or _state.get("aead_key") is not key:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        aead = AESGCM(key)
        _state["aead"] = aead
        _state["aead_key"] = key
    return aead


def _padded_plaintext(cursor: Any, expiry: int) -> bytes:
    """The token's plaintext with "p" filled with spaces to the next multiple of _PAD_BYTES, so a
    token's length tells only which band of _PAD_BYTES its cursor's length falls in."""
    plaintext = _canonical({"c": cursor, "p": "", "x": expiry})
    return _canonical({"c": cursor, "p": " " * (-len(plaintext) % _PAD_BYTES), "x": expiry})


def issue_token(cursor: Any, purpose: str = "list") -> str:
    """The NextToken for ``cursor``, sealed to this request. Raises PagingTokenUnavailableError."""
    aad = _aad(purpose)
    plaintext = _padded_plaintext(cursor, int(time.time()) + TOKEN_TTL_SECONDS)
    nonce = os.urandom(_NONCE_BYTES)
    sealed = _aesgcm().encrypt(nonce, plaintext, aad)
    return TOKEN_VERSION_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii").rstrip("=")


def read_token(token: Any, purpose: str = "list") -> Any:
    """The cursor in a startingToken this deployment issued for this request.

    Raises InvalidPagingTokenError for anything else (another caller, route, query or purpose,
    an edited or hand-made token, an expired one), and PagingTokenUnavailableError when the
    request is not bound or the key cannot be read.
    """
    aad = _aad(purpose)
    if not isinstance(token, str) or not token.startswith(TOKEN_VERSION_PREFIX) or len(token) > _MAX_TOKEN_CHARS:
        logger.warning("Refused a pagination token: not a current token")
        raise InvalidPagingTokenError()
    body = token[len(TOKEN_VERSION_PREFIX):]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        logger.warning("Refused a pagination token: not decodable")
        raise InvalidPagingTokenError() from None
    if len(raw) < _NONCE_BYTES + _TAG_BYTES:
        logger.warning("Refused a pagination token: too short")
        raise InvalidPagingTokenError()
    from cryptography.exceptions import InvalidTag

    aesgcm = _aesgcm()
    try:
        plaintext = aesgcm.decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], aad)
    except InvalidTag:
        logger.warning("Refused a pagination token: not issued for this request")
        raise InvalidPagingTokenError() from None
    try:
        payload = json.loads(plaintext.decode("utf-8"))
        expiry = payload["x"]
        cursor = payload["c"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        logger.warning("Refused a pagination token: malformed")
        raise InvalidPagingTokenError() from None
    if not isinstance(expiry, int) or expiry < int(time.time()):
        logger.warning("Refused a pagination token: expired")
        raise InvalidPagingTokenError()
    return cursor


def read_optional_token(token: Optional[str], purpose: str = "list") -> Any:
    """``read_token`` for a parameter that may be absent: None or "" reads as no cursor."""
    if token is None or token == "":
        return None
    return read_token(token, purpose)
