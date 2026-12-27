"""APIClient methods of usage metrics and favorites (#3103): the route and verb each sends, the query it
builds, the errors it maps, and the `downloadContext` keyword of the three download methods."""

import inspect
import json
from unittest.mock import MagicMock

import pytest
import requests

from vamscli import constants
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import (
    APIError, AssetNotFoundError, FavoriteLimitError, FavoritesDisabledError, UsageMetricsDisabledError,
)

BASE = "https://api.example.com"
STATE = {"databaseId": "db1", "assetId": "a1", "entityType": "asset", "isFavorite": True,
         "changed": True, "message": "Favorite added"}


def _response(body=None, status=200):
    response = requests.Response()
    response.status_code = status
    response.url = BASE
    response._content = b"" if body is None else json.dumps(body).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    return response


def _client():
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "t"}
    return APIClient(BASE, profile_manager=profile_manager)


class _Wire:
    def __init__(self, monkeypatch, client, response):
        self.sends = []

        def request(method, url, **kwargs):
            self.sends.append((method, url.replace(BASE, ""), kwargs))
            return response

        monkeypatch.setattr(client.session, "request", request)


class TestConstants:
    def test_routes_match_the_backend_routes(self):
        assert constants.API_ASSET_METRICS == "/database/{databaseId}/assets/{assetId}/metrics"
        assert constants.API_ASSET_FILE_METRICS == "/database/{databaseId}/assets/{assetId}/metrics/files"
        assert constants.API_ASSET_FAVORITE == "/database/{databaseId}/assets/{assetId}/favorite"
        assert constants.API_FAVORITES == "/favorites"

    def test_the_feature_switch_mirror(self):
        assert constants.FEATURE_USAGEMETRICS == "USAGEMETRICS"

    def test_download_contexts_are_the_api_values(self):
        assert constants.DOWNLOAD_CONTEXTS == ("standard", "viewer", "preview")

    def test_page_ceilings_match_the_backend_models(self):
        assert constants.USAGE_METRICS_FILES_MAX_ITEMS == 1000
        assert constants.FAVORITES_MAX_ITEMS == 100


class TestMetrics:
    def test_asset_metrics_route(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"databaseId": "db1", "assetId": "a1", "metrics": {}}))
        assert client.get_asset_metrics("db1", "a1")["assetId"] == "a1"
        assert wire.sends[0][:2] == ("GET", "/database/db1/assets/a1/metrics")

    def test_file_metrics_route_and_params(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        client.list_asset_file_metrics("db1", "a1", {"prefix": "m/", "pageSize": 5, "startingToken": "t"})
        assert wire.sends[0][:2] == ("GET", "/database/db1/assets/a1/metrics/files")
        assert wire.sends[0][2]["params"] == {"prefix": "m/", "pageSize": 5, "startingToken": "t"}

    @pytest.mark.parametrize("call", ["get_asset_metrics", "list_asset_file_metrics"])
    def test_404_is_asset_not_found(self, monkeypatch, call):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Asset not found"}, status=404))
        with pytest.raises(AssetNotFoundError):
            getattr(client, call)("db1", "a1")

    @pytest.mark.parametrize("call", ["get_asset_metrics", "list_asset_file_metrics"])
    def test_404_not_found_body_means_usage_metrics_are_off(self, monkeypatch, call):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Not found"}, status=404))
        with pytest.raises(UsageMetricsDisabledError):
            getattr(client, call)("db1", "a1")

    def test_500_is_not_reported_as_zeros(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Internal Server Error"}, status=500))
        with pytest.raises(APIError, match="Server error"):
            client.get_asset_metrics("db1", "a1")

    def test_400_names_the_refused_parameter(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Invalid starting token"}, status=400))
        with pytest.raises(APIError, match="Invalid starting token"):
            client.list_asset_file_metrics("db1", "a1", {"startingToken": "x"})

    def test_an_id_cannot_change_the_route(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({}))
        client.get_asset_metrics("db1", "a/b?c")
        assert "%2F" in wire.sends[0][1]


class TestFavorites:
    def test_add_uses_put_on_the_favorite_route(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response(STATE))
        assert client.add_favorite("db1", "a1")["changed"] is True
        assert wire.sends[0][:2] == ("PUT", "/database/db1/assets/a1/favorite")

    def test_remove_uses_delete_on_the_favorite_route(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({**STATE, "isFavorite": False}))
        assert client.remove_favorite("db1", "a1")["isFavorite"] is False
        assert wire.sends[0][:2] == ("DELETE", "/database/db1/assets/a1/favorite")

    def test_list_route_and_params(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"Items": []}))
        client.list_favorites({"databaseId": "db1", "maxItems": 10, "includeMetrics": "true"})
        assert wire.sends[0][:2] == ("GET", "/favorites")
        assert wire.sends[0][2]["params"] == {"databaseId": "db1", "maxItems": 10, "includeMetrics": "true"}

    def test_the_cap_409_is_a_favorite_limit_error_with_the_servers_text(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "You have reached the limit of 5000 favorites."}, status=409))
        with pytest.raises(FavoriteLimitError, match="limit of 5000") as caught:
            client.add_favorite("db1", "a1")
        assert caught.value.json_error_type == "APIError"

    def test_add_404_with_the_asset_body_is_asset_not_found(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Asset not found"}, status=404))
        with pytest.raises(AssetNotFoundError):
            client.add_favorite("db1", "a1")

    @pytest.mark.parametrize("call", ["add_favorite", "remove_favorite"])
    def test_404_not_found_body_means_favorites_are_off(self, monkeypatch, call):
        """The routes answer 404 "Not found" while usage metrics is off: a stale profile switch."""
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Not found"}, status=404))
        with pytest.raises(FavoritesDisabledError, match="usage metrics is off") as caught:
            getattr(client, call)("db1", "a1")
        assert caught.value.json_error_type == "APIError"

    def test_remove_404_is_always_favorites_off(self, monkeypatch):
        """Remove never reads the asset, so a 404 cannot mean a missing asset."""
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Asset not found"}, status=404))
        with pytest.raises(FavoritesDisabledError):
            client.remove_favorite("db1", "a1")

    def test_list_404_is_favorites_off(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "Not found"}, status=404))
        with pytest.raises(FavoritesDisabledError, match="Check the deployment configuration"):
            client.list_favorites()

    def test_list_400_maps_to_api_error(self, monkeypatch):
        client = _client()
        _Wire(monkeypatch, client, _response({"message": "entityType must be asset"}, status=400))
        with pytest.raises(APIError, match="entityType must be asset"):
            client.list_favorites({"entityType": "file"})


