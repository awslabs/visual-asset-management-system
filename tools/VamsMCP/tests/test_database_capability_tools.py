"""The asset and database capability controls of the MCP tools (issue #2530, slice P3e).

The tools stay generic: ids are plain strings the API validates, and every test uses a synthetic id.
What is pinned here: omitted versus empty lists, the tier and tool set of each tool, the schema text an
agent reads (the refusal codes and the omit/empty rule live in the input schema because the core
description budget has no room), `update_database` being exposed, and a refusal's `code` reaching the
agent as data.
"""

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vamscli.utils.exceptions import InvalidAssetDataError
from vams_mcp import server as server_module
from vams_mcp import toolsets
from tests.test_gated_tools import enabled_server, gated  # noqa: F401  (fixtures)

README_TEXT = (Path(server_module.__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
CODES_OF_THE_ASSET_TOOLS = (
    "CAPABILITY_NOT_AVAILABLE", "CAPABILITY_NOT_ALLOWED_IN_DATABASE", "CAPABILITY_NOT_AVAILABLE_FOR_ASSET",
)


async def _tool(module, name):
    return next(tool for tool in await module.mcp.list_tools() if tool.name == name)


def _wire(tool):
    return tool.model_dump(by_alias=True, exclude_none=True)


# --- create_asset ---------------------------------------------------------------------------------


def test_create_asset_omits_capabilities_when_none(gated):  # noqa: F811
    server, client = gated
    server.create_asset("db1", "My Asset", "A description", asset_capabilities=None)
    assert "assetCapabilities" not in client.api.create_asset.call_args.args[0]


@pytest.mark.parametrize("ids", [[], ["probeCap"], ["probeCap", "otherCap"]])
def test_create_asset_passes_capabilities_including_the_empty_list(gated, ids):  # noqa: F811
    server, client = gated
    server.create_asset("db1", "My Asset", "A description", asset_capabilities=ids)
    assert client.api.create_asset.call_args.args[0]["assetCapabilities"] == ids


def test_update_asset_passes_a_capability_replacement_and_a_clear_through(gated):  # noqa: F811
    server, client = gated
    server.update_asset("db1", "a1", {"assetCapabilities": ["probeCap"]})
    assert client.api.update_asset.call_args.args == ("db1", "a1", {"assetCapabilities": ["probeCap"]})
    server.update_asset("db1", "a1", {"assetCapabilities": []})
    assert client.api.update_asset.call_args.args[2] == {"assetCapabilities": []}


# --- create_database and update_database ----------------------------------------------------------


def test_create_database_omits_the_lists_when_none(gated):  # noqa: F811
    server, client = gated
    server.create_database("db1", "desc", "bucket-1")
    payload = client.api.create_database.call_args.args[0]
    assert "allowedAssetCapabilities" not in payload and "defaultAssetCapabilities" not in payload


def test_create_database_sends_both_lists_and_an_empty_list(gated):  # noqa: F811
    server, client = gated
    server.create_database("db1", "desc", "bucket-1", ["a1c", "b2c"], [])
    payload = client.api.create_database.call_args.args[0]
    assert payload["allowedAssetCapabilities"] == ["a1c", "b2c"]
    assert payload["defaultAssetCapabilities"] == []


def test_update_database_sends_the_database_id_and_only_the_given_fields(gated):  # noqa: F811
    server, client = gated
    server.update_database("db1", description="new text", allowed_asset_capabilities=["a1c"])
    assert client.api.update_database.call_args.args == (
        {"databaseId": "db1", "description": "new text", "allowedAssetCapabilities": ["a1c"]},
    )


def test_update_database_sends_empty_values_that_clear(gated):  # noqa: F811
    server, client = gated
    server.update_database(
        "db1", restrict_metadata_outside_schemas=False, restrict_file_uploads_to_extensions="",
        allowed_asset_capabilities=[], default_asset_capabilities=[],
    )
    assert client.api.update_database.call_args.args[0] == {
        "databaseId": "db1",
        "restrictMetadataOutsideSchemas": False,
        "restrictFileUploadsToExtensions": "",
        "allowedAssetCapabilities": [],
        "defaultAssetCapabilities": [],
    }


def test_update_database_without_a_field_sends_nothing(gated):  # noqa: F811
    server, client = gated
    result = server.update_database("db1")
    assert result["error_type"] == "ValueError" and "at least one field" in result["error"].lower()
    client.api.update_database.assert_not_called()


# --- registration, tiers, tool sets -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_database_is_a_write_tool_with_its_title_and_annotation(enabled_server):  # noqa: F811
    tool = await _tool(enabled_server, "update_database")
    assert tool.title == "Update database"
    hints = _wire(tool)["annotations"]
    assert hints["readOnlyHint"] is False and hints["destructiveHint"] is False
    assert hints["openWorldHint"] is False


@pytest.mark.asyncio
async def test_update_database_is_absent_without_the_writes_gate(server_with_switches):
    with server_with_switches([]) as reloaded:
        names = {tool.name for tool in await reloaded.mcp.list_tools()}
    assert "update_database" not in names and "create_database" not in names


def test_the_tool_sets_hold_the_capability_writes():
    assert {"create_asset", "update_asset"} <= toolsets.OPERATOR
    assert {"create_database", "update_database"} <= toolsets.ADMIN
    assert "update_database" not in toolsets.OPERATOR | toolsets.CONSUMER


def test_update_database_is_no_longer_a_recorded_gap():
    from tests import api_coverage

    assert "update_database" not in api_coverage.NOT_YET_EXPOSED
    assert api_coverage.TOOLS["update_database"] == ("update_database",)


# --- what the agent reads ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_asset_capability_parameter_explains_omitted_empty_and_the_codes(enabled_server):  # noqa: F811
    tool = await _tool(enabled_server, "create_asset")
    description = _wire(tool)["inputSchema"]["properties"]["asset_capabilities"]["description"]
    assert "Omit: the database's defaults apply" in description
    assert "[]: none" in description
    assert "available in this deployment AND allowed by the database" in description
    for code in CODES_OF_THE_ASSET_TOOLS:
        assert code in description
    assert "asset_capabilities" not in _wire(tool)["inputSchema"].get("required", [])


@pytest.mark.asyncio
async def test_update_asset_schema_names_the_replace_rule_and_the_codes(enabled_server):  # noqa: F811
    tool = await _tool(enabled_server, "update_asset")
    description = _wire(tool)["inputSchema"]["properties"]["updates"]["description"]
    assert "assetCapabilities replaces the stored list ([] turns all off)" in description
    for code in CODES_OF_THE_ASSET_TOOLS:
        assert code in description


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["create_database", "update_database"])
async def test_the_database_list_parameters_name_their_codes(enabled_server, name):  # noqa: F811
    properties = _wire(await _tool(enabled_server, name))["inputSchema"]["properties"]
    assert "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE" in properties["allowed_asset_capabilities"]["description"]
    assert "CAPABILITY_DEFAULT_NOT_ALLOWED" in properties["default_asset_capabilities"]["description"]
    assert "Omit: unchanged" in properties["allowed_asset_capabilities"]["description"]


@pytest.mark.parametrize("name, fragment", [
    ("create_asset", "omit for the database's defaults, [] for none"),
    ("update_asset", "assetName, description, isDistributable, tags or assetCapabilities"),
    ("update_asset", "null leaves a field unchanged; [] clears a list"),
    ("create_database", "a default must also be allowed"),
    ("update_database", "omit a field to keep it, [] clears a list"),
])
def test_the_descriptions_hold_their_fragments(enabled_server, name, fragment):  # noqa: F811
    docstring = " ".join((getattr(enabled_server, name).__doc__ or "").split())
    assert fragment in docstring


# --- a refusal's code reaches the agent -----------------------------------------------------------------


def test_a_capability_refusal_returns_its_code_as_data(gated):  # noqa: F811
    server, client = gated
    refusal = InvalidAssetDataError("Invalid asset data: not allowed [CAPABILITY_NOT_ALLOWED_IN_DATABASE]")
    refusal.json_fields = {"code": "CAPABILITY_NOT_ALLOWED_IN_DATABASE"}
    client.api.create_asset = MagicMock(side_effect=refusal)
    result = server.create_asset("db1", "My Asset", "A description", asset_capabilities=["probeCap"])
    assert result["code"] == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
    assert result["error_type"] == "InvalidAssetDataError"


# --- README ---------------------------------------------------------------------------------------------


def test_the_readme_lists_update_database_and_does_not_auto_approve_it():
    assert "`update_database`" in README_TEXT
    match = re.search(r'"autoApprove":\s*\[(.*?)\]', README_TEXT, re.DOTALL)
    assert match
    assert "update_database" not in set(re.findall(r'"([^"]+)"', match.group(1)))


# --- typed results ------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name, fields", [
    ("get_asset", ("assetCapabilities",)),
    ("get_database", ("allowedAssetCapabilities", "defaultAssetCapabilities")),
])
async def test_the_results_type_the_capability_lists(enabled_server, name, fields):  # noqa: F811
    properties = _wire(await _tool(enabled_server, name))["outputSchema"]["properties"]
    for field in fields:
        branches = properties[field].get("anyOf", [properties[field]])
        assert {"type": "array", "items": {"type": "string"}} in [
            {key: branch[key] for key in ("type", "items") if key in branch} for branch in branches
        ], field


def test_a_record_without_the_keys_keeps_them_absent(gated):  # noqa: F811
    server, client = gated
    client.api.get_database.return_value = {"databaseId": "db1", "description": "old record"}
    result = server.get_database("db1")
    assert "allowedAssetCapabilities" not in result and "defaultAssetCapabilities" not in result


@pytest.mark.asyncio
async def test_update_database_bucket_parameter_names_the_capability_recheck(enabled_server):  # noqa: F811
    properties = _wire(await _tool(enabled_server, "update_database"))["inputSchema"]["properties"]
    text = properties["default_bucket_id"]["description"]
    assert "re-checks every allowed capability" in text and "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE" in text
