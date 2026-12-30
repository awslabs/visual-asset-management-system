"""
Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: Apache-2.0

A request the VAMS API redirects (the staged export payload, behind a presigned Amazon S3 URL) can fail
at the host it was redirected to. The error the CLI prints, on the console and under --json-output,
names that host and the status or the failure's type, and none of the URL's query string. The response
log (vamscli.log, and the --verbose echo) keeps the status and the Amazon S3 error code of that answer,
and nothing else of its body.
"""

import json

import pytest
import requests
from requests.adapters import BaseAdapter
from requests.models import Response
from unittest.mock import MagicMock

from vamscli.utils.api_client import APIClient

API_BASE = "https://abc123.execute-api.us-east-1.amazonaws.com/api"
S3_HOST = "aux-bucket.s3.us-east-1.amazonaws.com"
SIGNATURE = "5d41402abc4b2a76b9719d911017c592"  # pragma: allowlist secret - test fixture, a hash or id, not a secret
SESSION_TOKEN = "IQoJb3JpZ2luX2VjEXAMPLESESSIONTOKEN"
STAGED_URL = (
    f"https://{S3_HOST}/vams.assetExports/db1/asset1/deadbeef.json"
    f"?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Security-Token={SESSION_TOKEN}&X-Amz-Signature={SIGNATURE}"
)
ENVELOPE = {"presignedExportPayloadUrl": STAGED_URL, "presignedExportPayloadExpiresIn": 3600}


class _Adapter(BaseAdapter):
    """Answers the VAMS host with a 303 (or with the envelope, when `follow` is False), and the
    Amazon S3 host with `s3_status`, or raises `s3_raises` as the transport would."""

    def __init__(self, follow=True, s3_status=404, s3_raises=None,
                 s3_body=b"<Error><Code>NoSuchKey</Code></Error>"):
        super().__init__()
        self.follow, self.s3_status, self.s3_raises = follow, s3_status, s3_raises
        self.s3_body = s3_body
        self.s3_requests = 0

    def send(self, request, **kwargs):
        response = Response()
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        if "execute-api" in request.url:
            response.status_code = 303 if self.follow else 200
            if self.follow:
                response.headers["Location"] = STAGED_URL
            response._content = json.dumps(ENVELOPE).encode("utf-8")
            return response
        self.s3_requests += 1
        if self.s3_raises is not None:
            # The transport's own message names the full URL, as urllib3's does.
            raise self.s3_raises(
                f"HTTPSConnectionPool(host='{S3_HOST}', port=443): Max retries exceeded with url: "
                f"{request.path_url}",
                request=request,
            )
        response.status_code = self.s3_status
        response._content = self.s3_body
        return response

    def close(self):
        pass


def _client(adapter):
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "test-jwt-token"}
    client = APIClient(API_BASE, profile_manager=profile_manager)
    client.session.mount("https://", adapter)
    return client


def _export_error(adapter):
    with pytest.raises(Exception) as excinfo:
        _client(adapter).export_asset("db1", "asset1", {})
    # The adapter was reached, so the error is the one this test is about.
    assert adapter.s3_requests == 1
    return excinfo.value


def _printed_chain(error):
    """The exceptions a printed traceback shows: the error, then each cause or unsuppressed context."""
    while error is not None:
        yield error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


def _assert_names_only_the_host(error):
    assert S3_HOST in str(error)
    chain = list(_printed_chain(error))
    for raised in chain:
        for secret in (SIGNATURE, SESSION_TOKEN, "deadbeef.json", "X-Amz-"):
            assert secret not in str(raised)
    # The transport's own exception, whose text names the full URL, is not in what a traceback prints.
    assert not any(isinstance(raised, requests.exceptions.RequestException) for raised in chain)


@pytest.mark.parametrize("follow", [True, False], ids=["redirect-followed", "envelope"])
def test_a_status_from_the_redirect_target_names_the_host_and_status(follow):
    error = _export_error(_Adapter(follow=follow, s3_status=404))
    _assert_names_only_the_host(error)
    assert "404" in str(error)


@pytest.mark.parametrize("follow", [True, False], ids=["redirect-followed", "envelope"])
@pytest.mark.parametrize(
    "raised", [requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout]
)
def test_a_failure_to_reach_the_redirect_target_names_the_host_and_failure(follow, raised):
    error = _export_error(_Adapter(follow=follow, s3_raises=raised))
    _assert_names_only_the_host(error)
    assert raised.__name__ in str(error)


def test_a_failure_at_the_api_host_keeps_its_details_without_a_signature():
    """The API host's own connection failure still reports the transport's detail, scrubbed."""

    class _Refusing(BaseAdapter):
        def send(self, request, **kwargs):
            raise requests.exceptions.ConnectionError(
                f"Max retries exceeded with url: {request.path_url}?X-Amz-Signature={SIGNATURE}",
                request=request,
            )

        def close(self):
            pass

    with pytest.raises(Exception) as excinfo:
        _client(_Refusing()).get("/database")
    text = str(excinfo.value)
    assert "Connection error" in text and "Max retries exceeded" in text
    assert SIGNATURE not in text


