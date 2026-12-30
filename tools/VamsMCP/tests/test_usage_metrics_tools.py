"""The favorites and usage metrics tools (#3151): gate tiers, annotations, the requests that reach the
APIClient, paging, the switch-off answer, error mapping, tool sets and the include_metrics parameters."""

import importlib
import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vams_mcp import server as server_module
from vams_mcp import toolsets
from vams_mcp.annotations import READ, WRITE
from vamscli.utils.exceptions import (
    APIError,
    AssetNotFoundError,
    FavoriteLimitError,
    FavoritesDisabledError,
)

README = Path(server_module.__file__).resolve().parents[1] / "README.md"
GATE_VARS = ("VAMS_ENABLE_WRITES", "VAMS_ENABLE_DESTRUCTIVE")
READ_TOOLS = ("list_favorites", "get_asset_metrics", "list_file_metrics")
WRITE_TOOLS = ("favorite_asset", "unfavorite_asset")


def _client(module, switches_read=True, on=True):
    client = MagicMock()
    client.config = module.CONFIG
    client.unwrap_message = module.VamsClient.unwrap_message
    client.paginate = lambda *a, **k: module.VamsClient.paginate(client, *a, **k)
    client.feature_switches.return_value = {"has_feature_switches": switches_read}
    client.has_feature.return_value = on
    client.require_feature = lambda name, message: module.VamsClient.require_feature(client, name, message)
    return client


@pytest.fixture
def reads(monkeypatch):
    client = _client(server_module)
    monkeypatch.setattr(server_module, "CLIENT", client)
    return client


@pytest.fixture
def gated(monkeypatch):
    """The server reloaded with the write gate on and a mocked client; restored afterwards."""
    os.environ["VAMS_ENABLE_WRITES"] = "true"
    importlib.reload(server_module)
    try:
        assert server_module.CONFIG.enable_writes and not server_module.CONFIG.enable_destructive
        client = _client(server_module)
        monkeypatch.setattr(server_module, "CLIENT", client)
        yield server_module, client
    finally:
        for name in GATE_VARS:
            os.environ.pop(name, None)
        importlib.reload(server_module)


def _source():
    return server_module.__loader__.get_source(server_module.__name__).splitlines()


def _line_of(text):
    return next(i for i, line in enumerate(_source()) if line.startswith(text))


def _def_line(name):
    return next(i for i, line in enumerate(_source()) if re.match(rf"\s*def {name}\(", line))


def _params(call):
    return call.args[-1] if call.args and isinstance(call.args[-1], dict) else call.kwargs


# --- Gates, annotations, registration ---------------------------------------


def test_tools_sit_in_their_tiers():
    writes = _line_of("if CONFIG.enable_writes:")
    destructive = _line_of("if CONFIG.enable_destructive:")
    for name in READ_TOOLS:
        assert _def_line(name) < writes, f"{name} is a read tool"
    for name in WRITE_TOOLS:
        assert writes < _def_line(name) < destructive, f"{name} belongs to the write tier, not the destructive one"


@pytest.mark.asyncio
async def test_writes_off_registers_only_the_reads():
    names = {tool.name for tool in await server_module.mcp.list_tools()}
    assert set(READ_TOOLS) <= names
    assert not names & set(WRITE_TOOLS)


@pytest.mark.asyncio
async def test_annotations_and_titles(gated):
    module, _ = gated
    tools = {tool.name: tool for tool in await module.mcp.list_tools()}
    for name in READ_TOOLS + WRITE_TOOLS:
        assert tools[name].title, name
    for name in READ_TOOLS:
        assert module._READ_ONLY_TOOLS[name] is True
        assert tools[name].annotations == READ
    for name in WRITE_TOOLS:
        assert module._READ_ONLY_TOOLS[name] is False
        assert tools[name].annotations == WRITE


def test_the_write_tools_are_in_the_gated_tuple_of_the_gated_tests():
    text = (Path(__file__).parent / "test_gated_tools.py").read_text(encoding="utf-8")
    for name in WRITE_TOOLS:
        assert f'"{name}"' in text


# --- Tool sets -----------------------------------------------------------------


