"""Tests for the MCP tool functions in vams_mcp.server.

Tools reference the module-global CLIENT, so we patch it with a MagicMock.
No live VAMS deployment or vamscli profile is required.
"""

import dataclasses
import json
import re
from unittest.mock import MagicMock

import pytest

from vams_mcp import server


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(server, "CLIENT", client)
    return client


@pytest.fixture
def real_paginate_client(mock_client):
    """A mock client whose paginate/unwrap_message are the REAL implementations.

    The page-metadata helpers wrap paginate() rather than replacing it, so a MagicMock paginate
    cannot show what the assembled result holds.
    """
    mock_client.config = server.CONFIG
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.paginate = lambda *args, **kwargs: server.VamsClient.paginate(
        mock_client, *args, **kwargs
    )
    return mock_client


def test_list_databases_uses_pagination(mock_client):
    mock_client.paginate.return_value = {"Items": [{"databaseId": "db1"}], "count": 1}
    result = server.list_databases()
    assert result == {"Items": [{"databaseId": "db1"}], "count": 1}
    assert mock_client.paginate.called


def test_list_buckets_passes_the_acceleration_flag_through(real_paginate_client):
    """Each row reaches the agent as the API sent it, `isAccelerated` included, and the tool
    description names the field."""
    rows = [
        {"bucketId": "b1", "bucketName": "n1", "bucketRegion": "us-west-2", "isAccelerated": True},
        {"bucketId": "b2", "bucketName": "n2", "isAccelerated": False},
        {"bucketId": "b3", "bucketName": "n3"},
    ]
    real_paginate_client.api.list_buckets.return_value = {"message": {"Items": rows}}
    result = server.list_buckets()
    assert [r.get("isAccelerated") for r in result["Items"]] == [True, False, None]
    assert result["Items"][0]["bucketRegion"] == "us-west-2"
    # The agent reads the field name from the description; the wording around it is free.
    assert re.search(r"\bisAccelerated\b", server.list_buckets.__doc__ or ""), (
        "list_buckets description must name isAccelerated"
    )


def test_list_buckets_passes_the_source_and_status_through(real_paginate_client):
    """`source` and `status` (#1978) reach the agent as the API sent them, and the description names
    both."""
    rows = [{"bucketId": "b1", "bucketName": "n1", "source": "static", "status": "active"},
            {"bucketId": "b2", "bucketName": "n2", "source": "runtime", "status": "pending"}]
    real_paginate_client.api.list_buckets.return_value = {"message": {"Items": rows}}
    result = server.list_buckets()
    assert [(r["source"], r["status"]) for r in result["Items"]] == [("static", "active"), ("runtime", "pending")]
    for field in ("source", "status"):
        assert re.search(rf"\b{field}\b", server.list_buckets.__doc__ or ""), field


def test_get_asset_calls_api(mock_client):
    mock_client.api.get_asset.return_value = {"assetId": "a1"}
    result = server.get_asset("db1", "a1")
    assert result == {"assetId": "a1"}
    mock_client.api.get_asset.assert_called_once_with("db1", "a1", show_archived=False)


def test_tool_result_wraps_errors(mock_client):
    mock_client.api.get_database.side_effect = RuntimeError("boom")
    result = server.get_database("missing")
    assert result["error"] == "boom"
    assert result["error_type"] == "RuntimeError"


def test_tool_result_carries_what_a_blocked_request_names(mock_client):
    """A request the deployment's AWS WAF web ACL blocked reaches the agent with the keys the CLI's
    --json-output gives it, so the agent can tell a block from a permission denial and report the
    request ID rather than retry."""
    from vamscli.utils.exceptions import RequestBlockedError

    mock_client.api.get_database.side_effect = RequestBlockedError("m", request_id="r-1")
    assert server.get_database("db1") == {
        "error": "m", "error_type": "RequestBlockedError", "blockedBy": "waf", "requestId": "r-1"}


def test_tool_result_carries_an_unconfirmed_block_without_a_request_id(mock_client):
    """A bare API Gateway "Forbidden" is a block or a base URL that names no stage, and says so."""
    from vamscli.utils.exceptions import RequestBlockedError

    mock_client.api.get_database.side_effect = RequestBlockedError("m", confirmed=False)
    assert server.get_database("db1") == {
        "error": "m", "error_type": "RequestBlockedError", "blockedBy": "waf-or-stage"}


def test_tool_result_never_lets_json_fields_replace_the_error_or_its_type():
    class Colliding(Exception):
        json_fields = {"error": "replaced", "error_type": "Replaced", "extra": 1}

    @server.tool_result
    def tool():
        raise Colliding("kept")

    assert tool() == {"error": "kept", "error_type": "Colliding", "extra": 1}


def test_tool_result_returns_an_error_whose_json_fields_are_not_a_mapping():
    """The wrapper must never raise: a json_fields that is not a mapping is left out, not read."""

    class Odd(Exception):
        json_fields = ["blockedBy"]

    @server.tool_result
    def tool():
        raise Odd("kept")

    assert tool() == {"error": "kept", "error_type": "Odd"}


def test_search_assets_builds_request(mock_client):
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}

    server.search_assets(query="bridge", database_id="db1", size=5)

    assert mock_client.api.search_query.called
    request = mock_client.api.search_query.call_args.args[0]
    assert request["entityTypes"] == ["asset"]
    assert request["query"] == "bridge"
    assert request["size"] == 5
    # database_id becomes a filter
    assert any("db1" in str(f) for f in request.get("filters", []))


def test_search_files_entity_type(mock_client):
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    server.search_files(query="texture")
    request = mock_client.api.search_query.call_args.args[0]
    assert request["entityTypes"] == ["file"]


# --- Natural-language search: every narrowing parameter reaches the API ------

_NLP_RAW = {"hits": {"total": {"value": 3, "relation": "gte"}, "hits": []},
            "nlp": {"truncated": True, "classIntent": ["document"]},
            "warnings": [{"code": "truncated:window"}]}


def test_search_nlp_forwards_every_parameter_and_reattaches_the_bounds(mock_client):
    mock_client.api.search_nlp.return_value = _NLP_RAW
    mock_client.trim_search_results.return_value = {"total": 3, "returned": 0, "results": []}
    geo = {"point": {"lat": 47.6, "lon": -122.3, "radiusMeters": 500}}

    out = server.search_nlp(query="rusty pipe", database_ids=["db1", "GLOBAL"], entity_type="asset",
                            size=7, include_archived=True, file_classes=["document"],
                            file_extensions=[".PDF", "docx"], metadata_query="product:Training",
                            geo_search=geo, tags=["training", "safety"], include_segments=False)

    request = mock_client.api.search_nlp.call_args.args[0]
    assert request == {"query": "rusty pipe", "entityTypes": ["asset"], "size": 7,
                       "includeArchived": True, "databaseIds": ["db1"], "fileClasses": ["document"],
                       "fileExtensions": ["pdf", "docx"],
                       "metadataQuery": "product:Training", "metadataSearchMode": "both",
                       "geoSearch": geo, "tags": ["training", "safety"],
                       "includeSegments": False}
    mock_client.trim_search_results.assert_called_once_with(_NLP_RAW, max_hits=7)
    assert out["relation"] == "gte"
    assert out["nlp"] == {"truncated": True, "classIntent": ["document"]}
    assert out["warnings"] == [{"code": "truncated:window"}]
    mock_client.api.search_query.assert_not_called()


def test_search_nlp_reports_a_non_window_answer_as_a_lower_bound(mock_client):
    """The route reports every non-zero total as `gte` (approximate nearest-neighbour matching),
    whether or not a window filled; the tool hands the agent the lower bound in all three fields."""
    raw = {"hits": {"total": {"value": 2, "relation": "gte"},
                    "hits": [{"_id": "db1#a1#/x.glb#v1", "_score": 0.9, "_source": {"str_key": "/x.glb"}},
                             {"_id": "db1#a2#/y.glb#v1", "_score": 0.8, "_source": {"str_key": "/y.glb"}}]},
           "nlp": {"truncated": False}, "warnings": []}
    mock_client.api.search_nlp.return_value = raw
    mock_client.trim_search_results = server.VamsClient.trim_search_results
    out = server.search_nlp(query="valve")
    assert out["relation"] == "gte"
    assert out["total"] == 2 and out["total_is_lower_bound"] is True and out["total_display"] == "2+"
    assert out["nlp"] == {"truncated": False} and out["warnings"] == []


