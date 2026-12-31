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


# --- Total Downloads / Last Upload Date, file includeMetrics, natural-language parity (#3103) ---

def _filters(client):
    return [f["query_string"]["query"] for f in client.api.search_query.call_args.args[0].get("filters", [])]


def test_downloads_and_upload_ranges_become_filters(searching):
    server_module.search_assets(downloads_max=5, last_upload_from="2026-12-01", last_upload_to="2026-12-30")
    assert _filters(searching) == [
        "(num_um_dl_count:[* TO 5] OR (*:* AND NOT _exists_:num_um_dl_count))",
        'date_um_ul_last:["2026-12-01" TO "2026-12-30"]',
    ]
    server_module.search_files(downloads_min=3, include_metrics=True)
    request = searching.api.search_query.call_args.args[0]
    assert _filters(searching) == ["num_um_dl_count:[3 TO *]"] and request["includeMetrics"] is True


def test_nothing_new_is_sent_without_the_parameters(searching):
    server_module.search_files(query="x")
    request = searching.api.search_query.call_args.args[0]
    assert "includeMetrics" not in request and not any("um_" in str(f) for f in request.get("filters", []))


def test_bad_ranges_are_refused_before_a_request(searching):
    for kwargs in ({"downloads_min": 5, "downloads_max": 2}, {"downloads_min": -1}, {"last_upload_from": "soon"}):
        out = server_module.search_assets(**kwargs)
        assert out.get("error") or out.get("error_type")
    searching.api.search_query.assert_not_called()


@pytest.fixture
def nlp(monkeypatch):
    client = _client(server_module)
    client.api.search_nlp.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    client.trim_search_results = VamsClient.trim_search_results
    monkeypatch.setattr(server_module, "CLIENT", client)
    return client


def test_search_nlp_sends_the_usage_fields_only_when_asked(nlp):
    server_module.search_nlp(query="pump")
    request = nlp.api.search_nlp.call_args.args[0]
    assert not {"favoritesOnly", "includeMetrics", "totalDownloadsMin", "lastUploadFrom"} & set(request)
    server_module.search_nlp(query="pump", entity_type="asset", favorites_only=True, include_metrics=True,
                             downloads_min=2, downloads_max=8, last_upload_from="2026-12-01",
                             last_upload_to="2026-12-30")
    request = nlp.api.search_nlp.call_args.args[0]
    assert request["favoritesOnly"] is True and request["includeMetrics"] is True
    assert (request["totalDownloadsMin"], request["totalDownloadsMax"]) == (2, 8)
    assert (request["lastUploadFrom"], request["lastUploadTo"]) == ("2026-12-01", "2026-12-30")


def test_search_nlp_last_upload_needs_assets(nlp):
    out = server_module.search_nlp(query="pump", last_upload_from="2026-12-01")
    assert out.get("error") or out.get("error_type")
    nlp.api.search_nlp.assert_not_called()