class TestDownloadContext:
    """`standard` is the default and is not sent, so the request is the one an older API has always seen."""

    def _calls(self, client):
        return {
            "file": lambda **kw: client.download_asset_file("db1", "a1", "/m.glb", **kw),
            "bulk": lambda **kw: client.download_asset_files_bulk("db1", "a1", ["/m.glb"], **kw),
            "preview": lambda **kw: client.download_asset_preview("db1", "a1", **kw),
        }

    @pytest.mark.parametrize("which", ["file", "bulk", "preview"])
    def test_default_sends_no_context(self, monkeypatch, which):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"downloadUrl": "https://s3/x"}))
        self._calls(client)[which]()
        assert "downloadContext" not in wire.sends[0][2]["json"]

    @pytest.mark.parametrize("which", ["file", "bulk", "preview"])
    def test_standard_is_not_sent(self, monkeypatch, which):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"downloadUrl": "https://s3/x"}))
        self._calls(client)[which](download_context="standard")
        assert "downloadContext" not in wire.sends[0][2]["json"]

    @pytest.mark.parametrize("which", ["file", "bulk", "preview"])
    @pytest.mark.parametrize("context", ["preview", "viewer"])
    def test_other_contexts_are_sent(self, monkeypatch, which, context):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"downloadUrl": "https://s3/x"}))
        self._calls(client)[which](download_context=context)
        assert wire.sends[0][2]["json"]["downloadContext"] == context

    def test_the_rest_of_the_body_is_unchanged(self, monkeypatch):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({"downloadUrl": "https://s3/x"}))
        client.download_asset_file("db1", "a1", "/m.glb", version_id="v1", download_context="preview")
        assert wire.sends[0][2]["json"] == {
            "downloadType": "assetFile", "key": "/m.glb", "versionId": "v1", "downloadContext": "preview"}

    @pytest.mark.parametrize("which", ["file", "bulk", "preview"])
    def test_an_unknown_context_is_refused_before_a_request(self, monkeypatch, which):
        client = _client()
        wire = _Wire(monkeypatch, client, _response({}))
        with pytest.raises(APIError, match="Invalid download context"):
            self._calls(client)[which](download_context="bogus")
        assert wire.sends == []

    def test_existing_signatures_only_gain_the_keyword(self):
        """The MCP server and the Isaac Sim adapter call these with the old parameters only."""
        old = {
            "download_asset_file": ["database_id", "asset_id", "file_key", "version_id",
                                    "asset_version_id", "asset_version_alias"],
            "download_asset_files_bulk": ["database_id", "asset_id", "file_keys",
                                          "asset_version_id", "asset_version_alias"],
            "download_asset_preview": ["database_id", "asset_id"],
        }
        for name, params_before in old.items():
            params = list(inspect.signature(getattr(APIClient, name)).parameters)[1:]
            assert params[:len(params_before)] == params_before
            assert params[len(params_before):] == ["download_context"]