def test_search_nlp_defaults_omit_the_optional_keys(mock_client):
    mock_client.api.search_nlp.return_value = {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    out = server.search_nlp(query="anything")
    request = mock_client.api.search_nlp.call_args.args[0]
    assert request == {"query": "anything", "entityTypes": ["file"], "size": 25, "includeArchived": False}
    assert out["relation"] == "eq" and out["nlp"] == {} and out["warnings"] == []


@pytest.mark.parametrize("size, sent", [(0, 1), (-5, 1), (500, 100), (25, 25)])
def test_search_nlp_clamps_size_to_the_api_bounds(mock_client, size, sent):
    mock_client.api.search_nlp.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    server.search_nlp(query="q", size=size)
    assert mock_client.api.search_nlp.call_args.args[0]["size"] == sent
    mock_client.trim_search_results.assert_called_once_with(
        mock_client.api.search_nlp.return_value, max_hits=sent)


def test_search_nlp_rejects_an_unknown_entity_type_before_calling_the_api(mock_client):
    out = server.search_nlp(query="q", entity_type="folder")
    assert out["error_type"] == "ValueError" and "entity_type" in out["error"]
    mock_client.api.search_nlp.assert_not_called()


def test_search_nlp_rejects_an_unknown_file_class_and_names_the_valid_ids(mock_client):
    # Refused before the call, with the valid ids named (the route answers 400 for it too).
    out = server.search_nlp(query="q", file_classes=["document", "3d-model"])
    assert out["error_type"] == "ValueError"
    assert "3d-model" in out["error"] and "document" not in out["error"].split("got")[1]
    for file_class in ("image", "mesh", "pointcloud", "other"):
        assert file_class in out["error"]
    mock_client.api.search_nlp.assert_not_called()


def test_search_nlp_normalises_file_classes_and_extensions_as_the_route_does(mock_client):
    mock_client.api.search_nlp.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    server.search_nlp(query="q", file_classes=[" Video", "video", "MESH"],
                      file_extensions=[".GLB", "glb", " .fbx "])
    request = mock_client.api.search_nlp.call_args.args[0]
    assert request["fileClasses"] == ["video", "mesh"]
    assert request["fileExtensions"] == ["glb", "fbx"]


@pytest.mark.parametrize(
    "call",
    [
        lambda: server.search_assets(query="bridge"),
        lambda: server.search_files(query="texture"),
        lambda: server.get_search_fields(),
        lambda: server.find_and_summarize("bridge"),
    ],
    ids=["search_assets", "search_files", "get_search_fields", "find_and_summarize"],
)
def test_search_tools_refuse_without_opensearch(mock_client, call):
    """Under NOOPENSEARCH every search tool returns the not-enabled error and sends no request."""
    mock_client.search_enabled.return_value = False

    result = call()

    assert result == {
        "error": server.SEARCH_DISABLED_MESSAGE,
        "error_type": "SearchDisabledError",
    }
    mock_client.api.search_query.assert_not_called()
    mock_client.api.get_search_mapping.assert_not_called()


# --- Database-scoped search must not over-match sibling databases ------------
#
# S6-TOOLS-003. The filter was `str_databaseid:"{database_id}"` on the ANALYZED field, so the standard
# analyzer split on hyphens and the quoted phrase matched the adjacent token sequence [smoke, db] —
# which smoke-db-2 ([smoke, db, 2]) also contains. Verified against a deployed index: 24 smoke-db
# assets PLUS one from smoke-db-2. The same defect was fixed at four web call sites by targeting
# `.keyword`; this builder was missed, and it is shared by search_assets, search_files and
# find_and_summarize, so all three leaked.


def _search_filter_query(mock_client):
    request = mock_client.api.search_query.call_args.args[0]
    return request["filters"][0]["query_string"]["query"]


@pytest.fixture
def searching_client(mock_client):
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    return mock_client


@pytest.mark.parametrize("tool", ["search_assets", "search_files"])
def test_database_filter_targets_the_keyword_subfield(searching_client, tool):
    getattr(server, tool)(query="x", database_id="smoke-db")
    query = _search_filter_query(searching_client)
    assert query == 'str_databaseid.keyword:"smoke-db"'
    # Stated separately: the exact-string assertion above would still pass if someone "fixed" it by
    # dropping the quotes, which re-tokenizes a hyphenated id.
    assert ".keyword" in query


def test_find_and_summarize_uses_the_same_scoped_filter(searching_client):
    """`_build_search_request` is shared, so this is the third caller that leaked."""
    server.find_and_summarize("x", database_id="smoke-db")
    assert ".keyword" in _search_filter_query(searching_client)


def test_database_filter_escapes_an_embedded_quote(searching_client):
    """An agent-supplied id must not be able to close the phrase and alter the query syntax."""
    server.search_assets(query="x", database_id='a"b')
    assert _search_filter_query(searching_client) == 'str_databaseid.keyword:"a\\"b"'


def test_database_filter_escapes_a_backslash(searching_client):
    server.search_assets(query="x", database_id="a\\b")
    assert _search_filter_query(searching_client) == 'str_databaseid.keyword:"a\\\\b"'


def test_global_is_treated_as_unscoped(searching_client):
    """There is no asset database called GLOBAL — it is the unscoped keyword for the shared
    pipeline/workflow catalogs — so filtering on it returns zero rows while other tool docstrings
    actively teach the agent that GLOBAL is a valid database id."""
    server.search_assets(query="x", database_id="GLOBAL")
    request = searching_client.api.search_query.call_args.args[0]
    assert "filters" not in request


def test_no_database_id_adds_no_filter(searching_client):
    """Negative control: unscoped must stay unscoped."""
    server.search_assets(query="x")
    assert "filters" not in searching_client.api.search_query.call_args.args[0]


# --- Search paging and ordering ---------------------------------------------
#
# S6-TOOLS-008. `from` and `sort` were literals, so results past `size` were unreachable except by
# re-issuing with a huge `size` (the unbounded response the server otherwise avoids), and
# "the 10 most recently created assets" was inexpressible.


def test_search_forwards_the_offset(searching_client):
    server.search_assets(query="x", from_offset=25)
    assert searching_client.api.search_query.call_args.args[0]["from"] == 25


def test_search_defaults_to_relevance_ordering(searching_client):
    server.search_assets(query="x")
    assert searching_client.api.search_query.call_args.args[0]["sort"] == ["_score"]


@pytest.mark.parametrize("tool", ["search_assets", "search_files"])
@pytest.mark.parametrize("descending,expected", [(True, "desc"), (False, "asc")])
def test_search_orders_by_a_named_field(searching_client, tool, descending, expected):
    """The search API's request model takes a sort entry as a bare field name or as
    `{field, order}` (SearchSortModel). The OpenSearch-native `{<field>: {order}}` this test used
    to pin is rejected with 400 (`sort.0.field: field required`) before it reaches OpenSearch."""
    getattr(server, tool)(query="x", sort_field="str_assetname", sort_desc=descending)
    assert searching_client.api.search_query.call_args.args[0]["sort"] == [
        {"field": "str_assetname", "order": expected}
    ]


@pytest.mark.parametrize("descending", [True, False])
def test_search_sort_matches_the_cli_request_shape(searching_client, descending):
    """`vamscli search ... --sort-field` sends the shape the deployed API accepts. Pinning the server
    to the CLI's own builder keeps a mocked API from hiding a shape the real one refuses."""
    from vamscli.commands.search import _build_sort_config

    server.search_assets(query="x", sort_field="str_assetname", sort_desc=descending)
    assert searching_client.api.search_query.call_args.args[0]["sort"] == _build_sort_config(
        "str_assetname", descending
    )


def test_search_negative_offset_is_clamped(searching_client):
    server.search_assets(query="x", from_offset=-5)
    assert searching_client.api.search_query.call_args.args[0]["from"] == 0


def test_search_trims_to_the_clamped_size_not_the_raw_one(searching_client):
    """`trim_search_results(raw, max_hits=size)` received the RAW value, so size=0 or a negative
    truncated the hit list to nothing while the request itself asked for one hit."""
    server.search_assets(query="x", size=0)
    request = searching_client.api.search_query.call_args.args[0]
    assert request["size"] == 1
    assert searching_client.trim_search_results.call_args.kwargs["max_hits"] == 1


# --- find_and_summarize fan-out ---------------------------------------------
#
# S6-TOOLS-012. `size` was passed through unclamped and each hit ran a paginated version walk with no
# max_items, so `find_and_summarize(query, size=500)` issued 1 search plus up to 500 x max_pages
# requests — thousands of authenticated calls and minutes of wall clock from one tool call that the
# README's autoApprove sample includes.


def test_find_and_summarize_clamps_the_hit_count(mock_client):
    hits = [
        {"_id": f"a{i}", "_score": 1.0, "_source": {"str_databaseid": "db1", "str_assetid": f"a{i}"}}
        for i in range(100)
    ]
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 100}, "hits": hits}}
    mock_client.trim_search_results.side_effect = (
        lambda raw, max_hits=50: server.VamsClient.trim_search_results(raw, max_hits=max_hits)
    )
    mock_client.paginate.return_value = {"Items": [], "count": 0}

    result = server.find_and_summarize("q", size=100)

    assert mock_client.api.search_query.call_args.args[0]["size"] <= 25
    assert len(result["assets"]) <= 25
    # One inner request per hit, and no more.
    assert mock_client.paginate.call_count == len(result["assets"])
    assert "note" in result, "a clamped size must be reported, or the count reads as the real total"


@pytest.mark.parametrize("relation,lower_bound,display", [("gte", True, "40+"), ("eq", False, "40")])
def test_search_tools_carry_the_lower_bound_marker(mock_client, relation, lower_bound, display):
    """The API reports `hits.total.relation == "gte"` when the caller's total is a minimum. Every
    search summary keeps the numeric `total` and adds the marker beside it, so an agent does not
    report a minimum as an exact count."""
    hits = [{"_id": "a1", "_score": 1.0, "_source": {"str_databaseid": "db1", "str_assetid": "a1"}}]
    mock_client.api.search_query.return_value = {
        "hits": {"total": {"value": 40, "relation": relation}, "hits": hits}
    }
    mock_client.trim_search_results.side_effect = (
        lambda raw, max_hits=50: server.VamsClient.trim_search_results(raw, max_hits=max_hits)
    )
    mock_client.paginate.return_value = {"Items": [], "count": 0}

    for result in (
        server.search_assets(query="x"),
        server.search_files(query="x"),
        server.find_and_summarize("x"),
    ):
        assert result["total"] == 40
        assert result["total_is_lower_bound"] is lower_bound
        assert result["total_display"] == display


def test_find_and_summarize_bounds_each_inner_version_walk_to_one_page(mock_client):
    """Only `count` is read off the version walk, so the extra pages were fetched and discarded."""
    hits = [{"_id": "a1", "_score": 1.0, "_source": {"str_databaseid": "db1", "str_assetid": "a1"}}]
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 1}, "hits": hits}}
    mock_client.trim_search_results.side_effect = (
        lambda raw, max_hits=50: server.VamsClient.trim_search_results(raw, max_hits=max_hits)
    )
    mock_client.config = server.CONFIG
    mock_client.paginate.return_value = {"Items": [], "count": 0}

    server.find_and_summarize("q")

    assert mock_client.paginate.call_args.kwargs["max_items"] == server.CONFIG.page_size


def test_find_and_summarize_within_the_clamp_adds_no_note(mock_client):
    """Negative control: the note must mark a clamp that happened, not appear unconditionally."""
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}
    result = server.find_and_summarize("q", size=5)
    assert "note" not in result


# --- starting_token reaches the endpoint ------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        lambda: server.list_databases(starting_token="tok"),
        lambda: server.list_buckets(starting_token="tok"),
        lambda: server.list_assets(starting_token="tok"),
        lambda: server.list_asset_files("db1", "a1", starting_token="tok"),
        lambda: server.list_asset_versions("db1", "a1", starting_token="tok"),
        lambda: server.get_asset_metadata("db1", "a1", starting_token="tok"),
        lambda: server.get_database_metadata("db1", starting_token="tok"),
        lambda: server.get_asset_history("db1", "a1", starting_token="tok"),
        lambda: server.list_metadata_schemas(starting_token="tok"),
        lambda: server.list_workflows(starting_token="tok"),
        lambda: server.list_workflow_executions("db1", "a1", starting_token="tok"),
        lambda: server.list_tags(starting_token="tok"),
        lambda: server.list_tag_types(starting_token="tok"),
        lambda: server.list_pipelines(starting_token="tok"),
        lambda: server.list_workflow_triggers("db1", "w1", starting_token="tok"),
        lambda: server.list_executions(starting_token="tok"),
        lambda: server.page_execution_detail_metadata("e1", starting_token="tok"),
        lambda: server.page_execution_detail_files("e1", starting_token="tok"),
        lambda: server.list_subscriptions(starting_token="tok"),
        lambda: server.list_compliance_evaluations("db1", "a1", starting_token="tok"),
        lambda: server.list_quarantined_assets(starting_token="tok"),
        lambda: server.query_compliance_audit(starting_token="tok"),
        lambda: server.get_asset_compliance_audit("db1", "a1", starting_token="tok"),
    ],
)
def test_every_paginated_read_tool_forwards_starting_token(mock_client, call):
    """A ceiling without a resumption path is a wall. Asserted on the value that reaches paginate(),
    which is where it becomes the first page's startingToken."""
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    # list_executions routes through _paginate_with_page_metadata, which wraps paginate().
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    result = call()
    assert not (isinstance(result, dict) and result.get("error_type")), result
    assert mock_client.paginate.call_args.kwargs.get("starting_token") == "tok"


