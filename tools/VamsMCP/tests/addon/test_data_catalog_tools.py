# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The Asset Data Catalog add-on tools (`vams_mcp/addon_tools/data_catalog.py`): which gate registers
each tool, what reaches APIClient, what comes back, the paging of the two list-like reads, the
descriptions, and the README, steering and docs page that name them.

The tools are defined inside `data_catalog.register(mcp, client, config, tool_result)`, so each test
registers them on a recording fake `mcp` with a mocked client and the server's own `tool_result`, and
calls the recorded functions directly. The layout every add-on module shares is held by
`tests/test_addon_tools.py`.
"""

import inspect
import json
import re
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
from vamscli.addon_constants import (
    DATA_CATALOG_ADDON_DISABLED_MESSAGE,
    DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE,
    FEATURE_ASSET_DATA_CATALOG_ADDON,
)
from vamscli.utils.addon.data_catalog_exceptions import DataCatalogConcurrencyLimitError
from vamscli.utils.exceptions import RequestBlockedError

from vams_mcp import annotations, server, toolsets
from vams_mcp.addon_tools import data_catalog
from vams_mcp.client import VamsClient
from vams_mcp.config import Config

REPO_ROOT = Path(server.__file__).resolve().parents[3]
README_TEXT = (REPO_ROOT / "tools" / "VamsMCP" / "README.md").read_text(encoding="utf-8")
STEERING_TEXT = (REPO_ROOT / "tools" / "VamsMCP" / "CLAUDE.md").read_text(encoding="utf-8")
DOCS_PAGE = (
    REPO_ROOT / "documentation" / "docusaurus-site" / "docs" / "developer" / "addon" / "asset-data-catalog" / "mcp-tools.md"
)

READ_TOOLS = (
    "get_asset_data_catalog_status",
    "get_asset_data_catalog_schema",
    "get_database_data_catalog_schema",
    "get_data_catalog_query",
    "query_asset_data_catalog",
    "query_database_data_catalog",
    "get_data_catalog_query_results",
    "resolve_data_catalog_query_files",
)
WRITE_TOOLS = ("reprocess_asset_data_catalog", "cancel_data_catalog_query")
ALL_TOOLS = READ_TOOLS + WRITE_TOOLS
QUERY_TOOLS = ("query_asset_data_catalog", "query_database_data_catalog")
PLAIN_READS = tuple(name for name in READ_TOOLS if name not in QUERY_TOOLS)
# The ROS 2 job tools (tests/addon/test_data_catalog_ros2_tools.py holds their own switch and requests).
ROS2_READ_TOOLS = ("get_data_catalog_job_outputs",)
ROS2_WRITE_TOOLS = ("promote_data_catalog_job",)
ROS2_TOOLS = ROS2_READ_TOOLS + ROS2_WRITE_TOOLS

TITLES = {
    "get_asset_data_catalog_status": "Get an asset's data catalog status",
    "get_asset_data_catalog_schema": "Get an asset's data catalog schema",
    "get_database_data_catalog_schema": "Get a database's data catalog schema",
    "get_data_catalog_query": "Get a data catalog query",
    "query_asset_data_catalog": "Query an asset's data catalog tables",
    "query_database_data_catalog": "Query a database's data catalog tables",
    "get_data_catalog_query_results": "Get data catalog query results",
    "resolve_data_catalog_query_files": "Resolve a data catalog query's files",
    "reprocess_asset_data_catalog": "Reprocess an asset's data catalog",
    "cancel_data_catalog_query": "Cancel a data catalog query",
    "get_data_catalog_job_outputs": "Get a ROS 2 job's outputs",
    "promote_data_catalog_job": "Promote a ROS 2 job's outputs",
}

MAX_DESCRIPTION_CHARS = 1200

# One call per tool: its arguments, and the client method arguments it must produce.
CALLS = {
    "get_asset_data_catalog_status": (("db", "a1"), {}, ("db", "a1"), {}),
    "get_asset_data_catalog_schema": (("db", "a1"), {}, ("db", "a1"), {}),
    "get_database_data_catalog_schema": (("db",), {}, ("db",), {}),
    "get_data_catalog_query": (("q1",), {}, ("q1",), {}),
    "query_asset_data_catalog": (("db", "a1", {"table": "t"}), {}, ("db", "a1", {"table": "t"}), {}),
    "query_database_data_catalog": (("db", {"table": "t"}), {}, ("db", {"table": "t"}), {}),
    "reprocess_asset_data_catalog": (("db", "a1"), {"relative_file_key": "f.csv"}, ("db", "a1", "f.csv"), {}),
    "cancel_data_catalog_query": (("q1",), {}, ("q1",), {}),
}


class RecordingMcp:
    """Stands in for the MCP server: `tool()` records each function with its title and annotations."""

    def __init__(self):
        self.tools = {}
        self.titles = {}
        self.annotations = {}

    def tool(self, title=None, annotations=None, **_kwargs):
        def record(fn):
            assert fn.__name__ not in self.tools, f"{fn.__name__} registered twice"
            self.tools[fn.__name__] = fn
            self.titles[fn.__name__] = title
            self.annotations[fn.__name__] = annotations
            return fn

        return record


def _recorded(client, **gates):
    mcp = RecordingMcp()
    data_catalog.register(mcp, client, Config(**gates), server.tool_result)
    return mcp


def _register(client, **gates):
    """The tools `data_catalog.register` defines for `Config(**gates)`, by name."""
    return _recorded(client, **gates).tools


@pytest.fixture
def client():
    """A mocked VamsClient with the real `require_feature` and `paginate` over a small page size."""
    mock = MagicMock()
    mock.has_feature.return_value = True
    mock.require_feature = types.MethodType(VamsClient.require_feature, mock)
    mock.config = SimpleNamespace(page_size=2, max_pages=10)
    mock.unwrap_message = VamsClient.unwrap_message
    mock.paginate = types.MethodType(VamsClient.paginate, mock)
    return mock


@pytest.fixture
def tools(client):
    return _register(client, enable_writes=True)


# --- Registration -----------------------------------------------------------------------------


def test_the_gates(client):
    assert sorted(_register(client)) == sorted(READ_TOOLS + ROS2_READ_TOOLS)
    assert sorted(_register(client, enable_writes=True)) == sorted(ALL_TOOLS + ROS2_TOOLS)
    assert sorted(_register(client, enable_destructive=True)) == sorted(READ_TOOLS + ROS2_READ_TOOLS)


def test_titles_and_tiers(client):
    mcp = _recorded(client, enable_writes=True)
    for name in READ_TOOLS:
        # A query creates a short-lived query record and is billed, so it is not read-only.
        expected = annotations.BILLED_QUERY if name in QUERY_TOOLS else annotations.READ
        assert mcp.annotations[name] is expected, name
    for name in WRITE_TOOLS:
        assert mcp.annotations[name] is annotations.COMPUTE, name
    assert mcp.titles == TITLES


def test_the_module_declares_its_switch_and_outcome_checks():
    assert data_catalog.FEATURE == FEATURE_ASSET_DATA_CATALOG_ADDON
    assert data_catalog.OUTCOME_CHECKS == (
        ("query_asset_data_catalog", "get_data_catalog_query"),
        ("query_database_data_catalog", "get_data_catalog_query"),
        ("data_catalog_query", "get_data_catalog_query"),
        ("asset_data_catalog", "get_asset_data_catalog_status"),
        ("data_catalog_job", "get_data_catalog_job_outputs"),
    )


def test_the_set_holds_exactly_the_fifteen_tools():
    assert toolsets.DATA_CATALOG == frozenset(ALL_TOOLS + ROS2_TOOLS)
    assert toolsets.TOOLSETS["data-catalog"] is toolsets.DATA_CATALOG
    assert toolsets.ADDON_TOOLSETS["data_catalog"] == ("data-catalog",)


# --- Requests ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CALLS))
def test_each_tool_calls_its_client_method(client, tools, name):
    args, kwargs, expected_args, expected_kwargs = CALLS[name]
    method = getattr(client.api, name)
    method.return_value = {"queryId": "1730000000123456789", "big": 9007199254740993}
    assert tools[name](*args, **kwargs) == {"queryId": "1730000000123456789", "big": 9007199254740993}
    method.assert_called_once_with(*expected_args, **expected_kwargs)


def test_the_status_tool_names_the_failure_detail_and_asks_the_api_once(client, tools):
    client.api.get_asset_data_catalog_status.return_value = {"catalogStatus": "failed"}
    tools["get_asset_data_catalog_status"]("db", "a1")
    client.api.get_asset_data_catalog_status.assert_called_once_with("db", "a1")
    # The tool adds no field of its own and drops none; what a client may rely on is named in its description.
    assert "failureDetail" in tools["get_asset_data_catalog_status"].__doc__
    assert "failureReason" in tools["get_asset_data_catalog_status"].__doc__


def test_the_status_tool_passes_the_no_table_reason_through(client, tools):
    body = {"catalogStatus": "ready", "tables": [{"table": "file_index", "source": "extract"}],
            "noTableReason": "dataFilesAtAssetRoot", "rootDataFileCount": 2}
    client.api.get_asset_data_catalog_status.return_value = body
    assert tools["get_asset_data_catalog_status"]("db", "a1") == body
    assert "noTableReason" in tools["get_asset_data_catalog_status"].__doc__


@pytest.mark.parametrize("reason", ["dataFilesSkipped", "noLiveFiles"])
def test_the_status_tool_documents_and_passes_every_no_table_reason(client, tools, reason):
    body = {"catalogStatus": "ready", "tables": [{"table": "file_index", "source": "extract"}],
            "noTableReason": reason, "folderDataFileCount": 2 if reason == "dataFilesSkipped" else None}
    client.api.get_asset_data_catalog_status.return_value = body
    assert tools["get_asset_data_catalog_status"]("db", "a1") == body
    assert reason in tools["get_asset_data_catalog_status"].__doc__


def test_the_results_tool_keeps_page_metadata(client, tools):
    client.api.get_data_catalog_query_results.side_effect = [
        {
            "columns": [{"name": "ts", "type": "bigint"}],
            "rows": [["1730000000123456789"], ["2"]],
            "NextToken": "t1",
            "truncated": False,
            "warnings": ["w1"],
        },
        {
            "columns": [{"name": "ts", "type": "bigint"}],
            "rows": [["3"]],
            "NextToken": None,
            "truncated": True,
            "warnings": ["w1", "w2"],
        },
    ]
    result = tools["get_data_catalog_query_results"]("q1")
    assert result["columns"] == [{"name": "ts", "type": "bigint"}]
    assert result["warnings"] == ["w1", "w2"]
    assert result["resultTruncated"] is True
    assert result["Items"] == [["1730000000123456789"], ["2"], ["3"]]
    assert result["pages"] == 2
    assert "truncated" not in result and "note" not in result
    assert client.api.get_data_catalog_query_results.call_args_list == [
        call("q1", starting_token=None, page_size=2),
        call("q1", starting_token="t1", page_size=2),
    ]


def test_the_walk_bound_sets_truncated(client, tools):
    client.api.get_data_catalog_query_results.return_value = {
        "columns": [{"name": "ts", "type": "bigint"}],
        "rows": [["1"], ["2"]],
        "NextToken": "t1",
        "truncated": False,
        "warnings": [],
    }
    result = tools["get_data_catalog_query_results"]("q1", max_items=2)
    assert client.api.get_data_catalog_query_results.call_count == 1
    assert result["truncated"] is True
    assert result["note"]
    assert result["NextToken"] == "t1"
    assert result["resultTruncated"] is False


def test_resolve_pages_on_files(client, tools):
    files = [
        {"databaseId": "db", "assetId": "a1", "relativeFileKey": "x.csv", "versionId": "v1"},
        {"databaseId": "db", "assetId": "a2", "relativeFileKey": "y.csv", "versionId": None},
    ]
    client.api.resolve_data_catalog_query_files.return_value = {"files": files, "NextToken": None}
    result = tools["resolve_data_catalog_query_files"]("q1", starting_token="t0")
    assert result["Items"] == files
    assert result["count"] == 2
    client.api.resolve_data_catalog_query_files.assert_called_once_with("q1", starting_token="t0", page_size=2)


# --- Refusals and errors ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ALL_TOOLS)
def test_feature_refusal(client, tools, name):
    client.has_feature.return_value = False
    fn = tools[name]
    params = inspect.signature(fn).parameters.values()
    result = fn(*["x" for p in params if p.default is inspect.Parameter.empty])
    assert result == {"error": DATA_CATALOG_ADDON_DISABLED_MESSAGE, "error_type": "FeatureDisabledError"}
    client.has_feature.assert_called_once_with(FEATURE_ASSET_DATA_CATALOG_ADDON)
    assert client.api.method_calls == []


def test_errors_pass_their_fields(client, tools):
    client.api.query_database_data_catalog.side_effect = DataCatalogConcurrencyLimitError(
        DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE, retry_after_seconds=5
    )
    result = tools["query_database_data_catalog"]("db", {"table": "t"})
    assert result["error_type"] == "DataCatalogConcurrencyLimitError"
    assert result["code"] == "DATA_CATALOG_CONCURRENCY_LIMIT"
    assert result["retryAfterSeconds"] == 5

    client.api.get_data_catalog_query.side_effect = RequestBlockedError(
        "Request blocked by the deployment's AWS WAF web ACL", request_id="r-1"
    )
    blocked = tools["get_data_catalog_query"]("q1")
    assert blocked["blockedBy"] == "waf"
    assert blocked["requestId"] == "r-1"


# --- Descriptions -----------------------------------------------------------------------------


def _description(fn):
    return inspect.cleandoc(fn.__doc__)


def test_descriptions(client, tools):
    descriptions = {name: _description(tools[name]) for name in ALL_TOOLS}
    for name, text in descriptions.items():
        assert text.startswith("Use "), name
        assert len(text) <= MAX_DESCRIPTION_CHARS, (name, len(text))
    assert sum(len(text) for text in descriptions.values()) <= toolsets.MAX_DESCRIPTION_CHARS_PER_SET

    flat = {name: " ".join(text.split()) for name, text in descriptions.items()}
    for name in QUERY_TOOLS:
        for fragment in (
            "DSL",
            "SQL",
            "billed for the data it scans",
            "retryAfterSeconds",
            "next hour",
            "DATA_CATALOG_CONCURRENCY_LIMIT",
            "DATA_CATALOG_BYTES_BUDGET_EXCEEDED",
        ):
            assert fragment in flat[name], (name, fragment)
    assert "alreadyQueued" in flat["reprocess_asset_data_catalog"]
    for name in ("get_data_catalog_query_results", "resolve_data_catalog_query_files"):
        for fragment in ("max_items", "max_pages", "truncated", "NextToken", "starting_token"):
            assert fragment in flat[name], (name, fragment)
    for fragment in ("resultTruncated", "warnings"):
        assert fragment in flat["get_data_catalog_query_results"]
    # Every warning the API keeps or adds is named, with what it leaves out.
    for warning in ("truncated:assets", "truncated:cells", "truncated:rows", "excluded:quarantined", "order:perChunk"):
        assert warning in flat["get_data_catalog_query_results"], warning
    assert "left out" in flat["get_data_catalog_query_results"].split("truncated:assets")[1].split("truncated:cells")[0]
    for name in (*QUERY_TOOLS, "get_data_catalog_query_results"):
        assert "withholds no row the tool returns" in flat[name], name
    for name in ("get_asset_data_catalog_status", "get_data_catalog_query"):
        assert "withholds no row" not in flat[name]


# --- README, steering and docs page -----------------------------------------------------------


def _section(text, heading, ends):
    start = text.index(heading)
    stops = [i for i in (text.find(end, start + len(heading)) for end in ends) if i != -1]
    return text[start : min(stops) if stops else len(text)]


def _readme_section():
    addon = _section(README_TEXT, "## Add-on tools", ("\n## ",))
    return _section(addon, "### Asset Data Catalog", ("\n### ",))


def test_the_readme_section_names_every_tool_and_the_module():
    section = _readme_section()
    for name in ALL_TOOLS + ROS2_TOOLS:
        assert f"`{name}`" in section, name
    assert "vams_mcp/addon_tools/data_catalog.py" in section


def test_the_readme_auto_approve_addition_is_the_plain_reads():
    read = _section(_readme_section(), "#### Read (always available)", ("\n#### ",))
    block = re.search(r"```json\n(\[.*?\])\n```", read, re.S)
    assert block, "the section's autoApprove addition was not found"
    assert sorted(json.loads(block.group(1))) == sorted(PLAIN_READS + ROS2_READ_TOOLS)


def test_the_readme_names_the_billed_query_tools_in_a_paragraph():
    paragraphs = _readme_section().split("\n\n")
    assert any(
        all(f"`{name}`" in p for name in QUERY_TOOLS) and "billed for the data it scans" in " ".join(p.split())
        for p in paragraphs
    )


def test_no_readme_paragraph_of_the_section_would_match_the_core_finder():
    for paragraph in _readme_section().split("\n\n"):
        assert not ("autoApprove" in paragraph and "incur cost" in paragraph)


def test_the_readme_tool_set_table_has_the_row():
    assert re.search(r"^\| `data-catalog` +\| Asset Data Catalog add-on", README_TEXT, re.M)


def test_the_steering_subsection_names_both_query_tools():
    subsection = _section(STEERING_TEXT, "#### Asset Data Catalog", ("\n## ", "\n#### "))
    for name in QUERY_TOOLS:
        assert name in subsection


def _docs_rows(text):
    rows = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 4 and cells[0].startswith("`"):
            rows.setdefault(cells[0], []).append(cells)
    return rows


def _check_docs_page(text, registered):
    rows = _docs_rows(text)
    assert sorted(rows) == sorted(f"`{name}`" for name in ALL_TOOLS + ROS2_TOOLS)
    assert all(len(found) == 1 for found in rows.values())
    for name, fn in registered.items():
        _, tier, _, parameters = rows[f"`{name}`"][0]
        if name in QUERY_TOOLS:
            assert tier == "Read (billed query)", name
        elif name == "promote_data_catalog_job":
            assert tier == "Write (copies files)", name
        elif name == "cancel_data_catalog_query":
            assert tier == "Write (cancels a query)", name
        elif name in WRITE_TOOLS:
            assert tier == "Write (starts compute)", name
        else:
            assert tier == "Read", name
        for parameter in inspect.signature(fn).parameters:
            assert f"`{parameter}`" in parameters, (name, parameter)


def test_the_docs_page_lists_every_tool_with_its_tier(tools):
    text = DOCS_PAGE.read_text(encoding="utf-8")
    _check_docs_page(text, tools)
    # Control: a page missing one tool name fails the same check.
    with pytest.raises(AssertionError):
        _check_docs_page(text.replace("| `cancel_data_catalog_query`", "| `cancel_other`"), tools)


def test_the_database_query_tool_describes_a_table_read_across_assets():
    """#3181: an agent must learn that a table name other than file_index reads that table across assets, and
    what the answer adds."""
    import re
    from vams_mcp.addon_tools import data_catalog as module
    source = open(module.__file__).read()
    body = source[source.index("def query_database_data_catalog"):source.index("def get_data_catalog_query_results")]
    flat = " ".join(re.sub(r"[\"']{3}", " ", body).split())
    for phrase in ("read across every readable asset that holds it", "`asset_id`", "`asset_name`",
                   "`assetsIncluded`", "`assetsReadable`", "`assetsExcluded`"):
        assert phrase in flat, phrase


def test_the_database_query_tool_says_why_a_table_read_in_place_does_not_join():
    """Deploy smoke L1: the agent learns the tableNotJoinable reason and what to do instead."""
    import re
    from vams_mcp.addon_tools import data_catalog as module
    source = open(module.__file__).read()
    body = source[source.index("def query_database_data_catalog"):source.index("def get_data_catalog_query_results")]
    flat = " ".join(re.sub(r"[\"']{3}", " ", body).split())
    for phrase in ("`unsupportedSource`", "`tableNotJoinable`", "query that table per asset with "
                   "query_asset_data_catalog"):
        assert phrase in flat, phrase



def test_the_database_schema_tool_describes_logical_tables():
    """Review Q1: the agent learns that the database schema lists the tables read across assets with counts."""
    import re
    from vams_mcp.addon_tools import data_catalog as module
    source = open(module.__file__).read()
    body = source[source.index("def get_database_data_catalog_schema"):source.index("def get_data_catalog_query(")]
    flat = " ".join(re.sub(r"[\"']{3}", " ", body).split())
    for phrase in ("`assetCount`", "`assetCountTruncated`", "`logicalTablesTruncated`"):
        assert phrase in flat, phrase


def test_the_query_tools_describe_the_time_bucket():
    """#3182: an agent must learn the bucket projection's shape and that it is not put in groupBy; the database
    tool points at the asset tool's nodes, so it learns the same."""
    import re
    from vams_mcp.addon_tools import data_catalog as module
    source = open(module.__file__).read()
    asset = source[source.index("def query_asset_data_catalog"):source.index("def query_database_data_catalog")]
    flat = " ".join(re.sub(r"[\"']{3}", " ", asset).split())
    for phrase in ('{kind: "bucket", ref, width | unit, as}', "integer column's own unit",
                   "second|minute|hour|day", "never in groupBy", "aggregate mode, at most one"):
        assert phrase in flat, phrase
    database = source[source.index("def query_database_data_catalog"):source.index("def get_data_catalog_query_results")]
    # The database tool learns the bucket node from the asset tool: its text must point the agent to
    # query_asset_data_catalog's query language (the nodes or the DSL of it), whatever the wording.
    flat_db = " ".join(re.sub(r"[\"']{3}", " ", database).split())
    assert re.search(r"\b(nodes|DSL) of query_asset_data_catalog\b", flat_db), flat_db[:300]
