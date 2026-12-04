"""
Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: Apache-2.0

A sign-in records the user's login profile the way the web application does.

call_login_profile validates the sign-in with GET /auth/loginProfile/{userId}. When the stored profile
has no email, it sends the web application's sign-in POST to the same route, with no body, so the API
writes the profile from the verified token's claims. These tests hold that:

* a profile that already has an email is only read;
* an Amazon Cognito sign-in sends its ID token on the POST, any other sign-in the credential the GET used;
* the CLI never sends an email of its own;
* a VAMS API key, saved or injected, sends the GET only, exactly as before;
* a profile written without an email is reported as such, and a failed POST does not fail the sign-in;
* the sign-in commands warn in those two cases and stay silent otherwise.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
import requests
from click.testing import CliRunner

from vamscli.commands.auth import NO_PROFILE_EMAIL_WARNING, warn_on_login_profile
from vamscli.main import cli
from vamscli.utils.api_client import APIClient

BASE = "https://abc123.execute-api.us-west-2.amazonaws.com/api"
ACCESS_TOKEN = "eyJhbGciOiJSUzI1NiJ9.eyJ0b2tlbl91c2UiOiJhY2Nlc3MifQ.c2lnLWFjY2Vzcw"  # pragma: allowlist secret - token stub: one-claim payload, signature is a word
ID_TOKEN = "eyJhbGciOiJSUzI1NiJ9.eyJ0b2tlbl91c2UiOiJpZCJ9.c2lnLWlk"  # pragma: allowlist secret - token stub: one-claim payload, signature is a word
OVERRIDE_TOKEN = "eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiJleHRlcm5hbCJ9.c2lnLWV4dA"  # pragma: allowlist secret - token stub: one-claim payload, signature is a word
API_KEY = "vams_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCdEfGhIjKlMnOp"  # pragma: allowlist secret - placeholder key: the vams_ prefix and the alphabet in order
PROFILE_PATH = "/api/auth/loginProfile/reviewer-1"


def _response(body, status=200):
    response = requests.Response()
    response.status_code = status
    response.reason = {200: "OK", 403: "Forbidden"}.get(status, "")
    response.url = BASE + "/auth/loginProfile/reviewer-1"
    response._content = json.dumps(body).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    return response


class _Wire:
    """Every session's sends, recorded; one response queue per HTTP method."""

    def __init__(self, monkeypatch, **responses):
        self.sends = []
        self._responses = {method.upper(): list(queue) for method, queue in responses.items()}

        def request(session, method, url, headers=None, **kwargs):
            self.sends.append({"method": method, "url": url, "headers": dict(headers or {}), "kwargs": kwargs})
            return self._responses[method].pop(0)

        monkeypatch.setattr(requests.Session, "request", request)

    def methods(self):
        return [send["method"] for send in self.sends]

    def bearer(self, index):
        return self.sends[index]["headers"].get("Authorization")


def _profile_manager(auth_profile, override=False):
    pm = MagicMock()
    pm.load_auth_profile.return_value = auth_profile
    pm.is_override_token.return_value = override
    pm.is_token_expired.return_value = False
    return pm


def _cognito_client():
    pm = _profile_manager({"access_token": ACCESS_TOKEN, "id_token": ID_TOKEN,
                           "refresh_token": "refresh", "user_id": "reviewer-1"})
    return APIClient(BASE, profile_manager=pm), pm


def _override_client(token):
    pm = _profile_manager({"token_type": "override", "access_token": token, "user_id": "reviewer-1"},
                          override=True)
    return APIClient(BASE, profile_manager=pm), pm


class TestProfileWithEmailIsOnlyRead:
    def test_cognito_sign_in_with_stored_email_sends_only_the_get(self, monkeypatch):
        client, _ = _cognito_client()
        wire = _Wire(monkeypatch, get=[_response({"userId": "reviewer-1", "email": "r1@example.com"})])

        result = client.call_login_profile("reviewer-1")

        assert wire.methods() == ["GET"]
        assert wire.bearer(0) == f"Bearer {ACCESS_TOKEN}"
        assert result["email_recorded"] is True
        assert result["success"] is True


class TestProfileWithoutEmailIsRecorded:
    def test_cognito_sign_in_posts_with_the_id_token_and_no_body(self, monkeypatch):
        client, _ = _cognito_client()
        wire = _Wire(monkeypatch,
                     get=[_response({"userId": "reviewer-1"})],
                     post=[_response({"userId": "reviewer-1", "email": "r1@example.com"})])

        result = client.call_login_profile("reviewer-1")

        assert wire.methods() == ["GET", "POST"]
        assert wire.bearer(0) == f"Bearer {ACCESS_TOKEN}"
        assert wire.bearer(1) == f"Bearer {ID_TOKEN}"
        assert wire.sends[1]["url"].endswith(PROFILE_PATH)
        assert "json" not in wire.sends[1]["kwargs"] and "data" not in wire.sends[1]["kwargs"]
        assert result["email_recorded"] is True

    def test_blank_stored_email_is_recorded_too(self, monkeypatch):
        client, _ = _cognito_client()
        wire = _Wire(monkeypatch,
                     get=[_response({"userId": "reviewer-1", "email": "  "})],
                     post=[_response({"userId": "reviewer-1", "email": "r1@example.com"})])

        assert client.call_login_profile("reviewer-1")["email_recorded"] is True
        assert wire.methods() == ["GET", "POST"]

    def test_override_sign_in_posts_with_the_override_token(self, monkeypatch):
        client, _ = _override_client(OVERRIDE_TOKEN)
        wire = _Wire(monkeypatch,
                     get=[_response({"userId": "reviewer-1"})],
                     post=[_response({"userId": "reviewer-1", "email": "r1@example.com"})])

        result = client.call_login_profile("reviewer-1")

        assert wire.methods() == ["GET", "POST"]
        assert wire.bearer(1) == f"Bearer {OVERRIDE_TOKEN}"
        assert result["email_recorded"] is True

    def test_injected_jwt_posts_with_that_token(self, monkeypatch):
        client = APIClient(BASE, bearer_token=OVERRIDE_TOKEN)
        wire = _Wire(monkeypatch,
                     get=[_response({"userId": "reviewer-1"})],
                     post=[_response({"userId": "reviewer-1", "email": "r1@example.com"})])

        assert client.call_login_profile("reviewer-1")["email_recorded"] is True
        assert wire.bearer(1) == f"Bearer {OVERRIDE_TOKEN}"


