"""The CLI refuses data commands against an API older than MINIMUM_API_VERSION (issue #2106).

2.7 moved the comment and subscription routes with no alias, so a 2.6.x API cannot serve this CLI.
The gate lives in `requires_setup_and_auth` and reads the API version the profile stored at setup or
login: no extra request. The refusal is a version mismatch, printed under "Version Mismatch", and its
advice names the profile to sign in to again. `auth login` and `setup` stay usable against an older API.

A profile with no stored version (set up by an older CLI) or an unreadable one is never blocked.
"""

from unittest.mock import Mock, MagicMock, patch

import click
import pytest
import requests
from click.testing import CliRunner

from vamscli.constants import MINIMUM_API_VERSION
from vamscli.main import cli
from vamscli.utils.api_client import (
    APIClient, api_version_is_too_old, api_version_too_old_message,
)
from vamscli.utils.decorators import requires_setup_and_auth
from vamscli.utils.exceptions import APIUnavailableError, VersionMismatchError

BASE = "https://api.example.com"


def test_minimum_is_2_7():
    assert MINIMUM_API_VERSION == "2.7"


@pytest.mark.parametrize("version,too_old", [
    ("2.6.7", True), ("2.6.8", True), ("2.2", True), ("2.5.0", True),
    ("2.7.0", False), ("2.7", False), ("2.8.1", False), ("3.0.0", False),
    ("unknown", False), ("2.7.0-rc1", False), (None, False), ("", False),
])
def test_version_comparison(version, too_old):
    assert api_version_is_too_old(version) is too_old


def test_message_is_clear():
    message = api_version_too_old_message("2.6.7", "lab")
    assert "VAMS API version 2.6.7 detected" in message
    assert "requires VAMS version 2.7 or higher" in message
    assert "comment and subscription routes" in message
    assert "matches the deployed VAMS version" in message
    assert "run 'vamscli --profile lab auth login'" in message


# --- the gate through a real decorated command -------------------------------------------------


def _probe_command(config):
    pm = MagicMock()
    pm.has_config.return_value = True
    pm.load_config.return_value = config
    pm.profile_name = "lab"
    calls = []

    @click.command()
    @click.pass_context
    @requires_setup_and_auth
    def probe(ctx):
        calls.append(1)

    return probe, pm, calls


@pytest.mark.parametrize("stored", ["2.6.7", "2.6.8", "2.2"])
def test_a_command_is_refused_against_a_stored_2_6_version(stored):
    probe, pm, calls = _probe_command({"api_gateway_url": BASE, "api_version": stored})
    with patch("vamscli.utils.decorators.get_profile_manager_from_context", return_value=pm):
        result = CliRunner().invoke(probe, [])
    assert isinstance(result.exception, VersionMismatchError)
    assert not isinstance(result.exception, APIUnavailableError)
    assert f"VAMS API version {stored} detected" in str(result.exception)
    assert "run 'vamscli --profile lab auth login'" in str(result.exception)
    assert calls == []


@pytest.mark.parametrize("config", [
    {"api_gateway_url": BASE, "api_version": "2.7.0"},
    {"api_gateway_url": BASE, "api_version": "2.8.0"},
    {"api_gateway_url": BASE},                      # profile set up by an older CLI: not blocked
    {"api_gateway_url": BASE, "api_version": "unknown"},
], ids=["2.7.0", "2.8.0", "no-stored-version", "unreadable-version"])
def test_a_command_runs_when_the_version_is_ok_or_unknown(config):
    probe, pm, calls = _probe_command(config)
    with patch("vamscli.utils.decorators.get_profile_manager_from_context", return_value=pm):
        result = CliRunner().invoke(probe, [])
    assert result.exception is None, result.output
    assert calls == [1]


def test_a_real_command_is_refused_and_makes_no_request(cli_runner, generic_command_mocks):
    with generic_command_mocks("comment") as mocks:
        mocks["profile_manager"].load_config.return_value = {
            "api_gateway_url": BASE, "api_version": "2.6.7"}
        result = cli_runner.invoke(cli, ["comment", "list", "-d", "db", "-a", "as"])
        assert result.exit_code != 0
        assert isinstance(result.exception, VersionMismatchError)
        assert "VAMS API version 2.6.7 detected" in str(result.exception)
        mocks["api_client"].list_asset_comments.assert_not_called()
        mocks["api_client"].check_api_availability.assert_not_called()


# --- login and setup stay usable against an older API --------------------------------------------


def _real_client_reporting(monkeypatch, version):
    client = APIClient(BASE, profile_manager=MagicMock())
    response = MagicMock(status_code=200)
    response.json.return_value = {"version": version}
    monkeypatch.setattr(client.session, "get", lambda *a, **k: response)
    return client


@pytest.mark.parametrize("version", ["2.6.7", "2.5.0"])
def test_the_availability_check_does_not_refuse_an_older_api(monkeypatch, version):
    result = _real_client_reporting(monkeypatch, version).check_api_availability()
    assert result == {"available": True, "version": version, "compatible": False}


def test_the_unused_compatibility_helper_is_gone():
    assert not hasattr(APIClient, "_is_version_compatible")


def _real_client_answering(monkeypatch, response):
    client = APIClient(BASE, profile_manager=MagicMock())
    monkeypatch.setattr(client.session, "get", lambda *a, **k: response)
    return client