def test_starting_token_becomes_the_first_pages_request_parameter(mock_client):
    """End-to-end control for the parametrized test above: the token has to reach the endpoint, not
    merely reach paginate()."""
    mock_client.config = server.CONFIG
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.paginate = lambda *args, **kwargs: server.VamsClient.paginate(
        mock_client, *args, **kwargs
    )
    mock_client.api.list_asset_files.return_value = {"items": [], "NextToken": None}

    server.list_asset_files("db1", "a1", starting_token="resume-here")

    params = mock_client.api.list_asset_files.call_args.kwargs["params"]
    assert params["startingToken"] == "resume-here"


def test_search_assets_passes_geo_search(mock_client):
    mock_client.api.search_query.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    mock_client.trim_search_results.return_value = {"total": 0, "returned": 0, "results": []}

    geo = {"point": {"lat": 47.6, "lon": -122.3, "radiusMeters": 500}, "relation": "within"}
    server.search_assets(query="bridge", geo_search=geo)

    request = mock_client.api.search_query.call_args.args[0]
    assert request["geoSearch"] == geo


def test_list_assets_without_database_lists_all(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_assets()
    fetch = mock_client.paginate.call_args.args[0]
    mock_client.get_json.return_value = {"Items": []}
    fetch({"pageSize": 10})
    assert mock_client.get_json.call_args.args[0] == "/assets"


def test_list_asset_versions_uses_versions_key(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_asset_versions("db1", "a1")
    assert mock_client.paginate.call_args.kwargs["items_key"] == "versions"


def test_list_asset_files_uses_lowercase_items_key(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_asset_files("db1", "a1")
    assert mock_client.paginate.call_args.kwargs["items_key"] == "items"


def test_list_workflow_executions_caps_page_size(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_workflow_executions("db1", "a1")
    assert mock_client.paginate.call_args.kwargs["page_size"] <= 50


def test_list_workflow_executions_forwards_the_workflow_filters(mock_client):
    """Both halves of the composite must reach the APIClient by KEYWORD.

    Its signature is (database_id, asset_id, workflow_database_id, workflow_id, params) -- database
    BEFORE id -- so passing these positionally in the caller's own argument order silently swaps
    them, and the filter then matches nothing.
    """
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_workflow_executions(
        "db1", "a1", workflow_id="wf-alpha", workflow_database_id="wdb-one")

    # paginate() is handed a lambda; invoke it to observe the real APIClient call.
    mock_client.paginate.call_args.args[0]({"pageSize": 50})
    kwargs = mock_client.api.list_workflow_executions.call_args.kwargs
    assert kwargs["workflow_id"] == "wf-alpha"
    assert kwargs["workflow_database_id"] == "wdb-one"


def test_list_workflow_executions_omits_absent_filters(mock_client):
    """Unfiltered stays unfiltered: passing empty strings would filter on "" if the route ever
    compared them literally."""
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_workflow_executions("db1", "a1")

    mock_client.paginate.call_args.args[0]({"pageSize": 50})
    kwargs = mock_client.api.list_workflow_executions.call_args.kwargs
    assert kwargs["workflow_id"] is None
    assert kwargs["workflow_database_id"] is None


# --- list_tags / list_tag_types database + scope --------------------------


def test_list_tags_forwards_database_and_scope(mock_client):
    """database/scope must reach get_tags by KEYWORD as database_id/scope, or the tag namespacing
    filter silently does nothing."""
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_tags(database="db1", scope="all")

    mock_client.paginate.call_args.args[0]({"pageSize": 100})
    kwargs = mock_client.api.get_tags.call_args.kwargs
    assert kwargs["database_id"] == "db1"
    assert kwargs["scope"] == "all"


def test_list_tags_omits_absent_database_and_scope(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_tags()

    mock_client.paginate.call_args.args[0]({"pageSize": 100})
    kwargs = mock_client.api.get_tags.call_args.kwargs
    assert kwargs["database_id"] is None
    assert kwargs["scope"] is None


def test_list_tag_types_forwards_database_and_scope(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_tag_types(database="db1", scope="global")

    mock_client.paginate.call_args.args[0]({"pageSize": 100})
    kwargs = mock_client.api.get_tag_types.call_args.kwargs
    assert kwargs["database_id"] == "db1"
    assert kwargs["scope"] == "global"


def test_list_tag_types_omits_absent_database_and_scope(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_tag_types()

    mock_client.paginate.call_args.args[0]({"pageSize": 100})
    kwargs = mock_client.api.get_tag_types.call_args.kwargs
    assert kwargs["database_id"] is None
    assert kwargs["scope"] is None


@pytest.mark.asyncio
async def test_read_tools_registered():
    tools = await server.mcp.list_tools()
    names = {t.name for t in tools}
    for expected in (
        "list_databases",
        "get_asset",
        "search_assets",
        "find_and_summarize",
        "list_allowed_api_routes",
        "get_asset_history",
    ):
        assert expected in names


@pytest.mark.asyncio
async def test_write_tools_gated_off_by_default():
    # The test environment sets no VAMS_ENABLE_* vars, so mutating tools must
    # not be registered at all.
    names = {t.name for t in await server.mcp.list_tools()}
    for gated in ("create_asset", "execute_workflow", "delete_asset", "archive_asset"):
        assert gated not in names


def test_generate_download_url_is_non_mutating(mock_client):
    mock_client.api.download_asset_file.return_value = {"url": "https://example/presigned"}
    result = server.generate_download_url("db1", "a1", file_key="model.glb")
    assert result == {"url": "https://example/presigned"}
    mock_client.api.download_asset_file.assert_called_once()


# --- Source-structure checks ---------------------------------------------
#
# The tool functions are plain module-level defs, so two of the ways this file can
# break leave a valid, importable module and are invisible to the tests above:
# a repeated name silently shadows the earlier def, and a def placed past the
# `if __name__` entrypoint (or outside its gate block) is simply never executed.
# Neither shows up as a missing tool at the default gate settings, because the
# gated tools are not expected to be registered there anyway. So assert against
# the source layout.

import re  # noqa: E402
from pathlib import Path  # noqa: E402

SOURCE_PATH = Path(server.__file__)
SOURCE_LINES = SOURCE_PATH.read_text(encoding="utf-8").splitlines()


def _tool_definitions():
    """Every @mcp.tool()-decorated def, as (line_number, name)."""
    found = []
    for i, line in enumerate(SOURCE_LINES, start=1):
        match = re.match(r"^\s*def (\w+)\(", line)
        # The decorator order is @mcp.tool() then @tool_result, so the line
        # directly above the def is @tool_result.
        if match and i >= 2 and "tool_result" in SOURCE_LINES[i - 2]:
            found.append((i, match.group(1)))
    return found


def _line_of(prefix):
    for i, line in enumerate(SOURCE_LINES, start=1):
        if line.startswith(prefix):
            return i
    raise AssertionError(f"{prefix!r} not found in {SOURCE_PATH.name}")


def test_no_duplicate_tool_names():
    names = [name for _, name in _tool_definitions()]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    assert not duplicates, f"tool names defined more than once (later def wins): {duplicates}"


def test_every_tool_is_defined_before_the_entrypoint():
    # A def after `if __name__ == "__main__":` never runs on import, and if it is
    # indented under it, never runs as a script either.
    entrypoint = _line_of('if __name__ == "__main__":')
    stranded = [name for line, name in _tool_definitions() if line > entrypoint]
    assert not stranded, f"tools defined after the entrypoint, so never registered: {stranded}"


def test_mutating_tools_live_inside_their_gate_block():
    writes = _line_of("if CONFIG.enable_writes:")
    destructive = _line_of("if CONFIG.enable_destructive:")
    main = _line_of("def main()")

    by_name = {name: line for line, name in _tool_definitions()}
    # Representative tools that must be gated; a read tool must NOT be. `abort_execution` is
    # deliberately write-tier rather than destructive (S6-TOOLS-014): it removes no stored data, so
    # requiring VAMS_ENABLE_DESTRUCTIVE for it would force an operator who wants abort to also enable
    # every delete. Its risk is compute, which the README caution paragraph and CLAUDE.md Rule 4 name
    # alongside execute_workflow / rerun_execution, and its group fan-out takes an explicit
    # confirmation argument.
    for name in ("create_pipeline", "execute_workflow", "update_workflow", "abort_execution"):
        assert writes < by_name[name] < destructive, f"{name} is outside the writes block"
    for name in ("archive_pipeline", "permanent_delete_execution", "delete_asset"):
        assert destructive < by_name[name] < main, f"{name} is outside the destructive block"
    for name in ("list_pipelines", "get_execution_details", "page_execution_detail_metadata"):
        assert by_name[name] < writes, f"{name} is a read tool but sits in a gated block"


def test_no_read_tool_calls_a_mutating_apiclient_method():
    """The read section is registered unconditionally, so a mutating call placed there is reachable
    with both gates off — a security defect, not a mis-filing. Checked over EVERY read tool rather
    than a representative few."""
    writes = _line_of("if CONFIG.enable_writes:")
    mutating_prefixes = (
        "create_", "update_", "delete_", "set_", "archive_", "unarchive_", "execute_", "rerun_",
        "abort_", "permanent_", "revert_", "move_", "copy_", "import_", "reset_", "initialize_",
        "complete_",
        # The compliance write verbs: none deletes stored data, but every one of them changes state
        # or starts compute, and a read-section placement would reach them with both gates off.
        "bind_", "unbind_", "evaluate_", "sweep_", "release_", "grant_", "revoke_", "approve_",
        "reject_",
    )

    offenders = []
    for line, name in _tool_definitions():
        if line >= writes:
            continue
        source = _source_of(name)
        for called in re.findall(r"CLIENT\.api\.(\w+)\(", source):
            if called.startswith(mutating_prefixes):
                offenders.append(f"{name} -> APIClient.{called}")
        # A raw POST escape hatch would bypass the APIClient check above.
        assert "CLIENT.post_json" not in source, f"{name} POSTs raw from the read section"
    assert not offenders, f"read-section tools calling mutating APIClient methods: {offenders}"


@pytest.mark.asyncio
async def test_destructive_tools_gated_off_by_default():
    names = {t.name for t in await server.mcp.list_tools()}
    for gated in (
        "archive_pipeline",
        "unarchive_workflow",
        "delete_pipeline_template",
        "delete_workflow_trigger",
        "permanent_delete_execution",
    ):
        assert gated not in names


@pytest.mark.asyncio
async def test_orchestration_read_tools_registered():
    names = {t.name for t in await server.mcp.list_tools()}
    for expected in (
        "list_pipelines",
        "get_pipeline",
        "list_pipeline_templates",
        "get_pipeline_template",
        "get_pipeline_template_tag_schema",
        "get_workflow",
        "list_workflow_triggers",
        "get_workflow_trigger",
        "list_executions",
        "get_execution_details",
        "page_execution_detail_metadata",
        "get_execution_logs",
    ):
        assert expected in names


def test_every_tool_call_targets_a_real_apiclient_method():
    # Tools call APIClient methods directly, so a renamed or removed CLI method
    # only fails when the tool is invoked against a live deployment.
    from vamscli.utils.api_client import APIClient

    source = SOURCE_PATH.read_text(encoding="utf-8")
    called = set(re.findall(r"CLIENT\.api\.(\w+)\(", source))
    assert called, "no CLIENT.api.* calls found — the regex or the file changed"
    missing = sorted(name for name in called if not hasattr(APIClient, name))
    assert not missing, f"tools call APIClient methods that do not exist: {missing}"


def test_list_executions_caps_page_size(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_executions()
    assert mock_client.paginate.call_args.kwargs["page_size"] <= 50


# --- Page metadata a list must not swallow ---------------------------------
#
# paginate() rebuilds its result from the accumulated items alone. A `warnings` entry names rows a
# page WITHHELD, so dropping it turns a short list into one that reads as complete — the agent then
# reports an understated count or "no such execution".

_WITHHELD_WARNING = (
    "This page reached the limit of 200 distinct assets resolved for permission checks, so some "
    "executions were not evaluated and are not listed."
)


def test_list_executions_surfaces_page_warnings_and_flags_truncated(real_paginate_client):
    # The final page reports no NextToken, so nothing else would mark this result incomplete.
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [{"workflowExecutionId": "e1"}], "NextToken": "t1",
                     "warnings": [_WITHHELD_WARNING]}},
        {"message": {"Items": [{"workflowExecutionId": "e2"}], "warnings": [_WITHHELD_WARNING]}},
    ]

    result = server.list_executions()

    assert [row["workflowExecutionId"] for row in result["Items"]] == ["e1", "e2"]
    # Reported once even though both pages carried it.
    assert result["warnings"] == [_WITHHELD_WARNING]
    assert result["truncated"] is True


def test_list_executions_returns_skipped_rows_with_their_fields(real_paginate_client):
    # #998: a SKIPPED record arrives under the same Items key as a run, with its optional fields kept,
    # and the status filter is passed through for equality.
    skipped = {"workflowExecutionId": "s1", "executionStatus": "SKIPPED", "skippedLaunchCount": 49,
               "skipScope": "asset", "skipReason": "busy"}
    real_paginate_client.api.list_executions.side_effect = [{"message": {"Items": [skipped]}}]

    result = server.list_executions(status="SKIPPED")

    assert result["Items"] == [skipped]
    params = real_paginate_client.api.list_executions.call_args.kwargs.get("params") or \
        real_paginate_client.api.list_executions.call_args.args[-1]
    assert params["status"] == "SKIPPED"


@pytest.mark.parametrize("tool, api_name, args", [
    ("list_executions", "list_executions", {}),
    ("list_workflow_executions", "list_workflow_executions", {"database_id": "db1", "asset_id": "a1"}),
])
def test_the_list_tools_send_exclude_status(real_paginate_client, tool, api_name, args):
    # #998: exclude_status rides as excludeStatus; absent, nothing is sent.
    api = getattr(real_paginate_client.api, api_name)
    api.side_effect = [{"message": {"Items": []}}, {"message": {"Items": []}}]

    def _sent():
        call = api.call_args
        return call.kwargs.get("params") or call.args[-1]

    getattr(server, tool)(exclude_status="SKIPPED", **args)
    assert _sent()["excludeStatus"] == "SKIPPED"
    getattr(server, tool)(**args)
    assert "excludeStatus" not in _sent()


def test_the_execution_tools_describe_skipped_records():
    for tool in (server.list_executions, server.list_workflow_executions,
                 server.get_execution_details):
        assert "SKIPPED" in (tool.__doc__ or "")


# The statuses the execution lists can return: EXECUTION_LIST_STATUSES in
# backend/backend/models/executions.py.
_EXECUTION_LIST_STATUSES = ("NEW", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT",
                            "SKIPPED")


def test_list_executions_names_every_filterable_status():
    # #2361: the description is all a model sees; a status it leaves out reads as one it cannot filter on.
    doc = server.list_executions.__doc__ or ""
    named = re.search(r"status \(([^)]*)\)", doc)
    assert named, "the status filter's value list is missing"
    assert tuple(v.strip() for v in named.group(1).split(",")) == _EXECUTION_LIST_STATUSES


_WORK_BUDGET_WARNING = (
    "This page stopped at its per-request work budget after reading 20 pages of the execution "
    "index, so executions that match may not be listed."
)


def test_list_executions_surfaces_the_work_budget_bound(real_paginate_client):
    """The second bound that can shorten a page. It arrives as another `warnings` string rather than
    a new key, so it needs no entry in `passthrough_keys` (which drops unknown scalars silently) —
    this pins that it genuinely reaches the agent."""
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [], "NextToken": "t1", "warnings": [_WORK_BUDGET_WARNING]}},
        {"message": {"Items": [{"workflowExecutionId": "e1"}]}},
    ]

    result = server.list_executions()

    assert result["warnings"] == [_WORK_BUDGET_WARNING]
    assert result["truncated"] is True


def test_list_executions_keeps_both_bounds_in_the_order_they_fired(real_paginate_client):
    # The distinct-asset bound is reported first by the service; collapsing the two or reordering them
    # would leave an agent unable to say which limit it hit.
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [], "warnings": [_WITHHELD_WARNING, _WORK_BUDGET_WARNING]}},
    ]

    result = server.list_executions()

    assert result["warnings"] == [_WITHHELD_WARNING, _WORK_BUDGET_WARNING]


