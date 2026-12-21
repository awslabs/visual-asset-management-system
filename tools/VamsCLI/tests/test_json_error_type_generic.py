"""`--json-output` keeps the generic `error_type` for a mapped status; only the message gets specific (owner decision 45).

Before API client methods mapped 400/404 themselves, a command's JSON error was `APIError` for 400, 404, 409
and 5xx, and `PermissionDeniedError` for 403. The methods now raise typed errors for the commands' `except`
clauses, but the JSON `error_type` (and the MCP tools') must not change. These tests replace only
`session.request`, so the whole path from the wire to the printed document is real. The 404 message also
carries the server's own text.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
import requests

from vamscli.main import cli
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import AssetNotFoundError, error_type_name

# (module that builds the client, argv); every command here maps statuses in its client method
COMMANDS = [
    pytest.param("assets", ["assets", "unarchive", "a1", "-d", "db"], id="assets-unarchive"),
    pytest.param("assets", ["assets", "archive", "a1", "-d", "db"], id="assets-archive"),
    pytest.param("database", ["database", "get", "-d", "nope"], id="database-get"),
    pytest.param("tag_type", ["tag-type", "delete", "tt", "--confirm"], id="tag-type-delete"),
    pytest.param("asset_version", ["asset-version", "revert", "-d", "db", "-a", "a1", "-v", "9", "--comment", "c"],
                 id="asset-version-revert"),
]
# What development printed for each status
GENERIC_TYPE = {400: "APIError", 404: "APIError", 409: "APIError", 500: "APIError", 403: "PermissionDeniedError"}


def _response(status):
    response = requests.Response()
    response.status_code = status
    response.reason = {400: "Bad Request", 403: "Forbidden", 404: "Not Found", 409: "Conflict",
                       500: "Server Error"}[status]
    response.url = "https://x.execute-api.us-east-1.amazonaws.com/api/p?token=SECRET123"
    response._content = json.dumps({"message": f"SERVER-MSG-{status}"}).encode()
    response.headers["Content-Type"] = "application/json"
    return response


def _run(cli_runner, mock_profile_manager, monkeypatch, module, argv, status):
    pm = mock_profile_manager
    pm.is_override_token = MagicMock(return_value=False)
    pm.is_token_expired = MagicMock(return_value=False)
    pm.load_auth_profile = MagicMock(return_value={"access_token": "t"})
    client = APIClient("https://api.example.com", profile_manager=pm)
    monkeypatch.setattr(client.session, "request", lambda method, url, **kwargs: _response(status))
    monkeypatch.setattr(client, "_try_refresh_token", lambda token_before=None: False)
    with patch("vamscli.main.ProfileManager", return_value=pm), \
            patch("vamscli.utils.decorators.get_profile_manager_from_context", return_value=pm), \
            patch("vamscli.utils.decorators.APIClient", return_value=client), \
            patch(f"vamscli.commands.{module}.get_profile_manager_from_context", return_value=pm), \
            patch(f"vamscli.commands.{module}.APIClient", return_value=client):
        return cli_runner.invoke(cli, argv + ["--json-output"], catch_exceptions=True)


def _document(result):
    """The JSON error the command printed; an error no command caught is run through the global handler's
    own document builder, which is what `main()` prints for it."""
    text = result.output
    if "{" in text:
        return json.JSONDecoder().raw_decode(text[text.index("{"):])[0]
    from vamscli.utils.global_exceptions import _global_error_data

    assert result.exception is not None and not isinstance(result.exception, SystemExit), result.output
    return _global_error_data("Error", str(result.exception), exc=result.exception)


@pytest.mark.parametrize("status", [400, 403, 404, 409, 500])
@pytest.mark.parametrize("module,argv", COMMANDS)
def test_json_error_type_is_the_generic_one_for_every_status(cli_runner, mock_profile_manager, monkeypatch,
                                                              module, argv, status):
    result = _run(cli_runner, mock_profile_manager, monkeypatch, module, argv, status)
    document = _document(result)
    assert document["error_type"] == GENERIC_TYPE[status], document
    assert f"SERVER-MSG-{status}" in document["error"], document
    assert "SECRET123" not in result.output
    assert result.exit_code != 0


def test_a_404_names_the_asset_and_carries_the_server_message(monkeypatch):
    from tests.test_api_client_status_mapping import _Wire, _client, _response as response

    client = _client()
    _Wire(monkeypatch, client, response(404, {"message": "The asset record is unavailable"}))
    with pytest.raises(AssetNotFoundError) as excinfo:
        client.get_asset("db", "a1")
    text = str(excinfo.value)
    assert "Asset 'a1' not found in database 'db'" in text
    assert "The asset record is unavailable" in text
    assert error_type_name(excinfo.value) == "APIError"


def test_a_404_whose_body_has_no_message_keeps_the_cli_wording(monkeypatch):
    from tests.test_api_client_status_mapping import _Wire, _client, _response as response

    client = _client()
    _Wire(monkeypatch, client, response(404, {}))
    with pytest.raises(AssetNotFoundError) as excinfo:
        client.get_asset("db", "a1")
    assert str(excinfo.value) == "Asset 'a1' not found in database 'db'"


def test_a_404_message_already_in_the_wording_is_not_repeated(monkeypatch):
    from tests.test_api_client_status_mapping import _Wire, _client, _response as response

    client = _client()
    _Wire(monkeypatch, client, response(404, {"message": "Asset 'a1' not found"}))
    with pytest.raises(AssetNotFoundError) as excinfo:
        client.get_asset("db", "a1")
    assert str(excinfo.value) == "Asset 'a1' not found in database 'db'"


def test_an_error_without_a_generic_type_reports_its_class():
    assert error_type_name(AssetNotFoundError("x")) == "AssetNotFoundError"