class TestSignInWithoutEmail:
    @pytest.mark.parametrize("written", [{"userId": "reviewer-1", "email": ""}, {"userId": "reviewer-1"}])
    def test_cognito_user_without_email_is_reported_with_no_email(self, monkeypatch, written):
        client, _ = _cognito_client()
        wire = _Wire(monkeypatch, get=[_response({"userId": "reviewer-1"})], post=[_response(written)])

        result = client.call_login_profile("reviewer-1")

        assert wire.methods() == ["GET", "POST"]
        assert result["email_recorded"] is False
        assert "profile_record_error" not in result

    def test_external_token_without_email_claim_is_reported_with_no_email(self, monkeypatch):
        client, _ = _override_client(OVERRIDE_TOKEN)
        _Wire(monkeypatch,
              get=[_response({"userId": "reviewer-1"})],
              post=[_response({"userId": "reviewer-1", "email": ""})])

        assert client.call_login_profile("reviewer-1")["email_recorded"] is False


class TestApiKeyIsUnchanged:
    def test_saved_api_key_sends_only_the_get(self, monkeypatch):
        client, _ = _override_client(API_KEY)
        wire = _Wire(monkeypatch, get=[_response({"userId": "reviewer-1"})])

        result = client.call_login_profile("reviewer-1")

        assert wire.methods() == ["GET"]
        assert wire.bearer(0) == f"Bearer {API_KEY}"
        assert result["email_recorded"] is None
        assert "profile_record_error" not in result

    def test_injected_api_key_sends_only_the_get(self, monkeypatch):
        client = APIClient(BASE, bearer_token=API_KEY)
        wire = _Wire(monkeypatch, get=[_response({"userId": "reviewer-1"})])

        assert client.call_login_profile("reviewer-1")["email_recorded"] is None
        assert wire.methods() == ["GET"]


class TestFailedRecordDoesNotFailSignIn:
    def test_refused_post_is_returned_not_raised(self, monkeypatch):
        client, pm = _cognito_client()
        wire = _Wire(monkeypatch,
                     get=[_response({"userId": "reviewer-1"})],
                     post=[_response({"message": "Not Authorized"}, status=403)])

        result = client.call_login_profile("reviewer-1")

        assert wire.methods() == ["GET", "POST"]
        assert result["success"] is True
        assert result["email_recorded"] is None
        assert result["profile_record_error"]
        pm.delete_auth_profile.assert_not_called()


class TestSignInWarnings:
    @pytest.mark.parametrize("result", [
        {"success": True, "email_recorded": True},
        {"success": True, "email_recorded": None},
        MagicMock(),
    ])
    def test_no_warning_when_an_email_is_recorded_or_nothing_was_written(self, result):
        with patch("vamscli.commands.auth.output_warning") as warning:
            warn_on_login_profile(result, "reviewer-1", False)
        warning.assert_not_called()

    def test_profile_without_email_warns_with_the_user_id(self):
        with patch("vamscli.commands.auth.output_warning") as warning:
            warn_on_login_profile({"success": True, "email_recorded": False}, "reviewer-1", False)
        warning.assert_called_once_with(NO_PROFILE_EMAIL_WARNING.format(user_id="reviewer-1"), False)

    def test_failed_record_warns_with_the_reason(self):
        with patch("vamscli.commands.auth.output_warning") as warning:
            warn_on_login_profile({"success": True, "email_recorded": None,
                                   "profile_record_error": "Access forbidden."}, "reviewer-1", False)
        warning.assert_called_once_with("Could not record the user profile: Access forbidden.", False)

    def test_cognito_login_prints_the_no_email_warning(self, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['profile_manager'].load_config.return_value = {
                'api_gateway_url': BASE,
                'amplify_config': {'region': 'us-west-2', 'cognitoUserPoolId': 'us-west-2_pool',
                                   'cognitoAppClientId': 'client'},
            }
            mocks['api_client'].check_version.return_value = {'match': True, 'cli_version': '2.7.0'}
            mocks['api_client'].call_login_profile.return_value = {
                'success': True, 'user_id': 'reviewer-1', 'profile_refreshed': True, 'email_recorded': False}
            with patch('vamscli.commands.auth.get_authenticator') as get_authenticator:
                get_authenticator.return_value.authenticate.return_value = {
                    'access_token': ACCESS_TOKEN, 'id_token': ID_TOKEN, 'expires_in': 3600}
                result = CliRunner().invoke(
                    cli, ['auth', 'login', '-u', 'reviewer-1', '--password-stdin'], input="secret\n")

        assert result.exit_code == 0, result.output
        assert "No email address is recorded for user 'reviewer-1'" in result.output