def test_list_executions_echoes_the_applied_date_window(real_paginate_client):
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [], "filterStartDate": "2026-05-11", "filterEndDate": "2026-08-09"}},
    ]

    result = server.list_executions()

    # Without the echo an agent is never told it saw only the last 90 days.
    assert result["filterStartDate"] == "2026-05-11"
    assert result["filterEndDate"] == "2026-08-09"


def test_list_executions_clean_walk_adds_no_warning_keys(real_paginate_client):
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [{"workflowExecutionId": "e1"}]}},
    ]

    result = server.list_executions()

    assert result["count"] == 1, "items must still be read from the page (one unwrap, not two)"
    assert "warnings" not in result
    assert result.get("truncated") is None


def test_list_executions_forwards_the_filters_on_every_page(real_paginate_client):
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [], "NextToken": "t1"}},
        {"message": {"Items": []}},
    ]

    server.list_executions(status="FAILED", workflow_id="wf1")

    for call in real_paginate_client.api.list_executions.call_args_list:
        assert call.kwargs["params"]["status"] == "FAILED"
        assert call.kwargs["params"]["workflowId"] == "wf1"


# --- list_workflows include_archived --------------------------------------


def test_list_workflows_forwards_include_archived(mock_client):
    """An archived workflow is filtered out server-side, so unarchive_workflow's required id is
    only discoverable through this flag."""
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_workflows(include_archived=True)

    mock_client.paginate.call_args.args[0]({"pageSize": 100})
    assert mock_client.api.list_workflows.call_args.kwargs["include_archived"] is True