# The redirect target's own answer. An Amazon S3 error response to a presigned request repeats the
# request's signed parts. Made-up values; the key id is the AWS documentation's example.
KEY_ID = "AKIAIOSFODNN7EXAMPLE"  # pragma: allowlist secret - the AWS documentation's example key id
STRING_TO_SIGN_HASH = "9e0e90d9c76de8fa5b200d8c849cd5b8dc7a3be3951ddb7f6a76b4158342019d"
CANONICAL_REQUEST = (
    "GET\n/vams.assetExports/db1/asset1/deadbeef.json\n"
    f"X-Amz-Algorithm=AWS4-HMAC-SHA256&amp;X-Amz-Credential={KEY_ID}%2F20261220%2Fus-east-1%2Fs3%2Faws4_request"
    f"&amp;X-Amz-Security-Token={SESSION_TOKEN}\nhost:{S3_HOST}\n\nhost\nUNSIGNED-PAYLOAD"
)
CANONICAL_REQUEST_BYTES = " ".join(f"{byte:02x}" for byte in CANONICAL_REQUEST.encode("utf-8"))
SIGNATURE_MISMATCH_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>SignatureDoesNotMatch</Code>'
    "<Message>The request signature we calculated does not match the signature you provided.</Message>"
    f"<AWSAccessKeyId>{KEY_ID}</AWSAccessKeyId>"
    "<StringToSign>AWS4-HMAC-SHA256\n20261220T120000Z\n20261220/us-east-1/s3/aws4_request\n"
    f"{STRING_TO_SIGN_HASH}</StringToSign>"
    f"<SignatureProvided>{SIGNATURE}</SignatureProvided>"
    f"<CanonicalRequest>{CANONICAL_REQUEST}</CanonicalRequest>"
    f"<CanonicalRequestBytes>{CANONICAL_REQUEST_BYTES}</CanonicalRequestBytes>"
    "<RequestId>EXAMPLEREQUEST01</RequestId><HostId>ExampleHostIdValue0123=</HostId></Error>"
).encode("utf-8")
EXPIRED_SESSION_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>ExpiredToken</Code>'
    "<Message>The provided token has expired.</Message>"
    f"<Token-0>{SESSION_TOKEN}</Token-0><RequestId>EXAMPLEREQUEST01</RequestId>"
    "<HostId>ExampleHostIdValue0123=</HostId></Error>"
).encode("utf-8")
NOT_IN_ANY_LOG_LINE = (
    KEY_ID, SIGNATURE, SESSION_TOKEN, STRING_TO_SIGN_HASH, CANONICAL_REQUEST_BYTES[:47],
    "AWSAccessKeyId", "SignatureProvided", "StringToSign", "CanonicalRequest", "Token-0", "HostId",
    "ExampleHostIdValue", "EXAMPLEREQUEST01", "aws4_request", "X-Amz-", "deadbeef.json", "<Error>",
    "signature we calculated",
)


@pytest.fixture
def log_capture(monkeypatch):
    """Every line the response log writes to vamscli.log, with --verbose on so the echo runs too."""
    from vamscli.utils import logging as vamscli_logging

    records = []

    class _FileLog:
        def _record(self, message, *args, **kwargs):
            records.append(str(message))

        debug = info = warning = error = _record

    monkeypatch.setattr(vamscli_logging, "get_logger", lambda: _FileLog())
    monkeypatch.setattr(vamscli_logging, "_verbose_mode", True)
    return records


@pytest.mark.parametrize("status, body, code", [
    (403, SIGNATURE_MISMATCH_BODY, "SignatureDoesNotMatch"),
    (400, EXPIRED_SESSION_BODY, "ExpiredToken"),
    (500, b"\xff\xfe\x00<Error>" + KEY_ID.encode("ascii") + b"\x80\x81</Error>", None),
    (403, b"", None),
    (502, f"<html><body>Bad gateway {KEY_ID} {SIGNATURE}</body></html>".encode("utf-8"), None),
    (403, f"<Error><Code>Not a code {KEY_ID}</Code></Error>".encode("utf-8"), None),
], ids=["signature-mismatch", "expired-session", "not-utf-8", "empty", "html", "code-not-a-code"])
def test_the_redirect_targets_answer_is_logged_by_status_and_code_only(log_capture, capsys, status, body, code):
    error = _export_error(_Adapter(follow=True, s3_status=status, s3_body=body))

    logged = "\n".join(log_capture)
    echoed = capsys.readouterr().err
    printed = "\n".join(str(raised) for raised in _printed_chain(error))
    # Controls: the response was logged and echoed, by its status, so the absences below are not vacuous.
    assert f"API Response: {status}" in logged and "body not logged" in logged
    assert str(status) in echoed and "body not logged" in echoed
    assert str(status) in printed
    if code:
        assert f"Amazon S3 error code {code}" in logged and f"Amazon S3 error code {code}" in echoed
    for text in (logged, echoed, printed):
        for part in NOT_IN_ANY_LOG_LINE:
            assert part not in text, (part, text)


def test_a_staged_payload_fetched_through_the_redirect_is_not_logged(log_capture, capsys):
    payload = {"assets": [{"assetId": "asset1", "note": "STAGED-PAYLOAD-BODY"}], "totalAssetsInTree": 1}
    adapter = _Adapter(follow=True, s3_status=200, s3_body=json.dumps(payload).encode("utf-8"))

    result = _client(adapter).export_asset("db1", "asset1", {})

    assert adapter.s3_requests == 1
    assert result["assets"][0]["note"] == "STAGED-PAYLOAD-BODY"
    logged, echoed = "\n".join(log_capture), capsys.readouterr().err
    assert "API Response: 200" in logged and "body not logged" in logged
    assert "STAGED-PAYLOAD-BODY" not in logged and "STAGED-PAYLOAD-BODY" not in echoed
    assert "Amazon S3 error code" not in logged


def test_an_answer_from_the_api_host_is_still_logged_with_its_body(log_capture):
    """Control: only an answer from another host loses its body in the log."""

    class _Api(BaseAdapter):
        def send(self, request, **kwargs):
            response = Response()
            response.request, response.url, response.status_code = request, request.url, 200
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps({"message": "API-BODY-MARKER"}).encode("utf-8")
            return response

        def close(self):
            pass

    _client(_Api()).get("/database")

    logged = "\n".join(log_capture)
    assert "API-BODY-MARKER" in logged and "body not logged" not in logged