def test_a_missing_version_endpoint_does_not_blame_the_api_version(monkeypatch):
    response = MagicMock(status_code=404)
    with pytest.raises(APIUnavailableError) as excinfo:
        _real_client_answering(monkeypatch, response).check_api_availability()
    message = str(excinfo.value)
    assert "VAMS API version endpoint not found (HTTP 404)" in message
    assert "older than" not in message and MINIMUM_API_VERSION not in message


def _http_200(content, content_type):
    response = requests.Response()
    response.status_code = 200
    response.url = BASE + "/api/version"
    response._content = content
    response.headers["Content-Type"] = content_type
    return response


@pytest.mark.parametrize("content,content_type,error", [
    (b"<html><body>Sign in</body></html>", "text/html", "JSONDecodeError"),
    (b"", "application/json", "JSONDecodeError"),
    (b"[]", "application/json", "AttributeError"),
], ids=["html-page", "empty-body", "json-list"])
def test_an_unreadable_version_check_does_not_blame_the_api_version(monkeypatch, content, content_type, error):
    """A real 200 whose body is not a JSON object: requests raises its JSONDecodeError (a RequestException
    too) for the first two, and the third parses to a list."""
    response = _http_200(content, content_type)
    with pytest.raises(APIUnavailableError) as excinfo:
        _real_client_answering(monkeypatch, response).check_api_availability()
    message = str(excinfo.value)
    assert message.startswith(f"VAMS API is not responding correctly: its version check could not be read ({error}).")
    assert "vamscli profile info" in message
    assert "older than" not in message and MINIMUM_API_VERSION not in message


@pytest.mark.parametrize("extra", [[], ["--skip-version-check"], ["--json-output"]],
                         ids=["plain", "skip-version-check", "json-output"])
def test_login_works_against_an_older_api(monkeypatch, cli_runner, generic_command_mocks, extra):
    """Real availability check (not mocked) and a 2.6.7 API: login signs in and records the version."""
    with generic_command_mocks("auth") as mocks:
        real = _real_client_reporting(monkeypatch, "2.6.7")
        real.check_version = Mock(return_value={
            "match": False, "cli_version": "2.7.0", "api_version": "2.6.7"})
        real.call_login_profile = Mock(return_value={"success": True})
        real.get_secure_config = Mock(return_value={"enabled": []})
        mocks["patches"]["dec_api"].return_value = real
        mocks["patches"]["cmd_api"].return_value = real
        authenticator = Mock()
        authenticator.authenticate.return_value = {
            "access_token": "t", "refresh_token": "r", "expires_in": 3600}
        with patch("vamscli.commands.auth.get_authenticator", return_value=authenticator):
            result = cli_runner.invoke(
                cli, ["auth", "login", "-u", "u@example.com", "--password-stdin", *extra], input="pw55\n")
        assert result.exit_code == 0, result.output
        assert authenticator.authenticate.call_args.args[1] == "pw55"
        mocks["profile_manager"].record_api_version.assert_called_once_with("2.6.7")


# --- the stored version is written without touching the active profile ----------------------------


def test_record_api_version_rewrites_only_that_key(tmp_path, monkeypatch):
    from vamscli.utils.profile import ProfileManager
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    pm = ProfileManager("p2106")
    pm.save_config({"api_gateway_url": BASE, "cli_version": "2.7.0"})
    with patch.object(pm, "set_active_profile") as set_active:
        pm.record_api_version("2.6.7")
        set_active.assert_not_called()
    assert pm.load_config() == {"api_gateway_url": BASE, "cli_version": "2.7.0", "api_version": "2.6.7"}


def test_record_api_version_without_a_profile_does_nothing(tmp_path, monkeypatch):
    from vamscli.utils.profile import ProfileManager
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    ProfileManager("nothing-here").record_api_version("2.6.7")


def test_a_failed_profile_write_at_login_is_logged_and_login_goes_on(monkeypatch, cli_runner,
                                                                      generic_command_mocks):
    with generic_command_mocks("auth") as mocks:
        real = _real_client_reporting(monkeypatch, "2.7.0")
        real.check_version = Mock(return_value={
            "match": True, "cli_version": "2.7.0", "api_version": "2.7.0"})
        real.call_login_profile = Mock(return_value={"success": True})
        real.get_secure_config = Mock(return_value={"enabled": []})
        mocks["patches"]["dec_api"].return_value = real
        mocks["patches"]["cmd_api"].return_value = real
        mocks["profile_manager"].record_api_version.side_effect = OSError("read-only profile directory")
        mocks["profile_manager"].profile_name = "lab"
        authenticator = Mock()
        authenticator.authenticate.return_value = {
            "access_token": "t", "refresh_token": "r", "expires_in": 3600}
        with patch("vamscli.commands.auth.get_authenticator", return_value=authenticator), \
                patch("vamscli.commands.auth.log_warning") as log_warning:
            result = cli_runner.invoke(
                cli, ["auth", "login", "-u", "u@example.com", "--password-stdin", "--json-output"], input="pw55\n")
        assert result.exit_code == 0, result.output
        log_warning.assert_called_once()
        assert "Could not store the API version in profile 'lab'" in log_warning.call_args.args[0]
        assert "read-only profile directory" in log_warning.call_args.args[0]
