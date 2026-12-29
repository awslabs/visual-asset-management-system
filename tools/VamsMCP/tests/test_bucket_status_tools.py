"""Bucket status on the MCP surface (#2371, #2372, #2373, #2399): `list_buckets(show_disconnected)`,
`search_nlp(enrich)`, and the `get_database` / `get_asset` result models, which are derived from the
backend response models so a field the API returns is not silently left out."""

import re
from pathlib import Path

import pytest

from vams_mcp import results, server

REPO_ROOT = Path(server.__file__).parents[3]


def _model_fields(path, class_name):
    source = (REPO_ROOT / path).read_text(encoding="utf-8")
    body = re.search(rf"class {class_name}\(BaseModel[^\n]*\n(.*?)\n\n(?:class |#)", source, re.S)
    assert body, f"{class_name} not found in {path}"
    return set(re.findall(r"^    (\w+): ", body.group(1), re.M))


@pytest.fixture
def mock_client(monkeypatch):
    from unittest.mock import MagicMock

    client = MagicMock()
    monkeypatch.setattr(server, "CLIENT", client)
    return client


@pytest.fixture
def real_paginate_client(mock_client):
    mock_client.config = server.CONFIG
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.paginate = lambda *args, **kwargs: server.VamsClient.paginate(mock_client, *args, **kwargs)
    return mock_client


def _params_sent(client):
    return client.api.list_buckets.call_args.kwargs["params"]


def test_list_buckets_hides_disconnected_by_default(real_paginate_client):
    real_paginate_client.api.list_buckets.return_value = {"Items": []}
    server.list_buckets()
    assert "showDisconnected" not in _params_sent(real_paginate_client)
    doc = " ".join((server.list_buckets.__doc__ or "").split())
    assert "hidden unless show_disconnected" in doc and "show_disconnected" in doc and "disconnected" in doc


def test_list_buckets_show_disconnected_sends_the_query_flag_and_keeps_status(real_paginate_client):
    rows = [{"bucketId": "b1", "status": "active"}, {"bucketId": "b2", "status": "disconnected"}]
    real_paginate_client.api.list_buckets.return_value = {"Items": rows}
    result = server.list_buckets(show_disconnected=True)
    assert _params_sent(real_paginate_client)["showDisconnected"] == "true"
    assert [r["status"] for r in result["Items"]] == ["active", "disconnected"]


def test_search_nlp_enrich_is_sent_only_when_turned_off():
    default = server._build_nlp_search_request("q", None, "file", 25, False, None, None, True)
    assert "enrich" not in default
    off = server._build_nlp_search_request("q", None, "file", 25, False, None, None, True, enrich=False)
    assert off["enrich"] is False
    doc = " ".join((server.search_nlp.__doc__ or "").split())
    assert "enrich=False" in doc and "OpenSearch" in doc


def test_database_result_carries_every_field_of_the_backend_model():
    backend = _model_fields("backend/backend/models/databases.py", "GetDatabaseResponseModel")
    assert backend <= set(results.Database.model_fields if hasattr(results.Database, "model_fields")
                          else results.Database.__fields__), backend
    assert "bucketStatus" in backend


def test_asset_result_carries_every_field_of_the_backend_model():
    backend = _model_fields("backend/backend/models/assetsV3.py", "AssetResponseModel")
    fields = set(results.Asset.model_fields if hasattr(results.Asset, "model_fields") else results.Asset.__fields__)
    assert backend <= fields, backend - fields
    assert {"bucketId", "bucketName", "bucketStatus"} <= backend


async def test_get_database_and_get_asset_output_schemas_name_the_bucket_fields():
    tools = {t.name: t for t in await server.mcp.list_tools()}
    db = tools["get_database"].output_schema["properties"]
    asset = tools["get_asset"].output_schema["properties"]
    assert {"bucketStatus", "complianceSchemaName", "complianceAutoEval"} <= set(db)
    assert {"bucketId", "bucketName", "bucketStatus"} <= set(asset)


async def test_the_database_tools_describe_the_bucket_layout():
    # GET /database and GET /database/{databaseId} answer the bucket registration's layout (2.8.0); the tools
    # pass it through as answered, and their output schema describes it (the description budget has no room).
    tools = {t.name: t for t in await server.mcp.list_tools()}
    layout = tools["get_database"].output_schema["properties"]["bucketLayout"]
    assert "{databaseId}/{assetId}" in str(layout)
    assert "bucketLayout" in results.DatabasePage.model_fields["Items"].description
