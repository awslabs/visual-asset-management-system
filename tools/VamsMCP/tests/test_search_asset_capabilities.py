"""The `asset_capabilities` filter of the `search_assets` tool (#3001).

The filter is asset-only: file records carry no capability, so `search_files` has no such parameter. The
ids here are made up, since the registry is the server's.
"""

import inspect
import json
from unittest.mock import MagicMock

import pytest

from vams_mcp import server


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    client.search_enabled.return_value = True
    client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    monkeypatch.setattr(server, "CLIENT", client)
    return client


def _request(client):
    return client.api.search_query.call_args.args[0]


def test_the_ids_are_sent_as_asset_capabilities(mock_client):
    server.search_assets(query="pump", asset_capabilities=["alphaCap", "betaCap"])
    assert _request(mock_client)["assetCapabilities"] == ["alphaCap", "betaCap"]


@pytest.mark.parametrize("value", [None, []])
def test_without_ids_the_request_has_no_field(mock_client, value):
    server.search_assets(query="pump", asset_capabilities=value)
    assert "assetCapabilities" not in _request(mock_client)


@pytest.mark.parametrize(
    "bad", [["Bad-Id"], ["ab"], ["sameCap", "sameCap"], [f"cap{i:03d}" for i in range(33)]]
)
def test_a_malformed_repeated_or_oversized_list_is_refused_before_the_call(mock_client, bad):
    result = server.search_assets(query="pump", asset_capabilities=bad)
    assert result["error_type"] == "ValueError"
    mock_client.api.search_query.assert_not_called()


def test_search_files_and_find_and_summarize_have_no_capability_parameter():
    assert "asset_capabilities" not in inspect.signature(server.search_files).parameters
    assert "asset_capabilities" not in inspect.signature(server.find_and_summarize).parameters


def test_the_tool_schema_lists_the_parameter_and_the_description_names_it():
    assert "asset_capabilities" in inspect.signature(server.search_assets).parameters
    assert "asset_capabilities" in (server.search_assets.__doc__ or "")


def test_a_deployment_with_search_off_keeps_the_existing_error(mock_client):
    mock_client.search_enabled.return_value = False
    result = server.search_assets(query="pump", asset_capabilities=["alphaCap"])
    assert result["error_type"] == "SearchDisabledError"
    mock_client.api.search_query.assert_not_called()


def test_the_generic_400_for_an_unknown_id_reaches_the_agent(monkeypatch):
    import requests
    from unittest.mock import Mock
    from vamscli.utils.api_client import APIClient

    api = APIClient("https://example.invalid/api", Mock())
    monkeypatch.setattr(api, "_validate_token_before_request", lambda include_auth: None)
    monkeypatch.setattr(api, "_get_headers", lambda include_auth: {})
    response = requests.Response()
    response.status_code = 400
    message = "A requested capability is not available in this deployment."
    response._content = json.dumps({"message": message, "code": "CAPABILITY_NOT_AVAILABLE"}).encode()
    response.headers["Content-Type"] = "application/json"
    response.url = "https://example.invalid/api/search"
    monkeypatch.setattr(api.session, "request", Mock(return_value=response))
    client = MagicMock()
    client.search_enabled.return_value = True
    client.api = api
    monkeypatch.setattr(server, "CLIENT", client)
    result = server.search_assets(query="pump", asset_capabilities=["unknownCap"])
    assert result["error"] == f"Invalid search parameters: {message}"