def test_reads_are_in_consumer_and_writes_only_in_operator():
    for name in READ_TOOLS:
        assert name in toolsets.CONSUMER and name in toolsets.OPERATOR
    for name in WRITE_TOOLS:
        assert name not in toolsets.CONSUMER, "consumer takes reads only"
        assert name in toolsets.OPERATOR
        assert name not in toolsets.ADMIN


def test_no_set_passes_the_tool_limit_with_the_new_tools():
    for name, members in toolsets.TOOLSETS.items():
        assert len(members) <= toolsets.MAX_TOOLS_PER_SET, name
    assert len(toolsets.CONSUMER) <= toolsets.MAX_TOOLS_PER_SET
    assert len(toolsets.OPERATOR) <= toolsets.MAX_TOOLS_PER_SET


def test_the_outcome_check_of_each_write_is_a_favorites_read():
    for name in WRITE_TOOLS:
        assert server_module.outcome_check_tool(name) == "list_favorites"


# --- list_favorites --------------------------------------------------------------


def test_list_favorites_sends_the_route_parameters_and_pages(reads):
    reads.api.list_favorites.side_effect = [
        {"Items": [{"databaseId": "d", "assetId": "a1"}], "NextToken": "t1"},
        {"Items": [{"databaseId": "d", "assetId": "a2"}]},
    ]
    result = server_module.list_favorites(database_id="d", include_metrics=True)
    assert [r["assetId"] for r in result["Items"]] == ["a1", "a2"]
    first, second = (c.args[0] for c in reads.api.list_favorites.call_args_list)
    assert first["databaseId"] == "d" and first["includeMetrics"] == "true"
    assert first["maxItems"] == 100 and "startingToken" not in first
    assert second["startingToken"] == "t1" and second["databaseId"] == "d"


def test_list_favorites_sends_no_optional_parameter_by_default(reads):
    reads.api.list_favorites.return_value = {"Items": []}
    server_module.list_favorites(max_items=7)
    query = reads.api.list_favorites.call_args.args[0]
    assert query == {"maxItems": 7}


def test_list_favorites_marks_a_bounded_walk_and_resumes(reads):
    reads.api.list_favorites.return_value = {"Items": [{"assetId": "a"}], "NextToken": "more"}
    result = server_module.list_favorites(max_items=1, starting_token="resume")
    assert result["truncated"] is True and result["NextToken"] == "more"
    assert reads.api.list_favorites.call_args.args[0]["startingToken"] == "resume"


def test_the_page_size_is_clamped_to_the_route_limit(monkeypatch):
    """VAMS_PAGE_SIZE may be up to 1000; the favorites route accepts at most 100 and refuses more."""
    import dataclasses

    config = dataclasses.replace(server_module.CONFIG, page_size=500)
    client = _client(server_module)
    client.config = config
    client.api.list_favorites.return_value = {"Items": []}
    monkeypatch.setattr(server_module, "CLIENT", client)
    server_module.list_favorites()
    assert client.api.list_favorites.call_args.args[0]["maxItems"] == server_module.FAVORITES_MAX_PAGE == 100


def test_the_file_metrics_page_size_is_clamped_to_the_route_limit(monkeypatch):
    import dataclasses

    client = _client(server_module)
    client.config = dataclasses.replace(server_module.CONFIG, page_size=5000)
    client.api.list_asset_file_metrics.return_value = {"Items": []}
    monkeypatch.setattr(server_module, "CLIENT", client)
    server_module.list_file_metrics("d", "a")
    query = client.api.list_asset_file_metrics.call_args.args[2]
    assert query["pageSize"] == query["maxItems"] == server_module.FILE_METRICS_MAX_PAGE


# --- Switch off -------------------------------------------------------------------


def test_the_preflight_answers_the_plain_message_and_sends_nothing(monkeypatch):
    client = _client(server_module, on=False)
    monkeypatch.setattr(server_module, "CLIENT", client)
    out = server_module.list_favorites()
    assert out["error_type"] == "FeatureDisabledError"
    assert "USAGEMETRICS" in out["error"] and "vamscli" not in out["error"]
    client.api.list_favorites.assert_not_called()


def test_an_unread_snapshot_is_let_through_so_the_api_answers(monkeypatch):
    client = _client(server_module, switches_read=False, on=False)
    client.api.list_favorites.return_value = {"Items": []}
    monkeypatch.setattr(server_module, "CLIENT", client)
    assert "error" not in server_module.list_favorites()
    client.api.list_favorites.assert_called_once()


