"""favorites_only and include_metrics on the search tools (#3103): what reaches POST /search, the feature gate
and the star in the trimmed results."""

import pytest

from vams_mcp import server as server_module
from vams_mcp.client import VamsClient

from tests.test_usage_metrics_tools import _client


@pytest.fixture
def searching(monkeypatch):
    client = _client(server_module)
    client.search_enabled.return_value = True
    client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    client.trim_search_results = VamsClient.trim_search_results
    monkeypatch.setattr(server_module, "CLIENT", client)
    return client


def test_search_assets_sends_both_only_when_asked(searching):
    server_module.search_assets(favorites_only=True, include_metrics=True)
    request = searching.api.search_query.call_args.args[0]
    assert request["favoritesOnly"] is True and request["includeMetrics"] is True
    server_module.search_assets(query="x")
    request = searching.api.search_query.call_args.args[0]
    assert "favoritesOnly" not in request and "includeMetrics" not in request


def test_search_files_sends_favorites_only(searching):
    server_module.search_files(favorites_only=True)
    assert searching.api.search_query.call_args.args[0]["favoritesOnly"] is True


@pytest.mark.parametrize("tool", ["search_assets", "search_files"])
def test_favorites_only_stops_before_any_request_when_the_switch_is_off(monkeypatch, tool):
    client = _client(server_module, on=False)
    client.search_enabled.return_value = True
    monkeypatch.setattr(server_module, "CLIENT", client)
    out = getattr(server_module, tool)(favorites_only=True)
    assert out["error_type"] == "FeatureDisabledError"
    client.api.search_query.assert_not_called()


def test_the_star_survives_the_trim():
    raw = {"hits": {"total": {"value": 2}, "hits": [
        {"_id": "db#a", "_source": {"str_assetid": "a"}, "isFavorite": True},
        {"_id": "db#b", "_source": {"str_assetid": "b"}}]}}
    out = VamsClient.trim_search_results(raw)
    assert out["results"][0]["isFavorite"] is True and "isFavorite" not in out["results"][1]