def test_list_workflows_excludes_archived_by_default(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.list_workflows()

    mock_client.paginate.call_args.args[0]({"pageSize": 100})
    assert mock_client.api.list_workflows.call_args.kwargs["include_archived"] is False


# --- get_execution_logs full-mode paging ----------------------------------


def test_get_execution_logs_forwards_the_full_mode_paging_params(mock_client):
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_logs.return_value = {"events": []}

    server.get_execution_logs(
        "e1", mode="full", limit=1000, next_token="tok", filter_pattern="Traceback",
        start_time=1, end_time=2,
    )

    params = mock_client.api.get_execution_logs.call_args.kwargs["params"]
    assert params["limit"] == 1000
    assert params["nextToken"] == "tok"
    assert params["filterPattern"] == "Traceback"
    assert params["startTime"] == 1
    assert params["endTime"] == 2


def test_get_execution_logs_omits_full_mode_params_in_truncated_mode(mock_client):
    """Truncated mode serves stored text and acts on none of these, so they are not sent."""
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_logs.return_value = {}

    server.get_execution_logs("e1", mode="truncated", limit=500, next_token="tok")

    params = mock_client.api.get_execution_logs.call_args.kwargs["params"]
    assert params == {"mode": "truncated"}


def test_get_execution_logs_sends_only_mode_when_nothing_is_narrowed(mock_client):
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_logs.return_value = {}

    server.get_execution_logs("e1")

    assert mock_client.api.get_execution_logs.call_args.kwargs["params"] == {"mode": "full"}


# --- get_execution_details sub-execution flag ------------------------------


def test_get_execution_details_sends_no_params_by_default(mock_client):
    """The default read is the cheap one: no includeSubExecutions, no history reads server-side."""
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_details.return_value = {"pipelines": []}

    server.get_execution_details("e1")

    mock_client.api.get_execution_details.assert_called_once_with("e1", params=None)


def test_get_execution_details_forwards_the_sub_execution_flag(mock_client):
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_details.return_value = {"pipelines": []}

    server.get_execution_details("e1", include_sub_executions=True)

    params = mock_client.api.get_execution_details.call_args.kwargs["params"]
    assert params == {"includeSubExecutions": "true"}


def test_get_execution_details_passes_the_workflow_version_fields_through(mock_client):
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_details.return_value = {
        "pipelines": [], "workflowVersion": 3, "workflowVersionCurrent": False}

    result = server.get_execution_details("e1")

    assert result["workflowVersion"] == 3
    assert result["workflowVersionCurrent"] is False


def test_get_execution_logs_forwards_log_id_and_stage_name_in_full_mode(mock_client):
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_logs.return_value = {"events": []}

    server.get_execution_logs(
        "e1", mode="full", pipeline_execution_id="pe1", log_id="3f9a0c1d2e4b5a67",
        stage_name="PdalConverterBatchJob",
    )

    params = mock_client.api.get_execution_logs.call_args.kwargs["params"]
    assert params == {"mode": "full", "pipelineExecutionId": "pe1",
                      # pragma: allowlist nextline secret
                      "logId": "3f9a0c1d2e4b5a67", "stageName": "PdalConverterBatchJob"}


def test_get_execution_logs_omits_log_id_and_stage_name_in_truncated_mode(mock_client):
    """Both read a live source, so like the paging options they are not sent in truncated mode."""
    mock_client.unwrap_message.side_effect = lambda page: page
    mock_client.api.get_execution_logs.return_value = {}

    server.get_execution_logs("e1", mode="truncated", pipeline_execution_id="pe1",
                              log_id="3f9a0c1d2e4b5a67", stage_name="Convert")

    params = mock_client.api.get_execution_logs.call_args.kwargs["params"]
    assert params == {"mode": "truncated", "pipelineExecutionId": "pe1"}


# --- page_execution_detail_metadata ---------------------------------------


def test_page_execution_detail_metadata_defaults_to_the_input_collection(mock_client):
    mock_client.paginate.return_value = {"Items": [{"assetId": "a1"}], "count": 1}
    result = server.page_execution_detail_metadata("e1")

    fetch = mock_client.paginate.call_args.args[0]
    fetch({"pageSize": 100})
    params = mock_client.api.get_execution_details_metadata.call_args.kwargs["params"]
    assert params["collection"] == "input"
    # The collection is echoed back so an agent reading the result knows which half it holds.
    assert result["collection"] == "input"


def test_page_execution_detail_metadata_forwards_collection_and_pipeline_filter(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.page_execution_detail_metadata("e1", collection="output", pipeline_id="p1")

    fetch = mock_client.paginate.call_args.args[0]
    fetch({"pageSize": 100, "startingToken": "tok"})
    call = mock_client.api.get_execution_details_metadata.call_args
    assert call.args[0] == "e1"
    # Every page repeats the filters: the token is only valid alongside the collection and
    # pipelineId it was issued with.
    assert call.kwargs["params"] == {
        "pageSize": 100,
        "startingToken": "tok",
        "collection": "output",
        "pipelineId": "p1",
    }


def test_page_execution_detail_metadata_rejects_an_unknown_collection(mock_client):
    result = server.page_execution_detail_metadata("e1", collection="bogus")
    assert "collection must be one of" in result["error"]
    assert not mock_client.paginate.called


def test_page_execution_detail_metadata_caps_page_size(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.page_execution_detail_metadata("e1")
    assert mock_client.paginate.call_args.kwargs["page_size"] <= 500


def test_page_execution_detail_metadata_reads_the_items_field(mock_client):
    """paginate() defaults items_key to "Items", which is the list field this endpoint returns —
    a mismatch silently yields zero rows."""
    real_paginate = server.VamsClient.paginate
    mock_client.config = server.CONFIG
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.api.get_execution_details_metadata.side_effect = [
        {"message": {"Items": [{"assetId": "a1"}], "collection": "input", "NextToken": "t1"}},
        {"message": {"Items": [{"assetId": "a2"}], "collection": "input"}},
    ]
    mock_client.paginate = lambda *args, **kwargs: real_paginate(mock_client, *args, **kwargs)

    result = server.page_execution_detail_metadata("e1")

    assert [row["assetId"] for row in result["Items"]] == ["a1", "a2"]
    # NextToken absent on the second page ends the walk, and nothing is flagged truncated.
    assert result.get("truncated") is None


# --- Docstring contract checks -------------------------------------------
#
# A tool's docstring IS its agent-visible schema: `body`/`updates` params are opaque
# dicts, so a field absent from the docstring is a field no agent ever emits, and a
# response collection left undescribed is one no agent reads. Assert on the text.
#
# The gated tools are not registered at the default settings, so read their source
# docstring rather than the registered tool metadata.

SOURCE_TEXT = SOURCE_PATH.read_text(encoding="utf-8")


def _docstring_of(name):
    """The named function's docstring, collapsed to single-spaced text so an assertion is not
    sensitive to where a sentence happens to wrap."""
    import ast

    for node in ast.walk(ast.parse(SOURCE_TEXT)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return " ".join((ast.get_docstring(node) or "").split())
    raise AssertionError(f"no function named {name!r} in {SOURCE_PATH.name}")


@pytest.mark.parametrize(
    "fragment",
    [
        "metadataSourceAssets",
        "metadataSourceDatabaseId",
        # The constraints an agent cannot infer from the field names. Matched
        # case-insensitively; the docstring capitalizes several for emphasis.
        "rejected",
        "no input files",
        "optional",
        "warnings",
    ],
)
def test_execute_workflow_docstring_describes_the_metadata_source_fields(fragment):
    assert fragment.lower() in _docstring_of("execute_workflow").lower()


@pytest.mark.parametrize(
    "fragment",
    # A null schemaName, fields or enabled is not a way to clear it; a null restriction is.
    ["sent as null is left unchanged", "removes the restriction"],
)
def test_update_metadata_schema_docstring_states_the_null_semantics(fragment):
    assert fragment in _docstring_of("update_metadata_schema")


@pytest.mark.parametrize(
    "fragment",
    ["inputMetadata", "inputDatabaseMetadata", "metadataSourceDatabases", "truncatedCollections",
     # Where an agent goes when a metadata collection is flagged partial. Without this the
     # truncation flag reads as a dead end and the agent reports the shortened count.
     "page_execution_detail_metadata"],
)
def test_get_execution_details_docstring_describes_the_metadata_collections(fragment):
    assert fragment in _docstring_of("get_execution_details")


@pytest.mark.parametrize(
    "fragment",
    # The collection names an agent must pass verbatim, and the two row shapes it renders.
    ["inputDatabase", "truncatedCollections", "pipelineId", "targetFilePath", "metadataValue",
     "metadataType"],
)
def test_page_execution_detail_metadata_docstring_describes_collections_and_rows(fragment):
    assert fragment in _docstring_of("page_execution_detail_metadata")


@pytest.mark.parametrize(
    "fragment",
    # A null field is not a way to clear it; an empty tag list is.
    ["sent as null is left unchanged", "tags=[] clears the tag list"],
)
def test_update_asset_docstring_states_the_null_and_empty_list_semantics(fragment):
    assert fragment in _docstring_of("update_asset")


@pytest.mark.parametrize(
    "tool", ["create_pipeline", "create_workflow", "create_pipeline_template"]
)
def test_config_tool_docstrings_list_every_metadata_input_key(tool):
    # A key missing here is a key an agent never sets; the backend rejects unknown ones,
    # so the list must match the model's exactly.
    docstring = _docstring_of(tool)
    for key in ("assetMetadata", "fileMetadata", "fileAttributes", "databaseMetadata",
                "assetFileMetadata", "metadataSchema"):
        assert key in docstring, f"{tool} docstring omits metadataInputs.{key}"
    # A four-key description would tell an agent the opt-in keys are rejected.
    assert "four-key" not in docstring and "exactly four keys" not in docstring, tool


@pytest.mark.parametrize("tool", ["get_execution_details", "page_execution_detail_metadata"])
def test_execution_metadata_tools_explain_the_expanded_flag(tool):
    # Without it an agent counts a whole-asset run's context records as the step's input files.
    docstring = _docstring_of(tool)
    assert "`expanded`" in docstring or "expanded}" in docstring, tool
    assert "not one of its input files" in docstring or "not an input file" in docstring, tool


@pytest.mark.parametrize("value", ["perAsset", "perInputFile", "perInputFileVersion"])
def test_create_workflow_docstring_names_every_concurrency_restriction(value):
    # The value set is closed on the backend; a value absent here is one no agent ever sets.
    assert value in _docstring_of("create_workflow")


@pytest.mark.parametrize("fragment", ["perInputFileVersion", "WorkflowAlreadyRunningError",
                                      "WorkflowQueueFullError", "Nothing started"])
def test_execute_workflow_docstring_explains_a_concurrency_refusal(fragment):
    # An agent reading the refusal must know nothing ran and that the remedy is to wait, not retry now.
    assert fragment in _docstring_of("execute_workflow")


def test_rerun_execution_docstring_mentions_warnings():
    assert "warnings" in _docstring_of("rerun_execution")


def test_rerun_execution_docstring_states_the_input_version_rule():
    """A re-run reads a file at the version the original launch pinned and otherwise takes the
    current version. An agent that assumes a re-run reproduces the original bytes reports a
    comparison that never held."""
    docstring = _docstring_of("rerun_execution").lower()
    assert "pinned" in docstring
    assert "current version" in docstring
    assert "before 2.7.0" in docstring


def test_rerun_execution_docstring_says_the_group_id_assigns_rather_than_selects():
    """executionGroupId sets the NEW execution's group membership; exactly one execution is
    launched. A docstring promising a group re-run makes an agent report runs that never started."""
    docstring = _docstring_of("rerun_execution").lower()
    assert "assigns" in docstring
    assert "does not select" in docstring
    # And it must not still promise the inverted behaviour.
    assert "re-run every execution in the group" not in docstring


def test_get_execution_details_docstring_does_not_gate_the_config_location_on_truncation():
    """renderedConfigLocation is emitted whenever the S3 object exists. Describing it as
    truncation-only means an agent diagnoses from the pre-system-tag inline body instead."""
    docstring = _docstring_of("get_execution_details")
    assert "renderedConfigLocation" in docstring
    assert "NOT only on truncation" in docstring
    # The two fields are different stages of the same body, and the docstring must say which is which.
    assert "PRE-system-tag" in docstring
    assert "FULLY" in docstring
    assert "When `renderedConfigTruncated` is true the entry also carries" not in docstring


@pytest.mark.parametrize(
    "fragment",
    # An agent that cannot page cannot reach a real container's error, and reports a wrong
    # conclusion from the first 100 events rather than an incomplete read. Matched
    # case-insensitively; the docstring capitalizes the time unit for emphasis.
    ["limit", "nextToken", "1000", "milliseconds"],
)
def test_get_execution_logs_docstring_describes_full_mode_paging(fragment):
    assert fragment.lower() in _docstring_of("get_execution_logs").lower()


def test_get_execution_logs_docstring_scopes_the_token_to_the_events_list():
    """The token is CloudWatch's and continues `events` only; `sfnHistoryEvents` comes from the Step
    Functions history and is served on a first call. Promising the token carries both makes an agent
    page away from the one section that is always available."""
    docstring = _docstring_of("get_execution_logs")
    assert "sfnHistoryEvents" in docstring
    assert "continues only the `events` list" in docstring


@pytest.mark.parametrize(
    "fragment",
    # A page can withhold rows; the docstring is where an agent learns a short list may be one. Two
    # bounds can shorten it — the distinct-asset cap and the per-request work budget — and an agent
    # told about only one will read the other as an absence of matches.
    ["warnings", "WITHHELD", "truncated", "filterStartDate",
     "distinct assets", "work budget"],
)
def test_list_executions_docstring_describes_withheld_rows(fragment):
    assert fragment in _docstring_of("list_executions")


def test_list_executions_docstring_names_the_output_asset_gate():
    """Visibility is filtered on the asset a run WROTE to as well as the assets it read, so a run can
    be absent for a reason the date window and the filters do not explain. An agent that does not
    know this reports the run as non-existent."""
    docstring = _docstring_of("list_executions")
    assert "wrote to" in docstring


@pytest.mark.parametrize("tool", ["create_pipeline", "update_pipeline"])
def test_pipeline_save_docstrings_tell_the_agent_to_relay_warnings(tool):
    assert "warnings" in _docstring_of(tool)


@pytest.mark.parametrize(
    "fragment",
    # The two new per-step keys and the flag that gates one of them; `logId` is how an agent moves
    # from a listed source to reading it with get_execution_logs.
    ["availableLogs", "subExecutions", "include_sub_executions", "logId", "caught",
     "pipelines.subExecutions"],
)
def test_get_execution_details_docstring_describes_sub_processes_and_log_sources(fragment):
    assert fragment in _docstring_of("get_execution_details")


@pytest.mark.parametrize(
    "fragment",
    # The source list and its statuses, the two narrowing parameters, and the scope they need.
    ["logSources", "log_id", "stage_name", "pipeline_execution_id", "unscoped", "404"],
)
def test_get_execution_logs_docstring_describes_log_sources(fragment):
    assert fragment in _docstring_of("get_execution_logs")


def test_list_workflows_docstring_mentions_archived_discovery():
    assert "include_archived" in _docstring_of("list_workflows")


# --- Every paginated read tool must describe its bound ----------------------
#
# S6b-mcp#9. `paginate()` emitted `truncated` and `note`, but only list_executions and
# page_execution_detail_metadata mentioned a bound in their docstrings. The rest were one-liners that
# assert completeness — "List files belonging to an asset (auto-paginated)." — so an agent that
# received 2,000 of an asset's 12,000 files had nothing telling it not to report that as the count, or
# not to answer "file X is not in this asset". Mandatory Rule 8: the docstring must say what the flag
# means for the agent's CONCLUSION, not merely that the field exists.

_PAGINATED_READ_TOOLS = (
    "list_databases",
    "list_buckets",
    "list_assets",
    "list_asset_files",
    "get_asset_metadata",
    "get_database_metadata",
    "list_asset_versions",
    "get_asset_history",
    "list_metadata_schemas",
    "list_workflows",
    "list_workflow_executions",
    "list_tags",
    "list_tag_types",
    "list_pipelines",
    "list_executions",
    "page_execution_detail_metadata",
    "list_subscriptions",
    "list_api_keys",
    "list_user_api_keys",
    "list_zip_downloads",
    "list_compliance_evaluations",
)


@pytest.mark.parametrize("tool", _PAGINATED_READ_TOOLS)
def test_paginated_read_docstrings_describe_the_bound(tool):
    docstring = _docstring_of(tool)
    assert docstring, f"{tool} has no docstring, so this assertion would be vacuous"
    assert "truncated" in docstring, f"{tool} does not tell the agent a short list may be bounded"
    assert "starting_token" in docstring, f"{tool} does not say how to continue the walk"


@pytest.mark.parametrize("tool", _PAGINATED_READ_TOOLS)
def test_paginated_read_tools_accept_a_starting_token(tool):
    """The docstring promise above has to be backed by a real parameter.

    Read off the live signature rather than the source text: a docstring that describes a parameter
    the function does not take is worse than silence — the agent's call is rejected by the schema.
    """
    import inspect

    parameters = inspect.signature(getattr(server, tool)).parameters
    assert "starting_token" in parameters, f"{tool} documents starting_token but does not accept it"
    assert parameters["starting_token"].default is None


def test_the_docstring_bound_check_would_fire_on_a_one_liner():
    """Positive control for the two tests above.

    `_docstring_of` resolves by AST over the file, so a renamed helper or a changed decorator order
    would make it raise rather than silently pass — but a tool whose docstring simply lacks the
    sentence must fail, and this proves the assertion is capable of failing. `get_search_fields` is a
    non-paginated read tool: it is a genuine one-liner and correctly says nothing about a bound.
    """
    one_liner = _docstring_of("get_search_fields")
    assert one_liner
    assert "truncated" not in one_liner


@pytest.mark.parametrize(
    "fragment",
    # generate_download_url sits in the unconditional read gate, so it hands out an S3 bearer
    # credential on a deployment with writes and destructive operations both disabled. The docstring
    # is the only place the operator reading the tool list, and the agent deciding whether to call
    # it, learn what the returned string is, how long it stays usable, where it ends up, and the one
    # deployment setting that bounds it. Matched on identifiers and one exact phrase rather than
    # prose, so a copy-edit does not fail the suite.
    [
        "bearer credential",
        "presignedUrlTimeoutSeconds",
        "24 hours",
        "at most",
        "credentials that signed",
        "transcript",
        "presignedUrlNetworkRestrictions",
        "allowedIpRanges",
        "allowedVpceIds",
    ],
)
def test_generate_download_url_docstring_names_the_credential_exposure(fragment):
    assert fragment in _docstring_of("generate_download_url")


def test_generate_download_url_docstring_positive_control():
    """Control for the assertions above: prove the helper read this tool's real docstring rather
    than an empty one, by pinning text that predates them."""
    docstring = _docstring_of("generate_download_url")
    assert docstring, "no docstring was read, so every fragment assertion above is vacuous"
    assert "presigned download URL for an asset file" in docstring


# Every pipeline/workflow/execution APIClient method returns the handler's raw
# {"message": ...} envelope, unlike the asset/database methods. paginate() unwraps
# it for list tools; single-object and write tools must unwrap it themselves, or an
# agent receives a nesting level that no other tool has.


@pytest.mark.parametrize(
    "call",
    [
        lambda: server.get_pipeline("db1", "p1"),
        lambda: server.list_pipeline_templates("db1", "p1"),
        lambda: server.get_pipeline_template("db1", "p1", "t1"),
        lambda: server.get_pipeline_template_tag_schema("db1", "p1", "t1"),
        lambda: server.get_workflow("db1", "w1"),
        lambda: server.get_workflow_trigger("db1", "w1", "fileUpload"),
        lambda: server.get_execution_details("e1"),
        lambda: server.get_execution_logs("e1"),
        lambda: server.get_workflow_queue_status(),
    ],
)
def test_orchestration_reads_unwrap_the_message_envelope(mock_client, call):
    payload = {"pipelineId": "p1", "Items": [{"templateId": "t1"}]}
    # Whichever APIClient method the tool reaches for, return the wrapped shape.
    mock_client.api = MagicMock()
    mock_client.api.mock_add_spec([])  # no spec: any attribute is a child mock
    for attr in (
        "get_pipeline",
        "list_pipeline_templates",
        "get_pipeline_template",
        "get_pipeline_template_tag_schema",
        "get_workflow",
        "get_workflow_trigger",
        "get_execution_details",
        "get_execution_logs",
        "get_execution_queue_status",
    ):
        setattr(mock_client.api, attr, MagicMock(return_value={"message": payload}))
    mock_client.unwrap_message.side_effect = lambda page: (
        page.get("message") if isinstance(page, dict) and isinstance(page.get("message"), dict) else page
    )

    result = call()
    assert result == payload, "tool returned the raw envelope instead of the payload"
    assert mock_client.unwrap_message.called


# Archiving a pipeline or workflow also sets enabled=False, so an unarchive that clears
# only the archived flag restores a row that lists normally but cannot be executed.


def _source_of(name):
    """The named function's source, collapsed to single-spaced text."""
    import ast

    for node in ast.walk(ast.parse(SOURCE_TEXT)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return " ".join(ast.unparse(node).split())
    raise AssertionError(f"no function named {name!r} in {SOURCE_PATH.name}")


@pytest.mark.parametrize("tool", ["unarchive_pipeline", "unarchive_workflow"])
def test_unarchive_re_enables_unless_kept_disabled(tool):
    source = _source_of(tool)
    assert "'archived': False" in source, f"{tool} does not clear the archived flag"
    assert "'enabled'" in source, f"{tool} leaves the row disabled, so it stays unrunnable"
    assert "keep_disabled" in source, f"{tool} offers no way to restore without re-enabling"


@pytest.mark.parametrize(
    "tool",
    [
        "archive_pipeline",
        "unarchive_pipeline",
        "archive_workflow",
        "unarchive_workflow",
        "delete_pipeline_template",
        "delete_workflow_trigger",
        "permanent_delete_execution",
    ],
)
def test_orchestration_destructive_tools_unwrap_the_message_envelope(tool):
    assert "unwrap_message" in _source_of(tool), (
        f"{tool} returns the raw {{'message': ...}} envelope, a nesting level no other tool has"
    )


# A pipeline save reports its non-blocking warnings as a SIBLING of `message`, and the response model
# has no warnings field — so plain unwrapping discards the only copy and the agent reports a clean
# success for a pipeline that saved into a silently broken state.


@pytest.fixture
def sibling_warning_client(mock_client):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    return mock_client


def test_unwrap_message_with_warnings_keeps_the_sibling_array(sibling_warning_client):
    payload = server._unwrap_message_with_warnings(
        {"message": {"pipelineId": "p1"}, "warnings": ["no default template chosen"]}
    )
    assert payload == {"pipelineId": "p1", "warnings": ["no default template chosen"]}
    assert "message" not in payload, "the envelope must still be unwrapped exactly once"


def test_unwrap_message_with_warnings_matches_plain_unwrap_when_clean(sibling_warning_client):
    page = {"message": {"pipelineId": "p1"}}
    assert server._unwrap_message_with_warnings(page) == server.VamsClient.unwrap_message(page)


def test_unwrap_message_with_warnings_passes_unenveloped_payloads_through(sibling_warning_client):
    """Asset/database APIClient methods return already-unwrapped data. Re-unwrapping or copying one
    would change the shape those tools return."""
    asset = {"assetId": "a1", "warnings": ["ignored"]}
    assert server._unwrap_message_with_warnings(asset) is asset


def test_unwrap_message_with_warnings_handles_a_string_message(sibling_warning_client):
    """An abort answers {"message": "Execution aborted"} — a string is not an envelope, so the whole
    dict (warnings included) passes through."""
    abort = {"message": "Execution aborted", "warnings": ["sub-process left running"]}
    assert server._unwrap_message_with_warnings(abort) == abort


def test_unwrap_message_with_warnings_keeps_only_the_named_siblings(sibling_warning_client):
    """The default keeps `warnings` alone (pipeline saves); an abort names `notAbortable` as well."""
    group = {"message": {"groupId": "g1"}, "warnings": ["e1: w"], "notAbortable": [{"executionId": "e2"}],
             "other": "x"}
    assert server._unwrap_message_with_warnings(group) == {"groupId": "g1", "warnings": ["e1: w"]}
    assert server._unwrap_message_with_warnings(group, siblings=("warnings", "notAbortable")) == {
        "groupId": "g1", "warnings": ["e1: w"], "notAbortable": [{"executionId": "e2"}]}
    clean = {"message": {"groupId": "g1"}, "warnings": [], "notAbortable": []}
    assert server._unwrap_message_with_warnings(clean, siblings=("warnings", "notAbortable")) == {
        "groupId": "g1"}


@pytest.mark.parametrize("tool", ["create_pipeline", "update_pipeline", "unarchive_pipeline", "abort_execution"])
def test_mutating_tools_preserve_sibling_warnings(tool):
    source = _source_of(tool)
    assert "_unwrap_message_with_warnings" in source, (
        f"{tool} drops the sibling `warnings` array, so an incomplete operation reports clean success"
    )


@pytest.mark.parametrize(
    "tool",
    # These either nest warnings inside the response model or answer with a string `message`, so
    # plain unwrapping loses nothing. Group abort is excluded: it now has sibling warnings.
    ["create_workflow", "update_workflow", "execute_workflow", "rerun_execution"],
)
def test_non_pipeline_saves_stay_on_plain_unwrap(tool):
    source = _source_of(tool)
    assert "_unwrap_message_with_warnings" not in source
    assert "unwrap_message" in source


# --- The compute cautions must name the same three tools everywhere ----------
#
# S6-TOOLS-014. `abort_execution` sat in the writes gate — correctly, since it removes no stored data
# — but its own docstring says "Aborting is not reversible" and the group form terminates every active
# run in a group. `CLAUDE.md` Rule 4 and the README's autoApprove caution named only
# `execute_workflow` and `rerun_execution`, so an operator who enabled writes while deliberately
# leaving destructive off had nothing telling them the writes gate included an irreversible group-wide
# kill of running AWS compute. The classification is now stated in all three places, so the risk of
# drift moves to keeping them in step — which is what this asserts.

_COMPUTE_CAUTION_TOOLS = (
    "execute_workflow", "rerun_execution", "abort_execution",
    # A pipeline rule runs a workflow execution per evaluated asset, so these four start compute too:
    # one asset, every bound asset, and the two ways a cascade's re-evaluation is set running.
    "evaluate_asset_compliance", "sweep_compliance_schema", "create_compliance_cascade",
    "approve_compliance_cascade",
)


def _sibling_doc(name):
    return (SOURCE_PATH.resolve().parents[1] / name).read_text(encoding="utf-8")


def _readme_compute_caution_paragraph():
    """The README paragraph that tells the reader what to keep out of `autoApprove`.

    Located by content rather than by an offset from one phrase: an offset window silently excludes
    whichever tool happens to be named before the anchor, which is how a green assertion can cover
    two of the three names.
    """
    paragraphs = [p for p in _sibling_doc("README.md").split("\n\n")
                  if "autoApprove" in p and "incur cost" in p]
    assert len(paragraphs) == 1, (
        f"expected exactly one compute-caution paragraph in README.md, found {len(paragraphs)}")
    return paragraphs[0]


@pytest.mark.parametrize("tool", _COMPUTE_CAUTION_TOOLS)
def test_readme_autoapprove_caution_names_every_compute_tool(tool):
    paragraph = _readme_compute_caution_paragraph()
    assert f"`{tool}`" in paragraph, f"the README autoApprove caution does not name {tool}"


@pytest.mark.parametrize("tool", _COMPUTE_CAUTION_TOOLS)
def test_steering_rule_4_names_every_compute_tool(tool):
    steering = _sibling_doc("CLAUDE.md")
    assert f"`{tool}`" in steering, f"CLAUDE.md Rule 4 does not classify {tool}"


@pytest.mark.parametrize(
    "fragment",
    # An operator who enables writes while deliberately leaving destructive off has to be able to
    # learn from the tool description that this one irreversibly stops running compute and fans out
    # across a group. Read from the source docstring because the tool is absent at the default gates.
    ["NOT reversible", "STOPS running AWS compute", "fans out", "autoApprove"],
)
def test_abort_execution_docstring_states_the_compute_risk(fragment):
    docstring = _docstring_of("abort_execution")
    assert docstring, "no docstring was read, so this assertion would be vacuous"
    assert fragment in docstring


# --- The per-asset execution list must not swallow its page metadata --------
#
# The asset-scoped listing returns `filterStartDate` (and `filterEndDate`) and a `warnings` array as
# SIBLINGS of `Items` inside the `message` envelope, exactly as the global one does. paginate()
# rebuilds its result from the accumulated items alone, so on that helper an asset whose last run
# predates the default 90-day window reads as an asset that has never been processed, and a page
# capped by the executions-inspected limit reads as the asset's complete history.

_ASSET_INSPECT_WARNING = (
    "This page reached the limit of 200 executions inspected for this asset, so older executions "
    "are not listed. Narrow the filters or continue with NextToken to see the rest."
)


def test_list_workflow_executions_surfaces_page_warnings_and_flags_truncated(real_paginate_client):
    # The last page carries no NextToken, so the warning is the only thing that can mark this
    # result incomplete.
    real_paginate_client.api.list_workflow_executions.side_effect = [
        {"message": {"Items": [{"workflowExecutionId": "e1"}], "NextToken": "t1",
                     "warnings": [_ASSET_INSPECT_WARNING]}},
        {"message": {"Items": [{"workflowExecutionId": "e2"}], "warnings": [_ASSET_INSPECT_WARNING]}},
    ]

    result = server.list_workflow_executions("db1", "a1")

    assert [row["workflowExecutionId"] for row in result["Items"]] == ["e1", "e2"]
    # Reported once even though both pages carried it.
    assert result["warnings"] == [_ASSET_INSPECT_WARNING]
    assert result["truncated"] is True


def test_list_workflow_executions_echoes_the_applied_date_window(real_paginate_client):
    """The 90-day lower bound is applied whether or not the caller asked for one, so without the echo
    an empty list is indistinguishable from an asset that has never been processed."""
    real_paginate_client.api.list_workflow_executions.side_effect = [
        {"message": {"Items": [], "filterStartDate": "2026-05-20T00:00:00Z",
                     "filterEndDate": "2026-08-18T00:00:00Z"}},
    ]

    result = server.list_workflow_executions("db1", "a1")

    assert result["filterStartDate"] == "2026-05-20T00:00:00Z"
    assert result["filterEndDate"] == "2026-08-18T00:00:00Z"


def test_list_workflow_executions_clean_walk_adds_no_warning_keys(real_paginate_client):
    """Negative control: the helper must not manufacture a bound on a complete page, or `truncated`
    stops meaning anything."""
    real_paginate_client.api.list_workflow_executions.side_effect = [
        {"message": {"Items": [{"workflowExecutionId": "e1"}]}},
    ]

    result = server.list_workflow_executions("db1", "a1")

    assert result["count"] == 1, "items must still be read from the page (one unwrap, not two)"
    assert "warnings" not in result
    assert result.get("truncated") is None


@pytest.mark.parametrize(
    "fragment",
    # The date bound went unmentioned entirely, which is the half of this an agent cannot infer: an
    # empty result reads as "never processed" rather than "older than the window".
    ["filterStartDate", "90 days", "warnings", "WITHHELD", "truncated", "starting_token"],
)
def test_list_workflow_executions_docstring_describes_the_window_and_withheld_rows(fragment):
    assert fragment in _docstring_of("list_workflow_executions")


# --- Both execution list tools forward every filter the endpoint applies -----
#
# Both endpoints accept six equality filters plus the date window. A parameter absent from the tool
# surface pins the agent to the server default with no error, so "why did this fail in March?" and
# "list this group's members" are unanswerable rather than unsupported. Asserted on the params that
# reach the APIClient, since a dropped one is a silent server default no return-value check catches.

_GLOBAL_LIST_FILTER_PARAMETERS = (
    "status", "workflow_id", "workflow_database_id", "trigger_type", "group_id",
    "triggered_by_user_id", "filter_start_date", "filter_end_date",
)

_ASSET_LIST_FILTER_PARAMETERS = (
    "workflow_id", "workflow_database_id", "status", "trigger_type", "group_id",
    "triggered_by_user_id", "filter_start_date", "filter_end_date",
)


@pytest.mark.parametrize(
    ("tool", "parameters"),
    [
        ("list_executions", _GLOBAL_LIST_FILTER_PARAMETERS),
        ("list_workflow_executions", _ASSET_LIST_FILTER_PARAMETERS),
    ],
)
def test_execution_list_tools_accept_every_narrowing_parameter(tool, parameters):
    """Read off the live signature: the agent's call is rejected by the schema for a parameter the
    docstring describes but the function does not take."""
    import inspect

    declared = inspect.signature(getattr(server, tool)).parameters
    missing = [name for name in parameters if name not in declared]
    assert not missing, f"{tool} does not accept {missing}"


_FILTER_ARGUMENTS = {
    "status": "FAILED",
    "workflow_id": "wf1",
    "workflow_database_id": "wdb1",
    "trigger_type": "Manual",
    "group_id": "grp-1",
    "triggered_by_user_id": "u1",
    "filter_start_date": "2026-01-01T00:00:00Z",
    "filter_end_date": "2026-02-01T00:00:00Z",
}

_EXPECTED_QUERY_KEYS = {
    "status": "status",
    "workflow_id": "workflowId",
    "workflow_database_id": "workflowDatabaseId",
    "trigger_type": "triggerType",
    "group_id": "groupId",
    "triggered_by_user_id": "triggeredByUserId",
    "filter_start_date": "filterStartDate",
    "filter_end_date": "filterEndDate",
}


def test_list_executions_forwards_every_filter_on_every_page(real_paginate_client):
    real_paginate_client.api.list_executions.side_effect = [
        {"message": {"Items": [], "NextToken": "t1"}},
        {"message": {"Items": []}},
    ]

    result = server.list_executions(**_FILTER_ARGUMENTS)

    assert "error_type" not in result, result
    calls = real_paginate_client.api.list_executions.call_args_list
    assert len(calls) == 2, "a filter-pinned walk must repeat its filters, so both pages are checked"
    for call in calls:
        sent = call.kwargs["params"]
        for argument, key in _EXPECTED_QUERY_KEYS.items():
            assert sent.get(key) == _FILTER_ARGUMENTS[argument], f"{key} did not reach the endpoint"


def test_list_workflow_executions_forwards_every_filter_on_every_page(real_paginate_client):
    """workflow_id / workflow_database_id keep travelling as the APIClient's own keyword arguments
    (it folds them into the query itself); the rest ride in `params`."""
    real_paginate_client.api.list_workflow_executions.side_effect = [
        {"message": {"Items": [], "NextToken": "t1"}},
        {"message": {"Items": []}},
    ]

    result = server.list_workflow_executions("db1", "a1", **_FILTER_ARGUMENTS)

    assert "error_type" not in result, result
    calls = real_paginate_client.api.list_workflow_executions.call_args_list
    assert len(calls) == 2
    for call in calls:
        assert call.kwargs["workflow_id"] == "wf1"
        assert call.kwargs["workflow_database_id"] == "wdb1"
        sent = call.kwargs["params"]
        for argument in ("status", "trigger_type", "group_id", "triggered_by_user_id",
                         "filter_start_date", "filter_end_date"):
            key = _EXPECTED_QUERY_KEYS[argument]
            assert sent.get(key) == _FILTER_ARGUMENTS[argument], f"{key} did not reach the endpoint"


@pytest.mark.parametrize(
    ("call", "recorder"),
    [
        (lambda: server.list_executions(), "list_executions"),
        (lambda: server.list_workflow_executions("db1", "a1"), "list_workflow_executions"),
    ],
)
def test_execution_list_tools_send_no_filter_the_caller_did_not_set(real_paginate_client, call,
                                                                   recorder):
    """An unset filter must be absent, not empty. The handler compares these for equality after
    stripping, and an empty date would be read as a sort-key bound."""
    getattr(real_paginate_client.api, recorder).side_effect = [{"message": {"Items": []}}]

    call()

    sent = getattr(real_paginate_client.api, recorder).call_args.kwargs["params"]
    leaked = sorted(set(_EXPECTED_QUERY_KEYS.values()) & set(sent))
    assert not leaked, f"filters sent without being asked for: {leaked}"


# --- Workflow ids are unique across databases, and every doc must say so -----
#
# create_workflow rejects an id owned by any other database including GLOBAL
# (workflowService.find_workflow_id_owner), and create_pipeline does the same. So a database id is
# never needed to disambiguate one; supplying a guessed one only narrows the result to nothing. The
# agent skill states the rule correctly, and it is the authority for identifier semantics, so the
# MCP text must not teach the opposite.

_DATABASE_SCOPED_CLAIM = "unique only within its database"
_CROSS_DATABASE_RULE = "unique across every database"


def _agent_facing_vamsmcp_texts():
    """server.py plus the operator-facing docs beside it.

    `tests/` is deliberately excluded: this module names the wrong claim as a literal, so scanning
    itself would make the assertion below fail on its own fixture data.
    """
    root = SOURCE_PATH.resolve().parents[1]
    paths = [SOURCE_PATH.resolve(), root / "README.md", root / "CLAUDE.md"]
    return {path.name: path.read_text(encoding="utf-8") for path in paths}


def test_no_vamsmcp_text_claims_a_workflow_id_is_database_scoped():
    offenders = sorted(name for name, text in _agent_facing_vamsmcp_texts().items()
                       if _DATABASE_SCOPED_CLAIM in text)
    assert not offenders, (
        f"{offenders} state the id is only database-unique, which the backend rejects at create")


def test_the_database_scoped_claim_scan_reads_real_files():
    """Positive control for the scan above: prove it read the shipped text rather than empty strings,
    by pinning a sentence that has to be present for the corrected rule to be stated at all."""
    texts = _agent_facing_vamsmcp_texts()
    assert set(texts) == {"server.py", "README.md", "CLAUDE.md"}, sorted(texts)
    assert all(texts.values()), "one of the scanned files read as empty"
    stating = [name for name, text in texts.items() if _CROSS_DATABASE_RULE in text]
    assert "server.py" in stating and "README.md" in stating, (
        f"only {stating} state the cross-database rule")


def test_list_workflow_executions_docstring_states_the_id_identifies_the_workflow():
    """The direction matters: told the id is ambiguous, an agent supplies a guessed database and the
    equality filter empties the page — a successful call reporting the workflow never ran."""
    docstring = _docstring_of("list_workflow_executions")
    assert _CROSS_DATABASE_RULE in docstring
    assert "narrowing filter" in docstring
    assert _DATABASE_SCOPED_CLAIM not in docstring


# ---------------------------------------------------------------------------
# #858: page_execution_detail_files + get_execution_results
# ---------------------------------------------------------------------------


def test_page_execution_detail_files_forwards_collection_and_pipeline(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    result = server.page_execution_detail_files("e1", collection="output", pipeline_id="pA")
    assert result["collection"] == "output"
    # The collection + pipelineId ride on every page's request params (the token is pinned to them).
    call = mock_client.paginate.call_args
    # paginate is called with a _call closure; invoke it to see the params handed to the API.
    inner = call.args[0]
    mock_client.api.get_execution_details_files.return_value = {"Items": []}
    inner({})
    params = mock_client.api.get_execution_details_files.call_args.kwargs["params"]
    assert params["collection"] == "output"
    assert params["pipelineId"] == "pA"


def test_page_execution_detail_files_rejects_inputdatabase(mock_client):
    # Files have no inputDatabase collection (metadata-only split); it must be a clean ValueError.
    result = server.page_execution_detail_files("e1", collection="inputDatabase")
    assert result.get("error_type") == "ValueError"
    assert not mock_client.paginate.called


def test_page_execution_detail_files_defaults_to_input(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    result = server.page_execution_detail_files("e1")
    assert result["collection"] == "input"


def test_page_execution_detail_files_is_capped_at_the_page_size(mock_client):
    mock_client.paginate.return_value = {"Items": [], "count": 0}
    server.page_execution_detail_files("e1", collection="output")
    page_size = mock_client.paginate.call_args.kwargs["page_size"]
    assert page_size <= server.EXECUTION_DETAIL_METADATA_MAX_PAGE_SIZE


def test_get_execution_results_unwraps_the_message_envelope(mock_client):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.api.get_execution_results.return_value = {
        "message": {"resultContent": "hello", "resultContentTruncated": False,
                    "resultRowCount": 1, "resultContentBytes": 5}}
    result = server.get_execution_results("e1")
    assert result == {"resultContent": "hello", "resultContentTruncated": False,
                      "resultRowCount": 1, "resultContentBytes": 5, "pageCount": 1}
    mock_client.api.get_execution_results.assert_called_once_with("e1", params={})


def _result_page(content, token=None, truncated=False):
    page = {"resultContent": content, "resultContentTruncated": truncated,
            "resultRowCount": 1, "resultContentBytes": len(content.encode("utf-8"))}
    if token:
        page["NextToken"] = token
    return {"message": page}


def test_get_execution_results_follows_pages_to_the_end(mock_client):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.api.get_execution_results.side_effect = [
        _result_page("a", "t2"), _result_page("b", "t3", truncated=True), _result_page("c")]
    result = server.get_execution_results("e1")
    assert result["resultContent"] == "abc"
    assert result["resultRowCount"] == 3
    assert result["resultContentTruncated"] is True
    assert result["pageCount"] == 3
    assert "NextToken" not in result and "note" not in result
    sent = [c.kwargs["params"] for c in mock_client.api.get_execution_results.call_args_list]
    assert sent == [{}, {"startingToken": "t2"}, {"startingToken": "t3"}]


def test_get_execution_results_stops_at_the_size_budget_and_says_so(mock_client, monkeypatch):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    monkeypatch.setattr(server, "EXECUTION_RESULT_MAX_BYTES", 4)
    mock_client.api.get_execution_results.side_effect = [
        _result_page("aaa", "t2"), _result_page("bbb", "t3"), _result_page("ccc")]
    result = server.get_execution_results("e1")
    # The budget is checked before a page is added: "bbb" would carry the answer to 6 > 4, so it is
    # left for the next call, which resumes from the token that fetched it.
    assert result["resultContent"] == "aaa"
    assert result["NextToken"] == "t2"
    assert result["pageCount"] == 1
    assert "5 MiB result budget" in result["note"]
    assert mock_client.api.get_execution_results.call_count == 2


def test_get_execution_results_counts_escaped_bytes(mock_client, monkeypatch):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    # Quotes cost their escape: '""' is 4 bytes sent, so two such pages pass a 6-byte budget raw
    # (2 + 2) but not as sent (4 + 4).
    monkeypatch.setattr(server, "EXECUTION_RESULT_MAX_BYTES", 6)
    mock_client.api.get_execution_results.side_effect = [
        _result_page('""', "t2"), _result_page('""')]
    result = server.get_execution_results("e1")
    assert result["resultContent"] == '""'
    assert result["NextToken"] == "t2"


def _sent(text):
    """The tool answer's text as sent (UTF-8 inside a JSON string value), the measure under test."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def test_get_execution_results_large_ascii_result_stays_within_budget(mock_client):
    # R1's shape: ~5.9 MB of plain ASCII the service serves as a full 5 MiB page plus the rest. The
    # previous check-after-append returned both pages (~2x the budget) in one answer.
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    first = "x" * (server.EXECUTION_RESULT_MAX_BYTES - 64)
    second = "y" * (6_062_048 - len(first))
    mock_client.api.get_execution_results.side_effect = [
        _result_page(first, "t2"), _result_page(second)]
    result = server.get_execution_results("e1")
    assert _sent(result["resultContent"]) <= server.EXECUTION_RESULT_MAX_BYTES
    assert result["resultContent"] == first
    assert result["NextToken"] == "t2"
    # The rest arrives on the resume call, also within budget, and the two answers rebuild the whole.
    mock_client.api.get_execution_results.side_effect = [_result_page(second)]
    rest = server.get_execution_results("e1", starting_token=result["NextToken"])
    assert _sent(rest["resultContent"]) <= server.EXECUTION_RESULT_MAX_BYTES
    assert "NextToken" not in rest
    assert len((result["resultContent"] + rest["resultContent"]).encode("utf-8")) == 6_062_048


def test_get_execution_results_large_cjk_result_stays_within_budget(mock_client):
    # R3's shape: 4.4 MiB of CJK text with no line breaks, which the service pages by its own
    # (doubly escaped) budget into three pages. Counted as sent, each answer stays within 5 MiB, and
    # following NextToken rebuilds the whole text.
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    total_chars = (44 * 1024 * 1024 // 10) // 3  # 3 UTF-8 bytes per character
    per_page = server.EXECUTION_RESULT_MAX_BYTES // 7  # the service's 7 wire bytes per character
    text = "\u6f22" * total_chars
    pages = [text[i:i + per_page] for i in range(0, total_chars, per_page)]
    assert len(pages) == 3

    def serve(start=None):
        index = int(start[1:]) if start else 0
        mock_client.api.get_execution_results.side_effect = [
            _result_page(pages[i], f"t{i + 1}" if i + 1 < len(pages) else None)
            for i in range(index, len(pages))]

    serve()
    gathered = []
    token = None
    while True:
        result = server.get_execution_results("e1", starting_token=token)
        assert _sent(result["resultContent"]) <= server.EXECUTION_RESULT_MAX_BYTES
        gathered.append(result["resultContent"])
        token = result.get("NextToken")
        if not token:
            break
        assert "5 MiB result budget" in result["note"]
        serve(token)
    assert "".join(gathered) == text


def test_get_execution_results_stops_at_max_pages_and_says_so(mock_client, monkeypatch):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    monkeypatch.setattr(server, "CONFIG", dataclasses.replace(server.CONFIG, max_pages=2))
    mock_client.api.get_execution_results.side_effect = [
        _result_page("a", "t2"), _result_page("b", "t3"), _result_page("c")]
    result = server.get_execution_results("e1")
    assert result["resultContent"] == "ab"
    assert result["NextToken"] == "t3"
    assert "VAMS_MAX_PAGES=2" in result["note"]


def test_get_execution_results_resumes_from_a_starting_token(mock_client):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.api.get_execution_results.side_effect = [_result_page("c")]
    result = server.get_execution_results("e1", starting_token="t3")
    assert result["resultContent"] == "c"
    mock_client.api.get_execution_results.assert_called_once_with(
        "e1", params={"startingToken": "t3"})


def test_get_execution_results_empty_shape(mock_client):
    mock_client.unwrap_message = server.VamsClient.unwrap_message
    mock_client.api.get_execution_results.return_value = {
        "message": {"resultContent": "", "resultContentTruncated": False,
                    "resultRowCount": 0, "resultContentBytes": 0}}
    result = server.get_execution_results("e1")
    assert result["resultContent"] == ""
    assert result["resultRowCount"] == 0


def test_execution_tools_say_queued_is_not_final():
    # #3000: a model polling a run must not stop on QUEUED.
    for tool in (server.list_executions, server.get_execution_details):
        assert "QUEUED" in (tool.__doc__ or "") and "not final" in (tool.__doc__ or "")