def test_a_404_from_the_api_while_the_snapshot_says_on_gives_the_same_message(reads):
    reads.api.list_favorites.side_effect = FavoritesDisabledError("run 'vamscli auth login'")
    out = server_module.list_favorites()
    assert out["error_type"] == "FeatureDisabledError"
    assert out["error"] == server_module.FAVORITES_DISABLED_MESSAGE
    assert "vamscli" not in out["error"]


def test_the_metrics_reads_stop_before_any_request_when_the_switch_is_off(monkeypatch):
    client = _client(server_module, on=False)
    monkeypatch.setattr(server_module, "CLIENT", client)
    for out in (server_module.get_asset_metrics("d", "a"), server_module.list_file_metrics("d", "a")):
        assert out["error_type"] == "FeatureDisabledError"
        assert "USAGEMETRICS" in out["error"] and "vamscli" not in out["error"]
    client.api.get_asset_metrics.assert_not_called()
    client.api.list_asset_file_metrics.assert_not_called()


def test_the_metrics_reads_work_when_the_switch_is_on(monkeypatch):
    client = _client(server_module, on=True)
    client.api.get_asset_metrics.return_value = {"databaseId": "d", "assetId": "a", "metrics": {}}
    client.api.list_asset_file_metrics.return_value = {"Items": []}
    monkeypatch.setattr(server_module, "CLIENT", client)
    assert "error" not in server_module.get_asset_metrics("d", "a")
    assert "error" not in server_module.list_file_metrics("d", "a")


@pytest.mark.parametrize("tool, method, args", [("get_asset_metrics", "get_asset_metrics", ("d", "a")),
                                                ("list_file_metrics", "list_asset_file_metrics", ("d", "a"))])
def test_a_metrics_404_with_a_stale_snapshot_gives_the_plain_message(reads, tool, method, args):
    from vamscli.utils.exceptions import UsageMetricsDisabledError
    getattr(reads.api, method).side_effect = UsageMetricsDisabledError("run 'vamscli auth login'")
    out = getattr(server_module, tool)(*args)
    assert out["error_type"] == "FeatureDisabledError"
    assert out["error"] == server_module.USAGE_METRICS_DISABLED_MESSAGE
    assert "vamscli" not in out["error"]


@pytest.mark.parametrize("method, call", [("list_favorites", lambda m: m.list_favorites())])
def test_a_403_on_the_favorites_list_names_the_role_template_step(reads, method, call):
    from vamscli.utils.exceptions import PermissionDeniedError
    getattr(reads.api, method).side_effect = PermissionDeniedError("Access forbidden.")
    out = call(server_module)
    assert out["error_type"] == "PermissionDeniedError"
    assert out["error"] == server_module.FAVORITES_ROLE_MESSAGE
    assert "vamscli" not in out["error"]


# --- Metrics reads ------------------------------------------------------------------


def test_get_asset_metrics_passes_the_answer_through(reads):
    body = {"databaseId": "d", "assetId": "a", "metrics": {"dl": {"count": 3, "fileCount": 2, "lastAt": "t"}}}
    reads.api.get_asset_metrics.return_value = body
    assert server_module.get_asset_metrics("d", "a") == body
    reads.api.get_asset_metrics.assert_called_once_with("d", "a")


def test_get_asset_metrics_maps_not_found_to_data(reads):
    reads.api.get_asset_metrics.side_effect = AssetNotFoundError("Asset 'a' not found in database 'd'")
    out = server_module.get_asset_metrics("d", "a")
    assert out["error_type"] == "AssetNotFoundError" and "not found" in out["error"]


def test_list_file_metrics_sends_prefix_and_pages(reads):
    reads.api.list_asset_file_metrics.side_effect = [
        {"Items": [{"filePath": "m/a.glb", "metrics": {}}], "NextToken": "n"},
        {"Items": [{"filePath": None, "pathHash": "h", "metrics": {}}]},
    ]
    result = server_module.list_file_metrics("d", "a", prefix="m/")
    assert len(result["Items"]) == 2
    first, second = (c.args[2] for c in reads.api.list_asset_file_metrics.call_args_list)
    assert first["prefix"] == "m/" and first["pageSize"] == first["maxItems"]
    assert second["startingToken"] == "n" and second["prefix"] == "m/"
    assert reads.api.list_asset_file_metrics.call_args.args[:2] == ("d", "a")


def test_list_file_metrics_sends_no_prefix_when_none_is_given(reads):
    reads.api.list_asset_file_metrics.return_value = {"Items": []}
    server_module.list_file_metrics("d", "a", max_items=3)
    query = reads.api.list_asset_file_metrics.call_args.args[2]
    assert "prefix" not in query and query["pageSize"] == 3


def test_list_file_metrics_flags_truncation_and_resumes(reads):
    reads.api.list_asset_file_metrics.return_value = {"Items": [{"filePath": "x"}], "NextToken": "k"}
    result = server_module.list_file_metrics("d", "a", max_items=1, starting_token="s")
    assert result["truncated"] is True and result["NextToken"] == "k"
    assert reads.api.list_asset_file_metrics.call_args.args[2]["startingToken"] == "s"


def test_the_items_key_is_the_one_the_route_returns(reads):
    """Both new lists return `Items`: dropping it from the default would read an empty page."""
    reads.api.list_asset_file_metrics.return_value = {"Items": [{"filePath": "x"}]}
    reads.api.list_favorites.return_value = {"Items": [{"assetId": "a"}]}
    assert server_module.list_file_metrics("d", "a")["count"] == 1
    assert server_module.list_favorites()["count"] == 1


# --- Writes ---------------------------------------------------------------------------


def test_favorite_asset_sends_one_add(gated):
    module, client = gated
    body = {"databaseId": "d", "assetId": "a", "isFavorite": True, "changed": False, "message": "Already a favorite"}
    client.api.add_favorite.return_value = body
    assert module.favorite_asset("d", "a") == body
    client.api.add_favorite.assert_called_once_with("d", "a")


def test_unfavorite_asset_sends_one_remove(gated):
    module, client = gated
    body = {"databaseId": "d", "assetId": "a", "isFavorite": False, "changed": True, "message": "Removed"}
    client.api.remove_favorite.return_value = body
    assert module.unfavorite_asset("d", "a") == body
    client.api.remove_favorite.assert_called_once_with("d", "a")


@pytest.mark.parametrize("tool, method", [("favorite_asset", "add_favorite"), ("unfavorite_asset", "remove_favorite")])
def test_a_switched_off_deployment_stops_a_write_before_any_request(gated, tool, method):
    module, client = gated
    client.has_feature.return_value = False
    out = getattr(module, tool)("d", "a")
    assert out["error_type"] == "FeatureDisabledError" and "USAGEMETRICS" in out["error"]
    getattr(client.api, method).assert_not_called()


@pytest.mark.parametrize("tool, method", [("favorite_asset", "add_favorite"), ("unfavorite_asset", "remove_favorite")])
def test_a_route_404_with_a_stale_snapshot_gives_the_plain_message(gated, tool, method):
    module, client = gated
    getattr(client.api, method).side_effect = FavoritesDisabledError("run 'vamscli auth login' to refresh")
    out = getattr(module, tool)("d", "a")
    assert out["error"] == module.FAVORITES_DISABLED_MESSAGE


@pytest.mark.parametrize("tool, method", [("favorite_asset", "add_favorite"), ("unfavorite_asset", "remove_favorite")])
def test_a_403_on_a_favorite_write_names_the_role_template_step(gated, tool, method):
    from vamscli.utils.exceptions import PermissionDeniedError
    module, client = gated
    getattr(client.api, method).side_effect = PermissionDeniedError("Access forbidden.")
    out = getattr(module, tool)("d", "a")
    assert out["error_type"] == "PermissionDeniedError"
    assert out["error"] == module.FAVORITES_ROLE_MESSAGE


def test_the_favorites_limit_is_returned_as_data(gated):
    module, client = gated
    client.api.add_favorite.side_effect = FavoriteLimitError("Favorites limit reached (5000)")
    out = module.favorite_asset("d", "a")
    assert out["error_type"] == "FavoriteLimitError" and "limit" in out["error"].lower()


def test_a_missing_asset_is_returned_as_data(gated):
    module, client = gated
    client.api.add_favorite.side_effect = AssetNotFoundError("Asset 'a' not found in database 'd'")
    assert module.favorite_asset("d", "a")["error_type"] == "AssetNotFoundError"


def test_a_throttled_call_is_returned_as_data_and_not_retried_by_the_tool(gated):
    module, client = gated
    client.api.add_favorite.side_effect = APIError("Too many requests (429)")
    out = module.favorite_asset("d", "a")
    assert "429" in out["error"] and client.api.add_favorite.call_count == 1


# --- include_metrics on the existing lists ----------------------------------------------------


def test_list_databases_forwards_include_metrics_only_when_asked(reads):
    reads.api.list_databases.return_value = {"Items": [{"databaseId": "d", "metrics": {"dl": {"count": 1}}}]}
    result = server_module.list_databases(include_metrics=True)
    assert result["Items"][0]["metrics"] == {"dl": {"count": 1}}
    assert reads.api.list_databases.call_args.kwargs["params"]["includeMetrics"] == "true"
    server_module.list_databases()
    assert "includeMetrics" not in reads.api.list_databases.call_args.kwargs["params"]


def test_list_asset_files_forwards_include_metrics_only_when_asked(reads):
    reads.api.list_asset_files.return_value = {"items": [{"fileName": "a", "metrics": {}}]}
    server_module.list_asset_files("d", "a", include_metrics=True)
    assert reads.api.list_asset_files.call_args.kwargs["params"]["includeMetrics"] == "true"
    server_module.list_asset_files("d", "a")
    assert "includeMetrics" not in reads.api.list_asset_files.call_args.kwargs["params"]


@pytest.mark.parametrize("database_id,route", [("d", "/database/d/assets"), (None, "/assets")])
def test_list_assets_forwards_favorites_only_and_include_metrics_only_when_asked(reads, database_id, route):
    reads.get_json.return_value = {"Items": [{"assetId": "a", "isFavorite": True, "favCount": 2, "metrics": {}}]}
    result = server_module.list_assets(database_id=database_id, favorites_only=True, include_metrics=True)
    assert result["Items"][0]["favCount"] == 2
    assert reads.get_json.call_args.args[0] == route
    params = reads.get_json.call_args.kwargs["params"]
    assert params["favoritesOnly"] == "true" and params["includeMetrics"] == "true"
    server_module.list_assets(database_id=database_id)
    params = reads.get_json.call_args.kwargs["params"]
    assert "favoritesOnly" not in params and "includeMetrics" not in params


def test_list_assets_favorites_only_stops_before_any_request_when_the_switch_is_off(monkeypatch):
    client = _client(server_module, on=False)
    monkeypatch.setattr(server_module, "CLIENT", client)
    out = server_module.list_assets(favorites_only=True)
    assert out["error_type"] == "FeatureDisabledError"
    client.get_json.assert_not_called()


def test_list_assets_include_metrics_alone_is_not_gated(monkeypatch):
    client = _client(server_module, on=False)
    client.get_json.return_value = {"Items": []}
    monkeypatch.setattr(server_module, "CLIENT", client)
    assert "error" not in server_module.list_assets(include_metrics=True)
    client.get_json.assert_called_once()


# --- Descriptions and docs ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_description_starts_with_use_and_is_short(gated):
    module, _ = gated
    tools = {tool.name: tool for tool in await module.mcp.list_tools()}
    for name in READ_TOOLS + WRITE_TOOLS:
        doc = " ".join((tools[name].description or "").split())
        assert doc.startswith("Use ") and len(doc) <= 1200, name


def test_the_reads_are_in_the_readme_auto_approve_and_the_writes_are_not():
    text = README.read_text(encoding="utf-8")
    sample = re.search(r'"autoApprove":\s*\[(.*?)\]', text, re.DOTALL).group(1)
    for name in READ_TOOLS:
        assert f'"{name}"' in sample
    for name in WRITE_TOOLS:
        assert f'"{name}"' not in sample and f"`{name}`" in text


def test_the_docs_site_names_every_new_tool():
    page = (Path(server_module.__file__).resolve().parents[3] / "documentation" / "docusaurus-site" / "docs" / "mcp"
            / "mcp-server.md").read_text(encoding="utf-8")
    for name in READ_TOOLS + WRITE_TOOLS:
        assert f"`{name}`" in page, name
